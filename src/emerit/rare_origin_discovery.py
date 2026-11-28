# SPDX-License-Identifier: GPL-3.0-or-later
"""Find bounded, dated candidate purchases around an explicit departure."""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from emerit import market_selection, rare_catalogue, rare_catalogue_plan

MAX_QUOTES_PER_COMMODITY = 16
MAX_PURCHASES = 16


def read(
    conn: sqlite3.Connection,
    *,
    now: datetime,
    departure_address: int,
    selected: Mapping[str, Any],
    selection: market_selection.Snapshot,
    checkpoint: Callable[[], None],
    extra_symbols: Callable[[], tuple[tuple[str, ...], bool]] | None = None,
) -> dict[str, Any]:
    """Return a partial nearest-first set; the buyer reader readmits each key.

    The caller owns the connection, snapshot, deadline, progress handler and
    publication guards. Only the catalogue and already observed prices are read.
    """
    if type(departure_address) is not int or departure_address <= 0:
        raise ValueError("A departure system identity is required")
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("An aware snapshot time is required")
    if selected.get("status") != "received":
        raise ValueError("An admitted selected ship is required")
    purchases = []
    truncated = False
    examined = 0
    conn.execute("SAVEPOINT rare_origin_discovery")
    try:
        row = conn.execute("SELECT name,x,y,z FROM systems WHERE system_address=?", (departure_address,)).fetchone()
        if row is None or any(type(value) not in (int, float) or not math.isfinite(value) for value in row[1:]):
            return {"status": "unavailable", "purchases": [], "reasons": ["departure_coordinates_unknown"]}
        coordinates = tuple(row[1:])
        name = row[0] if isinstance(row[0], str) and 0 < len(row[0].strip()) <= 256 else None
        additional, truncated = extra_symbols() if extra_symbols is not None else ((), False)
        for symbol in (*rare_catalogue.symbols(), *additional):
            checkpoint()
            quotes = conn.execute(
                "SELECT obs_id,market_id FROM market_observations INDEXED BY ix_market_latest_commodity_date "
                "WHERE commodity=? AND is_latest=1 AND buy_price>0 AND supply>0 "
                "ORDER BY observed_at DESC,market_id LIMIT ?",
                (symbol, MAX_QUOTES_PER_COMMODITY + 1),
            ).fetchall()
            truncated |= len(quotes) > MAX_QUOTES_PER_COMMODITY
            for obs_id, market_id in quotes[:MAX_QUOTES_PER_COMMODITY]:
                checkpoint()
                examined += 1
                if type(obs_id) is not int or obs_id <= 0 or type(market_id) is not int or market_id <= 0:
                    continue
                port = rare_catalogue_plan._port(conn, market_id, selected, selection, now)
                if port is None or type(port["system_address"]) is not int or port["system_address"] <= 0:
                    continue
                distance = math.dist(coordinates, port["coordinates"])
                if not math.isfinite(distance):
                    continue
                purchases.append(
                    {
                        "system_address": port["system_address"],
                        "market_id": market_id,
                        "commodity": symbol,
                        "observation_id": obs_id,
                        "distance_ly": distance,
                    }
                )
        purchases.sort(
            key=lambda item: (item["distance_ly"], item["system_address"], item["market_id"], item["commodity"])
        )
        truncated |= len(purchases) > MAX_PURCHASES
        return {
            "status": "conditional",
            "departure": {"system_address": departure_address, "system_name": name, "coordinates": coordinates},
            "purchases": purchases[:MAX_PURCHASES],
            "reasons": ["origin_prefix_truncated"] if truncated else [],
            "coverage": {
                "complete": False,
                "scope": "received_rare_quote_prefix" if additional else "catalogue_quote_prefix",
                "examined": examined,
                "truncated": truncated,
            },
        }
    finally:
        conn.execute("RELEASE rare_origin_discovery")
