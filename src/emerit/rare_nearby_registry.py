# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Pure, bounded transitions between admitted nearby results and plan inputs."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, fields, replace
from typing import Any, Literal

from emerit import rare_nearby
from emerit.rare_plan_hint import NearbyHint, NearbyReference, OriginHint, SourceKey

Owner = Literal["here", "consulted", "side"]
RamSource = tuple[str, int]
ContentKey = str
PublicationStatus = Literal["changed", "date_only", "duplicate", "empty", "rejected"]
MAX_CENTRES = 8
_OWNERS: tuple[Owner, ...] = ("here", "consulted", "side")


@dataclass(frozen=True, slots=True)
class CenterEntry:
    address: int
    latest_received: rare_nearby.Result
    effective: NearbyReference | None


@dataclass(frozen=True, slots=True)
class RegistryState:
    entries: tuple[CenterEntry, ...] = ()
    bindings: tuple[tuple[Owner, int | None], ...] = tuple((owner, None) for owner in _OWNERS)
    next_epoch: int = 1


@dataclass(frozen=True, slots=True)
class Publication:
    state: RegistryState
    changed_centres: tuple[int, ...]
    retired_centres: tuple[int, ...]
    status: PublicationStatus


def _positive(value: object) -> bool:
    return type(value) is int and value > 0


def _ram_source(value: object) -> bool:
    return (
        type(value) is tuple
        and len(value) == 2
        and type(value[0]) is str
        and bool(value[0])
        and type(value[1]) is int
        and value[1] >= 0
    )


def _scalar_tuple(value: object) -> bool:
    if value is None or type(value) in (str, int, bool):
        return True
    if type(value) is float:
        return math.isfinite(value)
    return type(value) is tuple and all(_scalar_tuple(item) for item in value)


def _checked_source(result: rare_nearby.Result) -> SourceKey:
    if not isinstance(result, rare_nearby.Result):
        raise ValueError("invalid nearby result")
    identity, generation = result.database_identity, result.database_generation
    if (
        type(identity) is not tuple
        or len(identity) != 3
        or type(identity[0]) is not str
        or not identity[0]
        or type(identity[1]) is not int
        or identity[1] < 0
        or not _positive(identity[2])
        or type(generation) is not int
        or generation < 0
    ):
        raise ValueError("invalid nearby source")
    return identity[0], identity[1], identity[2], generation


def _checked(result: rare_nearby.Result) -> SourceKey:
    source = _checked_source(result)
    if not isinstance(result.request, rare_nearby.Request):
        raise ValueError("invalid nearby request")
    result.request.checked()
    if (
        not _positive(result.center_address)
        or type(result.center_name) is not str
        or not result.center_name.strip()
        or type(result.searched_at) is not str
        or not result.searched_at
        or type(result.center_coordinates) is not tuple
        or len(result.center_coordinates) != 3
        or any(type(value) not in (int, float) or not math.isfinite(value) for value in result.center_coordinates)
        or type(result.offers) is not tuple
        or type(result.leads) is not tuple
        or len(result.offers) + len(result.leads) > rare_nearby.MAX_PAIRS
        or type(result.reasons) is not tuple
        or any(type(reason) is not str for reason in result.reasons)
    ):
        raise ValueError("invalid nearby content")
    for count, maximum in (
        (result.markets_seen, rare_nearby.MAX_MARKETS),
        (result.markets_inspected, rare_nearby.MAX_INSPECTED),
        (result.candidate_pairs, rare_nearby.MAX_PAIRS),
    ):
        if type(count) is not int or not 0 <= count <= maximum:
            raise ValueError("invalid nearby coverage")
    for kind, items in (("offer", result.offers), ("lead", result.leads)):
        for item in items:
            if (
                not isinstance(item, rare_nearby.Offer)
                or not _positive(item.market_id)
                or not _positive(item.system_address)
                or type(item.commodity) is not str
                or not item.commodity
                or type(item.system) is not str
                or not item.system.strip()
                or type(item.station) is not str
                or not item.station.strip()
                or item.kind != kind
                or type(item.coordinates) is not tuple
                or len(item.coordinates) != 3
                or any(type(value) not in (int, float) or not math.isfinite(value) for value in item.coordinates)
                or type(item.distance) not in (int, float)
                or not math.isfinite(item.distance)
                or item.distance < 0
                or type(item.snapshot_ids) is not tuple
                or any(not _positive(identity) for identity in item.snapshot_ids)
                or type(item.snapshot_hashes) is not tuple
                or any(type(digest) is not str for digest in item.snapshot_hashes)
                or (item.price is not None and not _positive(item.price))
                or (item.stock is not None and (type(item.stock) is not int or item.stock < 0))
                or type(item.quote_not_unique) is not bool
                or (item.station_closed is not None and type(item.station_closed) is not bool)
                or not all(_scalar_tuple(getattr(item, field.name)) for field in fields(item))
            ):
                raise ValueError("invalid nearby offer")
    if not _scalar_tuple(result.discovery_usage) or not _scalar_tuple(result.proof_usage):
        raise ValueError("invalid nearby usage")
    return source


