# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Synthetic discovery windows and buyer-proof admission for rare loops."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from emerit import rare_ship_plan
from emerit.journal.market_snapshot import snapshot_ops
from emerit.market_facts import MarketRarityEvidence, MarketRarityReader, RarityBudget
from emerit.powerplay import iso_utc
from emerit.storage import repo
from tests.test_rare_ship_plan import AT, NOW, run
from tests.test_rare_ship_plan import fixture as market_fixture


def _snapshot(conn, market: int, at: str, *, entries: list[dict], nonce: int) -> None:
    """Insert a synthetic native capture without updating any quotation."""
    data = {
        "timestamp": at,
        "MarketID": market,
        "StationName": f"Port {market}",
        "StarSystem": "Target" if market == 10 else "Origin" if market == 11 else "Other",
        "StationType": "Coriolis",
        "Items": entries,
        "SyntheticNonce": nonce,
    }
    raw = json.dumps(data).encode()
    operation, arguments = snapshot_ops(raw, data, "synthetic", None)[0]
    operation(conn, *arguments)


def _other_capture(conn, index: int, *, market: int = 22) -> None:
    instant = datetime(2026, 9, 14, 18, tzinfo=UTC) + timedelta(seconds=index + 1)
    _snapshot(conn, market, iso_utc(instant), entries=[{"Name": "ordinary", "Rare": False}], nonce=index)


def _one_proposal(result):
    assert len(result["proposals"]) == 1
    proposal = result["proposals"][0]
    assert proposal["commodity"] == "syntheticrare" and proposal["origin_market_id"] == 11
    assert (proposal["ask"], proposal["bid"], proposal["stock"]) == (100, 500, 30)
    assert proposal["rarity_at"] == AT and proposal["purchase_price_at"] == AT
    return proposal


def test_65_repeated_other_captures_do_not_hide_real_proposal(conn):
    market_fixture(conn)
    for index in range(65):
        _other_capture(conn, index)
    result = run(conn)
    proposal = _one_proposal(result)
    assert proposal["rarity_snapshot_ids"] and proposal["rarity_sha256s"]
    assert "snapshot_window_limit" not in result["reasons"]


def test_future_symbols_cannot_displace_current_real_proposal(conn):
    market_fixture(conn)
    entries = [{"Name": f"aa{index:02d}", "Rare": True} for index in range(16)]
    _snapshot(conn, 22, "2026-09-14T21:00:00Z", entries=entries, nonce=1)
    result = run(conn)
    _one_proposal(result)
    assert "commodity_limit" not in result["reasons"]


def test_future_only_capture_marks_partial_coverage_even_when_result_exists(conn):
    market_fixture(conn)
    _snapshot(
        conn,
        22,
        "2026-09-14T21:00:00Z",
        entries=[{"Name": "futureonly", "Rare": True}],
        nonce=2,
    )
    result = run(conn)
    _one_proposal(result)
    assert "snapshot_future_excluded" in result["reasons"]
    assert result["coverage"]["complete"] is False


def test_invalid_p0_payload_marks_partial_coverage_even_when_result_exists(conn):
    market_fixture(conn)
    conn.execute(
        "INSERT INTO market_snapshots(market_id,captured_at,sha256,item_count,payload_zlib,trigger,ingested_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (22, AT, "synthetic-invalid-payload", 1, b"not-zlib", "test", AT),
    )
    result = run(conn)
    _one_proposal(result)
    assert "snapshot_payload_invalid" in result["reasons"]
    assert result["coverage"]["complete"] is False


def test_discovery_p0_budget_exhaustion_is_partial_and_not_an_absence(conn, monkeypatch):
    market_fixture(conn)
    monkeypatch.setattr(rare_ship_plan, "RarityBudget", lambda: RarityBudget(payloads=0))
    result = run(conn)
    assert result["status"] == "unknown" and result["proposals"] == []
    assert "discovery_rarity_budget_exhausted" in result["reasons"]
    assert result["coverage"]["complete"] is False


