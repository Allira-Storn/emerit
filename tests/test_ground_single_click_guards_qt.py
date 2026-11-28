# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Ordinary ground-row clicks preserve dedicated actions and guarded editable values."""

from __future__ import annotations

import sys
from datetime import UTC, datetime

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QStyle, QStyleOptionViewItem

from emerit import ground, i18n
from emerit.app import ground_qt, guide_qt
from emerit.storage import repo
from tests.test_ground_drafts import _question
from tests.test_ground_entry import _line, _refresh
from tests.test_ground_same_location import _rows, survey  # noqa: F401


@pytest.fixture(autouse=True)
def frozen_clocks(monkeypatch):
    from emerit.app import engine  # noqa: F401 - import before freezing, never construct here

    now = datetime(2026, 10, 7, 12, tzinfo=UTC)

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz is not None else now.replace(tzinfo=None)

    for name, module in tuple(sys.modules.items()):
        if name.startswith("emerit") and getattr(module, "datetime", None) is datetime:
            monkeypatch.setattr(module, "datetime", Frozen)
    monkeypatch.setattr(repo, "now_iso", lambda: now.isoformat())


def _click(panel, row, column):
    item = panel.table.item(row, column)
    assert item is not None
    panel.table.scrollToItem(item)
    QApplication.processEvents()
    point = panel.table.visualItemRect(item).center()
    assert panel.table.viewport().visibleRegion().contains(point)
    QTest.mouseClick(panel.table.viewport(), Qt.MouseButton.LeftButton, pos=point)
    QApplication.processEvents()


@pytest.mark.parametrize("survey", [("fr", "light")], indirect=True)
def test_single_click_after_sort_edits_the_physical_child_identity(survey):  # noqa: F811
    main, panel, parent, child, *_ = survey
    before = _rows(main)
    panel.unfolded.add(ground.spot_home(parent))
    panel._render()
    panel.sort_by(ground_qt.NOTE_COLUMN)
    row = _line(panel, 17, "A")
    assert panel._line(row)[1]["deposit"].id == child
    _click(panel, row, ground_qt.DEPOSITS_COLUMN)
    assert panel.editing_deposit is not None and panel.editing_deposit.id == child
    assert panel.form_mode == "deposit" and panel.note.text() == "first"
    assert panel.coordinates_field.position() == (1.001, 2.001)
    assert _rows(main) == before


@pytest.mark.parametrize("survey", [("fr", "light")], indirect=True)
def test_dedicated_route_fold_and_depletion_clicks_do_not_open_an_editor(survey, monkeypatch):  # noqa: F811
    main, panel, parent, child, *_ = survey
    main._ui_state = lambda _key: None
    actions = guide_qt.GuideActions(main)
    actions.timer.stop()
    panel.guide = actions
    panel._render()
    before = _rows(main)
    edits, writes = [], []
    original_edit, original_write = panel._edit_row, main.engine.save_ground_deposit

    def edit(*args):
        edits.append(args)
        return original_edit(*args)

    def write(*args, **kwargs):
        writes.append((args, kwargs))
        return original_write(*args, **kwargs)

    monkeypatch.setattr(panel, "_edit_row", edit)
    monkeypatch.setattr(main.engine, "save_ground_deposit", write)
    _click(panel, _line(panel, 18), ground_qt.ADD_COLUMN)
    assert len(main.engine.route().steps) == 1 and main.engine.route().steps[0].number == 18
    _click(panel, _line(panel, 17), ground_qt.GO_COLUMN)
    assert main.engine.route().current_step is not None and main.engine.route().current_step.spot_id == parent
    assert edits == [] and _rows(main) == before
    key = ground.spot_home(parent)
    was_open = key in panel.unfolded
    _click(panel, _line(panel, 17), ground_qt.NUMBER_COLUMN)
    assert (key in panel.unfolded) is not was_open
    assert edits == []
    panel.unfolded.add(key)
    panel._render()
    row = _line(panel, 17, "A")
    item = panel.table.item(row, ground_qt.STATE_COLUMN)
    panel.table.scrollToItem(item)
    QApplication.processEvents()
    option = QStyleOptionViewItem()
    option.initFrom(panel.table)
    option.rect = panel.table.visualItemRect(item)
    option.features |= QStyleOptionViewItem.ViewItemFeature.HasCheckIndicator
    option.checkState = item.checkState()
    check = panel.table.style().subElementRect(
        QStyle.SubElement.SE_ItemViewItemCheckIndicator, option, panel.table.viewport()
    )
    assert not check.isEmpty() and panel.table.viewport().visibleRegion().contains(check.center())
    QTest.mouseClick(panel.table.viewport(), Qt.MouseButton.LeftButton, pos=check.center())
    _refresh(main, panel)
    assert edits == [] and len(writes) == 1
    parents, children = _rows(main)
    assert parents == before[0]
    changed = next(value for value in children if value["id"] == child)
    assert changed["state"] == "exhausted"
    assert {key: value for key, value in changed.items() if key != "state"} == {
        key: value
        for key, value in next(value for value in before[1] if value["id"] == child).items()
        if key != "state"
    }


