# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""The initial draft survives navigation and seed work before engine startup."""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from emerit import __version__, seed  # noqa: E402
from emerit.app import first_launch, welcome_qt  # noqa: E402
from emerit.collector import prepare_database  # noqa: E402
from emerit.storage import db, repo, schema, usage  # noqa: E402

NOW = datetime(2026, 10, 20, 10, tzinfo=UTC)


@pytest.fixture
def app():
    application = QApplication.instance() or QApplication([])
    yield application
    application.processEvents()


def facts(power="Aisling Duval"):
    fields = tuple(first_launch.MetaField(key, False, None, None) for key in first_launch.CHOICE_KEYS)
    return SimpleNamespace(
        power_candidate=power,
        snapshot=SimpleNamespace(state="database_absent", fields=fields),
        activity_choices=first_launch.StartupActivityFacts(
            frozenset({"sell_mined_resources", "bounty_hunting"}), frozenset({"laser"})
        ),
    )


def dialog_for(settings):
    session = welcome_qt.FirstLaunchSession(settings)
    dialog = welcome_qt.FirstLaunchDialog(session, facts(), clock=lambda: NOW)
    assert dialog.stack.currentIndex() == dialog.WELCOME and not dialog._seed_checked
    dialog._next()
    assert dialog.stack.currentIndex() == dialog.GAME and not dialog._seed_checked
    dialog._next()
    assert dialog.stack.currentIndex() == dialog.CHOICES and not dialog._seed_checked
    return session, dialog


def drain(app, dialog):
    deadline = time.monotonic() + 8
    while (dialog._busy or dialog._seed_running()) and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    app.processEvents()
    if dialog._busy:
        dialog._poll_work()
    if dialog.seed_page.timer.isActive() and not dialog._seed_running():
        dialog.seed_page._poll()
    assert not dialog._busy and not dialog._seed_running()


def finish_ready_here(dialog, session):
    assert dialog._ready and session.outcome is None
    QTest.mouseClick(dialog.ready_buttons["here"], Qt.MouseButton.LeftButton)


def test_back_and_next_keep_the_draft_without_another_admission(settings, app, monkeypatch):
    settings = replace(settings, seed_url="https://allira.space/seed.json")
    calls = []
    monkeypatch.setattr(seed, "offer_wanted", lambda path: calls.append(path) or False)
    session, dialog = dialog_for(settings)
    try:
        dialog.faction_edit.setText("Example Squadron")
        dialog.power_box.setCurrentIndex(dialog.power_box.findData("Zemina Torval"))
        assert not settings.db_path.exists()
        dialog._next()
        assert dialog.stack.currentIndex() == dialog.ACTIVITIES and not dialog._seed_checked
        dialog._next()
        drain(app, dialog)
        assert dialog._seed_ready and len(calls) == 1
        dialog._back()
        assert dialog.faction_edit.text() == "Example Squadron"
        assert dialog.power_box.currentData() == "Zemina Torval"
        dialog._next()
        assert len(calls) == 1 and not dialog._busy
        dialog.reject()
        assert session.outcome.kind == "later" and not settings.db_path.exists()
    finally:
        session.close()
        dialog.deleteLater()


@pytest.mark.parametrize("save_choice", [False, True])
def test_squadron_absence_is_an_explicit_choice_at_first_launch(settings, app, save_choice):
    cfg = replace(settings, seed_url="", offline_mode=True)
    session, dialog = dialog_for(cfg)
    try:
        assert not dialog.no_squadron.isChecked() and dialog.no_squadron.intent is None
        assert dialog.no_squadron.accessibleDescription() == dialog.no_squadron_help.text()
        dialog.faction_edit.setText("Unsubmitted faction")
        dialog.no_squadron.click()
        assert dialog.no_squadron.intent is True and not dialog.faction_edit.isEnabled()
        assert dialog.choice_intro.isHidden() and dialog.faction_note.isHidden()
        dialog.no_squadron.click()
        assert dialog.no_squadron.intent is None and dialog.faction_edit.text() == "Unsubmitted faction"
        assert not dialog.choice_intro.isHidden() and not dialog.faction_note.isHidden()
        dialog.no_squadron.click()
        if not save_choice:
            dialog.reject()
            assert session.outcome.kind == "later" and not cfg.db_path.exists()
            return
        dialog._next()
        dialog._next()
        drain(app, dialog)
        dialog._save()
        drain(app, dialog)
        assert dialog._ready
        conn = db.connect_readonly(cfg.db_path)
        try:
            squadron = repo.squadron_state(conn)
            assert squadron["declared_absent_at"] == "2026-10-20T10:00:00Z"
            assert not squadron["faction"] and not squadron["joined_at"]
        finally:
            conn.close()
    finally:
        session.close()
        dialog.deleteLater()


def test_save_upgrades_a_free_v81_profile_then_holds_shared_usage_until_handoff(settings, app, monkeypatch):
    from contextlib import closing

    settings = replace(settings, seed_url="")
    with closing(db.connect(settings.db_path)) as previous:
        with monkeypatch.context() as patch:
            patch.setattr(schema, "SCHEMA_VERSION", 81)
            schema.initialize(previous)
        session, dialog = dialog_for(settings)
        try:
            dialog.faction_edit.setText("Example Squadron")
            dialog._next()
            dialog._next()
            drain(app, dialog)
            dialog._save()
            drain(app, dialog)
            assert session.lease is None and session.outcome is None
            assert not dialog._fatal and dialog.start_button.isEnabled()
            assert dialog._status_spec[0] == db.MigrationBusy.template
            assert previous.execute("PRAGMA user_version").fetchone()[0] == 81
            assert repo.get_meta(previous, "ui:welcomed") is None
            previous.close()
            dialog._save()
            drain(app, dialog)
            finish_ready_here(dialog, session)
            assert session.outcome.kind == "saved"
            assert session.lease is not None and not session.lease.closed
            with pytest.raises(usage.LeaseBusy):
                usage.Lease(settings.db_path, exclusive=True, timeout=0)
            with closing(db.connect_initialized(settings.db_path)) as engine:
                assert engine.execute("PRAGMA user_version").fetchone()[0] == 82
                assert repo.get_meta(engine, "squadron:faction") == "Example Squadron"
                session.close()
                with pytest.raises(usage.LeaseBusy):
                    usage.Lease(settings.db_path, exclusive=True, timeout=0)
        finally:
            session.close()
            dialog.deleteLater()
    with usage.Lease(settings.db_path, exclusive=True, timeout=0):
        pass


