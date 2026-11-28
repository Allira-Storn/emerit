# SPDX-License-Identifier: GPL-3.0-or-later
"""Project attributable community observations onto a new starter database."""

from __future__ import annotations

import json
import math
import sqlite3
from collections import defaultdict
from datetime import datetime
from itertools import groupby
from operator import itemgetter

from emerit import history, ring_hotspots
from emerit.catalog import MINEABLE_COMMODITIES
from emerit.observations import LOCATION_EVENTS
from emerit.powerplay import POWERPLAY_STATES, cycle_id, iso_utc, parse_timestamp
from emerit.records import PPObservation
from emerit.storage import repo


def prepare(conn: sqlite3.Connection) -> None:
    # Group native reports by their actual observation time. Keeping earlier
    # receipts here lets a pair of contradictory reports fall back in any order.
    conn.execute(
        "CREATE TEMP TABLE seed_receipts(kind TEXT, identity INTEGER, at TEXT, payload TEXT, witness TEXT,"
        " PRIMARY KEY(kind,identity,at)) WITHOUT ROWID"
    )


def receipt(conn, kind, identity, at, data, witness):
    payload = (
        json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        if data is not None
        else None
    )
    conn.execute(
        "INSERT INTO temp.seed_receipts VALUES(?,?,?,?,?) ON CONFLICT(kind,identity,at) DO UPDATE SET"
        " payload=CASE WHEN payload=excluded.payload THEN payload END,witness=MIN(witness,excluded.witness)",
        (kind, identity, at, payload, witness),
    )


def latest(conn, kind):
    # The unique key selects a single payload and its original witness at MAX(at).
    for identity, at, payload, witness in conn.execute(
        "SELECT identity,MAX(at),payload,witness FROM temp.seed_receipts"
        " WHERE kind=? AND payload IS NOT NULL GROUP BY identity",
        (kind,),
    ):
        yield identity, at, json.loads(payload), witness


def _progress(value):
    return type(value) in (int, float) and math.isfinite(value)


def _complete_identity(state, owner, powers):
    return state in POWERPLAY_STATES and (
        owner is None if state == "Unoccupied" else isinstance(owner, str) and owner in powers
    )


def power_receipt(conn, obs: PPObservation, powers, cutoff: datetime):
    if (
        obs.event not in LOCATION_EVENTS
        or type(obs.system_address) is not int
        or not 0 < obs.system_address < (1 << 63)
    ):
        return
    if not _complete_identity(obs.powerplay_state, obs.controlling_power, powers):
        return
    if not isinstance(obs.powers, list) or not all(isinstance(p, str) and p in powers for p in obs.powers):
        return
    if obs.control_progress is not None and not _progress(obs.control_progress):
        return
    if any(
        v is not None and (type(v) is not int or not 0 <= v < (1 << 63)) for v in (obs.reinforcement, obs.undermining)
    ):
        return
    if obs.conflict_progress is not None:
        if not isinstance(obs.conflict_progress, list) or not all(
            isinstance(c, dict)
            and isinstance(c.get("Power"), str)
            and c["Power"] in powers
            and _progress(c.get("ConflictProgress"))
            for c in obs.conflict_progress
        ):
            return
        conflict = sorted(
            ({"Power": c["Power"], "ConflictProgress": c["ConflictProgress"]} for c in obs.conflict_progress),
            key=lambda c: c["Power"],
        )
    else:
        conflict = None
    moment = parse_timestamp(obs.observed_at)
    if moment > cutoff:
        return
    data = dict(
        controlling_power=obs.controlling_power,
        powerplay_state=obs.powerplay_state,
        powers=sorted(set(obs.powers)),
        control_progress=obs.control_progress,
        reinforcement=obs.reinforcement,
        undermining=obs.undermining,
        conflict_progress=conflict,
        cycle_id=cycle_id(moment),
    )
    receipt(conn, "power", obs.system_address, iso_utc(moment), data, obs.source + " " + obs.event)


def install_powers(conn, powers):
    count = 0
    for address, at, data, witness in latest(conn, "power"):
        row = conn.execute(
            "SELECT name,pp_observed_at,powerplay_state,controlling_power FROM systems WHERE system_address=?",
            (address,),
        ).fetchone()
        if row is None or (row[1] and row[1] >= at and _complete_identity(row[2], row[3], powers)):
            continue
        source, event = witness.split()
        obs = PPObservation(
            system_address=address,
            star_system=row[0],
            observed_at=at,
            gateway_at=None,
            source=source,
            event=event,
            **data,
        )
        # A starter snapshot has one sample. Its counters, since-date and cycle
        # all describe this receipt, including when no political identity changed.
        conn.execute("DELETE FROM pp_observations WHERE system_address=?", (address,))
        conn.execute(
            "UPDATE systems SET pp_observed_at=NULL,pp_last_sample_at=NULL,pp_state_since=NULL WHERE system_address=?",
            (address,),
        )
        repo.record_pp_observation(conn, obs)
        count += 1
    return count


