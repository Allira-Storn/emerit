# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""One shared bounded profile host and its durable, non-destructive receipts."""

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRect, Qt
from PySide6.QtGui import QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QWidget

from emerit import i18n, ship_role_reader, ship_roles
from emerit.app import destinations_qt, qt
from emerit.app.engine import AppEngine
from emerit.collector import prepare_database
from emerit.rules import load_rules
from emerit.storage import db, repo

NOW = datetime(2026, 9, 14, 22, tzinfo=UTC)


class Frozen(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


_APP = None


@pytest.fixture
def native(monkeypatch):
    global _APP
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("QT_QPA_FONTDIR", "C:/Windows/Fonts")
    assert Path(qt.__file__).resolve() == Path(__file__).resolve().parents[1] / "src/emerit/app/qt.py"
    _APP = QApplication.instance() or QApplication([])
    _APP.setFont(QFont("Segoe UI", 9))
    assert _APP.platformName() == "offscreen"
    i18n.install("fr")
    owned = []
    yield _APP, owned
    for widget in reversed(owned):
        if shiboken6.isValid(widget):
            if isinstance(widget, qt.MainWindow):
                widget.quitting = True
                widget.stop_views()
                widget.timer.stop()
                widget.coalesce.stop()
            widget.close()
            widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    _APP.processEvents()
    assert all(not shiboken6.isValid(widget) for widget in owned)


def _state():
    return {
        "power": "Arissa Lavigny-Duval",
        "activities": {"sell_mined_resources"},
        "methods": {"laser"},
        "capacity": 0,
        "pad": "M",
        "reference": "",
    }


def _host(native, callback):
    app, owned = native
    parent = QWidget()
    anchor = QPushButton("Synthetic", parent)
    host = destinations_qt.ProfileEditor(parent, ["Arissa Lavigny-Duval"], load_rules(), callback)
    owned.extend((parent, host))
    host.load(_state())
    host.open_below(anchor)
    app.processEvents()
    return host


def _context(status="absent"):
    return {"document": ship_roles.convert_legacy(), "expected": None, "status": status, "resolved": {}, "choices": ()}


def test_late_initial_roles_read_keeps_a_global_draft_and_common_footer(native):
    host = _host(native, lambda _values: None)
    assert host.begin_roles_read()
    host.capacity_box.setValue(64)
    assert host.load_roles(_context())
    assert host.capacity_box.value() == 64 and host.apply_button.isEnabled()
    assert not host.roles_form.apply_button.isVisible() and not host.roles_form.cancel_button.isVisible()
    assert host.pages.count() == 2 and host.height() <= 740 and host.width() <= 760
    assert host.apply_button.parentWidget() is host and host.message.parentWidget() is host


def test_pending_then_failed_receipt_keeps_both_drafts(native):
    handle = SimpleNamespace(done=Event(), committed=False)
    writes = []
    host = _host(native, lambda values: writes.append(values) or {"changed": ["capacity"], "handle": handle})
    assert host.load_roles(_context())
    host.capacity_box.setValue(64)
    host.apply()
    assert len(writes) == 1 and host.isVisible() and not host.cancel_button.isEnabled()
    assert writes[0]["ship_roles_expected"] is None
    host.cancel()
    assert host.isVisible()
    handle.done.set()
    host._poll_receipt()
    assert host.isVisible() and host.capacity_box.value() == 64 and host.has_draft()
    assert "précédent" in host.message.text() and host.cancel_button.isEnabled()


def test_invalid_saved_roles_allow_general_profile_without_destructive_replacement(native):
    writes = []
    host = _host(native, lambda values: writes.append(values) or {"changed": ["capacity"], "handle": None})
    context = _context("invalid")
    context["document"] = ship_roles.parse_roles("{invalid")
    assert host.load_roles(context)
    assert "illisible" in host.message.text()
    host.capacity_box.setValue(64)
    host.apply()
    assert writes[0]["capacity"] == 64 and "ship_roles_document" not in writes[0]
    assert not host.isVisible()


@pytest.fixture
def main_owner(native, settings, monkeypatch):
    app, owned = native
    settings = replace(settings, jobs_enabled=False, offline_mode=True, update_check=False)
    from emerit import collector
    from emerit.app import engine as engine_module
    from emerit.app import live as live_module

    for module in (collector, engine_module, live_module, qt):
        if hasattr(module, "datetime"):
            monkeypatch.setattr(module, "datetime", Frozen)
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.isoformat())
    prepare_database(settings)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    main = None
    try:
        main = qt.MainWindow(engine, settings)
        owned.append(main)
        main.resize(944, 740)
        main.show()
        app.processEvents()
        yield app, engine, main, settings
    finally:
        if main is not None:
            main.stop_views()
        engine.stop()


