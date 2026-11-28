# SPDX-License-Identifier: GPL-3.0-or-later
"""Buyer relevance is bounded and never turns incomplete data into absence."""

from __future__ import annotations

import sqlite3
import time
import tracemalloc
from dataclasses import replace

import pytest

from emerit import rare_ship_plan
from emerit.market_facts import MarketRarityEvidence, MarketRarityReader, RarityBudget
from emerit.rare_eddn_watch import DependencyRecorder, Registry, Scope
from emerit.rare_plan_hint import OriginHint
from tests.test_rare_history_route_reader import read as read_history
from tests.test_rare_history_route_reader import seed as history_seed
from tests.test_rare_nearby_plan_domain_20261104 import (
    _hint,
    _hint_only_origin,
    _mask_with_recent_captures,
    _old_origin,
)
from tests.test_rare_origin_window_20261104 import _snapshot
from tests.test_rare_role_reader import context as received_role_context
from tests.test_rare_ship_plan import AT, CANDIDATE, NOW, RULES, fixture, run, selected, station


@pytest.fixture
def index_conn():
    """Minimal synthetic schema; no application paths or journals."""
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE stations (market_id INTEGER PRIMARY KEY,system_address INTEGER,is_carrier INTEGER,is_stronghold_carrier INTEGER DEFAULT 0)"
    )
    conn.execute("CREATE TABLE markets(market_id INTEGER PRIMARY KEY,is_carrier INTEGER)")
    conn.execute("CREATE TABLE market_observations (market_id INTEGER,commodity TEXT,is_latest INTEGER)")
    conn.execute("CREATE INDEX ix_market_observations_latest ON market_observations(market_id,commodity,is_latest)")
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("INSERT INTO stations(market_id,system_address,is_carrier) VALUES (10,1,0)")
    yield conn
    conn.close()


def _add(conn, values, *, market=10):
    conn.executemany(
        "INSERT INTO market_observations(market_id,commodity,is_latest) VALUES (?,?,?)",
        ((market, symbol, latest) for symbol, latest in values),
    )


def test_frontier_replaces_only_unmatched_slots_and_keeps_previous_order():
    values = [f"s{i:02}" for i in range(20)]
    assert rare_ship_plan._buyer_relevant_frontier(values, {"s01", "s18"}) == values[:15] + ["s18"]
    assert rare_ship_plan._buyer_relevant_frontier(values, {"s01"}) == values[:16]
    assert rare_ship_plan._buyer_relevant_frontier(values, set(values)) == values[:16]


@pytest.mark.parametrize("count,complete", [(256, True), (257, False)])
def test_discovered_key_limit_falls_back_before_any_sql(index_conn, count, complete):
    symbols = {f"symbol{i:04}" for i in range(count)}
    _add(index_conn, [("symbol0000", 1)])
    sql = []
    index_conn.set_trace_callback(sql.append)
    try:
        result = rare_ship_plan._buyer_relevant_symbols(index_conn, 1, symbols, None)
    finally:
        index_conn.set_trace_callback(None)
    assert result == ({"symbol0000"} if complete else None)
    if not complete:
        assert not sql


@pytest.mark.parametrize("symbol", ["x\x00y", "x" * 257, b"not-text", "\ud800", ""])
def test_invalid_discovered_key_refuses_prefilter_before_sql(index_conn, symbol):
    sql = []
    index_conn.set_trace_callback(sql.append)
    try:
        assert rare_ship_plan._buyer_relevant_symbols(index_conn, 1, {symbol, "known"}, None) is None
    finally:
        index_conn.set_trace_callback(None)
    assert not sql


def test_unicode_256_and_nonlatest_are_handled_without_inventing_a_buyer(index_conn):
    symbol = "🚀" * 256
    _add(index_conn, [(symbol, 1), ("historical", 0)])
    assert rare_ship_plan._buyer_relevant_symbols(index_conn, 1, {symbol, "historical"}, None) == {symbol}


def test_exact_probe_ignores_unrelated_oversized_row_without_changing_sqlite_limit(index_conn):
    _add(index_conn, [("x" * (2 * 1024 * 1024), 1), ("known", 1)])
    index_conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 2048)
    assert rare_ship_plan._buyer_relevant_symbols(index_conn, 1, {"known"}, None) == {"known"}
    assert index_conn.getlimit(sqlite3.SQLITE_LIMIT_LENGTH) == 2048


