# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Exact current port readmission, with no historical trade values or allocation."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from emerit import market_selection, markets, rare_circuits, rare_ship_plan
from emerit.journal.market_snapshot import snapshot_ops
from emerit.records import MarketItem
from emerit.storage import repo
from tests.test_rare_role_reader import context as received_role_context
from tests.test_rare_ship_plan import AT, COLLECTION, NOW, RULES, capture, fixture, run, selected, station


def seed(*, origin=(2, 11), sale=(1, 10), keys=("syntheticrare",)):
    return rare_circuits.HistoryRouteSeed("received-basket", origin, sale, keys, (101,), (202,), "2026-09-12T17:00:00Z")


def read(conn, **kwargs):
    return rare_ship_plan.load_history_draft(
        conn, RULES, now=NOW, seed=kwargs.pop("seed", seed()), selected=kwargs.pop("selected", selected()), **kwargs
    )


def test_exact_ports_read_current_quotes_and_never_invoke_automatic_discovery_or_loop(conn, monkeypatch):
    fixture(conn)
    automatic_before = run(conn)
    monkeypatch.setattr(rare_ship_plan, "_discover_origins", lambda *args, **kwargs: pytest.fail("global discovery"))
    monkeypatch.setattr(rare_circuits, "plan_two_port", lambda *args, **kwargs: pytest.fail("unproved B→A leg"))
    traces = []
    conn.set_trace_callback(traces.append)
    changes = conn.total_changes
    result = read(conn)
    conn.set_trace_callback(None)
    assert conn.total_changes == changes
    assert result["kind"] == "history_route" and result["version"] == 1
    assert [(s["side"], s["system_address"], s["market_id"]) for s in result["stops"]] == [
        ("buy", 2, 11),
        ("sell", 1, 10),
    ]
    line = result["lines"][0]
    assert (line["purchase_quote"]["price"], line["purchase_quote"]["quantity"]) == (100, 30)
    assert (line["sale_quote"]["price"], line["sale_quote"]["quantity"]) == (500, 100)
    assert line["purchase_quote"]["observed_at"] == AT
    assert result["seed"]["last_sale_at"] != line["purchase_quote"]["observed_at"]
    assert set(line).isdisjoint({"quantity", "profit_credits", "merits", "merits_per_hour", "duration_seconds"})
    quote_sql = [sql for sql in traces if "FROM market_observations" in sql]
    assert len(quote_sql) == 2
    assert all("market_id=11" in sql or "market_id=10" in sql for sql in quote_sql)
    monkeypatch.undo()
    assert run(conn) == automatic_before


@pytest.mark.parametrize("stock", [0, None])
def test_zero_and_unknown_stock_are_kept_as_different_current_observations(conn, stock):
    fixture(conn, stock=stock)
    line = read(conn)["lines"][0]
    assert line["purchase_quote"]["quantity"] is stock
    assert ("stock_zero" if stock == 0 else "stock_unknown") in line["purchase_reasons"]


def test_unknown_destination_price_is_not_filled_by_history_or_purchase_price(conn):
    fixture(conn)
    conn.execute("UPDATE market_observations SET sell_price=NULL WHERE market_id=10")
    line = read(conn)["lines"][0]
    assert line["sale_quote"]["price"] is None and line["purchase_quote"]["price"] == 100
    assert "destination_price_unknown" in line["sale_reasons"]


def test_unavailable_role_factory_is_pure_and_keeps_every_key_and_stop():
    draft = seed(keys=("rare_a", "rare_b"))
    result = rare_ship_plan.unavailable_history_draft(
        draft,
        reasons=("rare_role_pending",),
        source_kind="role",
        source_context={"status": "pending"},
        source_dataset_id=COLLECTION,
    )
    assert result["source_context"] == {"status": "pending", "source_kind": "role"}
    assert [line["commodity"] for line in result["lines"]] == ["rare_a", "rare_b"]
    assert len(result["stops"]) == 2 and result["status"] == "unavailable"
    assert all(line["purchase_quote"] is None and line["sale_quote"] is None for line in result["lines"])


def test_changed_dataset_refuses_before_market_lookup_without_a_session_fallback(conn):
    fixture(conn)
    traces = []
    conn.set_trace_callback(traces.append)
    result = read(conn, selected=selected(selection_key=("different-dataset", "owner", 0, "save")))
    conn.set_trace_callback(None)
    assert result["reasons"] == ["selected_dataset_changed"]
    assert len(result["lines"]) == 1 and len(result["stops"]) == 2
    assert not any("FROM market_observations" in sql for sql in traces)


@pytest.mark.parametrize("side", ["buy", "sell"])
def test_identity_change_keeps_requested_port_and_never_substitutes_an_alternative(conn, side):
    fixture(conn)
    market = 11 if side == "buy" else 10
    conn.execute("UPDATE stations SET system_address=999 WHERE market_id=?", (market,))
    result = read(conn)
    stop = next(stop for stop in result["stops"] if stop["side"] == side)
    assert stop["market_id"] == market and stop["system_address"] == (2 if side == "buy" else 1)
    assert stop["port"] is None and stop["status"] == "refused"
    assert stop["reasons"] == ["history_port_identity_changed"]
    assert len(result["lines"]) == 1


