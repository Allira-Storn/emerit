# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Coordinates use one explicit context and one default action; all data is synthetic."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import guide
from emerit.storage import db, repo
from tests.test_guide import IRIS_SYSTEM, NOW, _at, _status
from tests.test_guide import _no_window_left as _no_window_left  # noqa: F401
from tests.test_guide import base_window as base_window  # noqa: F401
from tests.test_guide import window as window  # noqa: F401


@pytest.fixture
def coordinates(window: Any, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    engine = window.engine
    conn = db.connect(engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        for address, identity, name, landable in (
            (IRIS_SYSTEM, 1, "Opal Plain", True),
            (IRIS_SYSTEM, 2, "Iris Vale 2", True),
            (IRIS_SYSTEM, 3, "Iris Vale 3", False),
            (IRIS_SYSTEM, 4, "Iris Vale 4", None),
            (IRIS_SYSTEM, 5, "Iris Vale 5", False),
            (IRIS_SYSTEM, 6, "Alias", True),
            (IRIS_SYSTEM, 7, "alias", True),
            (98765, 1, "Foreign 1", True),
        ):
            repo.upsert_body(
                conn,
                address,
                "Iris Vale" if address == IRIS_SYSTEM else "Foreign",
                identity,
                name,
                "Rocky body",
                "rocky",
                landable,
                100.0,
                0.1,
                _at(),
                "journal",
            )
        repo.upsert_body_mining_locations(conn, IRIS_SYSTEM, "Iris Vale", 5, "Iris Vale 5", 1, _at(), "journal")
        conn.commit()
    finally:
        conn.close()
    live = {"system_address": IRIS_SYSTEM, "star_system": "Iris Vale", "arrived_at": _at(-60)}
    monkeypatch.setattr(engine.live, "snapshot", lambda _now=None: dict(live))
    monkeypatch.setattr(engine, "surface_status", lambda: _status(1, 2))
    window.guide.set_mini_enabled(False)
    dialog = window.guide.open_coordinates()
    yield window, dialog, live
    dialog.close()


def test_body_choices_use_landing_evidence_and_only_the_frozen_system(coordinates: Any) -> None:
    window, dialog, live = coordinates
    names = [dialog.body.itemText(index) for index in range(dialog.body.count())]
    assert "Iris Vale 2" in names and "Iris Vale 5" in names
    assert "Iris Vale 3" not in names and "Iris Vale 4" not in names and "Foreign 1" not in names
    live.update(system_address=98765, star_system="Foreign", arrived_at=_at(10))
    dialog.body.setEditText("  oPaL pLaiN  ")
    target = dialog.target(3, 4)
    assert target is not None and target.body == "Opal Plain" and target.system_address == IRIS_SYSTEM
    assert target.radius is None and dialog.system_name == "Iris Vale"
    assert dialog.context.text() == "Système : Iris Vale"
    assert window.engine.route().steps == ()


@pytest.mark.parametrize("body", ["Free full body", "Iris Vale 4", "Foreign 1", "makal"])
def test_free_points_never_inherit_known_context_metadata(coordinates: Any, body: str) -> None:
    window, dialog, _live = coordinates
    dialog.body.setEditText(f"  {body}  ")
    target = dialog.target(3, 4)
    assert target is not None and target.body == body
    assert (target.system_address, target.system, target.radius) == (None, None, None)
    assert "Corps inconnu" in dialog.body_note.text()
    dialog.add(3, 4)
    stored = guide.Route.from_json(window.engine.route().as_json()).steps[0]
    assert (stored.system_address, stored.system, stored.radius) == (None, None, None)
    assert dialog.isVisible()


@pytest.mark.parametrize("body", ["", " Iris Vale 3 ", "ALIAS"])
def test_invalid_or_ambiguous_bodies_refuse_buttons_and_direct_slots(coordinates: Any, body: str) -> None:
    window, dialog, _live = coordinates
    dialog.body.setEditText(body)
    dialog.field.setText("3 / 4")
    assert not dialog.go_button.isEnabled() and not dialog.add_button.isEnabled()
    dialog.go(3, 4)
    dialog.add(3, 4)
    assert dialog.target(3, 4) is None and dialog.isVisible() and not window.engine.route().steps


def test_explicit_selection_resolves_a_case_collision(coordinates: Any) -> None:
    _window, dialog, _live = coordinates
    index = dialog.body.findText("Alias")
    dialog.body.setCurrentIndex(index)
    dialog.body.activated.emit(index)
    target = dialog.target(3, 4)
    assert target is not None and target.body == "Alias" and target.system_address == IRIS_SYSTEM


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Enter])
@pytest.mark.parametrize("field", ["body", "coordinates"])
def test_enter_runs_go_once_from_either_valid_field(coordinates: Any, key: Qt.Key, field: str) -> None:
    window, dialog, _live = coordinates
    dialog.field.setText("3 / 4")
    calls: list[guide.Step] = []
    window.guide.go_to = calls.append
    editor = dialog.body.lineEdit() if field == "body" else dialog.field.edit
    editor.setFocus()
    QApplication.processEvents()
    QTest.keyClick(editor, key)
    assert len(calls) == 1 and not dialog.isVisible()