@pytest.mark.parametrize("survey", [("fr", "light")], indirect=True)
def test_manually_entered_dash_is_invalid_while_signed_zero_values_remain_valid(survey):  # noqa: F811
    main, panel, *_ = survey
    before = _rows(main)
    panel.edit_line(_line(panel, 18))
    panel.coordinates.setText("-")
    panel.save()
    QApplication.processEvents()
    assert panel.coordinates.text() == "-" and panel.coordinates_field.readout.text()
    assert panel.coordinates.hasFocus() and _rows(main) == before
    for text, expected in (("0 / -0", (0.0, 0.0)), ("-0,5000 / 0", (-0.5, 0.0))):
        panel.coordinates.setText(text)
        assert panel.coordinates_field.validate() is True
        assert panel.coordinates_field.position() == expected
    assert guide_qt.coordinates_text(None, None) == "-"
    assert _rows(main) == before


@pytest.mark.parametrize("survey", [("fr", "light")], indirect=True)
def test_a_physical_deposit_still_requires_coordinates(survey):  # noqa: F811
    main, panel, parent, child, *_ = survey
    before = _rows(main)
    panel.unfolded.add(ground.spot_home(parent))
    panel._render()
    panel.edit_line(_line(panel, 17, "A"))
    assert panel.editing_deposit.id == child
    panel.coordinates_field.clear()
    panel.save()
    QApplication.processEvents()
    assert panel.coordinates_field.readout.text() == i18n.tr(ground_qt.NO_POSITION_WORDS)
    assert panel.coordinates.hasFocus() and _rows(main) == before


@pytest.mark.parametrize("survey", [("fr", "light")], indirect=True)
def test_refused_replacement_keeps_the_current_draft_and_database(survey, monkeypatch):  # noqa: F811
    main, panel, *_ = survey
    before = _rows(main)
    panel.edit_line(_line(panel, 18))
    identity = panel.editing.id
    panel.note.setText("Keep this unsaved edit")
    draft = panel._draft_signature()
    questions = _question(monkeypatch, QMessageBox.StandardButton.No)
    _click(panel, _line(panel, 17), ground_qt.DEPOSITS_COLUMN)
    assert len(questions) == 1 and panel.editing.id == identity
    assert panel._draft_signature() == draft and _rows(main) == before


@pytest.mark.parametrize("survey", [("fr", "light")], indirect=True)
def test_an_accepted_dialog_cannot_admit_a_row_after_command_invalidation(survey, monkeypatch):  # noqa: F811
    main, panel, *_ = survey
    before = _rows(main)
    panel.edit_line(_line(panel, 18))
    identity = panel.editing.id
    panel.note.setText("Keep this draft after the source was retired")
    draft = panel._draft_signature()
    questions = []

    class Question(QMessageBox):
        @staticmethod
        def question(*args):
            questions.append(args)
            panel.invalidate_commands()
            return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(ground_qt, "QMessageBox", Question)
    _click(panel, _line(panel, 17), ground_qt.DEPOSITS_COLUMN)
    assert len(questions) == 1 and panel._cache_commands_current is False
    assert panel.editing.id == identity and panel._draft_signature() == draft
    assert _rows(main) == before
