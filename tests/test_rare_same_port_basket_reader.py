# SPDX-License-Identifier: GPL-3.0-or-later
"""One synthetic readonly market cohort supplies Singles and same-port baskets."""

import json
from dataclasses import replace

import pytest

from emerit import rare_circuits, rare_ship_plan
from emerit.journal.market_snapshot import snapshot_ops
from emerit.records import MarketItem
from emerit.storage import repo
from tests.test_rare_role_reader import context as role_context
from tests.test_rare_ship_plan import AT, CANDIDATE, COLLECTION, NOW, RULES, selected, station


def sample(conn, stocks=None, *, bids=None, demands=None):
    stocks = {"rare_a": 30, "rare_b": 40} if stocks is None else stocks
    bids, demands = bids or {}, demands or {}
    repo.set_meta(conn, "fleet:dataset_id", COLLECTION)
    repo.upsert_system(conn, 1, "Target", 0, 0, 0, AT)
    repo.upsert_system(conn, 2, "Origin", 120, 0, 0, AT)
    station(conn, 10, 1, "Target")
    station(conn, 11, 2, "Origin")
    repo.upsert_market(conn, 10, "Target", "Port 10", False, AT, "synthetic")
    for at, quantities in (("2026-09-14T17:00:00Z", {key: 1 for key in stocks}), (AT, stocks)):
        data = {
            "timestamp": at,
            "MarketID": 11,
            "StationName": "Port 11",
            "StarSystem": "Origin",
            "StationType": "Coriolis",
            "Items": [
                {"Name": key, "Rare": True, "Stock": quantity, "BuyPrice": 100, "SellPrice": 0, "Demand": 0}
                for key, quantity in quantities.items()
            ],
        }
        for operation, arguments in snapshot_ops(json.dumps(data).encode(), data, "synthetic", None):
            operation(conn, *arguments)
    # An initial inactive quote is deliberately omitted by the repository;
    # establish each buyer before testing its received transition to zero.
    repo.record_market_observations(
        conn,
        10,
        "2026-09-14T17:00:00Z",
        None,
        "synthetic",
        [MarketItem(key, bids.get(key, 500), 0, 1, 0) for key in stocks],
        None,
    )
    repo.record_market_observations(
        conn,
        10,
        "2026-09-14T19:00:00Z",
        None,
        "synthetic",
        [MarketItem(key, bids.get(key, 500), 0, demands.get(key, 100), 0) for key in stocks],
        None,
    )


def run(conn, *, ctx=None, rules=RULES, ship=None):
    arguments = (
        {"planning_context": ctx.planning, "source_dataset_id": ctx.source_dataset_id}
        if ctx
        else {
            "selected": ship
            or selected(
                capacity=200, is_current=True, cargo_qualified=True, free_capacity=180, cargo_count=20, cargo_at=AT
            ),
        }
    )
    return rare_ship_plan.load(conn, rules, now=NOW, system_address=1, candidate=CANDIDATE, **arguments)


def baskets(result):
    return [item["basket"] for item in result["proposals"] if "basket" in item]


def test_reader_builds_one_basket_before_ranking_without_new_queries_or_single_mutation(conn, monkeypatch):
    sample(conn)
    trace = []
    conn.set_trace_callback(trace.append)
    result = run(conn)
    received_queries = list(trace)
    trace.clear()
    monkeypatch.setattr(
        rare_circuits, "same_port_basket", lambda *args, **kwargs: (None, ("basket_insufficient_known_lines",))
    )
    singles_only = run(conn)
    conn.set_trace_callback(None)
    assert trace == received_queries
    assert [item for item in result["proposals"] if "circuit" in item] == singles_only["proposals"]
    assert result["coverage"] == singles_only["coverage"]
    basket = baskets(result)[0]
    assert set(result["proposals"][0]) == {"basket"}
    assert basket["quantity_total"] == 70 and basket["budget_limit"] == 180
    assert [leg["cargo_load"] for leg in basket["legs"]] == [20, 90]
    assert basket["closing_load"] == 20 and basket["total_distance_ly"] == 240
    assert result["basket_coverage"] == {
        "scope": "received_local_pairs",
        "pair_attempt_count": 1,
        "basket_candidate_count": 1,
        "combined_candidate_count": 3,
        "combined_retained_count": 3,
        "basket_retained_count": 1,
        "basket_truncated_count": 0,
        "assembly_reason_counts": {},
    }


