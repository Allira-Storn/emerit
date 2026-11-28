# SPDX-License-Identifier: GPL-3.0-or-later
"""Local mineral extraction comparisons, independent of markets and Powerplay.

Rates use the requested commodity over complete on-site sessions. Equipment
signatures identify cutting families and sizes, not a complete ship build.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from typing import Any

from emerit.rules import METHODS, GameRules


class SearchFailure(ValueError):
    """A technical refusal key; the presentation owns the translated explanation."""


def number(value: Any, *, positive: bool = False) -> float | None:
    """Reject booleans, nonnumeric values and nonfinite measurements."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    result = float(value)
    return result if math.isfinite(result) and (result > 0 if positive else result >= 0) else None


def fingerprint(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Request:
    center: str
    radius: float
    commodity: str
    method: str = "configured"

    def checked(self, rules: GameRules) -> Request:
        if not self.center.strip():
            raise SearchFailure("center_missing")
        if number(self.radius, positive=True) is None or self.radius > 100_000:
            raise SearchFailure("radius_invalid")
        if self.commodity not in set(rules.asteroid) | set(rules.planetary):
            raise SearchFailure("commodity_invalid")
        if self.method not in (*METHODS, "configured"):
            raise SearchFailure("method_invalid")
        return self


@dataclass(frozen=True, slots=True)
class Context:
    methods: frozenset[str]
    capacity: int | None = None
    capacity_source: str = "unknown"
    tools: str | None = None
    ship: str | None = None
    loadout_at: str | None = None
    vehicle: str | None = None
    vehicle_at: str | None = None
    rig_limit: int | None = None
    role_key: str | None = None
    role_fingerprint: str | None = None
    methods_known: bool = True
    ring_context: Context | None = None
    ground_context: Context | None = None

    @property
    def key(self) -> str:
        values = (
            sorted(self.methods),
            self.capacity,
            self.capacity_source,
            self.tools,
            self.ship,
            self.loadout_at,
            self.vehicle,
            self.vehicle_at,
            self.rig_limit,
        )
        if (
            self.role_fingerprint is None
            and self.role_key is None
            and self.methods_known
            and self.ring_context is None
            and self.ground_context is None
        ):
            return fingerprint(values)
        return fingerprint(
            (
                values,
                self.role_key,
                self.role_fingerprint,
                self.methods_known,
                self.ring_context.key if self.ring_context is not None else None,
                self.ground_context.key if self.ground_context is not None else None,
            )
        )

    def for_kind(self, kind: str) -> Context:
        """Use the extraction role of this site without borrowing the other one."""
        if kind == "ring" and self.ring_context is not None:
            return self.ring_context
        if kind == "ground" and self.ground_context is not None:
            return self.ground_context
        return self


@dataclass(frozen=True, slots=True)
class Site:
    address: int
    system: str
    distance: float
    name: str
    kind: str
    class_key: str | None
    methods: frozenset[str]
    availability: str
    exploitation: str
    observed_at: str | None
    source: str
    distance_ls: float | None = None
    hotspot: bool | None = None
    reserve: str | None = None
    facts: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class Reference:
    session_id: int
    address: int
    site: str
    kind: str
    target_tons: float
    duration_s: float | None
    tools: str | None
    methods: frozenset[str]
    started_at: str
    ended_at: str
    complete: bool
    vehicle: str | None = None
    rigs: int | None = None
    intent_source: str | None = None
    owner_started_at: str | None = None
    owner_ended_at: str | None = None
    first_event_id: int | None = None
    last_event_id: int | None = None


@dataclass(frozen=True, slots=True)
class Option:
    site: Site
    methods: frozenset[str]
    rate: float | None
    rate_kind: str
    references: tuple[Reference, ...] = ()
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Result:
    request: Request
    context: Context
    comparable: tuple[Option, ...]
    leads: tuple[Option, ...]
    rejected: tuple[Option, ...]
    system_count: int
    received_at: str
    data_key: str
    role_generation: int | None = None
    input_context_key: str | None = field(default=None, kw_only=True)
    input_document_status: str | None = field(default=None, kw_only=True)


def presence_proof(site: Site) -> str:
    """Classify presence evidence, without claiming a faster method or a rate."""
    if site.kind == "ring" and site.hotspot is True:
        return "targeted_ring"
    if site.kind == "ground" and site.availability == "observed" and site.exploitation == "historical":
        return "targeted_ground"
    if site.class_key is not None and site.methods and site.availability != "incompatible":
        return "compatible"
    return "unknown"


def compare(
    request: Request,
    context: Context,
    sites: tuple[Site, ...],
    references: tuple[Reference, ...],
    *,
    system_count: int,
    received_at: str,
    data_key: str,
    rules: GameRules,
) -> Result:
    """Compare exact mineral rates; unknown stock or tools never create a rate."""
    request.checked(rules)
    active = context.methods & frozenset(METHODS)
    if request.method != "configured":
        active &= {request.method}
    if not active:
        raise SearchFailure(
            "role_methods_inactive"
            if context.ring_context is not None or context.ground_context is not None
            else "methods_inactive"
        )
    by_site: dict[tuple[int, str, str], list[Reference]] = {}
    for ref in references:
        by_site.setdefault((ref.address, ref.site, ref.kind), []).append(ref)
    comparable, leads, rejected = [], [], []
    for site in sites:
        equipment = context.for_kind(site.kind)
        selected = site.methods & active & equipment.methods
        candidates = by_site.get((site.address, site.name, site.kind), ())
        eligible = tuple(
            ref
            for ref in candidates
            if ref.complete
            and number(ref.target_tons) is not None
            and (ref.target_tons > 0 or bool(ref.intent_source))
            and number(ref.duration_s, positive=True) is not None
        )
        reasons: list[str] = []
        if not selected:
            reasons.append("method_incompatible")
        if site.availability == "incompatible":
            reasons.append("mineral_incompatible")
        if site.exploitation in ("exhausted", "skip"):
            reasons.append("unavailable_deposit")
        if reasons:
            rejected.append(Option(site, selected, None, "unknown", tuple(candidates), tuple(reasons)))
            continue
        if not equipment.methods_known:
            leads.append(Option(site, selected, None, "unknown", tuple(candidates), ("role_methods_unknown",)))
            continue
        ground_rigs = next(
            (ref.rigs for ref in sorted(eligible, key=lambda ref: ref.ended_at, reverse=True) if ref.rigs), None
        )
        measured = tuple(
            ref
            for ref in eligible
            if ref.methods
            and ref.methods <= selected
            and (
                (site.kind == "ring" and ref.tools and ref.tools == equipment.tools)
                or (
                    site.kind == "ground"
                    and ref.vehicle
                    and ref.vehicle == equipment.vehicle
                    and ref.rigs == ground_rigs
                    and ref.rigs is not None
                    and not isinstance(ref.rigs, bool)
                    and equipment.rig_limit is not None
                    and 0 < ref.rigs <= equipment.rig_limit
                )
            )
        )
        # A body's depleted historical stock cannot be advertised as available.
        if measured and site.availability == "observed" and site.exploitation != "unknown":
            rate = 3600 * sum(ref.target_tons for ref in measured) / sum(ref.duration_s for ref in measured)
            comparable.append(
                Option(site, frozenset().union(*(ref.methods for ref in measured)), rate, "historical", measured)
            )
        else:
            if not (equipment.vehicle if site.kind == "ground" else equipment.tools):
                reasons.append("tools_unknown")
            elif eligible and not measured:
                reasons.append("equipment_or_method_unmatched")
            else:
                reasons.append("no_complete_reference")
            leads.append(Option(site, selected, None, "unknown", tuple(candidates), tuple(reasons)))
    comparable.sort(
        key=lambda option: (-float(option.rate), option.site.distance, option.site.system.casefold(), option.site.name)
    )
    presence_rank = {"observed": 0, "possible": 1, "unknown": 2}
    proof_rank = {"targeted_ring": 0, "targeted_ground": 0, "compatible": 1, "unknown": 2}
    leads.sort(
        key=lambda option: (
            presence_rank[option.site.availability],
            proof_rank[presence_proof(option.site)],
            option.site.distance,
            option.site.system.casefold(),
            option.site.name,
        )
    )
    rejected.sort(key=lambda option: (option.site.distance, option.site.system.casefold(), option.site.name))
    return Result(
        request, context, tuple(comparable), tuple(leads), tuple(rejected), system_count, received_at, data_key
    )
