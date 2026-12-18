# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Resolve the places behind delayed Powerplay payments from the active commander's local records."""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from emerit.catalog import commodity_symbol
from emerit.journal import power_goods
from emerit.powerplay import iso_utc, parse_timestamp
from emerit.rules import GameRules

ARRIVALS = ("Location", "FSDJump", "CarrierJump")
SESSIONS = ("LoadGame", "Shutdown")
BREAKS = (
    "Died",
    "Resurrect",
    "GameModeChange",
    "NewCommander",
    "ClearSavedGame",
    "PowerplayDefect",
    "PowerplayJoin",
    "PowerplayLeave",
)
Place = dict[str, Any]
Sites = dict[int, Place]


def location(ev: Place) -> Place:
    """Retain the observed effect context, never a current catalogue estimate or a station."""
    if (
        type(ev.get("SystemAddress")) is not int
        or ev["SystemAddress"] <= 0
        or not isinstance(ev.get("StarSystem"), str)
        or not ev["StarSystem"]
        or not isinstance(ev.get("ControllingPower") or "", str)
    ):
        return {}
    return {
        key: ev[key]
        for key in (
            "SystemAddress",
            "StarSystem",
            "ControllingPower",
            "PowerplayState",
            "Powers",
            "PowerplayConflictProgress",
            "SystemFaction",
        )
        if key in ev
    }


def main_game(row: sqlite3.Row) -> bool:
    """A login announces MainGame again. Entering Operation already breaks continuity."""
    try:
        ev = json.loads(row["payload"])
    except (ValueError, TypeError):
        return False
    return isinstance(ev, dict) and ev.get("GameMode") == "MainGame"


def _rows(conn: sqlite3.Connection, owner: str, names: tuple[str, ...], begin: str, end: str):
    """Stream native lines. In particular a later rescan must not change ties within a file."""
    for row in conn.execute(
        "SELECT event_id,event,file_id,line_no,commander_scope,timestamp,payload FROM journal_events"
        f" WHERE event IN ({','.join('?' for _ in names)}) AND commander_scope=? AND timestamp>=? AND timestamp<?"
        " ORDER BY timestamp,file_id,line_no,event_id",
        (*names, owner, begin, end),
    ):
        try:
            ev = json.loads(row["payload"])
        except (ValueError, TypeError):
            ev = {}
        if row["event"] == "GameModeChange" and isinstance(ev, dict) and ev.get("GameMode") == "MainGame":
            continue
        yield row, row["event"], ev if isinstance(ev, dict) else {}


def _previous_location(conn: sqlite3.Connection, owner: str, begin: str) -> Place:
    names = (*ARRIVALS, *SESSIONS, *BREAKS)
    prior = conn.execute(
        f"SELECT payload FROM journal_events WHERE event IN ({','.join('?' for _ in names)})"
        " AND commander_scope=? AND timestamp<? ORDER BY timestamp DESC,file_id DESC,line_no DESC LIMIT 1",
        (*names, owner, begin),
    ).fetchone()
    try:
        ev = json.loads(prior[0]) if prior else None
    except (ValueError, TypeError):
        return {}
    return location(ev) if isinstance(ev, dict) and ev.get("event") in ARRIVALS else {}


def _symbol(name: Any) -> str:
    return commodity_symbol(name) if isinstance(name, str) else ""


@dataclass
class _Lot:
    """A partial removal cannot distinguish interchangeable units from different systems."""

    count: int = 0
    sites: Sites = field(default_factory=dict)
    unknown: bool = False

    def add(self, amount: int, place: Place) -> None:
        self.count += amount
        if place:
            self.sites[place["SystemAddress"]] = place
        else:
            self.unknown = True

    def remove(self, amount: int) -> None:
        self.count = max(0, self.count - amount)
        if not self.count:
            self.sites.clear()
            self.unknown = False


@dataclass(frozen=True)
class Evidence:
    kind: str
    sites: Sites
    certain: bool = True


def _positive(value: Any) -> bool:
    return type(value) is int and value > 0


