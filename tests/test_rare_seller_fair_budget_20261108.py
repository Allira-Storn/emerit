# SPDX-License-Identifier: GPL-3.0-or-later
"""Fairly budgeted seller forecasts use bounded synthetic market evidence."""

import hashlib
import io
import json
import sqlite3
import zlib
from dataclasses import replace

import pytest

from emerit import rare_buyer_discovery
from emerit.journal.market_snapshot import rarity_items
from emerit.market_facts import (
    MarketRarityEvidence,
    MarketRarityReader,
    RarityBudget,
    RarityObservation,
    RarityReadUsage,
    SnapshotReference,
)
from emerit.rare_ship_plan import _fact
from tests.test_rare_buyer_discovery import buyer_db as buyer_db
from tests.test_rare_buyer_discovery import run as discover
from tests.test_rare_catalogue_plan import AT, port, quote
from tests.test_rare_seller_batch_20261108 import listing, read, request
from tests.test_rare_ship_plan import capture


def crowded_market(conn):
    """Sixteen sellers, each with a captured rare, and 32 local sale quotes."""
    for market in range(2000, 2016):
        port(conn, market, 2)
        conn.execute("UPDATE stations SET station_type='Coriolis', star_system='Origin' WHERE market_id=?", (market,))
        capture(conn, market=market, name="Origin", commodity="soontillrelics", at=AT)
    for market in range(3000, 3032):
        port(conn, market, 1)
        conn.execute(
            "UPDATE stations SET station_type='Coriolis', star_system='Destination' WHERE market_id=?", (market,)
        )
        quote(conn, market, stock=0, ask=0, bid=900 + market, demand=100)
    near = listing(conn)
    offers = tuple(item for item in near.seller_offers if 2000 <= item.market_id < 2016)
    assert len(offers) == 16
    return near, offers


def test_sixteen_sellers_get_a_bounded_purchase_opportunity(buyer_db, monkeypatch):
    conn, _ = buyer_db
    near, offers = crowded_market(conn)
    calls = []
    original = rare_buyer_discovery.read

    def observe(*args, **kwargs):
        result = original(*args, **kwargs)
        calls.append((kwargs["purchase"]["market_id"], result))
        return result

    monkeypatch.setattr(rare_buyer_discovery, "read", observe)
    report = read(conn, request(near, offers))
    assert len(report["rows"]) == 16
    assert [market for market, _ in calls] == [item.market_id for item in offers]
    assert all(result["purchase"] is not None for _, result in calls)
    for row in report["rows"]:
        coverage = row["coverage"]
        evaluated = coverage.get("eligible_evaluated", 0)
        admitted = coverage.get("eligible_admitted", 0)
        assert 0 <= evaluated <= admitted <= 32


def test_one_selected_small_seller_remains_selectable(buyer_db):
    conn, _ = buyer_db
    conn.execute("UPDATE market_observations SET supply=50 WHERE market_id=20 AND is_latest=1")
    near = listing(conn)
    item = next(value for value in near.seller_offers if value.market_id == 20)
    # The selected object must match the quote snapshot exactly.
    row = read(conn, request(near, [item], mode="selected_row"))["rows"][0]
    assert row["status"] == "estimated" and row["rate"] > 0
    assert row["best"]["offer"]["port"]["market_id"] == 10


def test_unknown_powerplay_remains_unknown_not_zero(buyer_db):
    conn, _ = buyer_db
    near = listing(conn)
    item = next(value for value in near.seller_offers if value.market_id == 20)
    conn.execute("UPDATE systems SET controlling_power=NULL,powerplay_state=NULL WHERE system_address=1")
    row = read(conn, request(near, [item], mode="selected_row"))["rows"][0]
    assert row["reason"] == "buyer_eligibility_unknown"
    assert row["rate"] is None and row["best"] is None


