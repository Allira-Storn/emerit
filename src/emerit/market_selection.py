# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Immutable, system-scoped market choices shared by local price and score calculations."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

EXCLUDED_KEY = "markets_excluded"
META_KEY = f"ui:{EXCLUDED_KEY}"
REVISION_KEY = "ui:markets_selection_revision"
PARAMETER = "market_selection"
CONTRACT = "market-selection-v1"


def stamp_revision(value: Any) -> int | None:
    """Read the revision of a market selection receipt."""
    if not isinstance(value, str):
        return None
    parts = value.split(":")
    if len(parts) != 3 or parts[0] != CONTRACT:
        return None
    try:
        number = int(parts[1])
    except ValueError:
        return None
    return number if number >= 0 and len(parts[2]) == 64 else None


def accepts_stamp(stamp: Any, current: Any) -> bool:
    """Accept identical receipts for repair, never an older or contradictory revision."""
    incoming = stamp_revision(stamp)
    previous = stamp_revision(current)
    if incoming is None:
        return False
    return previous is None or stamp == current or incoming > previous


def read_excluded(text: str | None) -> dict[int, frozenset[int]]:
    """Decode the existing metadata format; malformed entries exclude no markets."""
    try:
        data = json.loads(text) if text else {}
    except ValueError:
        return {}
    out: dict[int, frozenset[int]] = {}
    for key, ids in data.items() if isinstance(data, dict) else ():
        try:
            address = int(key)
        except (TypeError, ValueError):
            continue
        if not isinstance(ids, list):
            continue
        kept = frozenset(i for i in ids if isinstance(i, int) and not isinstance(i, bool))
        if kept:
            out[address] = kept
    return out


def dump_excluded(excluded: Mapping[int, Iterable[int]]) -> str:
    """Encode the existing metadata format without empty system choices."""
    kept = {str(address): sorted(set(ids)) for address, ids in sorted(excluded.items()) if ids}
    return json.dumps(kept, separators=(",", ":"))


@dataclass(frozen=True, slots=True)
class Snapshot:
    """A captured choice and revision; later database writes cannot change its meaning."""

    _values: Mapping[int, frozenset[int]] = field(repr=False)
    revision: int = 0
    signature: str = field(init=False)

    def __post_init__(self) -> None:
        values = {address: frozenset(ids) for address, ids in self._values.items() if ids}
        object.__setattr__(self, "_values", MappingProxyType(values))
        revision = self.revision
        if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
            object.__setattr__(self, "revision", 0)
        payload = dump_excluded(values).encode("utf-8")
        object.__setattr__(self, "signature", hashlib.sha256(payload).hexdigest())

    @property
    def stamp(self) -> str:
        """Version both the calculation contract and every committed choice, including ABA changes."""
        return f"{CONTRACT}:{self.revision}:{self.signature}"

    def excluded(self, address: int | None) -> frozenset[int]:
        return self._values.get(address, frozenset())

    def facts(self, conn: sqlite3.Connection, address: int) -> dict[str, Any]:
        """JSON-safe local provenance; names are resolved only inside the selected system."""
        ids = sorted(self.excluded(address))
        names: dict[int, str] = {}
        for offset in range(0, len(ids), 500):
            part = ids[offset : offset + 500]
            placeholders = ", ".join("?" for _ in part)
            for row in conn.execute(
                "SELECT market_id, station_name FROM stations WHERE system_address = ?"
                f" AND market_id IN ({placeholders})",
                (address, *part),
            ):
                if isinstance(row[1], str) and row[1].strip():
                    names[int(row[0])] = row[1]
        return {
            "system_address": address,
            "signature": self.signature,
            "revision": self.revision,
            "stamp": self.stamp,
            "ids": ids,
            "names": sorted(set(names.values()), key=str.casefold),
            "unknown_count": len(ids) - len(names),
        }


