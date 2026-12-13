# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Version checks, portable notices, verified installer downloads and Windows handoff."""

from __future__ import annotations

import base64
import hashlib
import json
import subprocess
import sys
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from emerit import __version__, cli, update
from emerit.config import Settings, load_settings
from emerit.net import HttpClient
from tests.test_seed import _Server

LATEST_URL = "https://allira.space/emerit/latest.json"
SETUP_URL = "https://allira.space/emerit/Emerit-99.1.2-setup.exe"
SETUP_BODY = b"MZ" + bytes(range(256)) * 40


def _published(version: str = "99.1.2", *, sha256: str | None = None) -> dict[str, bytes]:
    manifest = {
        "version": version,
        "setup": f"Emerit-{version}-setup.exe",
        "sha256": sha256 or hashlib.sha256(SETUP_BODY).hexdigest(),
        "size": len(SETUP_BODY),
        "published": "2026-09-26",
        "notes": "https://allira.space/emerit#v" + version,
    }
    return {LATEST_URL: json.dumps(manifest).encode("utf-8"), SETUP_URL: SETUP_BODY}


def _client(settings: Settings, server: _Server) -> HttpClient:
    return HttpClient(replace(settings, http_min_interval_seconds=0.0), opener=server)


def test_versions_compare_as_numbers() -> None:
    assert update.parse_version("v1.10.3-beta") == (1, 10, 3)
    assert update.is_newer("1.10.0", "1.9.9") and not update.is_newer("0.2.0", "0.2.0")
    assert not update.is_newer("0.1.9", "0.2.0")
    with pytest.raises(ValueError):
        update.parse_version("latest")


def test_the_manifest_is_read_checked_and_compared(settings: Settings) -> None:
    seeded = replace(settings, update_url=LATEST_URL)
    server = _Server(_published())
    release = update.check(seeded, _client(seeded, server))
    assert release is not None and release.version == "99.1.2" and release.setup_url == SETUP_URL
    assert release.setup_name == "Emerit-99.1.2-setup.exe" and release.notes_url.endswith("#v99.1.2")
    assert server.requests == [LATEST_URL]  # la vérification ne touche pas l'installeur
    # la version courante, ou une plus vieille : rien à proposer
    assert update.check(seeded, _client(seeded, _Server(_published(__version__)))) is None
    assert update.check(seeded, _client(seeded, _Server(_published("0.0.1")))) is None
    assert update.check(replace(settings, update_url=""), None) is None
    # un manifeste douteux est refusé avant tout : pas d'installeur, version illisible, nom qui n'est pas un simple
    # nom de fichier, installeur hébergé ailleurs que la page du manifeste (même un hôte de la liste)
    for broken in (
        {"version": "1.0.0", "setup": "x.bat", "sha256": "0" * 64},
        {"version": "x"},
        [],
        {"version": "99.0.0", "setup": "..\\..\\x.exe", "sha256": "0" * 64},
        {"version": "99.0.0", "setup": "C:\\x\\y.exe", "sha256": "0" * 64},
        {"version": "99.0.0", "setup": "evil.msi?x=.exe", "sha256": "0" * 64},
        {"version": "99.0.0", "setup": "https://host.exe", "sha256": "0" * 64},
        {"version": "99.0.0", "setup": "https://raw.githubusercontent.com/x/y/main/E.exe", "sha256": "0" * 64},
        {"version": "99.0.0<a href='file:///x'>", "setup": "Emerit-99.0.0-setup.exe", "sha256": "0" * 64},
    ):
        with pytest.raises(update.UpdateError):
            update.read_latest(_client(seeded, _Server({LATEST_URL: json.dumps(broken).encode()})), LATEST_URL)
    # la version est canonique, une adresse de notes qui n'est pas HTTPS retombe sur la page du projet
    odd = {"version": "v99.0.0-beta", "setup": "Emerit-99.0.0-setup.exe", "sha256": "0" * 64, "notes": "file:///x"}
    release = update.read_latest(_client(seeded, _Server({LATEST_URL: json.dumps(odd).encode()})), LATEST_URL)
    assert release.version == "99.0.0" and release.notes_url == update.PROJECT_URL
    # un objet bâti à la main avec un nom qui sort du dossier : refusé avant de toucher au disque
    rogue = update.Release("99.0.0", "https://allira.space/emerit/..\\..\\x.exe", "0" * 64, None, "", "")
    with pytest.raises(update.UpdateError):
        update.download(seeded, rogue, client=_client(seeded, _Server({})))
    assert not (seeded.data_dir / update.UPDATES_DIR).exists()


