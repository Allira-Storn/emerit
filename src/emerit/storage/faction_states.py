# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Resolve BGS state evidence at the game times when a faction was observed."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache
from heapq import merge
from itertools import groupby
from operator import itemgetter
from typing import Any

from emerit.bgs import active_states_observed, bgs_state, bgs_states, roster_names

States = frozenset[str]


@dataclass(frozen=True, slots=True)
class StateReading:
    states: States
    complete: bool
    contested: bool = False

    @classmethod
    def stored(cls, display: str | None, active: str | None, marker: int | None) -> StateReading:
        try:
            listed = json.loads(active) if active else None
        except (ValueError, TypeError, RecursionError):
            listed = None
        valid = isinstance(listed, list) and all(bgs_state(value) for value in listed)
        states = frozenset(bgs_states(listed) if isinstance(listed, list) else ()) - {"None"}
        primary = bgs_state(display)
        if primary and primary != "None" and primary not in states:
            return cls(states | {primary}, False)
        return cls(states, valid and (marker == 1 or marker is None and len(states) > 1))

    @classmethod
    def from_owner(cls, owner: Mapping[str, Any]) -> StateReading | None:
        display, active = owner.get("FactionState"), owner.get("ActiveStates")
        if active_states_observed(display, active, "State"):
            states = bgs_states(item["State"] for item in (active or []))
            return cls(frozenset(states) - {"None"}, True)
        if isinstance(active, list) and all(isinstance(item, dict) and bgs_state(item.get("State")) for item in active):
            # The owner supplied two incompatible facts in the same reading.
            states = frozenset(bgs_states(item["State"] for item in active))
            return cls((states | {bgs_state(display)}) - {None, "None"}, False, True)
        return None

    @classmethod
    def merged(cls, readings: Iterable[StateReading]) -> StateReading:
        claims: set[str] = set()
        confirmed = set()
        contested = False
        for reading in readings:
            claims.update(reading.states)
            if reading.complete:
                confirmed.add(reading.states)
            contested |= reading.contested
        contested |= len(confirmed) > 1 or bool(confirmed and frozenset(claims) not in confirmed)
        return cls(frozenset(claims), bool(confirmed) and not contested, contested)


def retained(conn: sqlite3.Connection, address: int) -> dict[tuple[str, int, str], StateReading]:
    """The extra claims for a system's current jumps and dockings, keyed to the original observation."""
    return {
        (name, market, at): StateReading(frozenset(json.loads(states)), bool(complete), bool(contested))
        for name, market, at, states, complete, contested in conn.execute(
            "SELECT faction,market_id,observed_at,states,complete,contested FROM current_faction_state_evidence"
            " WHERE system_address=?",
            (address,),
        )
    }


def retain(
    conn: sqlite3.Connection, address: int, faction: str, market: int, at: str, incoming: Iterable[StateReading]
) -> None:
    """Preserve distinct claims at the current timestamp even outside historical coverage."""
    prior = conn.execute(
        "SELECT states,complete,contested FROM current_faction_state_evidence"
        " WHERE system_address=? AND faction=? AND market_id=? AND observed_at=?",
        (address, faction, market, at),
    ).fetchone()
    readings = list(incoming)
    if prior is not None:
        readings.append(StateReading(frozenset(json.loads(prior[0])), bool(prior[1]), bool(prior[2])))
    merged = StateReading.merged(readings)
    values = (json.dumps(sorted(merged.states), separators=(",", ":")), int(merged.complete), int(merged.contested))
    if prior is None or tuple(prior) != values:
        conn.execute(
            "INSERT INTO current_faction_state_evidence(system_address,faction,market_id,observed_at,"
            "states,complete,contested) VALUES (?,?,?,?,?,?,?) ON CONFLICT(system_address,faction,market_id)"
            " DO UPDATE SET observed_at=excluded.observed_at,states=excluded.states,complete=excluded.complete,"
            " contested=excluded.contested WHERE julianday(excluded.observed_at)"
            " >= julianday(current_faction_state_evidence.observed_at)",
            (address, faction, market, at, *values),
        )


