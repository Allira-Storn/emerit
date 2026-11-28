# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Version-change retries retain their synthetic UI and database identities."""

from dataclasses import replace

from PySide6.QtWidgets import QApplication

from emerit.app.engine import RareReadVersionChanged
from tests.test_d319_history_route_admission import _seed
from tests.test_d319_history_route_controller_qt import native as native
from tests.test_ship_roles_engine import owner as owner


def pump():
    for _ in range(5):
        QApplication.instance().processEvents()


def identity(engine):
    stat = engine.settings.db_path.stat()
    return stat.st_dev, stat.st_ino


def pending(sheet, suffix):
    positions = [index for index, item in enumerate(sheet.main.pending) if item[0].endswith(suffix)]
    assert len(positions) == 1
    return positions[0]


def automatic(sheet, control):
    """Clear the test cache and navigate again to queue a fresh automatic read."""
    control._cache.clear()
    sheet._document_navigation += 1
    control.sync()
    return pending(sheet, "rare_circuit")


def raise_n_versions(monkeypatch, engine, count):
    real = engine.rare_circuit_plan
    calls = []
    database = identity(engine)

    def read(*args, **kwargs):
        calls.append(kwargs)
        if len(calls) <= count:
            raise RareReadVersionChanged(database)
        return real(*args, **kwargs)

    monkeypatch.setattr(engine, "rare_circuit_plan", read)
    return calls, database


def test_first_version_change_retries_same_database_then_receives(native, monkeypatch):
    sheet, control, engine, _ = native
    calls, database = raise_n_versions(monkeypatch, engine, 1)
    first = automatic(sheet, control)
    failure = sheet.main.finish(first)
    assert failure["retry_database_identity"] == database
    assert control._version_retry_used and control._failed is None
    assert len(sheet.main.pending) == 1
    result = sheet.main.finish(pending(sheet, "rare_circuit"))
    assert calls[0].get("expected_database_identity") is None
    assert calls[1]["expected_database_identity"] == database
    assert control._shown.packet == result and control._automatic_received
    pump()
    assert sheet.main.pending == [] and len(calls) == 2


def test_two_version_changes_stop_after_one_retry(native, monkeypatch):
    sheet, control, engine, _ = native
    calls, database = raise_n_versions(monkeypatch, engine, 2)
    sheet.main.finish(automatic(sheet, control))
    sheet.main.finish(pending(sheet, "rare_circuit"))
    assert calls[1]["expected_database_identity"] == database
    assert control._failed == control._capture and control._pending is None
    for _ in range(3):
        control.sync()
        pump()
    assert sheet.main.pending == [] and len(calls) == 2


def test_other_failure_is_not_retried(native, monkeypatch):
    sheet, control, engine, _ = native
    calls = []

    def fail(*args, **kwargs):
        calls.append((args, kwargs))
        raise RuntimeError("synthetic generic failure")

    monkeypatch.setattr(engine, "rare_circuit_plan", fail)
    sheet.main.finish(automatic(sheet, control))
    assert control._failed == control._capture and not control._version_retry_used
    control.sync()
    pump()
    assert sheet.main.pending == [] and len(calls) == 1


def test_duplicate_old_error_cannot_consume_retry_or_replace_success(native, monkeypatch):
    sheet, control, engine, _ = native
    calls, _database = raise_n_versions(monkeypatch, engine, 1)
    _name, compute, receive = sheet.main.pending.pop(automatic(sheet, control))
    failure = compute()
    receive(failure)
    assert len(sheet.main.pending) == 1 and control._version_retry_used
    receive(failure)
    assert len(sheet.main.pending) == 1 and control._failed is None
    result = sheet.main.finish(pending(sheet, "rare_circuit"))
    received = control._shown
    receive(failure)
    pump()
    assert control._shown is received and received.packet == result
    assert sheet.main.pending == [] and len(calls) == 2


