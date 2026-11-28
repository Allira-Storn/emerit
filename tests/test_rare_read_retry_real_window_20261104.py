# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic SQLite conflicts through the real rare worker and Qt window."""

from contextlib import closing

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, Qt, QTimer
from PySide6.QtWidgets import QApplication

from emerit import rare_ship_plan
from emerit.app import engine as engine_module
from emerit.app import qt
from emerit.records import MarketItem
from emerit.storage import db, repo
from emerit.storage.writer import Writer
from tests.test_rare_circuit_reader import _prepare
from tests.test_rare_ship_plan import AT
from tests.test_ship_roles_engine import Frozen
from tests.test_ship_roles_engine import owner as owner

_APP = None


def _until(main, condition, description):
    """Wait for Main's native queued deliveries, including its worker's response."""
    if condition():
        return
    loop = QEventLoop()
    watchdog = QTimer(loop)
    watchdog.setSingleShot(True)
    watchdog.timeout.connect(loop.quit)

    def delivered(_kind, _payload):
        if condition():
            loop.quit()

    main.bridge.event.connect(delivered, Qt.ConnectionType.QueuedConnection)
    try:
        watchdog.start(12_000)
        loop.exec()
    finally:
        main.bridge.event.disconnect(delivered)
    assert condition(), description


def _new_window(engine, settings, monkeypatch):
    global _APP
    # The foreign commit in this test is the only mutation during the read.
    with closing(db.connect(settings.db_path)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, "ui:here_oriented", "1")
        conn.commit()
    monkeypatch.setattr(qt, "datetime", Frozen)
    _APP = QApplication.instance() or QApplication([])
    main = qt.MainWindow(engine, settings, background_views=True)
    main.timer.stop()
    main.open_system(1, "Target", facet="todo", allow_enrichment=False)
    main.show()
    return _APP, main, main.consulted.rare_circuit


def _close_window(app, main):
    main.quitting = True
    main.timer.stop()
    main.coalesce.stop()
    main.stop_views()
    assert main.rare_views is None or not main.rare_views._thread.is_alive()
    main.close()
    main.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def _inject_foreign_commits(engine, settings, monkeypatch, count):
    original_load = rare_ship_plan.load
    original_read = engine.rare_circuit_plan
    commits, attempts, outcomes = [], [], []

    def changed(conn, *args, **kwargs):
        result = original_load(conn, *args, **kwargs)
        if kwargs.get("checkpoint") is not None and len(commits) < count:
            writer = db.connect(settings.db_path)
            try:
                writer.execute("BEGIN IMMEDIATE")
                # Each pass creates a different committed row, not a no-op UPDATE.
                repo.set_meta(writer, f"synthetic:rare_retry:{len(commits)}", "committed")
                writer.execute("COMMIT")
                commits.append(True)
            finally:
                writer.close()
        return result

    def observed(*args, **kwargs):
        attempts.append((kwargs.get("request"), kwargs.get("expected_database_identity")))
        try:
            result = original_read(*args, **kwargs)
        except Exception as exc:
            outcomes.append(exc)
            raise
        outcomes.append(result)
        return result

    monkeypatch.setattr(rare_ship_plan, "load", changed)
    monkeypatch.setattr(engine, "rare_circuit_plan", observed)
    return commits, attempts, outcomes


@pytest.mark.parametrize("commit_count", [1, 2])
def test_real_window_retries_one_real_foreign_commit_only(owner, monkeypatch, commit_count):
    engine, settings, _requests = _prepare(owner)
    commits, attempts, outcomes = _inject_foreign_commits(engine, settings, monkeypatch, commit_count)
    app, main, controller = _new_window(engine, settings, monkeypatch)
    try:
        _until(
            main,
            lambda: (
                len(outcomes) == 2
                and (controller._automatic_received if commit_count == 1 else controller._failed == controller._capture)
            ),
            "the window did not receive the result of the second SQLite read",
        )
        assert len(attempts) == 2 and len(commits) == commit_count
        assert attempts[0][0] != attempts[1][0]
        assert attempts[0][1] is None
        assert isinstance(outcomes[0], engine_module.RareReadVersionChanged)
        assert attempts[1][1] == outcomes[0].database_identity
        if commit_count == 1:
            assert isinstance(outcomes[1], dict)
            assert controller._shown is not None and controller._shown.packet == outcomes[1]
            assert controller._shown.packet["plan"]["proposals"]
        else:
            assert isinstance(outcomes[1], engine_module.RareReadVersionChanged)
            assert controller._shown is None
            assert "Lecture locale impossible" in controller.panel.notice.text()
        for _ in range(20):
            controller.sync()
            app.processEvents()
        assert len(attempts) == 2 and len(commits) == commit_count
        assert not any(settings.journal_dir.iterdir())
    finally:
        _close_window(app, main)


