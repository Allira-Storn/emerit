# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded local market candidates for positive rare-catalogue identities.

This owner only discovers dated quotes. It does not infer an allocation,
current availability, rare-capture proof or merits. The caller owns the
connection, snapshot, progress handler and final publication.
"""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Callable
from datetime import datetime
from typing import Any

from emerit import rare_catalogue, rare_nearby
from emerit.catalog import classify_station

MAX_MARKETS = 5_000
MAX_ROWS = 50_000
MAX_GROUPS = 10_000


def collect(
    conn: sqlite3.Connection,
    *,
    center: tuple[float, float, float],
    radius: float,
    now: datetime,
    checkpoint: Callable[[], None],
    observed_symbols: tuple[str, ...] = (),
) -> tuple[list[dict[str, Any]], tuple[str, ...]]:
    """Collect all eligible groups within the bounded work, or refuse explicitly."""
    symbols = tuple(dict.fromkeys((*rare_catalogue.symbols(), *observed_symbols)))
    placeholders = ",".join("?" for _ in symbols)
    sql = (
        "SELECT s.market_id,s.system_address,s.station_name,s.star_system,s.station_type,"
        "s.is_carrier,s.is_stronghold_carrier,s.status,s.status_at,s.dist_from_star_ls,"
        "m.system_name,m.station_name AS market_name,m.is_carrier AS market_carrier,"
        "y.name AS system_name_canonical,y.x,y.y,y.z,"
        "o.commodity,o.buy_price,o.supply,o.observed_at,o.last_confirmed_at,o.source "
        # Start with the few catalogue commodities. Probing each nearby port for every
        # catalogue key makes the work grow with stations that have never quoted a rare.
        "FROM market_observations o INDEXED BY ix_market_observations_commodity "
        "CROSS JOIN stations s ON s.market_id=o.market_id "
        "CROSS JOIN systems y ON y.system_address=s.system_address "
        "LEFT JOIN markets m ON m.market_id=s.market_id "
        "WHERE o.is_latest=1 AND y.x BETWEEN ? AND ? AND y.y BETWEEN ? AND ? AND y.z BETWEEN ? AND ? "
        f"AND o.commodity IN ({placeholders}) "
        "ORDER BY s.market_id,o.commodity,o.obs_id"
    )
    limits = tuple(value for coordinate in center for value in (coordinate - radius, coordinate + radius))
    groups: dict[tuple[int, str], list[dict[str, Any]]] = {}
    markets: set[int] = set()
    reasons = ["catalogue_local_quotes"]
    for count, raw in enumerate(conn.execute(sql, (*limits, *symbols)), 1):
        checkpoint()
        if count > MAX_ROWS:
            raise rare_nearby.SearchFailure("catalogue_scope_too_broad")
        row = dict(raw)
        coordinates = rare_nearby._coordinates(row)
        if coordinates is None:
            continue
        distance = math.dist(center, coordinates)
        if not math.isfinite(distance) or distance > radius:
            continue
        market, address = row["market_id"], row["system_address"]
        station, system, symbol = row["station_name"], row["system_name_canonical"], row["commodity"]
        if (
            type(market) is not int
            or market <= 0
            or type(address) is not int
            or address <= 0
            or not isinstance(station, str)
            or not station.strip()
            or not isinstance(system, str)
            or not system.strip()
            or not isinstance(symbol, str)
            or symbol not in symbols
            or row["is_carrier"] != 0
            or row["is_stronghold_carrier"] != 0
            or row["market_carrier"] not in (None, 0)
            or not rare_nearby._same(row["star_system"], system)
            or not rare_nearby._same(row["system_name"], system)
            or not rare_nearby._same(row["market_name"], station)
        ):
            continue
        carrier, stronghold = classify_station(row["station_type"], station, market_id=market)
        if carrier or stronghold:
            continue
        markets.add(market)
        if len(markets) > MAX_MARKETS:
            raise rare_nearby.SearchFailure("catalogue_scope_too_broad")
        key = market, symbol
        if key not in groups:
            if len(groups) >= MAX_GROUPS:
                raise rare_nearby.SearchFailure("catalogue_scope_too_broad")
            groups[key] = []
        row["coordinates"] = coordinates
        row["distance"] = distance
        # Two are sufficient to establish that a latest quote is not unique.
        if len(groups[key]) < 2:
            groups[key].append(row)

    candidates: list[dict[str, Any]] = []
    for (market, symbol), quotes in groups.items():
        checkpoint()
        row = quotes[0]
        duplicate = len(quotes) != 1
        if duplicate and "catalogue_quote_conflict" not in reasons:
            reasons.append("catalogue_quote_conflict")
        observed = rare_nearby._instant(row["observed_at"]) if not duplicate else None
        valid_quote = observed is not None and observed <= now
        price = row["buy_price"] if valid_quote and type(row["buy_price"]) is int and row["buy_price"] > 0 else None
        stock = row["supply"] if valid_quote and type(row["supply"]) is int and row["supply"] >= 0 else None
        fixed = rare_nearby._known_fixed_type(row["station_type"])
        if not fixed and "catalogue_mobility_unknown" not in reasons:
            reasons.append("catalogue_mobility_unknown")
        identity_confirmed = all(
            isinstance(value, str) and bool(value.strip())
            for value in (row["star_system"], row["system_name"], row["market_name"])
        )
        if not identity_confirmed and "catalogue_identity_unknown" not in reasons:
            reasons.append("catalogue_identity_unknown")
        candidates.append(
            {
                "row": row,
                "market_id": market,
                "commodity": symbol,
                "price": price,
                "stock": stock,
                "quote_at": row["observed_at"] if valid_quote else None,
                "quote_source": row["source"] if valid_quote and isinstance(row["source"], str) else None,
                "quote_not_unique": duplicate,
                "fixed": fixed,
                "identity_confirmed": identity_confirmed,
            }
        )
    return candidates, tuple(reasons)