def test_old_a_and_b_callbacks_cannot_cross_new_a_request(native, monkeypatch):
    sheet, control, engine, _ = native
    calls, _database = raise_n_versions(monkeypatch, engine, 1)
    _name, old_compute, old_receive = sheet.main.pending.pop(automatic(sheet, control))
    old_failure = old_compute()
    sheet.followed = (2, "Origin")
    sheet._document_navigation += 1
    control.sync()
    _name, b_compute, b_receive = sheet.main.pending.pop(pending(sheet, "rare_circuit"))
    b_packet = b_compute()
    sheet.followed = (1, "Target")
    control._cache.clear()
    sheet._document_navigation += 1
    control.sync()
    current_frame = control._capture
    old_receive(old_failure)
    b_receive(b_packet)
    assert control._capture == control._pending == current_frame
    assert not control._version_retry_used and len(sheet.main.pending) == 1
    current = sheet.main.finish(pending(sheet, "rare_circuit"))
    assert control._shown.packet == current and current["address"] == 1
    pump()
    assert sheet.main.pending == [] and len(calls) == 3


def test_hidden_failure_waits_until_visible_then_resumes_once(native, monkeypatch):
    sheet, control, engine, _ = native
    calls, database = raise_n_versions(monkeypatch, engine, 1)
    _name, compute, receive = sheet.main.pending.pop(automatic(sheet, control))
    failure = compute()
    sheet.hide()
    pump()
    receive(failure)
    assert control._version_retry_used and control._version_retry_identity == database
    assert sheet.main.pending == []
    sheet.show()
    pump()
    control.sync()
    result = sheet.main.finish(pending(sheet, "rare_circuit"))
    assert calls[1]["expected_database_identity"] == database
    assert control._shown.packet == result
    pump()
    assert sheet.main.pending == [] and len(calls) == 2


def test_quitting_does_not_start_retry(native, monkeypatch):
    sheet, control, engine, _ = native
    calls, _database = raise_n_versions(monkeypatch, engine, 1)
    _name, compute, receive = sheet.main.pending.pop(automatic(sheet, control))
    failure = compute()
    sheet.main.quitting = True
    receive(failure)
    pump()
    assert control._failed == control._capture and not control._version_retry_used
    assert sheet.main.pending == [] and len(calls) == 1


def test_automatic_and_history_each_get_one_independent_retry(native, monkeypatch):
    sheet, control, engine, _ = native
    real = engine.rare_circuit_plan
    database = identity(engine)
    calls = []
    attempts = {"automatic": 0, "history": 0}

    def read(*args, **kwargs):
        kind = "history" if kwargs.get("history_seed") is not None else "automatic"
        attempts[kind] += 1
        calls.append((kind, kwargs))
        if attempts[kind] == 1:
            raise RareReadVersionChanged(database)
        return real(*args, **kwargs)

    monkeypatch.setattr(engine, "rare_circuit_plan", read)
    automatic(sheet, control)
    control.prepare_history(_seed())
    sheet.main.finish(pending(sheet, "rare_circuit"))
    assert control._version_retry_used and control._version_retry_identity == database
    assert not any(item[0].endswith("rare_circuit") for item in sheet.main.pending)
    sheet.main.finish(pending(sheet, "rare_history_draft"))
    assert control._history_version_retry_used
    draft = sheet.main.finish(pending(sheet, "rare_history_draft"))
    assert control._history_shown.packet == draft
    assert control._version_retry_identity == database
    control.discard_history(control._history_revision)
    packet = sheet.main.finish(pending(sheet, "rare_circuit"))
    assert control._shown.packet == packet
    assert attempts == {"automatic": 2, "history": 2}
    assert [kw["expected_database_identity"] for _, kw in calls if "expected_database_identity" in kw] == [
        database,
        database,
    ]
    pump()
    assert sheet.main.pending == []


def test_replaced_history_rejects_stale_version_error(native, monkeypatch):
    sheet, control, engine, _ = native
    calls, _database = raise_n_versions(monkeypatch, engine, 1)
    first = _seed()
    second = replace(first, basket_id="second-synthetic", purchase_event_ids=(1003,), sale_event_ids=(1004,))
    control.prepare_history(first)
    _name, compute, receive = sheet.main.pending.pop(pending(sheet, "rare_history_draft"))
    failure = compute()
    control.prepare_history(second)
    revision = control._history_revision
    receive(failure)
    assert not control._history_version_retry_used
    result = sheet.main.finish(pending(sheet, "rare_history_draft"))
    assert result["history_draft"]["seed"] == second.packet()
    assert control._history_revision == revision and control._history_shown.packet == result
    pump()
    assert sheet.main.pending == [] and len(calls) == 2