def test_strict_preexisting_sqlite_limit_remains_unchanged(index_conn):
    _add(index_conn, [("known", 1)])
    prior = index_conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1)
    strict = index_conn.getlimit(sqlite3.SQLITE_LIMIT_LENGTH)
    try:
        assert rare_ship_plan._buyer_relevant_symbols(index_conn, 1, {"known"}, None) == {"known"}
        assert strict < prior and index_conn.getlimit(sqlite3.SQLITE_LIMIT_LENGTH) == strict
    finally:
        index_conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, prior)


def test_checkpoint_never_observes_lowered_limit_and_cancellation_restores_it(index_conn):
    _add(index_conn, [("known", 1)])
    prior = index_conn.getlimit(sqlite3.SQLITE_LIMIT_LENGTH)
    calls = 0

    class Cancelled(Exception):
        pass

    def checkpoint():
        nonlocal calls
        calls += 1
        assert index_conn.getlimit(sqlite3.SQLITE_LIMIT_LENGTH) == prior
        if calls == 3:
            raise Cancelled

    with pytest.raises(Cancelled):
        rare_ship_plan._buyer_relevant_symbols(index_conn, 1, {"known"}, checkpoint)
    assert index_conn.getlimit(sqlite3.SQLITE_LIMIT_LENGTH) == prior


def test_existing_sqlite_progress_handler_remains_installed_and_sees_the_original_limit(index_conn):
    _add(index_conn, [("known", 1)])
    prior = index_conn.getlimit(sqlite3.SQLITE_LIMIT_LENGTH)
    observed_limits = []

    def progress():
        observed_limits.append(index_conn.getlimit(sqlite3.SQLITE_LIMIT_LENGTH))
        return 0

    index_conn.set_progress_handler(progress, 1)
    try:
        assert rare_ship_plan._buyer_relevant_symbols(index_conn, 1, {"known"}, None) == {"known"}
        before = len(observed_limits)
        index_conn.execute("SELECT 1").fetchone()
        assert len(observed_limits) > before
    finally:
        index_conn.set_progress_handler(None, 0)
    assert observed_limits and all(limit == prior for limit in observed_limits)


def test_sqlite_progress_cancellation_propagates_and_handler_remains_the_callers(index_conn):
    _add(index_conn, [("known", 1)])
    called = 0

    def stop():
        nonlocal called
        called += 1
        return 1

    index_conn.set_progress_handler(stop, 1)
    try:
        with pytest.raises(sqlite3.OperationalError, match="interrupted"):
            rare_ship_plan._buyer_relevant_symbols(index_conn, 1, {"known"}, None)
        assert called > 0
    finally:
        index_conn.set_progress_handler(None, 0)
    assert index_conn.execute("SELECT 1").fetchone() == (1,)


def test_nonlatest_and_nonmatching_values_follow_the_exact_sql_predicate(index_conn):
    _add(index_conn, [("old", 0), ("bad", 2), ("latest", 1), ("odd", "invalid")])
    found = rare_ship_plan._buyer_relevant_symbols(index_conn, 1, {"old", "bad", "latest", "odd"}, None)
    assert found == {"latest"}


def test_saturated_exact_matrix_stays_within_4096_lookups(index_conn):
    index_conn.executemany(
        "INSERT INTO stations(market_id,system_address,is_carrier) VALUES (?,?,0)",
        ((market, 1) for market in range(11, 26)),
    )
    _add(index_conn, [("rare000", 1)])
    symbols = {f"rare{i:03}" for i in range(256)}
    lookups = []
    index_conn.set_trace_callback(lambda sql: lookups.append(sql) if sql.startswith("SELECT 1 FROM") else None)
    try:
        assert rare_ship_plan._buyer_relevant_symbols(index_conn, 1, symbols, None) == {"rare000"}
    finally:
        index_conn.set_trace_callback(None)
    assert len(lookups) == 16 * 256


def test_sqlite_toobig_after_a_match_discards_the_whole_prefilter():
    class Limited(sqlite3.Connection):
        probes = 0

        def execute(self, sql, parameters=()):
            if sql.startswith("SELECT 1 FROM market_observations"):
                self.probes += 1
                if self.probes == 2:
                    error = sqlite3.DataError("synthetic size limit")
                    error.sqlite_errorcode = sqlite3.SQLITE_TOOBIG
                    raise error
            return super().execute(sql, parameters)

    connection = sqlite3.connect(":memory:", factory=Limited)
    try:
        connection.execute(
            "CREATE TABLE stations (market_id INTEGER PRIMARY KEY,system_address INTEGER,is_carrier INTEGER,is_stronghold_carrier INTEGER DEFAULT 0)"
        )
        connection.execute("CREATE TABLE markets(market_id INTEGER PRIMARY KEY,is_carrier INTEGER)")
        connection.execute("CREATE TABLE market_observations (market_id INTEGER,commodity TEXT,is_latest INTEGER)")
        connection.execute(
            "CREATE INDEX ix_market_observations_latest ON market_observations(market_id,commodity,is_latest)"
        )
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("INSERT INTO stations(market_id,system_address,is_carrier) VALUES (10,1,0)")
        _add(connection, [("aa", 1)])
        assert rare_ship_plan._buyer_relevant_symbols(connection, 1, {"aa", "bb"}, None) is None
        assert connection.probes == 2
    finally:
        connection.close()