@pytest.mark.parametrize("legacy", [False, True], ids=["default-github", "legacy-site"])
def test_release_manifest_checks_then_downloads_the_tagged_asset(settings, tmp_path, monkeypatch, legacy):
    from tools import release as tooling

    monkeypatch.setattr(tooling, "ROOT", tmp_path)
    monkeypatch.setattr(tooling, "current_version", lambda: (99, 1, 2))
    setup = tmp_path / "Emerit-99.1.2-setup.exe"
    setup.write_bytes(SETUP_BODY)
    assert tooling.main(["--latest", str(setup)]) == 0
    manifest = (tmp_path / "latest.json").read_bytes()
    github = "https://github.com/Allira-Storn/emerit/releases/download/v99.1.2/Emerit-99.1.2-setup.exe"
    manifest_url = (
        LATEST_URL if legacy else "https://github.com/Allira-Storn/emerit/releases/latest/download/latest.json"
    )
    configured = load_settings(environ={"EMERIT_UPDATE_URL": LATEST_URL} if legacy else {})
    assert configured.update_url == manifest_url
    server = _Server({manifest_url: manifest, github: SETUP_BODY})
    client = _client(settings, server)
    release = update.check(configured, client)
    assert server.requests == [manifest_url]
    assert release.setup_url == github and release.size == len(SETUP_BODY)
    assert release.notes_url == "https://github.com/Allira-Storn/emerit/releases/tag/v99.1.2"
    assert update.download(settings, release, client=client).read_bytes() == SETUP_BODY
    assert server.requests == [manifest_url, github]
    for source, asset_url in (
        (manifest_url, github.replace("/emerit/", "/other/")),
        (manifest_url, github.replace("/v99.1.2/", "/v99.1.1/")),
        (manifest_url, github.replace("-setup.exe", "-other.exe")),
        (manifest_url, github + "?mirror=1"),
        ("https://allira.space/other/latest.json", github),
    ):
        body = {**json.loads(manifest), "setup": asset_url}
        server = _Server({source: json.dumps(body).encode()})
        with pytest.raises(update.UpdateError):
            update.read_latest(_client(settings, server), source)
        assert server.requests == [source]


def test_the_setup_is_downloaded_and_its_hash_checked(settings: Settings) -> None:
    seeded = replace(settings, update_url=LATEST_URL)
    server = _Server(_published())
    client = _client(seeded, server)
    release = update.check(seeded, client)
    assert release is not None
    stale = seeded.data_dir / update.UPDATES_DIR / "Emerit-98.0.0-setup.exe"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"old")
    steps: list[tuple[int, int | None]] = []
    path = update.download(seeded, release, client=client, progress=lambda d, t: steps.append((d, t)))
    assert path == seeded.data_dir / update.UPDATES_DIR / release.setup_name and path.read_bytes() == SETUP_BODY
    assert not stale.exists() and steps and steps[-1][0] == len(SETUP_BODY)
    assert update.download(seeded, release, client=client) == path and server.requests.count(SETUP_URL) == 1
    # une empreinte qui ne correspond pas : le fichier est effacé, rien n'est proposé à l'installation
    wrong = update.check(seeded, _client(seeded, _Server(_published(sha256="f" * 64))))
    assert wrong is not None
    with pytest.raises(update.UpdateError, match="empreinte") as refusal:
        update.download(seeded, wrong, client=_client(seeded, _Server(_published(sha256="f" * 64))))
    assert not path.exists()
    from emerit import i18n

    assert (
        i18n.lang("en").tr(refusal.value.template)
        == "The installer checksum differs from the update manifest. Download the installer again."
    )


