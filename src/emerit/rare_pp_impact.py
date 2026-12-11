# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded advisory impact of one retained Powerplay batch on rare calculations.

This is a private Writer handoff, not a durable receipt or a Python sandbox.
Confirmation dates remain in the original dated calculation; equivalence never
refreshes its provenance. Unknown classification preserves global invalidation.
"""

from __future__ import annotations

import json
import math
import sqlite3
import struct
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from typing import Any, ClassVar

from emerit.records import PPObservation, StationSighting
from emerit.storage import repo

POLICY_VERSION = 1
MAX_OPERATIONS = 64
MAX_SYSTEMS = 4
MAX_STATIONS = 8
MAX_TEXT_BYTES = 256
MAX_JSON_BYTES = 8192
MAX_PHASE_BYTES = 131_072
MAX_NODES = 4096
MAX_DEPTH = 8
UNKNOWN, UNCHANGED, CHANGED = "UNKNOWN", "UNCHANGED", "CHANGED"


@dataclass(slots=True)
class PpBatchImpact:
    """One non-reusable, advisory box settled before its COMMIT callback."""

    now: datetime
    _state: str = UNKNOWN
    _finished: bool = False
    _eligible: bool = True
    _claimed: bool = False
    version: ClassVar[int] = POLICY_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.now, datetime) or self.now.tzinfo is None:
            raise ValueError("An aware impact horizon is required")
        self.now = self.now.astimezone(UTC)

    @property
    def state(self) -> str:
        return self._state if self._eligible else UNKNOWN

    @property
    def unchanged(self) -> bool:
        return self.version == POLICY_VERSION and self._eligible and self._finished and self._state == UNCHANGED

    def claim(self) -> bool:
        """Bind a fresh box to one Engine terminal callback only."""
        if self._claimed or self._finished or self.version != POLICY_VERSION:
            self._eligible = False
            return False
        self._claimed = True
        return True


class _Unknown(ValueError):
    pass


@dataclass(slots=True)
class _Budget:
    size: int = 0
    nodes: int = 0

    def visit(self, depth: int) -> None:
        self.nodes += 1
        if depth > MAX_DEPTH or self.nodes > MAX_NODES:
            raise _Unknown("Structure limit")

    def text(self, value: str, limit: int) -> None:
        if len(value) > limit:
            raise _Unknown("Character limit")
        size = len(value.encode("utf-8"))
        self.size += size
        if size > limit or self.size > MAX_PHASE_BYTES:
            raise _Unknown("Byte limit")


_SYSTEM_OPERATIONS = {
    repo.upsert_system: (6, 7),
    repo.set_system_faction: (6, 7, 8),
    repo.set_system_details: (6,),
    repo.set_system_security: (3,),
    repo.set_system_government: (3,),
    repo.set_system_factions: (4, 5, 6),
    repo.record_faction_history: (6, 7),
}
_MARKET_OPERATIONS = {repo.set_station_status: (3,), repo.set_station_faction: (4, 5)}
_SUPPORTED = {*_SYSTEM_OPERATIONS, *_MARKET_OPERATIONS, repo.record_pp_observation, repo.upsert_station}


def _positive(value: Any) -> int:
    if type(value) is not int or value <= 0:
        raise _Unknown("Identity unavailable")
    return value


def _clone(value: Any, budget: _Budget, depth: int = 0) -> Any:
    """Detach bounded known arguments so the projection and writes use one copy."""
    budget.visit(depth)
    kind = type(value)
    if value is None or kind in (bool, int):
        return value
    if kind is float:
        if not math.isfinite(value):
            raise _Unknown("Nonfinite argument")
        return value
    if kind is str:
        budget.text(value, MAX_JSON_BYTES)
        return value
    if kind in (tuple, list):
        result = [_clone(item, budget, depth + 1) for item in value]
        return tuple(result) if kind is tuple else result
    if kind is dict:
        result = {}
        for key, item in value.items():
            if type(key) is not str:
                raise _Unknown("Unknown key type")
            result[_clone(key, budget, depth + 1)] = _clone(item, budget, depth + 1)
        return result
    if kind in (PPObservation, StationSighting):
        return kind(**{field.name: _clone(getattr(value, field.name), budget, depth + 1) for field in fields(value)})
    raise _Unknown("Unknown argument type")


def _capture_operations(ops: Any) -> tuple[tuple[Any, tuple[Any, ...]], ...]:
    if type(ops) not in (tuple, list) or not 0 < len(ops) <= MAX_OPERATIONS:
        raise _Unknown("Operation limit")
    budget = _Budget()
    result = []
    for op in ops:
        if type(op) not in (tuple, list) or len(op) != 2:
            raise _Unknown("Unknown operation")
        fn, args = op
        if fn not in _SUPPORTED or type(args) not in (tuple, list):
            raise _Unknown("Unsupported operation")
        result.append((fn, tuple(_clone(args, budget))))
    return tuple(result)


def _identities(ops: tuple) -> tuple[tuple[int, ...], tuple[int, ...]]:
    systems, stations, pp_count = set(), set(), 0
    for fn, args in ops:
        if fn is repo.record_pp_observation:
            if len(args) not in (1, 2) or type(args[0]) is not PPObservation:
                raise _Unknown("Unknown PP arguments")
            systems.add(_positive(args[0].system_address))
            pp_count += 1
        elif fn is repo.upsert_station:
            if len(args) != 1 or type(args[0]) is not StationSighting:
                raise _Unknown("Unknown station arguments")
            stations.add(_positive(args[0].market_id))
            if args[0].system_address is not None:
                systems.add(_positive(args[0].system_address))
        elif fn in _SYSTEM_OPERATIONS:
            if len(args) not in _SYSTEM_OPERATIONS[fn]:
                raise _Unknown("Unknown system arguments")
            systems.add(_positive(args[0]))
        elif fn in _MARKET_OPERATIONS:
            if len(args) not in _MARKET_OPERATIONS[fn]:
                raise _Unknown("Unknown market arguments")
            stations.add(_positive(args[0]))
    if pp_count != 1 or len(systems) > MAX_SYSTEMS or len(stations) > MAX_STATIONS:
        raise _Unknown("Identity limit")
    return tuple(sorted(systems)), tuple(sorted(stations))


_SYSTEM_FIELDS = (
    ("system_address", "integer", 0),
    ("name", "text", MAX_TEXT_BYTES),
    ("x", "number", 0),
    ("y", "number", 0),
    ("z", "number", 0),
    ("controlling_power", "text", MAX_TEXT_BYTES),
    ("powerplay_state", "text", MAX_TEXT_BYTES),
    ("powers", "json", MAX_JSON_BYTES),
    ("conflict_progress", "json", MAX_JSON_BYTES),
    ("last_seen_at", "confirmation", 64),
)
_STATION_FIELDS = (
    ("market_id", "integer", 0),
    ("system_address", "integer", 0),
    ("star_system", "text", MAX_TEXT_BYTES),
    ("station_name", "text", MAX_TEXT_BYTES),
    ("max_pad", "text", MAX_TEXT_BYTES),
    ("is_carrier", "integer", 0),
    ("dist_from_star_ls", "number", 0),
    ("status", "text", MAX_TEXT_BYTES),
    ("status_at", "timestamp", 64),
    ("last_source", "text", MAX_TEXT_BYTES),
    ("last_seen_at", "confirmation", 64),
)


def _pairs(items: list) -> dict:
    result = {}
    for key, value in items:
        if key in result:
            raise _Unknown("Duplicate JSON key")
        result[key] = value
    return result


def _json_tree(value: Any, budget: _Budget, depth: int = 0) -> None:
    budget.visit(depth)
    if isinstance(value, float) and not math.isfinite(value):
        raise _Unknown("Nonfinite JSON")
    if isinstance(value, dict):
        for key, item in value.items():
            _json_tree(key, budget, depth + 1)
            _json_tree(item, budget, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _json_tree(item, budget, depth + 1)


def _date(value: Any, now: datetime) -> datetime:
    if type(value) is not str:
        raise _Unknown("Missing date")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise _Unknown("Undated timezone")
    parsed = parsed.astimezone(UTC)
    if parsed > now:
        raise _Unknown("Future date")
    return parsed


def _rows(conn: sqlite3.Connection, table: str, keys: tuple, specs: tuple, impact: PpBatchImpact, budget: _Budget):
    if not keys:
        return {}, {}
    expressions = []
    for column, kind, limit in specs:
        types = "'integer','real'" if kind == "number" else "'integer'" if kind == "integer" else "'text'"
        valid = f"({column} IS NULL OR typeof({column}) IN ({types}))"
        if limit:
            valid += f" AND ({column} IS NULL OR length(CAST({column} AS BLOB))<={limit})"
        expressions.extend((f"CASE WHEN {valid} THEN {column} ELSE NULL END", valid))
    marks = ",".join("?" for _ in keys)
    cursor = conn.execute(f"SELECT {','.join(expressions)} FROM {table} WHERE {specs[0][0]} IN ({marks})", keys)
    try:
        received = cursor.fetchmany(len(keys) + 1)
    finally:
        cursor.close()
    if len(received) > len(keys):
        raise _Unknown("Row limit")
    material, confirmations = {}, {}
    for row in received:
        values, confirmation = [], None
        for index, (_column, kind, limit) in enumerate(specs):
            value, valid = row[2 * index], row[2 * index + 1]
            if valid != 1:
                raise _Unknown("Invalid or oversized field")
            if isinstance(value, str):
                budget.text(value, limit)
            if kind == "confirmation":
                confirmation = _date(value, impact.now)
                continue
            if kind == "timestamp" and value is not None:
                _date(value, impact.now)
            if kind == "json" and value is not None:
                decoded = json.loads(
                    value,
                    object_pairs_hook=_pairs,
                    parse_constant=lambda _value: (_ for _ in ()).throw(_Unknown("JSON constant")),
                )
                _json_tree(decoded, budget)
                if decoded is not None and not isinstance(decoded, list):
                    raise _Unknown("Unknown PP shape")
                if _column == "powers" and decoded is not None and any(type(item) is not str for item in decoded):
                    raise _Unknown("Unknown power entry")
                if (
                    _column == "conflict_progress"
                    and decoded is not None
                    and any(type(item) is not dict or type(item.get("Power")) is not str for item in decoded)
                ):
                    raise _Unknown("Unknown conflict entry")
            if type(value) is float:
                if not math.isfinite(value):
                    raise _Unknown("Nonfinite number")
                values.append(("float", struct.pack(">d", value)))
            else:
                values.append((type(value).__name__, value))
        key = _positive(row[0])
        if key in material:
            raise _Unknown("Duplicate row")
        material[key], confirmations[key] = tuple(values), confirmation
    return material, confirmations


def _project(conn: sqlite3.Connection, identities: tuple, impact: PpBatchImpact):
    budget = _Budget()
    systems = _rows(conn, "systems", identities[0], _SYSTEM_FIELDS, impact, budget)
    stations = _rows(conn, "stations", identities[1], _STATION_FIELDS, impact, budget)
    return systems, stations


def apply_pp_batch(conn: sqlite3.Connection, ops: Any, impact: PpBatchImpact) -> None:
    """Apply the original writes once; classification is advisory and bounded."""
    if not conn.in_transaction:
        raise RuntimeError("PP impact requires the existing Writer transaction")
    usable = type(impact) is PpBatchImpact and impact.version == POLICY_VERSION and not impact._finished
    if type(impact) is PpBatchImpact and not usable:
        impact._eligible = False
    received, before, identities = ops, None, None
    try:
        if usable:
            received = _capture_operations(ops)
            identities = _identities(received)
            before = _project(conn, identities, impact)
    except (ValueError, TypeError, OverflowError, RecursionError, RuntimeError, AttributeError):
        before = None
    # Business SQL errors must reach the unchanged Writer rollback/receipt path.
    repo.apply_many(conn, received)
    state = UNKNOWN
    try:
        if before is not None:
            after = _project(conn, identities, impact)
            state = UNCHANGED
            for old, new in zip(before, after, strict=True):
                if old[0] != new[0]:
                    state = CHANGED
                elif any(new[1][key] < at for key, at in old[1].items()):
                    state = UNKNOWN
                    break
    except (ValueError, TypeError, OverflowError, RecursionError):
        state = UNKNOWN
    if usable:
        impact._state, impact._finished = state, True
