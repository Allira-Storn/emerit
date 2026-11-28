"""Synthetic feasibility checks for explicit local ranking scope."""

import math
import sqlite3

import pytest

from emerit import candidates, local_ranking_scope, rank_prose
from emerit.records import MarketItem, PPObservation
from emerit.rules import load_rules
from emerit.storage import repo
from tests.test_candidates import NOW, _ago, _res, _ring, _station, _system


def test_selection_boundaries_unknowns_and_order():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE systems (system_address INTEGER PRIMARY KEY, x REAL, y REAL, z REAL)")
    conn.executemany(
        "INSERT INTO systems VALUES (?, ?, ?, ?)",
        [(1, 3, 4, 0), (2, 5.000001, 0, 0), (3, None, 0, 0), (4, 0, 0, 0)],
    )
    universe = {4: "inside", 2: "outside", 1: "edge", 3: "unknown", 5: "missing"}
    got = local_ranking_scope.select(conn, universe, local_ranking_scope.Scope((0, 0, 0), 5), max_systems=5)
    assert list(got.systems) == [4, 1]
    assert (got.outside, got.unknown_position) == (1, 2)
    with pytest.raises(ValueError):
        local_ranking_scope.select(conn, universe, local_ranking_scope.Scope((math.nan, 0, 0), 5), max_systems=5)
    with pytest.raises(ValueError):
        local_ranking_scope.select(conn, universe, local_ranking_scope.Scope((0, 0, 0), 5), max_systems=4)
    conn.close()


def test_selection_spans_more_than_one_sql_batch():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE systems (system_address INTEGER PRIMARY KEY, x REAL, y REAL, z REAL)")
    conn.executemany("INSERT INTO systems VALUES (?, ?, 0, 0)", [(address, address) for address in range(1, 802)])
    universe = {address: str(address) for address in range(801, 0, -1)}
    got = local_ranking_scope.select(conn, universe, local_ranking_scope.Scope((0, 0, 0), 400), max_systems=801)
    assert list(got.systems) == list(range(400, 0, -1))
    assert (got.outside, got.unknown_position) == (401, 0)
    conn.close()


def test_local_native_rows_match_global_with_supports_outside(conn, settings):
    repo.upsert_system(conn, 9000, "Kamadhenu", 0.0, 0.0, 0.0, _ago(1))
    for address in range(1, 11):
        name = f"Synthetic {address}"
        support = address in (7, 8)
        _system(
            conn,
            address,
            name,
            settings.power if support else None,
            "Fortified" if support else "Unoccupied",
            x=address - 1,
        )
        if not support:
            repo.record_pp_observation(
                conn,
                PPObservation(
                    address,
                    name,
                    _ago(0.5),
                    None,
                    "eddn",
                    "FSDJump",
                    None,
                    "Unoccupied",
                    [settings.power],
                    0.5,
                    10,
                    20,
                    None,
                    1,
                ),
                60,
            )
        _res(conn, address, "res_high", "eddn", 1)
        _ring(conn, address, name, 1, name + " 1", [(name + " 1 A Ring", "eRingClass_Icy")])
        repo.upsert_ring_signals(conn, address, name, 1, name + " 1 A Ring", {"bromellite": 2}, _ago(1), "eddn")
        if not support:
            _station(conn, 100 + address, address, "Synthetic Port", "L")
            repo.record_market_observations(
                conn, 100 + address, _ago(1), None, "eddn", [MarketItem("bromellite", 40000, 0, 3000, 0)], None
            )
    rules = load_rules()
    projection = rank_prose.canonical("fr")
    full = candidates.generate_messages(conn, settings, rules, now=NOW)
    selections = []
    local = candidates.generate_messages(
        conn,
        settings,
        rules,
        now=NOW,
        _local_scope=local_ranking_scope.Scope((0, 0, 0), 5),
        _local_selection=selections.append,
    )

    def encoded(item):
        row = candidates.materialize_candidate(item, projection, display_facts=True).as_row()
        return repo.encoded_candidate_bytes(repo.encode_candidate_values(1, row))

    expected = {item.system_address: encoded(item) for item in full if item.system_address <= 6}
    assert {item.system_address: encoded(item) for item in local} == expected
    assert [item.system_address for item in local] == [item.system_address for item in full if item.system_address <= 6]
    assert len(selections) == 1
    assert (len(selections[0].systems), selections[0].outside, selections[0].unknown_position) == (6, 4, 0)


def test_local_scope_refuses_missing_observer_or_changed_center(conn, settings):
    repo.upsert_system(conn, 9000, "Kamadhenu", 0.0, 0.0, 0.0, _ago(1))
    rules = load_rules()
    with pytest.raises(ValueError, match="observer"):
        candidates.generate_messages(
            conn, settings, rules, now=NOW, _local_scope=local_ranking_scope.Scope((0, 0, 0), 5)
        )
    with pytest.raises(ValueError, match="center"):
        candidates.generate_messages(
            conn,
            settings,
            rules,
            now=NOW,
            _local_scope=local_ranking_scope.Scope((1, 0, 0), 5),
            _local_selection=lambda _: None,
        )


def test_incremental_finish_checks_cancellation_between_bounded_batches(settings):
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    calls = []

    def cancel():
        calls.append(1)
        if len(calls) == 4:
            raise RuntimeError("synthetic cancellation")

    with candidates.incremental_ranking(rank_prose.canonical("fr"), settings=settings) as collector:
        for address in range(1, 41):
            collector.add(candidates.Candidate(address, f"Synthetic {address}"))
        with pytest.raises(RuntimeError, match="synthetic cancellation"):
            collector.finish(pace=cancel)
    assert len(calls) == 4