def test_installed_copies_and_the_install_command(tmp_path: Path) -> None:
    exe = tmp_path / "Emerit" / "Emerit.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"MZ")
    assert not update.installed_copy(exe)  # dossier portable
    (exe.parent / "install.ini").write_text("[install]\nlanguage=french\n", encoding="utf-8")
    assert update.installed_copy(exe)
    assert not update.installed_copy()  # les tests ne sont pas un exécutable gelé
    setup = tmp_path / "Emerit-99.1.2-setup.exe"
    command = update.launch_command(setup, 4242)
    assert command[0].lower().endswith("powershell.exe") and "-NonInteractive" in command
    script = command[-1]
    assert "Wait-Process -Id 4242" in script and base64.b64encode(str(setup).encode()).decode() in script
    assert all(switch in script for switch in update.INSTALLER_SWITCHES)
    setup.write_bytes(SETUP_BODY)
    manifest = update.manifest_for("99.1.2", setup, published="2026-09-26", notes_url="https://x/#v99.1.2")
    assert manifest["sha256"] == hashlib.sha256(SETUP_BODY).hexdigest() and manifest["size"] == len(SETUP_BODY)
    assert json.loads(update.dumps_manifest(manifest))["setup"] == setup.name


def test_the_engine_checks_daily_unless_the_check_is_off(settings: Settings) -> None:
    from emerit.app.engine import AppEngine

    engine = AppEngine(
        replace(settings, offline_mode=True, update_check=True, update_url=LATEST_URL),
        enable_journal=False,
        enable_eddn=False,
    )
    engine.start()
    try:
        job = engine.scheduler.get("update")
        assert job.network and job.min_gap == timedelta(hours=6) and job.requested == "démarrage"
        assert job.interval == timedelta(hours=24)
    finally:
        engine.stop()
    quiet = AppEngine(
        replace(settings, offline_mode=True, update_check=False, update_url=LATEST_URL),
        enable_journal=False,
        enable_eddn=False,
    )
    quiet.start()
    try:
        with pytest.raises(KeyError):
            quiet.scheduler.get("update")
    finally:
        quiet.stop()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell installer handoff")
def test_hidden_helper_runs_a_harmless_installer_after_the_old_process_exits(tmp_path, monkeypatch):
    import _winapi
    from uuid import uuid4

    name = "Local\\emerit-handoff-" + uuid4().hex
    script = tmp_path / "update check.py"
    # EVENT_MODIFY_STATE is all the child needs to signal the waiting test.
    script.write_text(f"import _winapi\n_winapi.SetEvent(_winapi.OpenEventW(2, False, {name!r}))\n", encoding="utf-8")
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    monkeypatch.setattr(update, "INSTALLER_SWITCHES", (f'"{script}"'.replace("'", "''"),))
    launched = _winapi.CreateEventW(0, True, False, name)
    try:
        with subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdin.buffer.read(1)"],
            stdin=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ) as old_app:
            try:
                update.launch_installer(pythonw, old_app.pid, sha256=hashlib.sha256(pythonw.read_bytes()).hexdigest())
                assert _winapi.WaitForSingleObject(launched, 0) == _winapi.WAIT_TIMEOUT and old_app.poll() is None
            finally:
                old_app.communicate(input=b"x", timeout=15)
        assert _winapi.WaitForSingleObject(launched, 15_000) == _winapi.WAIT_OBJECT_0
    finally:
        _winapi.CloseHandle(launched)


