# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Adaptateur Ardent : acheteurs de voisinage, ordres d'un système, fiche système. Routes publiques anonymes.

Chaque ligne Ardent devient une observation de marché datée (`updatedAt`), une station avec son pad
maximal et son type (dont `StrongholdCarrier`), et un système avec ses coordonnées.
"""

from __future__ import annotations

import sqlite3
import urllib.parse
from collections import defaultdict
from collections.abc import Iterable
from contextlib import AbstractContextManager
from typing import Any

from emerit.catalog import classify_station, commodity_symbol, pad_from_size
from emerit.config import Settings
from emerit.net import HttpClient, HttpError
from emerit.powerplay import iso_utc, parse_timestamp
from emerit.records import MarketItem, StationSighting
from emerit.storage import db, repo

BASE = "https://api.ardent-insight.com/v2"
SOURCE = "ardent"

# Marchandises interrogées par défaut par `emerit markets` : les plus rentables au laser, plus quelques cœurs.
DEFAULT_MARKET_COMMODITIES: tuple[str, ...] = (
    "platinum",
    "painite",
    "osmium",
    "palladium",
    "gold",
    "silver",
    "praseodymium",
    "samarium",
    "bromellite",
    "lowtemperaturediamond",
    "tritium",
    "bertrandite",
    "indite",
    "gallite",
    # minage par cœur et sous-surface
    "opal",
    "alexandrite",
    "grandidierite",
    "monazite",
    "musgravite",
    "serendibite",
    "benitoite",
    "rhodplumsite",
)
# Marchandises propres au minage planétaire (Rhino), demandées quand la méthode `planetary` est évaluée.
PLANETARY_MARKET_COMMODITIES: tuple[str, ...] = (
    "bastnasite",
    "deuterium",
    "helium3",
    "helium",
    "iridium",
    "ruby",
    "sapphire",
    "thortveitite",
    "periclasedunite",
    "quartzpyroxenite",
    "magnesite",
    "olivine",
    "diamond",
    "tantalum",
    "thorium",
    "uranium",
    "titanium",
    "lithium",
    "copper",
)


def market_commodities(methods: Iterable[str]) -> tuple[str, ...]:
    """Marchandises à interroger selon les méthodes de minage évaluées."""
    names = list(DEFAULT_MARKET_COMMODITIES)
    if "planetary" in set(methods):
        names.extend(c for c in PLANETARY_MARKET_COMMODITIES if c not in names)
    return tuple(names)


def _q(text: str) -> str:
    return urllib.parse.quote(text, safe="")


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _float(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def system_lookup(client: HttpClient, name: str) -> dict[str, Any] | None:
    """Fiche système Ardent (adresse et coordonnées) ; None si inconnue."""
    try:
        data = client.get_json(f"{BASE}/system/name/{_q(name)}")
    except HttpError as exc:
        if exc.status == 404:
            return None
        raise
    return data if isinstance(data, dict) and _int(data.get("systemAddress")) is not None else None


def nearby_imports(
    client: HttpClient,
    reference: str,
    commodity: str,
    *,
    max_distance: float,
    max_days: float,
    min_volume: int,
) -> list[dict[str, Any]]:
    url = (
        f"{BASE}/system/name/{_q(reference)}/commodity/name/{_q(commodity)}/nearby/imports"
        f"?maxDistance={int(max_distance)}&fleetCarriers=false&maxDaysAgo={max(1, int(max_days))}"
        f"&minVolume={max(1, int(min_volume))}"
    )
    data = client.get_json(url)
    return [row for row in data if isinstance(row, dict)] if isinstance(data, list) else []


def system_imports(client: HttpClient, name: str, *, max_days: float) -> list[dict[str, Any]]:
    url = f"{BASE}/system/name/{_q(name)}/commodities/imports?fleetCarriers=false&maxDaysAgo={max(1, int(max_days))}"
    try:
        data = client.get_json(url)
    except HttpError as exc:
        if exc.status == 404:
            return []
        raise
    return [row for row in data if isinstance(row, dict)] if isinstance(data, list) else []


def _station_from_row(row: dict[str, Any], seen_at: str, settings: Settings) -> StationSighting | None:
    market_id = _int(row.get("marketId"))
    name = row.get("stationName")
    if market_id is None or not isinstance(name, str) or not name:
        return None
    station_type = row.get("stationType") if isinstance(row.get("stationType"), str) else None
    is_carrier, is_stronghold = classify_station(station_type, name, settings.stronghold_carrier_names, market_id)
    if station_type == "StrongholdCarrier":
        is_stronghold = True
    address = _int(row.get("systemAddress"))
    system_name = row.get("systemName") if isinstance(row.get("systemName"), str) else None
    return StationSighting(
        market_id=market_id,
        system_address=address,
        star_system=system_name,
        station_name=name,
        station_type=station_type,
        landing_pads=None,
        dist_from_star_ls=_float(row.get("distanceToArrival")),
        station_economy=None,
        services=None,
        is_carrier=is_carrier,
        is_stronghold_carrier=is_stronghold,
        seen_at=seen_at,
        source=SOURCE,
        max_pad=pad_from_size(row.get("maxLandingPadSize")),
    )


def _store_locations(
    conn: sqlite3.Connection,
    systems: dict[int, tuple[str | None, float | None, float | None, float | None, str]],
    stations: dict[int, StationSighting],
) -> None:
    from emerit.markets import range_locations

    with repo.market_write(conn):
        previous = range_locations(conn, systems, stations)
        for address, values in systems.items():
            repo.upsert_system(conn, address, *values)
        for market_id, station in stations.items():
            repo.upsert_station(conn, station)
            repo.upsert_market(
                conn, market_id, station.star_system, station.station_name, station.is_carrier, station.seen_at, SOURCE
            )
        if previous != range_locations(conn, systems, stations):
            repo.mark_range_prices_changed(conn, located=True)


def rows_to_ops(
    rows: Iterable[dict[str, Any]], settings: Settings, watch: frozenset[str] | None = None
) -> list[repo.Op]:
    """Convertit des lignes d'ordres Ardent en opérations : systèmes, stations, marchés, observations."""
    groups: dict[tuple[int, str], list[MarketItem]] = defaultdict(list)
    stations: dict[int, StationSighting] = {}
    systems: dict[int, tuple[str | None, float | None, float | None, float | None, str]] = {}
    for row in rows:
        updated = row.get("updatedAt")
        market_id = _int(row.get("marketId"))
        commodity = row.get("commodityName")
        if not isinstance(updated, str) or market_id is None or not isinstance(commodity, str):
            continue
        try:
            observed_at = iso_utc(parse_timestamp(updated))
        except ValueError:
            continue
        groups[(market_id, observed_at)].append(
            MarketItem(
                commodity=commodity_symbol(commodity),
                sell_price=_int(row.get("sellPrice")),
                buy_price=_int(row.get("buyPrice")),
                demand=_int(row.get("demand")),
                supply=_int(row.get("stock")),
                demand_bracket=_int(row.get("demandBracket")),
                supply_bracket=_int(row.get("stockBracket")),
                mean_price=_int(row.get("meanPrice")),
            )
        )
        station = _station_from_row(row, observed_at, settings)
        if station is not None:
            previous = stations.get(market_id)
            if previous is not None:
                newest = station if station.seen_at > previous.seen_at else previous
                newest.is_carrier = station.is_carrier or previous.is_carrier
                newest.is_stronghold_carrier = station.is_stronghold_carrier or previous.is_stronghold_carrier
                station = newest
            stations[market_id] = station
        address = _int(row.get("systemAddress"))
        if address is not None:
            previous_system = systems.get(address)
            seen = observed_at if previous_system is None else max(previous_system[4], observed_at)
            systems[address] = (
                row.get("systemName") if isinstance(row.get("systemName"), str) else None,
                _float(row.get("systemX")),
                _float(row.get("systemY")),
                _float(row.get("systemZ")),
                seen,
            )
    ops: list[repo.Op] = [(_store_locations, (systems, stations))] if systems or stations else []
    for (market_id, observed_at), items in sorted(groups.items(), key=lambda entry: entry[0][1]):
        station = stations.get(market_id)
        fixed = station is not None and not station.is_carrier and not station.is_stronghold_carrier
        write = repo.record_public_market_observations if fixed else repo.record_market_observations
        ops.append((write, (market_id, observed_at, None, SOURCE, items, watch)))
    return ops


