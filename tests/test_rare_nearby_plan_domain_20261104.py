# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic nearby keys extend, rather than replace, the rare plan."""

from datetime import timedelta

import pytest

from emerit import market_selection, rare_ship_plan
from emerit.market_facts import RarityBudget, RarityReadUsage
from emerit.rare_plan_hint import NearbyHint, NearbyReference, OriginHint
from emerit.records import MarketItem
from emerit.storage import repo
from tests.test_d319_history_route_admission import _seed
from tests.test_rare_circuit_reader import _prepare
from tests.test_rare_ship_plan import AT, CANDIDATE, NOW, RULES, capture, fixture, selected, station
from tests.test_ship_roles_engine import owner as owner


def _hint(*candidates, source=("synthetic", 1, 2, 3), center=1):
    return NearbyHint(source, center, "Target", 150.0, NOW.isoformat(), tuple(candidates), (), 2, 2, len(candidates))


def _plan(conn, nearby_hint=None):
    return rare_ship_plan.load(
        conn, RULES, now=NOW, system_address=1, selected=selected(), candidate=CANDIDATE, nearby_hint=nearby_hint
    )


def _old_origin(conn, commodity="syntheticrare"):
    repo.upsert_system(conn, 3, "Nearby", 80, 0, 0, AT)
    station(conn, 12, 3, "Nearby")
    capture(conn, market=12, name="Nearby", commodity=commodity)


def _hint_only_origin(conn):
    _old_origin(conn, "hintrare")
    repo.record_market_observations(conn, 10, AT, None, "synthetic", [MarketItem("hintrare", 500, 0, 100, 0)], None)


def _mask_with_recent_captures(conn):
    for index in range(257):
        moment = (NOW - timedelta(minutes=10) + timedelta(seconds=index)).isoformat()
        capture(conn, market=11, name="Origin", at=moment)


def test_known_commodity_finds_another_seller_without_a_hint_and_reads_its_current_quote(conn):
    fixture(conn)
    _old_origin(conn)
    _mask_with_recent_captures(conn)
    # This is the actual new current quote, not a field supplied by the hint.
    conn.execute("UPDATE market_observations SET buy_price=123 WHERE market_id=12 AND is_latest=1")
    baseline = _plan(conn)
    assert {item["origin_market_id"] for item in baseline["proposals"]} == {11, 12}
    result = _plan(conn, _hint(OriginHint(12, "syntheticrare", 3)))
    assert result["proposals"] == baseline["proposals"]
    assert result["coverage"] == baseline["coverage"]
    assert result["proposals"][-1]["origin_market_id"] == 12
    assert result["proposals"][-1]["ask"] == 123
    assert result["nearby_extension"]["reason"] == "no_new_candidate"
    assert result["nearby_extension"]["searched_at"] == NOW.isoformat()
    assert (
        result["nearby_extension"]["inherited_retained_count"],
        result["nearby_extension"]["additional_simple_count"],
        result["nearby_extension"]["visible_proposal_count"],
    ) == (len(baseline["proposals"]), 0, len(result["proposals"]))


def test_optional_seller_keeps_a_contrary_identification_from_a_third_port(conn):
    from tests.test_rare_origin_window_20261104 import _snapshot

    fixture(conn)
    _hint_only_origin(conn)
    _mask_with_recent_captures(conn)
    reported_at = "2026-09-14T19:59:00Z"
    _snapshot(conn, 91, reported_at, entries=[{"Name": "hintrare", "Rare": False}], nonce=1)
    plan = _plan(conn, _hint(OriginHint(12, "hintrare", 3)))
    (offer,) = [proposal for proposal in plan["proposals"] if proposal["commodity"] == "hintrare"]
    identity = offer["circuit"]["evidence"]["rarity"]
    assert (identity["market_id"], identity["conflicting_market_id"], identity["conflicting_at"]) == (
        12,
        91,
        reported_at,
    )
    assert offer["profit_credits"] == 8000 and offer["merits"] is None


