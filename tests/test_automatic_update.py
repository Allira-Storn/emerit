# SPDX-License-Identifier: GPL-3.0-or-later
"""Use synthetic manifests, installers and Windows receipts. Never run a real setup."""

import hashlib
import json
import subprocess
import sys
import threading
from dataclasses import replace

import pytest

from emerit import automatic_update as auto
from emerit import net, seed, seed_preservation, startup_preferences, update, vault
from emerit.app.engine import AppEngine
from emerit.config import DEFAULT_UPDATE_URL
from emerit.storage import db, repo
from tests.test_seed import _Server

BODY = b"MZ fictitious setup"
DIGEST = hashlib.sha256(BODY).hexdigest()
VERSION = "99.1.2"
URL = update.github_setup_url(VERSION)
RELEASE = update.Release(VERSION, URL, DIGEST, len(BODY), "", "")


@pytest.fixture
def installed(settings, conn, monkeypatch):
    settings = replace(settings, offline_mode=False, update_url=DEFAULT_UPDATE_URL, jobs_enabled=True)
    monkeypatch.setattr(update, "installed_copy", lambda: True)
    monkeypatch.setattr(update, "launch_installer", lambda *a, **k: pytest.fail("unexpected installer"))
    sealed = {}

    def seal(text):
        key = vault.DPAPI_PREFIX + str(len(sealed))
        sealed[key] = text
        return key

    monkeypatch.setattr(vault, "protect", seal)
    monkeypatch.setattr(vault, "unprotect", lambda key: sealed.get(key, "invalid"))
    return settings


def _stage(settings, conn):
    target = update.setup_path(settings, RELEASE)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(BODY)
    assert auto.offered(conn, RELEASE)
    assert auto.prepare(settings, RELEASE)
    return target


def test_update_state_survives_the_starter_catalogue_and_does_not_hide_its_offer(installed, conn):
    _stage(installed, conn)
    with db.write_transaction(conn):
        repo.set_meta(conn, auto.ATTEMPT, "previous")
    assert seed.automatic_offer_admission(conn).state == "eligible"
    saved = seed_preservation.capture(conn)
    assert {auto.READY, auto.ATTEMPT, auto.OFFER} <= {value.key for value in saved.values}
    with db.write_transaction(conn):
        conn.execute("UPDATE meta SET value=? WHERE key=?", (b"unreadable", auto.READY))
    assert not auto.launch_ready(installed)


def test_official_background_get_then_one_handoff(installed, conn, monkeypatch):
    setup = update.setup_path(installed, RELEASE)
    setup.parent.mkdir(parents=True)
    extra = setup.with_name("keep.txt")
    extra.write_bytes(b"untouched")
    manifest = json.dumps(dict(version=VERSION, setup=URL, sha256=DIGEST, size=len(BODY))).encode()
    server = _Server({DEFAULT_UPDATE_URL: manifest, URL: BODY})
    entered, proceed, ready = threading.Event(), threading.Event(), threading.Event()

    def opener(request, timeout):
        if request.full_url == URL:
            entered.set()
            assert proceed.wait(10)
        return server(request, timeout)

    monkeypatch.setattr(net, "_default_opener", opener)
    engine = AppEngine(installed, enable_journal=False, enable_eddn=False)
    engine.subscribe(lambda kind, data: ready.set() if kind == "update_preparation" else None)
    try:
        engine._job_update(manual=True)
        assert entered.wait(10) and engine.update_preparation == "downloading"
        assert not auto.launch_ready(installed)
        engine._job_update(manual=True)
        proceed.set()
        assert ready.wait(10) and engine.update_preparation == "ready"
        assert engine.download_update() == setup
        assert server.requests.count(URL) == 1 and extra.read_bytes() == b"untouched"
        assert conn.execute("SELECT COUNT(*) FROM source_requests").fetchone()[0] == 3
    finally:
        proceed.set()
        engine.stop()
    launches = []
    monkeypatch.setattr(
        update, "launch_installer", lambda path, sha256, recover: launches.append((path, sha256, recover))
    )
    assert auto.launch_ready(startup_preferences.for_launch(installed))
    assert launches == [(setup, DIGEST, True)]
    assert not auto.launch_ready(installed) and not auto.offered(conn, RELEASE)
    assert not auto.prepare(installed, RELEASE)


