# SPDX-License-Identifier: GPL-3.0-or-later
"""The third assignment uses its own codec default and leaves the RAM source alone."""

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from emerit import ship_roles
from emerit.app.rare_circuit_qt import RareCircuitPanel
from tests.test_rare_role_native_qt import SourceEngine
from tests.test_ship_roles_qt import _document
from tests.test_ship_roles_qt import native as native


def test_rare_assignment_defaults_to_long_range_and_is_independent_of_other_cargo(native):
    app, build = native
    form = build()
    assert tuple(form.assignment_boxes) == ("power_transport", "flood", "rare_goods")
    rare = form.assignment_boxes["rare_goods"]
    assert tuple(rare.itemData(i) for i in range(rare.count())) == ship_roles.ASSIGNMENTS["rare_goods"]
    assert rare.currentData() == "long_range_cargo"
    form.assignments_button.click()
    for key in ("power_transport", "flood"):
        form.assignment_boxes[key].setFocus()
        QTest.keyClick(form.assignment_boxes[key], Qt.Key.Key_End)
    app.processEvents()
    assert rare.currentData() == "long_range_cargo"
    rare.setCurrentIndex(rare.findData("bulk_cargo"))
    values = dict(form.values().assignments)
    assert values == {
        **dict(_document().assignments),
        "power_transport": "medium_cargo",
        "flood": "medium_cargo",
        "rare_goods": "bulk_cargo",
    }


def test_apply_receipt_preserves_the_source_menu_and_cancel_discards_the_third_draft(native):
    _app, build = native
    writes = []
    engine = SourceEngine()
    engine.select_rare_plan_source("role")
    form = build(lambda document, finish: writes.append((document, finish)))
    panel = RareCircuitPanel(lambda *_args: None, form, change_source=engine.select_rare_plan_source)
    panel.receive_source(engine.rare_plan_source)
    form.assignment_boxes["rare_goods"].setCurrentIndex(2)
    form.apply()
    assert len(writes) == 1 and engine.rare_plan_source == panel.source_box.currentData() == "role"
    assert dict(writes[0][0].assignments)["rare_goods"] == "medium_cargo"
    writes[0][1](True, "")
    assert engine.rare_plan_source == panel.source_box.currentData() == "role"
    assert dict(form._document.assignments)["rare_goods"] == "medium_cargo"
    form.assignment_boxes["rare_goods"].setCurrentIndex(0)
    QTest.keyClick(form, Qt.Key.Key_Escape)
    assert dict(form.values().assignments)["rare_goods"] == "medium_cargo"
