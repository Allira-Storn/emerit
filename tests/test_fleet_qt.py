# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Exercise advice-ship choice with native Qt and fixed synthetic observations."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import i18n
from emerit.app.fleet_qt import FleetSelector

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)
INVENTORY_AT = "2026-09-14T19:59:00Z"
EQUIPMENT_AT = "2026-09-14T19:00:00Z"
KEY_A = ("synthetic-dataset", "synthetic-scope", 0, "first-acquisition")
KEY_B = ("synthetic-dataset", "synthetic-scope", 1, "second-acquisition")


def _ship(key, *, name=None, ownership="stored"):
    return {
        "key": key,
        "ship_id": key[2],
        "model": "python",
        "name": name,
        "ident": None,
        "ownership": ownership,
        "at": EQUIPMENT_AT,
        "status": "received",
    }


def _snapshot(*, chosen=None, current=KEY_A, capacity=192, names=False):
    ships = [_ship(KEY_A, name="Synthetic Cargo" if names else None), _ship(KEY_B)]
    target = chosen or current
    ship = next(item for item in ships if item["key"] == target)
    return {
        "status": "received",
        "complete": True,
        "reasons": [],
        "current_key": current,
        "inventory_at": INVENTORY_AT,
        "ships": ships,
        "selected": {
            "status": "received",
            "selection_key": chosen,
            "ship": ship,
            "is_current": target == current,
            "capacity": capacity,
            "at": EQUIPMENT_AT,
        },
    }


@pytest.fixture
def native(monkeypatch):
    # FleetSelector has no clock; all dates are supplied before it is constructed.
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    assert app.platformName() == "offscreen"
    app.setFont(QFont("Segoe UI", 9))
    i18n.install("fr")
    widgets = []

    def build(callback):
        widget = FleetSelector(callback)
        widget.resize(600, 260)
        widget.show()
        widgets.append(widget)
        app.processEvents()
        return widget

    yield app, build
    for widget in widgets:
        widget.close()
    app.processEvents()
    i18n.install("fr")


def test_keyboard_selects_distinct_same_model_then_returns_to_automatic_without_initial_write(native):
    app, build = native
    writes = []
    widget = build(writes.append)
    widget.receive(_snapshot(), None)
    app.processEvents()
    assert not writes and widget.combo.currentIndex() == 0
    assert widget.combo.itemText(1) != widget.combo.itemText(2)
    widget.combo.setFocus()
    QTest.keyClick(widget.combo, Qt.Key.Key_End)
    assert writes == [KEY_B] and "Chargement de ce vaisseau inconnu" in widget.context.text()
    QTest.keyClick(widget.combo, Qt.Key.Key_Home)
    assert writes == [KEY_B, None] and widget.combo.hasFocus()


def test_fresh_receipt_updates_capacity_and_equipment_date_without_emitting_another_choice(native):
    app, build = native
    writes = []
    widget = build(writes.append)
    widget.receive(_snapshot(chosen=KEY_B), KEY_B)
    widget.combo.setFocus()
    fresh = _snapshot(chosen=KEY_B, capacity=256)
    fresh["selected"]["at"] = NOW.isoformat()
    widget.receive(fresh, KEY_B)
    app.processEvents()
    assert not writes and widget.combo.hasFocus()
    assert "256 t" in widget.context.text() and "20:00:00 UTC" in widget.context.text()
    assert "19:59:00 UTC" in widget.context.text()


def test_explicit_unavailable_ship_is_preserved_until_keyboard_choice(native):
    app, build = native
    writes = []
    widget = build(writes.append)
    snapshot = _snapshot(chosen=KEY_B)
    snapshot["ships"][1]["ownership"] = "sold"
    snapshot["selected"]["status"] = "unavailable"
    widget.receive(snapshot, KEY_B)
    app.processEvents()
    assert not writes and widget.combo.currentText() == "Vaisseau sélectionné indisponible"
    assert "Choisis un autre vaisseau" in widget.context.text()
    widget.combo.setFocus()
    QTest.keyClick(widget.combo, Qt.Key.Key_Home)
    assert writes == [None]


def test_waiting_for_other_ship_never_borrows_current_capacity_or_equipment(native):
    _app, build = native
    widget = build(lambda _key: None)
    widget.receive(_snapshot(capacity=432), KEY_B, loading=True)
    assert "432" not in widget.context.text()
    assert "pas encore reçu" in widget.context.text() and "Chargement" in widget.context.text()
    assert "Actualisation" in widget.notice.text() and "19:59:00 UTC" in widget.context.text()


@pytest.mark.parametrize("capacity,expected", [(0, "0 t"), (None, "Capacité de soute inconnue")])
def test_capacity_zero_and_unknown_remain_distinct(native, capacity, expected):
    _app, build = native
    widget = build(lambda _key: None)
    widget.receive(_snapshot(capacity=capacity), None)
    assert expected in widget.context.text()


def test_long_received_name_is_plain_complete_text_at_half_width(native):
    app, build = native
    widget = build(lambda _key: None)
    snapshot = _snapshot(names=True)
    long_name = "<b>Synthetic Cargo</b> " + "Long received name " * 9
    snapshot["ships"][0]["name"] = long_name
    widget.receive(snapshot, None)
    widget.resize(450, 380)
    app.processEvents()
    assert long_name in widget.context.text()
    assert widget.context.textFormat() == Qt.TextFormat.PlainText
    assert widget.combo.geometry().right() < widget.width()
    assert widget.context.wordWrap() and widget.scope.wordWrap()


def test_bounded_list_keeps_selected_received_ship_and_qualifies_omitted_coques(native):
    _app, build = native
    widget = build(lambda _key: None)
    snapshot = _snapshot(chosen=KEY_B)
    snapshot["ships"] = [
        _ship(("synthetic-dataset", "synthetic-scope", index + 10, "acquisition")) for index in range(103)
    ]
    widget.receive(snapshot, KEY_B)
    assert widget.combo.count() == 101
    assert widget.combo.currentData() == KEY_B
    assert "Liste limitée à 100" in widget.notice.text()


def test_missing_identity_and_operation_do_not_claim_current_inventory(native):
    _app, build = native
    widget = build(lambda _key: None)
    snapshot = {
        "status": "unknown",
        "complete": False,
        "reasons": ["identity_unknown"],
        "mode": "Operation",
        "current_key": None,
        "ships": [],
    }
    widget.receive(snapshot, None)
    assert widget.combo.currentIndex() == 0
    assert "pas encore identifié" in widget.context.text()
    assert "Liste partielle" in widget.notice.text()
    assert "possession dans la galaxie principale non confirmée" in widget.notice.text()


def test_unchanged_receive_and_waiting_refresh_preserve_the_input_and_native_focus(native):
    app, build = native
    writes = []
    widget = build(writes.append)
    snapshot = _snapshot(chosen=KEY_B)
    before = deepcopy(snapshot)
    widget.receive(snapshot, KEY_B)
    widget.combo.setFocus()
    widget.receive(None, KEY_B, loading=True)
    app.processEvents()
    assert snapshot == before and not writes and widget.combo.hasFocus()
    assert widget.combo.currentData() == KEY_B and "192 t" in widget.context.text()
    assert "gardent leur date" in widget.notice.text()