def load(conn: sqlite3.Connection) -> Snapshot:
    """Read the map and revision in one SQLite statement, without opening a write transaction."""
    values = dict(conn.execute("SELECT key, value FROM meta WHERE key IN (?, ?)", (META_KEY, REVISION_KEY)).fetchall())
    try:
        revision = max(0, int(values.get(REVISION_KEY) or 0))
    except (TypeError, ValueError):
        revision = 0
    return Snapshot(read_excluded(values.get(META_KEY)), revision)


_INITIAL_STAMP_MAX_BYTES = 262_144
_INITIAL_INTEGER_MAX = (1 << 63) - 1


def initial_stamp_strict(conn: sqlite3.Connection) -> tuple[str, str | None]:
    """Receive one bounded initial choice without normalising malformed metadata."""
    status, choice = load_strict(conn, max_bytes=_INITIAL_STAMP_MAX_BYTES)
    return status, choice.stamp if choice is not None else None


def load_strict(conn: sqlite3.Connection, *, max_bytes: int | None = None) -> tuple[str, Snapshot | None]:
    """Read a validated selection and its revision from the same SQLite snapshot."""
    rows = conn.execute(
        "SELECT key, typeof(value), length(CAST(value AS BLOB)), "
        "CASE WHEN ? IS NULL OR length(CAST(value AS BLOB)) <= ? THEN value END "
        "FROM meta WHERE key IN (?, ?)",
        (max_bytes, max_bytes, META_KEY, REVISION_KEY),
    ).fetchall()
    values = {row[0]: row[1:] for row in rows}
    for stored_type, size, _value in values.values():
        if stored_type == "null":
            return "null", None
        if size is None or (max_bytes is not None and size > max_bytes):
            return "too_large", None
        if stored_type != "text":
            return "invalid", None
    if META_KEY not in values:
        return ("initial", Snapshot({})) if REVISION_KEY not in values else ("invalid", None)

    def integer(text: str) -> int:
        if len(text) > 20:
            raise ValueError("integer exceeds bound")
        number = int(text)
        if not -_INITIAL_INTEGER_MAX - 1 <= number <= _INITIAL_INTEGER_MAX:
            raise ValueError("integer exceeds range")
        return number

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate object key")
            result[key] = value
        return result

    try:
        raw = values[META_KEY][2]
        if not isinstance(raw, str):
            return "invalid", None
        depth, quoted, escaped = 0, False, False
        for char in raw:
            if quoted:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    quoted = False
            elif char == '"':
                quoted = True
            elif char in "[{":
                depth += 1
                if depth > 2:
                    return "invalid", None
            elif char in "]}":
                depth -= 1
                if depth < 0:
                    return "invalid", None

        def reject_constant(_value: str) -> None:
            raise ValueError("non-finite JSON number")

        data = json.loads(raw, object_pairs_hook=pairs, parse_int=integer, parse_constant=reject_constant)
        if not isinstance(data, dict):
            return "invalid", None
        choices: dict[int, frozenset[int]] = {}
        seen: set[int] = set()
        for key, ids in data.items():
            address = integer(key)
            if address in seen or not isinstance(ids, list) or any(type(item) is not int for item in ids):
                return "invalid", None
            seen.add(address)
            if ids:
                choices[address] = frozenset(ids)
        revision = 0
        status = "legacy"
        if REVISION_KEY in values:
            revision_text = values[REVISION_KEY][2]
            if not isinstance(revision_text, str) or not revision_text.isascii() or not revision_text.isdecimal():
                return "invalid", None
            revision = integer(revision_text)
            if revision < 0:
                return "invalid", None
            status = "received"
        return status, Snapshot(choices, revision)
    except (TypeError, ValueError, RecursionError, json.JSONDecodeError):
        return "invalid", None


def facts(conn: sqlite3.Connection, address: int, *, selection: Snapshot | None = None) -> dict[str, Any]:
    """Read local provenance with an explicitly captured selection when supplied."""
    return (selection if selection is not None else load(conn)).facts(conn, address)
