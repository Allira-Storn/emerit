# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Synthetic market evidence and automatic empty-hold plans."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from emerit import rare_ship_plan
from emerit.journal.market_snapshot import snapshot_ops
from emerit.records import MarketItem
from emerit.rules import load_rules
from emerit.storage import repo

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)
AT = "2026-09-14T18:00:00Z"
COLLECTION = "00000000-0000-0000-0000-000000000001"
RULES = load_rules()
CANDIDATE = {"pp_activity": "reinforcement", "controlling_power": "Arissa Lavigny-Duval"}


def selected(**changes):
    return {
        "status": "received",
        "selection_key": (COLLECTION, "owner", 0, "save"),
        "loadout_ref": {"sha256": "synthetic", "event_id": 1},
        "capacity": 20,
        "maximum_jump_range": 40.0,
        "required_pad": "M",
        "at": AT,
        "is_current": False,
        **changes,
    }


def station(conn, market, address, name, *, pad="L", carrier=0):
    conn.execute(
        "INSERT INTO stations(market_id,system_address,star_system,station_name,max_pad,is_carrier,"
        "first_seen_at,last_seen_at,last_source) VALUES (?,?,?,?,?,?,?,?,'synthetic')",
        (market, address, name, f"Port {market}", pad, carrier, AT, AT),
    )


def capture(conn, market=11, name="Origin", rare=True, stock=30, ask=100, commodity="syntheticrare", at=AT):
    item = {"Name": commodity, "Rare": rare, "Stock": stock, "BuyPrice": ask, "SellPrice": 0, "Demand": 0}
    data = {
        "timestamp": at,
        "MarketID": market,
        "StationName": f"Port {market}",
        "StarSystem": name,
        "StationType": "Coriolis",
        "Items": [item],
    }
    for operation, arguments in snapshot_ops(json.dumps(data).encode(), data, "synthetic", None):
        operation(conn, *arguments)


def fixture(conn, *, rare=True, stock=30, ask=100, bid=500, demand=100, pad="L"):
    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES ('fleet:dataset_id',?)", (COLLECTION,))
    repo.upsert_system(conn, 1, "Target", 0, 0, 0, AT)
    repo.upsert_system(conn, 2, "Origin", 120, 0, 0, AT)
    station(conn, 10, 1, "Target", pad=pad)
    station(conn, 11, 2, "Origin")
    repo.upsert_market(conn, 10, "Target", "Port 10", False, AT, "synthetic")
    repo.record_market_observations(
        conn,
        10,
        AT,
        None,
        "synthetic",
        [MarketItem("syntheticrare", bid, 0, demand, 0)],
        None,
    )
    if stock in (None, 0):
        # The repository omits a first inactive quote; establish it through its
        # real owner before testing a received zero/unknown stock transition.
        capture(conn, rare=rare, stock=30, ask=ask, at="2026-09-14T17:00:00Z")
    capture(conn, rare=rare, stock=stock, ask=ask)


def run(conn, ship=None, candidate=CANDIDATE):
    return rare_ship_plan.load(conn, RULES, now=NOW, system_address=1, selected=ship or selected(), candidate=candidate)


def test_automatic_plan_uses_received_prices_and_selected_nominal_capacity(conn):
    fixture(conn)
    result = run(conn)
    proposal = result["proposals"][0]
    assert result["scenario"] == "empty_hold_plan"
    assert proposal["quantity"] == 20
    assert (proposal["purchase_credits"], proposal["sale_credits"], proposal["profit_credits"]) == (2000, 10000, 8000)
    assert proposal["distance_ly"] == 120 and proposal["optimistic_standard_jumps"] == 3
    assert proposal["purchase_price_at"] == proposal["sale_price_at"] == proposal["rarity_at"] == AT
    assert proposal["merits"] is None and proposal["duration_seconds"] is None
    assert result["selected_key"] == selected()["selection_key"]
    assert "personal_allocation_unknown" in proposal["reasons"]


