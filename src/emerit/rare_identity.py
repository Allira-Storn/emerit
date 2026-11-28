# SPDX-License-Identifier: GPL-3.0-or-later
"""Commodity identity for prospective rare-goods plans, using dated native evidence."""

from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

from emerit import rare_catalogue
from emerit.market_facts import DEFAULT_RARITY_BUDGET, MarketRarityEvidence, MarketSaleFact, RarityObservation
from emerit.powerplay import parse_timestamp
from emerit.rare_circuits import CommodityIdentity


def timestamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


@dataclass
class Witnesses:
    """Bounded discovery hints. Admission reads each selected commodity at the indicated capture."""

    positive: dict[str, dict[int, datetime]] = field(default_factory=dict)
    contrary: dict[str, tuple[datetime, int]] = field(default_factory=dict)
    latest: dict[int, datetime] = field(default_factory=dict)
    scan_limits: tuple[str, ...] | None = None

    def additional_symbols(self, conn, limit: int, checkpoint) -> tuple[tuple[str, ...], bool]:
        """Prioritize locally quoted goods when the native candidate menu exceeds its lookup cap."""
        keys = sorted(
            key
            for key in self.positive
            if 0 < len(key) <= 128 and key.isascii() and key == key.casefold() and not rare_catalogue.known_rare(key)
        )
        if len(keys) <= limit:
            return tuple(keys), False
        priced = []
        position = 0
        for _ in range(limit):
            if position >= len(keys):
                break
            if checkpoint is not None:
                checkpoint()
            # One index seek skips a whole interval of keys without a stocked quote.
            row = conn.execute(
                "SELECT commodity FROM market_observations WHERE commodity>=? AND commodity<=? "
                "AND is_latest=1 AND buy_price>0 AND supply>0 ORDER BY commodity LIMIT 1",
                (keys[position], keys[-1]),
            ).fetchone()
            if row is None:
                break
            quoted = row[0]
            position = bisect_left(keys, quoted, position)
            if position < len(keys) and keys[position] == quoted:
                priced.append(quoted)
                position += 1
        retained = set(priced)
        return tuple((priced + [key for key in keys if key not in retained])[:limit]), True

    def dates(self, symbol: str, now: str, limit: int) -> Iterable[tuple[int, str]]:
        receipts = self.positive.get(symbol, {})
        markets = sorted(receipts, key=lambda market: (receipts[market], market), reverse=True)
        receipts_to_read = [(market, receipts[market]) for market in markets[:limit]]
        if symbol in self.contrary:
            stamp, market = self.contrary[symbol]
            receipts_to_read.append((market, stamp))
        for market, stamp in receipts_to_read:
            if stamp.replace(microsecond=0) == self.latest.get(market):
                yield market, now
            else:
                # SQLite groups captures by second; the payload retains its native microseconds.
                end = min(stamp.replace(microsecond=999999), parse_timestamp(now))
                yield market, timestamp(end)


def admitted(packet, commodity: str, now: datetime) -> bool:
    """Check a prospective receipt against its commodity and calculation time."""

    def dated(value):
        if not isinstance(value, str) or len(value) > 64 or "T" not in value:
            return False
        try:
            native = datetime.fromisoformat(value)
            return native.utcoffset() is not None and native <= now
        except (ValueError, TypeError, OverflowError):
            return False

    if not isinstance(packet, Mapping) or packet.get("commodity") != commodity or packet.get("value") is not True:
        return False
    market = packet.get("market_id")
    ids, hashes = packet.get("snapshot_ids"), packet.get("sha256s")
    if not isinstance(ids, (tuple, list)) or not isinstance(hashes, (tuple, list)) or len(ids) != len(hashes):
        return False
    conflict = packet.get("conflicting_report", False)
    contrary, contrary_at = packet.get("conflicting_market_id"), packet.get("conflicting_at")
    if type(conflict) is not bool or (
        conflict and (type(contrary) is not int or contrary <= 0 or not dated(contrary_at))
    ):
        return False
    if not conflict and (contrary is not None or contrary_at is not None):
        return False
    if packet.get("status") == "catalogue":
        return (
            rare_catalogue.known_rare(commodity)
            and not ids
            and market is None
            and packet.get("observed_at") is None
            and packet.get("relation") is None
        )
    return (
        packet.get("status") == "explicit"
        and packet.get("relation") == "at_or_before"
        and type(market) is int
        and market > 0
        and dated(packet.get("observed_at"))
        and 0 < len(ids) <= DEFAULT_RARITY_BUDGET.captures_per_instant
        and all(type(key) is int and key > 0 for key in ids)
        and len(set(ids)) == len(ids)
        and all(
            isinstance(digest, str) and len(digest) == 64 and all(c in "0123456789abcdefABCDEF" for c in digest)
            for digest in hashes
        )
    )