def test_first_sixteen_fixed_ports_are_retained_after_excluding_carriers(index_conn):
    index_conn.execute("UPDATE stations SET is_carrier=1 WHERE market_id=10")
    index_conn.executemany(
        "INSERT INTO stations(market_id,system_address,is_carrier) VALUES (?,?,0)",
        ((market, 1) for market in range(11, 27)),
    )
    _add(index_conn, [("carrier", 1)], market=10)
    _add(index_conn, [("early", 1)], market=25)
    _add(index_conn, [("sentinel", 1)], market=26)
    assert rare_ship_plan._buyer_relevant_symbols(index_conn, 1, {"carrier", "early", "sentinel"}, None) == {
        "early",
        "sentinel",
    }


def test_too_many_discovered_keys_retains_exact_previous_discovery_menu(conn):
    fixture(conn)
    _snapshot(conn, 22, AT, entries=[{"Name": f"aa{i:03}", "Rare": True} for i in range(256)], nonce=1)
    baseline_reasons = []
    expected, expected_usage, expected_refused = rare_ship_plan._discover_origins(
        conn, NOW.isoformat(), baseline_reasons
    )
    reasons = []
    actual, usage, refused = rare_ship_plan._discover_origins(conn, NOW.isoformat(), reasons, target_system_address=1)
    assert actual == expected and usage == expected_usage and refused == expected_refused
    assert reasons == [*baseline_reasons, "buyer_prefilter_incomplete"]


def test_too_many_discovered_keys_are_partial_in_the_full_plan(conn):
    fixture(conn)
    _snapshot(conn, 22, AT, entries=[{"Name": f"aa{i:03}", "Rare": True} for i in range(256)], nonce=7)
    result = run(conn)
    assert "buyer_prefilter_incomplete" in result["reasons"]
    assert "commodity_limit" in result["reasons"]
    assert result["coverage"]["complete"] is False


def test_unencodable_discovered_key_is_refused_without_hiding_a_valid_offer(conn):
    fixture(conn)
    entries = [{"Name": "\ud800", "Rare": True}] + [{"Name": f"🚀{i:02}", "Rare": True} for i in range(16)]
    _snapshot(conn, 22, AT, entries=entries, nonce=8)
    result = run(conn)
    assert any(item["commodity"] == "syntheticrare" for item in result["proposals"])
    assert "buyer_prefilter_incomplete" in result["reasons"]
    assert "commodity_encoding_invalid" in result["reasons"]
    assert result["coverage"]["complete"] is False


def test_unencodable_historical_key_is_retained_but_its_quotes_are_unknown(conn):
    fixture(conn)
    result = read_history(conn, seed=history_seed(keys=("\ud800",)))
    assert len(result["lines"]) == 1 and result["lines"][0]["commodity"] == "\ud800"
    assert result["lines"][0]["purchase_quote"] is None and result["lines"][0]["sale_quote"] is None
    assert "commodity_encoding_invalid" in result["lines"][0]["reasons"]
    assert result["coverage"]["complete"] is False


@pytest.mark.parametrize("symbol", ["x" * 257, "rare\x00symbol"])
def test_other_long_or_nul_symbols_remain_queryable_if_observed(conn, symbol):
    fixture(conn)
    conn.execute(
        "INSERT INTO market_observations(market_id,commodity,observed_at,last_confirmed_at,source,is_latest,change_kind) "
        "VALUES (10,?,?,?,'synthetic',1,'synthetic')",
        (symbol, AT, AT),
    )
    reasons = []
    result = rare_ship_plan._quote(conn, 10, symbol, reasons)
    assert result is not None and result["commodity"] == symbol
    assert reasons == []


def test_unknown_buyer_price_survives_relevance_screen(conn):
    fixture(conn, bid=None)
    _snapshot(conn, 22, AT, entries=[{"Name": f"aa{i:02}", "Rare": True} for i in range(16)], nonce=2)
    proposal = run(conn)["proposals"][0]
    assert proposal["commodity"] == "syntheticrare"
    assert proposal["bid"] is None and proposal["profit_credits"] is None


