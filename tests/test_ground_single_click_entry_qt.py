# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Ordinary ground-row gestures open the right draft without inventing coordinates."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from typing import Any

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import ground
from emerit.app import engine, ground_qt  # noqa: F401 - loaded before clocks are frozen
from emerit.storage import repo
from tests.test_ground_entry import _line, _refresh
from tests.test_ground_same_location import ADDRESS, BODY, STAMP, _rows
from tests.test_ground_same_location import survey as inherited_survey

NOW = datetime(2026, 7, 7, 12, tzinfo=UTC)


@pytest.fixture(autouse=True)
def frozen_business_clocks(monkeypatch):
    """Freeze business time before Settings, Engine and the Qt panel are constructed."""

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)

        @classmethod
        def utcnow(cls):
            return NOW.replace(tzinfo=None)

    for name, module in tuple(sys.modules.items()):
        if name.startswith("emerit") and getattr(module, "datetime", None) is datetime:
            monkeypatch.setattr(module, "datetime", Frozen)
    monkeypatch.setattr(repo, "now_iso", lambda: STAMP)


@pytest.fixture(params=[("fr", "light")])
def survey(settings, request, monkeypatch):
    """Reuse the received synthetic panel fixture with one causal language/theme."""
    yield from inherited_survey.__wrapped__(settings, request, monkeypatch)


def click_cell(panel: Any, row: int, column: int) -> None:
    """Send a real Qt pointer click to a visible native table cell."""
    item = panel.table.item(row, column)
    assert item is not None
    panel.table.scrollToItem(item)
    QApplication.processEvents()
    rect = panel.table.visualItemRect(item)
    assert not rect.isEmpty() and panel.table.viewport().rect().contains(rect.center())
    QTest.mouseClick(panel.table.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    QApplication.processEvents()


def test_one_real_ordinary_cell_click_after_sorting_opens_the_selected_location(survey):
    main, panel, parent, _first, _language, _mode = survey
    main.resize(1920, 800)
    QApplication.processEvents()
    header = panel.table.horizontalHeader()
    column = ground_qt.NOTE_COLUMN
    point = QPoint(header.sectionViewportPosition(column) + header.sectionSize(column) // 2, header.height() // 2)
    assert header.viewport().rect().contains(point)
    QTest.mouseClick(header.viewport(), Qt.MouseButton.LeftButton, pos=point)
    QApplication.processEvents()
    assert panel._sort[0] == column
    row = _line(panel, 17)
    before = _rows(main)
    click_cell(panel, row, ground_qt.NOTE_COLUMN)
    assert panel.editing is not None and panel.editing.id == parent
    assert panel.form_mode == "spot" and panel.number.value() == 17 and panel.note.text() == "parent untouched"
    assert _rows(main) == before


def test_reopening_an_unpositioned_saved_location_commits_its_note_without_cleaning_the_input(survey):
    main, panel, *_ = survey
    main.engine.save_ground_spot(ADDRESS, BODY, None, 6, None, None, [], None, "before edit")
    _refresh(main, panel)
    target = next(row for row in _rows(main)[0] if row["number"] == 6)
    assert target["latitude"] is None and target["longitude"] is None
    click_cell(panel, _line(panel, 6), ground_qt.NOTE_COLUMN)
    QTest.mouseClick(panel.edit_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert panel.editing is not None and panel.editing.id == target["id"]
    injected_coordinates = panel.coordinates.text()
    panel.note.selectAll()
    QTest.keyClicks(panel.note, "updated without touching coordinates")
    QTest.mouseClick(panel.save_button, Qt.MouseButton.LeftButton)
    _refresh(main, panel)
    saved = next(row for row in _rows(main)[0] if row["id"] == target["id"])
    actual = {
        "loaded_coordinate_input": injected_coordinates,
        "note": saved["note"],
        "latitude": saved["latitude"],
        "longitude": saved["longitude"],
    }
    assert actual == {
        "loaded_coordinate_input": "",
        "note": "updated without touching coordinates",
        "latitude": None,
        "longitude": None,
    }


@pytest.mark.parametrize("latitude,longitude", [(-36.215, 70.6123), (0.0, 0.0)])
def test_an_existing_signed_or_zero_position_remains_real_editable_input(survey, latitude, longitude):
    main, panel, parent, *_ = survey
    main.engine.save_ground_spot(ADDRESS, BODY, parent, 17, latitude, longitude, [], None, "position retained")
    _refresh(main, panel)
    click_cell(panel, _line(panel, 17), ground_qt.NOTE_COLUMN)
    assert panel.editing is not None and panel.editing.id == parent
    assert ground.read_coordinates(panel.coordinates.text()) == ((latitude, longitude), None)
    assert panel.coordinates_field.validate()


def test_compatible_double_click_on_the_same_edited_object_keeps_its_modified_draft(survey, monkeypatch):
    main, panel, parent, *_ = survey
    click_cell(panel, _line(panel, 17), ground_qt.NOTE_COLUMN)
    assert panel.editing is not None and panel.editing.id == parent
    panel.note.selectAll()
    QTest.keyClicks(panel.note, "keep this draft")
    before = panel._draft_signature(), panel._form_baseline, _rows(main)
    calls = []

    def replacement(*args, **kwargs):
        calls.append((args, kwargs))
        return False

    monkeypatch.setattr(panel, "_allow_replace", replacement)
    item = panel.table.item(_line(panel, 17), ground_qt.NOTE_COLUMN)
    QTest.mouseDClick(panel.table.viewport(), Qt.MouseButton.LeftButton, pos=panel.table.visualItemRect(item).center())
    QApplication.processEvents()
    assert (panel._draft_signature(), panel._form_baseline, _rows(main)) == before
    assert not calls and panel.note.text() == "keep this draft"
