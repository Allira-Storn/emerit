# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Bounded local rare-market plans for an admitted advice ship.

Market quotes and rarity retain their separate dates. An empty-hold plan is a
scenario, never a claim about cargo, personal allocation or a future price.
"""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Callable, Collection, Mapping
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import datetime
from itertools import combinations, zip_longest
from typing import Any

from emerit import (
    market_selection,
    markets,
    rare_catalogue,
    rare_circuits,
    rare_eddn_watch,
    rare_eligibility,
    rare_identity,
)
from emerit.catalog import PAD_RANK, commodity_symbol
from emerit.journal.market_snapshot import rarity_items
from emerit.market_facts import MarketRarityReader, MarketSaleFact, RarityBudget
from emerit.powerplay import iso_utc, parse_timestamp
from emerit.rare_plan_hint import NearbyHint, OriginHint
from emerit.rules import GameRules
from emerit.storage import repo
from emerit.storage.schema import UNKNOWN_STOCK_INDEX

# Software read/output budgets, not limits or allocation rules of the game.
MAX_TARGET_MARKETS = 16
MAX_BUYERS = 64
MAX_COMMODITIES = 16
MAX_ORIGINS_PER_COMMODITY = 8
MAX_PROPOSALS = 5
MAX_CAPTURE_MENU = 64
MAX_CAPTURE_WINDOW = 256
MAX_TOUR_PAIRS = 32
MAX_BUYER_PREFILTER_SYMBOLS = 256
MAX_BUYER_PREFILTER_SYMBOL = 256
BUYER_PREFILTER_BATCH = 32


_FIXED_TARGETS = (
    " FROM stations s LEFT JOIN markets m ON m.market_id=s.market_id WHERE s.system_address=?"
    " AND s.is_carrier=0 AND s.is_stronghold_carrier=0 AND m.is_carrier IS NOT 1 ORDER BY s.market_id LIMIT ?"
)
_TARGET_DETAILS = (
    "SELECT s.market_id,s.system_address,s.station_name,s.star_system,s.max_pad,s.is_carrier,"
    "s.dist_from_star_ls,s.status,s.status_at,s.last_seen_at,s.last_source" + _FIXED_TARGETS
)


def _integer(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        return float(value) if math.isfinite(value) else None
    except OverflowError:
        return None


def _at(value: Any, now: datetime) -> str | None:
    try:
        if not isinstance(value, str) or "T" not in value:
            return None
        moment = parse_timestamp(value)
        return iso_utc(moment) if moment <= now else None
    except (ValueError, TypeError, OverflowError):
        return None


def _field(value: Any, name: str) -> Any:
    return value.get(name) if isinstance(value, Mapping) else getattr(value, name, None)


def _distance(origin: Mapping[str, Any], target: Mapping[str, Any]) -> float | None:
    left = [_number(origin.get(axis)) for axis in ("x", "y", "z")]
    right = [_number(target.get(axis)) for axis in ("x", "y", "z")]
    if any(value is None for value in (*left, *right)):
        return None
    distance = math.dist(left, right)
    return distance if math.isfinite(distance) else None


def _pad(required: Any, offered: Any) -> bool | None:
    if required not in PAD_RANK or offered not in PAD_RANK:
        return None
    return PAD_RANK[required] <= PAD_RANK[offered]


def _fact(index: int, row: Mapping[str, Any], at: str) -> MarketSaleFact:
    # This owner uses P0's market/date evidence anchor, not a fabricated sale.
    # No anchor is persisted or included in a sale/cycle/merit total.
    return MarketSaleFact(
        index,
        at,
        row["market_id"],
        None,
        row["commodity"],
        None,
        None,
        0,
        0,
        0,
        0.0,
        None,
        None,
        None,
    )


def _buyer_relevant_symbols(
    conn: sqlite3.Connection,
    address: int,
    discovered: Collection[str],
    checkpoint: Callable[[], None] | None,
    *,
    dependency_recorder: Any = None,
) -> set[str] | None:
    """Find received buyers with bounded exact index probes, or refuse the prefilter.

    The complete `(market_id, commodity, is_latest)` equality prefix avoids a
    scan across previous observations. The number of SQL probes is bounded;
    the native duration and disk I/O of a single probe are not.
    """
    if len(discovered) > MAX_BUYER_PREFILTER_SYMBOLS:
        return None
    symbols = tuple(discovered)
    for symbol in symbols:
        if type(symbol) is not str or not symbol or len(symbol) > MAX_BUYER_PREFILTER_SYMBOL or "\0" in symbol:
            return None
        try:
            symbol.encode("utf-8", "strict")
        except UnicodeEncodeError:
            return None
    symbols = tuple(sorted(symbols))
    if checkpoint is not None:
        checkpoint()
    try:
        targets = conn.execute(
            "SELECT s.market_id,s.is_carrier" + _FIXED_TARGETS,
            (address, MAX_TARGET_MARKETS + 1),
        ).fetchall()
    except sqlite3.DataError as exc:
        if getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_TOOBIG:
            raise
        return None
    if dependency_recorder is not None:
        for station in targets:
            dependency_recorder.market(station[0])
    found: set[str] = set()

    probes = 0
    for station in targets[:MAX_TARGET_MARKETS]:
        if checkpoint is not None:
            checkpoint()
        market, carrier = station[0], station[1]
        if carrier != 0:
            continue
        if type(market) is not int or market <= 0:
            return None
        try:
            for symbol in symbols:
                if checkpoint is not None and probes % BUYER_PREFILTER_BATCH == 0:
                    checkpoint()
                cursor = conn.execute(
                    "SELECT 1 FROM market_observations INDEXED BY ix_market_observations_latest "
                    "WHERE market_id=? AND commodity=? AND is_latest=1 LIMIT 2",
                    (market, symbol),
                )
                try:
                    if cursor.fetchone() is not None:
                        found.add(symbol)
                finally:
                    cursor.close()
                probes += 1
        except sqlite3.DataError as exc:
            if getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_TOOBIG:
                raise
            return None
    return found


def _buyer_relevant_frontier(commodities: list[str], found: set[str]) -> list[str]:
    """Replace only irrelevant slots, retaining the established order otherwise."""
    selected = commodities[:MAX_COMMODITIES]
    # `found` is already bounded by the scanned buyer rows and is a subset of
    # the received menu, so do not build or traverse another unbounded key set.
    for candidate in sorted(found.difference(selected)):
        replace_at = next((i for i in range(len(selected) - 1, -1, -1) if selected[i] not in found), None)
        if replace_at is None:
            break
        selected.pop(replace_at)
        selected.append(candidate)
    return selected


def _capture_window(conn, at, reasons, checkpoint, dependency_recorder):
    """Select the local market and time anchors shared by both kinds of prospective plan."""
    if checkpoint is not None:
        checkpoint()
    metadata = list(
        conn.execute(
            "SELECT market_id,captured_at FROM market_snapshots ORDER BY snapshot_id DESC LIMIT ?",
            (MAX_CAPTURE_WINDOW + 1,),
        )
    )
    if len(metadata) > MAX_CAPTURE_WINDOW:
        reasons.append("snapshot_window_limit")
        metadata.pop()
    moment = parse_timestamp(at)
    latest = {}
    previous_dates = {}
    markets = []
    legacy = []
    seen = set()
    invalid = False
    for index, row in enumerate(metadata):
        if checkpoint is not None:
            checkpoint()
        market = row["market_id"]
        if type(market) is not int or market <= 0:
            invalid = True
            continue
        stamp = _at(row["captured_at"], moment)
        if stamp is not None:
            latest[market] = max(stamp, latest.get(market, stamp))
            previous_dates[market, stamp] = None
        if market in seen:
            continue
        seen.add(market)
        markets.append(market)
        if index < MAX_CAPTURE_MENU:
            legacy.append(market)
    if invalid:
        reasons.append("snapshot_market_identity_invalid")
    if len(markets) > MAX_CAPTURE_MENU:
        reasons.append("snapshot_market_limit")
        markets = markets[:MAX_CAPTURE_MENU]
    if dependency_recorder is not None:
        if invalid:
            dependency_recorder.incomplete()
        for market in markets:
            dependency_recorder.market(market)
    legacy = [market for market in legacy if market in markets]
    extra = [market for market in markets if market not in legacy]
    # P0 orders equally dated anchors by descending event_id. Keep the old
    # reader's reverse-legacy order ahead of markets found in the wider window.
    event_ids = {market: len(extra) + index + 1 for index, market in enumerate(legacy)}
    event_ids.update({market: index + 1 for index, market in enumerate(extra)})
    return event_ids, latest, previous_dates


def capture_witnesses(
    conn, at, reasons, checkpoint, witnesses, *, budget=None, strict_sql_errors=False, dependency_recorder=None
):
    """Discover positive and contrary reports without searching for prices or choosing an itinerary."""
    initial_reasons = len(reasons)
    event_ids, latest, previous_dates = _capture_window(conn, at, reasons, checkpoint, dependency_recorder)
    markets = tuple(event_ids)
    moment = parse_timestamp(at)
    witnesses.latest.update((market, parse_timestamp(stamp)) for market, stamp in latest.items())
    menu = witnesses.positive
    refused = set()
    future_excluded = False
    invalid_payload = False

    def discover(data):
        nonlocal future_excluded, invalid_payload
        parsed = rarity_items(data)
        try:
            captured_at = parse_timestamp(data["timestamp"])
            in_time = captured_at <= moment
        except (KeyError, TypeError, ValueError, OverflowError):
            invalid_payload = True
            return parsed
        if not in_time:
            future_excluded = True
            return parsed
        stamp = captured_at
        market = data["MarketID"]
        for commodity, item in parsed.items():
            if item.status == "explicit" and item.value is True:
                # A discovered key is a lookup menu, not admitted rarity evidence.
                ports = menu.setdefault(commodity, {})
                ports[market] = max(stamp, ports.get(market, stamp))
            else:
                refused.add((data["MarketID"], commodity))
                if item.value is False or item.status == "conflict":
                    receipt = stamp, market
                    if commodity not in witnesses.contrary or receipt > witnesses.contrary[commodity]:
                        witnesses.contrary[commodity] = receipt
        return parsed

    anchors = [_fact(event_ids[market], {"market_id": market, "commodity": ""}, at) for market in markets]
    for market, stamp in previous_dates:
        if market in event_ids and stamp != latest[market]:
            anchors.append(_fact(0, {"market_id": market, "commodity": ""}, stamp))
    reader = MarketRarityReader(repo.MarketSnapshotSource(conn), discover)
    try:
        resolved = reader.resolve_many(
            anchors,
            budget=budget.remaining() if budget is not None else RarityBudget(),
            **({"checkpoint": checkpoint} if checkpoint is not None else {}),
            **({"strict_sql_errors": True} if strict_sql_errors else {}),
        )
    finally:
        if budget is not None:
            budget.charge(reader.usage)
    if any(item.rarity.status == "budget_exhausted" for item in resolved):
        reasons.append("discovery_rarity_budget_exhausted")
    if future_excluded:
        reasons.append("snapshot_future_excluded")
    if invalid_payload or any(
        observation.status == "invalid" for item in resolved for observation in item.rarity.observations
    ):
        reasons.append("snapshot_payload_invalid")
    witnesses.scan_limits = tuple(reasons[initial_reasons:])
    return asdict(reader.usage), len(refused)


def _discover_origins(
    conn: sqlite3.Connection,
    at: str,
    reasons: list[str],
    checkpoint: Callable[[], None] | None = None,
    *,
    strict_sql_errors: bool = False,
    target_system_address: int | None = None,
    dependency_recorder: Any = None,
    witnesses: rare_identity.Witnesses | None = None,
):
    witnesses = witnesses if witnesses is not None else rare_identity.Witnesses()
    usage, refused = capture_witnesses(
        conn,
        at,
        reasons,
        checkpoint,
        witnesses,
        strict_sql_errors=strict_sql_errors,
        dependency_recorder=dependency_recorder,
    )
    menu = witnesses.positive
    commodities = sorted(menu)
    if len(commodities) > MAX_COMMODITIES:
        reasons.append("commodity_limit")
        found = (
            _buyer_relevant_symbols(
                conn, target_system_address, menu, checkpoint, dependency_recorder=dependency_recorder
            )
            if type(target_system_address) is int and target_system_address > 0
            else None
        )
        if found is None:
            if target_system_address is not None:
                reasons.append("buyer_prefilter_incomplete")
                if dependency_recorder is not None:
                    dependency_recorder.incomplete()
            commodities = commodities[:MAX_COMMODITIES]
        else:
            commodities = _buyer_relevant_frontier(commodities, found)
    bounded = {}
    for commodity in commodities:
        if checkpoint is not None:
            checkpoint()
        origins = sorted(menu[commodity], key=lambda market: (menu[commodity][market], market), reverse=True)
        if len(origins) > MAX_ORIGINS_PER_COMMODITY:
            reasons.append("origin_market_limit")
        bounded[commodity] = origins[:MAX_ORIGINS_PER_COMMODITY]
    return bounded, usage, refused


def _quote(conn: sqlite3.Connection, market: int, commodity: str, reasons: list[str]):
    # A lone surrogate cannot be bound as UTF-8. Check without allocating an
    # unbounded encoded copy of a received historical symbol.
    if not commodity.isascii() and any(0xD800 <= ord(char) <= 0xDFFF for char in commodity):
        reasons.append("commodity_encoding_invalid")
        return None
    rows = list(
        conn.execute(
            "SELECT obs_id,market_id,commodity,sell_price,buy_price,demand,supply,observed_at,source"
            " FROM market_observations WHERE market_id=? AND commodity=? AND is_latest=1 LIMIT 2",
            (market, commodity),
        )
    )
    if len(rows) > 1:
        reasons.append("latest_quote_conflict")
        return None
    return dict(rows[0]) if rows else None


def _add_witness_anchors(facts, symbols, witnesses, at, *, inherited=()):
    anchored = set(inherited)
    anchored.update((fact.market_id, fact.commodity, fact.sold_at) for fact in facts)
    for symbol in symbols:
        for market, stamp in witnesses.dates(symbol, at, MAX_ORIGINS_PER_COMMODITY):
            key = market, symbol, stamp
            if key not in anchored:
                anchored.add(key)
                facts.append(_fact(0, {"market_id": market, "commodity": symbol}, stamp))


def _identity_facts(
    conn, symbols, at, exact, reader, *, budget, reasons, checkpoint, strict_sql_errors, witnesses=None, buyers=()
):
    """Project each requested good from a capture once, regardless of the number of quoted ports."""
    anchors = dict.fromkeys((market, symbol, at) for market, symbol in exact)
    if witnesses is not None:
        series = [
            [(market, symbol, stamp) for market, stamp in witnesses.dates(symbol, at, MAX_ORIGINS_PER_COMMODITY)]
            for symbol in sorted(symbols)
        ]
        for group in zip_longest(*series):
            for anchor in group:
                if anchor is not None:
                    anchors.setdefault(anchor, None)
    for market, symbol in buyers:
        anchors.setdefault((market, symbol, at), None)
    if witnesses is None and symbols:
        event_ids, latest, previous_dates = _capture_window(conn, at, reasons, checkpoint, None)
        # Prioritize the quoted ports, followed by the current capture at each
        # market. Older captures retain their full native instant within the indexed second.
        now = parse_timestamp(at)
        dates = [(market, at) for market in event_ids]
        dates.extend(
            (market, rare_identity.timestamp(min(parse_timestamp(stamp).replace(microsecond=999999), now)))
            for market, stamp in previous_dates
            if market in event_ids and stamp != latest[market]
        )
        for market, stamp in dates:
            for symbol in symbols:
                anchors.setdefault((market, symbol, stamp), None)
    facts = [_fact(0, {"market_id": market, "commodity": symbol}, stamp) for market, symbol, stamp in anchors]
    return reader.resolve_many(
        facts, budget=budget, checkpoint=checkpoint, strict_sql_errors=strict_sql_errors, priority_order=True
    )


def _selling_markets(conn, discovered, system_address, reasons, checkpoint, dependency_recorder):
    """Find dated sellers by commodity, wherever its rare identity was established."""
    symbols = frozenset((*discovered, *rare_catalogue.symbols()))
    if dependency_recorder is not None:
        dependency_recorder.sellers(symbols)
    # Old read-only databases can still use the commodity lookup for unknown stock.
    current = conn.execute("PRAGMA user_version").fetchone()[0] >= 66
    stocked_index = " INDEXED BY ix_market_latest_commodity_date" if current else ""
    unknown_index = f" INDEXED BY {UNKNOWN_STOCK_INDEX}" if current else ""
    quote_rows = "SELECT market_id,observed_at FROM market_observations"
    current_ask = " WHERE commodity=:symbol AND is_latest=1 AND buy_price>0"
    offers_cte = (
        f"WITH offers AS ({quote_rows}{stocked_index}{current_ask} AND supply>0"
        f" UNION ALL {quote_rows}{unknown_index}{current_ask} AND supply IS NULL) "
    )
    menu = {}
    for symbol in sorted(symbols):
        if checkpoint is not None:
            checkpoint()
        if not symbol.isascii() and any(0xD800 <= ord(char) <= 0xDFFF for char in symbol):
            reasons.append("commodity_encoding_invalid")
            continue
        if dependency_recorder is not None:
            # A change to a port's mobility can admit an existing offer without a new commodity quote.
            for row in conn.execute(
                offers_cte + "SELECT DISTINCT market_id FROM offers LIMIT :limit",
                {"symbol": symbol, "limit": rare_eddn_watch.MAX_RECEIPT_MARKETS + 1},
            ):
                dependency_recorder.market(row[0])
        offers = conn.execute(
            offers_cte + "SELECT o.market_id FROM offers o"
            " JOIN stations s ON s.market_id=o.market_id LEFT JOIN markets m ON m.market_id=o.market_id"
            " WHERE s.system_address<>:target AND s.is_carrier=0 AND s.is_stronghold_carrier=0"
            " AND m.is_carrier IS NOT 1"
            " ORDER BY o.observed_at DESC,o.market_id LIMIT :limit",
            {"symbol": symbol, "target": system_address, "limit": MAX_ORIGINS_PER_COMMODITY + 1},
        ).fetchall()
        witnessed = discovered.get(symbol, ())
        quoted = [row[0] for row in offers]
        sellers = list(dict.fromkeys([*(market for market in witnessed if market in quoted), *quoted, *witnessed]))
        if len(sellers) > MAX_ORIGINS_PER_COMMODITY:
            reasons.append("origin_market_limit")
        if sellers:
            menu[symbol] = sellers[:MAX_ORIGINS_PER_COMMODITY]
            if dependency_recorder is not None:
                for market in menu[symbol]:
                    dependency_recorder.market(market)
    if len(menu) <= MAX_COMMODITIES:
        return menu
    reasons.append("commodity_limit")
    found = _buyer_relevant_symbols(conn, system_address, menu, checkpoint, dependency_recorder=dependency_recorder)
    if found is None:
        reasons.append("buyer_prefilter_incomplete")
        if dependency_recorder is not None:
            dependency_recorder.incomplete()
    # Preserve the existing order of previously discovered keys within the work budget.
    ordered = list(dict.fromkeys((*(symbol for symbol in discovered if symbol in menu), *menu)))
    retained = _buyer_relevant_frontier(ordered, found) if found is not None else ordered[:MAX_COMMODITIES]
    return {symbol: menu[symbol] for symbol in retained}


def _read_quotes(
    conn: sqlite3.Connection, address: int, menu, reasons: list[str], checkpoint=None, dependency_recorder=None
):
    if checkpoint is not None:
        checkpoint()
    targets = list(
        conn.execute(
            _TARGET_DETAILS,
            (address, MAX_TARGET_MARKETS + 1),
        )
    )
    if dependency_recorder is not None:
        for station in targets:
            dependency_recorder.market(station["market_id"])
    if len(targets) > MAX_TARGET_MARKETS:
        reasons.append("target_market_limit")
        targets.pop()
    buyers: list[dict[str, Any]] = []
    for station in targets:
        if station["is_carrier"] != 0:
            continue
        for commodity in menu:
            if checkpoint is not None:
                checkpoint()
            if len(buyers) == MAX_BUYERS:
                reasons.append("buyer_limit")
                break
            row = _quote(conn, station["market_id"], commodity, reasons)
            if row is not None:
                buyers.append({**dict(station), **row})
    origins: list[dict[str, Any]] = []
    for commodity, market_ids in menu.items():
        for market in market_ids:
            if checkpoint is not None:
                checkpoint()
            quote = _quote(conn, market, commodity, reasons)
            if quote is None:
                continue
            metadata = conn.execute(
                "SELECT s.system_address,COALESCE(s.star_system,m.system_name) AS star_system,"
                " COALESCE(s.station_name,m.station_name) AS station_name,s.max_pad,"
                " s.is_carrier AS station_carrier,s.is_stronghold_carrier,m.is_carrier AS market_carrier,y.x,y.y,y.z,"
                "s.dist_from_star_ls,s.status,s.status_at,s.last_seen_at,s.last_source,"
                "y.last_seen_at AS coordinates_at"
                " FROM markets m LEFT JOIN stations s ON s.market_id=m.market_id"
                " LEFT JOIN systems y ON y.system_address=s.system_address WHERE m.market_id=?",
                (market,),
            ).fetchone()
            if dependency_recorder is not None:
                if metadata is None:
                    dependency_recorder.incomplete()
                else:
                    dependency_recorder.system(metadata["system_address"])
            if metadata is not None and metadata["system_address"] is not None:
                origins.append({**dict(metadata), **quote})
            elif metadata is not None:
                reasons.append("origin_system_unknown")
    return buyers, origins


def _nearby_extension(
    conn,
    hint,
    *,
    at,
    now,
    system_address,
    target,
    selection,
    context,
    capacity,
    rules,
    menu,
    buyers,
    evidence,
    inherited_usage,
    witnesses=None,
    inherited_anchors=(),
    proposal_count,
    future,
    checkpoint,
    strict_sql_errors,
    dependency_recorder=None,
):
    """Re-admit at most one extra pair after the inherited plan is complete."""
    report = {
        "status": "skipped",
        "reason": "no_new_candidate",
        "center_address": hint.center_address,
        "center_name": hint.center_name,
        "radius": hint.radius,
        "searched_at": hint.searched_at,
        "search_reasons": hint.reasons,
        "markets_seen": hint.markets_seen,
        "markets_inspected": hint.markets_inspected,
        "candidate_pairs": hint.candidate_pairs,
        "candidate": None,
        "rarity_usage": {},
        "inherited_retained_count": proposal_count,
        "additional_simple_count": 0,
        "visible_proposal_count": proposal_count,
        "buyer_targets_examined": None,
        "buyer_targets_skipped_limit": None,
        "buyer_target_limit_reached": None,
        "buyer_coverage_partial": None,
    }

    def check():
        if checkpoint is not None:
            checkpoint()

    def skip(reason):
        if dependency_recorder is not None and reason in {"invalid_hint", "invalid_candidate"}:
            dependency_recorder.incomplete()
        report["reason"] = reason
        return report, None

    check()
    radius = _number(hint.radius)
    if (
        type(hint.center_address) is not int
        or hint.center_address != system_address
        or not isinstance(hint.center_name, str)
        or not hint.center_name.strip()
        or radius is None
        or not 0 < radius <= 100_000
        or _at(hint.searched_at, now) is None
    ):
        return skip("invalid_hint")
    if proposal_count >= MAX_PROPOSALS:
        return skip("proposal_limit")
    if not isinstance(hint.candidates, tuple) or len(hint.candidates) > 256:
        return skip("invalid_hint")
    existing = {(market, symbol) for symbol, values in menu.items() for market in values}
    candidate = None
    seen = set()
    for item in hint.candidates:
        check()
        if not isinstance(item, OriginHint):
            return skip("invalid_hint")
        if (
            type(item.market_id) is not int
            or item.market_id <= 0
            or type(item.expected_system_address) is not int
            or item.expected_system_address <= 0
            or not isinstance(item.commodity, str)
            or not item.commodity
            or commodity_symbol(item.commodity) != item.commodity
        ):
            return skip("invalid_candidate")
        key = item.market_id, item.commodity
        if key in seen:
            continue
        seen.add(key)
        if key not in existing:
            candidate = item
            break
    if candidate is None:
        return report, None
    if dependency_recorder is not None:
        dependency_recorder.market(candidate.market_id)
        dependency_recorder.system(candidate.expected_system_address)
    report["candidate"] = {
        "market_id": candidate.market_id,
        "commodity": candidate.commodity,
        "expected_system_address": candidate.expected_system_address,
    }
    maximum = RarityBudget()
    remaining = replace(
        maximum,
        anchors=max(0, maximum.anchors - inherited_usage.anchors),
        payloads=max(0, maximum.payloads - inherited_usage.payloads),
        compressed_bytes=max(0, maximum.compressed_bytes - inherited_usage.compressed_reserved),
        decompressed_bytes=max(0, maximum.decompressed_bytes - inherited_usage.decompressed_bytes),
    )
    if not all((remaining.anchors, remaining.payloads, remaining.compressed_bytes, remaining.decompressed_bytes)):
        return skip("proof_budget")

    reasons: list[str] = []
    origin = _quote(conn, candidate.market_id, candidate.commodity, reasons)
    check()
    if origin is None:
        if dependency_recorder is not None and "commodity_encoding_invalid" in reasons:
            dependency_recorder.incomplete()
        return skip("origin_quote_unavailable")
    metadata = conn.execute(
        "SELECT s.system_address,COALESCE(s.star_system,m.system_name) AS star_system,"
        " COALESCE(s.station_name,m.station_name) AS station_name,s.max_pad,"
        " s.is_carrier AS station_carrier,s.is_stronghold_carrier,m.is_carrier AS market_carrier,y.x,y.y,y.z,"
        "s.dist_from_star_ls,s.status,s.status_at,s.last_seen_at,s.last_source,"
        "y.last_seen_at AS coordinates_at"
        " FROM markets m LEFT JOIN stations s ON s.market_id=m.market_id"
        " LEFT JOIN systems y ON y.system_address=s.system_address WHERE m.market_id=?",
        (candidate.market_id,),
    ).fetchone()
    check()
    if dependency_recorder is not None:
        if metadata is None:
            dependency_recorder.incomplete()
        else:
            dependency_recorder.system(metadata["system_address"])
    if metadata is None or metadata["system_address"] != candidate.expected_system_address:
        if dependency_recorder is not None:
            dependency_recorder.incomplete()
        return skip("origin_identity_unavailable")
    origin = {**dict(metadata), **origin}
    target_rows = list(
        conn.execute(
            _TARGET_DETAILS,
            (system_address, MAX_TARGET_MARKETS + 1),
        )
    )
    targets = target_rows[:MAX_TARGET_MARKETS]
    report.update(
        buyer_targets_examined=0,
        buyer_targets_skipped_limit=0,
        buyer_target_limit_reached=len(target_rows) > MAX_TARGET_MARKETS,
        buyer_coverage_partial=len(target_rows) > MAX_TARGET_MARKETS,
    )
    inherited = {(row["market_id"], row["commodity"]): row for row in buyers}
    selected_buyers = []
    additional = 0
    buyer_limit = False
    for station in targets:
        check()
        if station["is_carrier"] != 0:
            continue
        key = station["market_id"], candidate.commodity
        row = inherited.get(key)
        if row is None:
            if len(buyers) + additional >= MAX_BUYERS:
                buyer_limit = True
                report["buyer_targets_skipped_limit"] += 1
                report["buyer_coverage_partial"] = True
                continue
            report["buyer_targets_examined"] += 1
            quote = _quote(conn, station["market_id"], candidate.commodity, reasons)
            check()
            if quote is None:
                continue
            row = {**dict(station), **quote}
            additional += 1
        else:
            report["buyer_targets_examined"] += 1
        selected_buyers.append(row)
    if not selected_buyers:
        return skip("buyer_limit" if buyer_limit else "buyer_unavailable")

    # All inherited facts use the same at/market/symbol anchor and snapshot.
    next_evidence = dict(evidence)
    missing = [row for row in selected_buyers if (row["market_id"], row["commodity"]) not in next_evidence]
    origin_key = candidate.market_id, candidate.commodity
    facts = [_fact(index + 2, row, at) for index, row in enumerate(missing)]
    if origin_key not in next_evidence:
        facts.append(_fact(1, origin, at))
    if witnesses is not None:
        _add_witness_anchors(facts, (candidate.commodity,), witnesses, at, inherited=inherited_anchors)
    reader = MarketRarityReader(repo.MarketSnapshotSource(conn), rarity_items)
    resolved = reader.resolve_many(
        facts,
        budget=remaining,
        **({"checkpoint": checkpoint} if checkpoint is not None else {}),
        **({"strict_sql_errors": True} if strict_sql_errors else {}),
    )
    check()
    report["rarity_usage"] = asdict(reader.usage)
    next_evidence = rare_identity.collect(resolved, next_evidence)
    purchase, outcome = _origin_facts(
        origin, system_address=system_address, evidence=next_evidence, selection=selection, now=now
    )
    if purchase is None:
        rarity = next_evidence.get(origin_key)
        return skip(
            "proof_budget"
            if rarity is not None and rarity.status == "budget_exhausted"
            else outcome or "origin_refused"
        )
    if purchase["stock"] == 0:
        return skip("stock_zero")
    for buyer in selected_buyers:
        check()
        sale, _outcome = _buyer_facts(
            purchase,
            buyer,
            system_address=system_address,
            target=target,
            selection=selection,
            now=now,
            context=context,
        )
        if sale is None:
            continue
        ask, stock, price_at = purchase["ask"], purchase["stock"], purchase["at"]
        bid, demand, sale_at = sale["bid"], sale["demand"], sale["at"]
        if rules.state_prices.demand_limits_sale and demand == 0:
            continue
        circuit = _received_circuit(context, purchase, sale, demand_limits_sale=rules.state_prices.demand_limits_sale)
        quantity = circuit.quantity
        distance = _distance(origin, target)
        jump_range = _number(context.reference_maximum_range)
        ratio = distance / jump_range if distance is not None and jump_range is not None and jump_range > 0 else None
        jumps = math.ceil(ratio) if ratio is not None and math.isfinite(ratio) else None
        proposal_reasons = [
            "dated_quotes_not_guaranteed",
            "personal_allocation_unknown",
            "commodity_legality_unknown",
            "loaded_range_and_route_unknown",
            "duration_unknown",
            "rare_merit_model_unavailable",
        ]
        for condition, reason in (
            (quantity is None, "quantity_unknown"),
            (bid is None, "destination_price_unknown"),
            (demand is None, "demand_unknown"),
            (sale["purchase_pad"] is None or sale["sale_pad"] is None, "pad_fit_unknown"),
            (distance is None, "coordinates_unknown"),
            (jumps is None, "jump_effort_unknown"),
        ):
            if condition:
                proposal_reasons.append(reason)
        rarity = purchase["rarity"]
        proposal = {
            "circuit": circuit.packet(),
            "commodity": origin["commodity"],
            "origin_system": origin["star_system"],
            "origin_system_address": origin["system_address"],
            "origin_market_id": origin["market_id"],
            "origin_station": origin["station_name"],
            "sale_market_id": buyer["market_id"],
            "sale_station": buyer["station_name"],
            "quantity": quantity,
            "stock": stock,
            "demand": demand,
            "ask": ask,
            "bid": bid,
            "purchase_credits": circuit.commercial.purchase_credits,
            "sale_credits": circuit.commercial.sale_credits,
            "profit_credits": circuit.commercial.profit_credits,
            "purchase_price_at": price_at,
            "sale_price_at": sale_at,
            "rarity_at": rarity.observed_at,
            "rarity_snapshot_ids": rarity.snapshot_ids,
            "rarity_sha256s": rarity.sha256s,
            "distance_ly": distance,
            "optimistic_standard_jumps": jumps,
            "reference_maximum_range": jump_range,
            "purchase_pad_fit": sale["purchase_pad"],
            "sale_pad_fit": sale["sale_pad"],
            "merits": None,
            "merits_per_hour": None,
            "duration_seconds": None,
            "source": "dated_local_quotes",
            "confidence": None,
            "status": circuit.status,
            "reasons": list(dict.fromkeys((*proposal_reasons, *circuit.reasons))),
        }
        if future:
            for name in ("quantity", "status", "reasons"):
                proposal[name] = deepcopy(proposal["circuit"][name])
            for name in ("purchase_credits", "sale_credits", "profit_credits"):
                proposal[name] = proposal["circuit"]["commercial"][name]
        report.update(
            status="added",
            reason="added",
            additional_simple_count=1,
            visible_proposal_count=proposal_count + 1,
        )
        return report, proposal
    return skip("buyer_refused")


def _session_planning_context(selected: Mapping[str, Any]) -> rare_circuits.PlanningContext:
    """Adapt one admitted session choice without inventing its physical cargo."""
    capacity = _integer(selected.get("capacity"))
    current, qualified = selected.get("is_current") is True, selected.get("cargo_qualified") is True
    retained = free = None
    scenario = "unknown_current_hold" if current else "empty_hold_assumption"
    if not current:
        retained, free = (0, capacity) if capacity is not None else (None, None)
    elif qualified and capacity is not None:
        free, retained = _integer(selected.get("free_capacity")), _integer(selected.get("cargo_count"))
        inconsistent = (
            free is not None
            and free > capacity
            or retained is not None
            and retained > capacity
            or free is not None
            and retained is not None
            and free + retained != capacity
        )
        if inconsistent:
            scenario = "inconsistent_current_hold"
        if selected.get("cargo_count") is None and free is not None and free <= capacity:
            retained = capacity - free
        if inconsistent or free is None or retained is None or free + retained != capacity:
            retained = free = None
        else:
            scenario = "received_cargo"
    ship = selected.get("ship") or {}
    reference = selected.get("loadout_ref") or {}
    return rare_circuits.PlanningContext(
        source_kind="session",
        selection_key=tuple(selected["selection_key"]) if selected.get("selection_key") else None,
        loadout_ref=tuple(
            (key, reference.get(key)) for key in ("file_name", "line_no", "timestamp", "sha256", "event_id")
        ),
        equipment_at=selected.get("at"),
        ship_name=ship.get("name"),
        ship_model=ship.get("model"),
        scenario=scenario,
        nominal_capacity=capacity,
        usable_space=free,
        retained_cargo=retained,
        cargo_at=selected.get("cargo_at") if current and qualified else None,
        required_pad=selected.get("required_pad"),
        reference_maximum_range=_number(selected.get("maximum_jump_range")),
        required_pad_source=("session_setting" if current else "selected_input")
        if selected.get("required_pad") is not None
        else None,
    )


def planning_context(selected: Mapping[str, Any]) -> rare_circuits.PlanningContext:
    """Keep the public session adapter independent of the reader's keyword."""
    return _session_planning_context(selected)


