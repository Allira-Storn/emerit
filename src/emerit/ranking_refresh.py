# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Validity of a destination's previously calculated estimate on the next ranking snapshot."""

from __future__ import annotations

import hashlib
import json
import math
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime

from emerit.powerplay import parse_timestamp
from emerit.storage import ranking_revisions, repo


@dataclass(slots=True)
class Validity:
    now: datetime
    thresholds: tuple[float, ...]
    until: float = math.inf
    origins: set[int] | None = field(default_factory=set)
    means: set[str] = field(default_factory=set)
    instant: float = field(init=False)

    def __post_init__(self):
        self.instant = self.now.timestamp()

    def include_origins(self, places, index):
        # An unbounded cargo comparison can include the entire power. Its conservative
        # dependency is the shared territory rather than thousands of addresses per row.
        if self.origins is None:
            return
        if len(places) > 64:
            self.origins = None
            return
        self.origins.update(item[index].address for item in places)
        if len(self.origins) > 64:
            self.origins = None

    def limit(self, seconds: float) -> None:
        if seconds >= 0:
            self.until = min(self.until, self.instant + seconds)

    def age(self, hours: float) -> None:
        for boundary in self.thresholds:
            self.limit((boundary - hours) * 3600)


observing: ContextVar[Validity | None] = ContextVar("destination_validity", default=None)


def uncertain_clock() -> None:
    current = observing.get()
    if current is not None:
        current.limit(0)


@dataclass(frozen=True, slots=True)
class Row:
    order: tuple
    digest: bytes
    until: float
    origins: tuple[int, ...] | None
    means: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ReusedRow:
    system_address: int
    status: str
    source: Row
    frame: bytes


@dataclass(slots=True)
class Baseline:
    owner: object
    context: dict
    moment: datetime
    shared: str
    means: dict[str, int]
    revision: int
    rows: dict[int, Row] = field(default_factory=dict)
    run: int | None = None
    catalogue: object = None


def _shared_metadata(conn):
    # Scheduling, display preferences and publications are not source facts. Hash the remaining
    # metadata in place, retaining no values in the cache (including any personal settings).
    rows = conn.execute(
        "SELECT key,value FROM meta WHERE key NOT LIKE 'job:%' AND key NOT LIKE 'share:%'"
        " AND key NOT LIKE 'ranking:%' AND (key NOT LIKE 'ui:%' OR key IN ('ui:mining_capacity','ui:ground_route')"
        " OR key LIKE 'ui:tracked_outing:%') ORDER BY key"
    )
    digest = hashlib.sha256()
    for row in rows:
        # Older profiles can contain opaque SQLite blobs in otherwise textual preferences.
        for value in row:
            data = value if isinstance(value, bytes) else str(value).encode("utf-8")
            digest.update(type(value).__name__.encode("ascii") + b"\0")
            digest.update(len(data).to_bytes(8, "big"))
            digest.update(data)
    return digest.hexdigest()


class Refresh:
    """A private index into the last native publication, staged until the next publication commits."""

    def __init__(self, owner, context, moment, previous):
        self.owner, self.context, self.moment = owner, context, moment
        self.previous = previous
        self.next = None
        self.dirty = set()
        self.origins_changed = False
        self.changed_means = set()
        self.reused = 0
        self.pending = None

    def prepare(self, conn, shared_inputs, own, means, universe):
        from emerit import ranking_admission

        if not ranking_revisions.available(conn):
            self.previous = None
            return
        revision = conn.execute("SELECT coalesce(max(revision),0) FROM main.ranking_input_changes").fetchone()[0]
        schema_version = conn.execute("PRAGMA main.schema_version").fetchone()[0]
        # Bound each shared model independently. Some fleets share the same history between many
        # hulls, and native dataclass equality intentionally omits parts of that history.
        try:
            parts = [ranking_admission.input_digest(part) for part in shared_inputs]
        except ranking_admission.RankingAdmissionError:
            self.previous = None
            return
        signature = ranking_admission.input_digest((schema_version, parts, _shared_metadata(conn)))
        self.next = Baseline(self.owner, self.context, self.moment, signature, means, revision)
        old = self.previous
        if (
            old is None
            or old.owner is not self.owner
            or old.context != self.context
            or self.moment < old.moment
            or signature != old.shared
            or old.run is None
            or old.revision > revision
        ):
            self.previous = None
            return
        self.changed_means = {k for k in means.keys() | old.means.keys() if means.get(k) != old.means.get(k)}
        # Stream the committed changes since this scan, even after a long offline interval.
        # The in-memory set is bounded by the current destinations and their potential origins.
        changes = conn.execute(
            "SELECT i.domain, CASE i.domain WHEN 'port' THEN s.system_address ELSE i.owner END"
            " FROM main.ranking_input_changes i LEFT JOIN stations s ON i.domain='port' AND s.market_id=i.owner"
            " WHERE i.revision>? ORDER BY i.revision",
            (old.revision,),
        )
        for domain, address in changes:
            if domain not in ("port", "system"):
                self.previous = None
                return
            # Station moves and deletions also record the former system.
            if address in universe or address in own:
                self.dirty.add(address)
        # A historical market can also affect the fleet calibrations. Their newly calculated
        # values were compared above, including the personal observations behind each hull.
        self.origins_changed = bool(self.dirty.intersection(own))

    def receive(self, conn, address, name, *, mining_candidate=True):
        if self.previous is None or address in self.dirty:
            return None
        old = self.previous.rows.get(address)
        if (
            old is None
            or (self.origins_changed if old.origins is None else not self.dirty.isdisjoint(old.origins))
            or not self.changed_means.isdisjoint(old.means)
            or self.moment != self.previous.moment
            and self.moment.timestamp() >= old.until
        ):
            return None
        record = repo.candidate_refresh_values(conn, self.previous.run, address)
        if record is None or name and name != record["system_name"]:
            return None
        bindings = (1, *record)
        try:
            frame = repo._candidate_binding_frame(bindings)
        except repo.CandidateWriteError:
            return None
        if hashlib.sha256(frame).digest() != old.digest:
            return None
        evidence = json.loads(bindings[-1])
        # A buyer can join or leave mining through a change in a remote support's
        # rings, while the same address remains eligible for an independent activity.
        had_mining = not evidence.get("activities_without_mining")
        if had_mining != mining_candidate:
            return None
        if self.previous.moment != self.moment and _redate(evidence, self.moment):
            bindings = (*bindings[:-1], repo._candidate_json(evidence))
            frame = repo._candidate_binding_frame(bindings)
        self.pending = ReusedRow(address, record["status"], old, frame)
        return self.pending


def _redate(evidence, moment):
    """Recompute displayed elapsed times from their own timestamps, using the native precision."""
    changed = False
    for quote in evidence.get("alternatives") or ():
        stamp = quote.get("confirmed_at") or quote.get("observed_at")
        if stamp and quote.get("age_hours") is not None:
            age = round((moment - parse_timestamp(stamp)).total_seconds() / 3600, 1)
            if age != quote["age_hours"]:
                quote["age_hours"] = age
                changed = True
    drop = (evidence.get("verification") or {}).get("res_drop")
    if drop and drop.get("at") and drop.get("age_days") is not None:
        days = round((moment - parse_timestamp(drop["at"])).total_seconds() / 86400, 1)
        if days != drop["age_days"]:
            drop["age_days"] = days
            changed = True
    return changed


active: ContextVar[Refresh | None] = ContextVar("destination_refresh", default=None)
