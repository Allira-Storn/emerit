# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""A bounded, dated local snapshot of observed rare-market offers and leads."""

from __future__ import annotations

import math
import sqlite3
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from threading import Event
from typing import Any

from emerit import markets, sheet
from emerit.catalog import PLAYER_CARRIER_STATION_TYPES, classify_station, is_orbital_port
from emerit.journal.market_snapshot import rarity_items
from emerit.market_facts import MarketRarityReader, RarityBudget, RarityReadUsage
from emerit.powerplay import iso_utc
from emerit.rare_ship_plan import MAX_BUYER_PREFILTER_SYMBOLS, _fact, _identity_facts, _port, capture_witnesses
from emerit.storage import repo

MAX_MARKETS = 5000
MAX_INSPECTED = 64
MAX_PAIRS = 256
MAX_SELLER_RESULTS = 256


class SearchFailure(ValueError):
    """A presentation-safe refusal key, with no database or payload text."""


class NearbyDeadlineExceeded(Exception):
    """A cooperative local-search time budget expired before a complete result."""


@dataclass(frozen=True, slots=True)
class Request:
    center: str
    radius: float

    def checked(self) -> Request:
        if not isinstance(self.center, str) or not self.center.strip():
            raise SearchFailure("center_missing")
        if isinstance(self.radius, bool) or not isinstance(self.radius, int | float):
            raise SearchFailure("radius_invalid")
        try:
            valid = math.isfinite(self.radius) and 0 < self.radius <= 100_000
        except (OverflowError, ValueError):
            valid = False
        if not valid:
            raise SearchFailure("radius_invalid")
        return self


@dataclass(frozen=True, slots=True)
class Offer:
    system: str
    system_address: int
    station: str
    station_type: str | None
    market_id: int
    commodity: str
    coordinates: tuple[float, float, float]
    distance: float
    coordinates_at: str | None
    kind: str
    rarity_at: str | None
    rarity_relation: str | None
    snapshot_ids: tuple[int, ...]
    snapshot_hashes: tuple[str, ...]
    price: int | None
    stock: int | None
    quote_at: str | None
    quote_source: str | None
    quote_not_unique: bool
    station_status: str | None
    station_status_at: str | None
    station_closed: bool | None
    approach_ls: float | None = None
    rarity_origin: str = "capture"
    rarity_conflict: str = "not_applicable"
    confirmed_at: str | None = None
    seller_identity_confirmed: bool | None = None
    rarity_market_id: int | None = None
    contrary_market_id: int | None = None
    contrary_at: str | None = None


@dataclass(frozen=True, slots=True)
class Result:
    request: Request
    center_address: int
    center_name: str
    center_coordinates: tuple[float, float, float]
    searched_at: str
    offers: tuple[Offer, ...]
    leads: tuple[Offer, ...]
    reasons: tuple[str, ...]
    markets_seen: int
    markets_inspected: int
    candidate_pairs: int
    discovery_usage: tuple[tuple[str, int], ...]
    proof_usage: tuple[tuple[str, int], ...]
    database_identity: tuple[str, int, int] | None = field(default=None, repr=False)
    database_generation: int | None = field(default=None, repr=False)
    seller_offers: tuple[Offer, ...] | None = None
    seller_leads: tuple[Offer, ...] | None = None
    seller_reasons: tuple[str, ...] = ()


def _instant(value: Any) -> datetime | None:
    if not isinstance(value, str) or "T" not in value:
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result.astimezone(UTC) if result.tzinfo is not None and result.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


def _confirmed_at(quote: dict[str, Any] | None, now: datetime) -> str | None:
    """Keep an admitted confirmation date without inventing its source."""
    if quote is None:
        return None
    observed = _instant(quote.get("observed_at"))
    confirmed = _instant(quote.get("last_confirmed_at"))
    if observed is None or confirmed is None or not observed <= confirmed <= now:
        return None
    return quote["last_confirmed_at"]


def _coordinates(row: Any) -> tuple[float, float, float] | None:
    values = tuple(row[name] for name in ("x", "y", "z"))
    if any(isinstance(value, bool) or not isinstance(value, int | float) for value in values):
        return None
    result = tuple(float(value) for value in values)
    return result if all(math.isfinite(value) for value in result) else None


