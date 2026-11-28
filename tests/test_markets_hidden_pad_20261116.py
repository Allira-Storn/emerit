"""Explain only commodities hidden by a known insufficient landing pad."""

from datetime import UTC, datetime, timedelta

from emerit import markets, terms
from emerit.app import markets_view, tables_view
from emerit.catalog import MINEABLE_COMMODITIES

NOW = datetime(2026, 11, 16, 18, tzinfo=UTC)


def _fixture():
    old = (NOW - timedelta(days=100)).isoformat()
    recent = NOW.isoformat()
    stations = [
        markets.Market(1, "Medium one", pad="M"),
        markets.Market(2, "Medium two", pad="M"),
        markets.Market(3, "Large", pad="L"),
        markets.Market(4, "Unknown", pad=None),
        markets.Market(5, "Closed", pad="M", status="Damaged"),
        markets.Market(6, "Carrier", pad="M", carrier=True),
        markets.Market(7, "Excluded", pad="M"),
    ]
    listings = [
        markets.Listing(1, "platinum", sell_price=100, demand=10, seen_at=recent),
        markets.Listing(2, "platinum", sell_price=110, demand=10, seen_at=old),
        markets.Listing(1, "palladium", sell_price=100, demand=10, seen_at=recent),
        markets.Listing(3, "palladium", sell_price=90, demand=10, seen_at=recent),
        markets.Listing(1, "silver", sell_price=100, demand=10, seen_at=recent),
        markets.Listing(4, "silver", sell_price=90, demand=10, seen_at=recent),
        markets.Listing(5, "osmium", sell_price=100, demand=10, seen_at=recent),
        markets.Listing(6, "bromellite", sell_price=100, demand=10, seen_at=recent),
        markets.Listing(7, "tritium", sell_price=100, demand=10, seen_at=recent),
        markets.Listing(1, "gold", sell_price=100, demand=10, seen_at=recent),
        markets.Listing(1, "iridium", buy_price=100, supply=10, seen_at=recent),
        markets.Listing(1, "painite", sell_price=100, demand=0, seen_at=recent),
    ]
    return stations, listings


def _calculate(*, side="sell", scope="all", required="L", carriers=False, hold=None, needle="", local=None):
    stations, listings = _fixture()
    options = dict(now=NOW, max_age_hours=720, required_pad=required, carriers=carriers, hold=hold or {}, excluded={7})
    current = markets.board(stations, listings, **options)
    old_lines = list(current)
    hidden = markets_view.hidden_by_pad(
        stations, listings, current, **options, side=side, scope=scope, local_mining=local, address=42, needle=needle
    )
    assert current == old_lines and markets.board(stations, listings, **options) == old_lines
    return {line.commodity: tuple(quote.market.name for quote in quotes) for line, quotes in hidden}


def test_pad_only_station_reasons_and_held_items():
    result = _calculate(hold={"gold": 3})
    assert result == {"painite": ("Medium one",), "platinum": ("Medium one", "Medium two")}
    assert _calculate(hold={"gold": 3}, carriers=True) == {
        "bromellite": ("Carrier",),
        "painite": ("Medium one",),
        "platinum": ("Medium one", "Medium two"),
    }


def test_side_unknown_all_and_name_filter():
    assert _calculate(side="buy") == {"iridium": ("Medium one",)}
    assert _calculate(required=None) == {}
    assert _calculate(required=markets.UNKNOWN_SHIP_PAD) == {}
    needle = tables_view.fold(terms.term("commodity", "platinum"))
    assert _calculate(hold={"gold": 3}, needle=needle) == {"platinum": ("Medium one", "Medium two")}


def test_local_mining_scope_uses_same_filter_as_table():
    possible = frozenset({"platinum"})
    local = {
        "address": 42,
        "status": "ready",
        "possible": possible,
        "unknown": frozenset(MINEABLE_COMMODITIES) - possible,
        "not_matched": frozenset(),
    }
    assert _calculate(scope="local", local=local, hold={"gold": 3}) == {"platinum": ("Medium one", "Medium two")}
    assert _calculate(scope="local", local=None) == {}
