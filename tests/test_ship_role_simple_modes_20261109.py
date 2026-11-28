# SPDX-License-Identifier: GPL-3.0-or-later
"""The two-level role-source chooser preserves the four stored modes."""

from __future__ import annotations

from dataclasses import replace

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import i18n, ship_roles
from emerit.app.ship_roles_qt import ShipChoice, VehicleChoice
from tests.test_ship_roles_qt import KEY_A, KEY_B, REF, _document
from tests.test_ship_roles_qt import native as native


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("mode", ship_roles.MODES)
def test_existing_mode_projects_without_writing_or_changing_its_meaning(native, language, mode):
    _app, build = native
    i18n.install(language)
    writes = []
    form = build(lambda *args: writes.append(args))
    key = KEY_A if mode in ("follow_latest", "pinned", "custom") else None
    reference = REF if mode == "pinned" else None
    override = ship_roles.EvidenceValue(64, "user", "t", REF.timestamp)
    original = ship_roles.RoleConfig("bulk_cargo", mode, key, reference, (("capacity", override),))
    document = _document(role=original)
    form.load(document, choices=(ShipChoice(KEY_A, "A", REF), ShipChoice(KEY_B, "B", REF)))
    role = form.roles["bulk_cargo"]
    assert role.source_mode.currentData() == ("automatic" if mode == "automatic" else "choose")
    assert role.mode.currentData() == mode
    projected = next(config for config in form.values().roles if config.role == "bulk_cargo")
    assert projected.mode == original.mode and projected.ship_key == original.ship_key
    assert projected.loadout_reference == original.loadout_reference
    assert dict(projected.overrides) == dict(original.overrides)
    assert form._document is document and writes == []


def test_new_manual_choice_is_explicit_and_a_roundtrip_restores_partial_drafts(native):
    _app, build = native
    form = build()
    role = form.roles["bulk_cargo"]
    field = role.fields["capacity"]
    field.mode.setCurrentIndex(field.mode.findData("user"))
    field.edit.setText("12,")
    role.source_mode.setCurrentIndex(role.source_mode.findData("choose"))
    assert role.mode.currentIndex() == -1
    assert "choisir" in role.summary().casefold()
    with pytest.raises(ValueError, match="configuration"):
        role.value()
    assert form.reveal_error(ValueError("configuration")) is role.mode
    role.mode.setCurrentIndex(role.mode.findData("custom"))
    field.edit.setText("0")
    assert dict(role.value().overrides)["capacity"].value == 0
    role.source_mode.setCurrentIndex(role.source_mode.findData("automatic"))
    assert field.edit.text() == "12,"
    role.source_mode.setCurrentIndex(role.source_mode.findData("choose"))
    assert role.mode.currentData() == "custom" and field.edit.text() == "0"
    assert dict(role.value().overrides)["capacity"].value == 0


def test_draft_before_submode_selection_survives_return_from_automatic(native):
    _app, build = native
    form = build()
    role = form.roles["bulk_cargo"]
    field = role.fields["capacity"]
    role.source_mode.setCurrentIndex(role.source_mode.findData("choose"))
    assert role.mode.currentData() is None
    field.mode.setCurrentIndex(field.mode.findData("user"))
    field.edit.setText("7,")
    role.source_mode.setCurrentIndex(role.source_mode.findData("automatic"))
    role.source_mode.setCurrentIndex(role.source_mode.findData("choose"))
    assert role.mode.currentData() is None
    assert field.mode.currentData() == "user" and field.edit.text() == "7,"
    with pytest.raises(ValueError, match="configuration"):
        role.value()


def test_three_manual_modes_keep_independent_drafts_and_unavailable_pin(native):
    _app, build = native
    original = ship_roles.RoleConfig("bulk_cargo", "pinned", KEY_B, REF)
    form = build()
    form.load(_document(role=original), choices=(ShipChoice(KEY_A, "A", REF),))
    role = form.roles["bulk_cargo"]
    assert role.choice.currentData() == "unavailable"
    assert role.value().ship_key == KEY_B and role.value().loadout_reference == REF
    role.mode.setCurrentIndex(role.mode.findData("follow_latest"))
    assert role.choice.currentData() is None
    role.choice.setCurrentIndex(role.choice.findData(0))
    role.fields["capacity"].mode.setCurrentIndex(role.fields["capacity"].mode.findData("user"))
    role.fields["capacity"].edit.setText("42")
    role.mode.setCurrentIndex(role.mode.findData("pinned"))
    assert role.choice.currentData() == "unavailable"
    assert role.value().ship_key == KEY_B and role.value().loadout_reference == REF
    role.mode.setCurrentIndex(role.mode.findData("follow_latest"))
    assert role.choice.currentData() == 0
    assert dict(role.value().overrides)["capacity"].value == 42


def test_new_ship_never_receives_the_old_ships_automatic_value(native):
    _app, build = native
    original = ship_roles.RoleConfig("bulk_cargo", "follow_latest", KEY_A)
    observed = ship_roles.ShipObservation(
        KEY_A, REF, (("capacity", ship_roles.EvidenceValue(200, "observed", at=REF.timestamp)),)
    )
    resolved = ship_roles.resolve_role(original, (observed,))
    form = build()
    form.load(
        _document(role=original),
        choices=(ShipChoice(KEY_A, "A", REF), ShipChoice(KEY_B, "B", replace(REF, line_no=13))),
        resolved={"bulk_cargo": resolved},
    )
    role = form.roles["bulk_cargo"]
    assert "200" in role.fields["capacity"].source.text()
    role.choice.setCurrentIndex(2)
    assert "200" not in role.fields["capacity"].source.text()
    assert "inconnu" in role.fields["capacity"].source.text()


