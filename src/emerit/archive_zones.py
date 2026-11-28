# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Local archive coverage for the current zones of explicitly tracked powers."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import uuid4

from emerit.i18n import N_
from emerit.powerplay import parse_timestamp
from emerit.records import PPObservation
from emerit.storage import repo

FOLLOWED_FACTION = N_("faction suivie")
DISCORD_FACTION = N_("faction des messages Discord")
SYSTEM_TARGET = N_("cible")
TRACKED_POWER = N_("puissance suivie")
ZONE_DELAYS = {FOLLOWED_FACTION: 5, DISCORD_FACTION: 5, SYSTEM_TARGET: 30, TRACKED_POWER: 5}
REQUEST_KEY = "job:history:zone_request"


class ZoneChanged(RuntimeError):
    """A zone or its nominated systems changed again during its second calculation."""


def requested_check(value):
    if value:
        try:
            _, date, trigger = value.split(" ", 2)
            if trigger in ZONE_DELAYS:
                return parse_timestamp(date), trigger
        except (ValueError, OverflowError):
            pass
    return None


def request_check(conn: sqlite3.Connection, trigger: str, now: datetime) -> None:
    """Save the bounded event in the same transaction as its target or faction."""
    due = now + timedelta(seconds=ZONE_DELAYS[trigger])
    prior = requested_check(repo.get_meta(conn, REQUEST_KEY))
    if prior is not None:
        due = min(prior[0], due)
    repo.set_meta(conn, REQUEST_KEY, f"{uuid4().hex} {due.isoformat()} {trigger}")


def schedule(conn: sqlite3.Connection, power: str, day: str, added: set[int] | None) -> None:
    """Merge a membership change with any unfinished check in the caller's write transaction."""
    if added is not None and not added:
        return
    row = conn.execute("SELECT addresses FROM archive_zone_replays WHERE power=? AND day=?", (power, day)).fetchone()
    addresses = None
    if added is not None and (row is None or row[0] is not None):
        members = added if row is None else added.union(json.loads(row[0]))
        addresses = json.dumps(sorted(members), separators=(",", ":"))
    # A changed scope starts a new generation with no file receipts.
    conn.execute(
        "INSERT OR REPLACE INTO archive_zone_replays(power,day,addresses) VALUES (?,?,?)", (power, day, addresses)
    )


def retained_receipts(conn: sqlite3.Connection) -> dict[str, list[str]]:
    days: dict[str, list[str]] = {}
    for power, day in conn.execute(
        "SELECT power,day FROM (SELECT a.power,a.day,row_number() OVER"
        " (PARTITION BY a.power ORDER BY a.day DESC) AS n FROM archive_days a JOIN tracked_powers p USING(power)"
        " WHERE p.active=1 AND p.zone_computed_at IS NOT NULL AND a.day=strftime('%Y-%m-%d',a.day)) WHERE n<=14"
    ):
        days.setdefault(power, []).append(day)
    return days


def schedule_retained(conn: sqlite3.Connection, days: dict[str, list[str]], affected: set[int]) -> None:
    """A retained file may contain a reading with a game timestamp older than its receipt."""
    for power, retained in days.items():
        targets = affected & repo.zone_addresses(conn, [power])
        if targets:
            for day in retained:
                schedule(conn, power, day, targets)


def pending(conn: sqlite3.Connection, powers: Sequence[str], since: str, today: str) -> list[sqlite3.Row]:
    if not powers:
        return []
    marks = ",".join("?" for _ in powers)
    return conn.execute(
        "SELECT r.* FROM archive_zone_replays r JOIN tracked_powers p USING(power)"
        f" WHERE p.active=1 AND p.zone_computed_at IS NOT NULL AND r.power IN ({marks})"
        " AND day>=? AND day<? ORDER BY day,power",
        (*powers, since, today),
    ).fetchall()


def missing_day(conn: sqlite3.Connection, powers: Sequence[str], day: str) -> list[str]:
    """Powers still following a computed zone and still missing their ordinary receipt."""
    marks = ",".join("?" for _ in powers)
    return [
        row[0]
        for row in conn.execute(
            f"SELECT p.power FROM tracked_powers p WHERE p.power IN ({marks}) AND p.active=1"
            " AND p.zone_computed_at IS NOT NULL AND NOT EXISTS"
            " (SELECT 1 FROM archive_days a WHERE a.power=p.power AND a.day=?)",
            (*powers, day),
        )
    ]


@dataclass(slots=True)
class ReplayScope:
    """Keep writes within each original request and the memberships still active when its batch commits."""

    by_power: dict[str, set[int]]
    skipped: set[int] = field(default_factory=set)

    def addresses(self) -> set[int]:
        return set().union(*self.by_power.values())

    def admitted(
        self, conn: sqlite3.Connection, ops: Sequence[repo.Op], *, origins: dict[int, set[str]] | None = None
    ) -> list[repo.Op]:
        addresses = [args[0].system_address if isinstance(args[0], PPObservation) else args[0] for _, args in ops]
        requested = set(addresses)
        marks = ",".join("?" for _ in self.by_power)
        members = conn.execute(
            "SELECT z.power,z.system_address FROM tracked_zone z JOIN tracked_powers p USING(power)"
            f" WHERE p.active=1 AND z.power IN ({marks}) AND z.system_address IN (SELECT value FROM json_each(?))",
            (*self.by_power, json.dumps(list(requested))),
        )
        allowed = set()
        for power, address in members:
            if address in self.by_power[power]:
                allowed.add(address)
                if origins is not None:
                    origins.setdefault(address, set()).add(power)
        self.skipped.update(requested - allowed)
        return [op for op, address in zip(ops, addresses, strict=True) if address in allowed]
