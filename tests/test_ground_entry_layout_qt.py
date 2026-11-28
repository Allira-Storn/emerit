# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""The integrated ground entry has a real adjustable height and one scroll owner."""

from __future__ import annotations

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFrame

from emerit.app import ground_qt
from tests.test_ground_entry import _line
from tests.test_ground_same_location import _rows
from tests.test_ground_single_click_entry_qt import click_cell, frozen_business_clocks, survey  # noqa: F401


def settle():
    for _ in range(6):
        QApplication.processEvents()


def drag_entry_boundary(panel, pixels):
    """Drag the visible table/form boundary through actual Qt pointer events."""
    frame = panel.findChild(QFrame, "groundForm")
    assert frame is not None and frame.isVisible()
    splitter = getattr(panel, "entry_split", None)
    if splitter is not None:
        handle = splitter.handle(1)
        global_start = handle.mapToGlobal(handle.rect().center())
    else:
        # The received parent has a plain layout gap at this same visible boundary.
        point = frame.mapTo(panel, QPoint(frame.width() // 2, -2))
        assert panel.rect().contains(point)
        global_start = panel.mapToGlobal(point)
    target = QApplication.widgetAt(global_start)
    assert target is not None and (target is panel or panel.isAncestorOf(target))
    before = {
        "field_height": panel.form_scroll.height(),
        "field_maximum_height": panel.form_scroll.maximumHeight(),
        "frame_height": frame.height(),
        "pointer_target": type(target).__name__,
    }
    QTest.mousePress(target, Qt.MouseButton.LeftButton, pos=target.mapFromGlobal(global_start))
    for fraction in range(1, 5):
        destination = global_start + QPoint(0, -pixels * fraction // 4)
        QTest.mouseMove(target, target.mapFromGlobal(destination), delay=5)
        settle()
    QTest.mouseRelease(target, Qt.MouseButton.LeftButton, pos=target.mapFromGlobal(global_start + QPoint(0, -pixels)))
    settle()
    return before, {
        "field_height": panel.form_scroll.height(),
        "field_maximum_height": panel.form_scroll.maximumHeight(),
        "frame_height": frame.height(),
    }


def test_dragging_the_visible_entry_boundary_really_increases_usable_field_height(survey):  # noqa: F811
    main, panel, *_ = survey
    main.resize(944, 900)
    panel.form_toggle.setChecked(True)
    settle()
    saved, draft = _rows(main), panel._draft_signature()
    distance = max(64, panel.fontMetrics().lineSpacing() * 6)
    before, after = drag_entry_boundary(panel, distance)
    assert _rows(main) == saved and panel._draft_signature() == draft
    assert after["field_height"] >= before["field_height"] + min(32, distance // 3), {
        "before": before,
        "after": after,
        "drag_pixels_up": distance,
    }


def test_folding_the_entry_keeps_its_open_height_and_modified_draft_in_memory(survey):  # noqa: F811
    main, panel, parent, *_ = survey
    main.resize(944, 900)
    settle()
    click_cell(panel, _line(panel, 17), ground_qt.NOTE_COLUMN)
    assert panel.editing is not None and panel.editing.id == parent
    panel.note.selectAll()
    QTest.keyClicks(panel.note, "Keep this entry while resizing")
    before_rows, before_draft = _rows(main), panel._draft_signature()
    drag_entry_boundary(panel, max(64, panel.fontMetrics().lineSpacing() * 6))
    frame = panel.findChild(QFrame, "groundForm")
    expanded = frame.height()
    QTest.mouseClick(panel.form_toggle, Qt.MouseButton.LeftButton)
    settle()
    assert not panel.form_body.isVisible() and frame.height() < expanded // 2
    assert panel.edit_button.isVisible() and panel.new_button.isVisible()
    QTest.mouseClick(panel.form_toggle, Qt.MouseButton.LeftButton)
    settle()
    assert panel.form_body.isVisible()
    assert abs(frame.height() - expanded) <= panel.fontMetrics().lineSpacing()
    assert panel._draft_signature() == before_draft and _rows(main) == before_rows
