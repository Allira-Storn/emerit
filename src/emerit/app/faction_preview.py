# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded, read-only local faction presences without UI or translated prose."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

ROW_LIMIT = 10_000
READ_SECONDS = 3.0
Status = Literal["empty", "received", "unrecognized", "unavailable"]


@dataclass(frozen=True, slots=True)
class Presence:
    """One locally recorded presence; an unknown name never removes its address."""

    address: int
    name: str | None
    observed_at: str | None
    source: str | None
    observed: datetime | None
    age_seconds: float | None


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Complete received rows or an explicitly unknown result, tied to exact input."""

    typed: str
    status: Status
    resolved: str | None = None
    rows: tuple[Presence, ...] = ()
    read_at: datetime | None = None

    @property
    def count(self) -> int | None:
        return len(self.rows) if self.status == "received" else None


def valid(value: object, typed: str) -> bool:
    """Admit a complete typed worker result before any UI projection touches it."""
    if type(value) is not Snapshot or type(value.typed) is not str or value.typed != typed:
        return False
    if (
        type(value.status) is not str
        or value.status not in ("empty", "received", "unrecognized", "unavailable")
        or type(value.rows) is not tuple
    ):
        return False
    if value.read_at is not None and (not isinstance(value.read_at, datetime) or value.read_at.utcoffset() is None):
        return False
    if value.status != "received":
        return value.resolved is None and not value.rows and (value.status != "empty" or not typed.strip())
    if (
        not typed.strip()
        or type(value.resolved) is not str
        or not value.resolved
        or value.read_at is None
        or len(value.rows) > ROW_LIMIT
    ):
        return False
    addresses = set()
    for row in value.rows:
        if type(row) is not Presence or type(row.address) is not int or row.address <= 0 or row.address in addresses:
            return False
        addresses.add(row.address)
        if (row.name is not None and type(row.name) is not str) or (
            row.source is not None and type(row.source) is not str
        ):
            return False
        if row.observed_at is not None and type(row.observed_at) is not str:
            return False
        observed, age = observation(row.observed_at, value.read_at)
        if type(row.age_seconds) is bool or row.observed != observed or row.age_seconds != age:
            return False
    return True


def observation(value: str | None, now: datetime) -> tuple[datetime | None, float | None]:
    """Reject missing, invalid, naive and future dates without losing the presence."""
    if not value:
        return None, None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if moment.utcoffset() is None or moment > now:
            return None, None
        return moment, (now - moment).total_seconds()
    except (ValueError, TypeError, OverflowError):
        return None, None


def read(
    conn: sqlite3.Connection,
    typed: str,
    *,
    resolve: Callable[[sqlite3.Connection, str], str | None],
    clock: Callable[[], datetime],
    cancelled: Callable[[], bool],
) -> Snapshot:
    """Read one coherent complete list; limits are safeguards, not measured timings.

    The caller owns and closes the connection. The cooperative deadline starts
    after opening; it does not bound the existing lease, filesystem or busy wait.
    """
    if not typed.strip():
        return Snapshot(typed, "empty")
    deadline = time.monotonic() + READ_SECONDS

    def stopped() -> bool:
        return cancelled() or time.monotonic() >= deadline

    conn.set_progress_handler(lambda: int(stopped()), 1000)
    try:
        if stopped():
            return Snapshot(typed, "unavailable")
        version = conn.execute("PRAGMA data_version").fetchone()[0]
        resolved = resolve(conn, typed)
        if stopped():
            return Snapshot(typed, "unavailable")
        rows = (
            conn.execute(
                "SELECT sf.system_address, s.name, sf.observed_at, sf.source"
                " FROM system_factions sf LEFT JOIN systems s ON s.system_address = sf.system_address"
                " WHERE sf.faction = ? LIMIT ?",
                (resolved, ROW_LIMIT + 1),
            ).fetchall()
            if resolved is not None
            else []
        )
        if stopped() or len(rows) > ROW_LIMIT or conn.execute("PRAGMA data_version").fetchone()[0] != version:
            return Snapshot(typed, "unavailable")
        now = clock()
        if not isinstance(now, datetime) or now.utcoffset() is None:
            return Snapshot(typed, "unavailable")
        if resolved is None:
            return Snapshot(typed, "unrecognized", read_at=now)
        if type(resolved) is not str or not resolved:
            return Snapshot(typed, "unavailable")
        received: dict[int, Presence] = {}
        for address, name, stamp, source in rows:
            if stopped() or type(address) is not int or address <= 0 or address in received:
                return Snapshot(typed, "unavailable")
            if name is not None and type(name) is not str:
                return Snapshot(typed, "unavailable")
            stamp = stamp if type(stamp) is str else None
            moment, age = observation(stamp, now)
            received[address] = Presence(
                address, name or None, stamp, source if type(source) is str else None, moment, age
            )
        ordered = tuple(
            sorted(received.values(), key=lambda row: (row.name is None, (row.name or "").casefold(), row.address))
        )
        if stopped():
            return Snapshot(typed, "unavailable")
        return Snapshot(typed, "received", resolved, ordered, now)
    except (sqlite3.Error, ValueError, TypeError, OverflowError):
        return Snapshot(typed, "unavailable")
    finally:
        conn.set_progress_handler(None, 0)
