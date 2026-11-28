# SPDX-License-Identifier: GPL-3.0-or-later
"""Select one observed roster and retain independently reported members."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field

from emerit.storage import faction_states


@dataclass(slots=True)
class Admission:
    current: bool = True
    selected: bool = True
    protected: set[str] = field(default_factory=set)
    replace_equal: bool = False
    retain_states: bool = False
    supplement_economy: bool = False
    restored: list[tuple[dict, str]] = field(default_factory=list)


_PRIORITY = {"journal": 0, "eddn": 1, "archive": 2, "spansh": 3}
_STATE_FIELDS = ("name", "influence", "state", "active", "active_observed", "pending", "recovering")


def _priority(source, members, controller, economy=None):
    return (
        _PRIORITY.get(source, 4),
        source,
        members,
        controller is None,
        controller or "",
        economy is None,
        economy or "",
    )


def _older_members(conn, address, at, names):
    marks = ",".join("?" for _ in names)
    conn.execute(
        f"DELETE FROM system_factions WHERE system_address=? AND julianday(observed_at)<julianday(?)"
        f" AND faction NOT IN ({marks})",
        (address, at, *names),
    )


def _partials(conn, address, entries, at, source, protected):
    result = Admission(selected=False, protected={e["name"] for e in entries}, replace_equal=True, retain_states=True)
    for entry in entries:
        name = entry["name"]
        reading = json.dumps({k: entry[k] for k in _STATE_FIELDS if k in entry}, sort_keys=True, separators=(",", ":"))
        prior = conn.execute(
            "SELECT julianday(?)-julianday(observed_at),source,reading FROM partial_faction_reports"
            " WHERE system_address=? AND faction=?",
            (at, address, name),
        ).fetchone()
        if prior is not None and prior[0] is None:
            prior = None
        if prior and (
            prior[0] < 0 or prior[0] == 0 and _priority(source, reading, None) > _priority(prior[1], prior[2], None)
        ):
            continue
        if prior is None or (prior[0], prior[1], prior[2]) != (0, source, reading):
            conn.execute(
                "INSERT INTO partial_faction_reports VALUES(?,?,?,?,?)"
                " ON CONFLICT(system_address,faction) DO UPDATE SET observed_at=excluded.observed_at,"
                " source=excluded.source,reading=excluded.reading",
                (address, name, at, source, reading),
            )
    for name in sorted(result.protected - protected):
        chosen = conn.execute(
            "SELECT reading,source FROM partial_faction_reports WHERE system_address=? AND faction=?"
            " AND julianday(observed_at)=julianday(?)",
            (address, name, at),
        ).fetchone()
        if chosen:
            result.restored.append((json.loads(chosen[0]), chosen[1]))
    return result


def _contested(conn, address, at, old, new, selected):
    """Keep state evidence on both sides even when a member only occurs in the losing packet."""
    result = Admission(selected=selected, replace_equal=selected, retain_states=True)
    if not selected:
        result.protected.update(new)
    evidence = faction_states.retained(conn, address)
    rows = conn.execute(
        "SELECT faction,state,active_states,active_states_observed FROM system_factions"
        " WHERE system_address=? AND julianday(observed_at)=julianday(?)",
        (address, at),
    ).fetchall()
    for name, state, active, marker in rows:
        if selected and name in old and name not in new:
            partial = conn.execute(
                "SELECT source,reading FROM partial_faction_reports WHERE system_address=? AND faction=?"
                " AND julianday(observed_at)=julianday(?)",
                (address, name, at),
            ).fetchone()
            if partial:
                result.restored.append((json.loads(partial[1]), partial[0]))
            else:
                conn.execute("DELETE FROM system_factions WHERE system_address=? AND faction=?", (address, name))
        if name in old or name in new:
            readings = [faction_states.StateReading.stored(state, active, marker)]
            if prior := evidence.get((name, 0, at)):
                readings.append(prior)
            faction_states.retain(conn, address, name, 0, at, readings)
    return result


def admit(conn, address, entries, at, source, complete, controller=None, economy=None) -> Admission:
    """Update witnesses inside the same transaction that writes the current members."""
    names = {entry["name"] for entry in entries}
    try:
        head = conn.execute(
            "SELECT source,members,controller,economy,julianday(?)-julianday(observed_at) FROM system_faction_rosters"
            " WHERE system_address=?",
            (at, address),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if str(exc) != "no such table: system_faction_rosters":
            raise
        # Old database writers can replay local archives before applying the next migration.
        newer = conn.execute(
            "SELECT 1 FROM system_factions WHERE system_address=? AND julianday(observed_at)>julianday(?) LIMIT 1",
            (address, at),
        ).fetchone()
        if newer:
            return Admission(current=False, selected=False)
        if complete is not False:
            _older_members(conn, address, at, names)
        return Admission()
    if head and head[4] is None:
        head = None
    if head and head[4] < 0:
        return Admission(current=False, selected=False)
    if head is None:
        # A latest legacy reading has no packet to reconstruct; retain its dated members.
        newer = conn.execute(
            "SELECT 1 FROM system_factions f WHERE f.system_address=? AND julianday(f.observed_at)>julianday(?)"
            " AND NOT EXISTS(SELECT 1 FROM partial_faction_reports p WHERE p.system_address=f.system_address"
            " AND p.faction=f.faction AND julianday(p.observed_at)=julianday(f.observed_at)) LIMIT 1",
            (address, at),
        ).fetchone()
        if newer:
            return Admission(current=False, selected=False)
    tied = head is not None and head[4] == 0
    old_names = set(json.loads(head[1])) if tied else set()
    if complete is False or complete is None and head is not None:
        return _partials(conn, address, entries, at, source, old_names)
    if complete is None:
        _older_members(conn, address, at, names)
        return Admission()
    members = json.dumps(sorted(names), ensure_ascii=False, separators=(",", ":"))
    if tied and (source, members, controller, economy) == tuple(head[:4]):
        return Admission()
    selected = not tied or _priority(source, members, controller, economy) < _priority(*head[:4])
    if tied and old_names != names:
        result = _contested(conn, address, at, old_names, names, selected)
    else:
        result = Admission(selected=selected, replace_equal=selected, protected=set() if selected else names)
    if not selected:
        result.supplement_economy = head[3] is None
    if selected:
        conn.execute(
            "INSERT INTO system_faction_rosters VALUES(?,?,?,?,?,?) ON CONFLICT(system_address) DO UPDATE SET"
            " observed_at=excluded.observed_at,source=excluded.source,"
            " members=excluded.members,controller=excluded.controller,economy=excluded.economy",
            (address, at, source, members, controller, economy),
        )
        _older_members(conn, address, at, names)
        conn.execute(
            "DELETE FROM partial_faction_reports WHERE system_address=? AND julianday(observed_at)<julianday(?)",
            (address, at),
        )
        conn.execute(
            "DELETE FROM current_faction_state_evidence AS e WHERE system_address=? AND market_id=0"
            " AND julianday(observed_at)<julianday(?) AND NOT EXISTS(SELECT 1 FROM system_factions f"
            " WHERE f.system_address=e.system_address AND f.faction=e.faction)",
            (address, at),
        )
    return result
