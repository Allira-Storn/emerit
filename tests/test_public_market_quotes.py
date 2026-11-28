# SPDX-License-Identifier: GPL-3.0-or-later
"""Initial prices without market activity must reach SQLite only through their native receipt."""

from dataclasses import replace

import pytest

from emerit import candidates, rare_eddn_watch
from emerit.eddn.normalize import SCHEMA_COMMODITY, Deduper, normalize_eddn
from emerit.sources import ardent, spansh
from emerit.storage import repo
from tests.test_candidates import NOW, RULES, _ago, _ring, _station, _system
from tests.test_eddn_normalize import RECEIVED, _msg
from tests.test_rare_eddn_batch_watch_20261105 import apply as commit_eddn

AT = "2026-09-14T19:34:39Z"
PRICE = 260_000


def eddn(settings, *, at=AT, items=None, deduper=None, **fields):
    if items is None:
        items = [{"name": "platinum", "sellPrice": PRICE, "buyPrice": 0, "stock": 0, "demand": 0}]
    message = {"marketId": 51, "stationName": "Test Port", "systemName": "Test", "timestamp": at, "commodities": items}
    return normalize_eddn(
        _msg(SCHEMA_COMMODITY, {**message, **fields}), RECEIVED, settings, Deduper() if deduper is None else deduper
    )


def spansh_dump(settings, *, quote_at=AT, station_type="Coriolis Starport", item=None):
    commodity = {"symbol": "Platinum", "sellPrice": PRICE, "buyPrice": 0, "supply": 0, "demand": 0}
    station = {
        "id": 51,
        "name": "Test Port",
        "type": station_type,
        "landingPads": {"large": 1},
        "market": {"updateTime": quote_at, "commodities": [commodity if item is None else item]},
    }
    system = {"id64": 77, "name": "Test", "date": AT, "coords": {"x": 0, "y": 0, "z": 0}, "stations": [station]}
    return spansh.dump_ops(system, settings)


def ardent_row(**fields):
    row = {
        "marketId": 51,
        "stationName": "Test Port",
        "stationType": "Coriolis",
        "systemAddress": 77,
        "systemName": "Test",
        "maxLandingPadSize": 3,
        "commodityName": "platinum",
        "sellPrice": PRICE,
        "buyPrice": 0,
        "stock": 0,
        "demand": 0,
        "updatedAt": AT,
    }
    return {**row, **fields}


def ardent_orders(settings, **fields):
    return ardent.rows_to_ops([ardent_row(**fields)], settings, settings.commodity_watchlist)


def quotes(conn):
    return [
        tuple(row)
        for row in conn.execute(
            "SELECT commodity,sell_price,demand,supply,last_confirmed_at,source FROM market_observations WHERE is_latest=1"
        )
    ]


@pytest.mark.parametrize("source", ["eddn", "spansh", "ardent"])
def test_native_public_quote_is_preserved_and_replay_does_not_duplicate_it(conn, settings, source):
    ops = {
        "eddn": lambda: eddn(settings).ops,
        "spansh": lambda: spansh_dump(settings),
        "ardent": lambda: ardent_orders(settings),
    }[source]()
    repo.apply_many(conn, ops)
    repo.apply_many(conn, ops)
    assert quotes(conn) == [("platinum", PRICE, 0, 0, AT, source)]
    assert conn.execute("SELECT count(*) FROM market_observations").fetchone()[0] == 1


@pytest.mark.parametrize("source", ["eddn", "spansh", "ardent"])
def test_public_watchlist_applies_even_to_the_first_price(conn, settings, source):
    settings = replace(settings, commodity_watchlist=frozenset({"osmium"}))
    ops = {
        "eddn": lambda: eddn(settings).ops,
        "spansh": lambda: spansh_dump(settings),
        "ardent": lambda: ardent_orders(settings),
    }[source]()
    repo.apply_many(conn, ops)
    assert not quotes(conn)


