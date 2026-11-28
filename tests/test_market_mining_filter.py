# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Mineable goods survive the market filter and its Qt search/sort controls (D253)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from emerit import i18n, markets, terms
from emerit.app import markets_qt, markets_view, tables_view
from emerit.catalog import MINEABLE_COMMODITIES
from emerit.journal.market_snapshot import items_from_market_json
from emerit.rules import load_rules
from tests.test_here_screen import window  # noqa: F401
from tests.test_markets_location import here_result

NOW = datetime(2026, 10, 7, 12, tzinfo=UTC)
STAMP = "2026-10-07T12:00:00Z"
STATION = markets.Market(901, "Synthetic refinery", pad="L", seen_at=STAMP, source="local")


def _listings() -> list[markets.Listing]:
    # Every retained ore has a quote on each side; tea checks that the control really filters.
    return [
        markets.Listing(901, key, 1000 + index, 2000 - index, 50, 80, 1, STAMP, "local")
        for index, key in enumerate(sorted(MINEABLE_COMMODITIES | {"tea"}))
    ]


def _board(listings: list[markets.Listing], *, hold: dict[str, int] | None = None) -> list[markets.Line]:
    return markets.board([STATION], listings, now=NOW, max_age_hours=720, required_pad="L", hold=hold)


def _keys(lines: list[markets.Line], side: str, *, ores: bool = True) -> set[str]:
    result = markets_view.table(lines, None, side=side, ores=ores, means={}, now=NOW, max_age_hours=720)
    return {row["key"] for row in result["rows"]}


def test_the_market_catalog_covers_every_canonical_mining_commodity() -> None:
    rules = load_rules()
    assert {"uranium", "lithium"} <= rules.planetary.keys()
    assert set(rules.asteroid) | set(rules.planetary) <= MINEABLE_COMMODITIES


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("side", markets_view.SIDES)
def test_every_mineable_quote_survives_all_three_sides(language: str, side: str) -> None:
    with terms.using(language):
        lines = _board(_listings())
        assert _keys(lines, side) == MINEABLE_COMMODITIES
        assert _keys(lines, side, ores=False) == MINEABLE_COMMODITIES | {"tea"}


@pytest.mark.parametrize("key", ["uranium", "lithium"])
def test_game_market_symbols_are_normalized_before_filtering(key: str) -> None:
    items = items_from_market_json(
        {
            "Items": [
                {"Name": f"${key.capitalize()}_name;", "SellPrice": 1200, "BuyPrice": 1400, "Demand": 15, "Stock": 30}
            ]
        }
    )
    item = items[0]
    assert item.commodity == key
    lines = _board(
        [markets.Listing(901, item.commodity, item.sell_price, item.buy_price, item.demand, item.supply, seen_at=STAMP)]
    )
    assert all(_keys(lines, side) == {key} for side in markets_view.SIDES)


@pytest.mark.parametrize("key", ["uranium", "lithium"])
def test_no_demand_or_stock_is_independent_of_the_ore_filter(key: str) -> None:
    listings = [markets.Listing(901, key, 1200, 1400, 0, 0, 0, STAMP)]
    lines = _board(listings)
    assert _keys(lines, "sell", ores=False) == _keys(lines, "sell", ores=True) == {key}
    assert _keys(lines, "buy", ores=False) == _keys(lines, "buy", ores=True) == set()
    held = _board(listings, hold={key: 3})
    assert _keys(held, "sell", ores=False) == _keys(held, "sell", ores=True) == {key}
    assert held[0].sell is not None and held[0].sell.no_demand
    assert held[0].sell == lines[0].sell


def _visible(panel: markets_qt.MarketsPanel) -> set[str]:
    return {panel.table.row_key(row) for row in range(panel.table.rowCount()) if not panel.table.isRowHidden(row)}


@pytest.mark.parametrize("language", ["fr", "en"])
def test_checkbox_search_sort_and_column_choices_keep_the_matching_ores(window: Any, language: str) -> None:  # noqa: F811
    from PySide6.QtCore import Qt

    i18n.install(language)
    try:
        with terms.using(language):
            panel = window.here.markets_panel
            panel.address = 999_901
            panel._apply_here(
                here_result(
                    panel,
                    {
                        "address": panel.address,
                        "markets": [STATION],
                        "listings": _listings(),
                        "now": STAMP,
                        "max_age_hours": 720,
                        "required_pad": "L",
                        "hold": {},
                    },
                )
            )
            assert _visible(panel) == MINEABLE_COMMODITIES | {"tea"}
            panel.table.sortByColumn(0, Qt.SortOrder.AscendingOrder)
            for needle in ("ium", terms.term("commodity", "uranium"), terms.term("commodity", "lithium"), ""):
                panel.tools.filter_edit.setText(needle)
                matching = {
                    key
                    for key in MINEABLE_COMMODITIES
                    if tables_view.matches(terms.term("commodity", key), tables_view.fold(needle))
                }
                unfiltered = matching | (
                    {"tea"} if tables_view.matches(terms.term("commodity", "tea"), tables_view.fold(needle)) else set()
                )
                for side in ("buy", "all", "sell"):
                    panel.side_buttons[side].click()
                    assert _visible(panel) == unfiltered, (needle, side)
                    for order in (Qt.SortOrder.DescendingOrder, Qt.SortOrder.AscendingOrder):
                        panel.table.sortByColumn(panel._shown[1].index(markets_view.COMMODITY), order)
                        assert _visible(panel) == unfiltered, (needle, side, order)
                        panel.scope_box.setCurrentIndex(panel.scope_box.findData("ores"))
                        assert _visible(panel) == matching, (needle, side, order)
                        panel.table.set_column_shown(1, False)
                        assert _visible(panel) == matching
                        panel.scope_box.setCurrentIndex(panel.scope_box.findData("all"))
                        assert _visible(panel) == unfiltered, (needle, side, order)
            panel.scope_box.setCurrentIndex(panel.scope_box.findData("ores"))
            assert window._ui_state(markets_qt.SCOPE_KEY) == "ores"
            assert {"uranium", "lithium"} <= _visible(panel)
            reopened = markets_qt.MarketsPanel(window, lambda name: "synthetic:" + name)
            try:
                assert reopened.scope_box.currentData() == "ores"
                reopened.address = panel.address
                reopened._apply_here(here_result(reopened, panel.data))
                assert _visible(reopened) == MINEABLE_COMMODITIES
            finally:
                reopened.close()
    finally:
        i18n.install("fr")