def _port(row: Mapping[str, Any], now: datetime, *, coordinates=None, coordinates_at=None) -> rare_circuits.Port:
    values = [_number(row.get(axis)) for axis in ("x", "y", "z")] if coordinates is None else coordinates
    coords = tuple(values) if len(values) == 3 and all(value is not None for value in values) else None
    received = markets.Market(int(row["market_id"]), row.get("station_name") or "", status=row.get("status"))
    return rare_circuits.Port(
        system_address=int(row["system_address"]),
        market_id=int(row["market_id"]),
        system_name=row.get("star_system"),
        station_name=row.get("station_name"),
        coordinates=coords,
        max_pad=row.get("max_pad"),
        approach_ls=_number(row.get("dist_from_star_ls")),
        closed=received.closed
        if isinstance(received.status, str) and received.status.strip() and _at(row.get("status_at"), now) is not None
        else None,
        station_at=_at(row.get("last_seen_at"), now),
        station_source=row.get("last_source"),
        status=row.get("status"),
        status_at=_at(row.get("status_at"), now),
        coordinates_record_at=_at(coordinates_at or row.get("coordinates_at"), now),
    )


def _origin_facts(origin, *, system_address, evidence, selection, now):
    """Admit one already-read origin; leave historical counters to the caller."""
    if origin["system_address"] == system_address:
        return None, None
    commodity, market = origin["commodity"], origin["market_id"]
    rarity = rare_identity.resolve(commodity, evidence, preferred_market=market)
    if rarity is None:
        return None, "rarity_refused"
    if (
        origin["station_carrier"] != 0
        or origin["is_stronghold_carrier"] != 0
        or origin["market_carrier"] not in (None, 0)
    ):
        return None, "origin_carrier_or_access_unknown"
    if origin["system_address"] is None:
        return None, "origin_system_unknown"
    port = _port(origin, now)
    if port.closed or origin["market_id"] in selection.excluded(origin["system_address"]):
        return None, "origin_market_unavailable"
    ask, stock, at = _integer(origin["buy_price"]), _integer(origin["supply"]), _at(origin["observed_at"], now)
    if at is None or ask is None:
        return None, "origin_price_unknown"
    return {"row": origin, "port": port, "ask": ask, "stock": stock, "at": at, "rarity": rarity}, None


