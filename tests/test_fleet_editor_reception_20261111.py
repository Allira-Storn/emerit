# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""The profile editor recovers received roles without inventing an empty fleet."""

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from emerit import fleet, ship_roles
from tests.test_ship_roles_profile_qt import _context, _host, _state
from tests.test_ship_roles_profile_qt import main_owner as main_owner
from tests.test_ship_roles_profile_qt import native as native
from tests.test_ship_roles_qt import KEY_A, REF, _document


def test_new_role_receipt_before_stale_response_retries_once_and_preserves_general_draft(main_owner, monkeypatch):
    app, engine, main, _settings = main_owner
    pending = []
    stamp = [("received", 1)]
    monkeypatch.setattr(engine, "role_context_stamp", lambda: stamp[0])
    monkeypatch.setattr(engine, "role_editor_generation", lambda: (0, stamp[0][1]))
    context = _context()
    context["stamp"] = stamp[0]
    monkeypatch.setattr(engine, "role_editor_context", lambda: dict(context))
    monkeypatch.setattr(main, "_request_view", lambda name, compute, receive: pending.append((name, compute, receive)))
    main.open_profile_editor()
    host = main.profile_editor
    old = pending[0][1]()
    host.capacity_box.setValue(64)
    stamp[0] = ("received", 2)
    context["stamp"] = stamp[0]
    main.on_engine_event("ship_roles", {"assignments": []})
    assert len(pending) == 1
    pending[0][2](old)
    assert len(pending) == 2 and host.capacity_box.value() == 64
    pending[1][2](pending[1][1]())
    assert host._roles_received and host.capacity_box.value() == 64
    assert host.roles_form.isEnabled() and len(pending) == 2
    app.processEvents()


def test_persistent_failure_does_not_loop_and_explicit_retry_recovers(main_owner, monkeypatch):
    _app, engine, main, _settings = main_owner
    pending = []
    monkeypatch.setattr(engine, "role_context_stamp", lambda: ("received", 1))
    monkeypatch.setattr(engine, "role_editor_context", lambda: (_ for _ in ()).throw(RuntimeError("private detail")))
    monkeypatch.setattr(main, "_request_view", lambda name, compute, receive: pending.append((name, compute, receive)))
    main.open_profile_editor()
    host = main.profile_editor
    pending[0][2](pending[0][1]())
    assert not host._roles_received and host.roles_retry_button.isVisible()
    assert "private detail" not in host.message.text()
    main.on_engine_event("ship_roles", {"assignments": []})
    assert len(pending) == 1
    context = _context()
    context["stamp"] = ("received", 1)
    monkeypatch.setattr(engine, "role_editor_context", lambda: context)
    host.roles_retry_button.click()
    assert len(pending) == 2
    pending[1][2](pending[1][1]())
    assert host._roles_received and not host.roles_retry_button.isVisible()


def test_role_receipt_after_failure_starts_one_new_read(main_owner, monkeypatch):
    _app, engine, main, _settings = main_owner
    pending = []
    stamp = [("pending", 1)]
    monkeypatch.setattr(engine, "role_context_stamp", lambda: stamp[0])
    monkeypatch.setattr(engine, "role_editor_generation", lambda: (0, stamp[0][1]))
    monkeypatch.setattr(engine, "role_editor_context", lambda: (_ for _ in ()).throw(RuntimeError("synthetic")))
    monkeypatch.setattr(main, "_request_view", lambda name, compute, receive: pending.append((name, compute, receive)))
    main.open_profile_editor()
    pending[0][2](pending[0][1]())
    assert len(pending) == 1 and not main.profile_editor._roles_received
    stamp[0] = ("received", 2)
    context = _context()
    context["stamp"] = stamp[0]
    monkeypatch.setattr(engine, "role_editor_context", lambda: context)
    main.on_engine_event("ship_roles", {"assignments": []})
    main.on_engine_event("ship_roles", {"assignments": []})
    assert len(pending) == 2
    pending[1][2](pending[1][1]())
    assert main.profile_editor._roles_received


def test_real_new_generation_retries_even_when_effective_role_stamp_is_unchanged(main_owner, monkeypatch):
    _app, engine, main, _settings = main_owner
    engine._job_role_context()
    prior_stamp = engine.role_context_stamp()
    prior_generation = engine.role_editor_generation()
    pending = []
    original = engine.role_editor_context
    monkeypatch.setattr(engine, "role_editor_context", lambda: (_ for _ in ()).throw(RuntimeError("synthetic")))
    monkeypatch.setattr(main, "_request_view", lambda name, compute, receive: pending.append((name, compute, receive)))
    main.open_profile_editor()
    pending[0][2](pending[0][1]())
    assert len(pending) == 1 and not main.profile_editor._roles_received
    engine._role_inputs_changed("synthetic next generation")
    engine._job_role_context()
    assert engine.role_context_stamp() == prior_stamp
    assert engine.role_editor_generation() != prior_generation
    monkeypatch.setattr(engine, "role_editor_context", original)
    main.on_engine_event("ship_roles", {"assignments": [], "received": True})
    assert len(pending) == 2
    pending[1][2](pending[1][1]())
    assert main.profile_editor._roles_received