def _salvage(conn: sqlite3.Connection, owner: str, symbols: set[str], begin: str, end: str) -> dict[int, Evidence]:
    """Track only symbols actually handed in. An explicit empty hold is a safe replay boundary."""
    empty = conn.execute(
        "SELECT timestamp FROM journal_events WHERE event='Cargo' AND commander_scope=? AND timestamp<?"
        " AND CASE WHEN json_valid(payload) THEN json_extract(payload,'$.Vessel') IS NOT 'SRV'"
        " AND json_type(payload,'$.Count')='integer' AND json_extract(payload,'$.Count')=0 END"
        " ORDER BY timestamp DESC LIMIT 1",
        (owner, begin),
    ).fetchone()
    since = empty[0] if empty else ""
    if not conn.execute(
        "SELECT 1 FROM journal_events WHERE event='CollectCargo' AND commander_scope=?"
        " AND timestamp>=? AND timestamp<? LIMIT 1",
        (owner, since, end),
    ).fetchone():
        return {}
    names = (
        *ARRIVALS,
        *SESSIONS,
        *BREAKS,
        "CollectCargo",
        "SearchAndRescue",
        "Cargo",
        "EjectCargo",
        "MarketSell",
        "MarketBuy",
        "CargoTransfer",
        "ShipyardSwap",
        "ShipyardNew",
        "ShipyardBuy",
    )
    lots: dict[str, _Lot] = defaultdict(_Lot)
    here = _previous_location(conn, owner, since) if since else {}
    links = {}
    for row, event, ev in _rows(conn, owner, names, since, end):
        if event in BREAKS or event.startswith("Shipyard"):
            lots.clear()
            here = {}
        elif event in SESSIONS:
            here = {}
        elif event in ARRIVALS:
            here = location(ev)
        elif event == "Cargo" and ev.get("Vessel", "Ship") == "Ship":
            count = ev.get("Count")
            if type(count) is int and count == 0:
                lots.clear()
            elif isinstance(ev.get("Inventory"), list):
                actual: dict[str, int] = defaultdict(int)
                for entry in ev["Inventory"]:
                    if isinstance(entry, dict) and _positive(entry.get("Count")):
                        actual[_symbol(entry.get("Name"))] += entry["Count"]
                for key in symbols:
                    lot = lots[key]
                    if actual[key] > lot.count:
                        lot.add(actual[key] - lot.count, {})
                    else:
                        lot.remove(lot.count - actual[key])
        elif event == "CargoTransfer":
            transfers = ev.get("Transfers")
            if not isinstance(transfers, list):
                lots.clear()
                continue
            for entry in transfers:
                if isinstance(entry, dict) and (key := _symbol(entry.get("Type"))) in symbols:
                    lots[key].unknown = True
        else:
            key = _symbol(ev.get("Name") if event == "SearchAndRescue" else ev.get("Type"))
            if key not in symbols:
                continue
            lot = lots[key]
            amount = ev.get("Count", 1 if event == "CollectCargo" else None)
            if not _positive(amount):
                lot.unknown = True
            elif event in ("CollectCargo", "MarketBuy"):
                lot.add(amount, here if event == "CollectCargo" else {})
            else:
                if event == "SearchAndRescue" and lot.sites and row["timestamp"] >= begin:
                    links[row["event_id"]] = Evidence(
                        "salvage", dict(lot.sites), not lot.unknown and amount <= lot.count
                    )
                lot.remove(amount)
    return links


def _reboot(ev: Place) -> bool:
    name = ev.get("Name")
    if not isinstance(name, str):
        return False
    key = name.lower().lstrip("$").removesuffix("_name;").removesuffix("_name").removeprefix("mission_")
    return key.split("_")[:2] in (["onfoot", "reboot"], ["onfoot", "rebootrestore"])


def _missions(conn: sqlite3.Connection, owner: str, ids: set[int], begin: str, end: str) -> dict[int, Evidence]:
    """Follow a reboot's native ID and destination. Donations are local even if a mission lists a destination."""
    active: dict[int, Place] = {}
    links = {}
    names = (
        "MissionAccepted",
        "MissionRedirected",
        "MissionFailed",
        "MissionAbandoned",
        "MissionCompleted",
        "ClearSavedGame",
        "NewCommander",
        "PowerplayDefect",
        "PowerplayLeave",
    )
    for row, event, ev in _rows(conn, owner, names, "", end):
        if event in BREAKS:
            active.clear()
            continue
        key = ev.get("MissionID")
        if not _positive(key) or key not in ids:
            continue
        if event == "MissionAccepted":
            active[key] = {"start": row["timestamp"], "reboot": _reboot(ev), "destination": ev.get("DestinationSystem")}
        elif event == "MissionRedirected" and key in active:
            active[key]["destination"] = ev.get("NewDestinationSystem")
            active[key]["start"] = row["timestamp"]
        else:
            accepted = active.pop(key, None)
            if (
                event != "MissionCompleted"
                or not accepted
                or row["timestamp"] < begin
                or ev.get("Donated")
                or not (accepted["reboot"] or _reboot(ev))
            ):
                continue
            wanted = {
                s.strip().casefold()
                for s in (ev.get("DestinationSystem"), accepted["destination"])
                if isinstance(s, str) and s.strip()
            }
            if not wanted:
                continue
            sites = {}
            try:
                through = iso_utc(parse_timestamp(row["timestamp"]) + timedelta(seconds=1))
            except (ValueError, OverflowError):
                continue
            for arrival, _, data in _rows(conn, owner, ARRIVALS, accepted["start"], through):
                if arrival["timestamp"] == row["timestamp"] and (arrival["file_id"], arrival["line_no"]) > (
                    row["file_id"],
                    row["line_no"],
                ):
                    continue
                place = location(data)
                if place and place["StarSystem"].strip().casefold() in wanted:
                    sites[place["SystemAddress"]] = place
            if sites:
                links[row["event_id"]] = Evidence("mission", sites, len(wanted) == 1)
    return links