def _buyer_facts(purchase, buyer, *, system_address, target, selection, now, context):
    """Qualify the same pair for a Single or the supplementary zero cohort."""
    if buyer["commodity"] != purchase["row"]["commodity"]:
        return None, None
    port = _port(
        buyer,
        now,
        coordinates=[_number(target.get(axis)) for axis in ("x", "y", "z")],
        coordinates_at=target.get("last_seen_at"),
    )
    if port.closed or buyer["market_id"] in selection.excluded(system_address):
        return None, "sale_market_unavailable"
    bid, demand, at = _integer(buyer["sell_price"]), _integer(buyer["demand"]), _at(buyer["observed_at"], now)
    if at is None:
        return None, None
    purchase_pad = _pad(context.required_pad, purchase["row"]["max_pad"])
    sale_pad = _pad(context.required_pad, buyer["max_pad"])
    if purchase_pad is False or sale_pad is False:
        return None, None
    return {
        "row": buyer,
        "port": port,
        "bid": bid,
        "demand": demand,
        "at": at,
        "purchase_pad": purchase_pad,
        "sale_pad": sale_pad,
    }, None


def _received_circuit(context, purchase, sale, *, demand_limits_sale):
    origin, buyer, rarity = purchase["row"], sale["row"], purchase["rarity"]
    return rare_circuits.plan_two_port(
        context,
        purchase["port"],
        sale["port"],
        rare_circuits.Quote(
            origin["commodity"], purchase["ask"], purchase["stock"], purchase["at"], origin["obs_id"], origin["source"]
        ),
        rare_circuits.Quote(
            buyer["commodity"], sale["bid"], sale["demand"], sale["at"], buyer["obs_id"], buyer["source"]
        ),
        rarity,
        demand_limits_sale=demand_limits_sale,
    )