def test_only_first_new_key_is_tried_and_duplicates_are_not_reloaded(conn):
    fixture(conn)
    _hint_only_origin(conn)
    _mask_with_recent_captures(conn)
    hint = _hint(
        OriginHint(11, "syntheticrare", 2),
        OriginHint(999, "syntheticrare", 999),
        OriginHint(12, "hintrare", 3),
    )
    sql = []
    conn.set_trace_callback(sql.append)
    try:
        result = _plan(conn, hint)
    finally:
        conn.set_trace_callback(None)
    assert result["nearby_extension"]["reason"] == "origin_quote_unavailable"
    assert result["nearby_extension"]["candidate"]["market_id"] == 999
    assert not any("market_id=12" in query for query in sql)


@pytest.mark.parametrize("limiting", ["anchors", "payloads", "compressed_reserved", "decompressed_bytes"])
def test_exhausted_second_p0_pool_never_starts_extra_queries(conn, monkeypatch, limiting):
    maximum = RarityBudget()
    values = {
        "anchors": maximum.anchors,
        "payloads": maximum.payloads,
        "compressed_reserved": maximum.compressed_bytes,
        "decompressed_bytes": maximum.decompressed_bytes,
    }
    usage = RarityReadUsage(**{limiting: values[limiting]})
    monkeypatch.setattr(rare_ship_plan, "_quote", lambda *_a, **_k: pytest.fail("budget exhausted before query"))
    report, proposal = rare_ship_plan._nearby_extension(
        conn,
        _hint(OriginHint(12, "syntheticrare", 3)),
        at=AT,
        now=NOW,
        system_address=1,
        target={},
        selection=None,
        context=None,
        capacity=20,
        rules=RULES,
        menu={},
        buyers=[],
        evidence={},
        inherited_usage=usage,
        proposal_count=0,
        future=False,
        checkpoint=None,
        strict_sql_errors=False,
    )
    assert report["reason"] == "proof_budget" and proposal is None
    assert (
        report["inherited_retained_count"],
        report["additional_simple_count"],
        report["visible_proposal_count"],
    ) == (0, 0, 0)


def test_full_output_does_not_replace_or_query_an_old_proposal(conn, monkeypatch):
    monkeypatch.setattr(rare_ship_plan, "_quote", lambda *_a, **_k: pytest.fail("no output slot"))
    report, proposal = rare_ship_plan._nearby_extension(
        conn,
        _hint(OriginHint(12, "syntheticrare", 3)),
        at=AT,
        now=NOW,
        system_address=1,
        target={},
        selection=None,
        context=None,
        capacity=20,
        rules=RULES,
        menu={},
        buyers=[],
        evidence={},
        inherited_usage=RarityReadUsage(),
        proposal_count=5,
        future=False,
        checkpoint=None,
        strict_sql_errors=False,
    )
    assert report["reason"] == "proposal_limit" and proposal is None
    assert (
        report["inherited_retained_count"],
        report["additional_simple_count"],
        report["visible_proposal_count"],
    ) == (5, 0, 5)


@pytest.mark.parametrize("legacy_count", [4, 5])
def test_real_four_or_five_inherited_proposals_are_never_evicted(conn, legacy_count):
    fixture(conn)
    _hint_only_origin(conn)
    _mask_with_recent_captures(conn)
    for index in range(legacy_count - 1):
        market, address = 100 + index, 200 + index
        repo.upsert_system(conn, address, f"Current {index}", 140 + index, 0, 0, AT)
        station(conn, market, address, f"Current {index}")
        capture(conn, market=market, name=f"Current {index}")
    baseline = _plan(conn)
    result = _plan(conn, _hint(OriginHint(12, "hintrare", 3)))
    assert len(baseline["proposals"]) == legacy_count
    assert result["proposals"][:legacy_count] == baseline["proposals"]
    expected_added = int(legacy_count == 4)
    extension = result["nearby_extension"]
    assert extension["additional_simple_count"] == expected_added
    assert extension["visible_proposal_count"] == legacy_count + expected_added
    assert extension["reason"] == ("added" if expected_added else "proposal_limit")


