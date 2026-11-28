# SPDX-License-Identifier: GPL-3.0-or-later
"""Catalogue sellers remain dated, bounded and distinct from capture proofs."""

import sqlite3
from dataclasses import replace
from datetime import UTC, datetime
from threading import Event

import pytest

from emerit import rare_catalogue, rare_catalogue_sellers, rare_nearby, rare_nearby_registry
from emerit.market_facts import RarityBudget
from emerit.records import MarketItem
from emerit.storage import repo
from tests.test_rare_ship_plan import AT, capture, station

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)
SYMBOL = "soontillrelics"


def center(conn):
    repo.upsert_system(conn, 1, "Center", 0, 0, 0, AT)


def seller(conn, number, *, stock=50, at=AT, fixed=True, with_quote=True):
    address, market = 1000 + number, 1000 + number
    name = f"Seller {number}"
    repo.upsert_system(conn, address, name, float(number), 0, 0, AT)
    station(conn, market, address, name)
    repo.upsert_market(conn, market, name, f"Port {market}", False, AT, "synthetic")
    if fixed:
        conn.execute("UPDATE stations SET station_type='Coriolis' WHERE market_id=?", (market,))
    if with_quote:
        quote(conn, market, stock=stock, at=at)
    return market, name


def quote(conn, market, *, stock=50, at=AT, commodity=SYMBOL):
    conn.execute(
        "INSERT INTO market_observations(market_id,commodity,buy_price,supply,observed_at,"
        "last_confirmed_at,source,is_latest,change_kind) VALUES(?,?,?,?,?,?,'synthetic',1,'new')",
        (market, commodity, 100, stock, at, at),
    )


def search(conn):
    return rare_nearby.read(conn, rare_nearby.Request("Center", 200), now=NOW, include_catalogue=True)


def test_catalogue_search_cost_is_independent_of_ports_without_rare_quotes(conn):
    center(conn)
    seller(conn, 1)

    def measured():
        steps = 0

        def progress():
            nonlocal steps
            steps += 1
            return 0

        conn.set_progress_handler(progress, 50)
        try:
            result = rare_catalogue_sellers.collect(
                conn, center=(0, 0, 0), radius=700, now=NOW, checkpoint=lambda: None
            )
        finally:
            conn.set_progress_handler(None, 0)
        return result, steps

    original, cost = measured()
    for number in range(2, 502):
        market, _ = seller(conn, number, with_quote=False)
        quote(conn, market, commodity="gold")
    expanded, expanded_cost = measured()
    assert expanded == original
    assert len(expanded[0]) == 1
    assert expanded_cost <= cost + 4


def test_catalogue_discovers_65th_without_borrowing_the_capture_limit(conn):
    center(conn)
    for number in range(1, 66):
        seller(conn, number, stock=81 if number == 65 else 50)
    result = search(conn)
    assert result.offers == () and result.leads == ()  # legacy capture projection
    assert len(result.seller_offers) == 65
    first = result.seller_offers[0]
    assert (first.market_id, first.stock, first.rarity_origin, first.rarity_conflict) == (
        1065,
        81,
        "catalogue",
        "unchecked",
    )
    assert first.rarity_at is None and first.snapshot_ids == ()
    assert "catalogue_rarity_unchecked" in result.seller_reasons


def test_catalogue_65th_survives_real_capture_budget_without_changing_sheet_hints(conn):
    center(conn)
    for number in range(1, 65):
        market, name = seller(conn, number, with_quote=False)
        capture(conn, market=market, name=name, rare=True, stock=50, commodity=SYMBOL)
    seller(conn, 65, stock=81)
    result = search(conn)
    assert len(result.offers) == 64
    assert len(result.seller_offers) == 65
    assert (result.seller_offers[0].market_id, result.seller_offers[0].stock) == (1065, 81)
    assert result.seller_offers[0].rarity_conflict == "unchecked"
    received = replace(result, database_identity=("synthetic-path-token", 1, 2), database_generation=1)
    hint = rare_nearby_registry.project_result(received)
    assert len(hint.candidates) == 64
    assert all(item.market_id != 1065 for item in hint.candidates)