def _proposal_sort_key(item):
    if isinstance(item, rare_circuits.TwoOriginBasket):
        profit = item.commercial.profit_credits
        commodities = tuple(sorted(line.commodity for stop in item.stops for line in stop.lines))
        origins = tuple(stop.port.market_id for stop in item.stops)
        ports = tuple(
            (port.system_address, port.market_id) for port in (item.base, *(stop.port for stop in item.stops))
        )
        return profit is None, -(profit or 0), commodities, origins, item.base.market_id, ports
    if "basket" in item:
        basket = item["basket"]
        profit = basket["commercial"]["profit_credits"]
        commodities = tuple(line["commodity"] for line in basket["lines"])
        origin, sale = basket["buy_port"]["market_id"], basket["base"]["market_id"]
    else:
        profit, commodities = item["profit_credits"], (item["commodity"],)
        origin, sale = item["origin_market_id"], item["sale_market_id"]
    return profit is None, -(profit or 0), commodities, (origin,), sale, ()


def _cohort_single_optimum(rows, proposals):
    """Find the matching individual only after the cohort helper proved a one-lot optimum."""
    positive = []
    for row in rows:
        ask, bid = row.evidence.purchase_quote.price, row.evidence.sale_quote.price
        if type(row.quantity) is int and row.quantity > 0 and type(ask) is int and type(bid) is int and bid > ask:
            positive.append(row)
    if not positive:
        return None
    best = min(
        positive,
        key=lambda row: (
            -(row.evidence.sale_quote.price - row.evidence.purchase_quote.price),
            row.evidence.purchase_quote.commodity,
        ),
    )
    budget, coherent = rare_circuits._basket_budget(best.source_context)
    if not coherent or budget is None or best.quantity > budget:
        return None
    packet = best.packet()
    matches = [
        proposal
        for proposal in proposals
        if isinstance(proposal, dict)
        and proposal.get("circuit") == packet
        and proposal.get("quantity") == best.quantity
        and proposal.get("profit_credits") == best.commercial.profit_credits
    ]
    return matches[0] if len(matches) == 1 else None