@pytest.mark.parametrize("automatic", [False, True])
def test_manual_manifest_check_finds_new_releases_between_automatic_checks(settings, conn, monkeypatch, automatic):
    from emerit import net
    from emerit.app.engine import AppEngine

    seeded = replace(settings, update_check=automatic, jobs_enabled=automatic, update_url=LATEST_URL)
    clock = [datetime(2026, 12, 4, 12, tzinfo=UTC)]
    server = _Server(_published(__version__))
    entered, proceed = threading.Event(), threading.Event()

    def open_manifest(request, timeout):
        entered.set()
        assert proceed.wait(10)
        return server(request, timeout)

    monkeypatch.setattr(net, "_default_opener", open_manifest)
    engine = AppEngine(seeded, enable_journal=False, enable_eddn=False, clock=lambda: clock[0])
    events = []
    engine.subscribe(lambda kind, data: events.append((kind, data)))
    try:
        engine._register_jobs()
        if automatic:
            proceed.set()
            assert engine.scheduler.run_job(engine.scheduler.get("update")) == "ok"
            assert server.requests == [LATEST_URL] and engine.available_update is None
            proceed.clear()
            entered.clear()
        clock[0] += timedelta(minutes=11)
        server.files.update(_published())
        assert engine.request_update_check() and entered.wait(10)
        assert not engine.request_update_check()
        proceed.set()
        engine._manual_update_thread.join(10)
        assert events[-1] == ("manual_update_check", {"status": "ok"})
        assert engine.available_update.version == "99.1.2"
        checks = 2 if automatic else 1
        assert server.requests == [LATEST_URL] * checks
        if automatic:
            job = engine.scheduler.get("update")
            assert job.last_status == "ok" and job.due_at == clock[0] + timedelta(days=1)
        clock[0] += timedelta(minutes=1)
        server.files.clear()
        assert engine.request_update_check()
        engine._manual_update_thread.join(10)
        assert events[-1] == ("manual_update_check", {"status": "failed"})
        assert engine.update_history.failed == clock[0]
        assert engine.update_history.succeeded == clock[0] - timedelta(minutes=1)
        if automatic:
            assert job.last_status == "erreur" and job.due_at == clock[0] + timedelta(hours=6)
        assert engine.available_update.version == "99.1.2"
        server.files.update(_published("99.1.3"))
        assert engine.request_update_check()
        engine._manual_update_thread.join(10)
        assert events[-1] == ("manual_update_check", {"status": "ok"})
        assert engine.available_update.version == "99.1.3"
        from emerit.storage import update_checks

        history = update_checks.load(conn)
        assert history.failed == history.succeeded == clock[0] and history.status == "ok"
        assert [tuple(row) for row in conn.execute("SELECT method,status FROM source_requests ORDER BY rowid")] == (
            [("GET", 200)] * checks + [("GET", 404), ("GET", 200)]
        )
    finally:
        proceed.set()
        engine.stop()
    assert not engine.request_update_check()


@pytest.mark.parametrize("manual_first", [False, True])
@pytest.mark.parametrize("available", [False, True])
def test_click_and_scheduled_check_share_one_manifest(settings, conn, monkeypatch, manual_first, available):
    from concurrent.futures import ThreadPoolExecutor

    from emerit import net
    from emerit.app.engine import AppEngine

    moment = datetime(2026, 12, 4, 12, tzinfo=UTC)
    engine = AppEngine(replace(settings, update_check=True, update_url=LATEST_URL), clock=lambda: moment)
    server = _Server(_published() if available else {})
    entered, joined, proceed = threading.Event(), threading.Event(), threading.Event()
    events = []
    engine.subscribe(lambda kind, data: events.append((kind, data)))

    def open_manifest(request, timeout):
        entered.set()
        assert proceed.wait(10)
        return server(request, timeout)

    monkeypatch.setattr(net, "_default_opener", open_manifest)
    try:
        engine._register_jobs()
        job = engine.scheduler.get("update")
        with ThreadPoolExecutor(max_workers=1) as pool:
            if manual_first:
                assert engine.request_update_check()
            else:
                scheduled = pool.submit(engine.scheduler.run_job, job)
            try:
                assert entered.wait(10)
                pending = engine._manifest_in_flight.result
                wait = pending.result

                def wait_for_shared_result():
                    joined.set()
                    return wait(timeout=10)

                monkeypatch.setattr(pending, "result", wait_for_shared_result)
                if manual_first:
                    scheduled = pool.submit(engine.scheduler.run_job, job)
                else:
                    assert engine.request_update_check()
                assert joined.wait(10)
            finally:
                proceed.set()
            assert scheduled.result(timeout=10) == ("ok" if available else "erreur")
        engine._manual_update_thread.join(10)
        assert ("manual_update_check", {"status": "ok" if available else "failed"}) in events
        assert [data["version"] for kind, data in events if kind == "update"] == (["99.1.2"] if available else [])
        assert server.requests == [LATEST_URL]
        assert job.due_at == moment + (timedelta(days=1) if available else timedelta(hours=6))
    finally:
        proceed.set()
        engine.stop()


def test_manual_check_finishing_after_shutdown_does_not_announce_a_release(settings, conn, monkeypatch):
    from emerit import net
    from emerit.app.engine import AppEngine

    moment = datetime(2026, 12, 4, 12, tzinfo=UTC)
    engine = AppEngine(replace(settings, update_url=LATEST_URL), clock=lambda: moment)
    entered, proceed = threading.Event(), threading.Event()
    server = _Server(_published())
    events = []
    engine.subscribe(lambda kind, _: events.append(kind))

    def open_manifest(request, timeout):
        entered.set()
        assert proceed.wait(10)
        return server(request, timeout)

    monkeypatch.setattr(net, "_default_opener", open_manifest)
    try:
        assert engine.request_update_check() and entered.wait(10)
        engine.stop()
    finally:
        proceed.set()
        engine._manual_update_thread.join(10)
        engine.stop()
    assert "stopped" in events and "update" not in events and "manual_update_check" not in events
    assert engine.available_update is None