@dataclass(slots=True)
class LocalWitness:
    observations: Callable[[str], dict[tuple[str, int | None], set[States]]]

    def alternatives(self, at: str, faction: str, market: int | None = None) -> set[States]:
        return self.observations(at).get((faction, market), set())

    def __call__(self, at: str, faction: str, states: Iterable[str], market: int | None = None) -> bool:
        return self.alternatives(at, faction, market) == {frozenset(states)}


def jump_readings(conn: sqlite3.Connection, address: int, faction: str, at: str) -> set[StateReading]:
    """Use exact observations, including clashing partial claims, to qualify the selected current jump."""
    return {
        StateReading.stored(*row)
        for row in conn.execute(
            "SELECT state,active_states,active_states_observed FROM faction_history"
            " WHERE system_address=? AND faction=? AND first_seen_at=?"
            " UNION ALL SELECT state,active_states,active_states_observed FROM faction_history"
            " WHERE system_address=? AND faction=? AND last_seen_at=? AND first_seen_at!=last_seen_at",
            (address, faction, at, address, faction, at),
        )
    }


def current_evidence(state: dict[str, Any], readings: set[StateReading], local: set[States]) -> None:
    """Combine compatible evidence at the selected source, without changing its place or timestamp."""
    evidence = StateReading.merged(
        (
            StateReading(frozenset(state["states"]), state["complete"]),
            *readings,
            *(StateReading(proof, True) for proof in local),
        )
    )
    if evidence.contested:
        state.update(state_conflict=True, complete=False, states=[], state=None)
        return
    if evidence.complete or evidence.states:
        states = sorted(evidence.states)
        state.update(states=states, complete=evidence.complete)
        if state["state"] not in states:
            state["state"] = states[0] if states else "None"