def test_buyer_explicit_nonrare_discloses_the_conflicting_observation_on_the_circuit(conn):
    fixture(conn)
    _snapshot(conn, 22, AT, entries=[{"Name": f"aa{i:02}", "Rare": True} for i in range(16)], nonce=3)
    _snapshot(conn, 10, AT, entries=[{"Name": "syntheticrare", "Rare": False}], nonce=4)
    result = run(conn)
    assert "rarity_sources_disagree" in result["proposals"][0]["reasons"]
    assert result["proposals"][0]["profit_credits"] == 8000


def test_conflicting_buyer_observation_keeps_the_priced_circuit_conditional(conn):
    fixture(conn)
    _snapshot(conn, 22, AT, entries=[{"Name": f"aa{i:02}", "Rare": True} for i in range(16)], nonce=9)
    _snapshot(conn, 10, AT, entries=[{"Name": "syntheticrare", "Rare": True}], nonce=10)
    _snapshot(conn, 10, AT, entries=[{"Name": "syntheticrare", "Rare": False}], nonce=11)
    result = run(conn)
    assert "rarity_sources_disagree" in result["proposals"][0]["reasons"]
    assert result["proposals"][0]["status"] == "conditional"


def test_invalid_buyer_proof_retains_inherited_unknown_policy_after_frontier_changes(conn, monkeypatch):
    fixture(conn)
    _snapshot(conn, 22, AT, entries=[{"Name": f"aa{i:02}", "Rare": True} for i in range(16)], nonce=12)
    _snapshot(conn, 10, AT, entries=[{"Name": "syntheticrare", "Rare": "invalid"}], nonce=13)
    observed = []

    class ObservedReader(MarketRarityReader):
        def resolve_many(self, facts, *, budget):
            result = super().resolve_many(facts, budget=budget)
            observed.append(result)
            return result

    monkeypatch.setattr(rare_ship_plan, "MarketRarityReader", ObservedReader)
    result = run(conn)
    buyer = next(fact for fact in observed[1] if fact.market_id == 10)
    assert buyer.rarity.status == "invalid" and buyer.rarity.value is None
    assert any(item["commodity"] == "syntheticrare" for item in result["proposals"])
    assert "buyer_rarity_budget_exhausted" not in result["reasons"]


def test_exhausted_buyer_proof_keeps_the_proposal_and_identifies_partial_coverage(conn, monkeypatch):
    fixture(conn)
    _snapshot(conn, 22, AT, entries=[{"Name": f"aa{i:02}", "Rare": True} for i in range(16)], nonce=14)
    observed = []

    class ExhaustedBuyerReader(MarketRarityReader):
        def resolve_many(self, facts, *, budget):
            result = super().resolve_many(facts, budget=budget)
            observed.append(result)
            if len(observed) == 2:
                return tuple(
                    replace(fact, rarity=MarketRarityEvidence(market_id=10, status="budget_exhausted"))
                    if fact.market_id == 10
                    else fact
                    for fact in result
                )
            return result

    monkeypatch.setattr(rare_ship_plan, "MarketRarityReader", ExhaustedBuyerReader)
    result = run(conn)
    assert result["proposals"][0]["profit_credits"] == 8000 and result["coverage"]["complete"] is False
    assert "buyer_rarity_budget_exhausted" in result["reasons"]


def test_scarce_main_proof_budget_keeps_buyer_priority_after_frontier_changes(conn, monkeypatch):
    fixture(conn)
    _snapshot(conn, 22, AT, entries=[{"Name": f"aa{i:02}", "Rare": True} for i in range(16)], nonce=15)
    _snapshot(conn, 10, AT, entries=[{"Name": "syntheticrare", "Rare": False}], nonce=16)
    observed = []

    class ObservedReader(MarketRarityReader):
        def resolve_many(self, facts, *, budget):
            result = super().resolve_many(facts, budget=budget)
            observed.append(result)
            return result

    budgets = []

    def budget():
        budgets.append(True)
        return RarityBudget(payloads=1) if len(budgets) == 2 else RarityBudget()

    monkeypatch.setattr(rare_ship_plan, "MarketRarityReader", ObservedReader)
    monkeypatch.setattr(rare_ship_plan, "RarityBudget", budget)
    result = run(conn)
    by_market = {fact.market_id: fact for fact in observed[1]}
    assert by_market[10].event_id > by_market[11].event_id
    assert by_market[10].rarity.status == "explicit" and by_market[10].rarity.value is False
    assert by_market[11].rarity.status == "budget_exhausted"
    assert result["proposals"] == [] and result["coverage"]["complete"] is False