@pytest.mark.parametrize("slots", [1, 2, 16])
def test_each_share_uses_remaining_global_resources_and_charges_actual_usage(slots):
    total = RarityBudget(anchors=32, payloads=16, compressed_bytes=160, decompressed_bytes=80)
    parent = rare_buyer_discovery.SharedRarityBudget(limit=total, strict_probe=True)
    child = parent.share(slots)
    allowed = child.remaining()
    assert allowed.anchors == 32 // slots
    assert allowed.payloads == 16 // slots
    assert allowed.compressed_bytes == 160 // slots
    assert allowed.decompressed_bytes == max(0, 80 // slots - 1)
    actual = RarityReadUsage(anchors=1, payloads=1, compressed_reserved=1, decompressed_bytes=1)
    child.charge(actual)
    assert (parent.anchors_used, parent.payloads_used, parent.compressed_used, parent.decompressed_used) == (1, 1, 1, 1)
    assert (child.anchors_used, child.payloads_used, child.compressed_used, child.decompressed_used) == (1, 1, 1, 1)
    successor = parent.share(slots)
    assert successor.remaining().anchors == 31 // slots
    assert successor.remaining().decompressed_bytes == max(0, 79 // slots - 1)


@pytest.mark.parametrize("dimension", ["anchors", "payloads", "compressed_bytes", "decompressed_bytes"])
@pytest.mark.parametrize("limit", [0, 1])
def test_small_resource_shares_are_never_raised(dimension, limit):
    budget = replace(RarityBudget(), **{dimension: limit})
    parent = rare_buyer_discovery.SharedRarityBudget(limit=budget, strict_probe=True)
    part = parent.share(2).remaining()
    assert getattr(part, dimension) == 0
    assert not (parent.anchors_used or parent.payloads_used or parent.compressed_used or parent.decompressed_used)


def test_opt_in_purchase_anchor_precedes_newer_buyer_but_default_stays_temporal():
    class Source:
        def __init__(self):
            self.markets = []

        def neighbors(self, market, _at):
            self.markets.append(market)
            return ()

    old = _fact(1, {"market_id": 20, "commodity": "soontillrelics"}, "2026-11-06T06:00:00Z")
    newer = _fact(2, {"market_id": 10, "commodity": "soontillrelics"}, AT)
    original = Source()
    received = MarketRarityReader(original, rarity_items).resolve_many([old, newer], budget=RarityBudget(anchors=1))
    assert original.markets == [10] and received[0].rarity.status == "budget_exhausted"
    prioritized = Source()
    received = MarketRarityReader(prioritized, rarity_items).resolve_many(
        [old, newer], budget=RarityBudget(anchors=1), priority_order=True
    )
    assert prioritized.markets == [20] and received[1].rarity.status == "budget_exhausted"


def test_oversized_payload_probe_byte_is_counted_once_in_each_slice_and_global():
    raw = json.dumps({"MarketID": 20, "timestamp": AT, "Items": [], "padding": "x" * 100}).encode()
    packed = zlib.compress(raw)
    ref = SnapshotReference(1, 20, AT, hashlib.sha256(raw).hexdigest(), len(packed))

    class Handle(io.BytesIO):
        def __len__(self):
            return len(packed)

    class Source:
        def neighbors(self, *_args):
            return ((ref,),)

        def open_payload(self, _identity):
            return Handle(packed)

    fact = _fact(1, {"market_id": 20, "commodity": "soontillrelics"}, AT)
    shared = rare_buyer_discovery.SharedRarityBudget(limit=RarityBudget(decompressed_bytes=20), strict_probe=True)
    for remaining_slots in (2, 1):
        child = shared.share(remaining_slots)
        reader = MarketRarityReader(Source(), rarity_items)
        try:
            result = reader.resolve_many([fact], budget=child.remaining(), priority_order=True)
        finally:
            child.charge(reader.usage)
        assert result[0].rarity.status == "budget_exhausted"
        assert reader.usage.decompressed_bytes == 10
    assert shared.decompressed_used == 20 and shared.remaining().decompressed_bytes == 0
    assert shared.anchors_used == shared.payloads_used == 2
    assert shared.compressed_used == 2 * len(packed)


def test_conflicting_buyer_with_incomplete_captures_keeps_the_catalogue_offer_and_notes_partial_evidence(
    buyer_db, monkeypatch
):
    from tests.test_rare_origin_window_20261104 import _snapshot

    conn, _ = buyer_db
    _snapshot(conn, 10, AT, entries=[{"Name": "soontillrelics", "Rare": True}], nonce=1)

    def conflicting(_reader, facts, **_kwargs):
        purchase = MarketRarityEvidence(value=True, status="explicit", relation="at_or_before")
        first = RarityObservation(1, "a" * 64, AT, "at_or_before", None, "budget_exhausted")
        second = RarityObservation(2, "b" * 64, AT, "at_or_before", None, "budget_exhausted")
        rare = RarityObservation(3, "c" * 64, AT, "at_or_before", True, "explicit")
        ordinary = RarityObservation(4, "d" * 64, AT, "at_or_before", False, "explicit")
        conflict = MarketRarityEvidence(value=None, status="conflict", observations=(rare, ordinary, first, second))
        return (replace(facts[0], rarity=purchase), replace(facts[1], rarity=conflict))

    monkeypatch.setattr(rare_buyer_discovery.MarketRarityReader, "resolve_many", conflicting)
    report = discover(buyer_db, priority_order=True, include_all_admitted=True)
    assert report["purchase"]["commodity_identity"]["conflicting_market_id"] == 10
    assert [offer["port"]["market_id"] for offer in report["offers"]] == [10]
    assert report["coverage"]["buyer_budget_unverified"] == 0
    assert report["coverage"]["identity_search_limited"]


@pytest.mark.parametrize("failure", [RuntimeError("cancelled"), sqlite3.OperationalError("synthetic SQL")])
def test_failing_owner_charges_global_and_seller_once_before_propagating(buyer_db, monkeypatch, failure):
    parent = rare_buyer_discovery.SharedRarityBudget(
        limit=RarityBudget(anchors=4, payloads=4, compressed_bytes=20, decompressed_bytes=20), strict_probe=True
    )
    child = parent.share(2)

    def failing(reader, *_args, **_kwargs):
        reader.usage = RarityReadUsage(anchors=1, payloads=1, compressed_reserved=4, decompressed_bytes=3)
        raise failure

    monkeypatch.setattr(rare_buyer_discovery.MarketRarityReader, "resolve_many", failing)
    with pytest.raises(type(failure)):
        discover(buyer_db, priority_order=True, rarity_budget=child)
    assert (child.anchors_used, child.payloads_used, child.compressed_used, child.decompressed_used) == (1, 1, 4, 3)
    assert (parent.anchors_used, parent.payloads_used, parent.compressed_used, parent.decompressed_used) == (1, 1, 4, 3)
    assert parent.remaining().decompressed_bytes == 16