def test_transport_fleet_reopens_with_native_pads_and_a_separate_rare_goods_profile(main_owner):
    from tests.test_fleet import add, base
    from tests.test_fleet_mining_options import fitted
    from tests.test_ship_role_reader import _store

    _app, engine, main, settings = main_owner
    connection = db.connect(settings.db_path)
    try:
        add(connection, base()[:2] + [fitted(1, "Mandalay", 148), fitted(2, "PantherMkII", 1110)])
        document = ship_roles.convert_legacy(pad="L")
        _store(
            connection,
            replace(
                document,
                assignments=tuple(
                    (key, "medium_cargo" if key == "flood" else role) for key, role in document.assignments
                ),
            ),
        )
    finally:
        connection.close()
    engine._job_role_context()
    main.open_profile_editor()
    host = main.profile_editor
    assert host._roles_received
    form = host.roles_form
    for key in ("bulk_cargo", "medium_cargo"):
        role = form.roles[key]
        assert role.choice.currentText() == form.summaries[key].text() == "Comparer ma flotte"
        assert role.fleet_table.topLevelItemCount() == 2
        rows = [role.fleet_table.topLevelItem(index) for index in range(2)]
        assert {item.text(1) for item in rows} == {"M", "L"}
        assert any(item.text(2) == "148 t" for item in rows)
        assert all("équipement du" in item.text(3) for item in rows)
    assert form.roles["long_range_cargo"].choice.currentText() == "Réglages de transport actuels"
    assert form.roles["long_range_cargo"].fleet_table.topLevelItemCount() == 0
    assert "marchandises" not in form.roles["bulk_cargo"].reference.text().lower()
    profile = dict(qt.present.role_profile(engine.role_snapshot()).by_assignment)
    assert profile["power_transport"] != profile["flood"]
    assert all("flotte comparée (2)" in profile[key] for key in ("flood", "power_transport"))


def test_settings_and_destinations_share_one_draft_and_commit_all_roles_atomically(main_owner):
    app, engine, main, settings = main_owner
    main.open_profile_editor()
    host = main.profile_editor
    assert host._roles_context["status"] == "absent"
    host.capacity_box.setValue(64)
    planetary = host.roles_form.roles["planetary_mining"]
    planetary.fields["methods"].mode.setCurrentIndex(planetary.fields["methods"].mode.findData("user"))
    for key, box in planetary.fields["methods"].boxes.items():
        box.setChecked(key == "planetary")
    host.roles_form.assignment_boxes["power_transport"].setCurrentIndex(1)
    values = host.roles_form.values()
    assert dict(next(role for role in values.roles if role.role == "planetary_mining").overrides)["methods"].value == (
        "planetary",
    )
    host.hide()  # Qt.Popup may hide while moving from Destinations to Settings.
    main.ship_roles_button.click()
    app.processEvents()
    assert main.profile_editor is host and host.pages.currentIndex() == 1
    assert host.capacity_box.value() == 64 and host.roles_form.values() == values
    assert len(main.findChildren(destinations_qt.ProfileEditor)) == 1
    host.apply()
    app.processEvents()
    assert not host.isVisible() and engine.mining_capacity == 64
    conn = db.connect(settings.db_path)
    try:
        document = ship_role_reader.read_document(conn)
        assert document.status == "valid" and dict(document.assignments)["power_transport"] == "medium_cargo"
        assert dict(document.assignments)["rare_goods"] == "long_range_cargo"
        assert repo.get_meta(conn, repo.MINING_CAPACITY_META_KEY) == "64"
    finally:
        conn.close()


def test_main_invalid_roles_remain_preserved_and_general_apply_is_available(main_owner):
    app, engine, main, settings = main_owner
    engine._write("synthetic invalid", lambda conn: repo.set_meta(conn, ship_role_reader.META_KEY, "{invalid")).result(
        5
    )
    engine._role_inputs_changed("synthetic")
    main.ship_roles_button.click()
    app.processEvents()
    host = main.profile_editor
    assert host._roles_context["status"] == "invalid" and host.apply_button.isEnabled()
    host.capacity_box.setValue(48)
    QTest.keyClick(host.capacity_box, Qt.Key.Key_Return)
    app.processEvents()
    assert engine.mining_capacity == 48
    conn = db.connect(settings.db_path)
    try:
        assert repo.get_meta(conn, ship_role_reader.META_KEY) == "{invalid"
    finally:
        conn.close()


def test_explicit_cancel_discards_both_drafts_but_passive_hiding_keeps_them(native):
    host = _host(native, lambda _values: None)
    assert host.load_roles(_context())
    host.capacity_box.setValue(64)
    host.hide()
    assert not host.load(_state()) and host.capacity_box.value() == 64
    host.cancel()
    assert host.load(_state()) and host.capacity_box.value() == 0


