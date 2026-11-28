"""Bounded waiting and EDDN recheck use only synthetic rare-loop readings."""

import threading
from time import monotonic

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Slot
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import i18n
from emerit.app import qt, rare_circuit_qt
from emerit.app.qt import Bridge, MainWindow, ViewWorker
from emerit.storage.writer import Writer
from tests.test_d319_history_route_controller_qt import _Sheet
from tests.test_rare_circuit_native_qt import native as native
from tests.test_rare_circuit_native_qt import packet
from tests.test_rare_circuit_reader import _prepare
from tests.test_ship_roles_engine import Frozen
from tests.test_ship_roles_engine import owner as owner


def clock(monkeypatch):
    value = [100.0]
    monkeypatch.setattr(rare_circuit_qt, "monotonic", lambda: value[0])
    return value


def expire(controller, value):
    value[0] += rare_circuit_qt.DELAY_SECONDS + 0.1
    controller._delay_timeout()


def test_delayed_pending_does_not_start_work_and_accepts_matching_late_result(native, monkeypatch):
    _sheet, controller, main, engine = native
    value = clock(monkeypatch)
    controller.sync()
    assert len(main.pending) == 1 and not engine.calls
    expire(controller, value)
    assert "Aucune nouvelle proposition disponible pour le moment" in controller.panel.notice.text()
    assert len(main.pending) == 1 and not engine.calls
    main.finish()
    assert controller._shown is not None and controller._automatic_received
    assert not controller._delay_timer.isActive() and "Calcul du" in controller.panel.notice.text()


def test_prior_packet_is_dated_and_actions_disabled_while_delay_is_visible(native, monkeypatch):
    _sheet, controller, main, engine = native
    value = clock(monkeypatch)
    controller.sync()
    main.finish()
    controller.panel.fold.setChecked(True)
    assert controller.panel.buttons and any(button.isEnabled() for button in controller.panel.buttons)
    old = controller._shown
    engine.rare_circuit_context_stamp = ("session", 1)
    controller.sync()
    expire(controller, value)
    notice = controller.panel.notice.text()
    assert "Aucune nouvelle proposition" in notice and "Résultat précédent du" in notice
    assert "non actualisé" in notice and controller._shown is old
    assert all(not button.isEnabled() for button in controller.panel.buttons)
    assert len(main.pending) == 1


def test_refused_cached_packet_immediately_disables_old_actions(native, monkeypatch):
    _sheet, controller, main, engine = native
    clock(monkeypatch)
    controller.sync()
    main.finish()
    controller.panel.fold.setChecked(True)
    old = controller._shown
    button = controller.panel.buttons[0]
    assert button.isEnabled() and controller._automatic_received
    monkeypatch.setattr(engine, "rare_eddn_action_admitted", lambda _stamp: False, raising=False)
    controller.sync()
    assert controller._shown is old and not controller._automatic_received
    assert "Vérification des données" in controller.panel.notice.text()
    assert "résultat conservé" in controller.panel.notice.text()
    assert all(not item.isEnabled() for item in controller.panel.buttons)
    button.click()
    assert not main.copies and not main.opens and not main.pending


def test_refused_cache_stays_checking_after_delay_even_when_eddn_is_ready(native, monkeypatch):
    _sheet, controller, main, engine = native
    value = clock(monkeypatch)
    controller.sync()
    main.finish()
    old = controller._shown
    monkeypatch.setattr(engine, "rare_eddn_state", "ready", raising=False)
    monkeypatch.setattr(engine, "rare_eddn_action_admitted", lambda _stamp: False, raising=False)
    controller.sync()
    deadline = controller._delay_deadline
    assert controller._delay_key is not None
    value[0] = deadline + 1
    controller._delay_timeout()
    assert controller._shown is old and controller._delay_elapsed
    assert "La vérification des données se prolonge" in controller.panel.notice.text()
    assert not controller._automatic_received and not main.pending
    assert all(not button.isEnabled() for button in controller.panel.buttons)


