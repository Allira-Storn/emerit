# SPDX-License-Identifier: GPL-3.0-or-later
"""A Qt window and its worker handle cancellation during navigation with synthetic data."""

from threading import Event
from time import monotonic

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import rare_ship_plan
from emerit.app import engine as engine_module
from emerit.app import qt, rare_circuit_qt
from tests.test_d319_history_route_admission import _seed
from tests.test_rare_circuit_reader import _prepare
from tests.test_ship_roles_engine import Frozen
from tests.test_ship_roles_engine import owner as owner

_APP = None


def _until(app, condition, seconds=10):
    deadline = monotonic() + seconds
    while not condition() and monotonic() < deadline:
        app.processEvents()
        QTest.qWait(5)
    app.processEvents()
    assert condition(), "synthetic window did not reach its expected state"


def _new_window(engine, settings, monkeypatch):
    global _APP
    monkeypatch.setattr(qt, "datetime", Frozen)
    _APP = QApplication.instance() or QApplication([])
    main = qt.MainWindow(engine, settings, background_views=True)
    main.timer.stop()
    main.open_system(1, "Target", facet="todo", allow_enrichment=False)
    main.show()
    return _APP, main, main.consulted.rare_circuit


def _close(app, main, release):
    release.set()
    try:
        main.quitting = True
        main.timer.stop()
        main.coalesce.stop()
        main.stop_views()
        assert main.rare_views is None or not main.rare_views._thread.is_alive()
    finally:
        main.close()
        main.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def _hold_first_discovery(monkeypatch, engine):
    entered, release = Event(), Event()
    original_discovery, original_read = rare_ship_plan._discover_origins, engine.rare_circuit_plan
    entries, outcomes = [], []

    def discovery(*args, **kwargs):
        result = original_discovery(*args, **kwargs)
        if not entered.is_set():
            entered.set()
            if not release.wait(10):
                raise RuntimeError("synthetic phase barrier expired")
        return result

    def read(*args, **kwargs):
        entries.append((args[0], kwargs.get("request"), kwargs.get("cancelled")))
        try:
            result = original_read(*args, **kwargs)
        except Exception as exc:
            outcomes.append(exc)
            raise
        outcomes.append(result)
        return result

    monkeypatch.setattr(rare_ship_plan, "_discover_origins", discovery)
    monkeypatch.setattr(engine, "rare_circuit_plan", read)
    return entered, release, entries, outcomes


def test_real_worker_skips_queued_b_and_accepts_only_current_a(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    entered, release, entries, outcomes = _hold_first_discovery(monkeypatch, engine)
    app, main, controller = _new_window(engine, settings, monkeypatch)
    try:
        _until(app, lambda: entered.is_set() and controller._visible())
        old_a = controller._automatic_cancel
        assert len(entries) == 1 and entries[0][0] == 1 and not old_a.is_set()

        main.open_system(2, "Origin", facet="todo", allow_enrichment=False)
        _until(app, lambda: controller._capture is not None and controller._capture[0] == 2)
        b_signal = controller._automatic_cancel
        assert old_a.is_set() and b_signal is not old_a and not b_signal.is_set()
        name = main.consulted._view("rare_circuit")
        with main.rare_views._lock:
            assert name in main.rare_views._pending

        main.open_system(1, "Target", facet="todo", allow_enrichment=False)
        _until(app, lambda: controller._capture is not None and controller._capture[0] == 1)
        current_a = controller._automatic_cancel
        assert b_signal.is_set() and current_a not in (old_a, b_signal) and not current_a.is_set()
        release.set()
        _until(app, lambda: controller._automatic_received and len(outcomes) >= 2)
        assert [entry[0] for entry in entries] == [1, 1]
        assert isinstance(outcomes[0], engine_module.RareReadCancelled)
        assert isinstance(outcomes[1], dict) and controller._shown.packet == outcomes[1]
        assert controller._shown.packet["address"] == 1 and controller._failed is None
    finally:
        _close(app, main, release)


def test_real_worker_keeps_current_read_through_delay_and_hide(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    entered, release, entries, outcomes = _hold_first_discovery(monkeypatch, engine)
    clock = [100.0]
    monkeypatch.setattr(rare_circuit_qt, "monotonic", lambda: clock[0])
    app, main, controller = _new_window(engine, settings, monkeypatch)
    try:
        _until(app, lambda: entered.is_set() and controller._visible())
        signal = controller._automatic_cancel
        main.tabs.setCurrentWidget(main.strategy_page)
        app.processEvents()
        assert not signal.is_set() and not controller._visible()
        clock[0] += rare_circuit_qt.DELAY_SECONDS + 1
        main.tabs.setCurrentWidget(main.consulted)
        app.processEvents()
        assert controller._visible() and controller._automatic_cancel is signal and not signal.is_set()
        clock[0] += rare_circuit_qt.DELAY_SECONDS + 1
        controller._delay_timeout()
        assert controller._delay_elapsed and not signal.is_set() and len(entries) == 1
        release.set()
        _until(app, lambda: controller._automatic_received and len(outcomes) == 1)
        assert isinstance(outcomes[0], dict) and controller._shown.packet == outcomes[0]
        assert len(entries) == 1 and not signal.is_set()
    finally:
        _close(app, main, release)


@pytest.mark.parametrize("destroy", [False, True])
def test_real_owner_stop_or_destruction_cancels_both_channels_before_join(owner, monkeypatch, destroy):
    engine, settings, _requests = _prepare(owner)
    entered, release, entries, _outcomes = _hold_first_discovery(monkeypatch, engine)
    app, main, controller = _new_window(engine, settings, monkeypatch)
    try:
        _until(app, lambda: entered.is_set() and controller._visible())
        automatic = controller._automatic_cancel
        controller.prepare_history(_seed())
        historical = controller._history_cancel
        assert not automatic.is_set() and not historical.is_set()
        name = main.consulted._view("rare_history_draft")
        with main.rare_views._lock:
            assert name in main.rare_views._pending

        if destroy:
            controller.panel.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()
            assert controller._stopped and automatic.is_set() and historical.is_set()
            release.set()
        else:
            original_stop = main.rare_views.stop
            seen = []

            def guarded_stop(*args, **kwargs):
                assert controller._stopped and automatic.is_set() and historical.is_set()
                seen.append(True)
                release.set()
                return original_stop(*args, **kwargs)

            monkeypatch.setattr(main.rare_views, "stop", guarded_stop)
            main.stop_views()
            assert seen == [True]

        _until(app, lambda: not entries or controller._stopped)
        assert len(entries) == 1, "queued historical read must not touch the engine"
    finally:
        _close(app, main, release)
