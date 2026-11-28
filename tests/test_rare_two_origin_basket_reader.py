# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded two-origin combinations use the existing synthetic market read."""

import json

import pytest

from emerit import rare_circuits, rare_ship_plan
from emerit.journal.market_snapshot import snapshot_ops
from emerit.records import MarketItem
from emerit.storage import repo
from tests.test_rare_ship_plan import AT, CANDIDATE, COLLECTION, NOW, RULES, selected, station


def sample(conn, *, origins=2, keys_per_origin=1, sale_markets=(10,), stock=4):
    repo.set_meta(conn, "fleet:dataset_id", COLLECTION)
    repo.upsert_system(conn, 1, "Target", 0, 0, 0, AT)
    keys = []
    for index in range(origins):
        address, market = index + 2, index + 11
        name = f"Origin {index}"
        repo.upsert_system(conn, address, name, 40 * (index + 1), 0, 0, AT)
        station(conn, market, address, name)
        local = [f"rare_{index}_{item}" for item in range(keys_per_origin)]
        keys.extend(local)
        for at, count in (("2026-09-14T17:00:00Z", 1), (AT, stock)):
            data = {
                "timestamp": at,
                "MarketID": market,
                "StationName": f"Port {market}",
                "StarSystem": name,
                "StationType": "Coriolis",
                "Items": [
                    {"Name": key, "Rare": True, "Stock": count, "BuyPrice": 100, "SellPrice": 0, "Demand": 0}
                    for key in local
                ],
            }
            for operation, arguments in snapshot_ops(json.dumps(data).encode(), data, "synthetic", None):
                operation(conn, *arguments)
    for market in sale_markets:
        station(conn, market, 1, "Target")
        repo.upsert_market(conn, market, "Target", f"Port {market}", False, AT, "synthetic")
        repo.record_market_observations(
            conn, market, AT, None, "synthetic", [MarketItem(key, 500, 0, 100, 0) for key in keys], None
        )


def run(conn, *, checkpoint=None):
    return rare_ship_plan.load(
        conn,
        RULES,
        now=NOW,
        system_address=1,
        candidate=CANDIDATE,
        selected=selected(
            capacity=200, is_current=True, cargo_qualified=True, free_capacity=180, cargo_count=20, cargo_at=AT
        ),
        checkpoint=checkpoint,
    )


def test_one_plus_one_uses_raw_cohorts_and_does_not_add_sql_or_p0(conn, monkeypatch):
    sample(conn)
    trace = []
    conn.set_trace_callback(trace.append)
    result = run(conn)
    first_trace = list(trace)
    trace.clear()
    monkeypatch.setattr(
        rare_circuits, "two_origin_basket", lambda *args, **kwargs: (None, ("tour_context_incoherent",))
    )
    old = run(conn)
    conn.set_trace_callback(None)
    assert first_trace == trace
    assert result["coverage"] == old["coverage"]
    assert [item for item in result["proposals"] if "circuit" in item] == old["proposals"]
    assert "basket_coverage" not in result
    tour = result["proposals"][0]["tour"]
    assert tour["quantity_total"] == 8 and len(tour["orders"]) == 2
    assert result["tour_coverage"] == {
        "scope": "received_local_two_origin_pairs",
        "pair_limit": 32,
        "pair_count": 1,
        "pair_attempt_count": 1,
        "pair_unexamined_count": 0,
        "tour_candidate_count": 1,
        "tour_retained_count": 1,
        "tour_truncated_count": 0,
        "same_port_candidate_count": 0,
        "same_port_retained_count": 0,
        "combined_candidate_count": 3,
        "combined_retained_count": 3,
        "assembly_reason_counts": {},
    }


def test_global_cap_counts_refusals_and_round_robins_bases_before_top_five(conn, monkeypatch):
    sample(conn, origins=9, sale_markets=(10, 100))
    original = rare_circuits.two_origin_basket
    calls = []

    def record(first, second, **kwargs):
        calls.append((first[0].base.market_id, first[0].buy_port.market_id, second[0].buy_port.market_id))
        if len(calls) % 2:
            return None, ("tour_context_incoherent",)
        return original(first, second, **kwargs)

    monkeypatch.setattr(rare_circuits, "two_origin_basket", record)
    result = run(conn)
    coverage = result["tour_coverage"]
    assert len(calls) == coverage["pair_attempt_count"] == 32
    assert [base for base, *_ in calls] == [10, 100] * 16
    assert len(set(calls)) == 32
    assert coverage["pair_count"] == 72 and coverage["pair_unexamined_count"] == 40
    assert coverage["tour_candidate_count"] == 16
    assert coverage["assembly_reason_counts"] == {"tour_context_incoherent": 16}
    assert coverage["tour_retained_count"] + coverage["tour_truncated_count"] == 16
    assert coverage["combined_retained_count"] == 5


def test_global_population_is_shared_by_both_coverage_owners(conn):
    sample(conn, origins=2, keys_per_origin=2)
    result = run(conn)
    basket, tour = result["basket_coverage"], result["tour_coverage"]
    assert result["coverage"]["proposal_count"] == 4
    assert basket["basket_candidate_count"] == tour["same_port_candidate_count"] == 2
    assert basket["combined_candidate_count"] == tour["combined_candidate_count"] == 7
    assert basket["combined_retained_count"] == tour["combined_retained_count"] == 5
    assert tour["tour_candidate_count"] == tour["tour_retained_count"] == 1


def test_absent_pair_has_no_new_group_and_legacy_sort_is_monotone(conn):
    sample(conn, origins=1, keys_per_origin=2)
    result = run(conn)
    assert "tour_coverage" not in result
    assert [set(item) == {"basket"} for item in result["proposals"]] == [True, False, False]


@pytest.mark.parametrize("failure_at", [1, 2, 3, 4])
def test_checkpoint_cancels_without_partial_packet_and_releases_savepoint(conn, failure_at):
    sample(conn)
    calls = 0

    def checkpoint():
        nonlocal calls
        calls += 1
        if calls == failure_at:
            raise RuntimeError("synthetic cancellation")

    with pytest.raises(RuntimeError, match="synthetic cancellation"):
        run(conn, checkpoint=checkpoint)
    import sqlite3

    with pytest.raises(sqlite3.OperationalError, match="no such savepoint"):
        conn.execute("RELEASE SAVEPOINT rare_ship_plan_read")


def test_tour_projection_occurs_only_after_selection(conn, monkeypatch):
    sample(conn, origins=6)
    original = rare_circuits.TwoOriginBasket.packet
    calls = []

    def packet(self):
        calls.append(self)
        return original(self)

    monkeypatch.setattr(rare_circuits.TwoOriginBasket, "packet", packet)
    result = run(conn)
    assert len(calls) == result["tour_coverage"]["tour_retained_count"] == 5
    assert result["tour_coverage"]["tour_candidate_count"] == 15