def test_latest_duplicates_remain_candidates_but_the_quote_owner_refuses_the_conflict(conn):
    fixture(conn)
    _snapshot(conn, 22, AT, entries=[{"Name": f"aa{i:02}", "Rare": True} for i in range(16)], nonce=5)
    columns = [row[1] for row in conn.execute("PRAGMA table_info(market_observations)") if row[1] != "obs_id"]
    names = ",".join(columns)
    conn.execute(
        f"INSERT INTO market_observations({names}) SELECT {names} FROM market_observations "
        "WHERE market_id=10 AND commodity='syntheticrare' AND is_latest=1"
    )
    result = run(conn)
    assert result["proposals"] == []
    assert "latest_quote_conflict" in result["reasons"]


def test_file_backed_owner_survives_more_than_512_old_quotes_and_uses_exact_index(conn):
    fixture(conn)
    _snapshot(conn, 22, AT, entries=[{"Name": f"aa{i:02}", "Rare": True} for i in range(16)], nonce=6)
    conn.executemany(
        "INSERT INTO market_observations(market_id,commodity,observed_at,last_confirmed_at,source,is_latest,change_kind) "
        "VALUES (10,'aa00',?,?,'synthetic',0,'synthetic')",
        ((AT, AT) for _ in range(700)),
    )
    plan = [
        row[3]
        for row in conn.execute(
            "EXPLAIN QUERY PLAN SELECT 1 FROM market_observations INDEXED BY ix_market_observations_latest "
            "WHERE market_id=? AND commodity=? AND is_latest=1 LIMIT 2",
            (10, "syntheticrare"),
        )
    ]
    assert any("ix_market_observations_latest" in row and "is_latest=?" in row for row in plan)
    assert not any("TEMP B-TREE" in row.upper() for row in plan)
    result = run(conn)
    assert any(item["commodity"] == "syntheticrare" for item in result["proposals"])
    assert "buyer_prefilter_incomplete" not in result["reasons"]


def test_file_backed_4096_exact_probes_report_a_bounded_workload(conn):
    assert not conn.in_transaction
    conn.execute("BEGIN IMMEDIATE")
    for market in range(10, 26):
        station(conn, market, 1, "Target")
    symbols = {f"synthetic{i:03}" for i in range(256)}
    conn.executemany(
        "INSERT INTO market_observations(market_id,commodity,observed_at,last_confirmed_at,source,is_latest,change_kind) "
        "VALUES (?,?,?,?,'synthetic',1,'synthetic')",
        ((market, symbol, AT, AT) for market in range(10, 26) for symbol in symbols),
    )
    conn.commit()
    filename = conn.execute("PRAGMA database_list").fetchone()[2]
    assert filename
    reopened = sqlite3.connect(filename)
    reopened.execute("PRAGMA query_only=ON")
    lookups = 0

    def trace(sql):
        nonlocal lookups
        if sql.startswith("SELECT 1 FROM market_observations"):
            lookups += 1

    reopened.set_trace_callback(trace)
    tracemalloc.start()
    started = time.perf_counter()
    try:
        result = rare_ship_plan._buyer_relevant_symbols(reopened, 1, symbols, None)
        elapsed_ms = (time.perf_counter() - started) * 1000
        _current, peak_python = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
        reopened.set_trace_callback(None)
        reopened.close()
    assert result == symbols and lookups == 16 * 256
    print(f"synthetic_file_reopened_4096_lookups_ms={elapsed_ms:.3f} python_peak_bytes={peak_python}")


def test_recorder_receives_target_raw_origin_coordinate_and_seventeenth_station(conn):
    fixture(conn)
    for market in range(100, 116):
        station(conn, market, 1, "Target")
    recorder = DependencyRecorder()
    result = rare_ship_plan.load(
        conn,
        RULES,
        now=NOW,
        system_address=1,
        selected=selected(),
        candidate=CANDIDATE,
        dependency_recorder=recorder,
    )
    received = recorder.freeze()
    assert result["proposals"] and received.complete
    assert received.target_system == 1 and {1, 2} <= received.systems
    assert {10, 11, *range(100, 116)} <= received.markets


def test_recorder_remains_private_and_does_not_change_the_plan(conn):
    fixture(conn)
    baseline = run(conn)
    recorder = DependencyRecorder()
    result = rare_ship_plan.load(
        conn,
        RULES,
        now=NOW,
        system_address=1,
        selected=selected(),
        candidate=CANDIDATE,
        dependency_recorder=recorder,
    )
    assert result == baseline and recorder.freeze().complete
    assert "dependency_recorder" not in result and "dependencies" not in result