def test_failed_installer_handoff_keeps_the_window_open(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from emerit.app import qt

    setup = tmp_path / "synthetic-setup.exe"
    actions = []
    host = SimpleNamespace(
        engine=SimpleNamespace(available_update=SimpleNamespace(sha256="a" * 64)),
        pending_installer=None,
        quit=lambda: actions.append("quit"),
    )
    dialog = SimpleNamespace(path=setup, exec=lambda: qt.QDialog.DialogCode.Accepted)
    monkeypatch.setattr(qt, "UpdateDialog", lambda *_args: dialog)
    monkeypatch.setattr(update, "installed_copy", lambda: True)
    monkeypatch.setattr(qt.QMessageBox, "critical", lambda *_args: actions.append("error"))

    def refuse(path, sha256):
        assert path == setup
        assert sha256 == "a" * 64
        raise OSError("synthetic")

    monkeypatch.setattr(update, "launch_installer", refuse)
    qt.MainWindow.install_update(host)
    assert actions == ["error"] and host.pending_installer is None
    monkeypatch.setattr(update, "launch_installer", lambda path, sha256: actions.append(path))
    qt.MainWindow.install_update(host)
    assert actions == ["error", setup, "quit"] and host.pending_installer == setup


def test_the_command_line_respects_the_floor(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime

    from emerit.powerplay import iso_utc
    from emerit.storage import db, repo, schema

    data = tmp_path / "d"
    data.mkdir()
    conn = db.connect(data / "emerit.sqlite3")
    schema.initialize(conn)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, "job:update:finished_at", iso_utc(datetime.now(UTC)))
    conn.execute("COMMIT")
    conn.close()
    args = ["--no-env-file", "--data-dir", str(data), "--journal-dir", str(tmp_path / "j")]
    assert cli.main([*args, "update"]) == cli.EXIT_PACED
    assert "plancher de 6 h" in capsys.readouterr().out
    # `--download` est la commande explicite du joueur : pas de plancher, l'installeur arrive vérifié, jamais lancé
    server = _Server(_published())
    monkeypatch.setattr(cli, "_client", lambda settings, conn: _client(settings, server))
    assert cli.main([*args, "update", "--download", "--url", LATEST_URL]) == 0
    out = capsys.readouterr().out
    assert "téléchargé et vérifié" in out and (data / update.UPDATES_DIR / "Emerit-99.1.2-setup.exe").is_file()


def test_failed_manifest_deadline_and_last_success_survive_restart_and_cli(settings, conn, monkeypatch):
    from emerit import net
    from emerit.app.engine import AppEngine
    from emerit.storage import repo, update_checks

    stamp = datetime(2026, 8, 4, 6, 47, tzinfo=UTC)
    clock = [stamp]
    old_ok = stamp - timedelta(days=2)
    seeded = replace(settings, update_check=True, update_url=LATEST_URL)
    server = _Server({})

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0]

    monkeypatch.setattr(cli, "datetime", Frozen)
    monkeypatch.setattr(cli, "_client", lambda *_args: _client(seeded, server))
    monkeypatch.setattr(net, "_default_opener", server)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, update_checks.FINISHED, old_ok.isoformat())
    repo.record_job_run(conn, "update", "synthetic", stamp.isoformat(), stamp.isoformat(), "erreur", None)
    conn.commit()
    assert update_checks.load(conn).failed == stamp

    def registered():
        engine = AppEngine(seeded, enable_journal=False, enable_eddn=False, clock=lambda: clock[0])
        engine._register_jobs()
        for entry in engine.scheduler.jobs:
            entry.enabled = entry.name == "update"
        return engine, engine.scheduler.get("update")

    engine, job = registered()
    try:
        assert job.last_finished_at == stamp and job.last_status == "erreur" and job.last_ok_at == old_ok
        assert job.due_at == stamp + timedelta(hours=6)
        for delay in (timedelta(minutes=30), timedelta(hours=6) - timedelta(microseconds=1)):
            clock[0] = stamp + delay
            engine.scheduler.request("update")
            assert engine.scheduler.tick() == 0
            assert cli.cmd_update(seeded, None, False) == cli.EXIT_PACED
        assert not server.requests
        clock[0] = job.due_at
        assert engine.scheduler.tick() == 1 and server.requests == [LATEST_URL]
        assert [tuple(row) for row in conn.execute("SELECT method,status FROM source_requests")] == [("GET", 404)]
        assert job.last_status == "erreur" and job.due_at == clock[0] + timedelta(hours=6)
    finally:
        engine.stop()

    engine, job = registered()
    try:
        assert job.last_ok_at == old_ok and job.last_finished_at == clock[0] and job.last_status == "erreur"
        clock[0] = job.due_at
        server.files.update(_published())
        assert cli.cmd_update(seeded, None, False) == 0
        job.last_summary = "HTTP 404"
        assert engine.scheduler.tick() == 1 and server.requests == [LATEST_URL, LATEST_URL]
        assert job.last_ok_at == job.last_finished_at == clock[0] and job.last_status == "ok"
        assert job.last_summary is None
        assert job.due_at == clock[0] + timedelta(hours=6)
    finally:
        engine.stop()


