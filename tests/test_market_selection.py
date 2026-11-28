# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Committed market choices affect local proposals without changing observations or historical sales."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime
from typing import Any

import pytest

from emerit import candidates, loops, market_selection, markets, score
from emerit.app import views
from emerit.collector import run_backfill
from emerit.config import Settings
from emerit.records import MarketItem
from emerit.storage import db, repo
from tests.conftest import write_journal
from tests.test_acquisition_mining import POWER, SUPPORT, TARGET, _loop_events
from tests.test_candidates import NOW, RULES, _ago, _market, _populate, _ring, _station, _system
from tests.test_power_loops import DEPOT, EVERYTHING, EXCHANGE, HOME, _prepare, _scores
from tests.test_power_loops import NOW as LOOP_NOW
from tests.test_power_loops import TARGET as LOOP_TARGET
from tests.test_sheet_prices import FRESH_BUYER, SYSTEM
from tests.test_sheet_prices import _world as _sibling_world

RATED_RULES = replace(RULES, score=replace(RULES.score, tons_per_hour={"asteroid": 45.0}))


def _choose(conn: sqlite3.Connection, address: int, ids: set[int]) -> market_selection.Snapshot:
    old = market_selection.load(conn)
    values = market_selection.read_excluded(repo.get_meta(conn, market_selection.META_KEY))
    values[address] = frozenset(ids)
    conn.execute("BEGIN IMMEDIATE")
    try:
        repo.set_meta(conn, market_selection.META_KEY, market_selection.dump_excluded(values))
        repo.set_meta(conn, market_selection.REVISION_KEY, str(old.revision + 1))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return market_selection.load(conn)


@pytest.fixture
def market_world(conn: sqlite3.Connection) -> sqlite3.Connection:
    conn.execute("BEGIN IMMEDIATE")
    _populate(conn)
    _station(conn, 1002, 100, "Alpha Alternative", "L")
    _market(conn, 1002, "platinum", 50_000, 9000, 1)
    repo.set_chosen_activities(conn, {"sell_mined_resources"})
    conn.execute("COMMIT")
    return conn


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, {}),
        ("", {}),
        ("not json", {}),
        ("[]", {}),
        ('{"100": [1002, 1001, 1001, true, "1003", null]}', {100: frozenset({1001, 1002})}),
        ('{"100": [], "oops": [1001], "200": "1002"}', {}),
    ],
)
def test_legacy_parser_and_wrappers_preserve_existing_choices(raw: str | None, expected: dict) -> None:
    assert market_selection.read_excluded(raw) == markets.read_excluded(raw) == expected
    encoded = market_selection.dump_excluded(expected)
    assert encoded == markets.dump_excluded(expected)
    assert market_selection.read_excluded(encoded) == expected


def test_snapshot_copies_choices_and_normalizes_signature() -> None:
    ids = {1002, 1001}
    source = {200: set(), 100: ids}
    captured = market_selection.Snapshot(source)
    ids.clear()
    source.clear()
    assert captured.excluded(100) == frozenset({1001, 1002})
    assert captured.excluded(200) == captured.excluded(None) == frozenset()
    assert captured.signature == market_selection.Snapshot({100: frozenset({1002, 1001})}).signature
    with pytest.raises(FrozenInstanceError):
        captured.revision = 6


@pytest.mark.parametrize("raw", [None, "", "broken", "-5", "true"])
def test_bad_revision_defaults_to_zero(conn: sqlite3.Connection, raw: str | None) -> None:
    if raw is not None:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, market_selection.REVISION_KEY, raw)
        conn.execute("COMMIT")
    snapshot = market_selection.load(conn)
    assert snapshot.revision == 0
    assert snapshot.stamp.startswith(market_selection.CONTRACT + ":0:")


def test_revision_prevents_aba_and_loads_both_values_in_one_statement(conn: sqlite3.Connection) -> None:
    first = market_selection.load(conn)
    _choose(conn, 100, {1001})
    queries: list[str] = []
    conn.set_trace_callback(queries.append)
    last = _choose(conn, 100, set())
    conn.set_trace_callback(None)
    assert last.signature == first.signature
    assert last.revision == 2 and first.revision == 0
    assert last.stamp != first.stamp
    selections = [query for query in queries if query.startswith("SELECT key, value FROM meta")]
    assert len(selections) == 2
    assert all(market_selection.META_KEY in query and market_selection.REVISION_KEY in query for query in selections)


