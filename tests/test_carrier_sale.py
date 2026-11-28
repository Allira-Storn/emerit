# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Visible mobile quotes never replace a station sale or hide the evidence behind an absent sale."""

from __future__ import annotations

import copy
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from emerit import i18n, markets
from emerit.app import markets_view as view
from tests.test_markets_location import (
    here_result,
    panel,  # noqa: F401
)

NOW = datetime(2026, 10, 8, 12, tzinfo=UTC)
FRESH = "2026-10-08T11:00:00Z"
OLD = "2026-08-01T11:00:00Z"
RECENT_OLD = "2026-08-02T11:00:00Z"
FIXED = markets.Market(1, "Station", "CraterPort", "L", 300, body="Synthetic 3", seen_at=FRESH)
MOBILE = markets.Market(2, "Mobile", "FleetCarrier", "L", 100, carrier=True, seen_at=FRESH)


def board(stations: list[markets.Market], listings: list[markets.Listing], **kwargs: Any) -> list[markets.Line]:
    return markets.board(stations, listings, now=NOW, max_age_hours=720, required_pad="L", **kwargs)


def listing(market_id: int, sell: int = 250_000, **kwargs: Any) -> markets.Listing:
    return markets.Listing(market_id, "iridium", sell, demand=100, seen_at=FRESH, **kwargs)


@pytest.mark.parametrize("stronghold", [False, True])
@pytest.mark.parametrize("mobile_price", [200_000, 250_000, 500_000])
@pytest.mark.parametrize("station_stamp", [FRESH, OLD, None])
def test_showing_mobile_quotes_keeps_exact_station_sale(
    stronghold: bool, mobile_price: int, station_stamp: str | None
) -> None:
    mobile = replace(MOBILE, carrier=not stronghold, stronghold=stronghold)
    readings = [replace(listing(1), seen_at=station_stamp), listing(2, mobile_price)]
    hidden = board([FIXED, mobile], readings)[0]
    shown = board([FIXED, mobile], readings, carriers=True)[0]
    assert shown.sell == hidden.sell
    assert shown.sell is not None and shown.sell.market == FIXED and shown.sell.seen_at == station_stamp
    assert len(hidden.sales) == 1 and len(shown.sales) == 2
    assert shown.sell.fresh == (station_stamp == FRESH)


@pytest.mark.parametrize("hold", [0, 8])
@pytest.mark.parametrize("excluded", [(), (1,)])
def test_mobile_order_does_not_suppress_a_fixed_quote_at_zero_demand(hold: int, excluded: tuple[int, ...]) -> None:
    readings = [markets.Listing(1, "iridium", 19_040, demand=0, seen_at=FRESH), listing(2, 90_000)]
    shown = board([FIXED, MOBILE], readings, carriers=True, hold={"iridium": hold}, excluded=excluded)[0]
    expected = not excluded
    assert (shown.sell is not None) == expected
    if expected:
        assert shown.sell.market == FIXED and shown.sell.price == 19_040 and shown.sell.no_demand
        assert {quote.market.market_id for quote in shown.sales} == {1, 2}
        assert shown.sell == board([FIXED, MOBILE], readings, hold={"iridium": hold})[0].sell
    else:
        assert shown.sell is None and all(quote.market.moves for quote in shown.sales)


@pytest.mark.parametrize("station", [replace(FIXED, pad="S"), replace(FIXED, status="Damaged"), FIXED])
@pytest.mark.parametrize("excluded", [(), (1,)])
def test_ineligible_fixed_station_never_promotes_a_mobile(station: markets.Market, excluded: tuple[int, ...]) -> None:
    shown = board([station, MOBILE], [listing(1), listing(2, 500_000)], carriers=True, excluded=excluded)[0]
    usable = station == FIXED and not excluded
    assert (shown.sell is not None) == usable
    if shown.sell is not None:
        assert not shown.sell.market.moves


def test_unknown_pad_is_usable_here_and_latest_old_station_keeps_its_own_date() -> None:
    second = replace(FIXED, market_id=3, name="Second", pad=None)
    readings = [replace(listing(1, 500_000), seen_at=OLD), replace(listing(3, 200_000), seen_at=RECENT_OLD), listing(2)]
    result = board([FIXED, second, MOBILE], readings, carriers=True)[0]
    assert result.sell is not None
    assert result.sell.market == second and result.sell.price == 200_000 and result.sell.seen_at == RECENT_OLD
    assert not result.sell.fresh


def test_equal_old_dates_choose_the_better_fixed_quote_and_demand_bracket_is_a_buyer() -> None:
    second = replace(FIXED, market_id=3, name="Second")
    readings = [replace(listing(1), seen_at=OLD), replace(listing(3, 300_000), demand=0, demand_bracket=1, seen_at=OLD)]
    result = board([FIXED, second, MOBILE], readings + [listing(2, 900_000)], carriers=True)[0]
    assert result.sell is not None and result.sell.market == second and result.sell.no_demand