def test_missing_key_keeps_an_explicit_line_instead_of_silently_shortening_the_route(conn):
    fixture(conn)
    result = read(conn, seed=seed(keys=("syntheticrare", "not_observed")))
    assert [line["commodity"] for line in result["lines"]] == ["syntheticrare", "not_observed"]
    missing = result["lines"][1]
    assert missing["purchase_quote"] is None and missing["sale_quote"] is None
    assert "origin_quote_unknown" in missing["reasons"] and "sale_quote_unknown" in missing["reasons"]


def test_same_system_different_markets_survive_only_in_the_opt_in_facts(conn):
    fixture(conn)
    conn.execute("UPDATE stations SET system_address=1,star_system='Target' WHERE market_id=11")
    result = read(conn, seed=seed(origin=(1, 11)))
    assert [stop["market_id"] for stop in result["stops"]] == [11, 10]
    assert all(stop["port"] is not None for stop in result["stops"])
    assert result["lines"][0]["purchase_quote"]["price"] == 100
    assert run(conn)["proposals"] == []


@pytest.mark.parametrize("case", ["excluded", "pad", "closed", "carrier"])
def test_current_access_pad_and_p0_guards_are_not_overridden_by_a_proven_history(conn, case):
    fixture(conn)
    kwargs = {}
    if case == "excluded":
        kwargs["selection"] = market_selection.Snapshot({2: frozenset({11})})
    elif case == "pad":
        conn.execute("UPDATE stations SET max_pad='S' WHERE market_id=11")
    elif case == "closed":
        conn.execute(
            "UPDATE stations SET status=?,status_at=? WHERE market_id=11",
            (next(iter(markets.DAMAGED_STATION_STATES)), AT),
        )
    else:
        conn.execute("UPDATE stations SET is_carrier=1 WHERE market_id=11")
    line = read(conn, **kwargs)["lines"][0]
    assert line["purchase_status"] == "refused"
    assert line["commodity"] == "syntheticrare" and line["sale_quote"] is not None


@pytest.mark.parametrize("catalogued", [False, True])
def test_quotes_and_commodity_identity_keep_their_own_ports_and_dates(conn, catalogued):
    fixture(conn)
    symbol = "soontillrelics" if catalogued else "newrare"
    quote_at = "2026-09-14T17:00:00Z"
    confirmed = "2026-09-14T18:00:00.123456Z"
    contrary = "2026-09-14T19:00:00Z"
    for market, item in (
        (11, MarketItem(symbol, 0, 100, 0, 20)),
        (10, MarketItem(symbol, 500, 0, 0, 0)),
    ):
        repo.record_public_market_observations(conn, market, quote_at, None, "eddn", [item], None)
    if not catalogued:
        capture(conn, market=13, name="Witness", commodity=symbol, at=confirmed)
    draft = seed(keys=(symbol,))
    line = read(conn, seed=draft)["lines"][0]
    assert line["purchase_quote"]["observed_at"] == line["sale_quote"]["observed_at"] == quote_at
    assert (line["purchase_quote"]["price"], line["sale_quote"]["price"]) == (100, 500)
    evidence = line["commodity_identity"]
    if catalogued:
        assert evidence["status"] == "catalogue" and evidence["observed_at"] is None
    else:
        assert (evidence["market_id"], evidence["observed_at"]) == (13, confirmed)
    assert "rarity_refused" not in line["reasons"]
    capture(conn, market=13, name="Witness", commodity=symbol, rare=False, at=contrary)
    updated = read(conn, seed=draft)["lines"][0]
    assert updated["purchase_quote"] == line["purchase_quote"] and updated["sale_quote"] == line["sale_quote"]
    assert updated["status"] == "partial"
    assert "rarity_sources_disagree" in updated["reasons"]
    assert updated["commodity_identity"] == {
        **evidence,
        "conflicting_report": True,
        "conflicting_market_id": 13,
        "conflicting_at": contrary,
    }


def test_future_quote_date_is_not_turned_into_a_current_observation(conn):
    fixture(conn)
    conn.execute("UPDATE market_observations SET observed_at='2026-09-15T18:00:00Z' WHERE market_id=11")
    line = read(conn)["lines"][0]
    assert line["purchase_quote"]["observed_at"] is None
    assert "origin_quote_date_unknown" in line["purchase_reasons"]


def test_explicit_zero_sale_price_and_demand_are_retained_without_inventing_allocation(conn):
    fixture(conn, bid=0, demand=100)
    repo.record_market_observations(
        conn, 10, "2026-09-14T19:00:00Z", None, "synthetic", [MarketItem("syntheticrare", 0, 0, 0, 0)], None
    )
    line = read(conn)["lines"][0]
    assert line["sale_quote"]["price"] == line["sale_quote"]["quantity"] == 0
    assert "demand_zero" not in line["sale_reasons"]