@pytest.mark.parametrize("stage", ["welcome", "engine"])
def test_interrupted_handoff_releases_the_session_while_the_exception_is_live(settings, app, monkeypatch, stage):
    from emerit.app import qt

    settings = replace(settings, offline_mode=True, jobs_enabled=False, seed_url="")
    prepare_database(settings)
    interrupt = KeyboardInterrupt()

    def received(value, *, session):
        session.lease = usage.Lease(value.db_path)
        if stage == "welcome":
            raise interrupt
        return first_launch.FlowOutcome("saved", effective_settings=value)

    def interrupted(self):
        with pytest.raises(usage.LeaseBusy):
            usage.Lease(settings.db_path, exclusive=True, timeout=0)
        raise interrupt

    monkeypatch.setattr(welcome_qt, "run_first_launch", received)
    monkeypatch.setattr(qt.AppEngine, "start", interrupted)
    with pytest.raises(KeyboardInterrupt) as caught:
        qt.run_ui(settings, enable_journal=False, enable_eddn=False)
    assert caught.value is interrupt and interrupt.__traceback__ is not None
    with usage.Lease(settings.db_path, exclusive=True, timeout=0):
        pass


def test_start_commits_the_whole_choice_before_returning_saved(settings, app):
    settings = replace(settings, seed_url="")
    session, dialog = dialog_for(settings)
    try:
        dialog.faction_edit.setText("Example Squadron")
        dialog._next()
        assert dialog.stack.currentIndex() == dialog.ACTIVITIES and not dialog._seed_checked
        dialog._next()
        drain(app, dialog)
        dialog._save()
        dialog._save()  # A double gesture cannot submit a second owned transaction.
        drain(app, dialog)
        finish_ready_here(dialog, session)
        assert session.outcome.kind == "saved"
        assert session.lease is not None and not session.lease.closed
        conn = db.connect_readonly(settings.db_path)
        try:
            assert repo.get_meta(conn, "ui:power") == "Aisling Duval"
            assert repo.get_meta(conn, "squadron:faction") == "Example Squadron"
            assert repo.get_meta(conn, "ui:welcomed") == __version__
        finally:
            conn.close()
    finally:
        session.close()
        dialog.deleteLater()


@pytest.mark.parametrize("commit_state", ["unknown", "confirmed", "not_attempted"])
def test_fatal_save_has_only_the_close_exit(settings, app, monkeypatch, commit_state):
    settings = replace(settings, seed_url="")
    monkeypatch.setattr(
        first_launch,
        "save_initial_choices",
        lambda *a, **kw: SimpleNamespace(state="fatal", commit_state=commit_state),
    )
    session, dialog = dialog_for(settings)
    try:
        dialog._next()
        assert dialog.stack.currentIndex() == dialog.ACTIVITIES and not dialog._seed_checked
        dialog._next()
        drain(app, dialog)
        dialog._save()
        drain(app, dialog)
        assert dialog._fatal
        assert dialog.close_button.isEnabled()
        assert dialog.start_button.isHidden() and dialog.later_button.isHidden()
        assert dialog.back_button.isHidden() and not dialog.power_box.isEnabled()
        assert "Ferme Emerit" in dialog.status.text()
        dialog._close_fatal()
        assert session.outcome.kind == "close"
    finally:
        session.close()
        dialog.deleteLater()


def test_safe_retry_keeps_the_same_attempt_and_date(settings, app, monkeypatch):
    settings = replace(settings, seed_url="")
    seen = []
    attempt = SimpleNamespace(context=None, baseline=())

    def save(*args, **kwargs):
        seen.append(kwargs)
        attempt.context = kwargs["expected_context"]
        attempt.baseline = kwargs["expected_fields"]
        return SimpleNamespace(state="safe_failure", attempt=attempt, reason="")

    monkeypatch.setattr(first_launch, "save_initial_choices", save)
    session, dialog = dialog_for(settings)
    try:
        dialog._next()
        assert dialog.stack.currentIndex() == dialog.ACTIVITIES and not dialog._seed_checked
        dialog._next()
        drain(app, dialog)
        dialog._save()
        drain(app, dialog)
        assert dialog.start_button.isEnabled() and not dialog._fatal
        dialog._save()
        drain(app, dialog)
        assert len(seen) == 2
        assert seen[0]["now"] == seen[1]["now"] == NOW
        assert seen[0]["retry_attempt"] is None
        assert seen[1]["retry_attempt"] is attempt
        assert seen[0]["expected_context"] is seen[1]["expected_context"]
    finally:
        session.close()
        dialog.deleteLater()


