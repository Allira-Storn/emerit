# SPDX-License-Identifier: GPL-3.0-or-later
"""Confirmed active intervals after the original numbered surface sortie was interrupted."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator
from typing import Any

from emerit.journal import surface_sortie


def resume(conn: sqlite3.Connection, launch: str, start: str, address: int, body: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO ground_sortie_resumptions (launched_at,resumed_at)"
        " SELECT launched_at,? FROM ground_sorties WHERE launched_at=? AND system_address=? AND body_name=?"
        " AND ended_at IS NOT NULL AND ended_at<=? AND launched_at<?",
        (start, launch, address, body, start, start),
    )


def close(conn: sqlite3.Connection, at: str, launch: str | None = None) -> None:
    conn.execute(
        "UPDATE ground_sortie_resumptions SET ended_at=? WHERE ended_at IS NULL AND resumed_at<=?"
        " AND (? IS NULL OR launched_at=?)",
        (at, at, launch, launch),
    )


def _events(
    conn: sqlite3.Connection, since: str, *, points: bool = False
) -> Iterator[tuple[str, str, dict[str, Any], str | None, int | None]]:
    kinds = sorted(surface_sortie.EVENTS | {"MiningRefined", "Screenshot"} if points else surface_sortie.EVENTS)
    params = ",".join("?" for _ in kinds)
    rows = conn.execute(
        "SELECT event,timestamp,payload,commander_scope,system_address FROM journal_events"
        " INDEXED BY ix_journal_events_timestamp"
        f" WHERE timestamp>=? AND event IN ({params}) ORDER BY timestamp,file_id,line_no,event_id",
        (since, *kinds),
    )
    for event, stamp, payload, scope, address in rows:
        try:
            data = json.loads(payload)
        except (TypeError, ValueError):
            data = {}
        yield event, stamp, data if isinstance(data, dict) else {}, scope, address


def restore(conn: sqlite3.Connection, mines: Callable[[str], bool]) -> surface_sortie.Ride | None:
    """Rebuild the reader cursor from committed boundaries, including ties in native file order."""
    starts = sorted(surface_sortie.ENDS | {"LaunchSRV"})
    params = ",".join("?" for _ in starts)
    since = conn.execute(f"SELECT MAX(timestamp) FROM journal_events WHERE event IN ({params})", starts).fetchone()[0]
    if since is None:
        since = conn.execute("SELECT MAX(timestamp) FROM journal_events WHERE event='LoadGame'").fetchone()[0]
    ride = None
    if since is not None:
        for event, stamp, data, scope, address in _events(conn, since):
            body = None
            if event == "LaunchSRV":
                row = conn.execute(
                    "SELECT body_name FROM ground_sorties WHERE launched_at=? AND system_address=?", (stamp, address)
                ).fetchone()
                body = row[0] if row else data.get("Body")
            ride = surface_sortie.observe(ride, event, stamp, data, scope, address, body, mines)
    return ride


def recover_numbered_intervals(conn: sqlite3.Connection) -> None:
    """Recover only native activity intervals. A missing historical capture could have been removed by its owner."""
    parents = conn.execute(
        "SELECT launched_at,ended_at,system_address,body_name FROM ground_sorties WHERE ended_at IS NOT NULL"
    ).fetchall()
    for launch, first_end, address, body in parents:
        ride = None
        suspended = False
        started = False
        for event, stamp, data, scope, system in _events(conn, launch, points=True):
            if not started:
                if stamp != launch:
                    break
                if event != "LaunchSRV" or system != address:
                    continue
                started = True
            elif event == "LaunchSRV":
                if ride and ride.active and suspended:
                    close(conn, stamp, launch)
                break
            if event in {"MiningRefined", "Screenshot"}:
                if (suspended or stamp == first_end) and system == address and ride is not None:
                    interval = json.dumps(ride.interval(scope, system, body))
                    if event == "MiningRefined":
                        conn.execute(
                            "UPDATE ground_samples SET sortie_interval=? WHERE at=? AND reason='harvest'"
                            " AND system_address=? AND body_name=? AND sortie_interval IS NULL",
                            (interval, stamp, address, body),
                        )
                    elif data.get("Body") == body:
                        conn.execute(
                            "UPDATE ground_deposits SET sortie_interval=? WHERE system_address=? AND created_at=?"
                            " AND source='screenshot' AND body_name=? AND sortie_interval IS NULL",
                            (interval, address, stamp, body),
                        )
                continue
            previous = ride
            # The numbered launch was admitted by the mining vehicle rules in force at that launch.
            model = str(data.get("SRVType") or "").strip().lower() if previous is None else previous.vehicle
            ride = surface_sortie.observe(previous, event, stamp, data, scope, system, body, model.__eq__)
            if previous and previous.active and (not ride or not ride.active or ride.launched_at != launch):
                if suspended:
                    close(conn, stamp, launch)
                elif stamp == first_end and event in ("LoadGame", "Shutdown"):
                    suspended = True
                else:
                    break
            if ride is None or ride.launched_at != launch:
                break
            if suspended and ride.active and previous and not previous.active:
                resume(conn, launch, stamp, address, body)