@pytest.mark.parametrize(
    "selection,candidate,reason",
    [
        (selected(status="pending"), CANDIDATE, "selected_equipment_unavailable"),
        (selected(capacity=0), CANDIDATE, "no_cargo_capacity"),
        (
            selected(),
            {"pp_activity": "undermining", "controlling_power": "Arissa Lavigny-Duval"},
            "rare_activity_ineligible",
        ),
        (selected(), {}, "rare_activity_eligibility_unknown"),
    ],
)
def test_market_independent_early_return_watches_target_but_not_unrelated_market(conn, selection, candidate, reason):
    fixture(conn)
    sql = []
    conn.set_trace_callback(sql.append)
    try:
        recorder = DependencyRecorder()
        before = rare_ship_plan.load(
            conn,
            RULES,
            now=NOW,
            system_address=1,
            selected=selection,
            candidate=candidate,
            dependency_recorder=recorder,
        )
    finally:
        conn.set_trace_callback(None)
    received = recorder.freeze()
    assert reason in before["reasons"] and sql == []
    assert received.complete and received.target_system == 1
    assert received.systems == frozenset({1}) and not received.markets
    conn.execute("UPDATE market_observations SET sell_price=999 WHERE market_id=10")
    next_recorder = DependencyRecorder()
    after = rare_ship_plan.load(
        conn,
        RULES,
        now=NOW,
        system_address=1,
        selected=selection,
        candidate=candidate,
        dependency_recorder=next_recorder,
    )
    assert before == after and next_recorder.freeze().complete
    watch = Registry()
    watch.register(received)
    _ticket, market_promoted, _overflow = watch.reserve(Scope.receive(markets=(10,)))
    _ticket, target_promoted, _overflow = watch.reserve(Scope.receive(systems=(1,)))
    assert not market_promoted and target_promoted
    if reason in {"rare_activity_ineligible", "rare_activity_eligibility_unknown"}:
        changed = rare_ship_plan.load(conn, RULES, now=NOW, system_address=1, selected=selection, candidate=CANDIDATE)
        assert changed["status"] == "conditional"


def test_invalid_future_budget_early_result_is_independent_of_market_rows(conn, settings):
    fixture(conn)
    role = received_role_context(conn, settings, capacity=200, reserves=201)
    recorder = DependencyRecorder()
    sql = []
    conn.set_trace_callback(sql.append)
    try:
        before = rare_ship_plan.load(
            conn,
            RULES,
            now=NOW,
            system_address=1,
            candidate=CANDIDATE,
            planning_context=role.planning,
            source_dataset_id=role.source_dataset_id,
            dependency_recorder=recorder,
        )
    finally:
        conn.set_trace_callback(None)
    assert before["reasons"] == ["future_budget_invalid"] and sql == []
    assert recorder.freeze().complete and recorder.freeze().systems == frozenset({1})
    watch = Registry()
    watch.register(recorder.freeze())
    _ticket, target_promoted, _overflow = watch.reserve(Scope.receive(systems=(1,)))
    assert target_promoted
    conn.execute("UPDATE market_observations SET sell_price=999 WHERE market_id=10")
    after = rare_ship_plan.load(
        conn,
        RULES,
        now=NOW,
        system_address=1,
        candidate=CANDIDATE,
        planning_context=role.planning,
        source_dataset_id=role.source_dataset_id,
    )
    assert before == after


def test_invalid_early_target_cannot_create_complete_scope(conn):
    recorder = DependencyRecorder()
    rare_ship_plan.load(
        conn,
        RULES,
        now=NOW,
        system_address=0,
        selected=selected(status="pending"),
        candidate=CANDIDATE,
        dependency_recorder=recorder,
    )
    assert not recorder.freeze().complete


def test_dataset_changed_return_is_not_sealed_without_independent_proof(conn):
    fixture(conn)
    recorder = DependencyRecorder()
    result = rare_ship_plan.load(
        conn,
        RULES,
        now=NOW,
        system_address=1,
        selected=selected(selection_key=("different", "owner", 0, "save")),
        candidate=CANDIDATE,
        dependency_recorder=recorder,
    )
    assert result["reasons"] == ["selected_dataset_changed"]
    assert not recorder.freeze().complete


def test_recorder_missing_origin_system_stays_global(conn):
    fixture(conn)
    conn.execute("UPDATE stations SET system_address=NULL WHERE market_id=11")
    recorder = DependencyRecorder()
    rare_ship_plan.load(
        conn, RULES, now=NOW, system_address=1, selected=selected(), candidate=CANDIDATE, dependency_recorder=recorder
    )
    received = recorder.freeze()
    assert received.target_system == 1 and 11 in received.markets and not received.complete


