# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Market titles distinguish existing facts while preserving column keys and choices."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest
from PySide6.QtCore import Qt

from emerit import i18n, markets
from emerit.app import markets_qt, tables_qt
from emerit.app import markets_view as view
from emerit.i18n import tr
from tests.test_markets_location import NOW, around, data
from tests.test_markets_location import panel as panel  # noqa: F401

HERE_KEYS = {
    "sell": (
        "commodity", "hold", "sell", "sell_estimate", "sell_age", "buyer", "sell_location", "demand", "mean", "sell_mean",
    ),
    "buy": (
        "commodity", "hold", "buy", "buy_age", "seller", "buy_location", "stock", "mean", "buy_mean",
    ),
    "all": (
        "commodity", "hold", "sell", "sell_estimate", "sell_age", "buyer", "sell_location", "demand", "buy", "buy_age", "seller", "buy_location",
        "stock", "mean", "sell_mean", "age",
    ),
}  # fmt: skip
ELSEWHERE_KEYS = {
    "sell": ("sell_else", "sell_gap", "sell_where", "sell_distance", "sell_volume", "sell_else_age"),
    "buy": ("buy_else", "buy_gap", "buy_where", "buy_distance", "buy_volume", "buy_else_age"),
    "all": ("sell_else", "sell_gap", "buy_else", "buy_gap"),
}
TEXT_KEYS = frozenset({"commodity", "buyer", "seller", "sell_location", "buy_location", "sell_where", "buy_where"})


def _keys(side: str, elsewhere: bool) -> list[str]:
    return ["markets:" + key for key in HERE_KEYS[side] + (ELSEWHERE_KEYS[side] if elsewhere else ())]


def _projection(side: str, offers: markets.Around | None) -> dict[str, Any]:
    found = data()
    lines = markets.board(
        found["markets"], found["listings"], now=NOW, max_age_hours=720, required_pad="L", hold=found["hold"]
    )
    return view.table(lines, offers, side=side, ores=False, means=found["means"], now=NOW, max_age_hours=720)


@pytest.mark.parametrize("language", ["fr", "en"])
def test_headers_distinguish_here_elsewhere_and_both_gaps_without_changing_keys(language: str) -> None:
    i18n.install(language)
    try:
        words = (
            ("Demande ailleurs", "Stock ailleurs", "Âge ailleurs", "Écart vente", "Écart achat", "Écart")
            if language == "fr"
            else ("Demand elsewhere", "Stock elsewhere", "Age elsewhere", "Sale gap", "Purchase gap", "Gap")
        )
        for column, expected in (
            (view.SELL_VOLUME, words[0]),
            (view.BUY_VOLUME, words[1]),
            (view.SELL_ELSE_AGE, words[2]),
            (view.BUY_ELSE_AGE, words[2]),
        ):
            for side in view.SIDES:
                assert view.header(column, side) == expected
        assert view.header(view.SELL_GAP, "all") == words[3]
        assert view.header(view.BUY_GAP, "all") == words[4]
        for side in ("sell", "buy"):
            assert view.header(view.SELL_GAP, side) == view.header(view.BUY_GAP, side) == words[5]
        for offers in (None, replace(around(), sells={}, buys={}), around()):
            for side in view.SIDES:
                shown = _projection(side, offers)
                assert shown["columns"] == _keys(side, offers is not None)
                labels = [view.header(column, side) for column in shown["columns"]]
                assert len(labels) == len(set(labels))
                assert shown["numeric"] == {
                    index for index, key in enumerate(shown["columns"]) if key.removeprefix("markets:") not in TEXT_KEYS
                }
                assert set(shown["column_help"]) == set(range(len(labels)))
                assert all(shown["column_help"].values())
                assert (
                    shown["columns"][shown["sort"]]
                    == {
                        "sell": view.SELL,
                        "buy": view.BUY_AGE,
                        "all": view.SELL,
                    }[side]
                )
    finally:
        i18n.install("fr")


@pytest.mark.parametrize("language", ["fr", "en"])
def test_qualified_numeric_headers_keep_prices_volumes_ages_and_comparisons(language: str) -> None:
    i18n.install(language)
    try:
        expected = {
            "hold": 10, "sell": 9000, "sell_estimate": None, "demand": 100, "buy": 4000, "stock": 500, "mean": 6000,
            "sell_mean": 0.5, "buy_mean": -1 / 3, "sell_age": 1, "buy_age": 1, "age": 1,
            "sell_else": 10000, "sell_gap": 1 / 9, "sell_distance": 12, "sell_volume": 800, "sell_else_age": 1,
            "buy_else": 3500, "buy_gap": -0.125, "buy_distance": 12, "buy_volume": 800, "buy_else_age": 1,
        }  # fmt: skip
        for side in view.SIDES:
            shown = _projection(side, around())
            rows = {row["key"]: row["cells"] for row in shown["rows"]}
            assert set(rows) == {"uranium", "lithium"}
            for index in shown["numeric"]:
                key = shown["columns"][index].removeprefix("markets:")
                assert rows["uranium"][index][1] == pytest.approx(expected[key])
            empty = _projection(side, replace(around(), sells={}, buys={}))
            for row in empty["rows"]:
                for index, key in enumerate(empty["columns"]):
                    if key in _keys(side, True)[len(HERE_KEYS[side]) :]:
                        assert row["cells"][index][:2] == ["-", None]
    finally:
        i18n.install("fr")


