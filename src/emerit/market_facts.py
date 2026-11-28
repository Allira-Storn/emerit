# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Immutable commercial observations and a bounded, calibration-local evidence reader.

Rarity, margin and flooding are independent facts. Nothing here assigns a cause
to a merit payment or reconstructs a technical identity from displayed prose.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import zlib
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import BinaryIO, Literal, Protocol

from emerit.powerplay import iso_utc, parse_timestamp

Status = Literal["explicit", "missing", "invalid", "conflict", "unavailable", "budget_exhausted"]
Relation = Literal["at_or_before", "after", "unavailable"]


@dataclass(frozen=True)
class RarityItemResult:
    value: bool | None
    status: Status
    conflicting_values: tuple[bool, ...] = ()


@dataclass(frozen=True)
class SnapshotReference:
    snapshot_id: int
    market_id: int
    captured_at: str
    sha256: str
    compressed_bytes: int


@dataclass(frozen=True)
class RarityObservation:
    snapshot_id: int
    sha256: str
    observed_at: str
    relation: Relation
    value: bool | None
    status: Status
    reason: str = ""
    conflicting_values: tuple[bool, ...] = ()


@dataclass(frozen=True)
class MarketRarityEvidence:
    value: bool | None = None
    observed_at: str | None = None
    market_id: int | None = None
    snapshot_ids: tuple[int, ...] = ()
    sha256s: tuple[str, ...] = ()
    relation: Relation = "unavailable"
    status: Status = "unavailable"
    observations: tuple[RarityObservation, ...] = ()
    reason: str = ""


@dataclass(frozen=True)
class MarketSaleFact:
    event_id: int
    sold_at: str
    market_id: int | None
    system_address: int | None
    commodity: str
    star_system: str | None
    target: str | None
    tons: int
    total_sale: int
    avg_price_paid: int
    margin: float
    merits: int | None
    merits_event_id: int | None
    expected_merits: float | None
    rarity: MarketRarityEvidence = field(default_factory=MarketRarityEvidence)


@dataclass(frozen=True)
class RarityBudget:
    anchors: int = 256
    captures_per_instant: int = 4
    payloads: int = 128
    compressed_bytes: int = 8 * 1024 * 1024
    payload_bytes: int = 2 * 1024 * 1024
    decompressed_bytes: int = 16 * 1024 * 1024
    cached_maps: int = 64
    chunk_bytes: int = 64 * 1024

    def __post_init__(self) -> None:
        caps = (256, 4, 128, 8 * 1024 * 1024, 2 * 1024 * 1024, 16 * 1024 * 1024, 64, 64 * 1024)
        values = (
            self.anchors,
            self.captures_per_instant,
            self.payloads,
            self.compressed_bytes,
            self.payload_bytes,
            self.decompressed_bytes,
            self.cached_maps,
            self.chunk_bytes,
        )
        if (
            any(type(value) is not int or not 0 <= value <= cap for value, cap in zip(values, caps, strict=True))
            or not self.chunk_bytes
        ):
            raise ValueError("invalid rarity read budget")


@dataclass
class RarityReadUsage:
    anchors: int = 0
    payloads: int = 0
    compressed_reserved: int = 0
    compressed_read: int = 0
    decompressed_bytes: int = 0
    blob_opens: int = 0
    decompressions: int = 0
    parses: int = 0
    peak_cached_maps: int = 0


DEFAULT_RARITY_BUDGET = RarityBudget()


class SnapshotSource(Protocol):
    def neighbors(self, market_id: int, sold_at: str) -> tuple[tuple[SnapshotReference, ...], ...]: ...

    def open_payload(self, snapshot_id: int) -> BinaryIO: ...


def _instant(value: str) -> datetime:
    # A legacy day is not an observation instant. The ordinary date parser is
    # deliberately more permissive, and remains unchanged for its other users.
    if not isinstance(value, str) or "T" not in value:
        raise ValueError("missing full timestamp")
    return parse_timestamp(value)