def test_recorder_watches_sixty_four_raw_discovery_markets_before_symbol_caps(conn):
    fixture(conn)
    for index in range(65):
        _snapshot(conn, 100 + index, AT, entries=[{"Name": "ordinary", "Rare": False}], nonce=index)
    recorder = DependencyRecorder()
    result = rare_ship_plan.load(
        conn, RULES, now=NOW, system_address=1, selected=selected(), candidate=CANDIDATE, dependency_recorder=recorder
    )
    received = recorder.freeze()
    assert "snapshot_market_limit" in result["reasons"]
    assert received.complete and set(range(101, 165)) <= received.markets
    assert 100 not in received.markets


def test_recorder_unknown_discovery_market_identity_stays_global(conn):
    fixture(conn)
    conn.execute(
        "INSERT INTO market_snapshots(market_id,captured_at,sha256,item_count,payload_zlib,trigger,ingested_at) "
        "VALUES ('invalid',?,'synthetic-invalid-market',0,?,'synthetic',?)",
        (AT, b"synthetic", AT),
    )
    recorder = DependencyRecorder()
    result = rare_ship_plan.load(
        conn, RULES, now=NOW, system_address=1, selected=selected(), candidate=CANDIDATE, dependency_recorder=recorder
    )
    assert "snapshot_market_identity_invalid" in result["reasons"]
    assert not recorder.freeze().complete


def test_recorder_incomplete_buyer_prefilter_stays_global(conn):
    fixture(conn)
    _snapshot(conn, 22, AT, entries=[{"Name": f"aa{i:03}", "Rare": True} for i in range(256)], nonce=17)
    recorder = DependencyRecorder()
    result = rare_ship_plan.load(
        conn,
        RULES,
        now=NOW,
        system_address=1,
        selected=selected(),
        candidate=CANDIDATE,
        dependency_recorder=recorder,
    )
    assert "buyer_prefilter_incomplete" in result["reasons"]
    assert not recorder.freeze().complete


def test_recorder_invalid_nearby_identity_stays_global(conn):
    fixture(conn)
    recorder = DependencyRecorder()
    result = rare_ship_plan.load(
        conn,
        RULES,
        now=NOW,
        system_address=1,
        selected=selected(),
        candidate=CANDIDATE,
        nearby_hint=_hint(OriginHint(True, "syntheticrare", 3)),
        dependency_recorder=recorder,
    )
    assert result["nearby_extension"]["reason"] == "invalid_candidate"
    assert not recorder.freeze().complete


def test_recorder_captures_nearby_candidate_outside_discovery_window(conn):
    fixture(conn)
    _old_origin(conn)
    _mask_with_recent_captures(conn)
    recorder = DependencyRecorder()
    result = rare_ship_plan.load(
        conn,
        RULES,
        now=NOW,
        system_address=1,
        selected=selected(),
        candidate=CANDIDATE,
        nearby_hint=_hint(OriginHint(12, "syntheticrare", 3)),
        dependency_recorder=recorder,
    )
    received = recorder.freeze()
    assert result["nearby_extension"]["reason"] == "no_new_candidate"
    assert any(item["origin_market_id"] == 12 for item in result["proposals"])
    assert received.complete and 12 in received.markets and 3 in received.systems


def test_recorder_nearby_conflicting_system_identity_stays_global(conn):
    fixture(conn)
    _hint_only_origin(conn)
    _mask_with_recent_captures(conn)
    recorder = DependencyRecorder()
    result = rare_ship_plan.load(
        conn,
        RULES,
        now=NOW,
        system_address=1,
        selected=selected(),
        candidate=CANDIDATE,
        nearby_hint=_hint(OriginHint(12, "hintrare", 4)),
        dependency_recorder=recorder,
    )
    received = recorder.freeze()
    assert result["nearby_extension"]["reason"] == "origin_identity_unavailable"
    assert {3, 4} <= received.systems and 12 in received.markets
    assert not received.complete


def test_recorder_owner_exception_is_never_sealed(conn, monkeypatch):
    fixture(conn)
    recorder = DependencyRecorder()

    def fail(*args, **kwargs):
        raise RuntimeError("synthetic owner failure")

    monkeypatch.setattr(rare_ship_plan, "_read_quotes", fail)
    with pytest.raises(RuntimeError, match="synthetic owner failure"):
        rare_ship_plan.load(
            conn,
            RULES,
            now=NOW,
            system_address=1,
            selected=selected(),
            candidate=CANDIDATE,
            dependency_recorder=recorder,
        )
    assert not recorder.freeze().complete