def test_cancel_stays_on_seed_page_and_late_installation_is_not_erased(settings, app, monkeypatch):
    settings = replace(settings, seed_url="https://allira.space/seed.json")
    release = threading.Event()
    entered = threading.Event()
    manifest = object()
    monkeypatch.setattr(seed, "offer_wanted", lambda path: True)
    monkeypatch.setattr(seed, "automatic_offer_status", lambda s: SimpleNamespace(state="eligible"))

    def fetch(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return manifest

    monkeypatch.setattr(seed, "fetch", fetch)
    session, dialog = dialog_for(settings)
    try:
        dialog.faction_edit.setText("Draft faction")
        dialog._next()
        assert dialog.stack.currentIndex() == dialog.ACTIVITIES and not dialog._seed_checked
        dialog._next()
        drain(app, dialog)
        dialog.seed_page.start()
        assert entered.wait(5)
        dialog.reject()  # Cooperative cancellation; it must not abandon the outer draft.
        assert dialog.seed_page.cancelled and session.outcome is None
        assert not dialog.later_button.isEnabled()
        release.set()
        drain(app, dialog)
        assert dialog._seed_ready and session.seed_effect == "installed"
        assert dialog.seed_page.result_manifest is manifest
        assert dialog.stack.currentIndex() == dialog.SEED and dialog.faction_edit.text() == "Draft faction"
        dialog._back()
        dialog._next()
        assert dialog._seed_ready and not dialog.seed_page.download.isEnabled()
        dialog.reject()
        assert session.outcome.kind == "later" and session.outcome.seed_effect == "installed"
    finally:
        release.set()
        drain(app, dialog)
        session.close()
        dialog.deleteLater()


def test_cancel_without_installation_keeps_the_form_and_does_not_decline(settings, app, monkeypatch):
    settings = replace(settings, seed_url="https://allira.space/seed.json")
    entered, release = threading.Event(), threading.Event()
    declined = []
    monkeypatch.setattr(seed, "offer_wanted", lambda path: True)
    monkeypatch.setattr(seed, "automatic_offer_status", lambda s: SimpleNamespace(state="eligible"))
    monkeypatch.setattr(seed, "decline", lambda s: declined.append(True))

    def fetch(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        kwargs["progress"]("download", 10, 100)
        raise AssertionError("The progress callback must observe cancellation")

    monkeypatch.setattr(seed, "fetch", fetch)
    session, dialog = dialog_for(settings)
    try:
        dialog._next()
        assert dialog.stack.currentIndex() == dialog.ACTIVITIES and not dialog._seed_checked
        dialog._next()
        drain(app, dialog)
        dialog.seed_page.start()
        assert entered.wait(5)
        dialog.seed_page.reject()
        release.set()
        drain(app, dialog)
        assert dialog.seed_page.cancelled and not dialog._seed_ready
        assert dialog.seed_page.download.isEnabled() and dialog.seed_page.skip.isEnabled()
        assert session.outcome is None and not declined
        dialog._continue_without()
        drain(app, dialog)
        assert dialog._seed_ready and not declined
        dialog.reject()
        assert session.outcome.seed_effect == "none"
    finally:
        release.set()
        drain(app, dialog)
        session.close()
        dialog.deleteLater()


def test_unknown_probe_starts_no_new_seed_reader_or_dialog(settings, app, monkeypatch):
    monkeypatch.setattr(first_launch, "capture_context", lambda *a, **k: object())
    monkeypatch.setattr(
        first_launch, "read_startup_facts", lambda *a, **k: SimpleNamespace(snapshot=SimpleNamespace(state="unknown"))
    )
    monkeypatch.setattr(welcome_qt, "offer_seed", lambda *a: pytest.fail("Unknown is not a seed admission"))
    monkeypatch.setattr(welcome_qt, "FirstLaunchDialog", lambda *a: pytest.fail("Unknown is not a first launch"))
    session = welcome_qt.FirstLaunchSession(settings)
    try:
        result = welcome_qt.run_first_launch(settings, session=session)
        assert result.kind == "not_presented" and result.reason == "probe_unknown"
    finally:
        session.close()


def test_received_welcomed_marker_keeps_the_normal_seed_owner(settings, app, monkeypatch):
    field = SimpleNamespace(key="ui:welcomed", present=True, raw="old-version")
    facts_value = SimpleNamespace(snapshot=SimpleNamespace(state="received", fields=(field,)))
    calls = []
    monkeypatch.setattr(first_launch, "capture_context", lambda *a, **k: object())
    monkeypatch.setattr(first_launch, "read_startup_facts", lambda *a, **k: facts_value)
    monkeypatch.setattr(welcome_qt, "offer_seed", lambda s: calls.append(s))
    monkeypatch.setattr(welcome_qt, "FirstLaunchDialog", lambda *a: pytest.fail("Already welcomed"))
    session = welcome_qt.FirstLaunchSession(settings)
    try:
        result = session.run()
        assert result.kind == "not_presented" and result.reason == ""
        assert calls == [settings]
    finally:
        session.close()


def test_session_rejects_a_different_settings_owner(settings, app):
    session = welcome_qt.FirstLaunchSession(settings)
    with pytest.raises(ValueError, match="settings changed"):
        welcome_qt.run_first_launch(replace(settings, power=""), session=session)
    session.close()


def test_a_changed_local_choice_requires_a_new_explicit_confirmation(settings, app):
    settings = replace(settings, seed_url="")
    session, dialog = dialog_for(settings)
    try:
        dialog.faction_edit.setText("My draft")
        dialog._next()
        assert dialog.stack.currentIndex() == dialog.ACTIVITIES and not dialog._seed_checked
        dialog._next()
        drain(app, dialog)
        prepare_database(settings)
        conn = db.connect(settings.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            repo.set_meta(conn, "ui:power", "Zemina Torval")
            repo.set_meta(conn, "squadron:faction", "<b>Changed faction</b>")
            conn.execute("COMMIT")
        finally:
            conn.close()
        dialog._save()
        drain(app, dialog)
        assert session.outcome is None and dialog._save_choices is None
        assert "Zemina Torval" in dialog.changed_facts.text()
        assert "<b>Changed faction</b>" in dialog.changed_facts.text()
        assert "Clique de nouveau" in dialog.status.text()
        assert dialog.power_box.currentData() == "Aisling Duval"
        assert dialog.faction_edit.text() == "My draft"
        conn = db.connect_readonly(settings.db_path)
        try:
            assert repo.get_meta(conn, "ui:power") == "Zemina Torval"
            assert repo.get_meta(conn, "ui:welcomed") is None
        finally:
            conn.close()
        dialog._save()
        drain(app, dialog)
        finish_ready_here(dialog, session)
        assert session.outcome.kind == "saved"
        conn = db.connect_readonly(settings.db_path)
        try:
            assert repo.get_meta(conn, "ui:power") == "Aisling Duval"
            assert repo.get_meta(conn, "squadron:faction") == "My draft"
        finally:
            conn.close()
    finally:
        session.close()
        dialog.deleteLater()


def test_a_decline_failure_restores_the_two_seed_actions(settings, app, monkeypatch):
    settings = replace(settings, seed_url="https://allira.space/seed.json")
    monkeypatch.setattr(seed, "offer_wanted", lambda path: True)
    monkeypatch.setattr(seed, "automatic_offer_status", lambda s: SimpleNamespace(state="eligible"))

    def decline(_settings):
        raise OSError("Synthetic unavailable destination")

    monkeypatch.setattr(seed, "decline", decline)
    session, dialog = dialog_for(settings)
    try:
        dialog._next()
        assert dialog.stack.currentIndex() == dialog.ACTIVITIES and not dialog._seed_checked
        dialog._next()
        drain(app, dialog)
        dialog._continue_without()
        drain(app, dialog)
        assert not dialog._seed_ready and not dialog._fatal
        assert dialog.seed_page.download.isEnabled() and dialog.seed_page.skip.isEnabled()
        assert session.outcome is None and session.seed_effect == "none"
        dialog.reject()
        assert session.outcome.kind == "later"
    finally:
        session.close()
        dialog.deleteLater()


@pytest.mark.parametrize(
    ("kind", "expected_here", "legacy"),
    [("saved", True, False), ("later", True, False), ("not_presented", False, False), ("unknown", True, True)],
)
def test_run_ui_has_one_startup_and_only_the_owned_welcome(settings, app, monkeypatch, kind, expected_here, legacy):
    from PySide6.QtCore import QTimer

    from emerit.app import qt

    events = []

    class Session:
        def __init__(self, value):
            assert value is settings
            self.closed = False
            events.append("session")

        def close(self):
            self.closed = True
            events.append("handoff")

    session = Session(settings)

    def startup_session(value, *, journal_choice_allowed):
        assert value is settings and journal_choice_allowed is False
        return session

    monkeypatch.setattr(qt.welcome_qt, "FirstLaunchSession", startup_session)
    outcome = (
        first_launch.FlowOutcome("not_presented", reason="probe_unknown")
        if kind == "unknown"
        else first_launch.FlowOutcome(kind, effective_settings=settings if kind == "saved" else None)
    )
    monkeypatch.setattr(qt.welcome_qt, "run_first_launch", lambda *a, **kw: outcome)
    monkeypatch.setattr(qt.welcome_qt, "should_welcome", lambda engine: legacy)
    monkeypatch.setattr(qt.lock, "other_app", lambda *a: None)

    class Engine:
        def __init__(self, *args, **kwargs):
            assert kwargs["clock"] is None
            events.append("engine")

        def start(self):
            assert not session.closed
            events.append("start")

        def stop(self):
            events.append("stop")

        def unsubscribe(self, listener):
            pass

    class Window:
        def __init__(self, engine, value, **kwargs):
            assert session.closed
            self.here = SimpleNamespace(refresh_guide=lambda: None)
            self.timer = SimpleNamespace(stop=lambda: None)
            self.pending_installer = None
            self.listener = object()

        def restore_window_state(self):
            pass

        def show(self):
            pass

        def start_opening(self, *, first_launch):
            assert first_launch is expected_here

        def save_before_quit(self):
            pass

        def refresh_candidates(self):
            pass

        def refresh_activity(self):
            pass

        def refresh_context(self, **kwargs):
            QTimer.singleShot(30, app.quit)

        def welcome(self):
            events.append("legacy")

        def _detach_back_filter(self):
            pass

        def stop_views(self):
            pass

    monkeypatch.setattr(qt, "AppEngine", Engine)
    monkeypatch.setattr(qt, "MainWindow", Window)
    assert qt.run_ui(settings, enable_eddn=False, enable_journal=False, chosen_journal_dir=False) == 0
    assert events[:4] == ["session", "engine", "start", "handoff"]
    assert events.count("engine") == events.count("start") == events.count("stop") == 1
    assert events.count("legacy") == int(legacy)


def run_native_first_launch_case(out, *, language: str, width: int, dark: bool, full: bool) -> dict:
    """Observe the owned pre-engine flow with one synthetic database and two controlled seed threads."""
    import hashlib
    import json
    import os
    import socket
    from contextlib import closing
    from pathlib import Path

    os.environ.update(QT_QPA_PLATFORM="offscreen", QT_QPA_FONTDIR="C:/Windows/Fonts", EMERIT_ENV_FILE="")
    from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRect, Qt, QtMsgType, qInstallMessageHandler
    from PySide6.QtGui import QAccessible, QColor, QFont, QPalette, QRawFont, QTextOption
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QLabel, QPushButton

    from emerit import i18n
    from emerit.config import Settings
    from emerit.journal import identity
    from emerit.rules import plan_squadron_change
    from emerit.storage.schema import SCHEMA_VERSION

    assert language in {"fr", "en"} and width in {944, 1520, 1920}
    assert type(full) is bool and type(dark) is bool
    root = Path(__file__).resolve().parents[1]
    assert Path(welcome_qt.__file__).resolve() == root / "src/emerit/app/welcome_qt.py"
    assert Path(first_launch.__file__).resolve() == root / "src/emerit/app/first_launch.py"
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    settings = Settings(
        journal_dir=out / "empty synthetic journals",
        data_dir=out / "data &é",
        power="Aisling Duval",
        seed_url="https://allira.space/seed.json",
        offline_mode=False,
        jobs_enabled=False,
        update_check=False,
        eddn_enabled=False,
    )
    assert not settings.db_path.exists()
    settings.journal_dir.mkdir()
    words = {
        "fr": {
            "data": "Données",
            "next": "Suivant",
            "back": "Retour",
            "start": "Commencer",
            "later": "Plus tard",
            "download": "Télécharger",
            "cancel": "Annuler",
            "without": "Continuer sans",
            "cancelling": "annulation…",
            "close": "Fermer Emerit",
        },
        "en": {
            "data": "Data",
            "next": "Next",
            "back": "Back",
            "start": "Start",
            "later": "Later",
            "download": "Download",
            "cancel": "Cancel",
            "without": "Continue without",
            "cancelling": "cancelling…",
            "close": "Close Emerit",
        },
    }[language]
    app = QApplication.instance() or QApplication([])
    app.setFont(QFont("Segoe UI", 9))
    assert QRawFont.fromFont(app.font()).isValid()
    app.setStyle("Fusion")
    app.setQuitOnLastWindowClosed(False)
    palette = app.palette()
    for role, value in (
        (QPalette.ColorRole.Window, "#20242c" if dark else "#f4f6f8"),
        (QPalette.ColorRole.WindowText, "#eeeeee" if dark else "#202020"),
        (QPalette.ColorRole.Base, "#272b33" if dark else "#ffffff"),
        (QPalette.ColorRole.Text, "#eeeeee" if dark else "#202020"),
        (QPalette.ColorRole.Button, "#303640" if dark else "#e8edf2"),
        (QPalette.ColorRole.ButtonText, "#eeeeee" if dark else "#202020"),
    ):
        palette.setColor(role, QColor(value))
    app.setPalette(palette)
    i18n.install(language)
    monkey = pytest.MonkeyPatch()
    states, pictures, dialogs, sessions, threads = [], {}, [], [], []
    errors, warnings, network, admissions, downloads, progress_cancelled = [], [], [], [], [], []
    releases = [threading.Event(), threading.Event()]
    entered = [threading.Event(), threading.Event()]
    ui_thread = threading.get_ident()
    draft_power, draft_faction = "Zemina Torval", "SYNTHETIC <&é> faction"
    manifest = seed.Manifest(
        SCHEMA_VERSION,
        __version__,
        "2026-10-20T10:00:00Z",
        "2026-10-19T00:00:00Z",
        (0.0, 0.0, 0.0),
        1.0,
        0,
        0,
        0,
        0,
        0,
        "0" * 64,
    )

    def no_network(*_args, **_kwargs):
        network.append(True)
        raise AssertionError("The synthetic first-launch flow never accesses the network")

    def no_reader(*_args, **_kwargs):
        raise AssertionError("Configured power never reads real journals")

    def qt_message(kind, _context, message):
        (errors if kind in {QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg} else warnings).append(message)

    def settle():
        for _ in range(4):
            app.processEvents()

    def local_meta():
        with closing(db.connect_readonly(settings.db_path)) as conn:
            return {row[0]: row[1] for row in conn.execute("SELECT key,value FROM meta ORDER BY key")}

    def source_count():
        with closing(db.connect_readonly(settings.db_path)) as conn:
            return conn.execute("SELECT count(*) FROM source_requests").fetchone()[0]

    def finish_work(dialog):
        if dialog._worker is not None and dialog._worker not in threads:
            threads.append(dialog._worker)
        if dialog.seed_page._thread is not None and dialog.seed_page._thread not in threads:
            threads.append(dialog.seed_page._thread)
        drain(app, dialog)
        if dialog._worker is not None:
            assert not dialog._worker.is_alive()
        if dialog.seed_page._thread is not None:
            dialog.seed_page._thread.join(1)
            assert not dialog.seed_page._thread.is_alive()
        settle()

    def data_document(dialog):
        value, expected = dialog.data_value, str(settings.data_dir)
        assert value.toPlainText() == expected and value.isReadOnly()
        assert value.focusPolicy() == Qt.FocusPolicy.NoFocus and value.tabChangesFocus()
        assert value.wordWrapMode() == QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere
        accessible = QAccessible.queryAccessibleInterface(value)
        assert accessible is not None and accessible.text(QAccessible.Text.Name) == words["data"]
        assert accessible.state().readOnly and accessible.text(QAccessible.Text.Value) == expected
        document, viewport = value.document(), value.viewport()
        size = document.documentLayout().documentSize()
        assert size.height() <= viewport.height() + 2 and size.width() <= viewport.width() + 2
        assert value.horizontalScrollBar().maximum() == value.verticalScrollBar().maximum() == 0
        lines, block = [], document.begin()
        while block.isValid():
            layout = block.layout()
            for index in range(layout.lineCount()):
                line = layout.lineAt(index)
                rect = line.rect().translated(layout.position())
                assert line.naturalTextWidth() <= line.width() + 2
                assert rect.left() >= -2 and rect.top() >= -2
                assert rect.right() <= viewport.width() + 2 and rect.bottom() <= viewport.height() + 2
                lines.append([rect.x(), rect.y(), rect.width(), rect.height(), line.naturalTextWidth()])
            block = block.next()
        assert lines
        value.selectAll()
        value.copy()
        assert app.clipboard().text() == expected
        QTest.keyClicks(value, "must not be written")
        assert value.toPlainText() == expected
        cursor = value.textCursor()
        cursor.clearSelection()
        value.setTextCursor(cursor)
        return {
            "text": expected,
            "read_only": True,
            "copy_exact": True,
            "no_focus": True,
            "accessible_name": accessible.text(QAccessible.Text.Name),
            "accessible_value": accessible.text(QAccessible.Text.Value),
            "accessible_read_only": accessible.state().readOnly,
            "document": [size.width(), size.height()],
            "viewport": [viewport.width(), viewport.height()],
            "lines": lines,
        }

    def fit(dialog):
        rectangles = []
        for label in dialog.findChildren(QLabel):
            if not label.isVisible() or not label.text():
                continue
            area = label.contentsRect()
            flags = Qt.TextFlag.TextWordWrap if label.wordWrap() else Qt.TextFlag.TextSingleLine
            needed = label.fontMetrics().boundingRect(QRect(0, 0, area.width(), 10000), flags, label.text())
            assert needed.height() <= area.height() + 2 and needed.width() <= area.width() + 2
            rect = QRect(label.mapTo(dialog, QPoint(0, 0)), label.size())
            assert dialog.rect().contains(rect)
            assert all(not rect.intersects(previous) for previous in rectangles)
            rectangles.append(rect)
        for button in dialog.findChildren(QPushButton):
            if not button.isVisible():
                continue
            rect = QRect(button.mapTo(dialog, QPoint(0, 0)), button.size())
            assert dialog.rect().contains(rect) and all(not rect.intersects(label) for label in rectangles)
            assert button.fontMetrics().horizontalAdvance(button.text().replace("&", "")) <= button.width() + 2
        if not dialog.data_value.isVisible():
            return None
        info = data_document(dialog)
        rect = QRect(dialog.data_value.mapTo(dialog, QPoint(0, 0)), dialog.data_value.size())
        assert dialog.rect().contains(rect) and all(not rect.intersects(label) for label in rectangles)
        for widget in (dialog.power_box, dialog.faction_edit):
            other = QRect(widget.mapTo(dialog, QPoint(0, 0)), widget.size())
            assert dialog.rect().contains(other) and not other.intersects(rect)
        return info

    def capture(dialog, key):
        settle()
        document = fit(dialog)
        path = out / (key + ".png")
        assert dialog.grab().save(str(path))
        pictures[key] = {
            "path": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "geometry": {
                "dialog": [dialog.width(), dialog.height()],
                "data": list(dialog.data_value.geometry().getRect()),
            },
            "font": app.font().family(),
            "font_points": app.font().pointSizeF(),
            "data_document": document,
            "selected_power": dialog.power_box.currentData(),
            "draft_faction": dialog.faction_edit.text(),
            "status": dialog.status.text(),
            "seed_status": dialog.seed_page.status.text(),
            "buttons": {
                button.text(): button.isEnabled() for button in dialog.findChildren(QPushButton) if button.isVisible()
            },
        }

    def acquire_facts(session):
        received = []

        def work():
            context = first_launch.capture_context(settings, owner=id(session), serial=0)
            received.append(first_launch.read_startup_facts(settings, context, stopped=session.stopped.is_set))

        worker = threading.Thread(target=work, name="synthetic-native-first-launch-facts")
        threads.append(worker)
        worker.start()
        worker.join(10)
        assert not worker.is_alive() and len(received) == 1
        facts_value = received[0]
        assert facts_value.snapshot.state == "received"
        assert len(facts_value.snapshot.fields) == len(first_launch.CHOICE_KEYS) and facts_value.power_candidate in {
            "Aisling Duval",
            draft_power,
        }
        return facts_value

    def new_dialog():
        session = welcome_qt.FirstLaunchSession(settings)
        sessions.append(session)
        dialog = welcome_qt.FirstLaunchDialog(session, acquire_facts(session), clock=lambda: NOW)
        dialogs.append(dialog)
        dialog.resize(width, 600)
        dialog.show()
        settle()
        assert dialog.stack.currentIndex() == dialog.WELCOME and not dialog._seed_checked
        QTest.mouseClick(dialog.next_button, Qt.MouseButton.LeftButton)
        assert dialog.stack.currentIndex() == dialog.GAME and not dialog._seed_checked
        QTest.mouseClick(dialog.next_button, Qt.MouseButton.LeftButton)
        assert dialog.stack.currentIndex() == dialog.CHOICES and not dialog._seed_checked
        return session, dialog

    original_offer, original_admission = seed.offer_wanted, seed.automatic_offer_status

    def offer(path):
        assert path == settings.db_path and threading.get_ident() != ui_thread
        admissions.append(("offer", threading.get_ident()))
        return original_offer(path)

    def admission(value):
        assert value is settings and threading.get_ident() != ui_thread
        admissions.append(("admission", threading.get_ident()))
        return original_admission(value)

    def fetch(value, url, **kwargs):
        index = len(downloads)
        assert index < 2 and value is settings and url == settings.seed_url
        assert kwargs["force"] is True and kwargs["automatic_offer"] is True
        assert threading.get_ident() != ui_thread
        downloads.append(threading.get_ident())
        kwargs["progress"]("download", 10_000_000, 100_000_000)
        entered[index].set()
        assert releases[index].wait(10)
        if index == 0:
            try:
                kwargs["progress"]("download", 20_000_000, 100_000_000)
            except seed.SeedError:
                progress_cancelled.append(True)
                raise
            raise AssertionError("The cancelled real callback must stop this attempt")
        # Model an already-acquired installation: a late real Manifest outranks cancellation.
        with closing(db.connect(settings.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            repo.set_meta(conn, seed.INSTALLED_META_KEY, manifest.built_at)
            conn.execute("COMMIT")
        return manifest

    previous_handler = qInstallMessageHandler(qt_message)
    try:
        monkey.setattr(repo, "now_iso", lambda: "2026-10-20T10:00:00Z")
        monkey.setattr(seed, "HttpClient", no_network)
        monkey.setattr(socket, "socket", no_network)
        monkey.setattr(socket, "create_connection", no_network)
        monkey.setattr(identity, "pledged_power", no_reader)
        monkey.setattr(seed, "offer_wanted", offer)
        monkey.setattr(seed, "automatic_offer_status", admission)
        monkey.setattr(seed, "fetch", fetch)
        prepare_database(settings)
        assert source_count() == 0
        session, dialog = new_dialog()
        assert all(not field.present for field in dialog.facts.snapshot.fields)
        dialog.power_box.setCurrentIndex(dialog.power_box.findData(draft_power))
        dialog.faction_edit.setText(draft_faction)
        assert dialog.next_button.text() == words["next"] and dialog.next_button.isEnabled()
        assert dialog.later_button.text() == words["later"] and dialog.later_button.isEnabled()
        assert dialog.start_button.isHidden() and dialog.back_button.isHidden() and dialog.close_button.isHidden()
        if full:
            dialog.resize(640, 600)
            settle()
            assert (dialog.width(), dialog.height()) == (640, 600)
            fit(dialog)
            dialog.activateWindow()
            dialog.power_box.setFocus(Qt.FocusReason.TabFocusReason)
            settle()
            assert dialog.power_box.hasFocus()
            QTest.keyClick(dialog.power_box, Qt.Key.Key_Tab)
            assert dialog.faction_edit.hasFocus()
            QTest.keyClick(dialog.faction_edit, Qt.Key.Key_Backtab)
            assert dialog.power_box.hasFocus()
            dialog.resize(width, 600)
            settle()
            states.extend(["minimum_640_by_600_whole_document_and_labels", "real_tab_and_backtab_without_data_stop"])
        capture(dialog, "form")
        states.append("opaque_readonly_accessible_form_draft_and_buttons")
        QTest.mouseClick(dialog.next_button, Qt.MouseButton.LeftButton)
        assert dialog.stack.currentIndex() == dialog.ACTIVITIES and not dialog._seed_checked
        QTest.mouseClick(dialog.next_button, Qt.MouseButton.LeftButton)
        finish_work(dialog)
        assert dialog._seed_checked and dialog._seed_admitted and not dialog._seed_ready
        assert len(admissions) == 2 and [item[0] for item in admissions] == ["offer", "admission"]
        assert dialog.stack.currentIndex() == dialog.SEED and not dialog.start_button.isEnabled()
        assert dialog.back_button.text() == words["back"] and dialog.back_button.isEnabled()
        assert dialog.seed_page.download.text() == words["download"] and dialog.seed_page.download.isEnabled()
        assert dialog.seed_page.skip.text() == words["without"] and dialog.seed_page.skip.isEnabled()
        capture(dialog, "seed")
        states.append("real_off_ui_admission_before_embedded_seed_idle")
        for index in range(2):
            QTest.mouseClick(dialog.seed_page.download, Qt.MouseButton.LeftButton)
            worker = dialog.seed_page._thread
            assert worker is not None
            threads.append(worker)
            assert entered[index].wait(5) and worker.is_alive()
            assert dialog.seed_page.skip.text() == words["cancel"] and dialog.seed_page.skip.isEnabled()
            assert not dialog.later_button.isEnabled() and not dialog.start_button.isEnabled()
            QTest.mouseClick(dialog.seed_page.skip, Qt.MouseButton.LeftButton)
            assert dialog.seed_page.cancelled and worker.is_alive() and session.outcome is None
            dialog.seed_page.start()
            assert dialog.seed_page._thread is worker and len(downloads) == index + 1
            for _ in range(4):
                dialog.seed_page._poll()
                assert dialog.seed_page.status.text() == words["cancelling"]
            assert not dialog.seed_page.skip.isEnabled()
            releases[index].set()
            finish_work(dialog)
            assert dialog.faction_edit.text() == draft_faction and dialog.power_box.currentData() == draft_power
            assert session.outcome is None and dialog.isVisible()
            if index == 0:
                assert progress_cancelled == [True] and dialog.seed_page.result_manifest is None
                assert not dialog._seed_ready and dialog.seed_page.download.isEnabled()
                assert seed.INSTALLED_META_KEY not in local_meta() and seed.DECLINED_META_KEY not in local_meta()
                states.append("cancel_waits_for_owned_thread_and_real_progress_exception_keeps_draft")
            else:
                assert dialog.seed_page.result_manifest is manifest and dialog._seed_ready
                assert session.seed_effect == "installed" and not dialog.seed_page.download.isEnabled()
                assert local_meta()[seed.INSTALLED_META_KEY] == manifest.built_at
                states.append("retry_late_real_manifest_has_priority_over_cancellation")
        prior = len(admissions), len(downloads)
        QTest.mouseClick(dialog.back_button, Qt.MouseButton.LeftButton)
        assert dialog.stack.currentIndex() == dialog.ACTIVITIES and dialog.faction_edit.text() == draft_faction
        QTest.mouseClick(dialog.next_button, Qt.MouseButton.LeftButton)
        assert dialog.stack.currentIndex() == dialog.SEED and (len(admissions), len(downloads)) == prior
        assert dialog._seed_ready and dialog.start_button.isEnabled()
        states.append("back_next_keeps_draft_and_acquired_seed_without_another_fetch")
        if full:
            with closing(db.connect(settings.db_path)) as conn:
                conn.execute("BEGIN IMMEDIATE")
                repo.set_meta(conn, "ui:power", "Aisling Duval")
                repo.set_meta(conn, "squadron:faction", "<b>CHANGED &é</b>")
                conn.execute("COMMIT")
            changed = local_meta()
            save_calls = []
            real_save = first_launch.save_initial_choices

            def observed_save(*args, **kwargs):
                save_calls.append(kwargs)
                return real_save(*args, **kwargs)

            monkey.setattr(first_launch, "save_initial_choices", observed_save)
            QTest.mouseClick(dialog.start_button, Qt.MouseButton.LeftButton)
            finish_work(dialog)
            assert not save_calls and local_meta() == changed and session.outcome is None
            assert dialog.changed_facts.isVisible() and dialog.changed_facts.textFormat() == Qt.TextFormat.PlainText
            assert "<b>CHANGED &é</b>" in dialog.changed_facts.text()
            assert dialog._save_choices is None and dialog.faction_edit.text() == draft_faction
            assert dialog.power_box.currentData() == draft_power and dialog.start_button.isEnabled()
            fit(dialog)
            states.append("intervening_three_field_change_needs_new_explicit_confirmation_without_write")
            attempts = []

            def safe_save(_settings, choices, **kwargs):
                assert _settings is settings and threading.get_ident() != ui_thread
                with closing(db.connect_readonly(settings.db_path)) as conn:
                    current = repo.squadron_state(conn)
                if not attempts:
                    keys = tuple(
                        dict.fromkeys(
                            (
                                *first_launch.CHOICE_KEYS,
                                *repo.SQUADRON_META_KEYS.values(),
                                repo.SQUADRON_HISTORY_META_KEY,
                            )
                        )
                    )
                    values = local_meta()
                    baseline = tuple(
                        first_launch.MetaField(key, key in values, "text" if key in values else None, values.get(key))
                        for key in keys
                    )
                    attempt = first_launch.InitialAttempt(
                        kwargs["expected_context"],
                        baseline,
                        choices,
                        kwargs["now"],
                        plan_squadron_change(current, {"faction": choices.faction}, kwargs["now"]),
                    )
                else:
                    attempt = attempts[0][1]
                    assert kwargs["retry_attempt"] is attempt
                    assert kwargs["expected_context"] is attempts[0][0]["expected_context"]
                    assert kwargs["expected_fields"] == attempt.baseline
                attempts.append((kwargs, attempt))
                return first_launch.InitialSaveResult(
                    "safe_failure", "not_attempted", "confirmed", True, attempt, None, ""
                )

            monkey.setattr(first_launch, "save_initial_choices", safe_save)
            for _ in range(2):
                QTest.mouseClick(dialog.start_button, Qt.MouseButton.LeftButton)
                finish_work(dialog)
                assert dialog.start_button.isEnabled() and not dialog._fatal and session.outcome is None
                assert local_meta() == changed and dialog.faction_edit.text() == draft_faction
                fit(dialog)
            assert len(attempts) == 2 and attempts[0][0]["now"] == attempts[1][0]["now"] == NOW
            assert attempts[0][0]["retry_attempt"] is None
            states.append("safe_failure_retains_draft_and_same_confirmed_attempt_date_on_retry")
        before_later = local_meta()
        QTest.mouseClick(dialog.later_button, Qt.MouseButton.LeftButton)
        assert session.outcome.kind == "later" and session.outcome.seed_effect == "installed"
        assert not dialog.isVisible() and local_meta() == before_later
        assert "ui:welcomed" not in before_later and seed.DECLINED_META_KEY not in before_later
        session.close()
        states.append("later_preserves_acquired_seed_and_does_not_save_draft_or_decline")
        if full:
            fatal_session, fatal_dialog = new_dialog()
            QTest.mouseClick(fatal_dialog.next_button, Qt.MouseButton.LeftButton)
            assert fatal_dialog.stack.currentIndex() == fatal_dialog.ACTIVITIES and not fatal_dialog._seed_checked
            QTest.mouseClick(fatal_dialog.next_button, Qt.MouseButton.LeftButton)
            finish_work(fatal_dialog)
            assert fatal_dialog._seed_ready

            def fatal_save(*_args, **_kwargs):
                return first_launch.InitialSaveResult("fatal", "unknown", "confirmed", True, None, None, "")

            monkey.setattr(first_launch, "save_initial_choices", fatal_save)
            before_fatal = local_meta()
            QTest.mouseClick(fatal_dialog.start_button, Qt.MouseButton.LeftButton)
            finish_work(fatal_dialog)
            assert fatal_dialog._fatal and fatal_dialog.close_button.isEnabled()
            assert fatal_dialog.close_button.text() == words["close"]
            assert fatal_dialog.start_button.isHidden() and fatal_dialog.later_button.isHidden()
            assert fatal_dialog.back_button.isHidden() and fatal_dialog.next_button.isHidden()
            assert not fatal_dialog.power_box.isEnabled() and not fatal_dialog.faction_edit.isEnabled()
            assert not fatal_dialog.seed_page.download.isEnabled() and not fatal_dialog.seed_page.skip.isEnabled()
            fit(fatal_dialog)
            QTest.mouseClick(fatal_dialog.close_button, Qt.MouseButton.LeftButton)
            assert fatal_session.outcome.kind == "close" and not fatal_dialog.isVisible()
            assert local_meta() == before_fatal and len(downloads) == 2
            states.append("indeterminate_commit_has_only_close_and_no_engine_or_live_retry")
    finally:
        for release in releases:
            release.set()
        for worker in threads:
            worker.join(10)
        for dialog in reversed(dialogs):
            if not any(worker.is_alive() for worker in threads):
                if dialog._busy or dialog.seed_page.timer.isActive():
                    finish_work(dialog)
                dialog.poll_timer.stop()
                dialog.seed_page.timer.stop()
                dialog.hide()
                dialog.deleteLater()
        for session in sessions:
            session.close()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        settle()
        monkey.undo()
        i18n.install("fr")
        qInstallMessageHandler(previous_handler)
    assert all(not worker.is_alive() for worker in threads)
    assert not errors and not network and set(pictures) == {"form", "seed"}
    assert source_count() == 0
    result = {
        "passed": True,
        "pid": os.getpid(),
        "language": language,
        "width": width,
        "dark": dark,
        "full_prototype_states": full,
        "primary": "form",
        "states": states,
        "images": pictures,
        "threads_terminated": True,
        "source_requests": 0,
        "qt_warnings": warnings,
        "qt_critical_errors": errors,
        "qt_warning_qualification": [
            {
                "message": message,
                "qualification": (
                    "offscreen platform limitation"
                    if message
                    in {
                        "This plugin does not support propagateSizeHints()",
                        "This plugin does not support raise()",
                    }
                    else "unclassified; Root review required"
                ),
            }
            for message in warnings
        ],
        "admission_calls": len(admissions),
        "download_calls": len(downloads),
        "owned_thread_count": len(set(threads)),
        "scope": "Owned synthetic first-launch draft/admission/cancel/retry/Later only; controlled download, no Engine, "
        "real journals, network, global OS focus, ETA, intention or complete five-step assistant certificate.",
    }
    (out / "receipt.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


@pytest.mark.parametrize("offline", [True, False])
def test_first_launch_accepts_a_local_catalogue_with_no_network_request(settings, tmp_path, app, monkeypatch, offline):
    from contextlib import closing

    from tests.test_seed import _published

    manifest, _ = _published(settings, tmp_path)
    cfg = replace(settings, data_dir=tmp_path / "new", seed_url="https://allira.space/seed.json", offline_mode=offline)
    monkeypatch.setattr(
        seed, "HttpClient", lambda *_a, **_kw: pytest.fail("Opening a local catalogue needs no network")
    )
    supplied = tmp_path / "out" / seed.MANIFEST_FILE
    choices = iter(["", str(supplied)])
    monkeypatch.setattr(welcome_qt.QFileDialog, "getOpenFileName", lambda *_a: (next(choices), ""))
    session, dialog = dialog_for(cfg)
    try:
        dialog._next()
        dialog._next()
        drain(app, dialog)
        page = dialog.seed_page
        assert page.local_file.isEnabled() and page.download.isHidden() == offline
        page.local_file.click()
        assert page._thread is None and not cfg.db_path.exists()
        page.local_file.click()
        drain(app, dialog)
        assert page.result_manifest == manifest and session.seed_effect == "installed"
        assert not page.local_file.isEnabled() and dialog.start_button.isEnabled()
        with closing(db.connect_readonly(cfg.db_path)) as conn:
            assert repo.get_meta(conn, seed.INSTALLED_META_KEY) == manifest.built_at
            assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
    finally:
        session.close()
        dialog.deleteLater()


def test_cancelling_the_local_copy_keeps_the_setup_and_allows_a_second_attempt(settings, tmp_path, app, monkeypatch):
    from tests.test_seed import _published

    manifest, _ = _published(settings, tmp_path)
    cfg = replace(settings, data_dir=tmp_path / "retry", seed_url="https://allira.space/seed.json", offline_mode=True)
    supplied = tmp_path / "out" / seed.MANIFEST_FILE
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(welcome_qt.QFileDialog, "getOpenFileName", lambda *_: (str(supplied), ""))
    session, dialog = dialog_for(cfg)
    try:
        dialog.faction_edit.setText("Draft faction")
        dialog._next()
        dialog._next()
        drain(app, dialog)
        page = dialog.seed_page
        native = page._progress

        def progress(step, done, total):
            if step == "copy" and not entered.is_set():
                entered.set()
                assert release.wait(10)
            native(step, done, total)

        monkeypatch.setattr(page, "_progress", progress)
        page.local_file.click()
        assert entered.wait(10)
        assert not page.local_file.isEnabled() and not dialog.start_button.isEnabled()
        page.skip.click()
        release.set()
        drain(app, dialog)
        assert page.cancelled and page.result_manifest is None and session.outcome is None
        assert not cfg.db_path.exists() and dialog.faction_edit.text() == "Draft faction"
        page.local_file.click()
        drain(app, dialog)
        assert page.result_manifest == manifest and session.seed_effect == "installed"
    finally:
        release.set()
        drain(app, dialog)
        session.close()
        dialog.deleteLater()