def test_columns_menu_reuses_unique_full_headers_and_existing_empty_column_help(panel: Any) -> None:  # noqa: F811
    _main, found, _language, _mode = panel
    for offers in (None, replace(around(), sells={}, buys={}), around()):
        found.around = offers
        for side in view.SIDES:
            found.set_side(side)
            found._render()
            table = found.table
            assert table.keys == _keys(side, offers is not None)
            labels = [table.horizontalHeaderItem(index).text() for index in range(table.columnCount())]
            assert table.labels == labels and len(labels) == len(set(labels))
            menu = table.columns_menu()
            try:
                actions = menu.actions()[: table.columnCount()]
                assert len({action.text() for action in actions}) == len(actions)
                for index, action in enumerate(actions):
                    expected = (
                        tr(tables_qt.EMPTY_COLUMN_WORDS).format(labels[index])
                        if index in table.empty
                        else labels[index]
                    )
                    assert action.text() == expected
                    assert action.toolTip() == table.horizontalHeaderItem(index).toolTip() == table.helps[index]
                    assert action.isCheckable() and action.isChecked() == (not table.isColumnHidden(index))
                if offers is not None and not offers.sells and not offers.buys:
                    for key in ELSEWHERE_KEYS[side]:
                        index = table.keys.index("markets:" + key)
                        assert index in table.empty and table.isColumnHidden(index)
            finally:
                menu.deleteLater()


def test_existing_preferences_sort_selection_and_manual_width_survive_relabeling(panel: Any) -> None:  # noqa: F811
    main, found, language, _mode = panel
    table = found.table
    assert table.choices == {"markets:mean": False, "markets:sell_age": True}
    assert table.isColumnHidden(table.keys.index("markets:mean"))
    column = table.keys.index("markets:sell_volume")
    menu = table.columns_menu()
    menu.actions()[column].trigger()
    menu.deleteLater()
    assert json.loads(main._ui_state(markets_qt.COLUMNS_KEY)) == {
        "markets:mean": False,
        "markets:sell_age": True,
        "markets:sell_volume": False,
    }
    price_column = table.keys.index("markets:sell")
    table.sortByColumn(price_column, Qt.SortOrder.AscendingOrder)
    row = next(index for index in range(table.rowCount()) if table.row_key(index) == "uranium")
    table.setCurrentCell(row, price_column)
    table.setColumnWidth(price_column, 190)
    i18n.install("en" if language == "fr" else "fr")
    found._render()
    assert table.keys == _keys("sell", True)
    assert table.isColumnHidden(table.keys.index("markets:sell_volume"))
    assert table.row_key(table.currentRow()) == "uranium"
    assert table.horizontalHeader().sortIndicatorSection() == price_column
    assert table.horizontalHeader().sortIndicatorOrder() == Qt.SortOrder.AscendingOrder
    assert table.columnWidth(price_column) == 190
    found.set_side("all")
    for key in ("markets:sell_gap", "markets:buy_gap"):
        menu = table.columns_menu()
        menu.actions()[table.keys.index(key)].trigger()
        menu.deleteLater()
    stored = json.loads(main._ui_state(markets_qt.COLUMNS_KEY))
    assert stored == {
        "markets:mean": False,
        "markets:sell_age": True,
        "markets:sell_volume": False,
        "markets:sell_gap": False,
        "markets:buy_gap": False,
    }
    i18n.install(language)
    found.set_side("sell")
    assert table.isColumnHidden(table.keys.index("markets:sell_volume"))
    assert table.isColumnHidden(table.keys.index("markets:sell_gap"))
    assert json.loads(main._ui_state(markets_qt.COLUMNS_KEY)) == stored
    menu = table.columns_menu()
    menu.actions()[table.keys.index("markets:sell_volume")].trigger()
    menu.actions()[-1].trigger()
    menu.deleteLater()
    assert json.loads(main._ui_state(markets_qt.COLUMNS_KEY)) == {}
    assert not table.isColumnHidden(table.keys.index("markets:sell_volume"))
    assert not table.isColumnHidden(table.keys.index("markets:mean"))