def test_role_uses_same_aggregate_lots_and_all_individual_quote_proofs(conn, settings):
    sample(conn)
    result = run(conn, ctx=role_context(conn, settings))
    basket = baskets(result)[0]
    assert basket["quantity_total"] == 70 and basket["budget_limit"] == 180
    assert basket["source_context"]["source_kind"] == "role"
    for line in basket["lines"]:
        evidence = line["evidence"]
        assert evidence["purchase_quote"]["observation_id"] is not None
        assert evidence["sale_quote"]["observation_id"] is not None
        assert evidence["purchase_quote"]["observed_at"] == AT
        assert evidence["sale_quote"]["observed_at"] == "2026-09-14T19:00:00Z"
        assert evidence["rarity"]["snapshot_ids"] and evidence["rarity"]["sha256s"]
    proof = basket["legs"][1]["declared_geometry"]["bounds_evidence"]
    assert proof["lines"] == basket["lines"] and proof["planned_quantity"] == 70
    assert basket["legs"][1]["declared_geometry"]["cargo_upper"] == 90


def test_budget_excess_reports_assembly_refusal_while_singles_remain_exact(conn, settings):
    sample(conn, bids={"rare_a": 50, "rare_b": 500})
    result = run(conn, ctx=role_context(conn, settings, capacity=70, reserves=20))
    assert baskets(result) == [] and len(result["proposals"]) == 2
    assert [item["quantity"] for item in result["proposals"]] == [40, 30]
    assert result["basket_coverage"]["assembly_reason_counts"] == {"basket_budget_exceeded": 1}
    assert result["coverage"]["proposal_count"] == 2


def test_budget_excess_adds_automatic_allocation_while_singles_remain_exact(conn, settings):
    sample(conn)
    result = run(conn, ctx=role_context(conn, settings, capacity=70, reserves=20))
    adjusted = baskets(result)
    assert len(adjusted) == 1 and adjusted[0]["quantity_total"] == 50
    assert adjusted[0]["allocation"]["objective"] == "known_pair_gross_trading_profit"
    assert [line["quantity"] for line in adjusted[0]["lines"]] == [30, 20]
    singles = [item for item in result["proposals"] if "circuit" in item]
    assert [item["quantity"] for item in singles] == [40, 30]
    assert result["basket_coverage"]["assembly_reason_counts"] == {}
    assert result["basket_coverage"]["allocation_recovered_count"] == 1
    assert result["basket_coverage"]["allocation_retained_count"] == 1
    assert result["coverage"]["proposal_count"] == 2


@pytest.mark.parametrize("future", [False, True])
@pytest.mark.parametrize(
    ("candidate", "expected"),
    [
        ({"pp_activity": "undermining", "controlling_power": "Edmund Mahon"}, "ineligible"),
        ({"pp_activity": None}, "unknown"),
    ],
)
def test_automatic_allocation_never_bypasses_eligibility(conn, settings, monkeypatch, future, candidate, expected):
    sample(conn)
    ctx = role_context(conn, settings, capacity=70, reserves=20) if future else None
    arguments = (
        {"planning_context": ctx.planning, "source_dataset_id": ctx.source_dataset_id}
        if ctx
        else {
            "selected": selected(
                capacity=70, is_current=True, cargo_qualified=True, free_capacity=50, cargo_count=20, cargo_at=AT
            )
        }
    )

    def reject_unexpected_allocation(*args, **kwargs):
        pytest.fail("An unadmitted rare activity must not reach basket allocation")

    monkeypatch.setattr(rare_circuits, "allocate_two_lot_basket", reject_unexpected_allocation)
    result = rare_ship_plan.load(conn, RULES, now=NOW, system_address=1, candidate=candidate, **arguments)
    assert result["status"] == expected and result["proposals"] == []
    assert "basket_coverage" not in result


@pytest.mark.parametrize("stock", [0, None])
def test_known_zero_and_unknown_omissions_retain_distinct_pair_evidence(conn, stock):
    sample(conn, {"rare_a": 30, "rare_b": 40, "rare_c": stock})
    result = run(conn)
    basket = baskets(result)[0]
    field = "omitted_zero_keys" if stock == 0 else "omitted_unknown_keys"
    assert basket[field] == ("rare_c",)
    assert basket["quantity_total"] == 70
    assert result["coverage"]["proposal_count"] == (2 if stock == 0 else 3)
    assert result["coverage"]["stock_zero_count"] == (1 if stock == 0 else 0)
    assert result["coverage"]["stock_unknown_count"] == (0 if stock == 0 else 1)


