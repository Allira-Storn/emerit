# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Local evidence for Odyssey hand-ins. A visit alone never proves which goods were handed in."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from emerit import merit_handoffs
from emerit.journal import power_goods
from emerit.powerplay import canonical_power, cycle_id, cycle_start, iso_utc, parse_timestamp
from emerit.rules import GameRules
from emerit.storage import repo

_ARRIVALS = merit_handoffs.ARRIVALS
_BREAKS = merit_handoffs.BREAKS
_SESSIONS = merit_handoffs.SESSIONS


def _single(origins: set[int | None]) -> int | None:
    return next(iter(origins)) if len(origins) == 1 else None


@dataclass(slots=True)
class _Receipt:
    """Two descriptions of the same hand-in can arrive in either order within a second."""

    specific: Counter[str] = field(default_factory=Counter)
    generic: Counter[str] = field(default_factory=Counter)
    sources: set[int | None] = field(default_factory=set)

    def update(self, items: Counter[str], specific: bool) -> Counter[str]:
        previous = self.specific | self.generic
        (self.specific if specific else self.generic).update(items)
        return (self.specific | self.generic) - previous

    def origin(self) -> int | None:
        if self.specific and self.generic and self.specific != self.generic:
            return None
        return _single(self.sources)


@dataclass(slots=True)
class _Delivery:
    """Compare adjacent full locker readings with each payment, in either journal order."""

    source: int | None
    window: timedelta
    first: datetime | None = None
    losses: list[tuple[datetime, int | None]] = field(default_factory=list)
    snapshots: list[datetime] = field(default_factory=list)
    receipts: dict[datetime, _Receipt] = field(default_factory=dict)
    interrupted_at: datetime | None = None

    def origin(self, at: datetime) -> int | None:
        if self.interrupted_at is not None and self.interrupted_at <= at + self.window:
            return None
        if self.receipts:
            # A single final locker update can cover many hand-ins. Use the named
            # resources, never a fixed merit rate, to distinguish their origins.
            return _single(
                {receipt.origin() for when, receipt in self.receipts.items() if timedelta() <= at - when <= self.window}
            )
        nearby = {address for when, address in self.losses if abs(when - at) <= self.window}
        if nearby:
            return _single(nearby)
        if any(when < at for when, _ in self.losses) or any(when >= at for when in self.snapshots):
            return None  # The resources are still on board.
        # With no itemized receipt, only the first short burst can use the single observed source.
        if self.first is not None and self.first <= at <= self.first + self.window:
            return self.source
        return None