def _approach_ls(value: Any) -> float | None:
    """Keep a received nonnegative station distance; unknown is not zero."""
    if type(value) not in (int, float):
        return None
    try:
        distance = float(value)
    except (OverflowError, ValueError):
        return None
    return distance if math.isfinite(distance) and distance >= 0 else None


def _same(left: Any, right: Any) -> bool:
    if left is None or left == "":
        return True
    if not isinstance(left, str) or not isinstance(right, str):
        return False
    return not left.strip() or left.strip().casefold() == right.strip().casefold()


def _known_fixed_type(value: Any) -> bool:
    return isinstance(value, str) and (
        is_orbital_port(value) or value in sheet.SURFACE_SETTLEMENTS | sheet.SURFACE_STATIONS
    )


class _ReadControl:
    """Own the single SQLite handler and the equivalent Python checkpoints."""

    def __init__(self, cancel: Event | None, time_budget_seconds: float | None, monotonic: Callable[[], float]) -> None:
        if time_budget_seconds is not None:
            try:
                valid = (
                    not isinstance(time_budget_seconds, bool)
                    and isinstance(time_budget_seconds, int | float)
                    and math.isfinite(time_budget_seconds)
                    and time_budget_seconds > 0
                )
            except (OverflowError, TypeError):
                valid = False
            if not valid:
                raise ValueError("Invalid nearby search time budget")
        self.cancel = cancel
        self.monotonic = monotonic
        self.deadline = None if time_budget_seconds is None else monotonic() + time_budget_seconds
        self.interrupted: str | None = None

    def check(self) -> None:
        if self.cancel is not None and self.cancel.is_set():
            raise SearchFailure("cancelled")
        if self.deadline is not None and self.monotonic() >= self.deadline:
            raise NearbyDeadlineExceeded()

    def progress(self) -> int:
        if self.cancel is not None and self.cancel.is_set():
            self.interrupted = "cancelled"
            return 1
        if self.deadline is not None and self.monotonic() >= self.deadline:
            self.interrupted = "deadline"
            return 1
        return 0


class _TrackedCaptureSource:
    """Keep P0's real payload identity available to the validating parser."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._source = repo.MarketSnapshotSource(conn)
        self.current_id: int | None = None

    def neighbors(self, market_id: int, at: str):
        return self._source.neighbors(market_id, at)

    def open_payload(self, snapshot_id: int):
        self.current_id = snapshot_id
        return self._source.open_payload(snapshot_id)


def read(
    conn: sqlite3.Connection,
    request: Request,
    *,
    now: datetime,
    cancel: Event | None = None,
    time_budget_seconds: float | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    include_catalogue: bool = False,
) -> Result:
    """Read one snapshot on a dedicated connection, with an optional cooperative deadline.

    The caller owns and closes the connection. This reader owns its progress
    handler until it returns; callers must not install a competing handler.
    """
    request.checked()
    if type(include_catalogue) is not bool:
        raise ValueError("Invalid catalogue option")
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise SearchFailure("time_invalid")
    now = now.astimezone(UTC)
    control = _ReadControl(cancel, time_budget_seconds, monotonic)
    control.check()
    conn.set_progress_handler(control.progress, 5000)
    opened = False
    try:
        conn.execute("SAVEPOINT rare_nearby_read")
        opened = True
        result = _read(conn, request, now, control, include_catalogue=include_catalogue)
        control.check()
        return result
    except sqlite3.OperationalError as exc:
        if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
            if control.interrupted == "cancelled":
                raise SearchFailure("cancelled") from exc
            if control.interrupted == "deadline":
                raise NearbyDeadlineExceeded() from exc
        raise
    finally:
        try:
            conn.set_progress_handler(None, 0)
        finally:
            if opened:
                conn.execute("RELEASE rare_nearby_read")


def _resolve_center(
    conn: sqlite3.Connection, name: str, *, checkpoint: Callable[[], None]
) -> tuple[sqlite3.Row, tuple[float, float, float]]:
    """Resolve one local center within the caller's existing read snapshot."""
    checkpoint()
    centers = conn.execute(
        "SELECT system_address,name,x,y,z FROM systems WHERE name=? COLLATE NOCASE LIMIT 2", (name.strip(),)
    ).fetchall()
    checkpoint()
    if not centers:
        raise SearchFailure("center_unknown")
    if len(centers) != 1:
        raise SearchFailure("center_ambiguous")
    center = centers[0]
    origin = _coordinates(center)
    if type(center["system_address"]) is not int or center["system_address"] <= 0 or origin is None:
        raise SearchFailure("center_coordinates_unknown")
    return center, origin