def test_saturated_buyer_rows_do_not_create_an_extra_buyer(conn):
    fixture(conn)
    _old_origin(conn)
    buyers = [{"market_id": 500 + index, "commodity": "another"} for index in range(64)]
    report, proposal = rare_ship_plan._nearby_extension(
        conn,
        _hint(OriginHint(12, "syntheticrare", 3)),
        at=AT,
        now=NOW,
        system_address=1,
        target={},
        selection=None,
        context=None,
        capacity=20,
        rules=RULES,
        menu={},
        buyers=buyers,
        evidence={},
        inherited_usage=RarityReadUsage(),
        proposal_count=0,
        future=False,
        checkpoint=None,
        strict_sql_errors=False,
    )
    assert report["reason"] == "buyer_limit" and proposal is None
    assert report["buyer_targets_examined"] == 0 and report["buyer_targets_skipped_limit"] == 1
    assert report["buyer_coverage_partial"] is True


def test_added_proposal_reports_other_buyers_skipped_by_row_limit(conn):
    fixture(conn)
    _old_origin(conn)
    station(conn, 20, 1, "Target")
    repo.upsert_market(conn, 20, "Target", "Port 20", False, AT, "synthetic")
    repo.record_market_observations(
        conn, 20, AT, None, "synthetic", [MarketItem("syntheticrare", 500, 0, 100, 0)], None
    )
    buyers = [{"market_id": 500 + index, "commodity": "another"} for index in range(63)]
    report, proposal = rare_ship_plan._nearby_extension(
        conn,
        _hint(OriginHint(12, "syntheticrare", 3)),
        at=NOW.isoformat(),
        now=NOW,
        system_address=1,
        target={"x": 0, "y": 0, "z": 0},
        selection=market_selection.Snapshot({}, revision=0),
        context=rare_ship_plan._session_planning_context(selected()),
        capacity=20,
        rules=RULES,
        menu={},
        buyers=buyers,
        evidence={},
        inherited_usage=RarityReadUsage(),
        proposal_count=0,
        future=False,
        checkpoint=None,
        strict_sql_errors=False,
    )
    assert report["status"] == "added" and proposal is not None
    assert proposal["sale_market_id"] == 10
    assert report["buyer_targets_examined"] == 1 and report["buyer_targets_skipped_limit"] == 1
    assert report["buyer_target_limit_reached"] is False and report["buyer_coverage_partial"] is True


def test_target_station_sentinel_reports_partial_buyer_scope(conn):
    fixture(conn)
    _old_origin(conn)
    for market in range(20, 36):
        station(conn, market, 1, "Target")
    report, proposal = rare_ship_plan._nearby_extension(
        conn,
        _hint(OriginHint(12, "syntheticrare", 3)),
        at=NOW.isoformat(),
        now=NOW,
        system_address=1,
        target={"x": 0, "y": 0, "z": 0},
        selection=market_selection.Snapshot({}, revision=0),
        context=rare_ship_plan._session_planning_context(selected()),
        capacity=20,
        rules=RULES,
        menu={},
        buyers=[],
        evidence={},
        inherited_usage=RarityReadUsage(),
        proposal_count=0,
        future=False,
        checkpoint=None,
        strict_sql_errors=False,
    )
    assert report["status"] == "added" and proposal is not None
    assert report["buyer_targets_examined"] == 16 and report["buyer_targets_skipped_limit"] == 0
    assert report["buyer_target_limit_reached"] is True and report["buyer_coverage_partial"] is True


