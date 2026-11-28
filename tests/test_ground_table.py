# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Ground column choices share the common table without changing identities or grouped actions."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import MethodType
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMainWindow

from emerit import i18n
from emerit.app import ground_qt
from emerit.app.engine import AppEngine
from emerit.app.qt import MainWindow
from emerit.journal.status import SurfaceStatus
from emerit.storage import db
from tests.test_ground_drafts import _body
from tests.test_ground_entry import _refresh
from tests.test_ground_same_location import ADDRESS, BODY, _rows, survey  # noqa: F401


def _preferences(main: Any) -> None:
    main._ui_state = main.engine.ui_state
    main._persisted = {}

    def persist(key: str, value: str) -> None:
        main._persisted[key] = value
        main.engine.set_ui_state(key, value)

    main._persist = persist


def _write(main: Any, statement: str, parameters: tuple[Any, ...] = ()) -> None:
    conn = db.connect(main.engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(statement, parameters)
        conn.commit()
    finally:
        conn.close()


def test_open_sheets_merge_pending_choices_before_sqlite_is_updated(survey: Any, monkeypatch: Any) -> None:  # noqa: F811
    main, panel, *_ = survey
    main._persisted = {}
    main._persist = MethodType(MainWindow._persist, main)
    main._ui_state = MethodType(MainWindow._ui_state, main)
    pending: list[tuple[str, str]] = []
    monkeypatch.setattr(main.engine, "set_ui_state", lambda key, value: pending.append((key, value)))
    other = ground_qt.GroundPanel(main, lambda name: "other:" + name)
    before = _rows(main)
    try:
        other.show_system(ADDRESS, "Synthetic")
        other.timer.stop()
        other.show()
        QApplication.processEvents()
        other.hide()
        panel.table.set_column_shown(ground_qt.NOTE_COLUMN, False)
        assert main.engine.ui_state(ground_qt.TABLE_COLUMNS_KEY) is None
        other.show()
        QApplication.processEvents()
        other.timer.stop()
        assert other.table.isColumnHidden(ground_qt.NOTE_COLUMN)
        other.show_system(ADDRESS, "Synthetic")
        assert other.table.isColumnHidden(ground_qt.NOTE_COLUMN)
        other.table.set_column_shown(ground_qt.COORDINATES_COLUMN, False)
        panel.show_system(ADDRESS, "Synthetic")
        assert panel.table.isColumnHidden(ground_qt.NOTE_COLUMN)
        assert panel.table.isColumnHidden(ground_qt.COORDINATES_COLUMN)
        assert len(pending) == 2 and main.engine.ui_state(ground_qt.TABLE_COLUMNS_KEY) is None
        other.table.reset_columns()
        menu = panel.table.columns_menu()
        assert menu.actions()[ground_qt.NOTE_COLUMN].isChecked()
        assert menu.actions()[ground_qt.COORDINATES_COLUMN].isChecked()
        assert _rows(main) == before
        menu.deleteLater()
    finally:
        other.timer.stop()
        other.deleteLater()


def test_sorted_headers_keep_their_label_and_indicator_when_cells_are_short(survey: Any) -> None:  # noqa: F811
    _main, panel, *_ = survey
    table = panel.table
    for column in range(table.columnCount()):
        table.set_column_shown(column, True)
        panel.sort_by(column)
        QApplication.processEvents()
        assert not table.isColumnHidden(column)
        assert table.columnWidth(column) >= table.horizontalHeader().sectionSizeFromContents(column).width()


def test_every_header_has_translated_help_and_identity_actions_cannot_disappear(survey: Any) -> None:  # noqa: F811
    main, panel, *_ = survey
    _preferences(main)
    before = _rows(main)
    table = panel.table
    assert not table.isSortingEnabled() and not table.list_keys
    assert all(table.horizontalHeaderItem(column).toolTip() for column in range(table.columnCount()))
    menu = table.columns_menu()
    actions = [action for action in menu.actions() if not action.isSeparator()]
    for column in (ground_qt.NUMBER_COLUMN, ground_qt.GO_COLUMN, ground_qt.ADD_COLUMN, ground_qt.DEPOSITS_COLUMN):
        assert actions[column].isChecked() and not actions[column].isEnabled()
        table.set_column_shown(column, False)
        assert not table.isColumnHidden(column)
    assert table.horizontalHeader().contextMenuPolicy() == Qt.ContextMenuPolicy.CustomContextMenu
    assert actions[-1].text() == i18n.tr("Colonnes par défaut")
    assert _rows(main) == before
    menu.deleteLater()


def test_empty_distance_is_optional_and_explicit_visibility_survives_body_and_language_changes(survey: Any) -> None:  # noqa: F811
    main, panel, *_ = survey
    _preferences(main)
    table = panel.table
    assert table.isColumnHidden(ground_qt.DISTANCE_COLUMN) and table.isColumnHidden(ground_qt.DIRECTION_COLUMN)
    table.set_column_shown(ground_qt.DISTANCE_COLUMN, True)
    table.set_column_shown(ground_qt.NOTE_COLUMN, False)
    before = _rows(main)
    panel.bodies.setCurrentIndex(_body(main, panel))
    assert not table.isColumnHidden(ground_qt.DISTANCE_COLUMN) and table.isColumnHidden(ground_qt.NOTE_COLUMN)
    i18n.install("en" if i18n.interface().code == "fr" else "fr")
    panel._render()
    assert not table.isColumnHidden(ground_qt.DISTANCE_COLUMN) and table.isColumnHidden(ground_qt.NOTE_COLUMN)
    assert json.loads(main.engine.ui_state(ground_qt.TABLE_COLUMNS_KEY)) == {"Distance": True, "Note": False}
    assert main.engine.ui_state("ground_route") is None and main.engine.ui_state("table_columns:markets") is None
    assert _rows(main) == before


def test_folded_child_note_and_unticked_depletion_are_not_empty_columns(survey: Any) -> None:  # noqa: F811
    main, panel, *_ = survey
    _write(main, "UPDATE ground_spots SET note = '', state = NULL")
    _write(main, "UPDATE bodies SET mining_locations = NULL")
    _refresh(main, panel)
    assert not any(child for _, child in panel.lines)
    assert all(not panel.table.item(row, ground_qt.NOTE_COLUMN).text() for row in range(panel.table.rowCount()))
    assert not panel.table.isColumnHidden(ground_qt.NOTE_COLUMN)
    assert not panel.table.isColumnHidden(ground_qt.STATE_COLUMN)
    entry = next(entry for entry in panel.rows if entry.get("number") == 17)
    panel.toggle(entry["key"])
    row = next(row for row, (_, child) in enumerate(panel.lines) if child is not None)
    assert panel.table.item(row, ground_qt.NOTE_COLUMN).text() == "first"
    assert panel.table.item(row, ground_qt.STATE_COLUMN).checkState() == Qt.CheckState.Unchecked
    panel.toggle(entry["key"])
    assert not panel.table.isColumnHidden(ground_qt.NOTE_COLUMN) and not panel.table.isColumnHidden(
        ground_qt.STATE_COLUMN
    )


def test_manual_note_width_survives_refresh_resize_hide_show_and_default_columns(survey: Any) -> None:  # noqa: F811
    main, panel, *_ = survey
    _preferences(main)
    before = _rows(main)
    table = panel.table
    table.setColumnWidth(ground_qt.NOTE_COLUMN, 311)
    for width in (1920, 944, 1520):
        main.resize(width, 800)
        _refresh(main, panel)
        QTest.qWait(20)
        assert table.columnWidth(ground_qt.NOTE_COLUMN) == 311
    table.set_column_shown(ground_qt.NOTE_COLUMN, False)
    table.set_column_shown(ground_qt.NOTE_COLUMN, True)
    table.reset_columns()
    assert table.columnWidth(ground_qt.NOTE_COLUMN) == 311
    assert _rows(main) == before and json.loads(main.engine.ui_state(ground_qt.TABLE_COLUMNS_KEY)) == {}


def test_old_position_values_remain_visible_and_missing_position_hides_them_by_default(survey: Any) -> None:  # noqa: F811
    main, panel, *_ = survey
    reading = SurfaceStatus("2026-10-06T12:00:00Z", BODY, 1.0, 2.0, 0, 90, 1_200_000, "ship")
    main.engine.surface_status = lambda: reading
    _refresh(main, panel)
    table = panel.table
    assert not table.isColumnHidden(ground_qt.DISTANCE_COLUMN) and not table.isColumnHidden(ground_qt.DIRECTION_COLUMN)
    distances = [table.item(row, ground_qt.DISTANCE_COLUMN) for row in range(table.rowCount())]
    assert any(item.text() != "-" and item.toolTip() for item in distances)
    main.engine.surface_status = lambda: None
    _refresh(main, panel)
    assert table.isColumnHidden(ground_qt.DISTANCE_COLUMN) and table.isColumnHidden(ground_qt.DIRECTION_COLUMN)


def test_column_choices_are_reloaded_by_a_new_engine_and_table(survey: Any) -> None:  # noqa: F811
    main, panel, *_ = survey
    _preferences(main)
    panel.table.set_column_shown(ground_qt.NOTE_COLUMN, False)
    panel.table.set_column_shown(ground_qt.DISTANCE_COLUMN, True)
    assert main.engine.flush_writes(10)
    engine = AppEngine(
        main.engine.settings,
        enable_journal=False,
        enable_eddn=False,
        clock=lambda: datetime(2026, 10, 7, 12, tzinfo=UTC),
    )
    again = QMainWindow()
    again.engine = engine
    _preferences(again)
    again._request_view = lambda name, build, apply: apply(build())
    other = ground_qt.GroundPanel(again, lambda name: name)
    again.setCentralWidget(other)
    try:
        other.show_system(ADDRESS, "Synthetic")
        assert other.table.isColumnHidden(ground_qt.NOTE_COLUMN)
        assert not other.table.isColumnHidden(ground_qt.DISTANCE_COLUMN)
        assert _rows(again) == _rows(main)
    finally:
        other.timer.stop()
        again.close()
        engine.stop()
        again.deleteLater()
        QApplication.processEvents()


def test_grouped_sort_keeps_child_identity_and_depletion_action_when_columns_change(survey: Any) -> None:  # noqa: F811
    main, panel, parent, child_id, *_ = survey
    _preferences(main)
    entry = next(entry for entry in panel.rows if entry.get("number") == 17)
    panel.toggle(entry["key"])
    for column in (ground_qt.NOTE_COLUMN, ground_qt.COORDINATES_COLUMN, ground_qt.NUMBER_COLUMN):
        panel.sort_by(column)
        panel.table.set_column_shown(ground_qt.NOTE_COLUMN, False)
        row = next(row for row, (_, child) in enumerate(panel.lines) if child is not None)
        assert panel._line(row)[1]["deposit"].id == child_id
        assert panel._line(row - 1)[0]["spot"].id == parent and panel._line(row - 1)[1] is None
        assert not panel.table.isSortingEnabled()
    item = panel.table.item(row, ground_qt.STATE_COLUMN)
    item.setCheckState(Qt.CheckState.Checked)
    _refresh(main, panel)
    assert next(record for record in _rows(main)[1] if record["id"] == child_id)["state"] == "exhausted"
    assert all(record["state"] != "exhausted" for record in _rows(main)[0])


def test_click_and_enter_keep_ground_editing_without_system_navigation(survey: Any) -> None:  # noqa: F811
    main, panel, *_ = survey
    calls = []
    main.open_system = lambda *args, **kwargs: calls.append(args)
    row = next(row for row, (entry, _) in enumerate(panel.lines) if entry.get("number") == 18)
    panel.table.selectRow(row)
    panel.table.cellClicked.emit(row, ground_qt.DEPOSITS_COLUMN)
    main.activateWindow()
    panel.table.setFocus()
    QTest.keyClick(panel.table, Qt.Key.Key_Return)
    QApplication.processEvents()
    assert panel.editing is not None and panel.editing.number == 18
    assert calls == []