def test_facts_resolve_only_names_from_the_selected_system(market_world: sqlite3.Connection) -> None:
    snapshot = _choose(market_world, 100, {1001, 4001, 9999})
    facts = snapshot.facts(market_world, 100)
    assert facts == {
        "system_address": 100,
        "signature": snapshot.signature,
        "revision": 1,
        "stamp": snapshot.stamp,
        "ids": [1001, 4001, 9999],
        "names": ["Alpha Port"],
        "unknown_count": 2,
    }
    assert json.loads(json.dumps(facts)) == facts
    assert market_selection.facts(market_world, 100, selection=snapshot) == facts


def test_excluded_best_buyer_changes_the_score_plan_and_sheet(
    market_world: sqlite3.Connection, settings: Settings
) -> None:
    before = candidates.evaluate_one(market_world, 100, "Alpha", settings, RATED_RULES, now=NOW)
    before_plan = candidates.sale_plan(
        market_world, 100, {"platinum": 10}, settings, RATED_RULES, before, NOW, mined_here={"platinum": 10}
    )
    observations = [tuple(row) for row in market_world.execute("SELECT * FROM market_observations ORDER BY rowid")]
    snapshot = _choose(market_world, 100, {1001})
    guide = views.guide_view(
        market_world,
        settings,
        RATED_RULES,
        100,
        "Alpha",
        NOW,
        hold={"platinum": 10},
        mined_here={"platinum": 10},
        selection=snapshot,
    )
    current = guide["candidate"]
    assert before.best_station == "Alpha Port" and before.merits_per_hour_est > 0
    assert current["best_station"] == "Alpha Alternative" and current["best_sell_price"] == 50_000
    assert 0 < current["merits_per_hour_est"] < before.merits_per_hour_est
    assert guide["sale_plan"]["stations"] == ["Alpha Alternative"]
    assert 0 < guide["sale_plan"]["total_merits"] < before_plan["total_merits"]
    assert all(option["station"] != "Alpha Port" for option in current["evidence"]["alternatives"])
    assert all(buyer["station"] != "Alpha Port" for buyer in guide["buyers"])
    assert {station["station_name"] for station in current["evidence"]["stations"]} == {
        "Alpha Port",
        "Alpha Alternative",
    }
    assert current["evidence"]["market_selection"] == guide["market_selection"]
    assert guide["sale_plan"]["market_selection"] == guide["market_selection"]
    assert observations == [
        tuple(row) for row in market_world.execute("SELECT * FROM market_observations ORDER BY rowid")
    ]
    assert market_world.execute("SELECT COUNT(*) FROM source_requests").fetchone()[0] == 0
    _choose(market_world, 100, set())
    restored = candidates.evaluate_one(market_world, 100, "Alpha", settings, RATED_RULES, now=NOW)
    assert restored.best_station == before.best_station
    assert restored.merits_per_hour_est == before.merits_per_hour_est


def test_all_buyers_excluded_has_no_retained_price_but_keeps_station_facts(
    market_world: sqlite3.Connection, settings: Settings
) -> None:
    snapshot = _choose(market_world, 100, {1001, 1002})
    candidate = candidates.evaluate_one(market_world, 100, "Alpha", settings, RATED_RULES, now=NOW)
    assert candidate.best_station is None and candidate.best_sell_price is None
    assert candidate.merits_per_hour_est is None
    assert len(candidate.evidence["stations"]) == 2
    plan = candidates.sale_plan(market_world, 100, {"platinum": 10}, settings, RATED_RULES, candidate, NOW)
    assert plan["stations"] == [] and plan["items"] == []
    assert plan["unavailable"] == "excluded" and plan["note"] is None
    assert plan["market_selection"] == snapshot.facts(market_world, 100)