def test_market65_and_ninth_origin_do_not_expand_discovery_or_evict_legacy(conn):
    fixture(conn)
    _old_origin(conn)
    for round_index in range(5):
        for index in range(64):
            market, address = 1000 + index, 2000 + index
            if round_index == 0:
                repo.upsert_system(conn, address, f"Synthetic {index}", 200 + index, 0, 0, AT)
                station(conn, market, address, f"Synthetic {index}")
            moment = (NOW - timedelta(minutes=10) + timedelta(seconds=round_index * 64 + index)).isoformat()
            capture(conn, market=market, name=f"Synthetic {index}", at=moment, stock=0, ask=0)
    reasons = []
    menu, usage, _refused = rare_ship_plan._discover_origins(conn, NOW.isoformat(), reasons)
    assert usage["anchors"] == RarityBudget().anchors
    assert len(menu["syntheticrare"]) == 8 and 12 not in menu["syntheticrare"]
    baseline = _plan(conn)
    extended = _plan(conn, _hint(OriginHint(12, "syntheticrare", 3)))
    assert extended["proposals"][: len(baseline["proposals"])] == baseline["proposals"]
    assert extended["coverage"] == baseline["coverage"]
    assert extended["nearby_extension"]["reason"] == "no_new_candidate"
    assert any(item["origin_market_id"] == 12 for item in baseline["proposals"])


def test_targeted_seventeenth_symbol_is_not_evicted_by_alphabetical_menu(conn):
    fixture(conn)
    _old_origin(conn, commodity="zrare")
    repo.record_market_observations(conn, 10, AT, None, "synthetic", [MarketItem("zrare", 500, 0, 100, 0)], None)
    for index in range(16):
        market, address = 1000 + index, 2000 + index
        repo.upsert_system(conn, address, f"Synthetic {index}", 200 + index, 0, 0, AT)
        station(conn, market, address, f"Synthetic {index}")
        capture(conn, market=market, name=f"Synthetic {index}", commodity=f"a{index:02d}", stock=0, ask=0)
    menu, _usage, _refused = rare_ship_plan._discover_origins(conn, NOW.isoformat(), [])
    assert len(menu) == 16 and "zrare" not in menu
    baseline = _plan(conn)
    result = _plan(conn, _hint(OriginHint(12, "zrare", 3)))
    assert [proposal["commodity"] for proposal in baseline["proposals"]].count("zrare") == 1, baseline
    assert result["proposals"] == baseline["proposals"]
    assert result["nearby_extension"]["reason"] == "no_new_candidate"


def test_engine_admits_only_same_physical_source_and_forbids_history(owner):
    engine, _settings, _requests = _prepare(owner)
    source = engine.rare_nearby_source()
    good = NearbyReference(1, source, 7, "synthetic-key", _hint(OriginHint(12, "syntheticrare", 3), source=source))
    common = {"request": ("synthetic",), "context_stamp": engine.rare_circuit_context_stamp}
    result = engine.rare_circuit_plan(1, nearby=good, **common)
    assert (result["nearby_epoch"], result["nearby_content_key"], result["nearby_admission"]) == (
        7,
        "synthetic-key",
        "compatible",
    )
    wrong = NearbyReference(1, (source[0], source[1], source[2] + 1, source[3]), 8, "bad", good.hint)
    mismatch = engine.rare_circuit_plan(1, nearby=wrong, **common)
    assert (mismatch["nearby_epoch"], mismatch["nearby_content_key"], mismatch["nearby_admission"]) == (
        8,
        "bad",
        "source_mismatch",
    )
    assert mismatch["plan"]["nearby_extension"]["reason"] == "source_mismatch"
    center = NearbyReference(2, source, 9, "bad-center", good.hint)
    result = engine.rare_circuit_plan(1, nearby=center, **common)
    assert (result["nearby_epoch"], result["nearby_content_key"], result["nearby_admission"]) == (
        9,
        "bad-center",
        "center_mismatch",
    )
    tombstone = NearbyReference(1, source, 10, None, None)
    result = engine.rare_circuit_plan(1, nearby=tombstone, **common)
    assert (result["nearby_epoch"], result["nearby_content_key"], result["nearby_admission"]) == (10, None, "empty")
    assert "nearby_extension" not in result["plan"]
    with pytest.raises(ValueError):
        engine.rare_circuit_plan(1, nearby=good, history_seed=_seed(), history_revision=1, **common)