def test_manifest_reservation_survives_a_crash_and_explicit_download_has_its_own_outcome(settings, conn, monkeypatch):
    from contextlib import closing

    from emerit.storage import db, update_checks

    now = datetime(2026, 9, 4, 8, 47, 42, 567890, tzinfo=UTC)
    floor = timedelta(hours=6)
    with closing(db.connect(settings.db_path)) as crashed:
        assert update_checks.admit(crashed, lambda: now, floor)[1] is None
    with closing(db.connect(settings.db_path)) as second:
        state, wait = update_checks.admit(second, lambda: now + timedelta(hours=1), floor)
        assert wait == timedelta(hours=5) and state.finished is None and state.succeeded is None
        assert update_checks.admit(second, lambda: now + floor - timedelta(microseconds=1), floor)[1] == timedelta(
            microseconds=1
        )
        assert update_checks.admit(second, lambda: now + floor, floor)[1] is None

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return now + floor + timedelta(minutes=1)

    monkeypatch.setattr(cli, "datetime", Frozen)
    files = _published()
    files[SETUP_URL] = b"bad setup"
    server = _Server(files)
    seeded = replace(settings, update_check=True, update_url=LATEST_URL)
    monkeypatch.setattr(cli, "_client", lambda *_args: _client(seeded, server))
    assert cli.cmd_update(seeded, None, True) == 1
    state = update_checks.load(conn)
    assert state.succeeded == Frozen.now() and state.status == "ok" and server.requests == [LATEST_URL, SETUP_URL]
    assert cli.cmd_update(seeded, None, False) == cli.EXIT_PACED


def test_old_ledger_keeps_its_later_error_when_the_clock_moves_back(conn):
    from emerit.storage import repo, update_checks

    early = datetime(2026, 9, 10, 8, tzinfo=UTC)
    latest = early + timedelta(hours=4)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, update_checks.FINISHED, early.isoformat())
    repo.record_job_run(conn, "update", "synthetic", latest.isoformat(), latest.isoformat(), "erreur", None)
    conn.commit()
    floor = timedelta(hours=6)
    moved_back = early + timedelta(hours=1)
    assert update_checks.admit(conn, lambda: moved_back, floor, on_demand=True)[1] is None
    update_checks.finish(conn, moved_back, success=True)
    state = update_checks.load(conn)
    assert (state.finished, state.status, state.succeeded) == (latest, "erreur", moved_back)
    assert state.next_allowed(floor) == latest + floor


