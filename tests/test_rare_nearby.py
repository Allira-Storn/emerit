# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Dated local rare-offer searches on synthetic market observations."""

from __future__ import annotations

import hashlib
import json
import zlib
from datetime import UTC, datetime
from threading import Event

import pytest

from emerit import rare_nearby
from emerit.journal.market_snapshot import snapshot_ops
from emerit.market_facts import RarityBudget
from emerit.records import MarketSnapshot
from emerit.storage import repo
from tests.test_rare_ship_plan import AT, capture, station

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)


def _fixed_station(conn, market, address, name):
    station(conn, market, address, name)
    conn.execute("UPDATE stations SET station_type='Coriolis' WHERE market_id=?", (market,))


def _site(conn, *, market=11, x=3, rare=True, stock=30, ask=100, at=AT):
    repo.upsert_system(conn, 1, "Center", 0, 0, 0, AT)
    repo.upsert_system(conn, 2, "Origin", x, 4, 0, AT)
    _fixed_station(conn, market, 2, "Origin")
    capture(conn, market=market, name="Origin", rare=rare, stock=stock, ask=ask, at=at)


def _search(conn, radius=5):
    return rare_nearby.read(conn, rare_nearby.Request("Center", radius), now=NOW)


def _capture_with_credible_metadata(
    conn, *, at, system="Origin", station_type="Coriolis", metadata_type="Coriolis", include_rare=True
):
    item = {"Name": "syntheticrare"}
    if include_rare:
        item["Rare"] = True
    data = {
        "timestamp": at,
        "MarketID": 11,
        "StarSystem": system,
        "StationName": "Port 11",
        "StationType": station_type,
        "Items": [item],
    }
    raw = json.dumps(data).encode()
    record = MarketSnapshot(
        11,
        "Port 11",
        "Origin",
        metadata_type,
        at,
        None,
        hashlib.sha256(raw).hexdigest(),
        1,
        zlib.compress(raw),
        "synthetic",
    )
    assert repo.insert_market_snapshot(conn, record)


def test_offer_is_bounded_dated_local_evidence(conn):
    _site(conn)
    result = _search(conn)
    assert len(result.offers) == 1 and not result.leads
    assert result.center_coordinates == (0, 0, 0)
    offer = result.offers[0]
    assert (offer.system, offer.station, offer.market_id, offer.distance) == ("Origin", "Port 11", 11, 5)
    assert offer.coordinates == (3, 4, 0)
    assert (offer.price, offer.stock, offer.quote_at, offer.rarity_at) == (100, 30, AT, AT)
    assert offer.coordinates_at is None
    assert offer.snapshot_ids and offer.snapshot_hashes
    assert "local_snapshots_only" in result.reasons


def test_zero_stock_stays_a_dated_lead(conn):
    _site(conn)
    capture(conn, stock=0, at="2026-09-14T19:00:00Z")
    result = _search(conn)
    assert not result.offers and len(result.leads) == 1
    assert result.leads[0].stock == 0


@pytest.mark.parametrize("rare", [False, None, 1, "true"])
def test_only_strict_true_can_establish_rare(conn, rare):
    _site(conn, rare=rare)
    result = _search(conn)
    assert not result.offers and not result.leads


def test_radius_excludes_market_just_outside_sphere(conn):
    _site(conn)
    assert not _search(conn, radius=4.999).offers


def test_market_sentinel_refuses_instead_of_silently_truncating(conn, monkeypatch):
    _site(conn)
    _fixed_station(conn, 12, 2, "Origin")
    capture(conn, market=12, name="Origin")
    monkeypatch.setattr(rare_nearby, "MAX_MARKETS", 1)
    with pytest.raises(rare_nearby.SearchFailure, match="radius_too_broad"):
        _search(conn)


def test_inspection_cap_is_visible_and_stable(conn, monkeypatch):
    _site(conn)
    _fixed_station(conn, 12, 2, "Origin")
    capture(conn, market=12, name="Origin")
    monkeypatch.setattr(rare_nearby, "MAX_INSPECTED", 1)
    result = _search(conn)
    assert result.markets_seen == 2 and result.markets_inspected == 1
    assert "market_limit" in result.reasons
    assert [item.market_id for item in result.offers] == [11]


def test_candidate_pair_cap_prioritizes_first_nearest_market(conn, monkeypatch):
    _site(conn)
    _fixed_station(conn, 12, 2, "Origin")
    capture(conn, market=12, name="Origin")
    monkeypatch.setattr(rare_nearby, "MAX_PAIRS", 1)
    result = _search(conn)
    assert result.candidate_pairs == 1 and "pair_limit" in result.reasons
    assert [item.market_id for item in result.offers] == [11]