def _unique_members(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate JSON member")
        out[key] = value
    return out


def _reject_constant(value: str) -> object:
    raise ValueError("non-JSON constant")


class _Unreadable(ValueError):
    def __init__(self, status: Status, reason: str) -> None:
        super().__init__(reason)
        self.status, self.reason = status, reason


class MarketRarityReader:
    """Read each selected payload once, retaining compact results beyond the LRU.

    The source owns SQL and read-only BLOB access; the parser owns the client format.
    This instance and its counters belong to one call of ``resolve_many`` only.
    """

    def __init__(self, source: SnapshotSource, parser: Callable[[object], Mapping[str, RarityItemResult]]) -> None:
        self.source, self.parser = source, parser
        self.usage = RarityReadUsage()

    def _payload(
        self, ref: SnapshotReference, budget: RarityBudget, *, strict_sql_errors: bool = False
    ) -> tuple[str, Mapping[str, RarityItemResult]]:
        usage = self.usage
        if (
            usage.payloads >= budget.payloads
            or ref.compressed_bytes > budget.compressed_bytes - usage.compressed_reserved
            or usage.decompressed_bytes >= budget.decompressed_bytes
        ):
            raise _Unreadable("budget_exhausted", "compressed_or_payload_limit")
        if ref.compressed_bytes < 0:
            raise _Unreadable("invalid", "invalid_length")
        usage.payloads += 1
        usage.compressed_reserved += ref.compressed_bytes
        raw = bytearray()
        decoder = zlib.decompressobj()
        started_decode = False
        try:
            with self.source.open_payload(ref.snapshot_id) as handle:
                usage.blob_opens += 1
                if len(handle) != ref.compressed_bytes:  # type: ignore[arg-type]
                    raise _Unreadable("invalid", "length_changed")
                remaining_input = ref.compressed_bytes
                while remaining_input:
                    chunk = handle.read(min(budget.chunk_bytes, 64 * 1024, remaining_input))
                    if not chunk:
                        raise _Unreadable("invalid", "truncated_blob")
                    remaining_input -= len(chunk)
                    usage.compressed_read += len(chunk)
                    pending = chunk
                    while pending:
                        if not started_decode:
                            usage.decompressions += 1
                            started_decode = True
                        allowance = min(
                            budget.payload_bytes - len(raw), budget.decompressed_bytes - usage.decompressed_bytes
                        )
                        decoded = decoder.decompress(pending, max(0, allowance) + 1)
                        raw.extend(decoded)
                        usage.decompressed_bytes += len(decoded)
                        if len(decoded) > allowance:
                            raise _Unreadable("budget_exhausted", "decompressed_limit")
                        if decoder.unused_data:
                            raise _Unreadable("invalid", "trailing_stream")
                        pending = decoder.unconsumed_tail
                if not decoder.eof:
                    raise _Unreadable("invalid", "truncated_stream")
        except _Unreadable:
            raise
        except (OSError, ValueError, zlib.error) as exc:
            if strict_sql_errors and isinstance(exc, ValueError) and isinstance(exc.__cause__, sqlite3.Error):
                raise exc.__cause__ from None
            raise _Unreadable("invalid", "unreadable_payload") from exc
        # sqlite3 errors are handled at the facade, without displaying their text.
        if hashlib.sha256(raw).hexdigest().casefold() != ref.sha256.casefold():
            raise _Unreadable("invalid", "hash_mismatch")
        try:
            text = raw.decode("utf-8-sig")
            usage.parses += 1
            data = json.loads(text, object_pairs_hook=_unique_members, parse_constant=_reject_constant)
            if not isinstance(data, dict) or type(data.get("MarketID")) is not int or data["MarketID"] != ref.market_id:
                raise ValueError("market identity mismatch")
            observed_at = data.get("timestamp")
            if not isinstance(observed_at, str) or iso_utc(_instant(observed_at)) != ref.captured_at:
                raise ValueError("capture date mismatch")
            return observed_at, self.parser(data)
        except (UnicodeError, ValueError, TypeError, OverflowError, RecursionError) as exc:
            raise _Unreadable("invalid", "invalid_json_identity_or_date") from exc

    def resolve_many(
        self,
        sales: Sequence[MarketSaleFact],
        *,
        budget: RarityBudget = DEFAULT_RARITY_BUDGET,
        checkpoint: Callable[[], None] | None = None,
        strict_sql_errors: bool = False,
        priority_order: bool = False,
    ) -> tuple[MarketSaleFact, ...]:
        if type(priority_order) is not bool:
            raise ValueError("invalid rarity anchor order")
        self.usage = RarityReadUsage()
        anchors: dict[tuple[int, str], list[MarketSaleFact]] = {}
        unavailable: dict[int, MarketRarityEvidence] = {}
        for index, sale in enumerate(sales):
            if checkpoint is not None:
                checkpoint()
            try:
                instant = _instant(sale.sold_at)
                if type(sale.market_id) is not int or sale.market_id <= 0:
                    raise ValueError("missing market identity")
                normalized = instant.isoformat().replace("+00:00", "Z")
                anchors.setdefault((sale.market_id, normalized), []).append(sale)
            except (ValueError, TypeError, OverflowError):
                unavailable[index] = MarketRarityEvidence(market_id=sale.market_id, reason="missing_anchor")
        ordered = (
            list(anchors)
            if priority_order
            else sorted(
                anchors, key=lambda key: (_instant(key[1]), max(s.event_id for s in anchors[key])), reverse=True
            )
        )
        selected: dict[tuple[int, str], tuple[tuple[SnapshotReference, ...], ...]] = {}
        needs: dict[tuple[int, str], tuple[SnapshotReference, set[str]]] = {}
        for key in ordered[: budget.anchors]:
            if checkpoint is not None:
                checkpoint()
            self.usage.anchors += 1
            groups = self.source.neighbors(*key)
            if checkpoint is not None:
                checkpoint()
            selected[key] = groups
            for group in groups:
                if len(group) > budget.captures_per_instant:
                    continue
                for ref in group:
                    token = (ref.snapshot_id, ref.sha256)
                    if token not in needs:
                        needs[token] = (ref, set())
                    needs[token][1].update(s.commodity for s in anchors[key])
        compact: dict[tuple[int, str], tuple[str, dict[str, RarityItemResult], str]] = {}
        maps: OrderedDict[tuple[int, str], Mapping[str, RarityItemResult]] = OrderedDict()
        # Results are projected for every requested key before any map eviction.
        for token, (ref, keys) in needs.items():
            if checkpoint is not None:
                checkpoint()
            try:
                observed_at, parsed = self._payload(ref, budget, strict_sql_errors=strict_sql_errors)
                compact[token] = (
                    observed_at,
                    {key: parsed.get(key, RarityItemResult(None, "missing")) for key in keys},
                    "",
                )
                if budget.cached_maps > 0:
                    maps[token] = parsed
                    while len(maps) > budget.cached_maps:
                        maps.popitem(last=False)
                    self.usage.peak_cached_maps = max(self.usage.peak_cached_maps, len(maps))
            except _Unreadable as exc:
                compact[token] = (
                    ref.captured_at,
                    {key: RarityItemResult(None, exc.status) for key in keys},
                    exc.reason,
                )
            if checkpoint is not None:
                checkpoint()
        out: list[MarketSaleFact] = []
        for index, sale in enumerate(sales):
            if checkpoint is not None:
                checkpoint()
            if index in unavailable:
                out.append(replace(sale, rarity=unavailable[index]))
                continue
            key = (sale.market_id, _instant(sale.sold_at).isoformat().replace("+00:00", "Z"))
            if key not in selected:
                evidence = MarketRarityEvidence(
                    market_id=sale.market_id, status="budget_exhausted", reason="anchor_limit"
                )
            else:
                observations: list[RarityObservation] = []
                for group_index, group in enumerate(selected[key]):
                    relation: Relation = "at_or_before" if group_index == 0 else "after"
                    for ref in group:
                        if len(group) > budget.captures_per_instant:
                            observed_at, item, reason = (
                                ref.captured_at,
                                RarityItemResult(None, "budget_exhausted"),
                                "capture_group_limit",
                            )
                        else:
                            observed_at, projected, reason = compact[(ref.snapshot_id, ref.sha256)]
                            item = projected[sale.commodity]
                            if item.status == "explicit" and (_instant(observed_at) <= _instant(sale.sold_at)) != (
                                relation == "at_or_before"
                            ):
                                item, reason = RarityItemResult(None, "invalid"), "temporal_mismatch"
                        observations.append(
                            RarityObservation(
                                ref.snapshot_id,
                                ref.sha256,
                                observed_at,
                                relation,
                                item.value,
                                item.status,
                                reason,
                                item.conflicting_values,
                            )
                        )
                evidence = _evidence(sale.market_id, tuple(observations))
            out.append(replace(sale, rarity=evidence))
        if checkpoint is not None:
            checkpoint()
        return tuple(out)


def _evidence(market_id: int | None, observations: tuple[RarityObservation, ...]) -> MarketRarityEvidence:
    explicit = [item for item in observations if item.status == "explicit"]
    values = {item.value for item in explicit}
    statuses = {item.status for item in observations}
    if "conflict" in statuses or len(values) > 1:
        status: Status = "conflict"
        chosen = None
    elif "budget_exhausted" in statuses:
        status, chosen = "budget_exhausted", None
    elif explicit:
        status, chosen = "explicit", explicit[0]
    else:
        status = "invalid" if "invalid" in statuses else "missing" if "missing" in statuses else "unavailable"
        chosen = None
    return MarketRarityEvidence(
        value=chosen.value if chosen else None,
        observed_at=chosen.observed_at if chosen else None,
        market_id=market_id,
        snapshot_ids=tuple(item.snapshot_id for item in observations),
        sha256s=tuple(item.sha256 for item in observations),
        relation=chosen.relation if chosen else "unavailable",
        status=status,
        observations=observations,
        reason="temporal_mismatch" if any(item.reason == "temporal_mismatch" for item in observations) else "",
    )


@dataclass(frozen=True)
class MarketSaleGroup:
    sales: tuple[MarketSaleFact, ...]
    ambiguous: bool = False

    @property
    def measured_merits(self) -> int:
        return sum(sale.merits for sale in self.sales if sale.merits is not None) if not self.ambiguous else 0

    @property
    def missing_merits(self) -> int:
        return sum(sale.merits is None for sale in self.sales)


def group_market_sales(sales: Sequence[MarketSaleFact]) -> tuple[MarketSaleGroup, ...]:
    """Deduplicate native identities once, retaining conflicting variants separately.

    Allocations belong to sales, even when two sales share one merits event. No
    amount is added again from the payment event and no unmeasured sale becomes zero.
    """
    identities: dict[int, list[MarketSaleFact]] = {}
    for sale in sales:
        variants = identities.setdefault(sale.event_id, [])
        if sale not in variants:
            variants.append(sale)
    grouped: dict[tuple[object, ...], list[MarketSaleFact]] = {}
    ambiguous: list[MarketSaleGroup] = []
    for variants in identities.values():
        if len(variants) > 1:
            ambiguous.append(MarketSaleGroup(tuple(variants), True))
            continue
        sale = variants[0]
        rarity = sale.rarity
        key = (
            sale.commodity,
            sale.system_address,
            sale.star_system,
            sale.target,
            rarity.value,
            rarity.status,
            rarity.relation,
        )
        grouped.setdefault(key, []).append(sale)
    groups = [MarketSaleGroup(tuple(items)) for items in grouped.values()] + ambiguous
    return tuple(sorted(groups, key=lambda group: -group.measured_merits))
