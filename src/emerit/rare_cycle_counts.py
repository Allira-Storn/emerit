# SPDX-License-Identifier: GPL-3.0-or-later
"""Count bounded received sale-to-sale cycles without recreating their evidence."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

MAX_RECORDS = 256
MAX_REFERENCES = 100_000
MAX_NODES = 300_000
MAX_DEPTH = 32


@dataclass(frozen=True)
class CycleCounts:
    total: int
    qualified: int
    duplicate: bool


def _instant(value: Any) -> datetime | None:
    if type(value) is not str or "T" not in value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(UTC) if parsed.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def _identity(value: Any) -> bool:
    return type(value) is int and value >= 0


def _shape(value: Any, remaining: list[int], active: set[int], depth: int = 0) -> Any:
    """Compare received JSON-like objects with types retained and bounded work."""
    remaining[0] -= 1
    if remaining[0] < 0 or depth > MAX_DEPTH:
        raise ValueError("Received cycle data exceeds its validation budget")
    kind = type(value)
    if value is None or kind in (bool, int, str):
        return kind.__name__, value
    if kind is float:
        if not math.isfinite(value):
            raise ValueError("Non-finite received value")
        return "float", value.hex()
    if kind not in (dict, list, tuple) or id(value) in active:
        raise ValueError("Invalid received value")
    active.add(id(value))
    try:
        if len(value) > remaining[0]:
            raise ValueError("Received cycle data exceeds its validation budget")
        if kind is dict:
            if any(type(key) is not str for key in value):
                raise ValueError("Invalid received key")
            return "dict", tuple((key, _shape(value[key], remaining, active, depth + 1)) for key in sorted(value))
        return kind.__name__, tuple(_shape(item, remaining, active, depth + 1) for item in value)
    finally:
        active.remove(id(value))


def _rare_at_sale(lot: dict[str, Any]) -> bool:
    proof = lot.get("rarity")
    if type(proof) is not dict or proof.get("value") is not True:
        return False
    if proof.get("status") != "explicit" or proof.get("relation") != "at_or_before":
        return False
    at, sold = _instant(proof.get("observed_at")), _instant(lot.get("sold_at"))
    if at is None or sold is None or at > sold:
        return False
    ids, hashes, observations = proof.get("snapshot_ids"), proof.get("sha256s"), proof.get("observations")
    if type(ids) not in (list, tuple) or type(hashes) not in (list, tuple) or type(observations) not in (list, tuple):
        return False
    if len(ids) != len(hashes) or len(ids) > MAX_RECORDS or len(observations) > MAX_RECORDS:
        return False
    references = {
        (identity, digest.casefold())
        for identity, digest in zip(ids, hashes, strict=True)
        if _identity(identity)
        and identity > 0
        and type(digest) is str
        and len(digest) == 64
        and all(char in "0123456789abcdefABCDEF" for char in digest)
    }
    by_snapshot: dict[int, str] = {}
    for identity, digest in references:
        if identity in by_snapshot and by_snapshot[identity] != digest:
            return False
        by_snapshot[identity] = digest
    for observation in observations:
        if type(observation) is not dict:
            continue
        identity, digest, value = observation.get("snapshot_id"), observation.get("sha256"), observation.get("value")
        if _identity(identity) and type(digest) is str:
            key = (identity, digest.casefold())
            if key in references:
                status = observation.get("status")
                if status in ("conflict", "budget_exhausted") or (status == "explicit" and value is not True):
                    return False
    for observation in observations:
        if type(observation) is not dict:
            continue
        identity, digest = observation.get("snapshot_id"), observation.get("sha256")
        if (
            _identity(identity)
            and type(digest) is str
            and (identity, digest.casefold()) in references
            and observation.get("value") is True
            and observation.get("status") == "explicit"
            and observation.get("relation") == "at_or_before"
            and _instant(observation.get("observed_at")) == at
        ):
            return True
    return False


def summarize(data: Any) -> CycleCounts | None:
    """Return a safe count of already-received cycles, or None for an invalid model."""
    if type(data) is not dict:
        return None
    coverage, lots, cycles = data.get("coverage"), data.get("lots"), data.get("cycles")
    if type(coverage) is not dict or type(coverage.get("complete")) is not bool:
        return None
    start, end = _instant(coverage.get("start")), _instant(coverage.get("end"))
    if start is None or end is None or start > end or not _identity(data.get("system_address")):
        return None
    if data["system_address"] == 0 or type(lots) not in (list, tuple) or type(cycles) not in (list, tuple):
        return None
    if len(lots) > MAX_RECORDS or len(cycles) > MAX_RECORDS:
        return None
    try:
        remaining, lot_by_id, lot_shapes = [MAX_NODES], {}, {}
        duplicate = False
        for lot in lots:
            if type(lot) is not dict or not _identity(lot.get("sale_event_id")):
                return None
            identity = lot["sale_event_id"]
            shape = _shape(lot, remaining, set())
            if identity in lot_by_id:
                if lot_shapes[identity] != shape:
                    return None
                duplicate = True
            else:
                lot_by_id[identity], lot_shapes[identity] = lot, shape
        pairs, ends, total, qualified, references = {}, {}, 0, 0, 0
        for cycle in cycles:
            if type(cycle) is not dict or type(cycle.get("complete")) is not bool:
                return None
            first, last = cycle.get("start_sale_event_id"), cycle.get("end_sale_event_id")
            if (
                not _identity(first)
                or not _identity(last)
                or first == last
                or first not in lot_by_id
                or last not in lot_by_id
            ):
                return None
            refs = cycle.get("source_refs")
            if type(refs) not in (list, tuple) or len(refs) > MAX_REFERENCES - references:
                return None
            if any(not _identity(ref) for ref in refs):
                return None
            references += len(refs)
            shape = _shape(cycle, remaining, set())
            pair = (first, last)
            if pair in pairs:
                if pairs[pair] != shape:
                    return None
                duplicate = True
                continue
            if last in ends and ends[last] != first:
                return None
            pairs[pair], ends[last] = shape, first
            a, b = lot_by_id[first], lot_by_id[last]
            began, ended = _instant(cycle.get("started_at")), _instant(cycle.get("ended_at"))
            if (
                cycle.get("anchor") != "sale_to_sale"
                or began is None
                or ended is None
                or began != _instant(a.get("sold_at"))
                or ended != _instant(b.get("sold_at"))
                or not start <= began <= end
                or not start <= ended <= end
            ):
                return None
            if not cycle["complete"]:
                continue
            seconds = cycle.get("seconds")
            if (
                type(seconds) not in (int, float)
                or not math.isfinite(seconds)
                or seconds <= 0
                or ended <= began
                or seconds != (ended - began).total_seconds()
                or not refs
                or refs[-1] != last
            ):
                return None
            total += 1
            commodity = a.get("commodity")
            market = a.get("market_id")
            if (
                type(commodity) is str
                and bool(commodity)
                and commodity == b.get("commodity")
                and _identity(market)
                and market > 0
                and type(b.get("market_id")) is int
                and market == b["market_id"]
                and _rare_at_sale(a)
                and _rare_at_sale(b)
            ):
                qualified += 1
        return CycleCounts(total, qualified, duplicate)
    except (OverflowError, RecursionError, TypeError, ValueError):
        return None