def window_id(conn) -> int:
    """Native market captures are append-only and a new capture can identify a good at any port."""
    return conn.execute("SELECT COALESCE(MAX(snapshot_id),0) FROM market_snapshots").fetchone()[0]


def incomplete(facts: Iterable[MarketSaleFact]) -> bool:
    """A valid observation in one capture does not account for an unreadable sibling."""
    limited = {"invalid", "budget_exhausted"}
    return any(
        fact.rarity.status in limited or any(item.status in limited for item in fact.rarity.observations)
        for fact in facts
    )


def collect(facts: Iterable[MarketSaleFact], previous=None) -> dict[tuple[int, str], MarketRarityEvidence]:
    """Keep disjoint proof dates for the same commodity and port, including a report absent from a newer list."""
    known = dict(previous or {})
    for fact in facts:
        if fact.market_id is None:
            continue
        key = fact.market_id, fact.commodity
        proof = fact.rarity
        if key in known:
            original = known[key]
            proof = replace(original, observations=tuple(dict.fromkeys((*original.observations, *proof.observations))))
        known[key] = proof
    return known


def resolve(
    commodity: str,
    evidence: Mapping[tuple[int, str], MarketRarityEvidence],
    *,
    preferred_market: int | None = None,
    include_after_sale: bool = False,
) -> CommodityIdentity | None:
    """Identify a good independently of its quotes. Historical sale cards can use a later receipt and keep its
    original relation. Prospective plans always require an observation at or before their cutoff.
    """
    relations = {"at_or_before", "after"} if include_after_sale else {"at_or_before"}
    positive = None
    best = None
    contrary: tuple[datetime, int] | None = None
    for (market, symbol), proof in evidence.items():
        if symbol != commodity:
            continue
        dates: dict[datetime, list[RarityObservation]] = defaultdict(list)
        for item in proof.observations:
            if item.relation in relations and item.status in {"explicit", "conflict", "budget_exhausted"}:
                dates[parse_timestamp(item.observed_at)].append(item)
        for stamp, reports in dates.items():
            if any(item.value is False or item.status == "conflict" for item in reports):
                if contrary is None or (stamp, market) > contrary:
                    contrary = stamp, market
                continue
            if any(item.status == "budget_exhausted" for item in reports):
                continue
            sources = [item for item in reports if item.status == "explicit" and item.value is True]
            choice = market == preferred_market, stamp, market
            if sources and (best is None or choice > best):
                best = choice
                # Two sales can refer to the same capture from opposite sides of its timestamp.
                sources = list({(item.snapshot_id, item.sha256): item for item in sources}.values())
                positive = CommodityIdentity(
                    timestamp(stamp),
                    tuple(item.snapshot_id for item in sources),
                    tuple(item.sha256 for item in sources),
                    "explicit",
                    True,
                    sources[0].relation,
                    commodity,
                    market,
                )
    if positive is None:
        if not rare_catalogue.known_rare(commodity):
            return None
        positive = CommodityIdentity(None, (), (), "catalogue", True, None, commodity)
    if contrary is None:
        return positive
    return replace(
        positive, conflicting_report=True, conflicting_at=timestamp(contrary[0]), conflicting_market_id=contrary[1]
    )