def test_pending_generation_retries_when_that_same_generation_is_received(main_owner, monkeypatch):
    _app, engine, main, _settings = main_owner
    engine._job_role_context()
    engine._role_inputs_changed("synthetic pending generation")
    attempted = engine.role_editor_generation()
    assert attempted[1] != attempted[2]
    pending = []
    original = engine.role_editor_context
    monkeypatch.setattr(engine, "role_editor_context", lambda: (_ for _ in ()).throw(RuntimeError("synthetic")))
    monkeypatch.setattr(main, "_request_view", lambda name, compute, receive: pending.append((name, compute, receive)))
    main.open_profile_editor()
    pending[0][2](pending[0][1]())
    assert len(pending) == 1 and not main.profile_editor._roles_received
    engine._job_role_context()
    received = engine.role_editor_generation()
    assert received[0:2] == attempted[0:2] and received[1] == received[2]
    monkeypatch.setattr(engine, "role_editor_context", original)
    main.on_engine_event("ship_roles", {"assignments": [], "received": True})
    assert len(pending) == 2
    pending[1][2](pending[1][1]())
    assert main.profile_editor._roles_received


def test_enter_on_retry_requests_read_without_applying(native):
    app, _owned = native
    writes, retries = [], []
    host = _host(native, lambda values: writes.append(values))
    host.roles_retry_requested.connect(lambda: retries.append(True))
    assert host.begin_roles_read()
    host.roles_read_failed()
    host.activateWindow()
    host.roles_retry_button.setFocus(Qt.FocusReason.TabFocusReason)
    app.processEvents()
    assert host.focusWidget() is host.roles_retry_button
    QTest.keyClick(host.roles_retry_button, Qt.Key.Key_Return)
    app.processEvents()
    assert retries == [True] and not writes and host.isVisible()


def test_failed_read_never_writes_a_previously_received_role_document(native):
    writes = []
    host = _host(native, lambda values: writes.append(values))
    assert host.load_roles(_context())
    assert host.begin_roles_read()
    host.roles_read_failed()
    host.capacity_box.setValue(64)
    host.apply()
    assert len(writes) == 1 and "ship_roles_document" not in writes[0]


def test_fleet_read_refusal_is_not_reported_as_received_empty(main_owner, monkeypatch):
    _app, engine, main, _settings = main_owner
    engine._job_role_context()
    monkeypatch.setattr(
        fleet, "load", lambda *_args, **_kwargs: {"status": "unknown", "reasons": ["source_changed"], "ships": []}
    )
    unknown = engine.role_editor_context()
    assert unknown["fleet_status"] == "unknown" and not unknown["choices"]
    host = main.profile_editor
    host.load(_state())
    assert host.load_roles(unknown)
    assert "n'est pas reçue" in host.message.text() and host.roles_form.isEnabled()
    assert not host.roles_form.roles["laser_mining"].choose_ship_button.isEnabled()
    assert not host._roles_context["fleet_complete"]
    monkeypatch.setattr(
        fleet, "load", lambda *_args, **_kwargs: {"status": "received", "complete": True, "ships": [], "ship_count": 0}
    )
    empty = engine.role_editor_context()
    assert empty["fleet_status"] == "received" and not empty["choices"]
    assert host.load_roles(empty)
    assert "Aucun vaisseau" in host.message.text() and host.roles_form.isEnabled()
    partial = dict(empty, fleet_complete=False)
    assert host.load_roles(partial)
    assert "peut être incomplète" in host.message.text()


def test_unreceived_fleet_preserves_an_existing_pin_when_other_role_is_edited(native):
    writes = []
    host = _host(native, lambda values: writes.append(values))
    pinned = ship_roles.RoleConfig("laser_mining", "pinned", KEY_A, REF)
    context = _context("valid")
    context.update(document=_document(role=pinned), fleet_status="unknown", fleet_complete=False)
    assert host.load_roles(context)
    role = host.roles_form.roles["laser_mining"]
    assert not role.choice.isEnabled() and role.value() == pinned
    host.roles_form.assignment_boxes["power_transport"].setCurrentIndex(1)
    host.apply()
    document = writes[0]["ship_roles_document"]
    assert next(item for item in document.roles if item.role == "laser_mining") == pinned


def test_power_only_with_unknown_fleet_preserves_absent_roles(main_owner):
    from emerit import ship_role_reader
    from emerit.app import present
    from emerit.app.engine import POWER_META_KEY
    from emerit.storage import db, repo

    app, engine, main, settings = main_owner
    engine._job_role_context()
    generation = engine.role_editor_generation()
    before = (engine.mining_methods, engine.mining_capacity, engine.settings.required_pad)
    context = engine.role_editor_context()
    assert context["fleet_status"] == "unknown" and context["status"] == "absent"
    assert context["expected"] is None
    main.open_profile_editor()
    host = main.profile_editor
    assert host._roles_received and host._roles_context["fleet_status"] == "unknown"
    assert host._roles_context["status"] == "absent" and not host.roles_form._dirty
    host.power_box.setCurrentText("Edmund Mahon")
    host.apply()
    assert engine.flush_writes()
    app.processEvents()
    assert engine.power == "Edmund Mahon" and engine.role_editor_generation() == generation
    assert (engine.mining_methods, engine.mining_capacity, engine.settings.required_pad) == before
    connection = db.connect_readonly(settings.db_path)
    try:
        document = ship_role_reader.read_document(connection)
        assert document.status == "absent" and document.raw is None
        assert repo.get_meta(connection, POWER_META_KEY) == "Edmund Mahon"
    finally:
        connection.close()
    assert present.role_profile(engine.role_snapshot()).status == "absent"
    main._show_profile()
    assert main.profile_summary.text().startswith("Pour Edmund Mahon · pad ")
    assert "soute du vaisseau actuel" in main.profile_summary.text()
