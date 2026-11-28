# SPDX-License-Identifier: GPL-3.0-or-later
"""Native fleet admission survives role failures, commits and late callbacks."""

import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from emerit import i18n
from emerit.app import qt
from emerit.storage import db
from tests.test_fleet import add, outfit
from tests.test_rare_circuit_reader import _prepare
from tests.test_rare_role_reader import document
from tests.test_ship_roles_engine import Frozen, _store
from tests.test_ship_roles_engine import owner as owner

_APP = None


def _application(monkeypatch):
    global _APP
    monkeypatch.setattr(qt, "datetime", Frozen)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("QT_QPA_FONTDIR", "C:/Windows/Fonts")
    _APP = QApplication.instance() or QApplication([])
    _APP.setFont(QFont("Segoe UI", 9))
    i18n.install("fr")
    return _APP


def _close(main, app):
    main.quitting = True
    main.stop_views()
    main.timer.stop()
    main.coalesce.stop()
    main.close()
    main.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    assert not shiboken6.isValid(main)


def test_role_future_market_packet_stays_hot_while_combat_choice_and_loadout_receive_new_fleet(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    _store(engine, document())
    engine.select_rare_plan_source("role")
    app = _application(monkeypatch)
    fleet_calls, rare_calls = [], []
    fleet_read, rare_read = engine.advice_fleet, engine.rare_circuit_plan

    def observe_fleet(**kwargs):
        fleet_calls.append(kwargs)
        return fleet_read(**kwargs)

    def observe_rare(*args, **kwargs):
        rare_calls.append(kwargs)
        return rare_read(*args, **kwargs)

    monkeypatch.setattr(engine, "advice_fleet", observe_fleet)
    monkeypatch.setattr(engine, "rare_circuit_plan", observe_rare)
    main = qt.MainWindow(engine, settings)
    main.timer.stop()
    try:
        main.open_system(1, "Target", facet="todo", allow_enrichment=False)
        main.show()
        app.processEvents()
        sheet = main.consulted
        before = sheet.rare_circuit._shown
        assert before is not None and len(fleet_calls) == len(rare_calls) == 1
        index = next(i for i, key in enumerate(sheet.fleet_selector._keys) if key is not None)
        sheet.fleet_selector.combo.setCurrentIndex(index)
        app.processEvents()
        assert len(fleet_calls) == 2 and len(rare_calls) == 1
        assert sheet.fleet_selector._snapshot["selected"]["capacity"] == 20
        connection = db.connect(settings.db_path)
        try:
            rows = add(connection, [("Loadout", outfit(capacity=48))], start=10, line_start=10)
        finally:
            connection.close()
        engine.live.feed_rows(rows)
        engine._on_fleet_committed(rows)
        app.processEvents()
        assert sheet.fleet_selector._snapshot["selected"]["capacity"] == 48
        assert len(fleet_calls) == 3 and len(rare_calls) == 1
        engine._job_role_context()
        app.processEvents()
        assert sheet.rare_circuit._shown is before and len(rare_calls) == 1
        with monkeypatch.context() as guard:
            guard.setattr(engine, "_read", lambda: (_ for _ in ()).throw(AssertionError("Hot SQLite read")))
            for _ in range(3):
                sheet.sync_advice_fleet()
                sheet.rare_circuit.sync()
        assert len(fleet_calls) == 3
        assert not any(settings.journal_dir.iterdir())
    finally:
        _close(main, app)


def test_fleet_selection_aba_error_and_shutdown_revoke_old_callbacks_and_keep_last_facts(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    app = _application(monkeypatch)

    class DelayedFleetMain(qt.MainWindow):
        fleet_requests = []

        def _request_view(self, name, compute, apply):
            if name.endswith(":fleet"):
                self.fleet_requests.append((compute, apply))
            else:
                super()._request_view(name, compute, apply)

    main = DelayedFleetMain(engine, settings)
    main.timer.stop()
    try:
        main.open_system(1, "Target", facet="todo", allow_enrichment=False)
        main.show()
        app.processEvents()
        sheet = main.consulted
        compute_a, receive_a = main.fleet_requests.pop()
        old = compute_a()
        key = old["fleet"]["ships"][0]["key"]
        engine.select_estimate_ship(tuple(key))
        app.processEvents()
        compute_b, receive_b = main.fleet_requests.pop()
        middle = compute_b()
        engine.select_estimate_ship(None)
        app.processEvents()
        compute_c, receive_c = main.fleet_requests.pop()
        receive_a(old)
        receive_b(middle)
        assert sheet._fleet_received is None and sheet.fleet_selector._snapshot == {}
        receive_c(compute_c())
        admitted = sheet._fleet_snapshot
        assert sheet.fleet_selector._snapshot is admitted and admitted["selected"]["capacity"] == 20
        engine.select_estimate_ship(tuple(key))
        app.processEvents()
        _compute_error, receive_error = main.fleet_requests.pop()
        receive_error(
            {"request": (sheet._fleet_seq,), "context_stamp": engine.advice_fleet_context_stamp, "error": True}
        )
        assert sheet._fleet_snapshot is admitted and "indisponible" in sheet.fleet_selector.notice.text()
        sheet.sync_advice_fleet()
        assert main.fleet_requests == []
        engine.select_estimate_ship(None)
        app.processEvents()
        compute_late, receive_late = main.fleet_requests.pop()
        late = compute_late()
        sheet.stop_advice_fleet()
        receive_late(late)
        assert sheet._fleet_snapshot is admitted
    finally:
        _close(main, app)
