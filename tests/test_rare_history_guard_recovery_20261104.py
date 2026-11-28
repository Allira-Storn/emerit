# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""History rechecks retain real synthetic tickets and remain bounded."""

from dataclasses import replace

from PySide6.QtWidgets import QApplication

from emerit.storage.writer import Writer
from tests.test_d319_history_route_admission import _seed
from tests.test_d319_history_route_controller_qt import native as native
from tests.test_ship_roles_engine import owner as owner


def pump():
    for _ in range(4):
        QApplication.instance().processEvents()


def changed_epoch(engine):
    """Use the real admission fence while keeping the synthetic writer stopped."""
    writer = Writer(engine.settings.db_path)
    engine.writer = writer
    done = engine._rare_eddn_begin(writer)
    assert done is not None
    done(False)
    engine.writer = None


def history_request(sheet):
    matches = [index for index, item in enumerate(sheet.main.pending) if item[0].endswith("rare_history_draft")]
    assert len(matches) == 1
    return matches[0]


def test_changed_source_before_guard_rechecks_current_history_once(native):
    sheet, control, engine, _calls = native
    control.prepare_history(_seed())
    _name, compute, receive = sheet.main.pending.pop(history_request(sheet))
    packet = compute()
    old_stamp = packet["context_stamp"]
    changed_epoch(engine)
    assert engine.rare_circuit_context_stamp != old_stamp
    receive(packet)
    assert control._history_shown is None and control._history_retry_timer.isActive()
    pump()
    assert control._history_retry is None
    assert len([item for item in sheet.main.pending if item[0].endswith("rare_history_draft")]) == 1
    fresh = sheet.main.finish(history_request(sheet))
    assert fresh["context_stamp"] == engine.rare_circuit_context_stamp
    assert control._history_shown is not None and control._history_pending is None
    pump()
    assert not any(item[0].endswith("rare_history_draft") for item in sheet.main.pending)


def test_final_guard_refusal_rechecks_changed_history_once(native, monkeypatch):
    sheet, control, engine, _calls = native
    control.prepare_history(_seed())
    _name, compute, receive = sheet.main.pending.pop(history_request(sheet))
    packet = compute()
    actual = engine.rare_eddn_action_admitted
    called = []

    def transition(stamp):
        called.append(stamp)
        changed_epoch(engine)
        return actual(stamp)

    monkeypatch.setattr(engine, "rare_eddn_action_admitted", transition)
    receive(packet)
    assert len(called) == 1 and control._history_shown is None
    assert control._history_retry_timer.isActive()
    monkeypatch.setattr(engine, "rare_eddn_action_admitted", actual)
    pump()
    sheet.main.finish(history_request(sheet))
    assert control._history_shown is not None and control._history_pending is None
    pump()
    assert not any(item[0].endswith("rare_history_draft") for item in sheet.main.pending)


def test_history_cached_refusal_disables_actions_without_retry_loop(native, monkeypatch):
    sheet, control, engine, calls = native
    control.prepare_history(_seed())
    sheet.main.finish(history_request(sheet))
    retained = control._history_shown
    control.panel.fold.setChecked(True)
    pump()
    assert control.panel.buttons and any(button.isEnabled() for button in control.panel.buttons)
    previous = len(calls)
    monkeypatch.setattr(engine, "rare_eddn_action_admitted", lambda _stamp: False)
    control._sync_history()
    assert control._history_shown is retained
    assert all(not button.isEnabled() for button in control.panel.buttons)
    assert control._history_retry_timer.isActive()
    pump()
    control._sync_history()
    pump()
    assert control._history_retry is None and not control._history_retry_timer.isActive()
    assert sheet.main.pending == [] and len(calls) == previous


def test_unchanged_final_refusal_does_not_repeat_read(native, monkeypatch):
    sheet, control, engine, calls = native
    control.prepare_history(_seed())
    _name, compute, receive = sheet.main.pending.pop(history_request(sheet))
    packet = compute()
    previous = len(calls)
    monkeypatch.setattr(engine, "rare_eddn_action_admitted", lambda _stamp: False)
    receive(packet)
    receive(packet)
    assert control._history_retry_timer.isActive()
    pump()
    assert control._history_retry is None and not control._history_retry_timer.isActive()
    assert control._history_shown is None and control._history_pending == control._history_capture
    assert sheet.main.pending == [] and len(calls) == previous


def test_replaced_history_rejects_old_callback_and_old_retry(native):
    sheet, control, engine, _calls = native
    first = _seed()
    second = replace(first, basket_id="second-synthetic", purchase_event_ids=(1003,), sale_event_ids=(1004,))
    control.prepare_history(first)
    _name, compute, receive = sheet.main.pending.pop(history_request(sheet))
    old = compute()
    changed_epoch(engine)
    receive(old)
    assert control._history_retry_timer.isActive()
    control.prepare_history(second)
    frame = control._history_capture
    assert control._history_pending == frame
    receive(old)
    pump()
    assert control._history_seed == second and control._history_pending == control._history_capture == frame
    assert control._history_shown is None
    fresh = sheet.main.finish(history_request(sheet))
    assert fresh["history_draft"]["seed"] == second.packet()
    assert control._history_shown is not None and control._history_pending is None


def test_automatic_and_history_rechecks_have_independent_timers(native):
    sheet, control, _engine, calls = native
    control.prepare_history(_seed())
    automatic_frame = control._capture
    history_frame = control._history_capture
    source = control._source_context()
    assert automatic_frame is not None and history_frame is not None and source is not None
    pending = tuple(sheet.main.pending)
    previous = len(calls)
    control._schedule_guard_recheck(None, automatic_frame, source)
    control._schedule_history_recheck(None, history_frame, source)
    assert control._guard_retry_timer is not control._history_retry_timer
    assert control._guard_retry_timer.isActive() and control._history_retry_timer.isActive()
    pump()
    assert control._guard_retry is None and control._history_retry is None
    assert not control._guard_retry_timer.isActive() and not control._history_retry_timer.isActive()
    assert tuple(sheet.main.pending) == pending and len(calls) == previous
