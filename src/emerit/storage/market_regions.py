# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Spatial revisions of the local inputs to nearby market comparisons (schema 74)."""

from __future__ import annotations

import math
import sqlite3
from itertools import product

CELL_SIZE = 50
PREFIX = "job:markets:cell:v1:"
WIDE_REVISION = "job:markets:wide_revision:v1"
Position = tuple[float, float, float]
RegionRevision = tuple[tuple[str, str], ...]


def _cell_index_sql(axis: str) -> str:
    # SQLite casts towards zero. Match floor on negative coordinates without optional math functions.
    scaled = f"({axis} / {CELL_SIZE}.0)"
    whole = f"CAST({scaled} AS INTEGER)"
    return f"{whole} - ({scaled} < {whole})"


def _mark_positions(positions: str) -> str:
    axes = ", ".join(_cell_index_sql(axis) for axis in ("x", "y", "z"))
    return (
        "INSERT INTO meta(key,value) SELECT cell,hex(randomblob(16)) FROM ("
        f"SELECT DISTINCT CASE wide WHEN 1 THEN '{WIDE_REVISION}'"
        f" ELSE printf('{PREFIX}%d:%d:%d', {axes}) END AS cell FROM ({positions})"
        " CROSS JOIN (SELECT 0 AS wide UNION ALL SELECT 1)"
        " WHERE x IS NOT NULL AND y IS NOT NULL AND z IS NOT NULL) WHERE 1"
        " ON CONFLICT(key) DO UPDATE SET value=excluded.value"
    )


def _market_position(market_id: str) -> str:
    return (
        "SELECT x,y,z FROM systems WHERE system_address="
        f"(SELECT system_address FROM stations WHERE market_id={market_id})"
    )


_MARK_QUOTES = _mark_positions(_market_position("?"))


def mark_quotes(conn: sqlite3.Connection, market_id: int) -> None:
    """Mark the station once per changed receipt, in the transaction containing its quotes."""
    conn.execute(_MARK_QUOTES, (market_id,))


def create_v74_triggers(conn: sqlite3.Connection) -> None:
    """Mark the two locations when a system or an accessible market moves or changes."""
    columns = {
        "systems": "system_address name x y z",
        "stations": (
            "market_id system_address station_name station_type max_pad landing_pads dist_from_star_ls"
            " is_carrier is_stronghold_carrier status body_name faction_state"
        ),
        "markets": "market_id is_carrier last_seen_at",
    }
    for table, fields in columns.items():
        positions = {}
        for row in ("OLD", "NEW"):
            if table == "systems":
                positions[row] = f"SELECT {row}.x AS x,{row}.y AS y,{row}.z AS z"
            elif table == "stations":
                positions[row] = f"SELECT x,y,z FROM systems WHERE system_address={row}.system_address"
            else:
                positions[row] = _market_position(f"{row}.market_id")
        changed = " OR ".join(f"OLD.{field} IS NOT NEW.{field}" for field in fields.split())
        for action, sides in (("INSERT", ("NEW",)), ("DELETE", ("OLD",)), ("UPDATE", ("OLD", "NEW"))):
            event = f"UPDATE OF {','.join(fields.split())}" if action == "UPDATE" else action
            when = f" WHEN {changed}" if action == "UPDATE" else ""
            mark = _mark_positions(" UNION ALL ".join(positions[side] for side in sides))
            conn.execute(
                f"CREATE TRIGGER IF NOT EXISTS market_cells_{table}_{action.lower()} AFTER {event} ON {table}{when}"
                f" BEGIN {mark}; END"
            )


def revision(conn: sqlite3.Connection, center: Position, radius: int) -> RegionRevision:
    """Read the cells intersecting a supported comparison sphere, in the caller's snapshot."""
    # The window's filters need at most 125 keys. Keep the rarer, much wider API searches bounded as well.
    if 0 <= radius <= 3 * CELL_SIZE and all(math.isfinite(axis) for axis in center):
        bounds = [range(math.floor((v - radius) / CELL_SIZE), math.floor((v + radius) / CELL_SIZE) + 1) for v in center]
        keys = []
        for cell in product(*bounds):
            # The distance to the nearest face is zero along an axis inside the cell.
            gaps = (
                max(index * CELL_SIZE - v, v - (index + 1) * CELL_SIZE, 0.0)
                for index, v in zip(cell, center, strict=True)
            )
            if math.hypot(*gaps) <= radius:
                keys.append(PREFIX + ":".join(map(str, cell)))
        rows = conn.execute(
            f"SELECT key,value FROM meta WHERE key IN ({','.join('?' for _ in keys)}) ORDER BY key", keys
        )
    else:
        rows = conn.execute("SELECT key,value FROM meta WHERE key=?", (WIDE_REVISION,))
    return tuple((key, token) for key, token in rows)