def test_zero_unknown_future_duplicate_and_mobility_remain_distinct(conn):
    center(conn)
    seller(conn, 1, stock=0)
    seller(conn, 2, stock=None)
    seller(conn, 3, stock=999, at="2026-09-15T00:00:00Z")
    market, _ = seller(conn, 4, stock=999)
    quote(conn, market, stock=9999)
    seller(conn, 5, stock=90, fixed=False)
    result = search(conn)
    assert result.seller_offers == ()
    found = {item.market_id: item for item in result.seller_leads}
    assert found[1001].stock == 0
    assert found[1002].stock is None
    assert found[1003].stock is None and found[1003].quote_at is None
    assert found[1004].stock is None and found[1004].quote_not_unique is True
    assert found[1004].confirmed_at is None
    assert found[1005].stock == 90 and found[1005].station_type is None
    assert {"catalogue_quote_conflict", "catalogue_mobility_unknown"} <= set(result.seller_reasons)


def test_unchanged_quote_keeps_its_own_date_and_reports_later_confirmation(conn):
    center(conn)
    market, _ = seller(conn, 1, stock=50)
    confirmed = "2026-09-14T19:00:00Z"
    conn.execute("BEGIN IMMEDIATE")
    try:
        inserted, repeated = repo.record_market_observations(
            conn, market, confirmed, None, "other_synthetic_source", [MarketItem(SYMBOL, None, 100, None, 50)], None
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    assert (inserted, repeated) == (0, 1)
    result = search(conn)
    item = result.seller_offers[0]
    assert (item.quote_at, item.confirmed_at, item.quote_source) == (AT, confirmed, "synthetic")


@pytest.mark.parametrize(
    ("confirmed", "expected"),
    [
        (AT, AT),
        ("2026-09-14T17:00:00Z", None),
        ("2026-09-15T00:00:00Z", None),
        ("not-a-date", None),
    ],
)
def test_invalid_or_contradictory_confirmation_is_not_fabricated(conn, confirmed, expected):
    center(conn)
    market, _ = seller(conn, 1)
    conn.execute("UPDATE market_observations SET last_confirmed_at=? WHERE market_id=?", (confirmed, market))
    assert search(conn).seller_offers[0].confirmed_at == expected


def test_capture_path_also_preserves_received_confirmation(conn):
    center(conn)
    market, name = seller(conn, 1, with_quote=False)
    capture(conn, market=market, name=name, rare=True, stock=90, commodity=SYMBOL)
    confirmed = "2026-09-14T19:00:00Z"
    conn.execute("UPDATE market_observations SET last_confirmed_at=? WHERE market_id=?", (confirmed, market))
    result = search(conn)
    assert result.offers[0].confirmed_at == confirmed
    assert result.seller_offers[0].confirmed_at == confirmed


def test_future_duplicate_and_unknown_mobility_cannot_displace_the_65th_seller(conn):
    center(conn)
    for number in range(1, 66):
        seller(conn, number, stock=81 if number == 65 else 50)
    seller(conn, 66, stock=9999, at="2026-09-15T00:00:00Z")
    market, _ = seller(conn, 67, stock=9999)
    quote(conn, market, stock=10000)
    seller(conn, 68, stock=9999, fixed=False)
    result = search(conn)
    assert (result.seller_offers[0].market_id, result.seller_offers[0].stock) == (1065, 81)
    leads = {item.market_id: item for item in result.seller_leads}
    assert leads[1066].quote_at is None and leads[1066].stock is None
    assert leads[1067].quote_not_unique and leads[1067].stock is None
    assert leads[1068].station_type is None


def test_result_cap_applies_after_validation_and_ranking(conn, monkeypatch):
    center(conn)
    seller(conn, 1, stock=50)
    seller(conn, 2, stock=81)
    seller(conn, 3, stock=60)
    seller(conn, 4, stock=9999, at="2026-09-15T00:00:00Z")
    monkeypatch.setattr(rare_nearby, "MAX_SELLER_RESULTS", 2)
    result = search(conn)
    assert [item.stock for item in result.seller_offers] == [81, 60]
    assert result.seller_leads[0].stock is None
    assert "catalogue_result_limit" in result.seller_reasons


@pytest.mark.parametrize("rarity", [False, True])
def test_explicit_capture_conflict_or_agreement_is_not_hidden_by_catalogue(conn, rarity):
    center(conn)
    market, name = seller(conn, 1, with_quote=False)
    capture(conn, market=market, name=name, rare=rarity, stock=90, commodity=SYMBOL)
    result = search(conn)
    if rarity:
        assert len(result.offers) == len(result.seller_offers) == 1
        assert result.seller_offers[0].rarity_origin == "both"
        assert result.seller_offers[0].rarity_conflict == "clear"
    else:
        assert not result.offers and not result.seller_leads
        assert len(result.seller_offers) == 1
        offered = result.seller_offers[0]
        assert offered.rarity_conflict == "conflict"
        assert (offered.contrary_market_id, offered.contrary_at) == (market, AT)
        assert "catalogue_rarity_conflict" in result.seller_reasons


def test_exhausted_capture_budget_never_claims_an_unchecked_conflict_is_absent(conn, monkeypatch):
    center(conn)
    first, first_name = seller(conn, 1, with_quote=False)
    capture(conn, market=first, name=first_name, rare=True, stock=50, commodity=SYMBOL)
    second, second_name = seller(conn, 2, with_quote=False)
    capture(conn, market=second, name=second_name, rare=False, stock=90, commodity=SYMBOL)
    monkeypatch.setattr(rare_nearby, "MAX_INSPECTED", 1)
    monkeypatch.setattr(rare_nearby, "RarityBudget", lambda: RarityBudget(anchors=2))
    result = search(conn)
    received = next(item for item in result.seller_offers if item.market_id == second)
    assert received.rarity_origin == "both" and received.rarity_market_id == first
    assert received.rarity_conflict == "unchecked"
    assert "catalogue_rarity_unchecked" in result.seller_reasons
    assert "market_limit" in result.reasons


def test_all_invalid_or_future_quotes_never_become_confirmed_offers(conn):
    center(conn)
    seller(conn, 1, stock=999, at="2026-09-15T00:00:00Z")
    seller(conn, 2, stock=99, at="2026-09-14")
    result = search(conn)
    assert result.seller_offers == ()
    assert len(result.seller_leads) == 2
    assert all(item.stock is None and item.quote_at is None for item in result.seller_leads)


@pytest.mark.parametrize("limit", ["MAX_ROWS", "MAX_MARKETS", "MAX_GROUPS"])
def test_work_limits_and_cancellation_never_publish_a_silent_prefix(conn, monkeypatch, limit):
    center(conn)
    seller(conn, 1)
    seller(conn, 2)
    monkeypatch.setattr(rare_catalogue_sellers, limit, 1)
    result = search(conn)
    assert result.seller_offers == () and result.seller_leads == ()
    assert result.seller_reasons == ("catalogue_scope_too_broad",)
    cancelled = Event()
    cancelled.set()
    with pytest.raises(rare_nearby.SearchFailure, match="^cancelled$"):
        rare_nearby.read(conn, rare_nearby.Request("Center", 200), now=NOW, cancel=cancelled, include_catalogue=True)


def test_real_5000_market_limit_refuses_one_more_without_returning_a_prefix(conn):
    center(conn)
    for number in range(1, 5002):
        seller(conn, number)
    conn.execute("UPDATE systems SET x=0 WHERE system_address>=1001")
    result = search(conn)
    assert result.seller_offers == () and result.seller_leads == ()
    assert result.seller_reasons == ("catalogue_scope_too_broad",)


def test_real_10000_group_limit_refuses_one_more_without_returning_a_prefix(conn):
    center(conn)
    other = next(symbol for symbol in rare_catalogue.symbols() if symbol != SYMBOL)
    third = next(symbol for symbol in rare_catalogue.symbols() if symbol not in {SYMBOL, other})
    for number in range(1, 5001):
        market, _ = seller(conn, number)
        quote(conn, market, commodity=other)
    quote(conn, 1001, commodity=third)
    conn.execute("UPDATE systems SET x=0 WHERE system_address>=1001")
    result = search(conn)
    assert result.seller_offers == () and result.seller_leads == ()
    assert result.seller_reasons == ("catalogue_scope_too_broad",)


def test_cancellation_during_catalogue_scan_propagates_and_releases_the_snapshot(conn, monkeypatch):
    center(conn)
    seller(conn, 1)
    seller(conn, 2)
    cancelled = Event()
    original = rare_nearby._known_fixed_type

    def stop_after_first(value):
        cancelled.set()
        return original(value)

    monkeypatch.setattr(rare_nearby, "_known_fixed_type", stop_after_first)
    with pytest.raises(rare_nearby.SearchFailure, match="^cancelled$"):
        rare_nearby.read(conn, rare_nearby.Request("Center", 200), now=NOW, cancel=cancelled, include_catalogue=True)
    assert conn.execute("SELECT count(*) FROM systems").fetchone()[0] == 3


def test_shared_deadline_during_catalogue_never_returns_a_prefix(conn, monkeypatch):
    center(conn)
    seller(conn, 1)
    clock = [0.0]

    def slow_scan(*_args, checkpoint, **_kwargs):
        clock[0] = 2.0
        checkpoint()
        pytest.fail("expired work produced a catalogue")

    monkeypatch.setattr(rare_catalogue_sellers, "collect", slow_scan)
    with pytest.raises(rare_nearby.NearbyDeadlineExceeded):
        rare_nearby.read(
            conn,
            rare_nearby.Request("Center", 200),
            now=NOW,
            time_budget_seconds=1,
            monotonic=lambda: clock[0],
            include_catalogue=True,
        )
    assert conn.execute("SELECT count(*) FROM systems").fetchone()[0] == 2


def test_default_reader_never_enters_catalogue_and_rejects_non_bool(conn, monkeypatch):
    center(conn)
    seller(conn, 1)
    monkeypatch.setattr(rare_catalogue_sellers, "collect", lambda *args, **kwargs: pytest.fail("catalogue entered"))
    legacy = rare_nearby.read(conn, rare_nearby.Request("Center", 200), now=NOW)
    assert legacy.seller_offers is None and legacy.seller_leads is None and not legacy.seller_reasons
    with pytest.raises(ValueError, match="Invalid catalogue option"):
        rare_nearby.read(conn, rare_nearby.Request("Center", 200), now=NOW, include_catalogue=1)


def test_catalogue_limit_preserves_legacy_projection_and_sheet_hint(conn, monkeypatch):
    center(conn)
    market, name = seller(conn, 1, with_quote=False)
    capture(conn, market=market, name=name, rare=True, stock=90, commodity=SYMBOL)
    seller(conn, 2)
    baseline = rare_nearby.read(conn, rare_nearby.Request("Center", 200), now=NOW)
    assert len(baseline.offers) == 1
    monkeypatch.setattr(rare_catalogue_sellers, "MAX_MARKETS", 1)
    limited = search(conn)
    assert limited.offers == baseline.offers and limited.leads == baseline.leads
    assert limited.seller_offers == baseline.offers and limited.seller_leads == baseline.leads
    assert limited.seller_reasons == ("catalogue_scope_too_broad",)
    identity = {"database_identity": ("synthetic", 1, 2), "database_generation": 1}
    assert rare_nearby_registry.project_result(replace(limited, **identity)) == rare_nearby_registry.project_result(
        replace(baseline, **identity)
    )


def test_closed_market_and_unknown_status_are_qualified_in_seller_projection(conn):
    center(conn)
    closed, name = seller(conn, 1, with_quote=False)
    capture(conn, market=closed, name=name, rare=True, stock=90, commodity=SYMBOL)
    conn.execute("UPDATE stations SET status='UnderRepairs',status_at=? WHERE market_id=?", (AT, closed))
    unknown, _ = seller(conn, 2, stock=80)
    result = search(conn)
    assert any(item.market_id == closed for item in result.offers)  # P0 unchanged
    closed_item = next(item for item in result.seller_leads if item.market_id == closed)
    assert closed_item.station_closed is True and closed_item.stock == 90
    unknown_item = next(item for item in result.seller_offers if item.market_id == unknown)
    assert unknown_item.station_closed is None and unknown_item.stock == 80


def test_missing_market_identity_remains_a_lead(conn):
    center(conn)
    market, _ = seller(conn, 1, stock=90)
    conn.execute("UPDATE markets SET station_name=NULL WHERE market_id=?", (market,))
    result = search(conn)
    assert not result.seller_offers
    assert result.seller_leads[0].stock == 90
    assert result.seller_leads[0].seller_identity_confirmed is False
    assert "catalogue_identity_unknown" in result.seller_reasons


def test_unexpected_catalogue_failure_is_not_absorbed(conn, monkeypatch):
    center(conn)

    def fail(*args, **kwargs):
        raise rare_nearby.SearchFailure("unexpected_source_failure")

    monkeypatch.setattr(rare_catalogue_sellers, "collect", fail)
    with pytest.raises(rare_nearby.SearchFailure, match="^unexpected_source_failure$"):
        search(conn)


def test_sql_corruption_during_catalogue_is_not_silenced(conn, monkeypatch):
    center(conn)

    def fail(*args, **kwargs):
        raise sqlite3.DatabaseError("synthetic database failure")

    monkeypatch.setattr(rare_catalogue_sellers, "collect", fail)
    with pytest.raises(sqlite3.DatabaseError, match="synthetic database failure"):
        search(conn)


def test_catalogue_station_statuses_are_not_fabricated(conn):
    center(conn)
    closed, _ = seller(conn, 1, stock=90)
    available, _ = seller(conn, 2, stock=80)
    unknown, _ = seller(conn, 3, stock=70)
    conn.execute("UPDATE stations SET status='UnderRepairs',status_at=? WHERE market_id=?", (AT, closed))
    conn.execute("UPDATE stations SET status='Normal',status_at=? WHERE market_id=?", (AT, available))
    received = search(conn)
    assert next(item for item in received.seller_leads if item.market_id == closed).station_closed is True
    assert next(item for item in received.seller_offers if item.market_id == available).station_closed is False
    assert next(item for item in received.seller_offers if item.market_id == unknown).station_closed is None


def test_closed_capture_is_a_lead_in_limited_seller_projection_but_p0_is_unchanged(conn, monkeypatch):
    center(conn)
    market, name = seller(conn, 1, with_quote=False)
    capture(conn, market=market, name=name, rare=True, stock=90, commodity=SYMBOL)
    conn.execute("UPDATE stations SET status='UnderRepairs',status_at=? WHERE market_id=?", (AT, market))
    seller(conn, 2)
    monkeypatch.setattr(rare_catalogue_sellers, "MAX_MARKETS", 1)
    result = search(conn)
    assert result.offers[0].station_closed is True and result.offers[0].kind == "offer"
    assert result.seller_offers == () and result.seller_leads[0].kind == "lead"
    assert result.seller_leads[0].station_closed is True and result.seller_leads[0].stock == 90
    assert result.seller_reasons == ("catalogue_scope_too_broad",)


def test_limited_fallback_reclassifies_before_applying_its_display_cap(conn, monkeypatch):
    center(conn)
    for number in range(1, 4):
        market, name = seller(conn, number, with_quote=False)
        capture(conn, market=market, name=name, rare=True, stock=50 + number, commodity=SYMBOL)
        conn.execute("UPDATE stations SET status='UnderRepairs',status_at=? WHERE market_id=?", (AT, market))
    seller(conn, 4)
    monkeypatch.setattr(rare_catalogue_sellers, "MAX_MARKETS", 1)
    monkeypatch.setattr(rare_nearby, "MAX_SELLER_RESULTS", 2)
    received = search(conn)
    assert len(received.offers) == 3
    assert not received.seller_offers
    assert [item.stock for item in received.seller_leads] == [53, 52]
    assert received.seller_reasons == ("catalogue_scope_too_broad", "catalogue_result_limit")


def test_capture_only_outside_catalogue_is_reclassified_when_closed(conn):
    center(conn)
    market, name = seller(conn, 1, with_quote=False)
    assert "syntheticrare" not in rare_catalogue.symbols()
    capture(conn, market=market, name=name, rare=True, stock=90, commodity="syntheticrare")
    conn.execute("UPDATE stations SET status='UnderRepairs',status_at=? WHERE market_id=?", (AT, market))
    result = search(conn)
    assert result.offers[0].kind == "offer" and result.offers[0].station_closed is True
    assert result.seller_offers == ()
    assert result.seller_leads[0].kind == "lead" and result.seller_leads[0].station_closed is True
    assert result.seller_leads[0].commodity == "syntheticrare"