def test_eddn_epoch_churn_does_not_reset_waiting_and_error_remains_distinct(native, monkeypatch):
    _sheet, controller, main, engine = native
    value = clock(monkeypatch)
    engine.rare_circuit_semantic_key = None
    engine.rare_eddn_state = "pending"
    controller.sync()
    deadline = controller._delay_deadline
    assert controller._delay_key is not None and controller._delay_timer.isActive()
    for epoch in range(1, 8):
        value[0] += 2
        engine.rare_circuit_context_stamp = ("session", epoch)
        controller.sync()
    assert controller._delay_deadline == deadline and controller._delay_key is not None and not main.pending
    value[0] += 2
    controller._delay_timeout()
    assert "La vérification des données se prolonge" in controller.panel.notice.text()
    assert controller._delay_elapsed and not main.pending
    engine.rare_eddn_state = "error"
    controller.sync()
    assert "Lecture locale impossible" in controller.panel.notice.text()
    assert not controller._delay_timer.isActive()


def test_session_ship_change_restarts_visible_wait_without_eddn_or_fleet_restart(native, monkeypatch):
    _sheet, controller, main, engine = native
    value = clock(monkeypatch)
    engine.estimate_ship_stamp = (("ship-a",), 1, 10)
    controller.sync()
    first = controller._delay_deadline
    value[0] += 7
    engine.estimate_ship_stamp = (("ship-a",), 1, 11)
    engine.rare_circuit_context_stamp = ("session", 1)
    controller.sync()
    assert controller._delay_deadline == first
    value[0] += 7
    engine.estimate_ship_stamp = (("ship-b",), 2, 11)
    engine.rare_circuit_context_stamp = ("session", 2)
    controller.sync()
    assert controller._delay_deadline == value[0] + rare_circuit_qt.DELAY_SECONDS
    value[0] += 1.1
    controller._delay_timeout()
    assert not controller._delay_elapsed and "Aucune nouvelle proposition" not in controller.panel.notice.text()
    expire(controller, value)
    assert controller._delay_elapsed and "Aucune nouvelle proposition" in controller.panel.notice.text()
    assert len(main.pending) == 3


def test_future_role_change_restarts_visible_wait_without_eddn_restart(native, monkeypatch):
    _sheet, controller, _main, engine = native
    value = clock(monkeypatch)
    engine.rare_plan_source = "role"
    role = [("received", "future-a")]
    requested = []

    def role_stamp(assignments):
        requested.append(assignments)
        return role[0]

    monkeypatch.setattr(engine, "role_context_stamp", role_stamp, raising=False)
    controller.sync()
    first = controller._delay_deadline
    value[0] += 14
    engine.rare_circuit_context_stamp = ("role", 1)
    controller.sync()
    assert controller._delay_deadline == first
    role[0] = ("received", "future-b")
    engine.rare_circuit_context_stamp = ("role", 2)
    controller.sync()
    assert controller._delay_deadline == value[0] + rare_circuit_qt.DELAY_SECONDS
    value[0] += 1.1
    controller._delay_timeout()
    assert not controller._delay_elapsed and "Aucune nouvelle proposition" not in controller.panel.notice.text()
    expire(controller, value)
    assert controller._delay_elapsed and requested and all(keys == ("rare_goods",) for keys in requested)


def test_navigation_restarts_deadline_and_old_timer_cannot_expire_new_target(native, monkeypatch):
    sheet, controller, main, _engine = native
    value = clock(monkeypatch)
    controller.sync()
    value[0] += 5
    sheet.followed = (2, "Other")
    sheet._document_navigation += 1
    controller.sync()
    assert len(main.pending) == 2
    value[0] += 10.1
    controller._delay_timeout()
    assert not controller._delay_elapsed and "Aucune nouvelle proposition" not in controller.panel.notice.text()
    value[0] += 5
    controller._delay_timeout()
    assert controller._delay_elapsed and "Aucune nouvelle proposition" in controller.panel.notice.text()
    sheet.followed = (1, "Target")
    sheet._document_navigation += 1
    controller.sync()
    assert not controller._delay_elapsed and controller._delay_key[0] == 1