@dataclass(slots=True)
class _Inventory:
    """A symbol has one source until mixed. Stock carried in from outside the trip has no source."""

    stock: Counter[str] = field(default_factory=Counter)
    origins: dict[str, int | None] = field(default_factory=dict)
    bag: Counter[str] = field(default_factory=Counter)
    full: bool = False
    uncertain: bool = False
    boarded: datetime | None = None
    pending: tuple[datetime, Counter[str]] | None = None
    delivery: _Delivery | None = None

    sources: dict[str, set[int]] = field(default_factory=dict)

    @property
    def traced(self) -> set[int]:
        return {address for sites in self.sources.values() for address in sites}

    def dock(self, at: datetime, window: timedelta, address: int, visits: dict) -> None:
        if self.delivery is None and any(origin != address for origin in visits):
            self.delivery = _Delivery(
                _single(set(self.origins.values())), window, interrupted_at=at if self.uncertain else None
            )

    def depart(self, visits: dict) -> None:
        if self.delivery and self.delivery.first and not self.delivery.losses and not self.delivery.receipts:
            # Never spend an inferred withdrawal twice. A later full snapshot can show
            # a remaining lot, but cannot prove an unseen hand-in by itself.
            self.uncertain = True
        self.delivery = None
        self.sources = {name: sites for name, sites in self.sources.items() if self.stock[name]}
        for address in tuple(visits):
            if address not in self.traced:
                del visits[address]

    def interrupt(self, at: datetime) -> None:
        self.uncertain = True
        self.bag.clear()
        self.pending = None
        self.boarded = None
        if self.delivery and self.delivery.interrupted_at is None:
            self.delivery.interrupted_at = at

    def collect(self, name: str, amount: int, system: int) -> None:
        if self.stock[name] and self.origins[name] != system:
            self.origins[name] = None
        else:
            self.origins[name] = system
        self.stock[name] += amount
        self.sources.setdefault(name, set()).add(system)

    def embark(self, system: int, at: datetime, window: timedelta) -> None:
        # A locker poll while still walking can report the pre-transfer stock.
        # Apply it before unloading the backpack. Only a near-boarding change
        # can describe the transfer itself.
        if self.pending is not None:
            when, stock = self.pending
            if at - when > window or stock == self.stock:
                self.snapshot(stock, when, None)
                self.pending = None
        for name, count in self.bag.items():
            self.collect(name, count, system)
        self.bag.clear()
        self.boarded = at
        if self.pending is not None:
            when, stock = self.pending
            self.snapshot(stock, when, system)
            self.pending = None

    def snapshot(self, stock: Counter[str], at: datetime, boarding: int | None) -> None:
        gained, lost = stock - self.stock, self.stock - stock
        if self.delivery:
            self.delivery.snapshots.append(at)
            if gained:
                self.interrupt(at)
            if lost:
                source = _single({self.origins[key] for key in lost})
                self.delivery.losses.append((at, source))
        for name, count in gained.items():
            if self.full and boarding is not None and not self.uncertain:
                self.collect(name, count, boarding)
            else:
                self.origins[name] = None
        self.stock = stock
        self.origins = {name: self.origins[name] for name in stock}
        self.full = True
        if not self.delivery:
            self.sources = {name: sites for name, sites in self.sources.items() if stock[name]}
        if not stock:
            self.uncertain = False

    def hand_in(self, at: datetime, amounts: Counter[str], window: timedelta, *, specific: bool) -> None:
        if self.delivery is None:
            # Even without a preceding visit, the receipt identifies an on-foot
            # hand-in. An absent pickup is not evidence for the receiving port.
            self.delivery = _Delivery(None, window, interrupted_at=at if self.uncertain else None)
        if not amounts:
            self.interrupt(at)
            return
        receipt = self.delivery.receipts.setdefault(at, _Receipt())
        for name, count in receipt.update(amounts, specific).items():
            source = self.origins.get(name) if self.stock[name] >= count else None
            receipt.sources.add(source)
            self.stock[name] -= count
            if self.stock[name] <= 0:
                del self.stock[name]
                self.origins.pop(name, None)

    def receive(self, ev: dict[str, Any], at: datetime, system: int | None, walking: bool, window: timedelta) -> None:
        if ev["event"] == power_goods.RECEIPT:
            amounts = Counter({x["Name"]: x["Count"] for x in ev.get("MicroResources", ())})
            self.hand_in(at, amounts, window, specific=True)
        elif ev["event"] == "BackpackChange" and walking and "Added" in ev and "Removed" in ev:
            for item in ev["Added"]:
                self.bag[item["Name"]] += item["Count"]
            for item in ev["Removed"]:
                name = item["Name"]
                if self.bag[name] < item["Count"]:
                    self.interrupt(at)
                    return
                self.bag[name] -= item["Count"]
                if not self.bag[name]:
                    del self.bag[name]
        elif ev["event"] == "ShipLocker" and "Items" in ev and "Data" in ev:
            stock = Counter({item["Name"]: item["Count"] for item in (*ev["Items"], *ev["Data"])})
            if walking:
                self.pending = (at, stock)
            else:
                boarding = system if self.boarded and at - self.boarded <= window else None
                self.snapshot(stock, at, boarding)
                self.boarded = None
        else:
            self.interrupt(at)


@dataclass(frozen=True, slots=True)
class Choice:
    """One net payment, visited collection systems and the delivery system (last option)."""

    event_id: int
    at: str
    merits: int
    options: tuple[tuple[int, str], ...]
    selected: int | None
    key: str = field(repr=False)
    automatic: bool = False
    stored: str | None = field(default=None, repr=False)
    local: int | None = None


@dataclass(slots=True)
class Candidate:
    depot: int | None
    visits: dict[int, dict[str, Any]]
    row: sqlite3.Row = field(repr=False)
    delivery: _Delivery | None = None
    linked: merit_handoffs.Evidence | None = None

    def choice(self, conn: sqlite3.Connection, name: str, merits: int) -> Choice:
        sites = tuple((address, visit["StarSystem"]) for address, visit in self.visits.items())
        local = self.depot if not self.linked else None
        options = (*sites, (self.depot, name)) if local is not None else sites
        key = _key(self.row, merits)
        stored = repo.get_meta(conn, key)
        selected = next((address for address, _ in options if str(address) == stored), None)
        at = self.row["timestamp"]
        if self.delivery:
            inferred = self.delivery.origin(parse_timestamp(at))
        else:
            inferred = _single(set(self.visits)) if self.linked and self.linked.certain else None
        automatic = stored is None and inferred in self.visits
        return Choice(
            self.row["event_id"],
            at,
            merits,
            options,
            inferred if automatic else selected,
            key,
            automatic,
            stored,
            local,
        )


