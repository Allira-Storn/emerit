# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded catalogue purchase discovery on synthetic market observations."""

from datetime import datetime

import pytest

from emerit import market_selection, rare_origin_discovery
from emerit.storage import repo
from tests.test_rare_catalogue_plan import AT, NOW, SHIP, port, quote, setup


def discover(conn, *, address=1, checkpoint=lambda: None, selection=None):
    return rare_origin_discovery.read(
        conn,
        now=NOW,
        departure_address=address,
        selected=SHIP,
        selection=selection if selection is not None else market_selection.load(conn),
        checkpoint=checkpoint,
    )


def test_catalogue_sellers_are_sorted_by_distance_and_buyers_are_excluded(conn):
    setup(conn)
    repo.upsert_system(conn, 3, "Near", 10, 0, 0, AT)
    port(conn, 30, 3)
    quote(conn, 30, stock=80)
    quote(conn, 10, stock=0, ask=0, bid=900)
    result = discover(conn)
    assert [item["market_id"] for item in result["purchases"]] == [30, 20]
    assert [item["distance_ly"] for item in result["purchases"]] == [10, 120]
    assert result["departure"]["system_address"] == 1
    assert result["coverage"]["complete"] is False


def test_missing_departure_does_not_claim_no_offers(conn):
    assert discover(conn, address=999)["reasons"] == ["departure_coordinates_unknown"]


def test_naive_snapshot_time_is_refused(conn):
    with pytest.raises(ValueError, match="aware snapshot time"):
        rare_origin_discovery.read(
            conn,
            now=datetime(2026, 11, 7),
            departure_address=1,
            selected=SHIP,
            selection=market_selection.load(conn),
            checkpoint=lambda: None,
        )


def test_departure_can_be_purchase_system(conn):
    setup(conn)
    result = discover(conn, address=2)
    assert result["purchases"][0]["distance_ly"] == 0


def test_excluded_market_is_not_proposed(conn):
    setup(conn)
    assert discover(conn, selection=market_selection.Snapshot({2: {20}}))["purchases"] == []


def test_nonfinite_distance_is_not_proposed(conn):
    setup(conn)
    conn.execute("UPDATE systems SET x=? WHERE system_address=1", (-1e308,))
    conn.execute("UPDATE systems SET x=? WHERE system_address=2", (1e308,))
    assert discover(conn)["purchases"] == []


def test_prefix_is_bounded_and_reports_partial_coverage(conn):
    setup(conn)
    for market in range(30, 50):
        port(conn, market, 2)
        quote(conn, market)
    result = discover(conn)
    assert len(result["purchases"]) == rare_origin_discovery.MAX_PURCHASES
    assert result["coverage"]["truncated"] is True
    assert result["reasons"] == ["origin_prefix_truncated"]


def test_checkpoint_abort_closes_its_savepoint(conn):
    setup(conn)

    def cancel():
        raise RuntimeError("cancelled")

    with pytest.raises(RuntimeError, match="cancelled"):
        discover(conn, checkpoint=cancel)
    assert not conn.in_transaction