def test_hide_and_reshow_start_a_new_visible_wait(native, monkeypatch):
    sheet, controller, main, _engine = native
    value = clock(monkeypatch)
    controller.sync()
    assert controller._delay_timer.isActive() and len(main.pending) == 1
    value[0] += 5
    sheet.hide()
    QApplication.instance().processEvents()
    assert controller._delay_key is None and not controller._delay_timer.isActive()
    value[0] += 20
    controller._delay_timeout()
    assert not controller._delay_elapsed
    sheet.show()
    QApplication.instance().processEvents()
    controller.sync()
    assert controller._delay_key is not None and not controller._delay_elapsed
    assert "Aucune nouvelle proposition" not in controller.panel.notice.text() and len(main.pending) == 1
    expire(controller, value)
    assert "Aucune nouvelle proposition" in controller.panel.notice.text()


def test_delayed_notice_does_not_replace_active_history(native, monkeypatch):
    _sheet, controller, _main, _engine = native
    value = clock(monkeypatch)
    controller.sync()
    previous = controller.panel.notice.text()
    monkeypatch.setattr(controller, "_history_active", lambda: True)
    expire(controller, value)
    assert controller._delay_key is None and controller.panel.notice.text() == previous
    monkeypatch.setattr(controller, "_history_active", lambda: False)
    controller.sync()
    assert not controller._delay_elapsed and "Aucune nouvelle proposition" not in controller.panel.notice.text()
    expire(controller, value)
    assert "Aucune nouvelle proposition" in controller.panel.notice.text()


def test_guard_refusal_current_ticket_rechecks_changed_source_once(native, monkeypatch):
    _sheet, controller, main, engine = native
    clock(monkeypatch)
    controller.sync()
    _name, compute, receive = main.pending.pop()
    result = compute()
    calls = []

    def begin_transition(_stamp):
        calls.append(True)
        engine.rare_circuit_context_stamp = ("session", 1)
        return False

    monkeypatch.setattr(engine, "rare_eddn_action_admitted", begin_transition, raising=False)
    receive(result)
    assert calls == [True] and controller._shown is None and not main.pending
    monkeypatch.setattr(engine, "rare_eddn_action_admitted", lambda _stamp: True)
    QApplication.instance().processEvents()
    assert len(main.pending) == 1
    main.finish()
    assert controller._shown is not None and controller._shown.packet["context_stamp"] == ("session", 1)
    QApplication.instance().processEvents()
    assert not main.pending


def test_current_packet_with_changed_source_before_final_guard_rechecks_once(native, monkeypatch):
    _sheet, controller, main, engine = native
    clock(monkeypatch)
    controller.sync()
    _name, compute, receive = main.pending.pop()
    result = compute()
    engine.rare_circuit_context_stamp = ("session", 1)
    receive(result)
    assert not main.pending and controller._shown is None
    QApplication.instance().processEvents()
    assert len(main.pending) == 1
    main.finish()
    assert controller._shown.packet["context_stamp"] == ("session", 1)
    QApplication.instance().processEvents()
    assert not main.pending


def test_older_packet_delivered_to_new_callback_never_retries_or_clears_new_ticket(native, monkeypatch):
    _sheet, controller, main, engine = native
    clock(monkeypatch)
    controller.sync()
    _name, compute_a, _receive_a = main.pending.pop()
    result_a = compute_a()
    engine.rare_circuit_context_stamp = ("session", 1)
    controller.sync()
    _name, compute_b, receive_b = main.pending.pop()
    pending = controller._pending
    receive_b(result_a)
    QApplication.instance().processEvents()
    assert controller._pending == pending and controller._shown is None and not main.pending
    receive_b(compute_b())
    assert controller._automatic_received and controller._shown.packet["context_stamp"] == ("session", 1)