@pytest.mark.parametrize(
    ("key", "expected"), [("bulk_cargo", "flotte sera comparée"), ("long_range_cargo", "inconnues")]
)
def test_changing_to_automatic_describes_a_future_base_without_borrowing_old_data(native, key, expected):
    _app, build = native
    original = ship_roles.RoleConfig(key, "pinned", KEY_A, REF)
    observed = ship_roles.ShipObservation(
        KEY_A, REF, (("capacity", ship_roles.EvidenceValue(200, "observed", at=REF.timestamp)),)
    )
    form = build()
    form.load(
        _document(role=original),
        choices=(ShipChoice(KEY_A, "A", REF),),
        resolved={key: ship_roles.resolve_role(original, (observed,))},
    )
    role = form.roles[key]
    assert "200" in role.fields["capacity"].source.text()
    role.source_mode.setCurrentIndex(role.source_mode.findData("automatic"))
    assert "après application" in role.reference.text().lower() and expected in role.reference.text()
    assert "200" not in role.fields["capacity"].source.text()
    assert "inconnu" in role.fields["capacity"].source.text()


def test_vehicle_draft_is_restored_after_choice_list_drops_its_identity(native):
    _app, build = native
    old = ship_roles.EvidenceValue("old_vehicle", "user", at=REF.timestamp, source="manual")
    original = ship_roles.RoleConfig("planetary_mining", "custom", overrides=(("vehicle", old),))
    form = build()
    form.load(
        _document(role=original),
        vehicle_choices=(VehicleChoice("old_vehicle", "Old vehicle"), VehicleChoice("new_vehicle", "New vehicle")),
    )
    role = form.roles["planetary_mining"]
    field = role.fields["vehicle"]
    assert field.combo.currentData() == "old_vehicle"
    role.source_mode.setCurrentIndex(role.source_mode.findData("automatic"))
    field.receive_choices((VehicleChoice("new_vehicle", "New vehicle"),))
    field.combo.setCurrentIndex(field.combo.findData("new_vehicle"))
    field.receive_choices((VehicleChoice("new_vehicle", "New vehicle"),))
    assert field.combo.findData("old_vehicle") == -1
    role.source_mode.setCurrentIndex(role.source_mode.findData("choose"))
    assert role.mode.currentData() == "custom" and field.combo.currentData() == "old_vehicle"
    assert dict(role.value().overrides)["vehicle"] == old


def test_receiving_a_followed_cargo_hull_keeps_its_native_pad_and_the_saved_circuit(native):
    _app, build = native
    old_pad = ship_roles.EvidenceValue("L", "legacy", source="previous_setting")
    config = ship_roles.RoleConfig("bulk_cargo", "follow_latest", KEY_A, overrides=(("pad", old_pad),))
    evidence = ship_roles.ShipObservation(
        KEY_A,
        REF,
        (
            ("capacity", ship_roles.EvidenceValue(148, "observed", "t", REF.timestamp, "Loadout", REF)),
            ("pad", ship_roles.EvidenceValue("M", "documented", source="hull_size")),
        ),
    )
    doc = _document(role=config)
    doc = replace(doc, assignments=tuple((k, "bulk_cargo" if k == "rare_goods" else r) for k, r in doc.assignments))
    form = build()
    form.load(
        doc,
        choices=(ShipChoice(KEY_A, "Mandalay", REF, 148, "M"),),
        resolved={"bulk_cargo": ship_roles.resolve_role(config, (evidence,), destination_cargo=True)},
        automatic={"bulk_cargo": ship_roles.resolve_role(replace(config, overrides=()), (evidence,))},
    )
    role = form.roles["bulk_cargo"]
    assert "148 t" in role.reference.text() and "pad M" in role.reference.text()
    assert "Soute entière utilisée" in role.useful.text()
    assert role.fields["pad"].mode.currentData() == "automatic" and role.value() == config


def test_hidden_automatic_submode_is_disabled_for_keyboard_and_wheel(native):
    app, build = native
    form = build()
    form.open_role("bulk_cargo")
    role = form.roles["bulk_cargo"]
    role.source_mode.setCurrentIndex(role.source_mode.findData("choose"))
    role.mode.setCurrentIndex(role.mode.findData("follow_latest"))
    row = role.mode.findData("automatic")
    assert role.mode.view().isRowHidden(row) and not role.mode.model().item(row).isEnabled()
    role.mode.setFocus()
    QTest.keyClick(role.mode, Qt.Key.Key_Home)
    QTest.keyClick(role.mode, Qt.Key.Key_Up)
    point = role.mode.rect().center()
    event = QWheelEvent(
        QPointF(point),
        QPointF(role.mode.mapToGlobal(point)),
        QPoint(),
        QPoint(0, 120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.ScrollUpdate,
        False,
    )
    QApplication.sendEvent(role.mode, event)
    app.processEvents()
    assert role.source_mode.currentData() == "choose" and role.mode.currentData() != "automatic"


@pytest.mark.parametrize("raw", ["{", '{"version":99,"roles":{},"assignments":{}}'])
def test_unreadable_document_stays_opaque_and_never_writes(native, raw):
    _app, build = native
    writes = []
    form = build(lambda *args: writes.append(args))
    document = ship_roles.parse_roles(raw)
    form.load(document)
    assert form._document is document and form._document.raw == raw
    form.apply()
    assert writes == [] and not form.apply_button.isEnabled()