def test_cli_failure_during_a_window_notification_dates_collection_and_keeps_the_announced_version(
    settings, conn, monkeypatch
):
    from emerit.app.engine import AppEngine
    from emerit.storage import update_checks

    start = datetime(2026, 9, 20, 8, tzinfo=UTC)
    clock = [start]
    seeded = replace(settings, update_check=True, update_url=LATEST_URL)
    available, unavailable = _Server(_published()), _Server({})

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0]

    monkeypatch.setattr(cli, "datetime", Frozen)
    monkeypatch.setattr(cli, "_client", lambda *_args: _client(seeded, unavailable))
    engine = AppEngine(seeded, enable_journal=False, enable_eddn=False, clock=lambda: clock[0])
    monkeypatch.setattr(engine, "_client", lambda *_args, **_kwargs: _client(seeded, available))
    events = []

    def notified(kind, payload):
        if kind == "update":
            events.append(payload["version"])
            clock[0] += timedelta(minutes=1)
            assert cli.cmd_update(seeded, None, True) == 1
            clock[0] += timedelta(minutes=1)

    engine.subscribe(notified)
    try:
        engine._register_jobs()
        job = engine.scheduler.get("update")
        assert engine.scheduler.run_job(job) == "ok"
        assert events == ["99.1.2"] and engine.available_update.version == "99.1.2"
        state = update_checks.load(conn)
        assert job.last_ok_at == state.succeeded == start
        assert job.last_finished_at == state.finished == start + timedelta(minutes=1)
        assert job.last_status == "erreur" and job.last_summary is None
        assert job.due_at == state.finished + timedelta(hours=6)
        assert available.requests == unavailable.requests == [LATEST_URL]
    finally:
        engine.stop()


def test_two_simultaneous_ordinary_manifest_checks_admit_one_request(settings, conn):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing
    from threading import Barrier, Event

    from emerit.storage import db, update_checks

    moment = [datetime(2026, 10, 15, 7, tzinfo=UTC)]
    floor = timedelta(hours=6)
    ready = Barrier(2)
    waiting = [Event(), Event()]

    def check(index):
        with closing(db.connect(settings.db_path)) as reader:
            reader.set_trace_callback(lambda sql: waiting[index].set() if sql == "BEGIN IMMEDIATE" else None)
            ready.wait(timeout=5)
            return update_checks.admit(reader, lambda: moment[0], floor)[1]

    with ThreadPoolExecutor(max_workers=2) as pool:
        conn.execute("BEGIN IMMEDIATE")
        outcomes = [pool.submit(check, index) for index in range(2)]
        try:
            assert all(signal.wait(timeout=5) for signal in waiting)
            moment[0] += timedelta(seconds=20)
        finally:
            conn.rollback()
        assert {outcome.result(timeout=10) for outcome in outcomes} == {None, floor}
    state = update_checks.load(conn)
    assert state.started == moment[0] and state.finished is None


def test_the_settings_box_announces_a_version_and_installs_only_from_an_installed_copy(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from emerit.app import qt
    from emerit.app.engine import AppEngine

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    QApplication.instance() or QApplication([])
    seeded = replace(settings, update_url=LATEST_URL)
    engine = AppEngine(seeded, enable_journal=False, enable_eddn=False)
    window = qt.MainWindow(engine, seeded)
    try:
        assert "cinq minutes" in window.update_label.text() and not window.update_button.isEnabled()
        assert window.update_button.isHidden()
        notices: list[tuple[str, str]] = []

        class Tray:
            def showMessage(self, title: str, body: str, *_rest: object) -> None:  # noqa: N802 - API Qt
                notices.append((title, body))

        window.tray = Tray()  # type: ignore[assignment]
        monkeypatch.setattr(qt.update, "installed_copy", lambda executable=None: False)
        window.on_engine_event("update", {"current": __version__, "version": "99.1.2", "notes": "https://x/#v"})
        text = window.update_label.text()
        assert "99.1.2" in text and "installeur" in text and not window.update_button.isEnabled()  # portable
        assert window.update_button.isHidden()
        assert notices[-1][1].startswith("Cette copie n'a pas d'installeur")
        monkeypatch.setattr(qt.update, "installed_copy", lambda executable=None: True)
        window.on_engine_event("update", {"current": __version__, "version": "99.1.3", "notes": "https://x/#v"})
        assert window.update_button.isEnabled() and "https://x/#v" in window.update_label.text()
        assert not window.update_button.isHidden()
        assert notices[-1] == ("Emerit 99.1.3 disponible", "Réglages › Application pour l'installer en un clic.")
        assert len(notices) == 2  # une bulle par version annoncée
        window.on_engine_event("update", {"current": __version__, "version": None, "notes": None})
        assert "à jour" in window.update_label.text() and not window.update_button.isEnabled()
        assert window.update_button.isHidden()
        assert window.pending_installer is None
    finally:
        window.timer.stop()
        window.close()