@pytest.mark.parametrize("excluded", [(), (2,)])
def test_mobile_purchase_contract_is_preserved_and_does_not_change_sale(excluded: tuple[int, ...]) -> None:
    readings = [
        replace(listing(1), buy_price=50_000, supply=100),
        replace(listing(2, 500_000), buy_price=30_000, supply=200),
    ]
    hidden = board([FIXED, MOBILE], readings, excluded=excluded)[0]
    shown = board([FIXED, MOBILE], readings, carriers=True, excluded=excluded)[0]
    assert shown.sell == hidden.sell
    assert shown.buy is not None and hidden.buy is not None
    assert shown.buy.market == (FIXED if excluded else MOBILE)
    assert hidden.buy.market == FIXED


def test_no_demand_mobile_quotes_do_not_create_unheld_inactive_commodities() -> None:
    no_order = markets.Listing(2, "iridium", 50_000, demand=0)
    assert board([MOBILE], [no_order], carriers=True) == []
    held_no_order = board([MOBILE], [no_order], carriers=True, hold={"iridium": 8})[0]
    assert held_no_order.hold == 8 and held_no_order.sales == ()
    bracket_only = board([MOBILE], [replace(no_order, demand=None, demand_bracket=1)], carriers=True)[0]
    assert bracket_only.sell is None and bracket_only.sales[0].volume is None
    assert board([MOBILE], [listing(2)], carriers=False) == []
    held = board([MOBILE], [listing(2)], hold={"iridium": 8})[0]
    assert held.hold == 8 and held.sell is None and held.sales == ()


def test_ground_prices_match_the_fresh_fixed_sale_with_mobile_quotes_shown(conn: Any) -> None:
    from emerit.records import MarketItem
    from tests.test_markets import CARRIER_ID, HOME, HOME_NAME, _prices, _station, _system

    conn.execute("BEGIN IMMEDIATE")
    _system(conn, HOME, HOME_NAME, 0)
    _station(conn, 11, HOME, HOME_NAME, "Station")
    _prices(conn, 11, HOME_NAME, "Station", [MarketItem("iridium", 250_000, 0, 10, 0)], seen=FRESH)
    _station(conn, CARRIER_ID, HOME, HOME_NAME, "QAFC", kind=None)
    _prices(conn, CARRIER_ID, HOME_NAME, "QAFC", [MarketItem("iridium", 500_000, 0, 100, 0)], seen=FRESH, carrier=True)
    conn.commit()
    stations, readings, _silent = markets.system_markets(conn, HOME, HOME_NAME)
    shown = board(stations, readings, carriers=True)[0]
    best = markets.best_sell_prices(conn, HOME, HOME_NAME, now=NOW, max_age_hours=720, required_pad="L")
    assert shown.sell is not None and (shown.sell.price, shown.sell.market.name) == best["iridium"]
    assert best["iridium"] == (250_000, "Station")
    assert any(quote.market.moves and quote.market.name == "QAFC" for quote in shown.sales)
    assert (
        markets.best_sell_prices(conn, HOME, HOME_NAME, now=NOW, max_age_hours=720, required_pad="L", excluded={11})
        == {}
    )


def cells(lines: list[markets.Line], side: str, around: markets.Around | None = None) -> dict[str, list[Any]]:
    shown = view.table(lines, around, side=side, ores=True, means={"iridium": 25_000}, now=NOW, max_age_hours=720)
    assert len(shown["rows"]) == 1
    return dict(zip(shown["columns"], shown["rows"][0]["cells"], strict=True))


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("hold", [0, 8])
def test_mobile_only_sales_remain_visible_without_a_price_location_age_or_value(language: str, hold: int) -> None:
    i18n.install(language)
    try:
        result = board([MOBILE], [listing(2, 500_000)], carriers=True, hold={"iridium": hold})
        assert result[0].sell is None and result[0].moving
        for side in ("sell", "all"):
            shown = cells(result, side)
            assert shown[view.BUYER][0] == i18n.tr(view.CARRIERS_ONLY)
            for key in (
                view.SELL,
                view.SELL_LOCATION,
                view.DEMAND,
                view.SELL_MEAN,
                view.SELL_AGE if side == "sell" else view.AGE,
            ):
                assert shown[key][:2] == ["-", None]
            assert shown[view.HOLD][2] is None
            assert i18n.tr(view.CARRIERS_ONLY_TIP) in shown[view.COMMODITY][2]
            assert i18n.tr(view.SALES_NONE_TITLE) in shown[view.COMMODITY][2]
            assert view.price(500_000) in shown[view.COMMODITY][2]
            assert shown[view.SELL][2] in shown[view.COMMODITY][2]
    finally:
        i18n.install("fr")