def test_a_first_public_sale_quote_reaches_the_normal_destination_evaluation(conn, settings):
    _system(conn, 1700, "Twin", settings.power, "Exploited")
    _ring(conn, 1700, "Twin", 5, "Twin 2", [("Twin 2 A Ring", "eRingClass_Metalic")])
    repo.upsert_ring_signals(conn, 1700, "Twin", 6, "Twin 2 A Ring", {"platinum": 1}, _ago(4), "eddn")
    _station(conn, 17001, 1700, "Twin Port", "L")
    repo.apply_many(conn, eddn(settings, marketId=17001, stationName="Twin Port", systemName="Twin").ops)
    row = candidates.evaluate_one(
        conn, 1700, "Twin", settings, RULES, now=NOW, commodities=frozenset({"platinum"}), methods=frozenset({"laser"})
    )
    assert (row.best_station, row.best_commodity, row.best_sell_price, row.best_demand) == (
        "Twin Port",
        "platinum",
        PRICE,
        0,
    )


@pytest.mark.parametrize("carrier_first", [False, True])
def test_laser_discovery_and_sale_use_carrier_evidence_from_its_market(conn, settings, carrier_first):
    _system(conn, 77, "Test", "Edmund Mahon", "Fortified")
    carrier = eddn(settings, stationType="StrongholdCarrier", items=[]).ops
    quote = ardent_orders(settings, stationType=None)
    if carrier_first:
        repo.apply_many(conn, carrier)
    repo.apply_many(conn, quote)

    def prospects():
        return candidates.laser_market_prospects(conn, settings, RULES, NOW, {"L": 0}, (0, 0, 0), valid_days=30)

    if not carrier_first:
        assert prospects() == [(77, "Test")]
        repo.apply_many(conn, carrier)
    assert not prospects()
    _ring(conn, 77, "Test", 5, "Test 2", [("Test 2 A Ring", "eRingClass_Metalic")])
    repo.upsert_ring_signals(conn, 77, "Test", 6, "Test 2 A Ring", {"platinum": 1}, _ago(4), "eddn")
    row = candidates.evaluate_one(
        conn, 77, "Test", settings, RULES, now=NOW, commodities=frozenset({"platinum"}), methods=frozenset({"laser"})
    )
    assert row.best_station is None
    plan = candidates.sale_plan(conn, 77, {"platinum": 240}, settings, RULES, row, NOW)
    assert not plan["stations"] and plan["total_merits"] == 0


@pytest.mark.parametrize(
    "forbidden",
    [
        {"stationName": None},
        {"stationName": "ABC-123"},
        {"stationType": "StrongholdCarrier"},
        {"prohibited": "invalid"},
    ],
)
def test_unqualified_eddn_receipts_cannot_supply_a_first_zero_volume_price(conn, settings, forbidden):
    repo.apply_many(conn, eddn(replace(settings, keep_carrier_markets=True), **forbidden).ops)
    assert not quotes(conn)


@pytest.mark.parametrize(
    "extra",
    [
        {"stationName": None},
        {"stationType": "FleetCarrier"},
        {"stationType": "StrongholdCarrier"},
        {"updatedAt": "invalid"},
    ],
)
def test_unqualified_ardent_rows_cannot_supply_a_first_zero_volume_price(conn, settings, extra):
    repo.apply_many(conn, ardent_orders(settings, **extra))
    assert not quotes(conn)


@pytest.mark.parametrize("stamp", [None, "invalid"])
def test_an_undated_spansh_price_is_unknown_age_and_never_replaces_a_dated_order(conn, settings, stamp):
    repo.apply_many(conn, spansh_dump(settings, quote_at=stamp))
    assert quotes(conn) == [("platinum", PRICE, 0, 0, "", "spansh")]
    repo.apply_many(
        conn, eddn(settings, items=[{"name": "platinum", "sellPrice": 123_000, "stock": 0, "demand": 0}]).ops
    )
    repo.apply_many(conn, spansh_dump(settings, quote_at=stamp))
    assert quotes(conn) == [("platinum", 123_000, 0, 0, AT, "eddn")]