def _key(row: sqlite3.Row, merits: int) -> str:
    # Event IDs can be reused after a replay. Bind the note to the private owner and native payment.
    identity = (row["commander_scope"], row["file_id"], row["line_no"], row["timestamp"], row["payload"], merits)
    return "merit_origin:" + hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def confirm(conn: sqlite3.Connection, choice: Choice, address: int | None) -> bool:
    """Save or clear a reviewed choice inside the window writer's transaction. Reject stale receipts."""
    owner = repo.active_journal_scope(conn)
    if (
        choice.automatic
        or not owner
        or (address is not None and (type(address) is not int or address not in dict(choice.options)))
    ):
        return False
    row = conn.execute(
        "SELECT commander_scope, file_id, line_no, timestamp, payload FROM journal_events"
        " WHERE event_id = ? AND commander_scope = ? AND event = 'PowerplayMerits'",
        (choice.event_id, owner),
    ).fetchone()
    if row is None or _key(row, choice.merits) != choice.key:
        return False
    if repo.get_meta(conn, choice.key) != choice.stored:
        return False
    # An explicit mixed hand-in must stay unresolved even when a later replay finds a likely source.
    repo.set_meta(conn, choice.key, "mixed" if address is None else str(address))
    return True


def candidates(conn: sqlite3.Connection, rules: GameRules, start: datetime, end: datetime) -> dict[int, Candidate]:
    """Combine documented payments with otherwise unexplained settlement hand-ins.

    Only completed visits in this cycle are clues. An observed lot can bridge
    sessions and earlier cycles until it is spent or its history breaks.
    """
    begin, finish = iso_utc(start), iso_utc(end)
    owner = repo.active_journal_scope(conn)
    if (
        not owner
        or not conn.execute(
            "SELECT 1 FROM journal_events WHERE event='PowerplayMerits' AND commander_scope=?"
            " AND timestamp>=? AND timestamp<? LIMIT 1",
            (owner, begin, finish),
        ).fetchone()
    ):
        return {}
    from emerit import trials

    verification = rules.verification
    window = timedelta(seconds=verification.handin_follow_seconds)
    inventory = _Inventory()
    margin = timedelta(
        seconds=max(
            verification.merits_pairing_seconds,
            verification.handin_follow_seconds,
            verification.bounty_pairing_seconds,
            verification.bounty_fallback_seconds,
            verification.donation_merits_lead_seconds,
            verification.donation_merits_follow_seconds,
            trials.HANDIN_LEAD.total_seconds(),
        )
    )
    result = {
        event_id: Candidate(None, link.sites, row, linked=link)
        for event_id, (row, link) in merit_handoffs.payments(conn, rules, owner, start, end, margin).items()
    }
    # Reconstruct only as far as the last empty locker for recorded items. Bare visits
    # are useful only in the cycle of the payment, even on a multi-cycle Recap.
    tick = iso_utc(cycle_start(cycle_id(start)))
    empty = conn.execute(
        "SELECT timestamp FROM journal_events WHERE event='ShipLocker' AND commander_scope=? AND timestamp<?"
        " AND CASE WHEN json_valid(payload) THEN json_type(payload,'$.Items')='array'"
        " AND json_array_length(payload,'$.Items')=0"
        " AND json_type(payload,'$.Data')='array' AND json_array_length(payload,'$.Data')=0 END"
        " ORDER BY timestamp DESC LIMIT 1",
        (owner, tick),
    ).fetchone()
    first = conn.execute(
        "SELECT min(timestamp) FROM journal_events WHERE event IN ('BackpackChange','ShipLocker') AND commander_scope=?"
        " AND timestamp>=? AND timestamp<? AND (event='BackpackChange' OR CASE WHEN json_valid(payload)"
        " THEN json_array_length(payload,'$.Items')>0 OR json_array_length(payload,'$.Data')>0 END)",
        (owner, empty[0] if empty else "", tick),
    ).fetchone()[0]
    # The tick can fall between arrival, disembarking and the locker reading.
    # Replay that stay from its start. Eligibility of bare visits is checked
    # against each payment below, independently of this reconstruction window.
    boundaries = (*_ARRIVALS, *_SESSIONS, *_BREAKS)
    prior = conn.execute(
        "SELECT timestamp FROM journal_events WHERE commander_scope=? AND timestamp<?"
        f" AND event IN ({','.join('?' for _ in boundaries)}) ORDER BY timestamp DESC LIMIT 1",
        (owner, first or tick, *boundaries),
    ).fetchone()
    since = prior[0] if prior else first or tick
    inventory.full = bool(empty and empty[0] < since)
    if not conn.execute(
        "SELECT 1 FROM journal_events WHERE event='Disembark' AND commander_scope=? AND timestamp>=? AND timestamp<?"
        " AND CASE WHEN json_valid(payload) THEN json_extract(payload,'$.OnPlanet') = 1"
        " OR json_extract(payload,'$.StationType') = 'OnFootSettlement' END LIMIT 1",
        (owner, since, finish),
    ).fetchone():
        contact = conn.execute(
            "SELECT event, CASE WHEN json_valid(payload) THEN json_extract(payload,'$.Type') END"
            " FROM journal_events WHERE event IN (?, 'PowerplayDeliver') AND commander_scope=?"
            " AND timestamp>=? AND timestamp<?",
            (power_goods.RECEIPT, owner, iso_utc(start - window), finish),
        )
        if not any(event == power_goods.RECEIPT or power_goods.delivery_symbol(name) for event, name in contact):
            return result
    names = (
        *_BREAKS,
        *_SESSIONS,
        *_ARRIVALS,
        *power_goods.EVENTS,
        "ApproachSettlement",
        "Disembark",
        "Embark",
        "Docked",
        "Undocked",
        "SupercruiseEntry",
        "PowerplayMerits",
        *trials.ASSIGNMENT_SOURCES,
    )
    rows = conn.execute(
        "SELECT event_id, event, file_id, line_no, commander_scope, timestamp, payload FROM journal_events"
        f" WHERE event IN ({','.join('?' for _ in names)}) AND commander_scope=? AND timestamp>=? AND timestamp<?"
        " ORDER BY timestamp, file_id, line_no, event_id",
        (*names, owner, since, iso_utc(end + margin)),
    )
    recent: dict[int, tuple[datetime, int]] = {}
    burst: list[int] = []
    last_payment: datetime | None = None
    visits: dict[int, tuple[datetime, dict[str, Any]]] = {}
    location: dict[str, Any] = {}
    settlement: int | None = None
    walking: int | None = None
    local_sources: list[tuple[datetime, float]] = []
    for row in rows:
        event = row["event"]
        if event in _SESSIONS:
            if walking is not None:
                inventory.interrupt(parse_timestamp(row["timestamp"]))
            if inventory.delivery:
                if inventory.delivery.first or inventory.delivery.losses or inventory.delivery.receipts:
                    inventory.depart(visits)
                else:
                    inventory.delivery = None
            # A new login must establish its own location. Retain the completed
            # visits as clues only, subject to the payment cycle below.
            location = {}
            settlement = walking = None
            inventory.boarded = None
            local_sources.clear()
            last_payment = None
            recent.clear()
            burst.clear()
            continue
        if event == "GameModeChange" and merit_handoffs.main_game(row):
            continue
        if event in _BREAKS:
            location = {}
            visits.clear()
            settlement = walking = None
            inventory = _Inventory()
            local_sources.clear()
            last_payment = None
            recent.clear()
            burst.clear()
            continue
        if not location and event not in _ARRIVALS and event not in power_goods.EVENTS:
            continue
        if (
            not visits
            and not recent
            and not inventory.delivery
            and event in trials.ASSIGNMENT_SOURCES
            and event not in ("PowerplayDeliver", power_goods.RECEIPT)
        ):
            continue
        try:
            ev = json.loads(row["payload"])
            at = parse_timestamp(row["timestamp"])
        except (ValueError, TypeError):
            ev = None
        if not isinstance(ev, dict):
            location = {}
            visits.clear()
            inventory = _Inventory()
            continue
        address = location.get("SystemAddress")
        if event == "PowerplayDeliver" and (symbol := power_goods.delivery_symbol(ev.get("Type"))):
            count = ev.get("Count")
            amounts = Counter({symbol: count}) if type(count) is int and 0 < count < 2**31 else Counter()
            inventory.hand_in(at, amounts, window, specific=False)
            continue
        if event in power_goods.EVENTS:
            receipt = power_goods.project({**ev, "event": event})
            if receipt is None:
                inventory.interrupt(at)
            else:
                previous = set(inventory.traced)
                inventory.receive(receipt, at, address, walking is not None, window)
                for spent in previous - inventory.traced:
                    visits.pop(spent, None)
            continue
        if event in _ARRIVALS:
            if inventory.delivery:
                inventory.depart(visits)
            if walking is not None:
                inventory.interrupt(at)
            inventory.boarded = None
            settlement = walking = None
            location = merit_handoffs.location(ev)
            if location and ev.get("Docked") is True and ev.get("StationType") != "OnFootSettlement":
                inventory.dock(at, window, location["SystemAddress"], visits)
        elif event in ("ApproachSettlement", "Disembark", "Embark", "Docked"):
            if type(ev.get("SystemAddress")) is not int or ev["SystemAddress"] != address:
                visits.clear()
                settlement = walking = None
                inventory = _Inventory()
                continue
            body = ev.get("BodyID")
            if event == "ApproachSettlement":
                settlement = body if type(body) is int else None
            elif event == "Disembark":
                if walking is not None:
                    inventory.interrupt(at)
                inventory.boarded = None
                at_settlement = ev.get("StationType") == "OnFootSettlement" or (
                    settlement is not None and body == settlement and ev.get("OnPlanet") is True
                )
                walking = body if at_settlement and type(body) is int else None
            elif event == "Embark":
                if walking is not None and type(body) is int and body == walking:
                    visits[address] = (at, location)
                    inventory.embark(address, at, window)
                elif walking is not None:
                    inventory.interrupt(at)
                walking = None
            elif ev.get("StationType") != "OnFootSettlement":
                inventory.dock(at, window, address, visits)
        elif event in ("Undocked", "SupercruiseEntry"):
            if inventory.delivery:
                inventory.depart(visits)
            if walking is not None:
                inventory.interrupt(at)
            settlement = walking = None
        elif event in trials.ASSIGNMENT_SOURCES:
            capacity = trials.assignment_capacity(rules, event, ev)
            if capacity is None:
                continue
            follow = lead = capacity[0]
            if event == "MissionCompleted" and ev.get("Donated"):
                follow = timedelta(seconds=verification.donation_merits_follow_seconds)
                lead = timedelta(seconds=verification.donation_merits_lead_seconds)
            local_sources = [source for source in local_sources if source[0] >= at]
            local_sources.append((at + follow, capacity[1]))
            # A data sale can follow a continuous burst of payments (AssignmentWatch).
            if event in trials.DATA_SALES and last_payment and at - last_payment <= trials.HANDIN_LEAD:
                for key in burst:
                    result.pop(key, None)
                burst.clear()
            for key, (paid, amount) in list(recent.items()):
                if paid < at - margin:
                    del recent[key]
                elif paid >= at - lead and amount <= capacity[1]:
                    result.pop(key, None)
        elif event == "PowerplayMerits" and inventory.delivery:
            if inventory.delivery.first is None:
                inventory.delivery.first = at
            if last_payment is None or at - last_payment > trials.HANDIN_LEAD:
                burst.clear()
            last_payment = at
            gained = ev.get("MeritsGained")
            if type(gained) is not int or gained <= 0 or not begin <= row["timestamp"] < finish:
                continue
            if any(at <= until and gained <= ceiling for until, ceiling in local_sources):
                continue
            # Reinforcement data must be handed in where it was collected. A second friendly
            # system cannot earn reinforcement through this remote hand-in.
            receiver = canonical_power(location.get("ControllingPower"))
            options = {
                origin: visit
                for origin, (when, visit) in visits.items()
                if origin != address
                and (cycle_id(at) == cycle_id(when) or origin in inventory.traced)
                and canonical_power(visit.get("ControllingPower")) != receiver
            }
            delivery = inventory.delivery
            matching = any(timedelta() <= at - when <= window for when in delivery.receipts)
            if matching and delivery.origin(at) == address:
                continue  # Goods collected here, even if other sites were visited.
            if delivery.receipts and not matching and not inventory.stock:
                continue  # Every typed lot is spent. The next local gain starts afresh.
            if options or matching:
                key = row["event_id"]
                if key in result:
                    continue
                burst.append(key)
                recent[key] = (at, gained)
                result[key] = Candidate(address, options, row, inventory.delivery)
    return result