def useful_signature(result: rare_nearby.Result) -> ContentKey | None:
    """Describe useful facts, excluding the search clock and execution counters."""
    source = _checked(result)
    if not result.offers and not result.leads:
        return None

    def hint_facts(item: rare_nearby.Offer) -> dict[str, Any]:
        facts = asdict(item)
        # Seller-list-only details are not dependencies of the existing hint
        # handed to system sheets. Keep its historical content key stable.
        for name in (
            "approach_ls",
            "rarity_origin",
            "rarity_conflict",
            "confirmed_at",
            "seller_identity_confirmed",
            "rarity_market_id",
            "contrary_market_id",
            "contrary_at",
        ):
            facts.pop(name, None)
        return facts

    content = {
        "version": 1,
        "source": source,
        "center_address": result.center_address,
        "center_name": result.center_name,
        "center_coordinates": result.center_coordinates,
        "radius": float(result.request.radius),
        "offers": [hint_facts(item) for item in result.offers],
        "leads": [hint_facts(item) for item in result.leads],
        "reasons": result.reasons,
        "markets_seen": result.markets_seen,
        "markets_inspected": result.markets_inspected,
        "candidate_pairs": result.candidate_pairs,
    }
    encoded = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def project_result(result: rare_nearby.Result) -> NearbyHint:
    """Project identities and dated coverage without lending old quotes to a plan."""
    source = _checked(result)
    candidates: list[OriginHint] = []
    seen: set[tuple[int, str]] = set()
    for item in (*result.offers, *result.leads):
        key = item.market_id, item.commodity
        if key not in seen:
            seen.add(key)
            candidates.append(OriginHint(item.market_id, item.commodity, item.system_address))
    return NearbyHint(
        source=source,
        center_address=result.center_address,
        center_name=result.center_name,
        radius=float(result.request.radius),
        searched_at=result.searched_at,
        candidates=tuple(candidates),
        reasons=result.reasons,
        markets_seen=result.markets_seen,
        markets_inspected=result.markets_inspected,
        candidate_pairs=result.candidate_pairs,
    )


def bind_owner(state: RegistryState, owner: Owner, address: int | None) -> RegistryState:
    """Protect one native controller's current centre without creating a receipt."""
    if owner not in _OWNERS or (address is not None and not _positive(address)):
        raise ValueError("invalid nearby owner binding")
    bindings = tuple((key, address if key == owner else value) for key, value in state.bindings)
    return state if bindings == state.bindings else replace(state, bindings=bindings)


def reference_for(state: RegistryState, address: int) -> NearbyReference | None:
    """Read an effective reference without changing recency or its admission epoch."""
    if not _positive(address):
        raise ValueError("invalid nearby centre")
    return next((entry.effective for entry in state.entries if entry.address == address), None)


def clear_incompatible_source(state: RegistryState, *, known_source: RamSource) -> Publication:
    """Retire known foreign sources while preserving the global epoch allocator."""
    if not _ram_source(known_source):
        return Publication(state, (), (), "rejected")
    entries = tuple(
        entry
        for entry in state.entries
        if (entry.latest_received.database_identity[0], entry.latest_received.database_generation) == known_source
    )
    if len(entries) == len(state.entries):
        return Publication(state, (), (), "duplicate")
    retired = tuple(entry.address for entry in state.entries if entry not in entries)
    return Publication(replace(state, entries=entries), (), retired, "changed")


def publish(state: RegistryState, result: rare_nearby.Result, *, known_source: RamSource) -> Publication:
    """Adopt one guarded result, keeping effective identity stable on date-only updates."""
    if not _ram_source(known_source):
        return Publication(state, (), (), "rejected")
    try:
        source = _checked(result)
        if (source[0], source[3]) != known_source:
            return Publication(state, (), (), "rejected")
        signature = useful_signature(result)
    except (TypeError, ValueError, OverflowError):
        return Publication(state, (), (), "rejected")
    cleared = clear_incompatible_source(state, known_source=known_source)
    state = cleared.state
    old = next((entry for entry in state.entries if entry.address == result.center_address), None)
    if old is not None and old.latest_received == result:
        return Publication(state, (), cleared.retired_centres, "duplicate")
    effective = old.effective if old is not None else None
    old_signature = effective.content_key if effective is not None else None
    changed: tuple[int, ...] = ()
    status: PublicationStatus = "date_only"
    next_epoch = state.next_epoch
    if signature != old_signature:
        effective = NearbyReference(
            result.center_address,
            source,
            next_epoch,
            signature,
            project_result(result) if signature is not None else None,
        )
        next_epoch += 1
        changed = (result.center_address,)
        status = "changed"
    elif signature is None:
        status = "empty"
    entries = tuple(entry for entry in state.entries if entry.address != result.center_address)
    retired = cleared.retired_centres
    if len(entries) == MAX_CENTRES:
        protected = {address for _owner, address in state.bindings if address is not None}
        victim = next(entry for entry in entries if entry.address not in protected)
        entries = tuple(entry for entry in entries if entry is not victim)
        retired = (*retired, victim.address)
    entries = (*entries, CenterEntry(result.center_address, result, effective))
    return Publication(replace(state, entries=entries, next_epoch=next_epoch), changed, retired, status)