def test_cached_packet_refused_during_context_change_rechecks_without_stale_actions(native, monkeypatch):
    _sheet, controller, main, engine = native
    clock(monkeypatch)
    controller.sync()
    main.finish()
    old = controller._shown

    def begin_transition(_stamp):
        engine.rare_circuit_context_stamp = ("session", 1)
        return False

    monkeypatch.setattr(engine, "rare_eddn_action_admitted", begin_transition, raising=False)
    controller.sync()
    assert controller._shown is old and not controller._automatic_received
    monkeypatch.setattr(engine, "rare_eddn_action_admitted", lambda _stamp: True)
    QApplication.instance().processEvents()
    assert controller._capture[2] == ("session", 1)
    assert len(main.pending) == 1
    main.finish()
    assert controller._shown is not None and controller._automatic_received


def test_guard_refusal_without_source_change_does_not_retry_or_recurse(native, monkeypatch):
    _sheet, controller, main, engine = native
    value = clock(monkeypatch)
    controller.sync()
    _name, compute, receive = main.pending.pop()
    result = compute()
    monkeypatch.setattr(engine, "rare_eddn_action_admitted", lambda _stamp: False, raising=False)
    receive(result)
    receive(result)
    QApplication.instance().processEvents()
    assert not main.pending and controller._pending == controller._capture
    expire(controller, value)
    assert "Aucune nouvelle proposition" in controller.panel.notice.text()


