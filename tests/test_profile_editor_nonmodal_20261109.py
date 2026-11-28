# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""The shared editor survives deactivation and opens without synchronous SQL."""

from threading import Event
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QPushButton, QWidget

from emerit.app.destinations_qt import ProfileEditor, reference_placeholder
from emerit.app.qt import MainWindow, ViewWorker
from emerit.rules import load_rules
from tests.test_ship_roles_profile_qt import _context, _host, _state
from tests.test_ship_roles_profile_qt import main_owner as main_owner
from tests.test_ship_roles_profile_qt import native as native


def test_fleet_editor_reads_while_an_unrelated_view_is_busy():
    entered, release, received = Event(), Event(), Event()

    def slow():
        entered.set()
        release.wait(5)

    owner = SimpleNamespace(views=ViewWorker(lambda *_args: None), _deliver_view=lambda *_args: received.set())
    try:
        owner.views.request("background", slow)
        assert entered.wait(5)
        worker = MainWindow._view_worker(owner, "profile_roles")
        worker.request("profile_roles", lambda: ())
        assert received.wait(3)
        assert MainWindow._view_worker(owner, "profile_roles") is worker
    finally:
        release.set()
        if getattr(owner, "profile_views", None):
            owner.profile_views.stop()
        owner.views.stop()


def test_deactivation_preserves_visible_editor_and_both_drafts(native):
    app, owned = native
    host = _host(native, lambda _values: None)
    assert host.load_roles(_context())
    host.capacity_box.setValue(64)
    host.roles_form.assignment_boxes["power_transport"].setCurrentIndex(1)
    before = host.roles_form.values()
    other = QWidget()
    owned.append(other)
    other.show()
    QCoreApplication.sendEvent(host, QEvent(QEvent.Type.WindowDeactivate))
    app.processEvents()
    assert host.windowType() == Qt.WindowType.Dialog
    assert host.windowModality() == Qt.WindowModality.NonModal
    assert host.isVisible() and host.capacity_box.value() == 64
    assert host.has_draft() and host.roles_form.values() == before


def test_window_close_discards_both_drafts(native):
    host = _host(native, lambda _values: None)
    assert host.load_roles(_context())
    host.capacity_box.setValue(64)
    assert host.close()
    assert not host.isVisible()
    assert host.load(_state()) and host.capacity_box.value() == 0


def test_window_close_waits_for_durable_receipt_without_duplicate_write(native):
    pending = SimpleNamespace(done=Event(), committed=False)
    writes = []
    host = _host(native, lambda values: writes.append(values) or {"changed": ["capacity"], "handle": pending})
    assert host.load_roles(_context())
    host.capacity_box.setValue(64)
    host.apply()
    assert len(writes) == 1 and host.isVisible()
    assert not host.close() and host.isVisible()
    pending.done.set()
    host._poll_receipt()
    assert host.isVisible() and host.has_draft() and host.capacity_box.value() == 64
    assert host.close() and len(writes) == 1


def test_parent_shutdown_may_close_editor_with_pending_receipt(native):
    pending = SimpleNamespace(done=Event(), committed=False)
    host = _host(native, lambda _values: {"changed": ["capacity"], "handle": pending})
    assert host.load_roles(_context())
    host.capacity_box.setValue(64)
    host.apply()
    host.parentWidget().quitting = True
    assert host.close()
    assert not host.isVisible() and host._pending_handle is pending


def test_destroyed_return_anchor_does_not_break_close(native):
    app, _owned = native
    host = _host(native, lambda _values: None)
    anchor = host._return_focus
    anchor.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    assert host.close() and not host.isVisible()


@pytest.mark.parametrize("editor_active", [False, True])
def test_receipt_returns_focus_only_from_active_editor(native, editor_active):
    app, owned = native

    class CountingButton(QPushButton):
        def __init__(self, parent):
            super().__init__("Synthetic", parent)
            self.returns = 0

        def setFocus(self, *args):  # noqa: N802 - observe only this synthetic control
            self.returns += 1
            super().setFocus(*args)

    class Editor(ProfileEditor):
        def isActiveWindow(self):  # noqa: N802 - deterministic focus for this synthetic witness
            return editor_active

    parent = QWidget()
    anchor = CountingButton(parent)
    host = Editor(parent, ["Arissa Lavigny-Duval"], load_rules(), lambda _values: None)
    owned.extend((parent, host))
    parent.show()
    anchor.show()
    host.load(_state())
    host.open_below(anchor)
    app.processEvents()
    host._complete_apply()
    assert anchor.returns == int(editor_active)


def test_open_editor_uses_memory_projection_not_sync_read(main_owner, monkeypatch):
    app, engine, main, _settings = main_owner
    # Record the existing projection before preventing any synchronous reads.
    expected = main._profile_state()
    requested = []

    def forbidden(*_args, **_kwargs):
        raise AssertionError("opening the editor must not read a database on the UI thread")

    monkeypatch.setattr(engine, "reference_info", forbidden)
    monkeypatch.setattr(engine, "mining_ship", forbidden)
    monkeypatch.setattr(engine, "_read", forbidden)
    monkeypatch.setattr(
        main, "_request_view", lambda name, compute, receive: requested.append((name, compute, receive))
    )
    main.open_profile_editor()
    host = main.profile_editor
    assert host.isVisible()
    assert host.values()["power"] == expected["power"]
    assert host.values()["activities"] == expected["activities"]
    assert host.values()["methods"] == expected["methods"]
    assert host.values()["capacity"] == expected["capacity"]
    assert host.values()["pad"] == expected["pad"]
    assert host.values()["reference"] == expected["reference"]
    assert len(requested) == 1 and requested[0][0] == "profile_roles"
    app.processEvents()