@pytest.mark.parametrize(("symbol", "observed"), [("soontillrelics", False), ("newrare", True)])
def test_rare_identity_travels_with_the_good_between_three_ports(conn, symbol, observed):
    from tests.test_rare_origin_window_20261104 import _snapshot

    fixture(conn, rare=False)
    if observed:
        _snapshot(conn, 9, AT, entries=[{"Name": symbol, "Rare": True}], nonce=1)
    else:
        # A contrary flag at this port is an observation about the catalogue data.
        _snapshot(conn, 9, AT, entries=[{"Name": symbol, "Rare": False}], nonce=1)
    purchase_time = "2026-09-14T17:00:00Z"
    repo.record_market_observations(
        conn, 11, purchase_time, None, "synthetic", [MarketItem(symbol, 0, 100, 0, 30)], None
    )
    repo.record_market_observations(conn, 10, AT, None, "synthetic", [MarketItem(symbol, 500, 0, 100, 0)], None)
    if not observed:
        _snapshot(conn, 10, AT, entries=[{"Name": symbol, "Rare": False}], nonce=2)
    (proposal,) = run(conn)["proposals"]
    assert (proposal["commodity"], proposal["origin_market_id"], proposal["sale_market_id"]) == (symbol, 11, 10)
    assert (proposal["quantity"], proposal["profit_credits"], proposal["merits"]) == (20, 8000, None)
    assert (proposal["purchase_price_at"], proposal["sale_price_at"]) == (purchase_time, AT)
    identity = proposal["circuit"]["evidence"]["rarity"]
    if observed:
        assert identity["market_id"] == 9 and identity["observed_at"] == AT and identity["snapshot_ids"]
    else:
        assert identity["status"] == "catalogue" and identity["observed_at"] is None and not identity["snapshot_ids"]
        assert "rarity_sources_disagree" in proposal["reasons"]


def test_global_rarity_conflict_is_dated_even_at_a_port_without_any_quote(conn):
    from tests.test_rare_origin_window_20261104 import _snapshot

    fixture(conn)
    positive_at = "2026-09-14T18:02:00.123456Z"
    _snapshot(conn, 11, positive_at, entries=[{"Name": "syntheticrare", "Rare": True}], nonce=8)
    (initial,) = run(conn)["proposals"]
    assert "rarity_sources_disagree" not in initial["reasons"]
    later = "2026-09-14T19:08:00.654321Z"
    _snapshot(conn, 91, later, entries=[{"Name": "syntheticrare", "Rare": False}], nonce=1)
    _snapshot(conn, 91, "2026-09-14T19:20:00Z", entries=[{"Name": "other"}], nonce=3)
    _snapshot(conn, 11, "2026-09-14T19:25:00Z", entries=[{"Name": "other"}], nonce=4)
    _snapshot(conn, 93, "2026-09-14T20:08:00.123456+01:00", entries=[{"Name": "syntheticrare", "Rare": False}], nonce=5)
    _snapshot(conn, 92, "2026-09-14T21:00:00Z", entries=[{"Name": "syntheticrare", "Rare": False}], nonce=2)
    (corrected,) = run(conn)["proposals"]
    proof = corrected["circuit"]["evidence"]["rarity"]
    assert (proof["market_id"], proof["observed_at"]) == (11, positive_at)
    assert (proof["conflicting_market_id"], proof["conflicting_at"]) == (91, later)
    assert "rarity_sources_disagree" in corrected["reasons"]
    assert corrected["purchase_price_at"] == corrected["sale_price_at"] == AT
    assert corrected["profit_credits"] == initial["profit_credits"] and corrected["merits"] is None