def _two_origin_cohorts(pairs):
    """Count raw pairs cheaply and yield them lazily, round-robin by sale port."""
    groups = {}
    for (origin_address, origin_market, sale_address, sale_market), rows in pairs.items():
        groups.setdefault((sale_address, sale_market), {})[(origin_address, origin_market)] = tuple(rows)
    pair_count = sum(len(origins) * (len(origins) - 1) // 2 for origins in groups.values())

    def received_pairs():
        active = [(groups[key], iter(combinations(sorted(groups[key]), 2))) for key in sorted(groups)]
        while active:
            remaining = []
            for origins, iterator in active:
                keys = next(iterator, None)
                if keys is not None:
                    yield origins[keys[0]], origins[keys[1]]
                    remaining.append((origins, iterator))
            active = remaining

    return pair_count, received_pairs()


def load(
    conn: sqlite3.Connection,
    rules: GameRules,
    *,
    now: datetime,
    system_address: int,
    selected: Mapping[str, Any] | None = None,
    candidate: Any,
    selection: market_selection.Snapshot | None = None,
    planning_context: rare_circuits.PlanningContext | None = None,
    source_dataset_id: str | None = None,
    checkpoint: Callable[[], None] | None = None,
    strict_sql_errors: bool = False,
    shared_witnesses: rare_identity.Witnesses | None = None,
    nearby_hint: NearbyHint | None = None,
    dependency_recorder: Any = None,
) -> dict[str, Any]:
    """Build at most five dated proposals without network or write operations."""
    if dependency_recorder is not None:
        dependency_recorder.target_system(system_address)
    selected = selected if selected is not None else {}
    future = planning_context is not None and planning_context.future_budget is not None
    result: dict[str, Any] = {
        "status": "unknown",
        "reasons": [],
        "selected_key": deepcopy(selected.get("selection_key")),
        "loadout_ref": deepcopy(selected.get("loadout_ref")),
        "at": rare_identity.timestamp(now),
        "equipment_at": selected.get("at"),
        "capacity": _integer(selected.get("capacity")),
        "scenario": "unknown",
        "proposals": [],
        "merits": None,
        "merits_per_hour": None,
        "coverage": {
            "scope": "received_local_markets",
            "complete": True,
            "stock_zero_count": 0,
            "stock_unknown_count": 0,
            "rarity_refused_count": 0,
        },
    }

    def without_market_reads() -> dict[str, Any]:
        # These branches use only the already-captured target/context; an
        # unrelated market update cannot change their result. The recorder's
        # invalid flag remains sticky, including invalid target or hint input.
        if dependency_recorder is not None:
            dependency_recorder.complete()
        return result

    reasons = result["reasons"]
    if not future and (selected.get("status") != "received" or not selected.get("loadout_ref")):
        result.update(status="unavailable", reasons=["selected_equipment_unavailable"])
        return without_market_reads()
    context = planning_context if future else _session_planning_context(selected)
    if future:
        result.update(
            selected_key=context.selection_key,
            loadout_ref=dict(context.loadout_ref) or None,
            equipment_at=context.equipment_at,
            capacity=context.nominal_capacity,
            scenario=context.scenario,
            source_context=asdict(context),
        )
    else:
        result["scenario"] = {
            "empty_hold_assumption": "empty_hold_plan",
            "received_cargo": "received_free_hold",
        }.get(context.scenario, context.scenario)
    capacity = result["capacity"]
    if future and (
        context.future_budget.capacity.value is not None
        and context.future_budget.reserves.value is not None
        and context.future_budget.reserves.value > context.future_budget.capacity.value
    ):
        result.update(status="unavailable", reasons=["future_budget_invalid"])
        return without_market_reads()
    if capacity is None:
        reasons.append("capacity_unknown")
    elif capacity == 0:
        result.update(status="unavailable", reasons=["no_cargo_capacity"])
        return without_market_reads()
    if future:
        capacity = context.future_budget.purchase_budget
    else:
        capacity = context.usable_space
    result["scenario_capacity"] = capacity
    activity = rules.activities.get("sell_rare_goods")
    effect, power = _field(candidate, "pp_activity"), _field(candidate, "controlling_power")
    evidence = _field(candidate, "evidence") or {}
    presence = _field(candidate, "rare_acquisition_power_present")
    if presence is None and isinstance(evidence, Mapping):
        presence = evidence.get("rare_acquisition_power_present")
    admissibility, reason = rare_eligibility.decision(
        activity, effect, power, state=_field(candidate, "powerplay_state"), acquisition_power_present=presence
    )
    if admissibility == "ineligible":
        result.update(status="ineligible", reasons=["rare_activity_ineligible", reason])
        return without_market_reads()
    if admissibility == "unknown":
        result.update(status="unknown", reasons=["rare_activity_eligibility_unknown"])
        return without_market_reads()
    try:
        conn.execute("SAVEPOINT rare_ship_plan_read")
    except BaseException:
        if dependency_recorder is not None:
            dependency_recorder.incomplete()
        raise
    try:
        selection = selection if selection is not None else market_selection.load(conn)
        key = selected.get("selection_key")
        collection = conn.execute("SELECT value FROM meta WHERE key='fleet:dataset_id'").fetchone()
        expected_dataset = (
            source_dataset_id if future else key[0] if isinstance(key, tuple | list) and len(key) == 4 else None
        )
        if (not future and expected_dataset is None) or (
            expected_dataset is not None and (collection is None or collection[0] != expected_dataset)
        ):
            result.update(status="unavailable", reasons=["selected_dataset_changed"])
            return result
        target_row = conn.execute(
            "SELECT name,x,y,z,last_seen_at FROM systems WHERE system_address=?",
            (system_address,),
        ).fetchone()
        target = dict(target_row) if target_row is not None else {}
        if dependency_recorder is not None and target_row is None:
            dependency_recorder.incomplete()
        if checkpoint is not None:
            checkpoint()
        if dependency_recorder is not None:
            for (market_id,) in conn.execute(
                "SELECT market_id FROM stations WHERE system_address=? LIMIT ?",
                (system_address, rare_eddn_watch.MAX_RECEIPT_MARKETS + 1),
            ):
                dependency_recorder.market(market_id)
        witnesses = shared_witnesses if shared_witnesses is not None else rare_identity.Witnesses()
        discovered, menu_usage, refused_count = _discover_origins(
            conn,
            result["at"],
            reasons,
            checkpoint=checkpoint,
            strict_sql_errors=strict_sql_errors,
            target_system_address=system_address,
            dependency_recorder=dependency_recorder,
            witnesses=witnesses,
        )
        if checkpoint is not None:
            checkpoint()
        result["coverage"]["rarity_refused_count"] = refused_count
        menu = _selling_markets(conn, discovered, system_address, reasons, checkpoint, dependency_recorder)
        buyers, origins = _read_quotes(
            conn, system_address, menu, reasons, checkpoint=checkpoint, dependency_recorder=dependency_recorder
        )
        if checkpoint is not None:
            checkpoint()
        # Higher event IDs are decoded first for equal dates: buyers must not
        # lose their negative or conflicting evidence to additional origins.
        anchors = [
            *(_fact(len(origins) + index + 1, row, result["at"]) for index, row in enumerate(buyers)),
            *(_fact(index + 1, row, result["at"]) for index, row in enumerate(origins)),
        ]
        _add_witness_anchors(anchors, menu, witnesses, result["at"])
        reader = MarketRarityReader(repo.MarketSnapshotSource(conn), rarity_items)
        resolved = reader.resolve_many(
            anchors,
            budget=RarityBudget(),
            **({"checkpoint": checkpoint} if checkpoint is not None else {}),
            **({"strict_sql_errors": True} if strict_sql_errors else {}),
        )
        if checkpoint is not None:
            checkpoint()
        evidence = rare_identity.collect(resolved)
        if any(row.rarity.status == "budget_exhausted" for row in resolved[: len(buyers)]):
            reasons.append("buyer_rarity_budget_exhausted")
        if any(row.rarity.status == "budget_exhausted" for row in resolved[len(buyers) :]):
            reasons.append("origin_rarity_budget_exhausted")
        result["coverage"].update(
            buyers=len(buyers), origins=len(origins), menu_rarity_usage=menu_usage, rarity_usage=asdict(reader.usage)
        )
        proposals = []
        cohort = []
        zero_origins, zero_pairs = [], []
        for origin in origins:
            if checkpoint is not None:
                checkpoint()
            purchase, outcome = _origin_facts(
                origin, system_address=system_address, evidence=evidence, selection=selection, now=now
            )
            if purchase is None:
                if outcome == "rarity_refused":
                    result["coverage"]["rarity_refused_count"] += 1
                elif outcome is not None:
                    reasons.append(outcome)
                continue
            rarity = purchase["rarity"]
            ask, stock, price_at = purchase["ask"], purchase["stock"], purchase["at"]
            if stock == 0:
                result["coverage"]["stock_zero_count"] += 1
                zero_origins.append(purchase)
                continue
            if stock is None:
                result["coverage"]["stock_unknown_count"] += 1
            for buyer in buyers:
                if checkpoint is not None:
                    checkpoint()
                sale, outcome = _buyer_facts(
                    purchase,
                    buyer,
                    system_address=system_address,
                    target=target,
                    selection=selection,
                    now=now,
                    context=context,
                )
                if sale is None:
                    if outcome is not None:
                        reasons.append(outcome)
                    continue
                bid, demand, sale_at = sale["bid"], sale["demand"], sale["at"]
                if rules.state_prices.demand_limits_sale and demand == 0:
                    zero_pairs.append((purchase, sale))
                    continue
                purchase_pad, sale_pad = sale["purchase_pad"], sale["sale_pad"]
                circuit = _received_circuit(
                    context, purchase, sale, demand_limits_sale=rules.state_prices.demand_limits_sale
                )
                quantity = circuit.quantity
                distance = _distance(origin, target)
                jump_range = _number(context.reference_maximum_range)
                ratio = (
                    distance / jump_range
                    if distance is not None and jump_range is not None and jump_range > 0
                    else None
                )
                jumps = math.ceil(ratio) if ratio is not None and math.isfinite(ratio) else None
                proposal_reasons = [
                    "dated_quotes_not_guaranteed",
                    "personal_allocation_unknown",
                    "commodity_legality_unknown",
                    "loaded_range_and_route_unknown",
                    "duration_unknown",
                    "rare_merit_model_unavailable",
                ]
                for condition, reason in (
                    (quantity is None, "quantity_unknown"),
                    (bid is None, "destination_price_unknown"),
                    (demand is None, "demand_unknown"),
                    (purchase_pad is None or sale_pad is None, "pad_fit_unknown"),
                    (distance is None, "coordinates_unknown"),
                    (jumps is None, "jump_effort_unknown"),
                ):
                    if condition:
                        proposal_reasons.append(reason)
                cohort.append(circuit)
                proposals.append(
                    {
                        "circuit": circuit.packet(),
                        "commodity": origin["commodity"],
                        "origin_system": origin["star_system"],
                        "origin_system_address": origin["system_address"],
                        "origin_market_id": origin["market_id"],
                        "origin_station": origin["station_name"],
                        "sale_market_id": buyer["market_id"],
                        "sale_station": buyer["station_name"],
                        "quantity": quantity,
                        "stock": stock,
                        "demand": demand,
                        "ask": ask,
                        "bid": bid,
                        "purchase_credits": circuit.commercial.purchase_credits,
                        "sale_credits": circuit.commercial.sale_credits,
                        "profit_credits": circuit.commercial.profit_credits,
                        "purchase_price_at": price_at,
                        "sale_price_at": sale_at,
                        "rarity_at": rarity.observed_at,
                        "rarity_snapshot_ids": rarity.snapshot_ids,
                        "rarity_sha256s": rarity.sha256s,
                        "distance_ly": distance,
                        "optimistic_standard_jumps": jumps,
                        "reference_maximum_range": jump_range,
                        "purchase_pad_fit": purchase_pad,
                        "sale_pad_fit": sale_pad,
                        "merits": None,
                        "merits_per_hour": None,
                        "duration_seconds": None,
                        "source": "dated_local_quotes",
                        "confidence": None,
                        "status": circuit.status,
                        "reasons": list(dict.fromkeys((*proposal_reasons, *circuit.reasons))),
                    }
                )
                if future:
                    proposal = proposals[-1]
                    circuit = proposal["circuit"]
                    for name in ("quantity", "status", "reasons"):
                        proposal[name] = deepcopy(circuit[name])
                    for name in ("purchase_credits", "sale_credits", "profit_credits"):
                        proposal[name] = circuit["commercial"][name]
        result["coverage"]["proposal_count"] = len(proposals)
        for purchase in zero_origins:
            for buyer in buyers:
                if checkpoint is not None:
                    checkpoint()
                sale, _outcome = _buyer_facts(
                    purchase,
                    buyer,
                    system_address=system_address,
                    target=target,
                    selection=selection,
                    now=now,
                    context=context,
                )
                if sale is not None:
                    zero_pairs.append((purchase, sale))
        for purchase, sale in zero_pairs:
            if checkpoint is not None:
                checkpoint()
            cohort.append(
                _received_circuit(context, purchase, sale, demand_limits_sale=rules.state_prices.demand_limits_sale)
            )
        pairs = {}
        for circuit in cohort:
            key = (
                circuit.buy_port.system_address,
                circuit.buy_port.market_id,
                circuit.base.system_address,
                circuit.base.market_id,
            )
            pairs.setdefault(key, []).append(circuit)
        attempts = candidates = allocations = 0
        single_optima = []
        outcomes = {}
        for rows in pairs.values():
            if checkpoint is not None:
                checkpoint()
            if len({row.evidence.purchase_quote.commodity for row in rows}) < 2:
                continue
            attempts += 1
            basket, issues = rare_circuits.same_port_basket(
                tuple(rows), demand_limits_sale=rules.state_prices.demand_limits_sale
            )
            if basket is None and issues == ("basket_budget_exceeded",):
                if len(rows) == 2:
                    basket, _allocation_issues = rare_circuits.allocate_two_lot_basket(
                        tuple(rows), demand_limits_sale=rules.state_prices.demand_limits_sale
                    )
                else:
                    basket, allocation_issues = rare_circuits.allocate_many_lot_basket(
                        tuple(rows), demand_limits_sale=rules.state_prices.demand_limits_sale
                    )
                    if allocation_issues and allocation_issues[0] in {
                        "allocation_input_unknown",
                        "allocation_scope_exceeded",
                        "allocation_no_positive_margin",
                        "basket_line_conflict",
                        "basket_context_incoherent",
                    }:
                        issues = allocation_issues
                    elif allocation_issues == ("allocation_single_lot_optimal",):
                        single = _cohort_single_optimum(rows, proposals)
                        if single is not None:
                            single_optima.append(single)
                            issues = allocation_issues
                if basket is not None:
                    allocations += 1
            if basket is not None:
                proposals.append({"basket": basket.packet()})
                candidates += 1
            else:
                outcome = issues[0]
                outcomes[outcome] = outcomes.get(outcome, 0) + 1
        pair_count, tour_pairs = _two_origin_cohorts(pairs)
        tour_attempts = tour_candidates = tour_allocations = three_lot_allocations = 0
        tour_outcomes = {}
        for first, second in tour_pairs:
            if tour_attempts == MAX_TOUR_PAIRS:
                break
            if checkpoint is not None:
                checkpoint()
            tour_attempts += 1
            tour, issues = rare_circuits.two_origin_basket(
                first, second, demand_limits_sale=rules.state_prices.demand_limits_sale
            )
            if (
                tour is None
                and issues == ("tour_budget_exceeded",)
                and (len(first) == len(second) == 1 or sorted((len(first), len(second))) == [1, 2])
            ):
                allocator = (
                    rare_circuits.allocate_two_origin_basket
                    if len(first) == len(second) == 1
                    else rare_circuits.allocate_three_lot_two_origin_basket
                )
                adjusted, _adjustment_issues = allocator(
                    first, second, demand_limits_sale=rules.state_prices.demand_limits_sale
                )
                if adjusted is not None:
                    tour = adjusted
                    tour_allocations += 1
                    if sorted((len(first), len(second))) == [1, 2]:
                        three_lot_allocations += 1
            if tour is not None:
                proposals.append(tour)
                tour_candidates += 1
            else:
                outcome = issues[0]
                tour_outcomes[outcome] = tour_outcomes.get(outcome, 0) + 1
            if checkpoint is not None:
                checkpoint()
        if checkpoint is not None:
            checkpoint()
        proposals.sort(key=_proposal_sort_key)
        retained_proposals = proposals[:MAX_PROPOSALS]
        if checkpoint is not None:
            checkpoint()
        result["proposals"] = [
            {"tour": proposal.packet()} if isinstance(proposal, rare_circuits.TwoOriginBasket) else proposal
            for proposal in retained_proposals
        ]
        basket_retained = sum("basket" in proposal for proposal in result["proposals"])
        if attempts:
            result["basket_coverage"] = {
                "scope": "received_local_pairs",
                "pair_attempt_count": attempts,
                "basket_candidate_count": candidates,
                "combined_candidate_count": len(proposals),
                "combined_retained_count": len(result["proposals"]),
                "basket_retained_count": basket_retained,
                "basket_truncated_count": candidates - basket_retained,
                "assembly_reason_counts": dict(sorted(outcomes.items())),
            }
            if allocations:
                result["basket_coverage"]["allocation_recovered_count"] = allocations
                result["basket_coverage"]["allocation_retained_count"] = sum(
                    isinstance(proposal, dict)
                    and "basket" in proposal
                    and proposal["basket"].get("allocation") is not None
                    for proposal in retained_proposals
                )
            if single_optima:
                result["basket_coverage"]["allocation_single_optimum_count"] = len(single_optima)
                result["basket_coverage"]["allocation_single_retained_count"] = sum(
                    any(single is retained for retained in retained_proposals) for single in single_optima
                )
        if pair_count:
            tour_retained = sum("tour" in proposal for proposal in result["proposals"])
            result["tour_coverage"] = {
                "scope": "received_local_two_origin_pairs",
                "pair_limit": MAX_TOUR_PAIRS,
                "pair_count": pair_count,
                "pair_attempt_count": tour_attempts,
                "pair_unexamined_count": pair_count - tour_attempts,
                "tour_candidate_count": tour_candidates,
                "tour_retained_count": tour_retained,
                "tour_truncated_count": tour_candidates - tour_retained,
                "same_port_candidate_count": candidates,
                "same_port_retained_count": basket_retained,
                "combined_candidate_count": len(proposals),
                "combined_retained_count": len(result["proposals"]),
                "assembly_reason_counts": dict(sorted(tour_outcomes.items())),
            }
            if tour_allocations:
                result["tour_coverage"]["allocation_recovered_count"] = tour_allocations
                result["tour_coverage"]["allocation_retained_count"] = sum(
                    isinstance(proposal, rare_circuits.TwoOriginBasket) and proposal.allocation is not None
                    for proposal in retained_proposals
                )
            if three_lot_allocations:
                result["tour_coverage"]["allocation_three_lot_recovered_count"] = three_lot_allocations
                result["tour_coverage"]["allocation_three_lot_retained_count"] = sum(
                    isinstance(proposal, rare_circuits.TwoOriginBasket)
                    and proposal.allocation is not None
                    and proposal.allocation.objective == "known_three_lot_two_origin_gross_trading_profit"
                    for proposal in retained_proposals
                )
        result["status"] = "conditional" if proposals else "unknown"
        if not proposals:
            reasons.append("no_admitted_local_rare_offer")
        result["reasons"] = list(dict.fromkeys(reasons))
        result["coverage"]["complete"] = not any(
            "limit" in reason
            or reason
            in {
                "snapshot_market_identity_invalid",
                "snapshot_future_excluded",
                "snapshot_payload_invalid",
                "discovery_rarity_budget_exhausted",
                "buyer_rarity_budget_exhausted",
                "origin_rarity_budget_exhausted",
                "buyer_prefilter_incomplete",
                "commodity_encoding_invalid",
            }
            for reason in reasons
        )
        if nearby_hint is not None:
            extension, proposal = _nearby_extension(
                conn,
                nearby_hint,
                at=result["at"],
                now=now,
                system_address=system_address,
                target=target,
                selection=selection,
                context=context,
                capacity=capacity,
                rules=rules,
                menu=menu,
                buyers=buyers,
                evidence=evidence,
                inherited_usage=reader.usage,
                witnesses=witnesses,
                inherited_anchors=((fact.market_id, fact.commodity, fact.sold_at) for fact in anchors),
                proposal_count=len(result["proposals"]),
                future=future,
                checkpoint=checkpoint,
                strict_sql_errors=strict_sql_errors,
                dependency_recorder=dependency_recorder,
            )
            result["nearby_extension"] = extension
            if proposal is not None:
                result["proposals"].append(proposal)
                result["status"] = "conditional"
                result["reasons"] = [reason for reason in result["reasons"] if reason != "no_admitted_local_rare_offer"]
        if dependency_recorder is not None:
            if "commodity_encoding_invalid" in result["reasons"]:
                dependency_recorder.incomplete()
            dependency_recorder.complete()
        return result
    except sqlite3.Error:
        if strict_sql_errors:
            raise
        if checkpoint is not None:
            checkpoint()
        result.update(status="unknown", reasons=["local_market_read_unavailable"])
        result["coverage"]["complete"] = False
        result["proposals"] = []
        return result
    finally:
        try:
            conn.execute("RELEASE SAVEPOINT rare_ship_plan_read")
        except BaseException:
            if dependency_recorder is not None:
                dependency_recorder.incomplete()
            raise


def _history_draft_packet(seed, *, source_context, source_dataset_id, at=None):
    if not isinstance(seed, rare_circuits.HistoryRouteSeed | rare_circuits.HistoryTwoOriginRouteSeed):
        raise TypeError("A history draft requires an admitted immutable seed")
    two_origins = isinstance(seed, rare_circuits.HistoryTwoOriginRouteSeed)
    ports = (
        (*(("buy", key) for key in seed.origin_keys), ("sell", seed.sale_key))
        if two_origins
        else (("buy", seed.origin_key), ("sell", seed.sale_key))
    )
    result = {
        "kind": "history_route",
        "version": 2 if two_origins else 1,
        "status": "unavailable",
        "reasons": [],
        "seed": seed.packet(),
        "at": at,
        "source_context": deepcopy(source_context),
        "source_dataset_id": source_dataset_id,
        "stops": [
            {
                "side": side,
                "system_address": key[0],
                "market_id": key[1],
                "port": None,
                "status": "unavailable",
                "reasons": [],
                "pad_fit": None,
            }
            for side, key in ports
        ],
        "lines": [
            {
                "commodity": key,
                "status": "unavailable",
                "reasons": [],
                "purchase_quote": None,
                "sale_quote": None,
                "purchase_rarity": None,
                "sale_rarity": None,
                "purchase_status": "unavailable",
                "sale_status": "unavailable",
                "purchase_reasons": [],
                "sale_reasons": [],
                "purchase_pad_fit": None,
                "sale_pad_fit": None,
            }
            for key in seed.commodity_keys
        ],
        "coverage": {"scope": "exact_history_ports", "complete": False, "quote_count": 0, "rarity_usage": {}},
    }
    if two_origins:
        for index, stop in enumerate(result["stops"]):
            stop["index"] = index
        for index, (line, purchase) in enumerate(zip(result["lines"], seed.purchases, strict=True)):
            line["purchase_stop_index"] = index
            line["origin_key"] = list(purchase.origin_key)
    return result


def unavailable_history_draft(
    seed: rare_circuits.HistoryRouteSeed | rare_circuits.HistoryTwoOriginRouteSeed,
    *,
    reasons,
    source_kind: str,
    source_dataset_id: str | None = None,
    source_context: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Retain every seed member on refusal without reading or choosing a ship."""
    context = deepcopy(dict(source_context)) if source_context is not None else {"source_kind": source_kind}
    context["source_kind"] = source_kind
    result = _history_draft_packet(seed, source_context=context, source_dataset_id=source_dataset_id)
    result["reasons"] = list(dict.fromkeys(reasons))
    for stop in result["stops"]:
        stop["reasons"] = result["reasons"].copy()
    for line in result["lines"]:
        line["reasons"] = result["reasons"].copy()
        line["purchase_reasons"] = result["reasons"].copy()
        line["sale_reasons"] = result["reasons"].copy()
    return result


def _history_port(conn, key, now, context, selection, stop):
    row = conn.execute(
        "SELECT m.market_id,s.system_address,COALESCE(s.star_system,m.system_name) AS star_system,"
        " COALESCE(s.station_name,m.station_name) AS station_name,s.max_pad,"
        "s.is_carrier AS station_carrier,m.is_carrier AS market_carrier,y.x,y.y,y.z,"
        "s.dist_from_star_ls,s.status,s.status_at,s.last_seen_at,s.last_source,"
        "y.last_seen_at AS coordinates_at"
        " FROM markets m LEFT JOIN stations s ON s.market_id=m.market_id"
        " LEFT JOIN systems y ON y.system_address=s.system_address WHERE m.market_id=?",
        (key[1],),
    ).fetchone()
    if row is None or row["system_address"] is None:
        stop["reasons"] = ["history_port_unknown"]
        return None
    if row["system_address"] != key[0]:
        stop.update(status="refused", reasons=["history_port_identity_changed"])
        return None
    received = dict(row)
    port = _port(received, now)
    stop.update(port=asdict(port), pad_fit=_pad(context.required_pad, port.max_pad), status="conditional")
    reasons = stop["reasons"]
    if received["station_carrier"] != 0 or received["market_carrier"] not in (None, 0):
        reasons.append(
            "origin_carrier_or_access_unknown" if stop["side"] == "buy" else "sale_carrier_or_access_unknown"
        )
    if port.closed or key[1] in selection.excluded(key[0]):
        reasons.append("origin_market_unavailable" if stop["side"] == "buy" else "sale_market_unavailable")
    if stop["pad_fit"] is False:
        reasons.append("pad_incompatible")
    if reasons:
        stop["status"] = "refused"
    else:
        if stop["pad_fit"] is None:
            reasons.append("pad_fit_unknown")
        if port.closed is None:
            reasons.append("port_status_unknown")
        if reasons:
            stop["status"] = "partial"
    return received


def _history_quote_packet(row, side, now):
    if row is None:
        return None
    return asdict(
        rare_circuits.Quote(
            row["commodity"],
            _integer(row["buy_price" if side == "buy" else "sell_price"]),
            _integer(row["supply" if side == "buy" else "demand"]),
            _at(row["observed_at"], now),
            row["obs_id"],
            row["source"],
        )
    )


def _history_rarity_packet(proof):
    return asdict(
        rare_circuits.RarityEvidence(
            proof.observed_at,
            tuple(proof.snapshot_ids),
            tuple(proof.sha256s),
            proof.status,
            proof.value,
            proof.relation,
        )
    )


def _history_line_side(line, *, side, stop, row, proof, identity, now, quote_reasons, demand_limits_sale):
    prefix = "purchase" if side == "buy" else "sale"
    reasons = [*stop["reasons"], *quote_reasons]
    status = stop["status"]
    line[f"{prefix}_pad_fit"] = stop["pad_fit"]
    line[f"{prefix}_quote"] = _history_quote_packet(row, side, now)
    if proof is not None:
        line[f"{prefix}_rarity"] = _history_rarity_packet(proof)
    if row is None:
        reasons.append("origin_quote_unknown" if side == "buy" else "sale_quote_unknown")
        if status != "refused":
            status = "unavailable"
    else:
        quote = line[f"{prefix}_quote"]
        if quote["observed_at"] is None:
            reasons.append("origin_quote_date_unknown" if side == "buy" else "sale_quote_date_unknown")
            if status != "refused":
                status = "unavailable"
        if identity is None:
            reasons.append("rarity_refused")
            status = "refused"
        if quote["price"] is None:
            reasons.append("origin_price_unknown" if side == "buy" else "destination_price_unknown")
            if status == "conditional":
                status = "partial"
        if quote["quantity"] is None:
            reasons.append("stock_unknown" if side == "buy" else "demand_unknown")
            if status == "conditional":
                status = "partial"
        elif quote["quantity"] == 0 and (side == "buy" or demand_limits_sale):
            reasons.append("stock_zero" if side == "buy" else "demand_zero")
            if status not in ("refused", "unavailable"):
                status = "unavailable"
    line[f"{prefix}_status"] = status
    line[f"{prefix}_reasons"] = list(dict.fromkeys(reasons))


def load_history_draft(
    conn: sqlite3.Connection,
    rules: GameRules,
    *,
    now: datetime,
    seed: rare_circuits.HistoryRouteSeed | rare_circuits.HistoryTwoOriginRouteSeed,
    selected: Mapping[str, Any] | None = None,
    selection: market_selection.Snapshot | None = None,
    planning_context: rare_circuits.PlanningContext | None = None,
    source_dataset_id: str | None = None,
    checkpoint: Callable[[], None] | None = None,
    strict_sql_errors: bool = False,
    dependency_recorder: Any = None,
) -> dict[str, Any]:
    """Read only the seed's exact ports and member keys under the caller's snapshot.

    Every retained key has a result, including missing or refused observations.
    This intentionally has no allocation, profit, merit, route or time model.
    """
    selected = selected if selected is not None else {}
    if planning_context is None:
        if selected.get("status") != "received" or not selected.get("loadout_ref"):
            if dependency_recorder is not None:
                dependency_recorder.incomplete()
            return unavailable_history_draft(seed, reasons=("selected_equipment_unavailable",), source_kind="session")
        context = _session_planning_context(selected)
    else:
        context = planning_context
    result = _history_draft_packet(
        seed, source_context=asdict(context), source_dataset_id=source_dataset_id, at=rare_identity.timestamp(now)
    )
    role = context.source_kind == "role"
    if role and context.future_budget is None:
        if dependency_recorder is not None:
            dependency_recorder.incomplete()
        return unavailable_history_draft(
            seed,
            reasons=("selected_equipment_unavailable",),
            source_kind="role",
            source_context=asdict(context),
            source_dataset_id=source_dataset_id,
        )
    key = selected.get("selection_key")
    expected_dataset = (
        source_dataset_id if role else key[0] if isinstance(key, tuple | list) and len(key) == 4 else None
    )
    if not role and expected_dataset is None:
        if dependency_recorder is not None:
            dependency_recorder.incomplete()
        return unavailable_history_draft(
            seed,
            reasons=("selected_dataset_changed",),
            source_kind=context.source_kind,
            source_context=asdict(context),
            source_dataset_id=source_dataset_id,
        )
    if checkpoint is not None:
        checkpoint()
    try:
        conn.execute("SAVEPOINT rare_history_draft_read")
    except BaseException:
        if dependency_recorder is not None:
            dependency_recorder.incomplete()
        raise
    try:
        collection = (
            conn.execute("SELECT value FROM meta WHERE key='fleet:dataset_id'").fetchone()
            if expected_dataset is not None
            else None
        )
        if expected_dataset is not None and (collection is None or collection[0] != expected_dataset):
            if dependency_recorder is not None:
                dependency_recorder.incomplete()
            return unavailable_history_draft(
                seed,
                reasons=("selected_dataset_changed",),
                source_kind=context.source_kind,
                source_context=asdict(context),
                source_dataset_id=source_dataset_id,
            )
        selection = selection if selection is not None else market_selection.load(conn)
        two_origins = isinstance(seed, rare_circuits.HistoryTwoOriginRouteSeed)
        port_keys = (*seed.origin_keys, seed.sale_key) if two_origins else (seed.origin_key, seed.sale_key)
        if dependency_recorder is not None:
            for address, market in port_keys:
                dependency_recorder.system(address)
                dependency_recorder.market(market)
        metadata = [
            _history_port(conn, port_key, now, context, selection, stop)
            for port_key, stop in zip(port_keys, result["stops"], strict=True)
        ]
        if checkpoint is not None:
            checkpoint()
        quotes, quote_issues = {}, {}
        for index, (port_key, meta) in enumerate(zip(port_keys, metadata, strict=True)):
            keys = (seed.purchases[index].commodity,) if two_origins and index < 2 else seed.commodity_keys
            for commodity in keys:
                issues = []
                row = _quote(conn, port_key[1], commodity, issues) if meta is not None else None
                quotes[(index, commodity)] = row
                quote_issues[(index, commodity)] = issues
            if checkpoint is not None:
                checkpoint()
        rows = [row for row in quotes.values() if row is not None]
        reader = MarketRarityReader(repo.MarketSnapshotSource(conn), rarity_items)
        identity_limits = []
        exact = [(port_keys[index][1], symbol) for index, symbol in quotes if metadata[index] is not None]
        symbols = tuple(dict.fromkeys(symbol for _, symbol in exact))
        resolved = _identity_facts(
            conn,
            symbols,
            result["at"],
            exact,
            reader,
            budget=RarityBudget(),
            reasons=identity_limits,
            checkpoint=checkpoint,
            strict_sql_errors=strict_sql_errors,
        )
        evidence = rare_identity.collect(resolved)
        current = {(fact.market_id, fact.commodity): fact.rarity for fact in resolved if fact.sold_at == result["at"]}
        limited = rare_identity.incomplete(resolved)
        result["coverage"].update(
            quote_count=len(rows),
            rarity_usage=asdict(reader.usage),
            complete=not limited
            and not identity_limits
            and not any("commodity_encoding_invalid" in issues for issues in quote_issues.values()),
        )
        if checkpoint is not None:
            checkpoint()
        for line in result["lines"]:
            if checkpoint is not None:
                checkpoint()
            commodity = line["commodity"]
            purchase_index = line["purchase_stop_index"] if two_origins else 0
            identity = rare_identity.resolve(commodity, evidence, preferred_market=port_keys[purchase_index][1])
            line["commodity_identity"] = asdict(identity) if identity is not None else None
            for side, index in (("buy", purchase_index), ("sell", len(port_keys) - 1)):
                stop = result["stops"][index]
                row = quotes[(index, commodity)]
                proof = current.get((row["market_id"], commodity)) if row is not None else None
                _history_line_side(
                    line,
                    side=side,
                    stop=stop,
                    row=row,
                    proof=proof,
                    identity=identity,
                    now=now,
                    quote_reasons=quote_issues[(index, commodity)],
                    demand_limits_sale=rules.state_prices.demand_limits_sale,
                )
            statuses = (line["purchase_status"], line["sale_status"])
            line["status"] = next(
                (status for status in ("refused", "unavailable", "partial") if status in statuses), "conditional"
            )
            line["reasons"] = list(dict.fromkeys((*line["purchase_reasons"], *line["sale_reasons"])))
            if identity is not None and identity.conflicting_report:
                line["reasons"].append("rarity_sources_disagree")
                if line["status"] == "conditional":
                    line["status"] = "partial"
        statuses = {line["status"] for line in result["lines"]}
        result["status"] = next(iter(statuses)) if len(statuses) == 1 else "partial"
        result["reasons"] = list(dict.fromkeys(reason for line in result["lines"] for reason in line["reasons"]))
        if checkpoint is not None:
            checkpoint()
        if dependency_recorder is not None:
            # Once each good is identified, only the exact price ports depend
            # on EDDN. A new local capture already invalidates the native evidence.
            if (
                any(meta is None for meta in metadata)
                or any(line["commodity_identity"] is None for line in result["lines"])
                or any(quote_issues.values())
                or any("unavailable" in (line["purchase_status"], line["sale_status"]) for line in result["lines"])
            ):
                dependency_recorder.incomplete()
            else:
                dependency_recorder.complete()
        return result
    except sqlite3.Error:
        if dependency_recorder is not None:
            dependency_recorder.incomplete()
        if strict_sql_errors:
            raise
        if checkpoint is not None:
            checkpoint()
        return unavailable_history_draft(
            seed,
            reasons=("local_market_read_unavailable",),
            source_kind=context.source_kind,
            source_context=asdict(context),
            source_dataset_id=source_dataset_id,
        )
    finally:
        try:
            conn.execute("RELEASE SAVEPOINT rare_history_draft_read")
        except BaseException:
            if dependency_recorder is not None:
                dependency_recorder.incomplete()
            raise