def test_a_choice_in_another_system_does_not_mask_the_current_buyer(
    market_world: sqlite3.Connection, settings: Settings
) -> None:
    _choose(market_world, 400, {1001})
    candidate = candidates.evaluate_one(market_world, 100, "Alpha", settings, RATED_RULES, now=NOW)
    assert candidate.best_station == "Alpha Port"
    assert candidate.evidence["market_selection"]["ids"] == []


def test_excluded_markets_cannot_supply_a_hidden_sibling_price(conn: sqlite3.Connection, settings: Settings) -> None:
    conn.execute("BEGIN IMMEDIATE")
    _sibling_world(conn)
    conn.execute("COMMIT")
    before = candidates.evaluate_one(conn, SYSTEM, "Vale", settings, RATED_RULES, now=NOW)
    assert any((option.get("sibling_price") or {}).get("station") == "Birch" for option in before.alternatives)
    selection = _choose(conn, SYSTEM, {FRESH_BUYER})
    guide = views.guide_view(
        conn,
        settings,
        RATED_RULES,
        SYSTEM,
        "Vale",
        NOW,
        hold={"platinum": 10},
        mined_here={"platinum": 10},
        selection=selection,
    )
    options = guide["candidate"]["evidence"]["alternatives"]
    assert all(option["station"] != "Birch" for option in options)
    assert all((option.get("sibling_price") or {}).get("station") != "Birch" for option in options)
    assert all(buyer["station"] != "Birch" for buyer in guide["buyers"])
    assert all((buyer.get("sibling_price") or {}).get("station") != "Birch" for buyer in guide["buyers"])
    assert "Birch" not in guide["sale_plan"]["stations"]


def test_all_buyers_excluded_keeps_an_unrelated_paying_activity(
    market_world: sqlite3.Connection, settings: Settings
) -> None:
    market_world.execute("BEGIN IMMEDIATE")
    _system(market_world, 100, "Alpha", settings.power, "Exploited")
    market_world.execute("COMMIT")
    calibration = score.Calibration(bounty_credits_per_hour=100_000)
    chosen = frozenset({"sell_mined_resources", "bounty_hunting"})
    before = candidates.evaluate_system(
        market_world, 100, "Alpha", settings, RATED_RULES, NOW, None, calibration=calibration, activities=chosen
    )
    _choose(market_world, 100, {1001, 1002})
    after = candidates.evaluate_system(
        market_world, 100, "Alpha", settings, RATED_RULES, NOW, None, calibration=calibration, activities=chosen
    )
    first = next(activity for activity in before.activity_scores if activity["key"] == "bounty_hunting")
    last = next(activity for activity in after.activity_scores if activity["key"] == "bounty_hunting")
    assert first == last and last["merits_per_hour"] > 0
    _choose(market_world, 100, set())
    market_world.execute(
        "UPDATE market_observations SET observed_at=?, last_confirmed_at=? WHERE market_id IN (1001,1002)",
        (_ago(2000), _ago(2000)),
    )
    aged = candidates.evaluate_system(
        market_world, 100, "Alpha", settings, RATED_RULES, NOW, None, calibration=calibration, activities=chosen
    )
    assert next(activity for activity in aged.activity_scores if activity["key"] == "bounty_hunting") == first
    assert after.best_station is None and after.best_activity == "bounty_hunting"
    assert after.status != "exclu" and after.merits_per_hour_est == last["merits_per_hour"]