@pytest.mark.parametrize("first", ["ardent", "eddn-stronghold", "spansh-stronghold"])
def test_persistent_carrier_classification_survives_eddn_missing_station_type(conn, settings, first):
    # A classified carrier does not become fixed when a later envelope omits the type.
    ops = {
        "ardent": lambda: ardent_orders(settings, stationType="FleetCarrier"),
        "eddn-stronghold": lambda: eddn(settings, stationType="StrongholdCarrier").ops,
        "spansh-stronghold": lambda: spansh_dump(settings, station_type="StrongholdCarrier"),
    }[first]()
    repo.apply_many(conn, ops)
    repo.apply_many(conn, eddn(settings).ops)
    assert not quotes(conn)


@pytest.mark.parametrize(
    "item",
    [
        {"name": "platinum", "meanPrice": PRICE, "buyPrice": PRICE, "stock": 0, "demand": 0},
        {"name": "platinum", "sellPrice": True, "stock": 0, "demand": 0},
        {"name": "platinum", "sellPrice": PRICE, "stock": False, "demand": 0},
        {"name": "platinum", "sellPrice": PRICE, "stock": 0, "demand": None},
        {"name": "platinum", "sellPrice": 0, "stock": 0, "demand": 0},
    ],
)
def test_missing_and_invalid_values_do_not_supply_a_public_first_quote(conn, settings, item):
    repo.apply_many(conn, eddn(settings, items=[item]).ops)
    assert not quotes(conn)


def test_public_receipt_uses_one_fixed_market_lookup_and_preserves_scoped_eddn_guard(conn, settings):
    items = [{"name": key, "sellPrice": PRICE, "demand": 0, "stock": 0} for key in ("platinum", "painite", "osmium")]
    queries = []
    conn.set_trace_callback(queries.append)
    try:
        batch = commit_eddn(conn, eddn(settings, items=items).ops)
    finally:
        conn.set_trace_callback(None)
    assert batch.scope == rare_eddn_watch.Scope.receive(markets=(51,))
    assert len(quotes(conn)) == 3
    assert sum("FROM markets m LEFT JOIN stations" in query for query in queries) == 1


def test_explicit_prohibition_beats_a_contradiction_and_late_replays_but_omissions_do_not_withdraw(conn, settings):
    # Even a prohibition seen before any price prevents a late quote from reopening the order.
    denied = eddn(settings, prohibited=["Platinum"])
    batch = commit_eddn(conn, denied.ops)
    assert batch.scope == rare_eddn_watch.Scope.receive(markets=(51,))
    for at in ("2026-09-14T19:34:30Z", AT, AT, "2026-09-14T19:34:30Z"):
        repo.apply_many(conn, eddn(settings, at=at).ops)
    assert quotes(conn) == [("platinum", None, None, None, AT, "eddn")]
    assert conn.execute("SELECT count(*) FROM market_observations").fetchone()[0] == 3
    next_at = "2026-09-14T19:34:40Z"
    repo.apply_many(conn, eddn(settings, at=next_at).ops)
    repo.apply_many(conn, eddn(settings, at="2026-09-14T19:34:41Z", items=[]).ops)
    assert quotes(conn) == [("platinum", PRICE, 0, 0, next_at, "eddn")]


def test_an_explicit_ban_supersedes_an_empty_reading_and_only_explicit_proof_reconfirms_it(conn, settings):
    repo.apply_many(conn, eddn(settings, at="2026-09-14T19:34:34Z").ops)
    empty = [{"name": "platinum"}]
    repo.apply_many(conn, eddn(settings, at=AT, items=empty).ops)
    assert conn.execute("SELECT change_kind FROM market_observations WHERE is_latest=1").fetchone()[0] == "change"
    repo.apply_many(conn, eddn(settings, at=AT, items=empty, prohibited=["platinum"]).ops)
    repo.apply_many(conn, eddn(settings, at=AT).ops)
    later = "2026-09-14T19:34:42Z"
    repo.apply_many(conn, eddn(settings, at=later, items=empty).ops)
    assert quotes(conn) == [("platinum", None, None, None, AT, "eddn")]
    assert conn.execute("SELECT change_kind FROM market_observations WHERE is_latest=1").fetchone()[0] == "prohibited"
    reopened = "2026-09-14T19:34:40Z"
    repo.apply_many(conn, eddn(settings, at=reopened).ops)
    assert quotes(conn) == [("platinum", PRICE, 0, 0, reopened, "eddn")]


