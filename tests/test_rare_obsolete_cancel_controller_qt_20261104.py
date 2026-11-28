# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Superseded rare-loop requests have separate cancellation signals."""

from dataclasses import replace
from threading import Event, Thread

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

from emerit.app.engine import RareReadVersionChanged
from tests.test_d319_history_route_admission import _seed
from tests.test_d319_history_route_controller_qt import native as native
from tests.test_ship_roles_engine import owner as owner


def pump():
    for _ in range(4):
        QApplication.instance().processEvents()


def position(sheet, suffix):
    found = [i for i, entry in enumerate(sheet.main.pending) if entry[0].endswith(suffix)]
    assert len(found) == 1
    return found[0]


def auto_request(sheet, control):
    control._cache.clear()
    sheet._document_navigation += 1
    control.sync()
    return position(sheet, "rare_circuit")


def test_running_a_then_b_then_a_retires_both_earlier_tickets(native, monkeypatch):
    sheet, control, engine, _calls = native
    real = engine.rare_circuit_plan
    started, release = Event(), Event()
    captured, worker_result = [], []

    def read(*args, **kwargs):
        result = real(*args, **kwargs)
        if not captured:
            captured.append(kwargs["cancelled"])
            started.set()
            assert release.wait(10)
        return result

    monkeypatch.setattr(engine, "rare_circuit_plan", read)
    _name, compute_old, receive_old = sheet.main.pending.pop(auto_request(sheet, control))
    thread = Thread(target=lambda: worker_result.append(compute_old()), daemon=True)
    thread.start()
    try:
        assert started.wait(5)
        assert captured[0]() is False
        sheet.followed = (2, "Origin")
        sheet._document_navigation += 1
        control.sync()
        assert captured[0]() is True
        b_signal = control._automatic_cancel
        _name, compute_b, receive_b = sheet.main.pending.pop(position(sheet, "rare_circuit"))
        sheet.followed = (1, "Target")
        control._cache.clear()
        sheet._document_navigation += 1
        control.sync()
        assert b_signal.is_set() and not control._automatic_cancel.is_set()
        b_result = compute_b()
        assert b_result.get("cancelled") is True
        receive_b(b_result)
        release.set()
        thread.join(5)
        assert not thread.is_alive() and len(worker_result) == 1
        receive_old(worker_result[0])
        assert control._pending == control._capture and control._failed is None
        fresh = sheet.main.finish(position(sheet, "rare_circuit"))
        assert fresh["address"] == 1 and control._shown.packet == fresh
    finally:
        release.set()
        thread.join(5)


def test_history_a_then_b_then_a_cancels_each_superseded_draft(native):
    sheet, control, _engine, calls = native
    first = _seed()
    second = replace(first, basket_id="second-synthetic", purchase_event_ids=(1003,), sale_event_ids=(1004,))
    control.prepare_history(first)
    first_signal = control._history_cancel
    _name, first_compute, first_receive = sheet.main.pending.pop(position(sheet, "rare_history_draft"))
    control.prepare_history(second)
    assert first_signal.is_set()
    second_signal = control._history_cancel
    _name, second_compute, second_receive = sheet.main.pending.pop(position(sheet, "rare_history_draft"))
    control.prepare_history(first)
    assert second_signal.is_set() and not control._history_cancel.is_set()
    before = len(calls)
    first_result, second_result = first_compute(), second_compute()
    assert first_result.get("cancelled") is second_result.get("cancelled") is True
    first_receive(first_result)
    second_receive(second_result)
    assert len(calls) == before and control._history_pending == control._history_capture
    result = sheet.main.finish(position(sheet, "rare_history_draft"))
    assert result["history_draft"]["seed"] == first.packet() and control._history_shown.packet == result


@pytest.mark.parametrize("kind", ["automatic", "history"])
def test_hide_show_keeps_the_same_pending_ticket(native, kind):
    sheet, control, _engine, _calls = native
    if kind == "automatic":
        auto_request(sheet, control)
        signal, suffix = control._automatic_cancel, "rare_circuit"
        frame = control._capture
    else:
        control.prepare_history(_seed())
        signal, suffix = control._history_cancel, "rare_history_draft"
        frame = control._history_capture
    sheet.hide()
    pump()
    control.sync()
    assert not signal.is_set()
    sheet.show()
    pump()
    control.sync()
    assert signal is (control._automatic_cancel if kind == "automatic" else control._history_cancel)
    assert frame == (control._capture if kind == "automatic" else control._history_capture)
    assert len(sheet.main.pending) == 1
    result = sheet.main.finish(position(sheet, suffix))
    reading = control._shown if kind == "automatic" else control._history_shown
    assert reading is not None and reading.packet == result and not signal.is_set()


@pytest.mark.parametrize("kind", ["automatic", "history"])
def test_version_retry_keeps_ticket_and_cancels_it_when_replaced(native, monkeypatch, kind):
    sheet, control, engine, _calls = native
    original = engine.rare_circuit_plan
    stat = engine.settings.db_path.stat()
    identity = stat.st_dev, stat.st_ino
    calls = []

    def read(*args, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise RareReadVersionChanged(identity)
        return original(*args, **kwargs)

    monkeypatch.setattr(engine, "rare_circuit_plan", read)
    if kind == "automatic":
        auto_request(sheet, control)
        signal, suffix = control._automatic_cancel, "rare_circuit"
    else:
        control.prepare_history(_seed())
        signal, suffix = control._history_cancel, "rare_history_draft"
    sheet.main.finish(position(sheet, suffix))
    assert not signal.is_set() and len(sheet.main.pending) == 1
    result = sheet.main.finish(position(sheet, suffix))
    assert len(calls) == 2 and calls[1]["expected_database_identity"] == identity
    assert calls[0]["cancelled"].__self__ is signal and calls[1]["cancelled"].__self__ is signal
    reading = control._shown if kind == "automatic" else control._history_shown
    assert reading is not None and reading.packet == result
    if kind == "automatic":
        sheet._document_navigation += 1
        control.sync()
    else:
        control.discard_history(control._history_revision)
    assert signal.is_set()


@pytest.mark.parametrize("destroy", [False, True])
def test_stop_or_destroy_retires_both_pending_tickets(native, destroy):
    sheet, control, _engine, calls = native
    _name, auto_compute, auto_receive = sheet.main.pending.pop(auto_request(sheet, control))
    auto_signal = control._automatic_cancel
    control.prepare_history(_seed())
    _name, history_compute, history_receive = sheet.main.pending.pop(position(sheet, "rare_history_draft"))
    history_signal = control._history_cancel
    previous = len(calls)
    if destroy:
        control.panel.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        pump()
    else:
        control.stop()
    assert auto_signal.is_set() and history_signal.is_set()
    auto_packet, history_packet = auto_compute(), history_compute()
    assert auto_packet.get("cancelled") is history_packet.get("cancelled") is True
    auto_receive(auto_packet)
    history_receive(history_packet)
    control.sync()
    assert control._stopped and len(calls) == previous and sheet.main.pending == []