def test_buy_only_mobile_is_not_a_sell_row_and_fixed_purchase_does_not_erase_the_sale_reason() -> None:
    buy_only = board([MOBILE], [markets.Listing(2, "iridium", buy_price=500, supply=10, seen_at=FRESH)], carriers=True)
    assert not view.keep(buy_only[0], "sell", False) and view.keep(buy_only[0], "buy", False)
    result = board(
        [FIXED, MOBILE],
        [markets.Listing(1, "iridium", buy_price=500, supply=10, seen_at=FRESH), listing(2)],
        carriers=True,
    )
    assert not result[0].moving
    shown = cells(result, "all")
    assert shown[view.BUYER][0] == "PV seulement" and shown[view.SELLER][0] == "Station"
    assert shown[view.SELL][1] is None and shown[view.BUY][1] == 500


def test_station_retained_quote_is_first_even_if_mobile_pays_more_and_no_fresh_station_is_claimed() -> None:
    result = board([FIXED, MOBILE], [replace(listing(1), seen_at=OLD), listing(2, 500_000)], carriers=True)
    tip = cells(result, "sell")[view.SELL][2].splitlines()
    assert tip[0] == "Cotes de vente ici (la retenue en tête) :"
    assert tip[1].startswith("Station (") and tip[2].startswith("Mobile (PV)")
    assert "Aucun relevé de station utilisable" in tip[-1]


def test_elsewhere_is_still_visible_without_a_local_sale_but_never_has_a_comparison_or_cargo_gain() -> None:
    result = board([MOBILE], [listing(2)], carriers=True, hold={"iridium": 8})
    offer = markets.Offer("iridium", 300_000, 100, FIXED, 43, "Elsewhere", 12, FRESH)
    around = markets.Around(42, 50, "L", 720, NOW.isoformat(), 0, 1, 1, 1, {"iridium": (offer,)}, {})
    shown = cells(result, "sell", around)
    assert shown[view.SELL_ELSE][1] == 300_000
    assert shown[view.SELL_GAP][:2] == ["-", None]
    assert shown[view.SELL_GAP][2] == "Aucun prix retenu ici : pas de comparaison."
    assert "Pour tes 8" not in shown[view.SELL_ELSE][2]


def test_hidden_price_columns_keep_mobile_quote_evidence_on_commodity_and_keyboard_filter_is_local(
    panel: Any,  # noqa: F811 - imported fixture
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    main, found, _language, _mode = panel
    app = QApplication.instance()
    selection = copy.deepcopy(found.data["market_selection"])
    assert selection["system_address"] == found.address == 42 and selection["ids"] == []
    calls = {"reads": 0, "writes": 0, "views": 0}

    def observed(kind: str, callback: Any) -> Any:
        def invoke(*args: Any, **kwargs: Any) -> Any:
            calls[kind] += 1
            return callback(*args, **kwargs)

        return invoke

    monkeypatch.setattr(main.engine, "markets_here", observed("reads", main.engine.markets_here))
    monkeypatch.setattr(main.engine, "set_markets_excluded", observed("writes", main.engine.set_markets_excluded))
    monkeypatch.setattr(main, "_request_view", observed("views", main._request_view))
    synthetic = {
        "address": 42,
        "market_selection": selection,
        "excluded": list(selection["ids"]),
        "markets": [MOBILE],
        "listings": [listing(2, 500_000)],
        "now": NOW.isoformat(),
        "max_age_hours": 720,
        "required_pad": "L",
        "hold": {},
        "means": {},
        "position": None,
    }
    assert found._apply_here(here_result(found, synthetic))
    found.carriers_box.setChecked(True)
    assert len(found.lines) == 1 and found.lines[0].sell is None
    assert found.table.rowCount() == 1
    price_index = found.table.keys.index(view.SELL)
    buyer_index = found.table.keys.index(view.BUYER)
    assert found.table.isColumnHidden(price_index)
    assert not found.table.isColumnHidden(buyer_index)
    assert found.table.item(0, buyer_index).text() == i18n.tr(view.CARRIERS_ONLY)
    found.table.set_column_shown(buyer_index, False)
    for width, height in ((944, 800), (1520, 900), (1920, 1080)):
        main.resize(width, height)
        app.processEvents()
        assert (main.width(), main.height()) == (width, height)
        tip = found.table.item(0, found.table.keys.index(view.COMMODITY)).toolTip()
        assert i18n.tr(view.CARRIERS_ONLY_TIP) in tip and view.price(500_000) in tip
        selected_pad = found.pad_box.currentData()
        found.scope_box.setFocus()
        QTest.keyClick(found.scope_box, Qt.Key.Key_Tab)
        assert app.focusWidget() is found.pad_box
        assert found.pad_box.currentData() == selected_pad
        QTest.keyClick(found.pad_box, Qt.Key.Key_Tab)
        assert app.focusWidget() is found.carriers_box
        QTest.keyClick(found.carriers_box, Qt.Key.Key_Space)
        app.processEvents()
        assert not found.carriers and found.table.rowCount() == 0
        QTest.keyClick(found.carriers_box, Qt.Key.Key_Space)
        app.processEvents()
        assert found.carriers and found.table.rowCount() == 1
        assert found.table.isColumnHidden(buyer_index)
        assert calls == {"reads": 0, "writes": 0, "views": 0}