def _receipts(conn: sqlite3.Connection, owner: str, begin: str, end: str) -> dict[int, Evidence]:
    symbols: set[str] = set()
    ids: set[int] = set()
    for _, event, ev in _rows(conn, owner, ("SearchAndRescue", "MissionCompleted"), begin, end):
        if event == "SearchAndRescue":
            if key := _symbol(ev.get("Name")):
                symbols.add(key)
        elif _positive(ev.get("MissionID")) and not ev.get("Donated"):
            ids.add(ev["MissionID"])
    receipts = _salvage(conn, owner, symbols, begin, end) if symbols else {}
    if ids:
        receipts.update(_missions(conn, owner, ids, begin, end))
    return receipts


def payments(
    conn: sqlite3.Connection, rules: GameRules, owner: str, start: datetime, end: datetime, margin: timedelta
) -> dict[int, tuple[sqlite3.Row, Evidence]]:
    """Link the effective action to nearby awards. The date of the payment controls the report period."""
    from emerit import trials

    begin, finish = iso_utc(start - margin), iso_utc(end + margin)
    receipts = _receipts(conn, owner, begin, finish)
    if (
        not receipts
        and not conn.execute(
            "SELECT 1 FROM journal_events WHERE event IN ('FSDJump','CarrierJump','Location')"
            " AND commander_scope=? AND timestamp>=? AND timestamp<? LIMIT 1",
            (owner, begin, finish),
        ).fetchone()
    ):
        return {}
    names = (*ARRIVALS, *SESSIONS, *BREAKS, *trials.ASSIGNMENT_SOURCES, "PowerplayMerits")
    here = _previous_location(conn, owner, begin)
    sources: deque = deque()
    pending: deque = deque()
    result = {}

    def resolve(payment):
        row, at, place, amount = payment
        possible: Sites = {}
        kinds: set[str] = set()
        certain = True
        for earliest, latest, ceiling, link in sources:
            if earliest <= at <= latest and amount <= ceiling:
                possible.update(link.sites)
                kinds.add(link.kind)
                certain &= link.certain
        if not possible or not place:
            return
        if len(kinds) > 1 and "salvage" in kinds:
            return
        if len(possible) == 1 and place["SystemAddress"] in possible and certain:
            return
        result[row["event_id"]] = (row, Evidence("salvage" if "salvage" in kinds else "action", possible, certain))

    for row, event, ev in _rows(conn, owner, names, begin, finish):
        try:
            at = parse_timestamp(row["timestamp"])
        except ValueError:
            continue
        while pending and (at - pending[0][1] > margin or event in (*SESSIONS, *BREAKS)):
            resolve(pending.popleft())
        if event in (*SESSIONS, *BREAKS):
            here = {}
            sources.clear()
            continue
        while sources and sources[0][1] < at - margin:
            sources.popleft()
        if event in ARRIVALS:
            here = location(ev)
        elif event == "PowerplayMerits":
            amount = ev.get("MeritsGained")
            if start <= at < end and _positive(amount):
                pending.append((row, at, here, amount))
        elif event == power_goods.RECEIPT or (
            event == "PowerplayDeliver" and power_goods.delivery_symbol(ev.get("Type"))
        ):
            continue  # These items are matched to the backpack, not local cargo.
        elif capacity := trials.assignment_capacity(rules, event, ev):
            follow, ceiling = capacity
            lead = timedelta()
            link = receipts.get(row["event_id"])
            if event in trials.DATA_SALES:
                lead = trials.HANDIN_LEAD
            elif event == "MissionCompleted":
                if ev.get("Donated"):
                    lead = timedelta(seconds=rules.verification.donation_merits_lead_seconds)
                    follow = timedelta(seconds=rules.verification.donation_merits_follow_seconds)
                elif link:
                    lead = follow = timedelta(seconds=rules.verification.handin_follow_seconds)
            if link or here:
                sources.append(
                    (at - lead, at + follow, ceiling, link or Evidence("local", {here["SystemAddress"]: here}))
                )
    for payment in pending:
        resolve(payment)
    return result
