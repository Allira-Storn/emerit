# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Real target selection gestures and deliberate opening through the shared owner."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtGui import QRegion
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMainWindow

from emerit import i18n, terms
from emerit.app.engine import AppEngine
from emerit.app.strategy_tables import StrategyTable, TargetsTable
from emerit.app.tables_qt import DataTable
from emerit.msg import say
from emerit.storage import repo

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)
STAMP = "2026-09-14T20:00:00Z"
SYSTEMS = ((100, "Zulu", "perso"), (200, "Alpha", "squad"), (300, "Mike", "perso"))


@pytest.fixture
def qapp() -> Any:
    return QApplication.instance() or QApplication([])


class _Host(QMainWindow):
    """Record opening demands without claiming to exercise Main navigation."""

    def __init__(self) -> None:
        super().__init__()
        self.opened: list[tuple[int, str, str | None]] = []
        self.copied: list[str] = []
        self.memory: dict[str, Any] = {}

    def open_system(self, address: int, name: str, *, facet: str | None = None) -> None:
        self.opened.append((address, name, facet))

    def _copy_name(self, name: str) -> None:
        self.copied.append(name)

    def _ui_state(self, key: str) -> Any:
        return self.memory.get(key)

    def _persist(self, key: str, value: Any) -> None:
        self.memory[key] = value


def _shown(app: Any, host: _Host, widget: Any) -> None:
    host.setCentralWidget(widget)
    host.resize(944, 640)
    host.show()
    host.activateWindow()
    app.processEvents()
    assert widget.isVisible() and host.isActiveWindow()


def _close(app: Any, host: _Host) -> None:
    host.close()
    app.processEvents()
    host.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def _click(app: Any, host: _Host, widget: Any) -> None:
    rect = widget.rect()
    assert rect.width() > 0 and rect.height() > 0
    assert QRegion(rect).subtracted(widget.visibleRegion()).isEmpty()
    point = host.mapFromGlobal(widget.mapToGlobal(rect.center()))
    assert host.rect().contains(point) and host.childAt(point) is widget
    QTest.mouseClick(widget, Qt.MouseButton.LeftButton, pos=rect.center())
    app.processEvents()