@pytest.mark.parametrize("capacity", [64, 0])
def test_first_apply_converts_only_unchanged_inherited_roles(native, capacity):
    writes = []
    host = _host(native, lambda values: writes.append(values) or {"changed": ["ship_roles"], "handle": None})
    context = _context()
    context["document"] = ship_roles.convert_legacy(mining_capacity=32, methods=("laser",), pad="M")
    assert host.load_roles(context)
    laser = host.roles_form.roles["bulk_cargo"]
    laser.fields["capacity"].mode.setCurrentIndex(laser.fields["capacity"].mode.findData("user"))
    laser.fields["capacity"].edit.setText("32")
    laser.mode.setCurrentIndex(laser.mode.findData("custom"))
    zero = laser.fields["reserves"]
    zero.mode.setCurrentIndex(zero.mode.findData("user"))
    zero.edit.setText("0")
    unknown = laser.fields["loaded_range"]
    unknown.mode.setCurrentIndex(unknown.mode.findData("unknown"))
    before = host.roles_form.values()
    host.capacity_box.setValue(capacity)
    host.apply()
    submitted = {role.role: role for role in writes[0]["ship_roles_document"].roles}
    assert submitted["bulk_cargo"] == next(role for role in before.roles if role.role == "bulk_cargo")
    original = dict(submitted["bulk_cargo"].overrides)
    assert original["capacity"].value == 32 and original["reserves"].value == 0
    assert original["loaded_range"].value is None
    for key in ("laser_mining", "planetary_mining"):
        ground = dict(submitted[key].overrides)
        assert (ground["capacity"].value == capacity) if capacity else "capacity" not in ground
    assert dict(writes[0]["ship_roles_document"].assignments) == dict(context["document"].assignments)


def test_common_apply_reveals_the_folded_invalid_role_and_actual_input(native):
    app, _owned = native
    writes = []
    host = _host(native, lambda values: writes.append(values))
    assert host.load_roles(_context())
    role = host.roles_form.roles["long_range_cargo"]
    field = role.fields["capacity"]
    field.mode.setCurrentIndex(field.mode.findData("user"))
    field.edit.setText("bad number")
    host.roles_form.open_role("laser_mining")
    assert not role.isVisible()
    host.apply()
    app.processEvents()
    assert host.pages.currentIndex() == 1 and role.isVisible()
    assert field.edit.hasFocus() and not writes
    viewport = host.pages.widget(1).viewport()
    received_rect = QRect(field.edit.mapTo(viewport, QPoint()), field.edit.size())
    assert viewport.rect().intersects(received_rect)


def test_common_apply_focuses_the_visible_pad_and_shows_its_exact_error(native):
    app, _owned = native
    writes = []
    host = _host(native, lambda values: writes.append(values))
    assert host.load_roles(_context())
    role = host.roles_form.roles["medium_cargo"]
    field = role.fields["pad"]
    field.mode.setCurrentIndex(field.mode.findData("user"))
    assert field.pad.currentData() is None
    host.roles_form.open_role(None)
    host.apply()
    app.processEvents()
    assert role.isVisible() and field.pad.isVisible() and field.pad.hasFocus()
    assert not field.edit.isVisible() and not writes
    assert "Pad de cette configuration" in host.message.text()
    assert host.message.isVisible()


@pytest.mark.parametrize("failure", [False, True])
def test_table_reply_captured_before_a_role_commit_cannot_replace_current_cells_or_error(
    main_owner, monkeypatch, failure
):
    app, engine, main, _settings = main_owner
    engine._job_role_context()
    app.processEvents()
    held = []
    monkeypatch.setattr(main, "_request_view", lambda name, compute, apply: held.append((name, compute, apply)))
    if failure:

        def broken(*_args, **_kwargs):
            raise RuntimeError("Synthetic old-role error")

        monkeypatch.setattr(engine, "candidates_page", broken)
    main.refresh_candidates_table(force=True)
    assert held[-1][0] == "table"
    payload = held[-1][1]()
    captured = payload["ship_role_context_stamp"]
    assert captured == engine.role_context_stamp()
    main._table_error = "Current receipt stays visible"
    previous = main._table_quick, main.table_signature, main._last_run
    result = engine.set_profile(ship_roles_document=ship_roles.convert_legacy(), ship_roles_expected=None)
    result["handle"].result(5)
    assert captured != engine.role_context_stamp()
    held[-1][2](payload)
    assert (main._table_quick, main.table_signature, main._last_run) == previous
    assert main._table_error == "Current receipt stays visible"
    assert "candidates" in main.pending
    engine._job_role_context()
    held[-1][2](payload)
    assert (main._table_quick, main.table_signature, main._last_run) == previous
    assert main._table_error == "Current receipt stays visible"


def test_profile_summary_uses_received_roles_without_reading_the_physical_mining_ship(main_owner, monkeypatch):
    _app, engine, main, _settings = main_owner
    document = ship_roles.convert_legacy()
    role = ship_roles.RoleConfig(
        "laser_mining",
        "custom",
        overrides=(
            ("capacity", ship_roles.EvidenceValue(64, "user", "t")),
            ("reserves", ship_roles.EvidenceValue(0, "user", "t")),
            ("pad", ship_roles.EvidenceValue("M", "user")),
        ),
    )
    document = replace(document, roles=tuple(role if old.role == role.role else old for old in document.roles))
    engine.set_profile(ship_roles_document=document, ship_roles_expected=None)["handle"].result(5)
    monkeypatch.setattr(engine, "mining_ship", lambda: pytest.fail("A role profile read the physical mining ship"))
    main._show_profile()
    assert "en préparation" in main.profile_summary.text()
    engine._job_role_context()
    main._show_profile()
    assert "64 t" in main.profile_summary.text() and "configurations par activité" in main.profile_summary.text()
    assert "soute du vaisseau actuel" not in main.profile_summary.text()