@dataclass(slots=True)
class SystemReadings:
    """Reuse exact source evidence for all markets of one system in one price calculation."""

    conn: sqlite3.Connection
    address: int
    witness: LocalWitness
    extra: dict[tuple[str, int, str], StateReading]
    jumps: dict[tuple[str, str], set[StateReading]] = field(default_factory=dict)
    qualified: dict[tuple[str, int, str], StateReading] = field(default_factory=dict)
    spans: dict[tuple[str, str, str], list[tuple[str, str, StateReading]]] = field(default_factory=dict)
    local: _LocalMarketHistory | None = None
    has_transfers: bool | None = None

    def qualify(
        self, market_id: int, observation: dict[str, Any], *, points: set[tuple[str, StateReading]] | None = None
    ) -> None:
        faction, at = observation["faction"], observation["at"]
        dock = market_id if observation["source"] == "amarrage" else None
        if dock is not None and (type(dock) is not int or dock <= 0):
            return
        readings = set()
        if dock is None:
            key = (faction, at)
            if key not in self.jumps:
                self.jumps[key] = jump_readings(self.conn, self.address, faction, at)
            readings = self.jumps[key]
        extra = self.extra.get((faction, dock or 0, at))
        if extra is not None:
            readings = readings | {extra}
        current_evidence(observation, readings, self.witness.alternatives(at, faction, dock))
        if points is not None and (
            observation["complete"] or observation.get("state_conflict") or observation["states"]
        ):
            claim = StateReading(
                frozenset(observation["states"]), observation["complete"], bool(observation.get("state_conflict"))
            )
            points.add((at, claim))
            self.qualified[faction, dock or 0, at] = claim

    def _spans(self, faction: str, first: str, last: str) -> list[tuple[str, str, StateReading]]:
        key = (faction, first, last)
        if key not in self.spans:
            self.spans[key] = [
                (start, end, StateReading.stored(display, active, marker))
                for start, end, display, active, marker in self.conn.execute(
                    "SELECT first_seen_at,last_seen_at,state,active_states,active_states_observed FROM faction_history"
                    " WHERE system_address=? AND faction=? AND first_seen_at<=? AND last_seen_at>=?",
                    (self.address, faction, last, first),
                )
            ]
        return self.spans[key]

    def quoted_under(
        self,
        market: int,
        faction: str,
        wanted: States,
        at: str,
        until: str,
        as_of: str,
        *,
        on_expiry: Callable[[str], None] | None = None,
    ) -> bool:
        """A witnessed direct quote and, on request, when recorded evidence will disqualify it."""
        proof = StateReading(wanted, True)
        intervals = set()
        for first, last, reading in self._spans(faction, at, at):
            if reading == proof:
                if at in (first, last):
                    intervals.add((at, at))
                if last <= until:
                    intervals.add((first, last))
        claims = [
            (stamp, reading)
            for source in (self.extra, self.qualified)
            for (name, port, stamp), reading in source.items()
            if name == faction and port in (0, market)
        ]
        if (at, proof) in claims or any(
            wanted in self.witness.alternatives(at, faction, port) for port in (None, market)
        ):
            intervals.add((at, at))
        if not intervals:
            return False
        if self.has_transfers is None:
            self.has_transfers = (
                self.conn.execute(
                    "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='station_owner_changes'"
                ).fetchone()
                is not None
            )
        transfer = None
        if self.has_transfers:
            row = self.conn.execute(
                "SELECT observed_at FROM station_owner_changes WHERE market_id=? AND observed_at>=?"
                " ORDER BY observed_at LIMIT 1",
                (market, at),
            ).fetchone()
            transfer = row[0] if row else None
            if transfer is not None and transfer <= as_of:
                return False
        if self.local is None:
            self.local = _local_market_history(self.conn, self.address)
        owners = self.local.owners.get(market, ())
        # At the quote, consider the last witnessed owner, including ties. A later handover
        # also breaks the link between this quote and the current station faction.
        prior = max((stamp for stamp, _ in owners if stamp <= at), default=at)
        if any(name != faction for stamp, name in owners if prior <= stamp <= as_of):
            return False
        claims.extend(
            (stamp, reading) for stamp, port, reading in self.local.states.get(faction, ()) if port in (0, market)
        )
        latest_proof_start = None
        for first, last in intervals:
            if any(first <= stamp <= as_of and faction not in names for stamp, names in self.local.rosters):
                continue
            evidence = [reading for stamp, reading in claims if first <= stamp <= last]
            evidence.extend(
                reading for start, end, reading in self._spans(faction, first, last) if end <= until or first <= start
            )
            if StateReading.merged((proof, *evidence)) == proof:
                if on_expiry is None:
                    return True
                # All matching intervals must lose their proof before the result changes.
                # A roster omission after the latest start breaks every surviving interval.
                latest_proof_start = max(first, latest_proof_start or first)
        if latest_proof_start is None:
            return False
        breaks = [transfer] if transfer is not None else []
        breaks.extend(stamp for stamp, name in owners if stamp >= prior and stamp > as_of and name != faction)
        breaks.extend(
            stamp
            for stamp, names in self.local.rosters
            if stamp >= latest_proof_start and stamp > as_of and faction not in names
        )
        if breaks:
            on_expiry(min(breaks))
        return True


@dataclass(slots=True)
class _LocalMarketHistory:
    owners: dict[int, list[tuple[str, str]]] = field(default_factory=dict)
    states: dict[str, list[tuple[str, int, StateReading]]] = field(default_factory=dict)
    rosters: list[tuple[str, frozenset[str]]] = field(default_factory=list)


def _local_market_history(conn: sqlite3.Connection, address: int) -> _LocalMarketHistory:
    """Read local claims only for a system where an earlier regime could explain a direct bid."""
    result = _LocalMarketHistory()
    for at, kind, indexed_market, payload in conn.execute(
        "SELECT timestamp,event,market_id,CASE WHEN length(CAST(payload AS BLOB))<=1048576 THEN payload END"
        " FROM journal_events INDEXED BY ix_journal_events_system WHERE system_address=?"
        " AND event IN ('FSDJump','CarrierJump','Location','Docked')",
        (address,),
    ):
        try:
            data = json.loads(payload)
        except (ValueError, TypeError, RecursionError):
            continue
        if not isinstance(data, dict) or data.get("SystemAddress", address) != address:
            continue
        owners = []
        if kind != "Docked" and isinstance(data.get("Factions"), list):
            members = data["Factions"]
            names = roster_names(data)
            if names is not None:
                result.rosters.append((at, names))
            owners.extend((0, member) for member in members)
        if kind == "Docked" or kind == "Location" and data.get("Docked") is True:
            market = data.get("MarketID", indexed_market)
            if type(market) is int and market > 0 and indexed_market in (None, market):
                owners.append((market, data.get("StationFaction")))
        for port, owner in owners:
            if not isinstance(owner, dict) or not isinstance(name := owner.get("Name"), str) or not name:
                continue
            reading = StateReading.from_owner(owner)
            if reading is None and (primary := bgs_state(owner.get("FactionState"))) and primary != "None":
                reading = StateReading(frozenset({primary}), False)
            if port:
                result.owners.setdefault(port, []).append((at, name))
            if reading is not None:
                result.states.setdefault(name, []).append((at, port, reading))
    return result


