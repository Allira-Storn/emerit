# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic port-state provenance keeps missing or future status unknown."""

from tests.test_rare_ship_plan import AT, fixture, run


def test_missing_port_status_with_dated_metadata_does_not_certify_open(conn):
    conn.execute("BEGIN IMMEDIATE")
    fixture(conn)
    conn.execute("UPDATE stations SET status=NULL,status_at=? WHERE market_id=10", (AT,))
    conn.execute("COMMIT")
    result = run(conn)
    port = result["proposals"][0]["circuit"]["base"]
    assert port["status"] is None and port["status_at"] == AT
    assert port["closed"] is None, port


def test_known_closure_without_usable_date_keeps_both_ports_unknown(conn):
    conn.execute("BEGIN IMMEDIATE")
    fixture(conn)
    conn.execute("UPDATE stations SET status='UnderRepairs',status_at=NULL WHERE market_id=10")
    conn.execute("UPDATE stations SET status='UnderRepairs',status_at='2026-09-14T21:00:00Z' WHERE market_id=11")
    conn.execute("COMMIT")
    circuit = run(conn)["proposals"][0]["circuit"]
    assert circuit["base"]["closed"] is None and circuit["buy_port"]["closed"] is None
    assert circuit["base"]["status"] == circuit["buy_port"]["status"] == "UnderRepairs"
    assert circuit["base"]["status_at"] is None and circuit["buy_port"]["status_at"] is None
    assert "port_status_unknown" in circuit["reasons"]
    assert len(circuit["legs"]) == 2 and circuit["quantity"] == 20