def _apply(conn: sqlite3.Connection, ops: list[repo.Op], write_lock: AbstractContextManager | None = None) -> None:
    with db.write_transaction(conn, write_lock):
        repo.apply_owned_batch(conn, ops)


def refresh_markets(
    conn: sqlite3.Connection,
    client: HttpClient,
    settings: Settings,
    commodities: Iterable[str],
    *,
    reference: str,
    radius: float,
    max_days: float,
    min_volume: int,
    write_lock: AbstractContextManager | None = None,
) -> dict[str, int]:
    """Récupère les acheteurs de voisinage pour chaque marchandise et les enregistre. Renvoie {marchandise: lignes}."""
    counts: dict[str, int] = {}
    for commodity in commodities:
        rows = nearby_imports(
            client, reference, commodity, max_distance=radius, max_days=max_days, min_volume=min_volume
        )
        _apply(conn, rows_to_ops(rows, settings), write_lock)
        counts[commodity] = len(rows)
    return counts


def refresh_system_markets(
    conn: sqlite3.Connection, client: HttpClient, settings: Settings, name: str, *, max_days: float
) -> int:
    rows = system_imports(client, name, max_days=max_days)
    _apply(conn, rows_to_ops(rows, settings, settings.commodity_watchlist))
    return len(rows)


def resolve_system(
    conn: sqlite3.Connection,
    client: HttpClient,
    name: str,
    *,
    write_lock: AbstractContextManager | None = None,
) -> int | None:
    """Adresse d'un système par son nom : d'abord la base locale, sinon Ardent (et mémorisation)."""
    row = repo.system_by_name(conn, name)
    if row is not None:
        return int(row["system_address"])
    data = system_lookup(client, name)
    if data is None:
        return None
    address = int(data["systemAddress"])
    seen_at = (
        iso_utc(parse_timestamp(data["updatedAt"]))
        if isinstance(data.get("updatedAt"), str)
        else "1970-01-01T00:00:00Z"
    )
    location = (
        data.get("systemName") or name,
        _float(data.get("systemX")),
        _float(data.get("systemY")),
        _float(data.get("systemZ")),
        seen_at,
    )
    _apply(conn, [(_store_locations, ({address: location}, {}))], write_lock)
    return address