def test_future_capture_cannot_fill_menu_before_valid_capture(conn, monkeypatch):
    _site(conn, at="2026-09-15T00:00:00Z")
    _fixed_station(conn, 12, 2, "Origin")
    capture(conn, market=12, name="Origin")
    monkeypatch.setattr(rare_nearby, "MAX_PAIRS", 1)
    result = _search(conn)
    assert [item.market_id for item in result.offers] == [12]
    assert "pair_limit" not in result.reasons


@pytest.mark.parametrize(
    "system,station_type,metadata_type",
    [
        ("Elsewhere", "Coriolis", "Coriolis"),
        ("Origin", "FleetCarrier", "Coriolis"),
        ("Origin", "Coriolis", "FleetCarrier"),
    ],
)
def test_proof_payload_identity_and_type_cannot_be_replaced_by_metadata(conn, system, station_type, metadata_type):
    _site(conn)
    _capture_with_credible_metadata(
        conn, at="2026-09-14T17:00:00Z", system=system, station_type=station_type, metadata_type=metadata_type
    )
    conn.execute("UPDATE market_observations SET observed_at='2026-09-14T17:30:00Z' WHERE market_id=11")
    result = _search(conn)
    assert not result.offers and not result.leads
    assert set(result.reasons) & {"capture_identity_conflict", "station_mobility_unknown"}


@pytest.mark.parametrize(
    "system,station_type,metadata_type",
    [
        ("Elsewhere", "Coriolis", "Coriolis"),
        ("Origin", "FleetCarrier", "Coriolis"),
        ("Origin", "Coriolis", "FleetCarrier"),
    ],
)
def test_conflicting_after_neighbor_cannot_admit_earlier_rare_quote(conn, system, station_type, metadata_type):
    _site(conn, at="2026-09-14T19:00:00Z")
    _capture_with_credible_metadata(conn, at="2026-09-14T17:00:00Z")
    _capture_with_credible_metadata(
        conn, at="2026-09-14T18:00:00Z", system=system, station_type=station_type, metadata_type=metadata_type
    )
    conn.execute("UPDATE market_observations SET observed_at='2026-09-14T17:30:00Z' WHERE market_id=11")
    result = _search(conn)
    assert not result.offers and not result.leads
    assert set(result.reasons) & {"capture_identity_conflict", "station_mobility_unknown"}


def test_after_neighbor_missing_rare_is_not_a_location_conflict(conn):
    _site(conn, at="2026-09-14T19:00:00Z")
    _capture_with_credible_metadata(conn, at="2026-09-14T17:00:00Z")
    _capture_with_credible_metadata(conn, at="2026-09-14T18:00:00Z", include_rare=False)
    conn.execute("UPDATE market_observations SET observed_at='2026-09-14T17:30:00Z' WHERE market_id=11")
    result = _search(conn)
    assert [item.market_id for item in result.offers] == [11]
    assert "rarity_incomplete" in result.reasons


def test_unreadable_after_neighbor_still_exposes_mobile_metadata(conn):
    _site(conn, at="2026-09-14T19:00:00Z")
    _capture_with_credible_metadata(conn, at="2026-09-14T17:00:00Z")
    _capture_with_credible_metadata(conn, at="2026-09-14T18:00:00Z", metadata_type="FleetCarrier")
    conn.execute("UPDATE market_snapshots SET sha256=? WHERE captured_at=?", ("0" * 64, "2026-09-14T18:00:00Z"))
    conn.execute("UPDATE market_observations SET observed_at='2026-09-14T17:30:00Z' WHERE market_id=11")
    result = _search(conn)
    assert not result.offers and not result.leads
    assert "station_mobility_unknown" in result.reasons


def test_future_mobile_neighbor_is_not_admitted_and_still_blocks_its_proof(conn):
    _site(conn, at="2026-09-14T17:00:00Z")
    _capture_with_credible_metadata(conn, at="2026-09-15T00:00:00Z", station_type="FleetCarrier")
    conn.execute("UPDATE market_observations SET observed_at='2026-09-14T17:30:00Z' WHERE market_id=11")
    result = _search(conn)
    assert not result.offers and not result.leads
    assert "station_mobility_unknown" in result.reasons