@pytest.mark.parametrize("ban_first", [False, True])
def test_one_receiver_admits_new_watched_prohibitions_without_replaying_ordinary_prices(conn, settings, ban_first):
    deduper = Deduper()
    settings = replace(settings, commodity_watchlist=frozenset({"platinum", "gold", "osmium"}))

    def receive(banned, osmium):
        items = [
            {"name": key, "sellPrice": price, "stock": 0, "demand": 0}
            for key, price in (("platinum", PRICE), ("osmium", osmium))
        ]
        outcome = eddn(settings, deduper=deduper, prohibited=banned, items=items)
        repo.apply_many(conn, outcome.ops)
        return outcome

    first, second = (["Platinum", "Gold"], ["beer"]) if ban_first else (["beer"], ["Gold", "Platinum"])
    assert receive(first, 123_000).kept
    assert receive(second, 130_000).kept is (not ban_first)
    assert receive(["gold", "platinum", "$platinum_name;", "beer"], 140_000).dropped == "duplicate"
    assert receive([], 150_000).dropped == "duplicate"
    assert {row[0]: row[1] for row in quotes(conn)} == {"osmium": 123_000, "gold": None, "platinum": None}


def test_unfiltered_receiver_retains_a_fixed_size_prohibition_key(settings):
    deduper = Deduper()
    settings = replace(settings, commodity_watchlist=None)
    symbols = [f"synthetic{index}" for index in range(300)]
    assert eddn(settings, deduper=deduper, prohibited=symbols).kept
    base, restriction = deduper._seen
    assert len(base) == 3 and restriction[:-1] == base
    assert type(restriction[-1]) is bytes and len(restriction[-1]) == 32
    assert eddn(settings, deduper=deduper, prohibited=symbols[::-1]).dropped == "duplicate"


@pytest.mark.parametrize("demand", [0, 20])
def test_undated_spansh_prices_never_reopen_a_prohibited_order_at_any_volume(conn, settings, demand):
    prior = "2026-09-14T19:34:35Z"
    repo.apply_many(conn, eddn(settings, at=prior, prohibited=["platinum"]).ops)
    row = {"symbol": "Platinum", "sellPrice": PRICE, "buyPrice": 0, "supply": 0, "demand": demand}
    ops = spansh_dump(settings, quote_at=None, item=row)
    repo.apply_many(conn, ops)
    repo.apply_many(conn, ops)
    assert quotes(conn) == [("platinum", None, None, None, prior, "eddn")]
    history = conn.execute(
        "SELECT sell_price,demand,observed_at,change_kind FROM market_observations WHERE is_latest=0"
    )
    assert [tuple(value) for value in history] == [(PRICE, demand, "", "late")]
    assert conn.execute("SELECT last_seen_at FROM stations WHERE market_id=51").fetchone()[0] == AT


@pytest.mark.parametrize("carrier_flags", [("StrongholdCarrier", 0, 1), ("FleetCarrier", 1, 0)])
@pytest.mark.parametrize("unknown_at", [AT, "2026-09-14T19:34:40Z"])
@pytest.mark.parametrize("reverse", [False, True])
def test_ardent_keeps_a_mobile_identification_from_any_commodity_in_the_batch(
    conn, settings, carrier_flags, unknown_at, reverse
):
    carrier, personal, stronghold = carrier_flags
    rows = [ardent_row(stationType=carrier), ardent_row(stationType=None, commodityName="osmium", updatedAt=unknown_at)]
    repo.apply_many(conn, ardent.rows_to_ops(rows[::-1] if reverse else rows, settings, settings.commodity_watchlist))
    assert not quotes(conn)
    flags = conn.execute(
        "SELECT is_carrier,is_stronghold_carrier,last_seen_at FROM stations WHERE market_id=51"
    ).fetchone()
    assert tuple(flags) == (personal, stronghold, unknown_at)
