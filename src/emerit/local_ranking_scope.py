"""Bound the evaluated destinations without reducing their calculation context."""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class Scope:
    center: tuple[float, float, float]
    radius_ly: float


@dataclass(frozen=True)
class Selection:
    systems: dict[int, str | None]
    positions: dict[int, tuple[float, float, float]]
    outside: int
    unknown_position: int


def _position(value: object) -> tuple[float, float, float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    if any(type(part) not in (int, float) for part in value):
        return None
    try:
        result = tuple(float(part) for part in value)
    except (OverflowError, ValueError):
        return None
    return result if all(math.isfinite(part) for part in result) else None


def select(
    conn: sqlite3.Connection,
    universe: Mapping[int, str | None],
    scope: Scope,
    *,
    max_systems: int,
) -> Selection:
    """Select known coordinates within an exact inclusive radius, preserving universe order."""
    origin = _position(scope.center)
    radius = scope.radius_ly
    if origin is None or type(radius) not in (int, float) or not math.isfinite(radius) or radius < 0:
        raise ValueError("Invalid local ranking bounds")
    if type(max_systems) is not int or max_systems <= 0 or len(universe) > max_systems:
        raise ValueError("Universe exceeds local selection bound")
    addresses = list(universe)
    if any(type(address) is not int or not -(2**63) <= address < 2**63 for address in addresses):
        raise ValueError("Invalid universe address")
    positions: dict[int, tuple[float, float, float] | None] = {}
    for start in range(0, len(addresses), 400):
        chunk = addresses[start : start + 400]
        marks = ",".join("?" for _ in chunk)
        for address, x, y, z in conn.execute(
            f"SELECT system_address, x, y, z FROM systems WHERE system_address IN ({marks})", chunk
        ):
            positions[address] = _position((x, y, z))
    chosen: dict[int, str | None] = {}
    chosen_positions: dict[int, tuple[float, float, float]] = {}
    outside = unknown = 0
    for address, name in universe.items():
        position = positions.get(address)
        if position is None:
            unknown += 1
        elif math.dist(origin, position) <= radius:
            chosen[address] = name
            chosen_positions[address] = position
        else:
            outside += 1
    return Selection(chosen, chosen_positions, outside, unknown)