@pytest.mark.parametrize("mobile_in", ["payload", "metadata"])
def test_explicit_mobile_neighbor_is_not_hidden_by_other_invalid_metadata(conn, mobile_in):
    _site(conn, at="2026-09-14T19:00:00Z")
    _capture_with_credible_metadata(conn, at="2026-09-14T17:00:00Z")
    _capture_with_credible_metadata(conn, at="2026-09-14T18:00:00Z", metadata_type=b"invalid")
    _capture_with_credible_metadata(
        conn,
        at="2026-09-14T18:00:00Z",
        station_type="FleetCarrier" if mobile_in == "payload" else "Orbis",
        metadata_type="Coriolis" if mobile_in == "payload" else "FleetCarrier",
    )
    conn.execute("UPDATE market_observations SET observed_at='2026-09-14T17:30:00Z' WHERE market_id=11")
    result = _search(conn)
    assert not result.offers and not result.leads
    assert "station_mobility_unknown" in result.reasons


def test_mobile_metadata_is_seen_even_if_neighbor_payload_omits_system(conn):
    _site(conn, at="2026-09-14T19:00:00Z")
    _capture_with_credible_metadata(conn, at="2026-09-14T17:00:00Z")
    _capture_with_credible_metadata(conn, at="2026-09-14T18:00:00Z", system=None, metadata_type="FleetCarrier")
    conn.execute("UPDATE market_observations SET observed_at='2026-09-14T17:30:00Z' WHERE market_id=11")
    result = _search(conn)
    assert not result.offers and not result.leads
    assert "station_mobility_unknown" in result.reasons


def test_no_market_row_does_not_hide_a_station_proven_fixed_by_capture(conn):
    _site(conn)
    conn.execute("DELETE FROM markets WHERE market_id=11")
    result = _search(conn)
    assert [item.market_id for item in result.offers] == [11]


@pytest.mark.parametrize("with_market", [True, False])
def test_market_json_without_station_type_uses_separate_fixed_station(conn, with_market):
    repo.upsert_system(conn, 1, "Center", 0, 0, 0, AT)
    repo.upsert_system(conn, 2, "Ngurii", 3, 4, 0, AT)
    _fixed_station(conn, 11, 2, "Ngurii")
    data = {
        "timestamp": AT,
        "event": "Market",
        "MarketID": 11,
        "StarSystem": "Ngurii",
        "StationName": "Port 11",
        "Items": [{"Name": "$SoontillRelics_Name;", "Rare": True, "Stock": 80, "BuyPrice": 17000}],
    }
    for operation, arguments in snapshot_ops(json.dumps(data).encode(), data, "synthetic", None):
        operation(conn, *arguments)
    if not with_market:
        conn.execute("DELETE FROM markets WHERE market_id=11")
    result = _search(conn)
    assert len(result.offers) == 1
    assert (result.offers[0].system, result.offers[0].commodity, result.offers[0].price, result.offers[0].stock) == (
        "Ngurii",
        "soontillrelics",
        17000,
        80,
    )


def test_payload_type_cannot_replace_an_unknown_station_type(conn):
    _site(conn)
    conn.execute("UPDATE stations SET station_type=NULL WHERE market_id=11")
    result = _search(conn)
    assert not result.offers and not result.leads
    assert "station_mobility_unknown" in result.reasons


def test_discovery_does_not_admit_mobile_metadata_with_fixed_looking_payload(conn):
    _site(conn)
    conn.execute("UPDATE market_snapshots SET station_type='FleetCarrier' WHERE market_id=11")
    result = _search(conn)
    assert not result.offers and not result.leads
    assert "station_mobility_unknown" in result.reasons


def test_mobile_metadata_does_not_fill_the_bounded_candidate_menu(conn, monkeypatch):
    _site(conn)
    conn.execute("UPDATE market_snapshots SET station_type='FleetCarrier' WHERE market_id=11")
    _fixed_station(conn, 12, 2, "Origin")
    capture(conn, market=12, name="Origin")
    monkeypatch.setattr(rare_nearby, "MAX_PAIRS", 1)
    result = _search(conn)
    assert [item.market_id for item in result.offers] == [12]
    assert "station_mobility_unknown" in result.reasons and "pair_limit" not in result.reasons


def test_unrecognized_type_is_not_a_fixed_location(conn):
    _site(conn)
    conn.execute("DELETE FROM market_snapshots WHERE market_id=11")
    _capture_with_credible_metadata(conn, at=AT, station_type="UnrecognizedType")
    result = _search(conn)
    assert not result.offers and not result.leads
    assert "capture_mobility_unknown" in result.reasons


def test_recognized_surface_port_is_admitted(conn):
    _site(conn)
    conn.execute("UPDATE stations SET station_type='CraterPort' WHERE market_id=11")
    conn.execute("DELETE FROM market_snapshots WHERE market_id=11")
    _capture_with_credible_metadata(conn, at=AT, station_type="CraterPort", metadata_type="CraterPort")
    result = _search(conn)
    assert [item.market_id for item in result.offers] == [11]