def test_zero_stock_is_counted_once_and_missing_buyer_quote_cannot_name_an_omission(conn, monkeypatch):
    sample(conn, {"rare_a": 30, "rare_b": 40, "rare_c": 0})
    station(conn, 12, 1, "Target")
    repo.upsert_market(conn, 12, "Target", "Port 12", False, AT, "synthetic")
    repo.record_market_observations(
        conn, 12, AT, None, "synthetic", [MarketItem(key, 500, 0, 100, 0) for key in ("rare_a", "rare_b")], None
    )
    calls = []
    original = rare_circuits.plan_two_port

    def counted(context, buy, sale, ask, bid, *args, **kwargs):
        calls.append((ask.commodity, sale.market_id))
        return original(context, buy, sale, ask, bid, *args, **kwargs)

    monkeypatch.setattr(rare_circuits, "plan_two_port", counted)
    result = run(conn)
    by_market = {item["base"]["market_id"]: item for item in baskets(result)}
    assert by_market[10]["omitted_zero_keys"] == ("rare_c",)
    assert by_market[12]["omitted_zero_keys"] == ()
    assert result["coverage"]["stock_zero_count"] == 1
    assert len(calls) == len(set(calls)) == 5 and ("rare_c", 12) not in calls


@pytest.mark.parametrize("active", [False, True])
def test_zero_demand_only_omits_when_the_received_rule_is_active(conn, active):
    sample(conn, {"rare_a": 30, "rare_b": 40, "rare_c": 10}, demands={"rare_c": 0})
    rules = replace(RULES, state_prices=replace(RULES.state_prices, demand_limits_sale=active))
    result = run(conn, rules=rules)
    basket = baskets(result)[0]
    assert basket["quantity_total"] == (70 if active else 80)
    assert basket["omitted_zero_keys"] == (("rare_c",) if active else ())
    assert result["coverage"]["proposal_count"] == (2 if active else 3)


def test_future_quote_does_not_become_a_named_zero_omission(conn):
    sample(conn, {"rare_a": 30, "rare_b": 40, "rare_c": 0})
    conn.execute(
        "UPDATE market_observations SET observed_at='2026-09-14T21:00:00Z' WHERE market_id=11 AND commodity='rare_c'"
    )
    result = run(conn)
    assert baskets(result)[0]["omitted_zero_keys"] == ()
    assert result["coverage"]["stock_zero_count"] == 0
    assert "origin_price_unknown" in result["reasons"]


def test_all_six_same_port_lots_enter_basket_before_only_five_are_retained(conn):
    sample(conn, {f"rare_{index}": index + 1 for index in range(6)})
    result = run(conn)
    basket = baskets(result)[0]
    assert basket["quantity_total"] == 21 and len(basket["lines"]) == 6
    assert result["coverage"]["proposal_count"] == 6 and len(result["proposals"]) == 5
    assert result["basket_coverage"]["combined_candidate_count"] == 7


def test_formed_loss_basket_outside_top_five_is_not_an_assembly_refusal(conn):
    stocks = {f"rare_{index}": 1 for index in range(6)}
    sample(conn, stocks, bids={key: 0 for key in stocks})
    result = run(conn)
    assert baskets(result) == [] and len(result["proposals"]) == 5
    coverage = result["basket_coverage"]
    assert coverage["basket_candidate_count"] == coverage["basket_truncated_count"] == 1
    assert coverage["basket_retained_count"] == 0 and coverage["assembly_reason_counts"] == {}


def test_no_multi_key_cohort_adds_no_coverage_or_none_fields(conn):
    sample(conn, {"rare_a": 30})
    result = run(conn)
    assert "basket_coverage" not in result
    assert len(result["proposals"]) == 1 and "basket" not in result["proposals"][0]


def test_unknown_session_cargo_never_borrows_legacy_flat_capacity_for_basket(conn):
    sample(conn)
    result = run(conn, ship=selected(capacity=200, is_current=True, cargo_qualified=False))
    assert baskets(result) == []
    assert {item["commodity"] for item in result["proposals"]} == {"rare_a", "rare_b"}
    assert len(result["proposals"]) == 2
    for item in result["proposals"]:
        circuit = item["circuit"]
        assert item["quantity"] is circuit["quantity"] is None
        assert item["status"] == circuit["status"] == "incomplete"
        for field in ("purchase_credits", "sale_credits", "profit_credits"):
            assert item[field] is circuit["commercial"][field] is None
        assert {"cargo_load_unknown", "quantity_unknown"} <= set(circuit["reasons"])
    assert result["basket_coverage"]["assembly_reason_counts"] == {"basket_budget_unknown": 1}