@pytest.mark.parametrize("text", ["", "unreadable", "91 / 4", "3 / 361", "nan / 4"])
def test_invalid_coordinates_keep_the_dialog_open_on_enter(coordinates: Any, text: str) -> None:
    window, dialog, _live = coordinates
    dialog.field.setText(text)
    QTest.keyClick(dialog.field.edit, Qt.Key.Key_Return)
    assert not dialog.go_button.isEnabled() and dialog.isVisible() and not window.engine.route().steps


def test_add_is_repeatable_without_duplication_and_close_preserves_the_add(coordinates: Any) -> None:
    window, dialog, _live = coordinates
    dialog.field.setText("3 / 4")
    dialog.add_button.click()
    dialog.add_button.click()
    assert len(window.engine.route().steps) == 1 and dialog.isVisible()
    assert dialog.field.text() == "3 / 4" and "étape 1" in dialog.message.text()
    before = window.engine.route()
    dialog.close_button.click()
    assert not dialog.isVisible() and window.engine.route() == before


def test_reopening_without_context_discards_the_previous_body(coordinates: Any) -> None:
    window, dialog, live = coordinates
    dialog.close()
    live.clear()
    window.engine.surface_status = lambda: None
    window.guide.open_coordinates()
    assert dialog.body.currentText() == "" and dialog.body.count() == 0
    assert dialog.system_address is None and "Système inconnu" in dialog.context.text()
    QTest.keyClick(dialog, Qt.Key.Key_Escape)
    assert not dialog.isVisible() and not window.engine.route().steps


def test_case_insensitive_legacy_points_keep_address_contradictions_separate() -> None:
    known = guide.point("Opal Plain", 3, 4, system_address=IRIS_SYSTEM, radius=1000)
    legacy = replace(known, body=" opal plain ")
    assert known.same_place(legacy)
    assert not known.same_place(replace(legacy, system_address=98765))
    assert not known.same_place(replace(legacy, system_address=None))
    assert guide.guidance(_status(1, 2), legacy, system_address=IRIS_SYSTEM) is not None
    assert guide.guidance(_status(1, 2), legacy, system_address=98765) is None


@pytest.mark.parametrize("radius", [0, -1, float("nan"), float("inf")])
def test_unusable_radii_cannot_compute_guidance_or_arrivals(radius: float) -> None:
    target = guide.point("Opal Plain", 1, 2)
    route, _step = guide.go_to(guide.Route(), target)
    status = replace(_status(1, 2), radius=radius)
    shown = guide.view(route, status, now=NOW)
    assert shown.guidance is None and not shown.arrival_due


def test_reading_before_live_arrival_cannot_guide_or_be_lent_to_a_target(coordinates: Any) -> None:
    window, dialog, live = coordinates
    live["arrived_at"] = _at(1)
    dialog.body.setEditText("opal plain")
    target = dialog.target(1, 2)
    assert target is not None and target.radius is None
    window.engine.go_to(target)
    shown = window.engine.guidance_tick()
    assert shown.guidance is None and not shown.arrival_due and not shown.position_compatible
    assert shown.status is not None and shown.age == 0
    assert not window.engine.route().steps[0].reached


def test_actions_menu_uses_the_same_dialog_and_only_one_active_shortcut(coordinates: Any) -> None:
    window, dialog, _live = coordinates
    dialog.close()
    menu = window.context_bar.actions_menu
    menu.aboutToShow.emit()
    action = menu.actions()[0]
    assert action.text() == "Aller à des coordonnées…\tCtrl+G" and action.shortcut().isEmpty()
    action.trigger()
    assert window.guide.dialog is dialog and dialog.isVisible()


def test_visible_ground_facet_keeps_its_system_without_a_selected_body(
    coordinates: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, dialog, _live = coordinates
    panel = SimpleNamespace(address=98765, system_name="Foreign", body=None)
    current = SimpleNamespace(ground_panel=panel, facet=lambda: "ground")
    monkeypatch.setattr(window.tabs, "currentWidget", lambda: current)
    dialog.prepare()
    assert dialog.system_address == 98765 and dialog.body.currentText() == ""
    assert [dialog.body.itemText(index) for index in range(dialog.body.count())] == ["Foreign 1"]


def test_stopped_route_keeps_the_previous_contract_without_a_player_position() -> None:
    route, _step, _already = guide.add(guide.Route(), guide.point("Opal Plain", 3, 4))
    shown = guide.view(route, _status(1, 2), now=NOW)
    assert shown.state == guide.OFF and shown.status is None
    assert all(leg.distance is None for leg in guide.legs(shown.route, shown.status).values() if leg.from_you)


def test_available_position_ages_without_replacing_the_point_or_add_result(coordinates: Any) -> None:
    window, dialog, _live = coordinates
    dialog.field.setText("3 / 4")
    dialog.add_button.click()
    result = dialog.message.text()
    window.engine.clock = lambda: NOW + timedelta(seconds=120)
    dialog.position_timer.timeout.emit()
    assert "2 min" in dialog.position_note.text() and not dialog.position_note.isHidden()
    assert dialog.field.text() == "3 / 4" and dialog.message.text() == result
    dialog.take_here()
    assert dialog.field.position() == (1, 2) and "2 min" in dialog.position_note.text()
    dialog.close()
    assert not dialog.position_timer.isActive()