def _cell(app: Any, host: _Host, grid: DataTable, address: int, *, double: bool = False) -> None:
    row = next(index for index in range(grid.rowCount()) if grid.row_system(index)[0] == address)
    assert not grid.isRowHidden(row)
    rect = grid.visualItemRect(grid.item(row, 0))
    assert rect.width() > 0 and rect.height() > 0
    assert QRegion(rect).subtracted(grid.viewport().visibleRegion()).isEmpty()
    point = host.mapFromGlobal(grid.viewport().mapToGlobal(rect.center()))
    assert host.rect().contains(point) and host.childAt(point) is grid.viewport()
    gesture = QTest.mouseDClick if double else QTest.mouseClick
    gesture(grid.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    app.processEvents()


def _sort_away(app: Any, grid: DataTable, address: int) -> None:
    before = [grid.row_system(row)[0] for row in range(grid.rowCount())]
    header = grid.horizontalHeader()
    point = QPoint(header.sectionViewportPosition(0) + header.sectionSize(0) // 2, header.height() // 2)
    assert header.viewport().rect().contains(point)
    for _attempt in range(2):
        QTest.mouseClick(header.viewport(), Qt.MouseButton.LeftButton, pos=point)
        app.processEvents()
        after = [grid.row_system(row)[0] for row in range(grid.rowCount())]
        if after.index(address) != before.index(address):
            break
    assert set(before) == set(after) and before.index(address) != after.index(address)


@pytest.fixture
def target_world(qapp: Any, settings: Any, conn: Any, monkeypatch: Any, request: Any) -> Any:
    ui = getattr(request, "param", "en")
    old_ui, old_terms = i18n.current(), terms.current()
    i18n.install(ui)
    terms.install("fr" if ui == "en" else "en")
    monkeypatch.setattr(repo, "now_iso", lambda: STAMP)
    conn.execute("BEGIN IMMEDIATE")
    for address, name, _kind in SYSTEMS:
        repo.upsert_system(conn, address, name, float(address), 0.0, 0.0, STAMP)
    conn.execute("COMMIT")
    engine = AppEngine(
        replace(settings, offline_mode=True, jobs_enabled=False, update_check=False),
        enable_journal=False,
        enable_eddn=False,
        clock=lambda: NOW,
        background_writes=True,
    )
    host = _Host()
    changes: list[tuple[int, str, str | None]] = []
    additions: list[bool] = []

    def set_target(address: int, name: str, kind: str | None) -> None:
        changes.append((address, name, kind))
        engine.target_system(name, kind, address=address)

    try:
        for address, name, kind in SYSTEMS:
            assert engine.target_system(name, kind, address=address) == (address, name)
        assert engine.flush_writes(timeout=5) and engine.write_failure is None
        assert repo.target_systems(conn) == {address: kind for address, _name, kind in SYSTEMS}
        panel = TargetsTable(
            host,
            "targets",
            say=lambda value: say(value, i18n.lang(ui), terms.current()),
            cards_of=lambda _address: [],
            add_target=lambda: additions.append(True),
            set_target=set_target,
            squad_tip=lambda: "Synthetic squad target",
        )
        panel.apply(engine.strategy_table("targets"))
        _shown(qapp, host, panel)
        yield SimpleNamespace(
            app=qapp,
            host=host,
            panel=panel,
            grid=panel.table,
            engine=engine,
            conn=conn,
            changes=changes,
            additions=additions,
        )
    finally:
        host.close()
        qapp.processEvents()
        engine.stop()
        qapp.processEvents()
        _close(qapp, host)
        i18n.install(old_ui)
        terms.install(old_terms)


@pytest.mark.parametrize("target_world", ["en", "fr"], indirect=True)
def test_sorted_target_click_selects_without_opening(target_world: Any) -> None:
    world = target_world
    panel, grid, host = world.panel, world.grid, world.host
    assert not any(button.isEnabled() for button in (panel.open_button, panel.remove_button, panel.switch_button))
    assert grid.cursor().shape() == Qt.CursorShape.ArrowCursor
    _sort_away(world.app, grid, 200)
    _cell(world.app, host, grid, 200)
    assert panel.selected() == (200, "Alpha", "squad")
    assert all(button.isEnabled() for button in (panel.open_button, panel.remove_button, panel.switch_button))
    assert not host.opened and not world.changes
    assert panel.open_button.text() == ("Open the sheet" if i18n.current() == "en" else "Ouvrir la fiche")
    assert ("select a target" if i18n.current() == "en" else "sélectionner une cible") in grid.toolTip()


@pytest.mark.parametrize("gesture", ["button", "double_click", "return", "keypad_enter"])
def test_each_explicit_opening_requests_the_selected_system_once(target_world: Any, gesture: str) -> None:
    world = target_world
    _sort_away(world.app, world.grid, 200)
    _cell(world.app, world.host, world.grid, 200)
    assert not world.host.opened
    if gesture == "button":
        _click(world.app, world.host, world.panel.open_button)
    elif gesture == "double_click":
        _cell(world.app, world.host, world.grid, 200, double=True)
    else:
        QTest.keyClick(world.grid, Qt.Key.Key_Return if gesture == "return" else Qt.Key.Key_Enter)
        world.app.processEvents()
    assert world.host.opened == [(200, "Alpha", "powerplay")]
    assert not world.changes


def test_filter_discards_hidden_selection_and_disables_management(target_world: Any) -> None:
    world = target_world
    _cell(world.app, world.host, world.grid, 200)
    edit = world.panel.tools.filter_edit
    _click(world.app, world.host, edit)
    QTest.keyClicks(edit, "No matching system")
    world.app.processEvents()
    assert all(world.grid.isRowHidden(row) for row in range(world.grid.rowCount()))
    assert world.grid.currentRow() == -1 and world.panel.selected() is None
    for button in (world.panel.open_button, world.panel.remove_button, world.panel.switch_button):
        assert not button.isEnabled()
        _click(world.app, world.host, button)
    assert not world.host.opened and not world.changes
    QTest.keyClick(edit, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClick(edit, Qt.Key.Key_Backspace)
    world.app.processEvents()
    _cell(world.app, world.host, world.grid, 200)
    QTest.keyClick(world.grid, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    world.app.processEvents()
    assert world.host.copied == ["Alpha"] and not world.host.opened


def test_switch_and_remove_write_only_the_sorted_address(target_world: Any) -> None:
    world = target_world
    _sort_away(world.app, world.grid, 200)
    _cell(world.app, world.host, world.grid, 200)
    header = world.grid.horizontalHeader()
    sort = header.sortIndicatorSection(), header.sortIndicatorOrder()
    for expected in ("perso", "squad", None):
        button = world.panel.remove_button if expected is None else world.panel.switch_button
        _click(world.app, world.host, button)
        assert world.engine.flush_writes(timeout=5) and world.engine.write_failure is None
        actual = repo.target_systems(world.conn)
        assert actual == ({100: "perso", 300: "perso"} | ({200: expected} if expected else {}))
        assert world.changes[-1] == (200, "Alpha", expected)
        world.panel.apply(world.engine.strategy_table("targets"))
        world.app.processEvents()
        assert (header.sortIndicatorSection(), header.sortIndicatorOrder()) == sort
        if expected is not None:
            assert world.panel.selected() == (200, "Alpha", expected)
    assert not world.host.opened
    for address in (100, 300):
        _cell(world.app, world.host, world.grid, address)
        _click(world.app, world.host, world.panel.remove_button)
        assert world.engine.flush_writes(timeout=5)
        world.panel.apply(world.engine.strategy_table("targets"))
        world.app.processEvents()
    assert repo.target_systems(world.conn) == {} and world.grid.rowCount() == 0
    assert world.panel.selected() is None
    assert not any(
        button.isEnabled() for button in (world.panel.open_button, world.panel.remove_button, world.panel.switch_button)
    )
    _click(world.app, world.host, world.panel.add_button)
    assert world.additions == [True] and not world.host.opened


@pytest.mark.parametrize("strategy_page", [False, True], ids=["data_table", "strategy_table"])
def test_other_tables_keep_single_click_opening(qapp: Any, strategy_page: bool) -> None:
    host = _Host()
    address = 10477373803
    rows = [{"address": address, "name": "Synthetic", "cells": [["Synthetic", "synthetic"]]}]
    if strategy_page:
        widget = StrategyTable(host, "power", say=str, cards_of=lambda _address: [])
        widget.apply({"title": "Synthetic", "subtitle": "Synthetic page", "columns": ["Name"], "rows": rows})
        grid = widget.table
    else:
        widget = grid = DataTable(host, facet="powerplay")
        grid.fill(["Name"], rows)
    try:
        _shown(qapp, host, widget)
        assert grid.cursor().shape() == Qt.CursorShape.PointingHandCursor
        _cell(qapp, host, grid, address)
        assert host.opened == [(address, "Synthetic", "powerplay")]
    finally:
        _close(qapp, host)


@pytest.mark.parametrize("single_click", [True, False])
def test_disabled_row_actions_stay_inert_for_both_activation_modes(qapp: Any, single_click: bool) -> None:
    host = _Host()
    grid = DataTable(host, facet="powerplay", row_actions=False, open_on_single_click=single_click)
    grid.fill(["Name"], [{"address": 100, "name": "Synthetic", "cells": [["Synthetic", "synthetic"]]}])
    try:
        _shown(qapp, host, grid)
        assert grid.list_keys == []
        assert grid.contextMenuPolicy() == Qt.ContextMenuPolicy.DefaultContextMenu
        assert grid.cursor().shape() == Qt.CursorShape.ArrowCursor
        _cell(qapp, host, grid, 100)
        _cell(qapp, host, grid, 100, double=True)
        for key, modifier in (
            (Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier),
            (Qt.Key.Key_Enter, Qt.KeyboardModifier.NoModifier),
            (Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier),
        ):
            QTest.keyClick(grid, key, modifier)
        qapp.processEvents()
        assert not host.opened and not host.copied
    finally:
        _close(qapp, host)
