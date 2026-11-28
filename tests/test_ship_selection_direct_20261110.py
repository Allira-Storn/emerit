# SPDX-License-Identifier: GPL-3.0-or-later
"""Direct ship selection keeps role drafts, origins and durable submission separate."""

from __future__ import annotations

import re

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from emerit import i18n, ship_roles
from emerit.app.ship_roles_qt import ShipChoice
from tests.test_ship_roles_qt import KEY_A, KEY_B, REF, _document
from tests.test_ship_roles_qt import native as native


@pytest.mark.parametrize("language", ("fr", "en"))
def test_direct_action_chooses_no_ship_and_submits_only_on_apply(native, language):
    app, build = native
    i18n.install(language)
    submitted = []

    def receive(document, finish):
        submitted.append(document)
        finish(True, None)

    form = build(receive)
    old = ship_roles.EvidenceValue(1254, "legacy", "t", REF.timestamp, "previous_setting")
    resolved = ship_roles.ResolvedRole("laser_mining", "automatic", None, None, (("capacity", old),), (), "a")
    original = _document()
    form.load(
        original,
        choices=(ShipChoice(KEY_A, "Type-11", REF, 240, "M", ("laser",)),),
        resolved={"laser_mining": resolved},
    )
    form.open_role("laser_mining")
    role = form.roles["laser_mining"]
    capacity_pattern = r"(?<!\d)1[,\s\u202f]?254(?!\d)"
    assert role.choice.isVisible() and role.choice.currentIndex() == 0
    assert role.choice.currentText() == i18n.interface().tr("Comparer ma flotte")
    assert not role.advanced_body.isVisible() and re.search(capacity_pattern, role.fields["capacity"].source.text())
    role.choice.setFocus()
    QTest.keyClick(role.choice, Qt.Key.Key_Down)
    app.processEvents()
    assert role.source_mode.currentData() == "choose" and role.mode.currentData() == "follow_latest"
    assert role.choice.currentData() == 0 and "240" in role.reference.text() and "M" in role.reference.text()
    assert not submitted
    selected = role.value()
    assert selected.ship_key == KEY_A and "capacity" not in dict(selected.overrides)
    assert not re.search(capacity_pattern, role.fields["capacity"].source.text())
    form.apply()
    app.processEvents()
    assert len(submitted) == 1
    actual = next(item for item in submitted[0].roles if item.role == "laser_mining")
    assert actual == selected
    observation = ship_roles.ShipObservation(
        KEY_A, REF, (("capacity", ship_roles.EvidenceValue(240, "observed", "t", REF.timestamp)),)
    )
    resolved = ship_roles.resolve_role(actual, (observation,))
    assert resolved.field("capacity").value == 240 and resolved.field("capacity").origin == "observed"


def test_direct_action_preserves_each_draft_and_the_other_ship_override(native):
    _app, build = native
    form = build()
    form.load(_document(), choices=(ShipChoice(KEY_A, "First", REF), ShipChoice(KEY_B, "Second", REF)))
    form.open_role("laser_mining")
    role = form.roles["laser_mining"]
    field = role.fields["capacity"]
    field.mode.setCurrentIndex(field.mode.findData("user"))
    field.edit.setText("12,")
    role.choose_ship_button.click()
    assert role.choice.currentData() is None
    role.choice.setCurrentIndex(role.choice.findData(1))
    field.edit.setText("80")
    role.source_mode.setCurrentIndex(role.source_mode.findData("automatic"))
    assert field.edit.text() == "12,"
    role.choose_ship_button.click()
    assert role.choice.currentData() == 1 and field.edit.text() == "80"
    assert role.value().ship_key == KEY_B and dict(role.value().overrides)["capacity"].value == 80


def test_switching_from_an_inherited_large_hold_follows_the_selected_ships_own_pad_and_capacity(native):
    _app, build = native
    original = ship_roles.convert_legacy(mining_capacity=1254, pad="L", methods=("laser",))
    form = build()
    form.load(original, choices=(ShipChoice(KEY_A, "Type-11", REF, 240, "M", ("laser",)),))
    role = form.roles["laser_mining"]
    assert role.choice.currentText() == "Comparer ma flotte"
    role.choice.setCurrentIndex(1)
    assert role.value().mode == "follow_latest" and role.value().ship_key == KEY_A
    assert role.value().overrides == ()
    assert role.fields["capacity"].effective() == 240 and role.fields["pad"].effective() == "M"
    assert role.fields["methods"].effective() == ("laser",)
    role.choice.setCurrentIndex(0)
    assert role.value() == original.roles[0]


def test_empty_received_choices_are_not_a_silent_ship_selection(native):
    _app, build = native
    form = build()
    form.load(_document(), choices=())
    form.open_role("laser_mining")
    role = form.roles["laser_mining"]
    role.choose_ship_button.click()
    assert role.choice.count() == 1 and role.choice.currentData() is None
    assert "Aucun vaisseau reçu" in role.reference.text()
    with pytest.raises(ValueError, match="configuration"):
        role.value()


def test_bare_hull_and_compatible_vehicle_bay_have_distinct_previews(native):
    _app, build = native
    form = build()
    choice = ShipChoice(KEY_A, "Synthetic", REF, 276, "L", (), "mev_rhino", True)
    form.load(_document(), choices=(choice,))
    ring = form.roles["laser_mining"]
    ring.choice.setCurrentIndex(1)
    assert "aucune méthode de minage disponible" in ring.reference.text()
    ground = form.roles["planetary_mining"]
    ground.choice.setCurrentIndex(1)
    assert "présence du véhicule à vérifier" in ground.reference.text()
    assert ground.fields["vehicle"]._automatic.source == "compatible_hangar"


def test_unfitted_fleet_explains_the_historical_mining_estimate(native):
    _app, build = native
    form = build()
    form.load(_document(), choices=(ShipChoice(KEY_A, "Synthetic hull", None),))
    ring = form.roles["laser_mining"]
    assert ring.choice.currentData() is None
    assert "références de minage" in ring.reference.text()