def test_real_eddn_final_fence_rechecks_new_epoch_once(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    app = QApplication.instance() or QApplication([])
    sheet = _Sheet(engine)
    sheet.show()
    app.processEvents()
    controller = sheet.controller
    writer = Writer(settings.db_path)  # Only the real RAM admission fence is used here.
    original = engine.rare_eddn_action_admitted
    terminal = []
    try:
        controller.sync()
        _name, compute, receive = sheet.main.pending.pop()
        result = compute()
        engine.writer = writer

        def change_epoch_after_prior_checks(stamp):
            done = engine._rare_eddn_begin(writer)
            assert done is not None
            terminal.append(done)
            done(False)
            return original(stamp)

        monkeypatch.setattr(engine, "rare_eddn_action_admitted", change_epoch_after_prior_checks)
        receive(result)
        assert len(terminal) == 1 and controller._shown is None and not sheet.main.pending
        monkeypatch.setattr(engine, "rare_eddn_action_admitted", original)
        app.processEvents()
        assert len(sheet.main.pending) == 1
        engine.writer = None
        sheet.main.finish()
        assert controller._shown is not None and controller._automatic_received
        app.processEvents()
        assert not sheet.main.pending
    finally:
        for done in terminal:
            done(False)
        engine.writer = None
        sheet.close()
        sheet.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_old_ticket_cannot_start_retry_or_clear_new_pending(native, monkeypatch):
    sheet, controller, main, engine = native
    clock(monkeypatch)
    controller.sync()
    _name, old_compute, _old_receive = main.pending.pop()
    old = old_compute()
    sheet._document_navigation += 1
    engine.rare_circuit_context_stamp = ("session", 1)
    controller.sync()
    _name, new_compute, new_receive = main.pending.pop()
    new_receive(old)
    QApplication.instance().processEvents()
    assert controller._pending == controller._capture and not main.pending and controller._shown is None
    new_receive(new_compute())
    assert controller._shown is not None and controller._automatic_received


def test_real_failure_finishes_delay_with_error(native, monkeypatch):
    _sheet, controller, main, engine = native
    value = clock(monkeypatch)
    engine.fail = True
    controller.sync()
    expire(controller, value)
    main.finish()
    assert "Lecture locale impossible" in controller.panel.notice.text() and controller._pending is None
    assert not controller._delay_timer.isActive()


def test_empty_received_plan_finishes_delay_without_fabricated_error(native, monkeypatch):
    _sheet, controller, main, engine = native
    value = clock(monkeypatch)

    def empty(address, *, request, context_stamp, cancelled=None):
        result = packet(request, context_stamp, address)
        result["plan"]["proposals"] = []
        return result

    monkeypatch.setattr(engine, "rare_circuit_plan", empty)
    controller.sync()
    expire(controller, value)
    main.finish()
    assert controller._automatic_received and controller._shown.packet["plan"]["proposals"] == []
    assert (
        not controller._delay_timer.isActive() and "Aucune nouvelle proposition" not in controller.panel.notice.text()
    )


class WorkerHost(QObject):
    """Use the native worker and GUI dispatcher with a synthetic sheet."""

    def __init__(self):
        super().__init__()
        self.bridge = Bridge()
        self.bridge.event.connect(self.on_event)
        self._local_stopping = False
        self._appliers = {}
        self.requests = 0
        self.views = ViewWorker(self._deliver_view, thread_name="synthetic-rare-delay")

    def _request_view(self, name, compute, apply):
        self.requests += 1
        MainWindow._request_view(self, name, compute, apply)

    def _deliver_view(self, name, result):
        MainWindow._deliver_view(self, name, result)

    @Slot(str, object)
    def on_event(self, kind, value):
        MainWindow.on_engine_event(self, kind, value)


def test_blocked_real_worker_has_bounded_notice_then_accepts_late_result(native, monkeypatch):
    sheet, controller, _main, engine = native
    value = clock(monkeypatch)
    entered, release = threading.Event(), threading.Event()
    original = engine.rare_circuit_plan
    host = WorkerHost()
    sheet.main = controller.main = host

    def blocked(*args, **kwargs):
        entered.set()
        if not release.wait(3):
            raise RuntimeError("synthetic worker barrier expired")
        return original(*args, **kwargs)

    monkeypatch.setattr(engine, "rare_circuit_plan", blocked)
    try:
        controller.sync()
        assert entered.wait(2) and host.requests == 1
        expire(controller, value)
        assert "Aucune nouvelle proposition" in controller.panel.notice.text()
        controller.sync()
        assert host.requests == 1 and host.views._thread.is_alive()
        release.set()
        app = QApplication.instance()
        deadline = monotonic() + 3
        while controller._shown is None and monotonic() < deadline:
            app.processEvents()
            QTest.qWait(5)
        assert controller._shown is not None and controller._automatic_received and host.requests == 1
    finally:
        release.set()
        host.views.stop(timeout=3)
        assert not host.views._thread.is_alive()


def test_real_window_tab_hide_and_return_restarts_visible_wait(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    monkeypatch.setattr(qt, "datetime", Frozen)
    value = clock(monkeypatch)
    entered, release = threading.Event(), threading.Event()
    original = engine.rare_circuit_plan

    def blocked(*args, **kwargs):
        entered.set()
        if not release.wait(10):
            raise RuntimeError("synthetic worker barrier expired")
        return original(*args, **kwargs)

    monkeypatch.setattr(engine, "rare_circuit_plan", blocked)
    app = QApplication.instance() or QApplication([])
    main = None
    try:
        main = qt.MainWindow(engine, settings, background_views=True)
        main.timer.stop()
        main.open_system(1, "Target", facet="todo", allow_enrichment=False)
        main.show()
        sheet = main.consulted
        controller = sheet.rare_circuit
        deadline = monotonic() + 6
        while (not controller._visible() or not entered.is_set()) and monotonic() < deadline:
            app.processEvents()
            QTest.qWait(5)
        assert controller._visible() and entered.is_set() and controller._delay_timer.isActive()
        value[0] += 5
        main.tabs.setCurrentWidget(main.strategy_page)
        app.processEvents()
        assert not controller._visible() and controller._delay_key is None
        value[0] += 20
        main.tabs.setCurrentWidget(sheet)
        app.processEvents()
        assert controller._visible() and controller._delay_key is not None and not controller._delay_elapsed
        assert "Aucune nouvelle proposition" not in controller.panel.notice.text()
        expire(controller, value)
        assert "Aucune nouvelle proposition" in controller.panel.notice.text()
    finally:
        release.set()
        if main is not None:
            try:
                main.quitting = True
                main.timer.stop()
                main.coalesce.stop()
                main.stop_views()
                assert main.views is None or not main.views._thread.is_alive()
            finally:
                main.close()
                main.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                app.processEvents()


def test_delay_text_is_translated_after_context_change(native, monkeypatch):
    _sheet, controller, _main, _engine = native
    value = clock(monkeypatch)
    i18n.install("en")
    controller.sync()
    expire(controller, value)
    assert "No new suggestion is available yet." in controller.panel.notice.text()
    i18n.install("fr")