@pytest.mark.parametrize(
    "status,status_at,expected,expected_at",
    [
        (None, None, None, None),
        ("Damaged", AT, True, AT),
        ("Damaged", "2026-09-15T00:00:00Z", None, None),
        ("UnrecognizedState", AT, None, AT),
    ],
)
def test_station_closed_is_only_known_with_valid_dated_status(conn, status, status_at, expected, expected_at):
    _site(conn)
    conn.execute("UPDATE stations SET status=?,status_at=? WHERE market_id=11", (status, status_at))
    result = _search(conn)
    assert result.offers[0].station_closed is expected
    assert result.offers[0].station_status_at == expected_at


def test_exhausted_shared_budget_never_invents_an_offer(conn, monkeypatch):
    _site(conn)
    monkeypatch.setattr(rare_nearby, "RarityBudget", lambda: RarityBudget(anchors=0))
    result = _search(conn)
    assert "rarity_budget" in result.reasons
    assert not result.offers and not result.leads


def test_proof_budget_prioritizes_nearer_market_over_later_quote(conn, monkeypatch):
    _site(conn)
    _fixed_station(conn, 12, 2, "Origin")
    capture(conn, market=12, name="Origin")
    conn.execute("UPDATE market_observations SET observed_at='2026-09-14T19:00:00Z' WHERE market_id=12")
    monkeypatch.setattr(rare_nearby, "RarityBudget", lambda: RarityBudget(anchors=3))
    result = _search(conn)
    assert [item.market_id for item in result.offers] == [11]
    assert "rarity_budget" in result.reasons
    assert dict(result.discovery_usage)["anchors"] + dict(result.proof_usage)["anchors"] == 3


def test_duplicate_latest_quotes_do_not_select_a_price(conn):
    _site(conn)
    conn.execute(
        "INSERT INTO market_observations (market_id,commodity,sell_price,buy_price,demand,supply,"
        "observed_at,last_confirmed_at,source,is_latest,change_kind) "
        "SELECT market_id,commodity,sell_price,buy_price,demand,supply,observed_at,last_confirmed_at,"
        "source,is_latest,change_kind FROM market_observations WHERE market_id=11 AND is_latest=1"
    )
    result = _search(conn)
    assert not result.offers and len(result.leads) == 1
    assert result.leads[0].quote_not_unique
    assert result.leads[0].price is None and result.leads[0].stock is None


def test_later_rarity_proof_is_only_a_lead_for_earlier_quote(conn):
    _site(conn)
    conn.execute("UPDATE market_observations SET observed_at='2026-09-14T17:00:00Z' WHERE market_id=11")
    result = _search(conn)
    assert not result.offers and len(result.leads) == 1
    assert result.leads[0].rarity_relation == "after"
    assert result.leads[0].price == 100 and result.leads[0].stock == 30


def test_future_quote_is_not_used_as_current(conn):
    _site(conn)
    conn.execute("UPDATE market_observations SET observed_at='2026-09-15T00:00:00Z' WHERE market_id=11")
    result = _search(conn)
    assert not result.offers and len(result.leads) == 1
    assert result.leads[0].quote_at is None and result.leads[0].price is None


def test_snapshot_in_another_system_is_not_attributed_to_station(conn):
    _site(conn)
    conn.execute("UPDATE market_snapshots SET star_system='Elsewhere' WHERE market_id=11")
    result = _search(conn)
    assert not result.offers and not result.leads
    assert "capture_identity_conflict" in result.reasons


def test_cancel_before_read_is_explicit(conn):
    cancel = Event()
    cancel.set()
    with pytest.raises(rare_nearby.SearchFailure, match="cancelled"):
        rare_nearby.read(conn, rare_nearby.Request("Center", 5), now=NOW, cancel=cancel)


def test_unknown_center_and_invalid_radius_are_distinct(conn):
    with pytest.raises(rare_nearby.SearchFailure, match="center_unknown"):
        rare_nearby.read(conn, rare_nearby.Request("Missing", 50), now=NOW)
    with pytest.raises(rare_nearby.SearchFailure, match="radius_invalid"):
        rare_nearby.read(conn, rare_nearby.Request("Missing", 0), now=NOW)


def test_ambiguous_center_is_refused(conn):
    repo.upsert_system(conn, 1, "Center", 0, 0, 0, AT)
    repo.upsert_system(conn, 2, "CENTER", 1, 0, 0, AT)
    with pytest.raises(rare_nearby.SearchFailure, match="center_ambiguous"):
        _search(conn)
