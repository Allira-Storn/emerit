# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Market scopes qualify local coverage and keep quote ages independent of prices."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest
from PySide6.QtCore import Qt

from emerit import i18n, markets
from emerit.app import markets_qt
from emerit.app import markets_view as view
from emerit.catalog import MINEABLE_COMMODITIES
from tests.test_markets_location import NOW, data, here_result
from tests.test_markets_location import panel as panel  # noqa: F401


def _facts(address: int = 42) -> dict[str, Any]:
    return {
        "address": address,
        "status": "ready",
        "possible": frozenset({"uranium", "gold"}),
        "unknown": frozenset({"lithium"}),
        "not_matched": MINEABLE_COMMODITIES - {"uranium", "lithium", "gold"},
        "evidence": {
            "uranium": {"site": "Synthetic 3 a", "observed_at": "2026-10-07T10:00:00Z"},
        },
    }


def _table(*, facts: Any = None, scope: str = "local", side: str = "all") -> dict[str, Any]:
    found = data()
    lines = markets.board(
        found["markets"], found["listings"], now=NOW, max_age_hours=720, required_pad="L", hold=found["hold"]
    )
    return view.table(
        lines,
        None,
        side=side,
        ores=False,
        means=found["means"],
        now=NOW,
        max_age_hours=720,
        scope=scope,
        local_mining=facts,
        address=42,
    )


def test_local_scope_projects_existing_rows_and_counts_only_eligible_ores() -> None:
    shown = _table(facts=_facts())
    assert [row["key"] for row in shown["rows"]] == ["uranium"]
    assert shown["local"]["unknown_count"] == 1
    assert shown["local"]["not_matched_count"] == 0
    assert "gold" not in {row["key"] for row in shown["rows"]}  # A compatible site does not create a quote.
    tip = shown["rows"][0]["cells"][0][2]
    assert "Synthetic 3 a" in tip and "10:00 UTC" in tip
    assert "partielle" in shown["local"]["text"]
    assert {row["key"] for row in _table(facts=_facts(), scope="ores")["rows"]} == {"uranium", "lithium"}


@pytest.mark.parametrize(
    "facts",
    [
        None,
        _facts(43),
        {**_facts(), "address": True},
        {**_facts(), "status": "failed"},
        {**_facts(), "unknown": MINEABLE_COMMODITIES},
    ],
)
def test_missing_foreign_or_invalid_local_coverage_does_not_claim_absence(facts: Any) -> None:
    shown = _table(facts=facts)
    assert shown["rows"] == [] and not shown["local"]["ready"]
    assert shown["local"]["unknown_count"] == 2
    assert "insuffisantes" in shown["local"]["text"] and "Choisis Minerais" in shown["local"]["text"]
    assert len(_table(facts=facts, scope="ores")["rows"]) == 2


def test_known_sites_without_a_matching_quote_are_not_system_wide_absence() -> None:
    facts = {
        **_facts(),
        "possible": frozenset({"gold"}),
        "unknown": frozenset(),
        "not_matched": MINEABLE_COMMODITIES - {"gold"},
    }
    shown = _table(facts=facts)
    assert shown["local"]["ready"] and shown["rows"] == []
    assert shown["local"]["not_matched_count"] == 2
    assert "lignes disponibles" in shown["local"]["text"] and "sites connus" in shown["local"]["text"]


@pytest.mark.parametrize("language", ["fr", "en"])
def test_unknown_quote_time_keeps_the_price_and_does_not_claim_staleness(language: str) -> None:
    i18n.install(language)
    try:
        quote = markets.Quote(markets.Market(1, "Undated station"), 12345, 12, None, False)
        line = markets.Line("uranium", 0, quote, None, (quote,))
        shown = view.table([line], None, side="sell", ores=True, means={}, now=NOW, max_age_hours=720)
        cells = dict(zip(shown["columns"], shown["rows"][0]["cells"], strict=True))
        assert cells[view.SELL][1] == 12345
        assert cells[view.SELL_AGE][1] is None
        assert cells[view.SELL_AGE][0] == ("date inconnue" if language == "fr" else "unknown date")
        assert ("ancien" if language == "fr" else "old") not in cells[view.SELL][2]
    finally:
        i18n.install("fr")


def test_all_retained_age_is_the_sale_age_then_purchase_without_a_sale() -> None:
    station = markets.Market(1, "Station")
    sale = markets.Quote(station, 9000, 100, "2026-10-05T12:00:00Z", True)
    purchase = markets.Quote(station, 4000, 500, "2026-10-07T12:00:00Z", True)
    lines = [markets.Line("uranium", 0, sale, purchase), markets.Line("lithium", 0, None, purchase)]
    shown = view.table(lines, None, side="all", ores=True, means={}, now=NOW, max_age_hours=720)
    cells = {row["key"]: dict(zip(shown["columns"], row["cells"], strict=True)) for row in shown["rows"]}
    assert shown["columns"][shown["sort"]] == view.SELL
    assert cells["uranium"][view.AGE][1] == cells["uranium"][view.SELL_AGE][1] == 48
    assert cells["uranium"][view.BUY_AGE][1] == 0
    assert cells["lithium"][view.AGE][1] == 0