def test_real_p0_decodes_old_market_order_before_wider_window_addition(conn, monkeypatch):
    # Descending capture insertion order: A, B, 62 more A, then C. P0 used to
    # reverse the unique legacy list [A, B]; the newly discovered C comes last.
    _snapshot(conn, 300, "2026-09-14T18:04:00Z", entries=[{"Name": "rarec", "Rare": True}], nonce=1)
    for index in range(62):
        instant = datetime(2026, 9, 14, 18, tzinfo=UTC) + timedelta(seconds=index)
        _snapshot(conn, 100, iso_utc(instant), entries=[{"Name": "rarea", "Rare": True}], nonce=index)
    _snapshot(conn, 200, "2026-09-14T18:02:00Z", entries=[{"Name": "rareb", "Rare": True}], nonce=2)
    _snapshot(conn, 100, "2026-09-14T18:03:00Z", entries=[{"Name": "rarea", "Rare": True}], nonce=99)
    anchor_order, opened_markets = [], []
    original = repo.MarketSnapshotSource

    class ObservedSource(original):
        def neighbors(self, market_id, at):
            anchor_order.append(market_id)
            return super().neighbors(market_id, at)

        def open_payload(self, snapshot_id):
            row = self.conn.execute("SELECT market_id FROM market_snapshots WHERE snapshot_id=?", (snapshot_id,))
            opened_markets.append(row.fetchone()[0])
            return super().open_payload(snapshot_id)

    monkeypatch.setattr(repo, "MarketSnapshotSource", ObservedSource)
    monkeypatch.setattr(rare_ship_plan, "RarityBudget", lambda: RarityBudget(payloads=2))
    reasons: list[str] = []
    menu, usage, _refused = rare_ship_plan._discover_origins(conn, iso_utc(NOW), reasons)
    assert anchor_order[:3] == [200, 100, 300]
    assert len(anchor_order) <= RarityBudget().anchors and set(anchor_order[3:]) == {100}
    assert opened_markets == [200, 100] and usage["payloads"] == 2
    assert set(menu) == {"rarea", "rareb"}
    assert "discovery_rarity_budget_exhausted" in reasons


@pytest.mark.parametrize("total,truncated", [(256, False), (257, True)])
def test_capture_window_sentinel_preserves_qualified_coverage(conn, total, truncated):
    market_fixture(conn)
    for index in range(total - 1):
        _other_capture(conn, index)
    result = run(conn)
    assert ("snapshot_window_limit" in result["reasons"]) is truncated
    if truncated:
        assert result["coverage"]["complete"] is False
        assert result["proposals"] == []  # The only proven origin is outside the bounded window.
    else:
        _one_proposal(result)


@pytest.mark.parametrize("total,truncated", [(64, False), (65, True)])
def test_distinct_market_sentinel_is_not_the_capture_sentinel(conn, total, truncated):
    market_fixture(conn)
    for index in range(total - 1):
        _other_capture(conn, index, market=100 + index)
    reasons: list[str] = []
    _menu, usage, _refused = rare_ship_plan._discover_origins(conn, iso_utc(NOW), reasons)
    assert ("snapshot_market_limit" in reasons) is truncated
    assert "snapshot_window_limit" not in reasons
    assert usage["anchors"] == 64


def test_future_capture_does_not_hide_same_market_past_outside_window(conn):
    market_fixture(conn)
    for index in range(256):
        _other_capture(conn, index)
    _snapshot(
        conn,
        11,
        "2026-09-14T21:00:00Z",
        entries=[{"Name": "syntheticrare", "Rare": True}],
        nonce=999,
    )
    result = run(conn)
    _one_proposal(result)
    assert "snapshot_window_limit" in result["reasons"] and result["coverage"]["complete"] is False


def test_invalid_market_identity_is_not_selected_or_hidden(conn):
    market_fixture(conn)
    conn.execute(
        "INSERT INTO market_snapshots(market_id,captured_at,sha256,item_count,payload_zlib,trigger,ingested_at)"
        " VALUES (?,?,?,?,?,?,?)",
        ("not-an-integer", AT, "synthetic-invalid-id", 0, b"synthetic", "test", AT),
    )
    result = run(conn)
    _one_proposal(result)
    assert "snapshot_market_identity_invalid" in result["reasons"]
    assert result["coverage"]["complete"] is False


def test_real_p0_budget_reads_buyer_before_origin(conn, monkeypatch):
    market_fixture(conn)
    _snapshot(conn, 10, AT, entries=[{"Name": "syntheticrare", "Rare": False}], nonce=3)
    observed = []

    class ObservedReader(MarketRarityReader):
        def resolve_many(self, facts, *, budget):
            result = super().resolve_many(facts, budget=budget)
            observed.append(result)
            return result

    calls = []

    def budget():
        calls.append(True)
        return RarityBudget(payloads=1) if len(calls) == 2 else RarityBudget()

    monkeypatch.setattr(rare_ship_plan, "MarketRarityReader", ObservedReader)
    monkeypatch.setattr(rare_ship_plan, "RarityBudget", budget)
    result = run(conn)
    by_market = {fact.market_id: fact for fact in observed[1]}
    assert by_market[10].event_id > by_market[11].event_id
    assert by_market[10].rarity.status == "explicit" and by_market[10].rarity.value is False
    assert by_market[11].rarity.status == "budget_exhausted"
    assert result["proposals"] == [] and result["coverage"]["complete"] is False


def test_buyer_missing_proof_is_distinct_from_budget_exhaustion(conn, monkeypatch):
    market_fixture(conn)
    _one_proposal(run(conn))  # Buyer has no snapshot; missing is not a false assertion.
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
    original_buyer = next(fact for fact in observed[1] if fact.market_id == 10)
    assert original_buyer.rarity.value is None and original_buyer.rarity.status != "budget_exhausted"
    assert _one_proposal(result)["profit_credits"] == 8000
    assert "buyer_rarity_budget_exhausted" in result["reasons"] and result["coverage"]["complete"] is False