def test_seller_index_upgrade_keeps_unknown_stock_and_skips_superseded_quotes(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing

    from emerit.storage import db, schema

    with closing(db.connect(tmp_path / "markets.sqlite3")) as connection:
        with monkeypatch.context() as old:
            old.setattr(schema, "SCHEMA_VERSION", 65)
            schema.initialize(connection)
        fixture(connection)
        repo.record_market_observations(
            connection,
            11,
            "2026-09-14T19:00:00Z",
            None,
            "synthetic",
            [MarketItem("syntheticrare", 0, 100, 0, None)],
            None,
        )
        (old_offer,) = run(connection)["proposals"]
        assert (old_offer["origin_market_id"], old_offer["quantity"]) == (11, None)

        def refuse_create(action, name, *_):
            if action == sqlite3.SQLITE_CREATE_INDEX and name == schema.UNKNOWN_STOCK_INDEX:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        connection.set_authorizer(refuse_create)
        try:
            with pytest.raises(sqlite3.DatabaseError):
                schema.initialize(connection)
        finally:
            connection.set_authorizer(None)
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 65
        assert (
            connection.execute("SELECT 1 FROM sqlite_schema WHERE name=?", (schema.UNKNOWN_STOCK_INDEX,)).fetchone()
            is None
        )
        schema.migrate_v66(connection)
        schema.migrate_v66(connection)
        schema.initialize(connection)
        assert run(connection)["proposals"] == [old_offer]
        sql = (
            f"SELECT market_id,supply FROM market_observations INDEXED BY {schema.UNKNOWN_STOCK_INDEX} "
            "WHERE commodity=? AND is_latest=1 AND buy_price>0 AND supply IS NULL"
        )
        assert [tuple(row) for row in connection.execute(sql, ("syntheticrare",))] == [(11, None)]
        assert any(
            schema.UNKNOWN_STOCK_INDEX in row[3]
            for row in connection.execute("EXPLAIN QUERY PLAN " + sql, ("syntheticrare",))
        )


def test_global_seller_search_keeps_unknown_stock_and_excludes_carriers_before_the_limit(conn):
    fixture(conn, rare=False)
    symbol = "soontillrelics"
    repo.record_market_observations(conn, 11, AT, None, "synthetic", [MarketItem(symbol, 0, 100, 0, 30)], None)
    later = "2026-09-14T19:00:00Z"
    repo.record_market_observations(conn, 11, later, None, "synthetic", [MarketItem(symbol, 0, 100, 0, None)], None)
    repo.record_market_observations(conn, 10, AT, None, "synthetic", [MarketItem(symbol, 500, 0, 10, 0)], None)
    for market in range(100, 100 + rare_ship_plan.MAX_ORIGINS_PER_COMMODITY + 1):
        station(conn, market, 2, "Mobile", carrier=int(market % 3 == 0))
        repo.upsert_market(conn, market, "Origin", "Mobile", market % 3 == 1, AT, "synthetic")
        if market % 3 == 2:
            conn.execute("UPDATE stations SET is_stronghold_carrier=1 WHERE market_id=?", (market,))
        repo.record_market_observations(
            conn, market, later, None, "synthetic", [MarketItem(symbol, 0, 110, 0, 35)], None
        )
    plan = run(conn)
    (offer,) = plan["proposals"]
    assert (offer["origin_market_id"], offer["sale_market_id"]) == (11, 10)
    assert offer["quantity"] is None and offer["profit_credits"] is None and offer["merits"] is None
    assert offer["purchase_price_at"] == later and offer["sale_price_at"] == AT
    assert plan["coverage"]["stock_unknown_count"] == 1
    conn.execute("UPDATE markets SET is_carrier=1 WHERE market_id=10")
    assert not run(conn)["proposals"]


@pytest.mark.parametrize("value", [False, None, 1, "true"])
def test_explicit_rare_true_is_required(conn, value):
    fixture(conn, rare=value)
    result = run(conn)
    assert result["proposals"] == [] and result["coverage"]["rarity_refused_count"] == 1


def test_conflicting_rarity_at_one_instant_is_refused(conn):
    fixture(conn)
    capture(conn, rare=False)
    assert run(conn)["proposals"] == []


@pytest.mark.parametrize("stock,count", [(0, "stock_zero_count"), (None, "stock_unknown_count")])
def test_zero_stock_and_unknown_stock_remain_distinct(conn, stock, count):
    fixture(conn, stock=stock)
    result = run(conn)
    assert result["coverage"][count] == 1
    if stock == 0:
        assert result["proposals"] == []
    else:
        assert result["proposals"][0]["quantity"] is None


def test_unknown_destination_price_is_not_replaced_by_purchase_price(conn):
    fixture(conn, bid=None)
    proposal = run(conn)["proposals"][0]
    assert proposal["ask"] == 100 and proposal["bid"] is None
    assert proposal["sale_credits"] is proposal["profit_credits"] is None


def test_loss_and_explicit_zero_sale_price_are_preserved(conn):
    fixture(conn, bid=0)
    proposal = run(conn)["proposals"][0]
    assert proposal["sale_credits"] == 0 and proposal["profit_credits"] == -2000


def test_free_hold_requires_current_and_qualified_cargo(conn):
    fixture(conn)
    distant = run(conn, selected(free_capacity=3, cargo_qualified=True))["proposals"][0]
    assert distant["quantity"] == 20
    current = run(conn, selected(is_current=True, free_capacity=3, cargo_qualified=True))
    assert current["scenario"] == "received_free_hold" and current["proposals"][0]["quantity"] == 3
    unknown = run(conn, selected(is_current=True, free_capacity=3, cargo_qualified=False))
    assert unknown["proposals"][0]["quantity"] is None
    assert unknown["proposals"][0]["profit_credits"] is None
    assert unknown["scenario"] == "unknown_current_hold"


@pytest.mark.parametrize("pad,expected", [("S", False), (None, None)])
def test_pad_unknown_never_becomes_fit(conn, pad, expected):
    fixture(conn, pad=pad)
    result = run(conn)
    if expected is False:
        assert result["proposals"] == []
    else:
        assert result["proposals"][0]["sale_pad_fit"] is None
        assert "pad_fit_unknown" in result["proposals"][0]["reasons"]


@pytest.mark.parametrize("jump_range", [None, 0, float("nan"), True, 1e-308])
def test_missing_or_invalid_range_does_not_invent_jump_effort(conn, jump_range):
    fixture(conn)
    assert run(conn, selected(maximum_jump_range=jump_range))["proposals"][0]["optimistic_standard_jumps"] is None


def test_missing_coordinates_do_not_mean_zero_distance(conn):
    fixture(conn)
    conn.execute("UPDATE systems SET x=NULL WHERE system_address=2")
    proposal = run(conn)["proposals"][0]
    assert proposal["distance_ly"] is proposal["optimistic_standard_jumps"] is None


@pytest.mark.parametrize("demand", [0, 1])
def test_received_zero_or_small_demand_does_not_limit_sales_without_rule(conn, demand):
    fixture(conn)
    at = "2026-09-14T19:00:00Z"
    repo.record_market_observations(
        conn, 10, at, None, "synthetic", [MarketItem("syntheticrare", 500, 0, demand, 0)], None
    )
    assert RULES.state_prices.demand_limits_sale is False
    proposal = run(conn)["proposals"][0]
    assert proposal["demand"] == demand and proposal["sale_price_at"] == at
    assert proposal["quantity"] == 20 and proposal["profit_credits"] == 8000


@pytest.mark.parametrize("demand", [0, 1])
def test_demand_limit_only_applies_when_enabled_by_rule(conn, demand):
    fixture(conn)
    repo.record_market_observations(
        conn, 10, "2026-09-14T19:00:00Z", None, "synthetic", [MarketItem("syntheticrare", 500, 0, demand, 0)], None
    )
    rules = replace(RULES, state_prices=replace(RULES.state_prices, demand_limits_sale=True))
    result = rare_ship_plan.load(conn, rules, now=NOW, system_address=1, selected=selected(), candidate=CANDIDATE)
    if demand == 0:
        assert result["proposals"] == []
    else:
        assert result["proposals"][0]["quantity"] == 1


def test_future_quote_is_refused_and_rarity_has_separate_date(conn):
    fixture(conn)
    conn.execute("UPDATE market_observations SET observed_at='2026-09-14T21:00:00Z' WHERE market_id=11")
    assert run(conn)["proposals"] == []


def test_changed_dataset_and_unavailable_selection_cannot_use_current_ship(conn):
    fixture(conn)
    assert run(conn, selected(status="pending"))["status"] == "unavailable"
    conn.execute("UPDATE meta SET value='different' WHERE key='fleet:dataset_id'")
    assert run(conn)["proposals"] == []


def test_carrier_and_same_system_are_refused(conn):
    fixture(conn)
    conn.execute("UPDATE stations SET is_carrier=1 WHERE market_id=11")
    assert run(conn)["proposals"] == []
    conn.execute("UPDATE stations SET is_carrier=0,system_address=1 WHERE market_id=11")
    assert run(conn)["proposals"] == []


def test_duplicate_latest_quote_is_not_arbitrarily_selected(conn):
    fixture(conn)
    conn.execute(
        "INSERT INTO market_observations(market_id,commodity,buy_price,supply,observed_at,last_confirmed_at,"
        "source,is_latest,change_kind) VALUES (11,'syntheticrare',200,30,?,?,'synthetic',1,'change')",
        (AT, AT),
    )
    result = run(conn)
    assert result["proposals"] == [] and "latest_quote_conflict" in result["reasons"]


def test_origin_budget_retains_bounded_admitted_markets_with_partial_coverage(conn):
    fixture(conn)
    for market in range(20, 29):
        repo.upsert_market(conn, market, "Other", "Port", False, AT, "synthetic")
        station(conn, market, 2, "Origin")
        capture(conn, market=market)
    result = run(conn)
    assert len(result["proposals"]) == 5 and result["coverage"]["complete"] is False
    assert "origin_market_limit" in result["reasons"]


def test_ordinary_target_goods_and_worldwide_quotes_do_not_hide_a_captured_rare(conn):
    fixture(conn)
    repo.record_market_observations(
        conn,
        10,
        AT,
        None,
        "synthetic",
        [MarketItem(f"ordinary{index:04}", 300, 100, 100, 100) for index in range(200)],
        None,
    )
    for market in range(100, 1100):
        repo.upsert_market(conn, market, "Other", "Port", False, AT, "synthetic")
        repo.record_market_observations(
            conn,
            market,
            AT,
            None,
            "synthetic",
            [MarketItem("syntheticrare", 0, 100, 0, 30)],
            None,
        )
    result = run(conn)
    assert len(result["proposals"]) == 1
    assert result["proposals"][0]["origin_market_id"] == 11
    assert result["coverage"]["buyers"] == result["coverage"]["origins"] == 1


def test_read_is_non_mutating_and_unknown_markets_do_not_claim_worldwide_absence(conn):
    fixture(conn)
    before = conn.total_changes
    run(conn)
    assert conn.total_changes == before
    conn.execute("DELETE FROM market_observations WHERE market_id=10")
    result = run(conn)
    assert result["coverage"]["scope"] == "received_local_markets"
    assert result["status"] == "unknown"