def test_guide_uses_the_captured_choice_when_metadata_changes_during_its_read(
    market_world: sqlite3.Connection, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured = market_selection.load(market_world)
    original = candidates.evaluate_one

    def evaluate_then_change(*args: Any, **kwargs: Any) -> candidates.Candidate:
        result = original(*args, **kwargs)
        _choose(market_world, 100, {1001})
        return result

    monkeypatch.setattr(candidates, "evaluate_one", evaluate_then_change)
    guide = views.guide_view(
        market_world,
        settings,
        RATED_RULES,
        100,
        "Alpha",
        NOW,
        hold={"platinum": 10},
        mined_here={"platinum": 10},
    )
    assert guide["market_selection"]["stamp"] == captured.stamp
    assert guide["candidate"]["evidence"]["market_selection"] == guide["market_selection"]
    assert guide["sale_plan"]["market_selection"] == guide["market_selection"]
    assert guide["sale_plan"]["stations"] == ["Alpha Port"]
    assert any(buyer["station"] == "Alpha Port" for buyer in guide["buyers"])
    assert market_selection.load(market_world).stamp != captured.stamp


def test_generation_loads_one_snapshot_for_every_candidate(
    market_world: sqlite3.Connection, settings: Settings
) -> None:
    snapshot = _choose(market_world, 100, {1001})
    queries: list[str] = []
    market_world.set_trace_callback(queries.append)
    result = candidates.generate(market_world, settings, RATED_RULES, now=NOW)
    market_world.set_trace_callback(None)
    assert len([query for query in queries if query.startswith("SELECT key, value FROM meta")]) == 1
    assert all(candidate.evidence["market_selection"]["stamp"] == snapshot.stamp for candidate in result)
    assert (
        next(candidate for candidate in result if candidate.system_address == 100).best_station == "Alpha Alternative"
    )


def test_a_loop_context_rejects_a_different_explicit_selection(
    market_world: sqlite3.Connection, settings: Settings
) -> None:
    context = loops.LoopContext.load(
        market_world,
        power=settings.power,
        required_pad=settings.required_pad,
        max_age_hours=settings.market_max_age_hours,
        now=NOW,
    )
    new = _choose(market_world, 100, {1001})
    with pytest.raises(ValueError, match="one snapshot"):
        candidates.evaluate_system(
            market_world,
            100,
            "Alpha",
            settings,
            RATED_RULES,
            NOW,
            None,
            loop_context=context,
            selection=new,
        )


def test_exclusion_does_not_restore_a_carrier_as_retained_sale(
    market_world: sqlite3.Connection, settings: Settings
) -> None:
    market_world.execute("BEGIN IMMEDIATE")
    _station(market_world, 1003, 100, "Mobile Buyer", "L")
    market_world.execute("UPDATE stations SET is_carrier = 1 WHERE market_id = 1003")
    _market(market_world, 1003, "platinum", 900_000, 9000, 1)
    market_world.execute("COMMIT")
    _choose(market_world, 100, {1001})
    candidate = candidates.evaluate_one(market_world, 100, "Alpha", settings, RATED_RULES, now=NOW)
    assert candidate.best_station == "Alpha Alternative"
    assert any(station["market_id"] == 1003 for station in candidate.evidence["stations"])


def test_full_loop_scores_use_target_choices_but_keep_transport_and_historical_sales(settings: Settings) -> None:
    conn = _prepare(settings)
    try:
        before = candidates.evaluate_one(
            conn, LOOP_TARGET, "Example Reach", settings, RULES, now=LOOP_NOW, activities=EVERYTHING
        )
        sales = [tuple(row) for row in conn.execute("SELECT * FROM sales ORDER BY sale_id")]
        law = score.calibrate(conn, RULES, power=settings.power).as_dict()
        _choose(conn, LOOP_TARGET, {EXCHANGE})
        after = candidates.evaluate_one(
            conn, LOOP_TARGET, "Example Reach", settings, RULES, now=LOOP_NOW, activities=EVERYTHING
        )
        before_scores, after_scores = _scores(before), _scores(after)
        assert after_scores[loops.TRANSPORT] == before_scores[loops.TRANSPORT]
        assert 0 < after_scores[loops.FLOOD]["merits_per_hour"] < before_scores[loops.FLOOD]["merits_per_hour"]
        assert after_scores[loops.COMBINED]["merits_per_hour"] < before_scores[loops.COMBINED]["merits_per_hour"]
        assert "Trade Exchange" in before_scores[loops.FLOOD]["detail"]
        assert "Trade Exchange" not in after_scores[loops.FLOOD]["detail"]
        assert "Cargo Terminal" in after_scores[loops.FLOOD]["detail"]
        for key in (loops.FLOOD, loops.COMBINED):
            selections = after_scores[key]["market_selections"]
            assert [(fact["role"], fact["system_address"], fact["system_name"]) for fact in selections] == [
                ("target", LOOP_TARGET, "Example Reach")
            ]
            assert selections[0]["ids"] == [EXCHANGE]
            assert selections[0]["names"] == ["Trade Exchange"]
        assert sales == [tuple(row) for row in conn.execute("SELECT * FROM sales ORDER BY sale_id")]
        assert score.calibrate(conn, RULES, power=settings.power).as_dict() == law
        assert conn.execute("SELECT COUNT(*) FROM source_requests").fetchone()[0] == 0
    finally:
        conn.close()


def test_full_loop_cannot_buy_at_an_excluded_origin(settings: Settings) -> None:
    conn = _prepare(settings)
    try:
        before = candidates.evaluate_one(
            conn, LOOP_TARGET, "Example Reach", settings, RULES, now=LOOP_NOW, activities=EVERYTHING
        )
        _choose(conn, HOME, {DEPOT})
        after = candidates.evaluate_one(
            conn, LOOP_TARGET, "Example Reach", settings, RULES, now=LOOP_NOW, activities=EVERYTHING
        )
        before_scores, after_scores = _scores(before), _scores(after)
        assert before_scores[loops.FLOOD]["merits_per_hour"] > 0
        assert after_scores[loops.FLOOD]["merits_per_hour"] is None
        assert loops.COMBINED not in after_scores
        assert after_scores[loops.TRANSPORT] == before_scores[loops.TRANSPORT]
        assert "market_selections" not in before_scores[loops.FLOOD]
        facts = after_scores[loops.FLOOD]["market_selections"]
        assert facts == [
            {**market_selection.load(conn).facts(conn, HOME), "role": "origin", "system_name": "Example Home"}
        ]
        assert after.evidence["market_selection"]["ids"] == []
    finally:
        conn.close()


def test_retained_loop_serializes_distinct_target_and_origin_choices(settings: Settings) -> None:
    conn = _prepare(settings)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _station(conn, 8101, HOME, "Origin Replacement Full Name", "L")
        repo.record_market_observations(
            conn,
            8101,
            LOOP_NOW.isoformat(),
            None,
            "eddn",
            [MarketItem("biowaste", 0, 65, 0, 5000)],
            None,
        )
        conn.execute("COMMIT")
        _choose(conn, HOME, {DEPOT})
        selection = _choose(conn, LOOP_TARGET, {EXCHANGE})
        candidate = candidates.evaluate_one(
            conn, LOOP_TARGET, "Example Reach", settings, RULES, now=LOOP_NOW, activities=EVERYTHING
        )
        scores = _scores(candidate)
        for key in (loops.FLOOD, loops.COMBINED):
            assert scores[key]["merits_per_hour"] > 0
            assert "Origin Replacement Full Name" in scores[key]["detail"]
            facts = scores[key]["market_selections"]
            assert [(fact["role"], fact["system_address"], fact["system_name"]) for fact in facts] == [
                ("target", LOOP_TARGET, "Example Reach"),
                ("origin", HOME, "Example Home"),
            ]
            assert [fact["ids"] for fact in facts] == [[EXCHANGE], [DEPOT]]
            assert [fact["names"] for fact in facts] == [["Trade Exchange"], ["Depot Station"]]
            assert all(fact["stamp"] == selection.stamp for fact in facts)
            assert json.loads(json.dumps(facts)) == facts
        assert "market_selections" not in scores[loops.TRANSPORT]
        assert conn.execute("SELECT COUNT(*) FROM source_requests").fetchone()[0] == 0
    finally:
        conn.close()


@pytest.mark.parametrize("cause", ["commodity", "supply", "price", "stale", "carrier", "closed", "pad"])
def test_missing_loop_does_not_blame_an_ineligible_excluded_origin(settings: Settings, cause: str) -> None:
    conn = _prepare(settings)
    try:
        conn.execute("BEGIN IMMEDIATE")
        if cause == "commodity":
            conn.execute(
                "UPDATE market_observations SET is_latest = 0 WHERE market_id = ? AND commodity = 'biowaste'", (DEPOT,)
            )
        elif cause in {"supply", "price"}:
            repo.record_market_observations(
                conn,
                DEPOT,
                LOOP_NOW.isoformat(),
                None,
                "eddn",
                [MarketItem("biowaste", 0, 0 if cause == "price" else 60, 0, 0 if cause != "price" else 5000)],
                None,
            )
        elif cause == "stale":
            conn.execute(
                "UPDATE market_observations SET observed_at = ?, last_confirmed_at = ? WHERE market_id = ?",
                ("2026-08-01T00:00:00Z", "2026-08-01T00:00:00Z", DEPOT),
            )
        elif cause == "carrier":
            conn.execute("UPDATE stations SET is_carrier = 1 WHERE market_id = ?", (DEPOT,))
        elif cause == "closed":
            conn.execute(
                "UPDATE stations SET status = ? WHERE market_id = ?",
                (next(iter(candidates.DAMAGED_STATION_STATES)), DEPOT),
            )
        else:
            conn.execute("UPDATE stations SET max_pad = 'S' WHERE market_id = ?", (DEPOT,))
        conn.execute("COMMIT")
        _choose(conn, HOME, {DEPOT})
        candidate = candidates.evaluate_one(
            conn, LOOP_TARGET, "Example Reach", settings, RULES, now=LOOP_NOW, activities=EVERYTHING
        )
        flood = _scores(candidate)[loops.FLOOD]
        assert flood["merits_per_hour"] is None
        assert "market_selections" not in flood
    finally:
        conn.close()


def test_unrelated_global_choices_do_not_enter_loop_provenance(settings: Settings) -> None:
    conn = _prepare(settings)
    try:
        before = candidates.evaluate_one(
            conn, LOOP_TARGET, "Example Reach", settings, RULES, now=LOOP_NOW, activities=EVERYTHING
        )
        _choose(conn, 900_999, {800_999})
        after = candidates.evaluate_one(
            conn, LOOP_TARGET, "Example Reach", settings, RULES, now=LOOP_NOW, activities=EVERYTHING
        )
        for key in (loops.TRANSPORT, loops.FLOOD, loops.COMBINED):
            assert _scores(before)[key] == _scores(after)[key]
            assert "market_selections" not in _scores(after)[key]
    finally:
        conn.close()


def test_loop_provenance_keeps_its_captured_selection_after_a_later_change(settings: Settings) -> None:
    conn = _prepare(settings)
    try:
        captured = _choose(conn, HOME, {DEPOT})
        context = loops.LoopContext.load(
            conn,
            power=settings.power,
            required_pad=settings.required_pad,
            max_age_hours=settings.market_max_age_hours,
            now=LOOP_NOW,
            selection=captured,
        )
        later = _choose(conn, HOME, set())
        target = loops.Target(loops.Place(LOOP_TARGET, "Example Reach", (22.0, 0.0, 0.0)), "undermining", "Li Yong-Rui")
        calibration = score.calibrate(conn, RULES, power=settings.power)
        lines = {line.key: line for line in loops.loop_lines(target, context, RULES, calibration)}
        assert lines[loops.FLOOD].merits_per_hour is None
        facts = lines[loops.FLOOD].market_selections
        assert len(facts) == 1
        assert facts[0]["role"] == "origin" and facts[0]["ids"] == [DEPOT]
        assert facts[0]["stamp"] == captured.stamp != later.stamp
    finally:
        conn.close()


def test_none_connection_context_has_no_provenance_read() -> None:
    context = loops.LoopContext(
        None,
        power=POWER,
        own=(),
        capacity=100,
        required_pad="M",
        max_age_hours=72,
        now=NOW,
        selection=market_selection.Snapshot({HOME: frozenset({DEPOT})}),
    )
    place = loops.Place(HOME, "Unresolved Origin")
    assert context.market_selections((("origin", place),)) == ()
    target = loops.Target(place, "undermining")
    assert loops._flood_market_selections(target, (), context, RULES, loops.LoopMeasures()) == ()


def test_acquisition_masks_the_target_buyers_without_erasing_the_support_or_paid_history(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_ship_role_candidates import custom, stored

    write_journal(settings.journal_dir, "Journal.2025-05-08T110000.01.log", _loop_events())
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    moment = datetime(2025, 5, 8, 14, 0, tzinfo=UTC)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _system(conn, SUPPORT, "Appui", POWER, "Fortified", x=0.0)
        _system(conn, TARGET, "Cible", None, "Unoccupied", x=17.0)
        _ring(conn, SUPPORT, "Appui", 3, "Appui 3", [("Appui 3 A Ring", "eRingClass_Icy")])
        repo.upsert_ring_signals(
            conn,
            SUPPORT,
            "Appui",
            3,
            "Appui 3 A Ring",
            {"lowtemperaturediamond": 4, "tritium": 1},
            moment.isoformat(),
            "journal",
        )
        _station(conn, 91021, TARGET, "Target Best", "L")
        _station(conn, 91022, TARGET, "Target Remaining", "L")
        for market_id, price in ((91021, 175_000), (91022, 100_000)):
            repo.record_market_observations(
                conn,
                market_id,
                moment.isoformat(),
                None,
                "eddn",
                [MarketItem("lowtemperaturediamond", price, 0, 9000, 0)],
                None,
            )
        repo.set_chosen_activities(conn, {"sell_mined_resources"})
        conn.execute("COMMIT")
        unknown = candidates.evaluate_one(conn, TARGET, "Cible", settings, RATED_RULES, now=moment)
        assert unknown.best_station == "Target Best" and unknown.merits_per_hour_est is not None
        assert unknown.evidence["mining_basket_receipt"]["state"] == "not_historical"
        assert unknown.evidence["mining_basket_receipt"]["rearm"]["final_loop_share"] is None
        stored(
            conn,
            laser_mining=custom("laser_mining", 128, "M", methods=("laser",), loaded=20, empty=30, reference=128),
        )
        calibrate = candidates.scoring.calibrate

        def with_synthetic_route_timings(*args, **kwargs):
            measured = calibrate(*args, **kwargs)
            timings = replace(measured.loops, jump_seconds=(45.0, 1), stop_seconds=(120.0, 1))
            return replace(measured, loops=timings)

        monkeypatch.setattr(candidates.scoring, "calibrate", with_synthetic_route_timings)
        before = candidates.evaluate_one(conn, TARGET, "Cible", settings, RATED_RULES, now=moment)
        sessions = [tuple(row) for row in conn.execute("SELECT * FROM mining_sessions ORDER BY session_id")]
        sales = [tuple(row) for row in conn.execute("SELECT * FROM sales ORDER BY sale_id")]
        calibration = score.calibrate(conn, RATED_RULES, power=settings.power).as_dict()
        _choose(conn, TARGET, {91021})
        after = candidates.evaluate_one(conn, TARGET, "Cible", settings, RATED_RULES, now=moment)
        assert before.best_station == "Target Best" and after.best_station == "Target Remaining"
        assert after.pp_activity == "acquisition" and 0 < after.merits_per_hour_est < before.merits_per_hour_est
        assert before.evidence["mining_basket_receipt"]["state"] == "not_historical"
        assert after.evidence["mining_basket_receipt"]["state"] == "not_historical"
        source = after.evidence["acquisition_source"]
        assert source["name"] == "Appui" and source["address"] == SUPPORT
        assert all(option["station"] != "Target Best" for option in after.alternatives)
        assert all(str(option["site"]).startswith("Appui") for option in after.alternatives)
        _choose(conn, SUPPORT, {91022})
        support_choice = candidates.evaluate_one(conn, TARGET, "Cible", settings, RATED_RULES, now=moment)
        assert support_choice.best_station == after.best_station
        assert support_choice.merits_per_hour_est == after.merits_per_hour_est
        assert sessions == [tuple(row) for row in conn.execute("SELECT * FROM mining_sessions ORDER BY session_id")]
        assert sales == [tuple(row) for row in conn.execute("SELECT * FROM sales ORDER BY sale_id")]
        assert score.calibrate(conn, RATED_RULES, power=settings.power).as_dict() == calibration
        assert conn.execute("SELECT COUNT(*) FROM source_requests").fetchone()[0] == 0
    finally:
        conn.close()