def _read(
    conn: sqlite3.Connection, request: Request, now: datetime, control: _ReadControl, *, include_catalogue: bool = False
) -> Result:
    center, origin = _resolve_center(conn, request.center, checkpoint=control.check)

    # No spatial index is assumed. The cursor and the read snapshot are cancellable.
    query = (
        "WITH captured AS (SELECT DISTINCT market_id FROM market_snapshots) "
        "SELECT s.market_id,s.system_address,s.station_name,s.star_system,s.station_type,"
        "s.is_carrier,s.is_stronghold_carrier,s.status,s.status_at,s.dist_from_star_ls,"
        "m.system_name,m.station_name AS market_name,"
        "m.is_carrier AS market_carrier,y.name AS system_name_canonical,y.x,y.y,y.z "
        "FROM captured k CROSS JOIN stations s ON s.market_id=k.market_id "
        "CROSS JOIN systems y ON y.system_address=s.system_address "
        "LEFT JOIN markets m ON m.market_id=s.market_id "
        "WHERE y.x BETWEEN ? AND ? AND y.y BETWEEN ? AND ? AND y.z BETWEEN ? AND ?"
    )
    radius = float(request.radius)
    limits = tuple(value for coordinate in origin for value in (coordinate - radius, coordinate + radius))
    candidates: list[dict[str, Any]] = []
    reasons = ["local_snapshots_only"]
    for raw in conn.execute(query, limits):
        control.check()
        row = dict(raw)
        pos = _coordinates(row)
        if pos is None:
            continue
        distance = math.dist(origin, pos)
        if distance > radius:
            continue
        market_id, address = row["market_id"], row["system_address"]
        station, system = row["station_name"], row["system_name_canonical"]
        if (
            type(market_id) is not int
            or market_id <= 0
            or type(address) is not int
            or address <= 0
            or not isinstance(station, str)
            or not station.strip()
            or not isinstance(system, str)
            or not system.strip()
            or row["is_carrier"] != 0
            or row["is_stronghold_carrier"] != 0
            or row["market_carrier"] not in (None, 0)
            or not _same(row["star_system"], system)
            or not _same(row["system_name"], system)
            or not _same(row["market_name"], station)
        ):
            continue
        carrier, stronghold = classify_station(row["station_type"], station, market_id=market_id)
        if markets.Market(market_id, station, carrier=carrier, stronghold=stronghold).moves:
            continue
        if not _known_fixed_type(row["station_type"]):
            if "station_mobility_unknown" not in reasons:
                reasons.append("station_mobility_unknown")
            continue
        row["distance"] = distance
        row["coordinates"] = pos
        candidates.append(row)
        if len(candidates) > MAX_MARKETS:
            raise SearchFailure("radius_too_broad")
    candidates.sort(
        key=lambda row: (
            row["distance"],
            row["system_name_canonical"].casefold(),
            row["system_name_canonical"],
            row["station_name"].casefold(),
            row["station_name"],
            row["market_id"],
        )
    )
    if len(candidates) > MAX_INSPECTED:
        reasons.append("market_limit")
    chosen = candidates[:MAX_INSPECTED]
    by_market = {row["market_id"]: row for row in chosen}
    menu: dict[tuple[int, str], None] = {}
    contradictory_ids: set[int] = set()
    source = _TrackedCaptureSource(conn)
    clipped = False

    def validate_payload(data: Any):
        if type(source.current_id) is not int or source.current_id <= 0:
            raise ValueError("invalid capture identity")
        if not isinstance(data, dict):
            raise ValueError("invalid capture")
        captured = _instant(data.get("timestamp"))
        if captured is None:
            raise ValueError("invalid capture date")
        market = data.get("MarketID")
        row = by_market.get(market) if type(market) is int else None
        system, station, station_type = data.get("StarSystem"), data.get("StationName"), data.get("StationType")
        if row is None:
            raise ValueError("capture market is not selected")
        canonical_system, canonical_station = row["system_name_canonical"], row["station_name"]
        system_known = isinstance(system, str) and bool(system.strip())
        station_known = isinstance(station, str) and bool(station.strip())
        identity_conflict = (system_known and not _same(system, canonical_system)) or (
            station_known and not _same(station, canonical_station)
        )
        if identity_conflict:
            contradictory_ids.add(source.current_id)
            if "capture_identity_conflict" not in reasons:
                reasons.append("capture_identity_conflict")
        if (not system_known or not station_known) and "rarity_incomplete" not in reasons:
            reasons.append("rarity_incomplete")
        payload_mobile = False
        if isinstance(station_type, str) and station_type.strip():
            carrier, stronghold = classify_station(station_type, canonical_station, market_id=market)
            payload_mobile = (
                carrier
                or stronghold
                or station_type.strip().casefold() in {kind.casefold() for kind in PLAYER_CARRIER_STATION_TYPES}
            )
            if payload_mobile:
                contradictory_ids.add(source.current_id)
                if "station_mobility_unknown" not in reasons:
                    reasons.append("station_mobility_unknown")
        metadata = conn.execute(
            "SELECT snapshot_id,star_system,station_name,station_type FROM market_snapshots "
            "WHERE market_id=? AND captured_at=? LIMIT 5",
            (market, iso_utc(captured)),
        ).fetchall()
        if not metadata or len(metadata) > RarityBudget().captures_per_instant:
            raise ValueError("capture metadata group is unavailable")
        metadata_invalid = False
        for reference in metadata:
            if type(reference["snapshot_id"]) is not int or reference["snapshot_id"] <= 0:
                metadata_invalid = True
                continue
            if not _same(reference["star_system"], canonical_system) or not _same(
                reference["station_name"], canonical_station
            ):
                explicit = (
                    isinstance(reference["star_system"], str)
                    and reference["star_system"].strip()
                    and not _same(reference["star_system"], canonical_system)
                    or isinstance(reference["station_name"], str)
                    and reference["station_name"].strip()
                    and not _same(reference["station_name"], canonical_station)
                )
                if explicit:
                    contradictory_ids.add(reference["snapshot_id"])
                if explicit and "capture_identity_conflict" not in reasons:
                    reasons.append("capture_identity_conflict")
                if not explicit and "rarity_incomplete" not in reasons:
                    reasons.append("rarity_incomplete")
                metadata_invalid = True
            metadata_type = reference["station_type"]
            if metadata_type is not None and not isinstance(metadata_type, str):
                if "capture_mobility_unknown" not in reasons:
                    reasons.append("capture_mobility_unknown")
                metadata_invalid = True
                continue
            mobile, stronghold = classify_station(metadata_type, canonical_station, market_id=market)
            if isinstance(metadata_type, str):
                mobile = mobile or metadata_type.strip().casefold() in {
                    kind.casefold() for kind in PLAYER_CARRIER_STATION_TYPES
                }
            if mobile or stronghold:
                if type(reference["snapshot_id"]) is int and reference["snapshot_id"] > 0:
                    contradictory_ids.add(reference["snapshot_id"])
                if "station_mobility_unknown" not in reasons:
                    reasons.append("station_mobility_unknown")
                metadata_invalid = True
        if metadata_invalid or identity_conflict or not system_known or not station_known:
            raise ValueError("capture metadata is invalid or contradictory")
        if station_type is not None:
            if not isinstance(station_type, str):
                if "capture_mobility_unknown" not in reasons:
                    reasons.append("capture_mobility_unknown")
                raise ValueError("invalid capture station type")
            if station_type.strip():
                if payload_mobile:
                    raise ValueError("capture location type is contradictory or unknown")
                if not _known_fixed_type(station_type):
                    if "capture_mobility_unknown" not in reasons:
                        reasons.append("capture_mobility_unknown")
                    raise ValueError("capture location type is unknown")
        if captured > now:
            raise ValueError("future capture cannot enter the menu")
        return rarity_items(data)

    def discover(data: Any):
        nonlocal clipped
        parsed = validate_payload(data)
        row = by_market[data["MarketID"]]
        for symbol, proof in parsed.items():
            if proof.status in {"missing", "invalid", "conflict"} and "rarity_incomplete" not in reasons:
                reasons.append("rarity_incomplete")
            if proof.status == "explicit" and proof.value is True:
                identity = row["market_id"], symbol
                if identity not in menu:
                    if len(menu) == MAX_PAIRS:
                        clipped = True
                    else:
                        menu[identity] = None
        return parsed

    at = now.isoformat().replace("+00:00", "Z")
    first = MarketRarityReader(source, discover)
    # P0 handles equal-date anchors by decreasing event_id. These local anchors
    # are not events: assign the largest key to the nearest stable candidate.
    discovered = first.resolve_many(
        [
            _fact(len(chosen) - index, {"market_id": row["market_id"], "commodity": ""}, at)
            for index, row in enumerate(chosen)
        ],
        budget=RarityBudget(),
        checkpoint=control.check,
        strict_sql_errors=control.deadline is not None,
    )
    if any(item.rarity.status == "budget_exhausted" for item in discovered):
        reasons.append("rarity_budget")
    if any(item.rarity.status in {"invalid", "conflict"} for item in discovered) and "rarity_incomplete" not in reasons:
        reasons.append("rarity_incomplete")
    if clipped:
        reasons.append("pair_limit")
    quotes = {}
    anchors: dict[int, list[Any]] = {}
    for index, (market_id, symbol) in enumerate(menu):
        control.check()
        found = conn.execute(
            "SELECT buy_price,supply,observed_at,last_confirmed_at,source FROM market_observations "
            "WHERE market_id=? AND commodity=? AND is_latest=1 LIMIT 2",
            (market_id, symbol),
        ).fetchall()
        quote = dict(found[0]) if len(found) == 1 else None
        stamp = _instant(quote.get("observed_at")) if quote else None
        if stamp is None or stamp > now:
            quote = None
            stamp = None
        quotes[(market_id, symbol)] = quote, len(found) > 1
        anchors.setdefault(market_id, []).append(
            _fact(
                index,
                {"market_id": market_id, "commodity": symbol},
                stamp.isoformat().replace("+00:00", "Z") if stamp else at,
            )
        )
    # P0 sorts distinct dates newest first. Resolve one already-ordered market
    # at a time so a later distant quote cannot consume the nearer market's
    # evidence budget. Every invocation spends the same cumulative P0 budget.
    proof_usage = asdict(RarityReadUsage())
    resolved = []
    for market_anchors in anchors.values():
        control.check()
        maximum = RarityBudget()
        remaining = replace(
            maximum,
            anchors=max(0, maximum.anchors - first.usage.anchors - proof_usage["anchors"]),
            payloads=max(0, maximum.payloads - first.usage.payloads - proof_usage["payloads"]),
            compressed_bytes=max(
                0, maximum.compressed_bytes - first.usage.compressed_reserved - proof_usage["compressed_reserved"]
            ),
            decompressed_bytes=max(
                0, maximum.decompressed_bytes - first.usage.decompressed_bytes - proof_usage["decompressed_bytes"]
            ),
        )
        second = MarketRarityReader(source, validate_payload)
        resolved.extend(
            second.resolve_many(
                market_anchors,
                budget=remaining,
                checkpoint=control.check,
                strict_sql_errors=control.deadline is not None,
            )
        )
        for name, amount in asdict(second.usage).items():
            proof_usage[name] = (
                max(proof_usage[name], amount) if name == "peak_cached_maps" else proof_usage[name] + amount
            )
    offers, leads = [], []
    for fact in resolved:
        control.check()
        proof = fact.rarity
        proof_at = _instant(proof.observed_at)
        if any(item.status in {"invalid", "missing"} for item in proof.observations):
            if "rarity_incomplete" not in reasons:
                reasons.append("rarity_incomplete")
        if any(type(identity) is not int or identity <= 0 for identity in proof.snapshot_ids):
            if "rarity_incomplete" not in reasons:
                reasons.append("rarity_incomplete")
            continue
        if any(identity in contradictory_ids for identity in proof.snapshot_ids):
            if "rarity_incomplete" not in reasons:
                reasons.append("rarity_incomplete")
            continue
        if proof.status == "budget_exhausted":
            if "rarity_budget" not in reasons:
                reasons.append("rarity_budget")
            continue
        if proof.status != "explicit" or proof.value is not True or proof_at is None or proof_at > now:
            if proof.status != "explicit" and "rarity_incomplete" not in reasons:
                reasons.append("rarity_incomplete")
            continue
        row = by_market[fact.market_id]
        if any(item.relation == "at_or_before" and item.status == "invalid" for item in proof.observations):
            if "rarity_incomplete" not in reasons:
                reasons.append("rarity_incomplete")
            continue
        # Inspect every referenced capture's metadata even if its BLOB failed
        # before the validating parser was called.
        snapshots = [
            conn.execute(
                "SELECT star_system,station_name,station_type FROM market_snapshots WHERE snapshot_id=?", (identity,)
            ).fetchone()
            for identity in proof.snapshot_ids
        ]
        if not snapshots or any(
            item is None
            or not _same(item["star_system"], row["system_name_canonical"])
            or not _same(item["station_name"], row["station_name"])
            for item in snapshots
        ):
            if "capture_identity_conflict" not in reasons:
                reasons.append("capture_identity_conflict")
            continue
        metadata_mobile = False
        for snapshot in snapshots:
            station_type = snapshot["station_type"]
            if station_type is not None and not isinstance(station_type, str):
                if "capture_mobility_unknown" not in reasons:
                    reasons.append("capture_mobility_unknown")
                continue
            carrier, stronghold = classify_station(station_type, row["station_name"], market_id=fact.market_id)
            if isinstance(station_type, str):
                carrier = carrier or station_type.strip().casefold() in {
                    kind.casefold() for kind in PLAYER_CARRIER_STATION_TYPES
                }
                if station_type.strip() and not carrier and not stronghold and not _known_fixed_type(station_type):
                    if "capture_mobility_unknown" not in reasons:
                        reasons.append("capture_mobility_unknown")
            metadata_mobile = metadata_mobile or carrier or stronghold
        if metadata_mobile:
            if "station_mobility_unknown" not in reasons:
                reasons.append("station_mobility_unknown")
            continue
        quote, conflict = quotes[(fact.market_id, fact.commodity)]
        price = quote.get("buy_price") if quote else None
        stock = quote.get("supply") if quote else None
        price = price if type(price) is int and price > 0 else None
        stock = stock if type(stock) is int and stock >= 0 else None
        listing = markets.Listing(fact.market_id, fact.commodity, buy_price=price, supply=stock)
        sold = bool(quote and proof.relation == "at_or_before" and listing.sold)
        port = _port(row, now, coordinates=row["coordinates"])
        item = Offer(
            row["system_name_canonical"],
            row["system_address"],
            row["station_name"],
            row["station_type"],
            fact.market_id,
            fact.commodity,
            row["coordinates"],
            row["distance"],
            None,
            "offer" if sold else "lead",
            proof.observed_at,
            proof.relation,
            proof.snapshot_ids,
            proof.sha256s,
            price,
            stock,
            quote["observed_at"] if quote else None,
            quote["source"] if quote else None,
            conflict,
            row["status"],
            port.status_at,
            True if port.closed is True else None,
            approach_ls=_approach_ls(row["dist_from_star_ls"]),
            confirmed_at=_confirmed_at(quote, now),
        )
        (offers if sold else leads).append(item)

    def order(item: Offer):
        return (
            item.distance,
            item.system.casefold(),
            item.system,
            item.station.casefold(),
            item.station,
            item.commodity,
            item.market_id,
        )

    offers.sort(key=order)
    leads.sort(key=order)
    control.check()

    # Keep the historical capture projection and its counters unchanged. The
    # separate seller projection can additionally use the positive catalogue.
    def seller_order(item: Offer):
        # A larger stock is a visible guide, not a merit score or allocation.
        return (
            item.stock is None,
            -item.stock if item.stock is not None else 0,
            item.distance,
            item.system.casefold(),
            item.station.casefold(),
            item.commodity,
            item.market_id,
        )

    legacy_result = Result(
        request,
        center["system_address"],
        center["name"],
        origin,
        at,
        tuple(offers),
        tuple(leads),
        tuple(reasons),
        len(candidates),
        len(chosen),
        len(menu),
        tuple(asdict(first.usage).items()),
        tuple(proof_usage.items()),
    )
    if not include_catalogue:
        return legacy_result
    from emerit import rare_catalogue, rare_catalogue_sellers, rare_identity
    from emerit.rare_buyer_discovery import SharedRarityBudget

    shared = SharedRarityBudget(limit=RarityBudget(), strict_probe=True)
    shared.charge(first.usage)
    shared.charge(RarityReadUsage(**proof_usage))
    witnesses = rare_identity.Witnesses()
    window_limits = []
    remaining = shared.remaining()
    if remaining.anchors and remaining.payloads:
        capture_witnesses(
            conn,
            at,
            window_limits,
            control.check,
            witnesses,
            budget=shared.share(2),
            strict_sql_errors=control.deadline is not None,
        )
    base_evidence = rare_identity.collect(
        fact for fact in resolved if not any(key in contradictory_ids for key in fact.rarity.snapshot_ids)
    )
    additional, symbols_limited = witnesses.additional_symbols(conn, MAX_BUYER_PREFILTER_SYMBOLS, control.check)
    native = tuple(
        dict.fromkeys(
            (
                *(item.commodity for item in (*offers, *leads) if not rare_catalogue.known_rare(item.commodity)),
                *additional,
            )
        )
    )
    try:
        catalogue, catalogue_reasons = rare_catalogue_sellers.collect(
            conn,
            center=origin,
            radius=radius,
            now=now,
            checkpoint=control.check,
            **({"observed_symbols": native} if native else {}),
        )
    except SearchFailure as exc:
        if str(exc) != "catalogue_scope_too_broad":
            raise
        control.check()
        # Keep P0 intact but do not present a known-closed station as an
        # accessible seller in the new list, even in this limited fallback.
        fallback = tuple(
            replace(item, kind="lead") if item.station_closed is True else item for item in (*offers, *leads)
        )
        fallback_offers = sorted((item for item in fallback if item.kind == "offer"), key=seller_order)
        fallback_leads = sorted((item for item in fallback if item.kind == "lead"), key=seller_order)
        fallback_reasons = ["catalogue_scope_too_broad"]
        if len(fallback_offers) > MAX_SELLER_RESULTS or len(fallback_leads) > MAX_SELLER_RESULTS:
            fallback_reasons.append("catalogue_result_limit")
        return replace(
            legacy_result,
            seller_offers=tuple(fallback_offers[:MAX_SELLER_RESULTS]),
            seller_leads=tuple(fallback_leads[:MAX_SELLER_RESULTS]),
            seller_reasons=tuple(fallback_reasons),
        )
    symbols = tuple(sorted({candidate["commodity"] for candidate in catalogue}))
    # Price rows can span thousands of ports. Only ports with native captures
    # need a local anchor in addition to the bounded community-independent witnesses.
    exact = [
        (candidate["market_id"], candidate["commodity"])
        for candidate in catalogue
        if candidate["market_id"] in by_market
    ]
    reader = MarketRarityReader(repo.MarketSnapshotSource(conn), rarity_items)
    try:
        facts = _identity_facts(
            conn,
            symbols,
            at,
            exact,
            reader,
            budget=shared.remaining(),
            reasons=window_limits,
            checkpoint=control.check,
            strict_sql_errors=control.deadline is not None,
            witnesses=witnesses,
        )
    finally:
        shared.charge(reader.usage)
    limited = bool(window_limits) or not remaining.anchors or not remaining.payloads or rare_identity.incomplete(facts)
    evidence = rare_identity.collect(facts, previous=base_evidence)
    by_symbol = {}
    for key, fact in evidence.items():
        by_symbol.setdefault(key[1], {})[key] = fact
    seller_reasons = list(catalogue_reasons)
    if symbols_limited:
        seller_reasons.append("catalogue_result_limit")
    if limited:
        seller_reasons.append("rarity_incomplete")
    projected = {
        (item.market_id, item.commodity): replace(item, kind="lead") if item.station_closed is True else item
        for item in (*offers, *leads)
    }
    for candidate in catalogue:
        control.check()
        key = candidate["market_id"], candidate["commodity"]
        legacy = projected.get(key)
        identity = rare_identity.resolve(key[1], by_symbol.get(key[1], {}), preferred_market=key[0])
        if identity is None:
            continue
        captured = identity.status == "explicit"
        catalogued = rare_catalogue.known_rare(key[1])
        source_kind = "both" if captured and catalogued else "catalogue" if catalogued else "capture"
        if identity.conflicting_report:
            state = "conflict"
            reason = "catalogue_rarity_conflict" if catalogued else "rarity_sources_disagree"
            if reason not in seller_reasons:
                seller_reasons.append(reason)
        elif captured and (not limited or identity.market_id == key[0]):
            state = "clear"
        else:
            state = "unchecked"
            if "catalogue_rarity_unchecked" not in seller_reasons:
                seller_reasons.append("catalogue_rarity_unchecked")
        source_fields = dict(
            rarity_origin=source_kind,
            rarity_conflict=state,
            rarity_market_id=identity.market_id,
            contrary_market_id=identity.conflicting_market_id,
            contrary_at=identity.conflicting_at,
        )
        row = candidate["row"]
        port = _port(row, now, coordinates=row["coordinates"])
        if legacy is not None:
            projected[key] = replace(
                legacy,
                kind="lead" if legacy.station_closed is True or not candidate["identity_confirmed"] else legacy.kind,
                rarity_at=identity.observed_at,
                rarity_relation=identity.relation,
                snapshot_ids=identity.snapshot_ids,
                snapshot_hashes=identity.sha256s,
                **source_fields,
                seller_identity_confirmed=candidate["identity_confirmed"],
                station_closed=port.closed,
            )
            continue
        sold = (
            candidate["fixed"]
            and candidate["identity_confirmed"]
            and port.closed is not True
            and candidate["price"] is not None
            and candidate["stock"] is not None
            and candidate["stock"] > 0
        )
        projected[key] = Offer(
            row["system_name_canonical"],
            row["system_address"],
            row["station_name"],
            row["station_type"],
            candidate["market_id"],
            candidate["commodity"],
            row["coordinates"],
            row["distance"],
            None,
            "offer" if sold else "lead",
            identity.observed_at,
            identity.relation,
            identity.snapshot_ids,
            identity.sha256s,
            candidate["price"],
            candidate["stock"],
            candidate["quote_at"],
            candidate["quote_source"],
            candidate["quote_not_unique"],
            row["status"],
            port.status_at,
            port.closed,
            approach_ls=_approach_ls(row["dist_from_star_ls"]),
            **source_fields,
            confirmed_at=_confirmed_at(row if candidate["quote_at"] else None, now),
            seller_identity_confirmed=candidate["identity_confirmed"],
        )

    seller_offers = sorted((item for item in projected.values() if item.kind == "offer"), key=seller_order)
    seller_leads = sorted((item for item in projected.values() if item.kind == "lead"), key=seller_order)
    if len(seller_offers) > MAX_SELLER_RESULTS or len(seller_leads) > MAX_SELLER_RESULTS:
        seller_reasons.append("catalogue_result_limit")
    control.check()
    return replace(
        legacy_result,
        seller_offers=tuple(seller_offers[:MAX_SELLER_RESULTS]),
        seller_leads=tuple(seller_leads[:MAX_SELLER_RESULTS]),
        seller_reasons=tuple(seller_reasons),
    )