def test_real_window_version_retry_readmits_remote_plan_after_foreign_commit(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    with db.connect(settings.db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        repo.record_market_observations(
            conn, 11, AT, None, "synthetic", [MarketItem("soontillrelics", 0, 100, 0, 80)], None
        )
        repo.record_market_observations(
            conn, 10, AT, None, "synthetic", [MarketItem("soontillrelics", 1000, 0, 100, 0)], None
        )
        conn.execute("COMMIT")
    commits, attempts, outcomes = _inject_foreign_commits(engine, settings, monkeypatch, 1)
    original = engine.rare_circuit_plan
    options = []

    def captured(*args, **kwargs):
        options.append(dict(kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(engine, "rare_circuit_plan", captured)
    app, main, controller = _new_window(engine, settings, monkeypatch)
    try:
        _until(main, lambda: len(outcomes) == 2 and controller._automatic_received, "remote plan was not received")
        assert len(commits) == 1 and len(attempts) == 2 and len(options) == 2
        assert isinstance(outcomes[0], engine_module.RareReadVersionChanged)
        assert options[0].get("include_remote") is True and options[1].get("include_remote") is True
        assert options[1]["expected_database_identity"] == outcomes[0].database_identity
        assert options[1]["context_stamp"] == options[0]["context_stamp"]
        assert options[1]["request"][1:] == options[0]["request"][1:]
        assert outcomes[1]["remote_plan"]["best"] is not None
        assert controller._remote_reading == outcomes[1]["remote_plan"]
        for _ in range(20):
            controller.sync()
            app.processEvents()
        assert len(options) == 2
    finally:
        _close_window(app, main)


def test_real_eddn_fence_holds_refusal_until_admissible_notification(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    commits, attempts, outcomes = _inject_foreign_commits(engine, settings, monkeypatch, 1)
    original_guard = engine.rare_eddn_action_admitted
    synthetic_writer = Writer(settings.db_path, flush_interval=0.01)
    terminal, notifications = [], []
    receive = qt.MainWindow.on_engine_event

    def fence_at_first_refusal(stamp):
        if not terminal:
            done = engine._rare_eddn_begin(synthetic_writer)
            assert done is not None
            terminal.append(done)
        return original_guard(stamp)

    def observe(window, kind, payload):
        if (
            kind == "view:consulted:rare_circuit"
            and isinstance(payload, dict)
            and payload.get("retry_database_identity")
        ):
            with monkeypatch.context() as patch:
                patch.setattr(engine, "rare_eddn_action_admitted", fence_at_first_refusal)
                receive(window, kind, payload)
        else:
            receive(window, kind, payload)
        if kind == "rare_eddn":
            notifications.append(engine.rare_eddn_state)

    monkeypatch.setattr(qt.MainWindow, "on_engine_event", observe)
    synthetic_writer.start()
    main = None
    try:
        assert synthetic_writer.wait_ready(5) and synthetic_writer.startup_error is None
        engine.writer = synthetic_writer
        app, main, controller = _new_window(engine, settings, monkeypatch)
        _until(
            main, lambda: bool(terminal) and "pending" in notifications, "Main did not receive the pending EDDN fence"
        )
        assert len(commits) == len(attempts) == len(outcomes) == 1
        assert isinstance(outcomes[0], engine_module.RareReadVersionChanged)
        controller.sync()
        assert len(attempts) == 1 and controller._shown is None

        # Release the actual RAM fence, then let its normal event reach Main.
        terminal[0](False)
        _until(
            main,
            lambda: notifications[-1] == "ready" and controller._automatic_received and len(outcomes) == 2,
            "Main did not readmit the rare plan after the ready EDDN notification",
        )
        assert engine.rare_eddn_state == "ready" and len(attempts) == 2
        assert isinstance(outcomes[1], dict) and controller._shown.packet == outcomes[1]
        assert len(commits) == 1
    finally:
        if terminal:
            terminal[0](False)
        if main is not None:
            _close_window(app, main)
        engine.writer = None
        synthetic_writer.stop()
        assert not synthetic_writer.is_alive()