def test_all_sixteen_keys_stay_within_unchanged_p0_budgets_and_exact_queries(conn):
    keys = tuple(f"rare_{index:02}" for index in range(16))
    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES ('fleet:dataset_id',?)", (COLLECTION,))
    for address, name in ((1, "Target"), (2, "Origin")):
        repo.upsert_system(conn, address, name, address * 100, 0, 0, AT)
    station(conn, 10, 1, "Target")
    station(conn, 11, 2, "Origin")
    repo.upsert_market(conn, 10, "Target", "Port 10", False, AT, "synthetic")
    repo.record_market_observations(
        conn, 10, AT, None, "synthetic", [MarketItem(key, 500, 0, 100, 0) for key in keys], None
    )
    payload = {
        "timestamp": AT,
        "MarketID": 11,
        "StationName": "Port 11",
        "StarSystem": "Origin",
        "StationType": "Coriolis",
        "Items": [
            {"Name": key, "Rare": True, "Stock": 30, "BuyPrice": 100, "SellPrice": 0, "Demand": 0} for key in keys
        ],
    }
    for operation, arguments in snapshot_ops(json.dumps(payload).encode(), payload, "synthetic", None):
        operation(conn, *arguments)
    result = read(conn, seed=seed(keys=keys))
    assert [line["commodity"] for line in result["lines"]] == list(keys)
    assert result["coverage"]["quote_count"] == 32
    assert result["coverage"]["rarity_usage"]["anchors"] <= 32
    assert result["coverage"]["rarity_usage"]["payloads"] <= 128


def test_good_capture_beside_an_unreadable_capture_marks_the_draft_partial(conn):
    fixture(conn)
    conn.execute(
        "INSERT INTO market_snapshots(market_id,captured_at,sha256,item_count,payload_zlib,trigger,ingested_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (11, AT, "0" * 64, 1, b"damaged", "synthetic", AT),
    )
    draft = read(conn)
    assert draft["coverage"]["complete"] is False
    item = draft["lines"][0]
    assert item["purchase_quote"]["price"] == 100 and item["sale_quote"]["price"] == 500
    assert item["commodity_identity"]["market_id"] == 11


def test_reader_releases_only_its_savepoint_and_preserves_caller_write(conn):
    fixture(conn)
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("INSERT INTO meta(key,value) VALUES ('synthetic:caller','retained')")
    calls = 0

    def stop():
        nonlocal calls
        calls += 1
        if calls == 3:
            raise RuntimeError("cancelled")

    with pytest.raises(RuntimeError, match="cancelled"):
        read(conn, checkpoint=stop)
    assert conn.in_transaction
    assert conn.execute("SELECT value FROM meta WHERE key='synthetic:caller'").fetchone()[0] == "retained"
    conn.commit()


def test_received_role_context_stays_role_and_uses_its_dataset(conn):
    fixture(conn)
    base = rare_ship_plan.planning_context(selected())
    budget = rare_circuits.FutureCargoBudget(
        rare_circuits.BudgetEvidence(20), rare_circuits.BudgetEvidence(0), "rare", "declared", "synthetic"
    )
    context = replace(base, source_kind="role", selection_key=("rare", "synthetic"), future_budget=budget)
    result = read(conn, selected={}, planning_context=context, source_dataset_id=COLLECTION)
    assert result["source_context"]["source_kind"] == "role"
    assert result["source_context"]["selection_key"] == ("rare", "synthetic")
    assert result["lines"][0]["purchase_quote"]["price"] == 100


def test_owner_received_custom_role_needs_no_fleet_dataset_or_session_fallback(conn, settings):
    fixture(conn)
    conn.execute("DELETE FROM meta WHERE key='fleet:dataset_id'")
    received = received_role_context(conn, settings)
    assert received.status == "received" and received.source_dataset_id is None
    assert received.planning.selection_key is None and received.planning.loadout_ref == ()
    traces = []
    conn.set_trace_callback(traces.append)
    result = read(conn, selected={}, planning_context=received.planning, source_dataset_id=received.source_dataset_id)
    conn.set_trace_callback(None)
    assert result["source_context"]["source_kind"] == "role"
    assert result["source_context"]["selection_key"] is None
    assert result["source_context"]["nominal_capacity"] == 200
    assert result["lines"][0]["purchase_quote"]["price"] == 100
    assert result["lines"][0]["purchase_pad_fit"] is True
    assert not any("fleet:dataset_id" in sql for sql in traces)


def test_explicit_role_dataset_is_still_checked_without_using_session_selection(conn, settings):
    fixture(conn)
    received = received_role_context(conn, settings)
    assert received.status == "received"
    result = read(conn, planning_context=received.planning, source_dataset_id="changed-native-dataset")
    assert result["reasons"] == ["selected_dataset_changed"]
    assert result["source_context"]["source_kind"] == "role"
    assert all(line["purchase_quote"] is None for line in result["lines"])
