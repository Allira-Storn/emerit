# SPDX-License-Identifier: GPL-3.0-or-later
"""Rare discovery must not discard a useful key for unrelated alphabetical keys."""

from __future__ import annotations

from tests.test_rare_origin_window_20261104 import _snapshot
from tests.test_rare_ship_plan import AT, fixture, run


def test_buyer_relevant_rare_survives_irrelevant_alphabetical_competitors(conn):
    fixture(conn)
    _snapshot(
        conn,
        22,
        AT,
        entries=[{"Name": f"aa{index:02d}", "Rare": True} for index in range(16)],
        nonce=12345,
    )

    result = run(conn)

    assert any(
        proposal["commodity"] == "syntheticrare" and proposal["origin_market_id"] == 11
        for proposal in result["proposals"]
    )
