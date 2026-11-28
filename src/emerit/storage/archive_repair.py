# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Repair projections affected by archive packets with impossible game timestamps."""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from itertools import groupby
from operator import itemgetter

from emerit import archive_zones
from emerit.powerplay import iso_utc


def _restore_power(conn: sqlite3.Connection, address: int) -> None:
    # Take the counters, identity, cycle and date from the very same observation.
    # When receivers disagree at the latest instant, use the last unambiguous instant.
    rows = conn.execute(
        "SELECT observed_at,controlling_power,powerplay_state,powers,control_progress,reinforcement,undermining,"
        "conflict_progress,cycle_id,source FROM pp_observations WHERE system_address=?"
        " AND julianday(observed_at) IS NOT NULL"
        " ORDER BY observed_at DESC,obs_id DESC",
        (address,),
    )
    current = None
    since = None
    for at, group in groupby(rows, key=itemgetter(0)):
        samples = iter(group)
        first = tuple(next(samples))
        consistent = all(tuple(sample)[1:9] == first[1:9] for sample in samples)
        if current is None:
            if consistent:
                current, since = first, at
        elif first[1:4] != current[1:4] or not consistent:
            break
        else:
            since = at
    at, power, state, powers, progress, reinforcement, undermining, conflict, cycle, source = current or (None,) * 10
    conn.execute(
        "UPDATE systems SET pp_observed_at=?,pp_last_sample_at=?,pp_state_since=?,pp_source=?,cycle_id=?,"
        "controlling_power=?,powerplay_state=?,powers=?,control_progress=?,reinforcement=?,undermining=?,"
        "conflict_progress=? WHERE system_address=?",
        (at, at, since, source, cycle, power, state, powers, progress, reinforcement, undermining, conflict, address),
    )


def _restore_dates(conn, address, first, last, bad, cutoff):
    if first not in bad and last not in bad:
        return
    dates = {stamp for stamp in (first, last) if stamp and stamp not in bad and stamp <= cutoff}
    for table, column in (
        ("pp_observations", "observed_at"),
        ("system_factions", "observed_at"),
        ("stations", "first_seen_at"),
        ("stations", "last_seen_at"),
        ("journal_events", "timestamp"),
        ("systems", "faction_state_at"),
    ):
        bounds = conn.execute(
            f"SELECT MIN({column}),MAX({column}) FROM {table} WHERE system_address=?"
            f" AND julianday({column})<=julianday(?)",
            (address, cutoff),
        ).fetchone()
        dates.update(stamp for stamp in bounds if stamp)
    conn.execute(
        "UPDATE systems SET first_seen_at=?,last_seen_at=? WHERE system_address=?",
        (min(dates, default="") if first in bad else first, max(dates, default="") if last in bad else last, address),
    )


def _restore_factions(conn, address: int, stamps: set[str], cutoff: str) -> None:
    # Check all future endpoints for this system, even if a second bad clock
    # displaced the first bad roster. Preserve the good end of a compressed run.
    conn.execute(
        "DELETE FROM factions WHERE source='archive' AND julianday(observed_at)>julianday(?) AND name IN ("
        " SELECT faction FROM system_factions WHERE system_address=?"
        " UNION SELECT faction FROM faction_history WHERE system_address=?)",
        (cutoff, address, address),
    )
    conn.execute(
        "DELETE FROM system_factions WHERE system_address=? AND source='archive'"
        " AND julianday(observed_at)>julianday(?)",
        (address, cutoff),
    )

    def bad_endpoint(column: str) -> str:
        return (
            f"julianday({column})>julianday(?) AND (source='archive' OR {column} IN (SELECT value FROM json_each(?)))"
        )

    encoded = json.dumps(sorted(stamps))
    first = bad_endpoint("first_seen_at")
    last = bad_endpoint("last_seen_at")
    for table in ("faction_history", "conflict_history"):
        conn.execute(
            f"DELETE FROM {table} WHERE system_address=? AND {first} AND {last}",
            (address, cutoff, encoded, cutoff, encoded),
        )
        conn.execute(
            f"UPDATE {table} SET last_seen_at=first_seen_at WHERE system_address=? AND {last}",
            (address, cutoff, encoded),
        )
        conn.execute(
            f"UPDATE {table} SET first_seen_at=last_seen_at WHERE system_address=? AND {first}",
            (address, cutoff, encoded),
        )


def repair(conn: sqlite3.Connection, now: datetime) -> None:
    """Rebuild the affected projections within the caller's migration transaction."""
    # Earlier profiles did not retain their chosen relay tolerance. Only repair
    # dates beyond the following full UTC day; preserve short offsets across midnight.
    cutoff = iso_utc(datetime.combine(now.astimezone(UTC).date() + timedelta(days=2), datetime.min.time(), tzinfo=UTC))
    bad: dict[int, set[str]] = defaultdict(set)
    invalid_ids: dict[int, list[int]] = defaultdict(list)
    for obs_id, address, at in conn.execute(
        "SELECT obs_id,system_address,observed_at FROM pp_observations"
        " WHERE source='archive' AND julianday(observed_at)>julianday(?)",
        (cutoff,),
    ):
        bad[address].add(at)
        invalid_ids[address].append(obs_id)
    for address, at in conn.execute(
        "SELECT system_address,observed_at FROM system_factions WHERE source='archive'"
        " AND julianday(observed_at)>julianday(?)",
        (cutoff,),
    ):
        bad[address].add(at)
    for address, stamps in bad.items():
        conn.executemany("DELETE FROM pp_observations WHERE obs_id=?", ((i,) for i in invalid_ids[address]))
        _restore_factions(conn, address, stamps, cutoff)
        system = conn.execute(
            "SELECT pp_observed_at,pp_last_sample_at,pp_state_since,pp_source,first_seen_at,last_seen_at"
            " FROM systems WHERE system_address=?",
            (address,),
        ).fetchone()
        if system is None:
            continue
        at, sample, since, source, first, last = system
        if source == "archive" and at in stamps:
            _restore_power(conn, address)
        elif sample in stamps or since in stamps:
            # Keep newer confirmed counters even when they fell between stored samples.
            latest = conn.execute(
                "SELECT MAX(observed_at) FROM pp_observations WHERE system_address=?"
                " AND julianday(observed_at)<=julianday(?)",
                (address, at),
            ).fetchone()[0]
            conn.execute(
                "UPDATE systems SET pp_last_sample_at=?,pp_state_since=? WHERE system_address=?",
                (latest if sample in stamps else sample, at if since in stamps else since, address),
            )
        _restore_dates(conn, address, first, last, stamps, cutoff)
    if bad:
        archive_zones.schedule_retained(conn, archive_zones.retained_receipts(conn), set(bad))
