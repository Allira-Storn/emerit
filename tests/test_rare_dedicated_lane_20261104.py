# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""The real rare reader remains independent of other synthetic view work."""

from threading import Event, current_thread
from time import monotonic

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit.app import qt
from tests.test_rare_circuit_reader import _prepare
from tests.test_ship_roles_engine import Frozen
from tests.test_ship_roles_engine import owner as owner


def pump_until(predicate, timeout=12):
    app = QApplication.instance()
    deadline = monotonic() + timeout
    loop = QEventLoop()
    wake = QTimer(loop)
    wake.timeout.connect(loop.quit)
    wake.start(5)
    try:
        # Native dispatch leaves the Python worker free to validate and deliver its result.
        while not predicate() and monotonic() < deadline:
            loop.exec()
    finally:
        wake.stop()
    app.processEvents()
    return bool(predicate())


@pytest.fixture
def running(owner, monkeypatch):
    engine, settings, requests = _prepare(owner)
    monkeypatch.setattr(qt, "datetime", Frozen)
    app = QApplication.instance() or QApplication([])
    assert app.platformName() == "offscreen"
    main = qt.MainWindow(engine, settings, background_views=True)
    main.timer.stop()
    main.coalesce.stop()
    main.show()
    main.tabs.setCurrentWidget(main.strategy_page)
    app.processEvents()
    releases = []
    try:
        yield main, engine, requests, releases
    finally:
        for release in releases:
            release.set()
        main.quitting = True
        main.timer.stop()
        main.coalesce.stop()
        main.stop_views()
        engine.unsubscribe(main.listener)
        main.close()
        main.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_real_rare_read_finishes_while_general_worker_is_held(running, monkeypatch):
    main, engine, _requests, releases = running
    entered, release = Event(), Event()
    releases.append(release)
    calls = []
    actual = engine.rare_circuit_plan

    def hold_general():
        entered.set()
        assert release.wait(20)

    def read_rare(*args, **kwargs):
        calls.append(current_thread().name)
        return actual(*args, **kwargs)

    monkeypatch.setattr(engine, "rare_circuit_plan", read_rare)
    main._request_view("test:held-general", hold_general, lambda _value: None)
    assert pump_until(entered.is_set)
    main.open_system(1, "Target", facet="todo", allow_enrichment=False)
    control = main.consulted.rare_circuit
    control.sync()
    assert pump_until(lambda: control._automatic_received and control._shown is not None)
    assert control._shown.packet["address"] == 1
    assert control._shown.packet["plan"]["proposals"]
    assert "emerit-rare" in calls
    assert not release.is_set()


def test_old_packet_cannot_complete_new_pending_request(running, monkeypatch):
    main, engine, _requests, releases = running
    first_ready, first_release = Event(), Event()
    second_ready, second_release = Event(), Event()
    releases.extend((first_release, second_release))
    actual = engine.rare_circuit_plan
    observed = []

    def read_rare(address, **kwargs):
        result = actual(address, **kwargs)
        observed.append((address, kwargs["request"], current_thread().name))
        if address == 1 and not first_ready.is_set():
            first_ready.set()
            assert first_release.wait(20)
        elif address == 2 and not second_ready.is_set():
            second_ready.set()
            assert second_release.wait(20)
        return result

    monkeypatch.setattr(engine, "rare_circuit_plan", read_rare)
    main.open_system(1, "Target", facet="todo", allow_enrichment=False)
    control = main.consulted.rare_circuit
    control.sync()
    assert pump_until(first_ready.is_set)
    main.open_system(2, "Origin", facet="todo", allow_enrichment=False)
    control.sync()
    assert control._pending == control._capture
    frame = control._capture
    first_release.set()
    assert pump_until(second_ready.is_set)
    for _ in range(20):
        QApplication.instance().processEvents()
        QTest.qWait(5)
    assert control._pending == control._capture == frame
    assert control._shown is None or control._shown.packet["address"] != 1
    assert not second_release.is_set()
    second_release.set()
    assert pump_until(lambda: control._automatic_received and control._shown is not None)
    assert control._shown.packet["address"] == 2
    assert [item[0] for item in observed if item[0] in (1, 2)] == [1, 2]
    assert all(item[2] == "emerit-rare" for item in observed)


def test_stop_ignores_late_result_and_does_not_claim_to_kill_reader(running, monkeypatch):
    main, engine, _requests, releases = running
    entered, release = Event(), Event()
    releases.append(release)
    actual = engine.rare_circuit_plan

    def read_rare(*args, **kwargs):
        result = actual(*args, **kwargs)
        entered.set()
        assert release.wait(20)
        return result

    monkeypatch.setattr(engine, "rare_circuit_plan", read_rare)
    main.open_system(1, "Target", facet="todo", allow_enrichment=False)
    control = main.consulted.rare_circuit
    control.sync()
    assert pump_until(entered.is_set)
    assert control._shown is None and not control._automatic_received
    worker = main.rare_views
    main.stop_views()
    assert worker._thread.is_alive()
    calls = []
    main._request_rare_view("test:after-stop", lambda: calls.append("compute"), calls.append)
    release.set()
    assert pump_until(lambda: not worker._thread.is_alive())
    for _ in range(20):
        QApplication.instance().processEvents()
        QTest.qWait(5)
    assert control._shown is None and not control._automatic_received
    assert calls == []