def database_powers(conn, source, cutoff, powers, tolerance):
    names = dict(conn.execute("SELECT system_address,name FROM systems"))
    for row in source.execute(
        "SELECT system_address,observed_at,gateway_at,event,controlling_power,powerplay_state,powers,"
        " control_progress,reinforcement,undermining,conflict_progress FROM main.pp_observations"
        " WHERE source='eddn' AND event IN ('Location','FSDJump','CarrierJump')"
    ):
        address, at, gateway, event, owner, state, raw_powers, progress, reinforce, undermine, raw_conflict = row
        if address not in names or not history.archive_stamp(
            {"timestamp": at}, {"gatewayTimestamp": gateway}, cutoff, tolerance
        ):
            continue
        try:
            obs = PPObservation(
                address,
                names[address],
                at,
                None,
                "eddn",
                event,
                owner,
                state,
                json.loads(raw_powers or "[]"),
                progress,
                reinforce,
                undermine,
                json.loads(raw_conflict or "null"),
            )
            power_receipt(conn, obs, powers, cutoff)
        except (ValueError, TypeError, OverflowError, RecursionError):
            continue


def _native_surveys(source, cutoff):
    for address, body_id, ring, raw, stamp in source.execute(
        "SELECT system_address,body_id,body_name,signals,observed_at FROM main.ring_signals"
        " WHERE source='eddn' AND coverage='complete' ORDER BY system_address,body_id"
    ):
        if not ring_hotspots.exact_identity(address, body_id, ring) or not isinstance(stamp, str):
            continue
        try:
            when = parse_timestamp(stamp)
            signals = json.loads(raw)
        except (ValueError, TypeError, OverflowError, RecursionError):
            continue
        if (
            when <= cutoff
            and isinstance(signals, dict)
            and all(ore in MINEABLE_COMMODITIES and type(n) is int and n > 0 for ore, n in signals.items())
        ):
            yield address, body_id, ring, signals, iso_utc(when)


def database_rings(conn, source, cutoff):
    # Validate every name-to-ID and ID-to-name claim for a system before writing
    # any survey. This prevents a conflicting pair from depending on scan order.
    count = 0
    for address, group in groupby(_native_surveys(source, cutoff), key=itemgetter(0)):
        count += _system_surveys(conn, address, list(group))
    return count


def _system_surveys(conn, address, surveys):
    count = 0
    system_row = conn.execute("SELECT name FROM systems WHERE system_address=?", (address,)).fetchone()
    if not system_row:
        return 0
    system = system_row[0]
    labels = defaultdict(list)
    ids = defaultdict(set)
    names = defaultdict(set)

    def claim(body_id, name):
        key = ring_hotspots.ring_key(name, system)
        if body_id is not None:
            ids[key].add(body_id)
            names[body_id].add(key)

    parents = set()
    for parent, raw in conn.execute(
        "SELECT body_id,rings FROM body_rings WHERE system_address=? AND source='spansh'", (address,)
    ):
        parents.add(parent)
        for item in json.loads(raw):
            label = item.get("name")
            if ring_hotspots.is_ring(label):
                labels[ring_hotspots.ring_key(label, system)].append(label)
                claim(item.get("body_id"), label)
    for body_id, label in conn.execute("SELECT body_id,body_name FROM ring_signals WHERE system_address=?", (address,)):
        claim(body_id, label)
    for _, body_id, label, _, _ in surveys:
        claim(body_id, label)
    for _, body_id, label, signals, at in surveys:
        key = ring_hotspots.ring_key(label, system)
        if len(labels[key]) != 1 or body_id in parents or ids[key] != {body_id} or names[body_id] != {key}:
            continue
        # Later positive witnesses may be private. Only this native survey
        # owns the stored JSON and date while its coverage remains complete.
        ring_hotspots.store(conn, address, system, body_id, labels[key][0], signals, at, "eddn", "complete")
        row = conn.execute(
            "SELECT source,coverage FROM ring_signals WHERE system_address=? AND body_id=?", (address, body_id)
        ).fetchone()
        count += tuple(row) == ("eddn", "complete")
    return count