@pytest.mark.parametrize(
    ("name", "mode", "expected_reference"),
    [
        ("Synthetic chosen", "choisi", "Synthetic chosen"),
        ("Synthetic current", "commandant", ""),
        ("Synthetic fallback", "profil", ""),
    ],
)
def test_opening_projects_each_departure_mode_without_database(main_owner, monkeypatch, name, mode, expected_reference):
    _app, engine, main, _settings = main_owner
    info = {"name": name, "mode": mode, "known": True}
    monkeypatch.setattr(engine, "reference_info", lambda: info)
    baseline = main._profile_state(legacy_ship=False)
    expected_placeholder = reference_placeholder(baseline)
    assert baseline["reference"] == expected_reference

    def forbidden(*_args, **_kwargs):
        raise AssertionError("opening must not synchronously read the database")

    monkeypatch.setattr(engine, "departure", lambda: (name, mode))
    monkeypatch.setattr(engine, "reference_info", forbidden)
    monkeypatch.setattr(engine, "mining_ship", forbidden)
    monkeypatch.setattr(engine, "_read", forbidden)
    monkeypatch.setattr(main, "_request_view", lambda *_args: None)
    main.open_profile_editor()
    assert main.profile_editor.reference_edit.text() == expected_reference
    assert main.profile_editor.reference_edit.placeholderText() == expected_placeholder


def test_opening_departure_failure_uses_existing_empty_fallback_without_database(main_owner, monkeypatch):
    _app, engine, main, _settings = main_owner

    def unavailable(*_args, **_kwargs):
        raise RuntimeError("synthetic departure unavailable")

    monkeypatch.setattr(engine, "reference_info", unavailable)
    baseline = main._profile_state(legacy_ship=False)
    expected_placeholder = reference_placeholder(baseline)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("opening must not synchronously read the database")

    monkeypatch.setattr(engine, "departure", unavailable)
    monkeypatch.setattr(engine, "reference_info", forbidden)
    monkeypatch.setattr(engine, "mining_ship", forbidden)
    monkeypatch.setattr(engine, "_read", forbidden)
    monkeypatch.setattr(main, "_request_view", lambda *_args: None)
    main.open_profile_editor()
    assert main.profile_editor.reference_edit.text() == baseline["reference"] == ""
    assert main.profile_editor.reference_edit.placeholderText() == expected_placeholder


def test_reopening_from_different_anchor_keeps_draft(main_owner, monkeypatch):
    app, _engine, main, _settings = main_owner
    monkeypatch.setattr(main, "_request_view", lambda *_args: None)
    main.open_profile_editor()
    host = main.profile_editor
    host.capacity_box.setValue(64)
    before = host.values()
    anchor = QPushButton("Synthetic", main)
    anchor.show()
    main.open_profile_editor(anchor=anchor, roles=True)
    app.processEvents()
    assert main.profile_editor is host and host.isVisible()
    assert host.pages.currentIndex() == 1 and host.values() == before and host.has_draft()


def test_late_role_response_does_not_enter_reopened_editor(main_owner, monkeypatch):
    app, engine, main, _settings = main_owner
    requested = []
    context = _context()
    context["stamp"] = engine.role_context_stamp()
    monkeypatch.setattr(engine, "role_editor_context", lambda: context)
    monkeypatch.setattr(
        main, "_request_view", lambda name, compute, receive: requested.append((name, compute, receive))
    )
    main.open_profile_editor()
    host = main.profile_editor
    old_result = requested[0][1]()
    assert host.close()
    main.open_profile_editor()
    new_result = requested[1][1]()
    # ViewWorker dispatches by name, so even the new applier must reject an old result.
    requested[1][2](old_result)
    assert host.isVisible() and host._roles_loading and host._roles_context is None
    requested[1][2](new_result)
    assert not host._roles_loading and host._roles_context["status"] == "absent"
    app.processEvents()


def test_current_roles_after_passive_hide_are_admitted_without_reopening(main_owner, monkeypatch):
    app, engine, main, _settings = main_owner
    requested = []
    context = _context()
    context["stamp"] = engine.role_context_stamp()
    monkeypatch.setattr(engine, "role_editor_context", lambda: context)
    monkeypatch.setattr(
        main, "_request_view", lambda name, compute, receive: requested.append((name, compute, receive))
    )
    main.open_profile_editor()
    host = main.profile_editor
    current_result = requested[0][1]()
    host.hide()
    focus_before = app.focusWidget()
    requested[0][2](current_result)
    assert not host.isVisible() and not host._roles_loading
    assert app.focusWidget() is focus_before
    assert host._roles_context["status"] == "absent"
    app.processEvents()
    assert not host.isVisible()