def test_recorder_handled_sql_failure_is_never_sealed(conn, monkeypatch):
    fixture(conn)
    recorder = DependencyRecorder()

    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("synthetic read failure")

    monkeypatch.setattr(rare_ship_plan, "_read_quotes", fail)
    result = rare_ship_plan.load(
        conn,
        RULES,
        now=NOW,
        system_address=1,
        selected=selected(),
        candidate=CANDIDATE,
        dependency_recorder=recorder,
    )
    assert result["reasons"] == ["local_market_read_unavailable"]
    assert not recorder.freeze().complete


@pytest.mark.parametrize("also_seen_by_buyer", [False, True])
def test_history_recorder_seals_the_exact_price_ports_once_each_good_is_identified(conn, also_seen_by_buyer):
    fixture(conn)
    if also_seen_by_buyer:
        _snapshot(conn, 10, AT, entries=[{"Name": "syntheticrare", "Rare": True}], nonce=28)
    baseline = read_history(conn)
    recorder = DependencyRecorder()
    recorder.target_system(1)
    result = read_history(conn, dependency_recorder=recorder)
    received = recorder.freeze()
    assert result == baseline and received.complete
    assert received.target_system == 1 and {1, 2} <= received.systems and {10, 11} <= received.markets
    assert "dependencies" not in result and "dependency_recorder" not in result


@pytest.mark.parametrize("case", ["early", "dataset", "missing_port", "wrong_port", "missing_quote", "missing_proof"])
def test_history_recorder_keeps_unavailable_or_ambiguous_paths_global(conn, case):
    fixture(conn)
    _snapshot(conn, 10, AT, entries=[{"Name": "syntheticrare", "Rare": True}], nonce=29)
    kwargs = {}
    if case == "early":
        kwargs["selected"] = selected(status="pending")
    elif case == "dataset":
        kwargs["selected"] = selected(selection_key=("different", "owner", 0, "save"))
    elif case == "missing_port":
        conn.execute("DELETE FROM markets WHERE market_id=11")
    elif case == "wrong_port":
        conn.execute("UPDATE stations SET system_address=999 WHERE market_id=11")
    elif case == "missing_quote":
        conn.execute("DELETE FROM market_observations WHERE market_id=10")
    elif case == "missing_proof":
        conn.execute("DELETE FROM market_snapshots WHERE market_id IN (10,11)")
    recorder = DependencyRecorder()
    recorder.target_system(1)
    read_history(conn, dependency_recorder=recorder, **kwargs)
    assert not recorder.freeze().complete


@pytest.mark.parametrize("strict", [False, True])
def test_history_recorder_sql_failure_is_never_sealed(conn, monkeypatch, strict):
    fixture(conn)
    recorder = DependencyRecorder()
    recorder.target_system(1)

    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("synthetic history failure")

    monkeypatch.setattr(rare_ship_plan, "_history_port", fail)
    if strict:
        with pytest.raises(sqlite3.OperationalError, match="synthetic history failure"):
            read_history(conn, dependency_recorder=recorder, strict_sql_errors=True)
    else:
        result = read_history(conn, dependency_recorder=recorder)
        assert result["reasons"] == ["local_market_read_unavailable"]
    assert not recorder.freeze().complete


@pytest.mark.parametrize("history", [False, True])
def test_recorder_release_failure_invalidates_an_already_sealed_result(conn, history):
    fixture(conn)
    if history:
        _snapshot(conn, 10, AT, entries=[{"Name": "syntheticrare", "Rare": True}], nonce=30)
    recorder = DependencyRecorder()
    recorder.target_system(1)

    class ReleaseFailure:
        def execute(self, sql, *args, **kwargs):
            if sql == (
                "RELEASE SAVEPOINT rare_history_draft_read" if history else "RELEASE SAVEPOINT rare_ship_plan_read"
            ):
                raise sqlite3.OperationalError("synthetic release failure")
            return conn.execute(sql, *args, **kwargs)

        def __getattr__(self, name):
            return getattr(conn, name)

    proxy = ReleaseFailure()
    with pytest.raises(sqlite3.OperationalError, match="synthetic release failure"):
        if history:
            read_history(proxy, dependency_recorder=recorder)
        else:
            rare_ship_plan.load(
                proxy,
                RULES,
                now=NOW,
                system_address=1,
                selected=selected(),
                candidate=CANDIDATE,
                dependency_recorder=recorder,
            )
    assert not recorder.freeze().complete
