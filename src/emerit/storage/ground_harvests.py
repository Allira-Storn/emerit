# SPDX-License-Identifier: GPL-3.0-or-later
"""One native surface harvest per burst, including equal timestamps and mixed cargo."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta

from emerit import ground
from emerit.journal.status import SurfaceStatus
from emerit.powerplay import parse_timestamp
from emerit.storage import repo

CURSOR = "ground:harvest:v1"


@dataclass(frozen=True, slots=True)
class Tonne:
    line: int
    stamp: str
    moment: datetime
    mineral: str | None
    scope: str  # Empty for an unidentified new event. SQL NULL is reserved for legacy positions.
    system: int | None
    body_id: int | None
    position: SurfaceStatus
    interval: tuple[str, ...]
    deposit_range: float
    gap: timedelta

    def near(self, latitude: float, longitude: float, radius: float | None) -> bool:
        """Keep small drift relative to the original point. Without a scale only an exact fix is safe."""
        here = self.position
        assert here.latitude is not None and here.longitude is not None
        if here.latitude == latitude and here.longitude == longitude:
            return True
        scale = radius or here.radius
        return bool(
            scale
            and scale > 0
            and ground.distance_m(latitude, longitude, here.latitude, here.longitude, scale) <= self.deposit_range
        )

    def follows(self, previous: Tonne) -> bool:
        return (
            timedelta(0) <= self.moment - previous.moment <= self.gap
            and self.scope == previous.scope
            and self.system == previous.system
            and self.body_id == previous.body_id
            and self.position.body == previous.position.body
            and previous.position.latitude is not None
            and previous.position.longitude is not None
            and self.near(previous.position.latitude, previous.position.longitude, previous.position.radius)
            and self.interval == previous.interval
        )


def _previous(conn: sqlite3.Connection, first: Tonne) -> sqlite3.Row | None:
    raw = repo.get_meta(conn, CURSOR)
    if not raw:
        return None
    try:
        at, ordinal, last = json.loads(raw)
        if not (isinstance(at, str) and type(ordinal) is int and 0 <= ordinal < 2**63 and isinstance(last, str)):
            return None
        if not timedelta(0) <= first.moment - parse_timestamp(last) <= first.gap:
            return None
    except (ValueError, TypeError):
        return None
    row = conn.execute(
        "SELECT * FROM ground_samples WHERE at=? AND reason='harvest' AND ordinal=?",
        (at, ordinal),
    ).fetchone()
    if (
        row is None
        or row["commander_scope"] != first.scope
        or row["system_address"] != first.system
        or row["body_id"] != first.body_id
        or row["body_name"] != first.position.body
        or not first.near(row["latitude"], row["longitude"], row["radius"])
        or row["sortie_interval"] != json.dumps(first.interval)
    ):
        return None
    return row


def _last_line(conn: sqlite3.Connection, file_name: str) -> int:
    return conn.execute("SELECT ground_line FROM journal_files WHERE file_name=?", (file_name,)).fetchone()[0]


def close(conn: sqlite3.Connection, file_name: str, line: int) -> None:
    """An old login in a replayed prefix cannot close a burst in the live suffix."""
    if line > _last_line(conn, file_name):
        repo.delete_meta(conn, CURSOR)


def advance(conn: sqlite3.Connection, file_name: str, line: int) -> None:
    """A rewind of the file offset must never make an old tonne new again."""
    conn.execute("UPDATE journal_files SET ground_line=? WHERE file_name=? AND ground_line<?", (line, file_name, line))


def record(conn: sqlite3.Connection, file_name: str, burst: tuple[Tonne, ...], touched: set[tuple[int, str]]) -> None:
    """Apply one chunk of a burst inside the transaction that advances the native file offset."""
    floor = _last_line(conn, file_name)
    if burst[0].line <= floor:
        burst = tuple(item for item in burst if item.line > floor)
        if not burst:
            return
    first, last = burst[0], burst[-1]
    here = first.position
    assert here.body and here.latitude is not None and here.longitude is not None
    previous = _previous(conn, first)
    amounts = Counter(item.mineral for item in burst if item.mineral)
    total = len(burst)
    if previous is not None:
        at, ordinal = previous["at"], previous["ordinal"]
        amounts.update(dict(ground.sample_from_row(dict(previous)).minerals))
        total += previous["tonnes"]
    # A missing type still contributes to the total. Only an unambiguous single ore
    # may identify a deposit, a capture or a working rig for that ore.
    mineral = next(iter(amounts)) if len(amounts) == 1 and amounts.total() == total else None
    split = json.dumps(amounts, sort_keys=True) if amounts and not mineral else None
    if previous is None:
        at = first.stamp
        ordinal = conn.execute(
            "SELECT COALESCE(MAX(ordinal)+1,0) FROM ground_samples WHERE at=? AND reason='harvest'", (at,)
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO ground_samples(at,reason,ordinal,system_address,body_name,latitude,longitude,"
            "altitude,heading,radius,vehicle,commodity,tonnes,sortie_interval,commander_scope,body_id,mineral_tonnes)"
            " VALUES(?,'harvest',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                at,
                ordinal,
                first.system,
                here.body,
                here.latitude,
                here.longitude,
                here.altitude,
                here.heading,
                here.radius,
                here.vehicle,
                mineral,
                total,
                json.dumps(first.interval),
                first.scope,
                first.body_id,
                split,
            ),
        )
        if first.interval:
            repo.ensure_sortie_spot(conn, at, first.system, here.body, here.latitude, here.longitude, first.interval[0])
    else:
        conn.execute(
            "UPDATE ground_samples SET tonnes=?,commodity=?,mineral_tonnes=?"
            " WHERE at=? AND reason='harvest' AND ordinal=?",
            (total, mineral, split, at, ordinal),
        )
    if first.system is not None and (previous is None or previous["commodity"] != mineral):
        touched.add((first.system, here.body))
    repo.set_meta(conn, CURSOR, json.dumps((at, ordinal, last.stamp)))