def periods(
    conn: sqlite3.Connection,
    address: int,
    faction: str,
    states: Sequence[str],
    witness: LocalWitness,
    *,
    observations: frozenset[tuple[str, StateReading]] = frozenset(),
    partial: bool = False,
) -> tuple[str | None, dict[str, Any] | None]:
    """Walk inclusive endpoints backwards until the current and previous supported regimes end."""
    wanted = frozenset(states) - {"None", ""}
    exact: dict[str, set[StateReading]] = {}
    for at, reading in observations:
        exact.setdefault(at, set()).add(reading)

    @cache
    def uncontested(boundary: str) -> bool:
        evidence = jump_readings(conn, address, faction, boundary)
        evidence.update(exact.get(boundary, ()))
        evidence.update(StateReading(proof, True) for proof in witness.alternatives(boundary, faction))
        return not StateReading.merged(evidence).contested

    # SQLite merges these indexed scans. A long history need not be read in full.
    rows = conn.execute(
        "SELECT last_seen_at AS at, history_id, 1, first_seen_at, state, active_states,"
        " active_states_observed FROM faction_history WHERE system_address=? AND faction=?"
        " UNION ALL SELECT first_seen_at AS at, history_id, 0, 0, NULL, NULL, NULL FROM faction_history"
        " WHERE system_address=? AND faction=? AND first_seen_at<last_seen_at ORDER BY at DESC",
        (address, faction, address, faction),
    )
    active: dict[int, tuple[StateReading, str, str]] = {}
    since = previous = None
    try:
        # A port observation is a point in time, including when it falls between two jump endpoints.
        points = ((stamp, None, None, None, None, None, None) for stamp in sorted(exact, reverse=True))
        timeline = merge(rows, points, key=itemgetter(0), reverse=True) if exact else rows
        for at, group in groupby(timeline, itemgetter(0)):
            departing = []
            direct = set(exact.get(at, ()))
            for _, identity, arriving, first, display, listed, marker in group:
                if identity is None:
                    continue
                if arriving:
                    active[identity] = (StateReading.stored(display, listed, marker), first, at)
                direct.add(active[identity][0])
                if first == at or not arriving:
                    departing.append(identity)
            direct.update(StateReading(proof, True) for proof in witness.alternatives(at, faction))
            evidence = StateReading.merged(direct)
            if not evidence.complete and not evidence.contested and not (partial and wanted <= evidence.states):
                spanning = (
                    item
                    for item, first, last in active.values()
                    if item.complete and first < at < last and uncontested(first) and uncontested(last)
                )
                if StateReading.merged((*direct, *spanning)).complete:
                    # Read through a compatible echo, but date a full regime only at its own endpoints.
                    # An earlier exact observation may still interrupt the spanning interval.
                    for identity in departing:
                        del active[identity]
                    continue
            if partial:
                # A repeated dominant state can date an existing price without proving the other active states.
                if evidence.contested or not wanted <= evidence.states:
                    break
                since = at
            elif not evidence.complete:
                break
            elif previous is not None:
                if evidence.states != frozenset(previous["states"]):
                    break
                previous["first"] = at
            elif evidence.states == wanted:
                since = at
            elif since is not None:
                previous = {"states": sorted(evidence.states), "first": at, "last": at}
            else:
                break
            for identity in departing:
                del active[identity]
    finally:
        rows.close()
    return since, previous