@pytest.mark.parametrize("reason", ["missing", "corrupt", "withdrawn", "untrusted", "older", "helper"])
def test_unusable_or_withdrawn_setup_never_blocks_opening(installed, conn, monkeypatch, reason):
    target = _stage(installed, conn)
    if reason == "missing":
        target.unlink()
    elif reason == "corrupt":
        target.write_bytes(b"x" * len(BODY))
    elif reason == "withdrawn":
        auto.offered(conn, None)
    elif reason == "untrusted":
        with db.write_transaction(conn):
            repo.set_meta(conn, auto.READY, vault.ENCODED_PREFIX + "AAAA")
    elif reason == "older":
        monkeypatch.setattr(update, "is_newer", lambda version: False)
    else:

        def fail(*args, **kwargs):
            raise OSError("no helper")

        monkeypatch.setattr(update, "launch_installer", fail)
    assert not auto.launch_ready(installed)
    if reason == "helper":
        assert not auto.offered(conn, RELEASE)


def test_startup_preferences_and_portable_veto_even_after_preparation(installed, conn, monkeypatch):
    _stage(installed, conn)
    with monkeypatch.context() as options:
        options.setattr(sys, "frozen", True, raising=False)
        options.setattr(sys, "argv", ["Emerit.exe", "--no-eddn"])
        assert not auto.launch_ready(installed)
    for changes in (
        dict(update_check=False),
        dict(update_install=False),
        dict(jobs_enabled=False),
        dict(offline_mode=True),
        dict(update_url=update.LEGACY_UPDATE_URL),
    ):
        restricted = replace(installed, **changes)
        assert not auto.launch_ready(restricted) and not auto.enabled(restricted)
    monkeypatch.setattr(update, "installed_copy", lambda: False)
    assert not auto.launch_ready(installed) and not auto.enabled(installed)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows helper")
@pytest.mark.parametrize("exit_code, matches, recover", [(0, True, False), (1, True, True), (0, False, True)])
def test_helper_only_recovers_after_a_failure(tmp_path, monkeypatch, exit_code, matches, recover):
    from pathlib import Path

    program = Path(sys.executable).with_name("pythonw.exe")
    marker = tmp_path / "ran"
    script = tmp_path / "stub.py"
    script.write_text(f"open({str(marker)!r},'w').close()\nraise SystemExit({exit_code})\n", encoding="utf-8")
    monkeypatch.setattr(update, "INSTALLER_SWITCHES", (f'"{script}"'.replace("'", "''"),))
    digest = hashlib.sha256(program.read_bytes()).hexdigest() if matches else DIGEST
    command = update.launch_command(program, 2147483647, sha256=digest, recover=True)
    assert command[-1].count("Start-Process -FilePath $app") == 1
    command[-1] = command[-1].replace("Start-Process -FilePath $app", "Write-Output 'recover'; Write-Output $_")
    child = subprocess.run(command, capture_output=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
    assert marker.exists() == matches, child.stdout
    assert child.returncode == 0 and (b"recover" in child.stdout) == recover, child.stdout


def test_install_checkbox_disables_prepared_update_but_retains_manual_action(installed, conn):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from emerit.app import qt

    app = QApplication.instance() or QApplication([])
    _stage(installed, conn)
    engine = AppEngine(installed, enable_journal=False, enable_eddn=False)
    engine.available_update = RELEASE
    engine.update_preparation = "ready"
    window = qt.MainWindow(engine, installed)
    try:
        window.timer.stop()
        window.resize(944, 800)
        window.show()
        window.show_settings("application")
        app.processEvents()
        bar = window.startup_preferences
        check = bar.update_controls["update_install"]
        assert check.isChecked() and check.isEnabled() and bar.update_choice.isChecked()
        check.click()
        assert bar.dirty == {"update_install"}
        bar.save.click()
        assert engine.flush_writes()
        bar._settled()
        following = startup_preferences.for_launch(installed)
        assert not following.update_install and following.update_check
        assert not auto.launch_ready(following)
        assert window.update_button.isEnabled() and window.check_update_button.isEnabled()
        assert "désactivée" in window.update_preparation_label.text()
    finally:
        window.close()
        window.stop_views()
        window.deleteLater()
        engine.stop()