def test_local_scope_control_preserves_sort_and_clears_coverage_on_navigation(panel: Any) -> None:  # noqa: F811
    main, found, _language, _mode = panel
    payload = {**found.data, "local_mining": _facts()}
    assert found._apply_here(here_result(found, payload))
    column = found.table.keys.index(view.SELL)
    found.table.sortByColumn(column, Qt.SortOrder.DescendingOrder)
    found.scope_box.setCurrentIndex(found.scope_box.findData("local"))
    assert found.scope == "local" and found.local_note.isVisible()
    assert [found.table.row_key(row) for row in range(found.table.rowCount())] == ["uranium"]
    assert main._ui_state(markets_qt.SCOPE_KEY) == "local"
    found.set_scope("ores")
    assert not found.local_note.isVisible() and found.table.rowCount() == 2
    assert found.table.horizontalHeader().sortIndicatorSection() == column
    assert found.table.horizontalHeader().sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
    found.tools.filter_edit.setText("no synthetic commodity matches this")
    assert found.empty.isVisible()
    found._render()  # Identical data must not erase the separate text-filter result.
    assert found.empty.isVisible()
    found.tools.filter_edit.clear()
    found.set_scope("local")
    found._clear_market_data()
    assert not found.local_note.isVisible() and found.local_note.text() == ""


def test_market_age_sorts_keep_unknown_last_in_both_directions(panel: Any) -> None:  # noqa: F811
    _main, found, _language, _mode = panel
    payload = dict(found.data)
    payload["listings"] = [
        replace(payload["listings"][0], seen_at="2026-10-07T12:00:00Z"),
        replace(payload["listings"][1], seen_at="2026-10-07T10:00:00Z"),
        replace(payload["listings"][2], seen_at=None),
    ]
    payload["hold"] = {"tea": 1}
    assert found._apply_here(here_result(found, payload))
    for side, column in (("sell", view.SELL_AGE), ("buy", view.BUY_AGE), ("all", view.AGE)):
        found.set_side(side)
        for order in (Qt.SortOrder.AscendingOrder, Qt.SortOrder.DescendingOrder):
            found.table.sortByColumn(found.table.keys.index(column), order)
            keys = [found.table.item(row, found.table.keys.index(column)).key for row in range(found.table.rowCount())]
            known = [value for value in keys if value is not None]
            assert None in keys and known
            if side != "buy":
                assert 0 in known
            assert keys == sorted(known, reverse=order == Qt.SortOrder.DescendingOrder) + [None] * (
                len(keys) - len(known)
            )


def test_retained_age_visibility_and_sort_description_follow_real_header_actions(panel: Any) -> None:  # noqa: F811
    main, found, _language, _mode = panel
    found.set_side("all")
    table = found.table
    age = table.keys.index(view.AGE)
    assert table.isColumnHidden(age) and not found.sort_note.isVisible()
    assert table.horizontalHeader().sortIndicatorSection() == table.keys.index(view.SELL)
    assert table.horizontalHeader().sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
    table.set_column_shown(age, True)
    assert not table.isColumnHidden(age) and json.loads(main._ui_state(markets_qt.COLUMNS_KEY))[view.AGE] is True
    found._render()
    assert not table.isColumnHidden(age)
    table.sortByColumn(table.keys.index(view.SELL), Qt.SortOrder.DescendingOrder)
    assert not found.sort_note.isVisible()
    table.sortByColumn(age, Qt.SortOrder.DescendingOrder)
    assert not found.sort_note.isVisible()
    table.sortByColumn(age, Qt.SortOrder.AscendingOrder)
    assert found.sort_note.isVisible()
    table.set_column_shown(age, False)
    assert json.loads(main._ui_state(markets_qt.COLUMNS_KEY))[view.AGE] is False
    table.reset_columns()
    assert table.isColumnHidden(age) and json.loads(main._ui_state(markets_qt.COLUMNS_KEY)) == {}


@pytest.mark.parametrize(
    "old,new,expected", [("1", None, "ores"), ("0", None, "all"), ("1", "local", "local"), ("1", "all", "all")]
)
def test_scope_preference_has_one_owner_and_preserves_legacy_fallback(
    panel: Any, old: str, new: str | None, expected: str
) -> None:  # noqa: F811
    main, _found, _language, _mode = panel
    main._persist(markets_qt.ORES_KEY, old)
    if new is not None:
        main._persist(markets_qt.SCOPE_KEY, new)
    reopened = markets_qt.MarketsPanel(main, lambda name: name)
    try:
        assert reopened.scope == expected and reopened.scope_box.currentData() == expected
        reopened.set_scope("ores" if expected == "all" else "all")
        assert main._ui_state(markets_qt.ORES_KEY) == old  # The legacy fallback is no longer written.
        assert main._ui_state(markets_qt.SCOPE_KEY) == reopened.scope
    finally:
        reopened.deleteLater()
