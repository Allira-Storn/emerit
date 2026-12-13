# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Adaptateur Spansh : routes documentées `/api/system/{id64}` (état Powerplay daté, stations) et
`/api/dump/{id64}` (corps, anneaux, hotspots, stations avec marchés). La recherche non documentée n'est pas utilisée."""

from __future__ import annotations

import gzip
import json
import logging
import math
import sqlite3
from collections.abc import Callable, Iterable, Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from emerit import ground, ring_hotspots
from emerit.bgs import active_states_observed, game_word, roster_names
from emerit.catalog import (
    commodity_symbol,
    commodity_symbol_from_display,
    is_fleet_carrier_name,
    is_squadron_carrier_market,
    is_stronghold_carrier_name,
    max_pad_from_counts,
)
from emerit.config import Settings
from emerit.i18n import N_, tr
from emerit.net import HttpClient, HttpError
from emerit.powerplay import canonical_power, cycle_id, iso_utc, now_iso, parse_timestamp
from emerit.records import MarketItem, PPObservation, StationSighting
from emerit.rules import normalize_body_class
from emerit.storage import collection_pass, db, repo

BASE = "https://spansh.co.uk/api"
SOURCE = "spansh"
# Dump galactique quotidien des systèmes peuplés (JSON, un système par ligne, gzip), 4,4 Go le 15 septembre 2026.
GALAXY_DUMP_URL = "https://downloads.spansh.co.uk/galaxy_populated.json.gz"
GALAXY_DUMP_NAME = "galaxy_populated.json.gz"  # nom du dump téléchargé dans le dossier de données
# Rayon d'import par défaut autour du système de référence : la Bulle Powerplay entière (les 2 664 systèmes
# contrôlés connus le 15 septembre 2026 tiennent dans 560 AL autour d'un siège de puissance, 99 % dans 360 AL).
DEFAULT_IMPORT_RADIUS_LY = 700.0
# Un système enrichi (fiche ou dump) depuis moins de ce nombre de jours n'est pas redemandé à Spansh.
ENRICH_VALID_DAYS = 30
RETIRED_RETRY = N_("Spansh n’a pas renvoyé la fiche. Les conditions de collecte ont changé avant le nouvel essai.")
log = logging.getLogger(__name__)
CARRIER_TYPES = frozenset({"Drake-Class Carrier"})


def ring_body_id(id64: Any, address: int | None) -> int | None:
    """Decode a ring body number from the upper nine bits of its Spansh ID64. Return None for a missing identifier
    or one belonging to another system.
    """
    if not isinstance(id64, int) or isinstance(id64, bool) or id64 <= 0:
        return None
    system = id64 & ((1 << 55) - 1)
    if address is not None and system != int(address):
        return None
    return id64 >> 55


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


def _iso(value: Any, fallback: str) -> str:
    if isinstance(value, str):
        try:
            return iso_utc(parse_timestamp(value))
        except ValueError:
            return fallback
    return fallback


def fetch_system(client: HttpClient, id64: int, *, before_send: Callable[[], None] | None = None) -> dict[str, Any]:
    url = f"{BASE}/system/{int(id64)}"
    data = client.get_json(url) if before_send is None else client.get_json(url, before_send=before_send)
    record = data.get("record") if isinstance(data, dict) else None
    return record if isinstance(record, dict) else {}


def fetch_dump(client: HttpClient, id64: int, *, before_send: Callable[[], None] | None = None) -> dict[str, Any]:
    url = f"{BASE}/dump/{int(id64)}"
    data = client.get_json(url) if before_send is None else client.get_json(url, before_send=before_send)
    if data == {} or data == []:
        return {}
    if not isinstance(data, dict) or "system" not in data:
        raise ValueError("Unexpected Spansh dump response")
    system = data["system"]
    if system is None or system == {}:
        return {}
    if not isinstance(system, dict) or _int(system.get("id64")) != id64:
        raise ValueError("Unexpected Spansh dump address")
    return system


def recent_dump_attempts(conn: sqlite3.Connection, since: str, *, excluded_requests=()) -> set[int]:
    """Rotate background market lookups even when the service has no dump for an address."""
    sql = (
        "SELECT DISTINCT path FROM source_requests WHERE method='GET' AND host='spansh.co.uk'"
        " AND path GLOB '/api/dump/[0-9]*' AND requested_at>=?"
    )
    if excluded_requests:
        placeholders = ",".join("?" for _ in excluded_requests)
        sql += f" AND request_id NOT IN ({placeholders})"
    return {
        int(suffix)
        for (path,) in conn.execute(sql, (since, *excluded_requests))
        if (suffix := path.removeprefix("/api/dump/")).isascii() and suffix.isdecimal() and len(suffix) <= 19
    }


def _pp_observation(
    address: int,
    name: str | None,
    *,
    observed_at: str,
    event: str,
    controlling_power: Any,
    state: Any,
    powers: Any,
    control: Any,
    reinforcement: Any,
    undermining: Any,
    conflict: Any,
) -> PPObservation | None:
    if not isinstance(state, str) and not isinstance(controlling_power, str):
        return None
    moment = parse_timestamp(observed_at)
    conflict_norm = None
    if isinstance(conflict, list):
        conflict_norm = [
            {
                "Power": canonical_power(entry.get("power") or entry.get("Power")),
                "ConflictProgress": _float(entry.get("progress", entry.get("ConflictProgress"))),
            }
            for entry in conflict
            if isinstance(entry, dict)
        ]
    return PPObservation(
        system_address=address,
        star_system=name,
        observed_at=iso_utc(moment),
        gateway_at=None,
        source=SOURCE,
        event=event,
        controlling_power=canonical_power(controlling_power) if isinstance(controlling_power, str) else None,
        powerplay_state=state if isinstance(state, str) else None,
        powers=[p for p in (canonical_power(x) for x in (powers or []) if isinstance(x, str)) if p],
        control_progress=_float(control),
        reinforcement=_int(reinforcement),
        undermining=_int(undermining),
        conflict_progress=conflict_norm,
        cycle_id=cycle_id(moment),
    )


def _station(
    entry: dict[str, Any],
    *,
    address: int,
    system_name: str | None,
    seen_at: str,
    settings: Settings,
    body_name: str | None = None,
) -> StationSighting | None:
    market_id = _int(entry.get("market_id") or entry.get("marketId") or entry.get("id"))
    name = entry.get("name")
    if market_id is None or not isinstance(name, str) or not name:
        return None
    station_type = entry.get("type") if isinstance(entry.get("type"), str) else None
    pads_raw = entry.get("landingPads") if isinstance(entry.get("landingPads"), dict) else None
    counts = {
        "Small": _int(entry.get("small_pads")) if pads_raw is None else _int(pads_raw.get("small")),
        "Medium": _int(entry.get("medium_pads")) if pads_raw is None else _int(pads_raw.get("medium")),
        "Large": _int(entry.get("large_pads")) if pads_raw is None else _int(pads_raw.get("large")),
    }
    pads = {key: value for key, value in counts.items() if value is not None} or None
    is_carrier = (
        station_type in CARRIER_TYPES or is_fleet_carrier_name(name) or is_squadron_carrier_market(market_id, name)
    )
    is_stronghold = not is_carrier and (
        station_type == "StrongholdCarrier" or is_stronghold_carrier_name(name, settings.stronghold_carrier_names)
    )
    services = entry.get("services")
    economy = entry.get("primary_economy") or entry.get("primaryEconomy")
    # la faction qui tient la station (le nom seul, pour une station ; un objet pour le système)
    owner = entry.get("controllingFaction") or entry.get("controlling_minor_faction")
    return StationSighting(
        market_id=market_id,
        system_address=address,
        star_system=system_name,
        station_name=name,
        station_type=station_type,
        landing_pads=pads,
        dist_from_star_ls=_float(entry.get("distance_to_arrival") or entry.get("distanceToArrival")),
        station_economy=economy if isinstance(economy, str) else None,
        services=[str(s) for s in services] if isinstance(services, list) else None,
        is_carrier=is_carrier,
        is_stronghold_carrier=is_stronghold,
        seen_at=_iso(entry.get("updateTime") or entry.get("updated_at"), seen_at),
        source=SOURCE,
        max_pad=max_pad_from_counts(pads),
        body_name=body_name,
        controlling_faction=owner if isinstance(owner, str) and owner and not is_carrier else None,
    )


def system_record_ops(record: dict[str, Any], settings: Settings) -> list[repo.Op]:
    """Opérations dérivées d'une fiche `/api/system/{id64}` : coordonnées, état Powerplay daté, stations."""
    address = _int(record.get("id64"))
    name = record.get("name") if isinstance(record.get("name"), str) else None
    updated = record.get("updated_at")
    if address is None or not isinstance(updated, str):
        return []
    try:
        seen_at = iso_utc(parse_timestamp(updated))
    except ValueError:
        return []
    ops: list[repo.Op] = [
        (
            repo.upsert_system,
            (
                address,
                name,
                _float(record.get("x")),
                _float(record.get("y")),
                _float(record.get("z")),
                seen_at,
                _int(record.get("population")),
            ),
        )
    ]
    observation = _pp_observation(
        address,
        name,
        observed_at=updated,
        event="spansh_system",
        controlling_power=record.get("controlling_power"),
        state=record.get("power_state"),
        powers=record.get("power"),
        control=record.get("power_state_control_progress"),
        reinforcement=record.get("power_state_reinforcement"),
        undermining=record.get("power_state_undermining"),
        conflict=record.get("power_conflict_progress"),
    )
    if observation is not None:
        ops.append((repo.record_pp_observation, (observation, settings.pp_sample_interval_minutes)))
    for entry in record.get("stations") or []:
        if not isinstance(entry, dict):
            continue
        station = _station(entry, address=address, system_name=name, seen_at=seen_at, settings=settings)
        if station is not None and not station.is_carrier:
            ops.append((repo.upsert_station, (station,)))
    return ops


def _market_ops(entry: dict[str, Any], station: StationSighting, settings: Settings) -> list[repo.Op]:
    market = entry.get("market")
    if not isinstance(market, dict):
        return []
    commodities = market.get("commodities")
    if not isinstance(commodities, list) or not commodities:
        return []
    quote_at = _iso(market.get("updateTime"), "")
    items = [
        MarketItem(
            commodity=commodity_symbol(str(c.get("symbol") or c.get("name"))),
            sell_price=_int(c.get("sellPrice")),
            buy_price=_int(c.get("buyPrice")),
            demand=_int(c.get("demand")),
            supply=_int(c.get("supply")),
        )
        for c in commodities
        if isinstance(c, dict) and isinstance(c.get("symbol") or c.get("name"), str)
    ]
    write = (
        repo.record_public_market_observations
        if not station.is_carrier and not station.is_stronghold_carrier
        else repo.record_market_observations
    )
    return [
        (
            repo.upsert_market,
            (
                station.market_id,
                station.star_system,
                station.station_name,
                station.is_carrier,
                quote_at or station.seen_at,
                SOURCE,
            ),
        ),
        (write, (station.market_id, quote_at, None, SOURCE, items, settings.commodity_watchlist)),
    ]


PLANETARY_MINING_SIGNAL = "$PlanetaryMiningLocation_Name;"


def _latest_stamp(stamps: dict[str, Any], keys: tuple[str, ...], fallback: str) -> str:
    """Horodatage le plus récent parmi `timestamps[key]` du dump, sinon la date du système."""
    found = [_iso(stamps.get(key), "") for key in keys if isinstance(stamps.get(key), str)]
    found = [stamp for stamp in found if stamp]
    return max(found) if found else fallback


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _state_list(entries: Any) -> list[str]:
    if not isinstance(entries, list):
        return []
    return [s["state"] for s in entries if isinstance(s, dict) and isinstance(s.get("state"), str)]


def factions_list(system: dict[str, Any]) -> list[dict[str, Any]]:
    """Toutes les factions d'un dump avec leurs états : chacune fait les prix des stations qu'elle contrôle."""
    out: list[dict[str, Any]] = []
    members = system.get("factions")
    for entry in members if isinstance(members, list) else ():
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not entry["name"].strip():
            continue
        state = entry.get("state") if isinstance(entry.get("state"), str) else "None"
        active = _state_list(entry.get("activeStates"))
        out.append(
            {
                "name": entry["name"],
                "influence": _float(entry.get("influence")),
                "state": state,
                "active": active or ([state] if state and state != "None" else []),
                "active_observed": active_states_observed(entry.get("state"), entry.get("activeStates"), "state"),
                "pending": _state_list(entry.get("pendingStates")),
                "recovering": _state_list(entry.get("recoveringStates")),
                "allegiance": game_word(entry.get("allegiance")),
                "government": game_word(entry.get("government")),
            }
        )
    return out


def _faction_ops(system: dict[str, Any], address: int, seen_at: str) -> list[repo.Op]:
    """Faction contrôlante d'un dump (état BGS, états actifs et en attente, économie), détails du système, et
    l'état de chaque faction présente, qui fait les prix de ses propres stations."""
    factions = factions_list(system)
    ops: list[repo.Op] = []
    complete = roster_names(system, spansh=True) is not None
    if government := _text(system.get("government")):
        ops.append((repo.set_system_government, (address, government, seen_at)))
    if security := _text(system.get("security")):
        ops.append((repo.set_system_security, (address, security, seen_at)))
    ops.append(
        (
            repo.set_system_details,
            (
                address,
                None,
                _text(system.get("allegiance")),
                None,
                _text(system.get("secondaryEconomy")),
                _int(system.get("bodyCount")),
            ),
        )
    )
    faction = system.get("controllingFaction") if isinstance(system.get("controllingFaction"), dict) else None
    economy = system.get("primaryEconomy") if isinstance(system.get("primaryEconomy"), str) else None
    name = state = None
    states: list[str] = []
    pending: list[str] = []
    if faction is not None:
        name = faction.get("name") if isinstance(faction.get("name"), str) else None
        state = faction.get("state") if isinstance(faction.get("state"), str) else "None"
        states = _state_list(faction.get("activeStates"))
        if not states and state and state != "None":
            states = [state]
        pending = _state_list(faction.get("pendingStates"))
    owner = (name, state, states, economy, pending) if faction is not None or economy is not None else None
    if factions:
        ops.append(
            (repo.set_system_factions, (address, factions, seen_at, SOURCE, complete, owner if complete else None))
        )
    if owner is not None and not complete:
        ops.append((repo.set_system_faction, (address, name, state, states, economy, seen_at, pending, True)))
    return ops


def _station_entries(system: dict[str, Any]) -> list[tuple[dict[str, Any], str | None]]:
    """Stations d'un dump et leur corps : les orbitales au niveau du système, celles posées sur une planète sous
    leur corps (le corps suit la station, la fiche le montre : « base au sol sur 5 d a »)."""
    entries: list[tuple[dict[str, Any], str | None]] = [
        (s, None) for s in system.get("stations") or [] if isinstance(s, dict)
    ]
    for body in system.get("bodies") or []:
        if not isinstance(body, dict):
            continue
        body_label = body.get("name") if isinstance(body.get("name"), str) else None
        entries.extend((s, body_label) for s in body.get("stations") or [] if isinstance(s, dict))
    return entries


def dump_ops(system: dict[str, Any], settings: Settings, *, snapshot_at: str | None = None) -> list[repo.Op]:
    """Opérations dérivées d'un dump `/api/dump/{id64}` : état PP, anneaux, hotspots, stations, marchés."""
    address = _int(system.get("id64"))
    name = system.get("name") if isinstance(system.get("name"), str) else None
    if address is None:
        return []
    coords = system.get("coords") if isinstance(system.get("coords"), dict) else {}
    seen_at = _iso(system.get("date"), snapshot_at or now_iso())
    ops: list[repo.Op] = [
        (
            repo.upsert_system,
            (
                address,
                name,
                _float(coords.get("x")),
                _float(coords.get("y")),
                _float(coords.get("z")),
                seen_at,
                _int(system.get("population")),
            ),
        )
    ]
    stamps = system.get("timestamps") if isinstance(system.get("timestamps"), dict) else {}
    ops.extend(_faction_ops(system, address, _iso(stamps.get("factions"), seen_at)))
    if isinstance(system.get("date"), str):
        observation = _pp_observation(
            address,
            name,
            observed_at=_latest_stamp(stamps, ("powerState", "controllingPower", "powers"), system["date"]),
            event="spansh_dump",
            controlling_power=system.get("controllingPower"),
            state=system.get("powerState"),
            powers=system.get("powers"),
            control=system.get("powerStateControlProgress"),
            reinforcement=system.get("powerStateReinforcement"),
            undermining=system.get("powerStateUndermining"),
            conflict=system.get("powerConflictProgress"),
        )
        if observation is not None:
            ops.append((repo.record_pp_observation, (observation, settings.pp_sample_interval_minutes)))
    station_entries = _station_entries(system)
    for body in system.get("bodies") or []:
        if not isinstance(body, dict):
            continue
        body_id = _int(body.get("bodyId"))
        if body_id is None:
            continue
        body_seen = _iso(body.get("updateTime"), seen_at)
        sub_type = body.get("subType")
        landable = body.get("isLandable")
        # seuls les corps posables servent (minage planétaire) : les autres planètes n'ont pas de ligne
        if body.get("type") == "Planet" and isinstance(sub_type, str) and sub_type and landable is True:
            timestamps = body.get("timestamps")
            field_stamp = timestamps.get("volcanismType") if isinstance(timestamps, dict) else None
            description_at = _iso(body.get("updateTime"), "") or None
            geology_at = (_iso(field_stamp, "") or None) if field_stamp is not None else description_at
            ops.append(
                (
                    repo.upsert_body,
                    (
                        address,
                        name,
                        body_id,
                        body.get("name"),
                        sub_type,
                        normalize_body_class(sub_type),
                        landable if isinstance(landable, bool) else None,
                        _float(body.get("distanceToArrival")),
                        _float(body.get("gravity")),
                        body_seen,
                        SOURCE,
                        ground.volcanism_reading(body.get("volcanismType"), geology_at, scan=False),
                        bool(description_at),
                    ),
                )
            )
        body_signals = body.get("signals") if isinstance(body.get("signals"), dict) else None
        if body_signals is not None:
            inner = body_signals.get("signals") if isinstance(body_signals.get("signals"), dict) else {}
            locations = _int(inner.get(PLANETARY_MINING_SIGNAL))
            if locations is not None and 0 <= locations < 2**31:
                signal_stamp = _iso(body_signals.get("updateTime"), "")
                ops.append(
                    (
                        repo.upsert_body_mining_locations,
                        (
                            address,
                            name,
                            body_id,
                            body.get("name"),
                            locations,
                            signal_stamp or body_seen,
                            SOURCE,
                            bool(signal_stamp),
                        ),
                    )
                )
        rings = [r for r in body.get("rings") or [] if isinstance(r, dict)]
        if not rings:
            continue
        rings_norm = [
            {
                "name": ring.get("name"),
                "class": ring.get("type"),
                **({"body_id": rid} if (rid := ring_body_id(ring.get("id64"), address)) and rid != body_id else {}),
                "mass_mt": _float(ring.get("mass")),
                "inner_rad": _float(ring.get("innerRadius")),
                "outer_rad": _float(ring.get("outerRadius")),
            }
            for ring in rings
        ]
        ops.append(
            (
                repo.upsert_body_rings,
                (
                    address,
                    name,
                    body_id,
                    body.get("name"),
                    body.get("reserveLevel"),
                    rings_norm,
                    _float(body.get("distanceToArrival")),
                    body_seen,
                    SOURCE,
                ),
            )
        )
        # les hotspots de chaque anneau, sous le numéro de corps de l'anneau (son `id64`), comme un scan DSS ; ceux
        # d'un anneau sans identifiant se cumulent au corps, relevé que l'évaluation ne lit que comme une hypothèse
        # (`candidates._hotspot_ring`). Jusqu'au 5 octobre 2026, tous se cumulaient au corps : les hotspots des anneaux
        # A et B d'une planète s'y mêlaient, et un anneau sans relevé héritait de ceux de son voisin
        hotspots: dict[str, int] = {}
        hot_seen = ""
        per_ring = 0
        for ring in rings:
            signals = ring.get("signals")
            if not isinstance(signals, dict):
                continue
            inner = signals.get("signals")
            found: dict[str, int] = {}
            if isinstance(inner, dict):
                for key, count in inner.items():
                    if isinstance(key, str) and key.strip() and (_int(count) or 0) > 0:
                        symbol = commodity_symbol_from_display(key)
                        found[symbol] = found.get(symbol, 0) + int(count)
            seen = _iso(signals.get("updateTime"), "")
            ring_id = ring_body_id(ring.get("id64"), address)
            if ring_hotspots.exact_identity(address, ring_id, ring.get("name")) and ring_id != body_id and found:
                ops.append(
                    (
                        repo.upsert_ring_signals,
                        (address, name, ring_id, ring.get("name"), found, seen or body_seen, SOURCE),
                    )
                )
                per_ring += 1
                continue
            for symbol, count in found.items():
                hotspots[symbol] = hotspots.get(symbol, 0) + count
            hot_seen = max(hot_seen, seen)
        if hotspots:
            ops.append(
                (
                    repo.upsert_ring_signals,
                    (address, name, body_id, body.get("name"), hotspots, hot_seen or body_seen, SOURCE),
                )
            )
        elif per_ring and per_ring == len(rings):
            # tous ses anneaux relevés un par un : un cumul au corps d'un import précédent ne dit plus rien
            ops.append((repo.drop_body_ring_signals, (address, body_id, SOURCE)))
    seen_markets: set[int] = set()
    for entry, body_label in station_entries:
        station = _station(
            entry, address=address, system_name=name, seen_at=seen_at, settings=settings, body_name=body_label
        )
        if station is None or station.is_carrier or station.market_id in seen_markets:
            continue
        seen_markets.add(station.market_id)
        ops.append((repo.upsert_station, (station,)))
        status = entry.get("state")
        ops.append(
            (
                repo.set_station_status,
                (
                    station.market_id,
                    status if isinstance(status, str) else None,
                    _iso(entry.get("updateTime"), seen_at),
                ),
            )
        )
        state = entry.get("controllingFactionState")
        economy = entry.get("primaryEconomy")
        if isinstance(state, str) or isinstance(economy, str):
            ops.append(
                (
                    repo.set_station_faction,
                    (
                        station.market_id,
                        state if isinstance(state, str) else None,
                        economy if isinstance(economy, str) else None,
                        _iso(entry.get("updateTime"), seen_at),
                    ),
                )
            )
        ops.extend(_market_ops(entry, station, settings))
    return ops


def _apply(conn: sqlite3.Connection, ops: list[repo.Op], write_lock: AbstractContextManager | None = None) -> None:
    with db.write_transaction(conn, write_lock):
        repo.apply_owned_batch(conn, ops)


class _PowerplayTargetRetired(Exception):
    """The active system or its most recent observation changed before dispatch."""


def refresh_powerplay(
    conn: sqlite3.Connection,
    client: HttpClient,
    settings: Settings,
    addresses: Iterable[int],
    *,
    max_requests: int,
    write_lock: AbstractContextManager | None = None,
    request_if: Callable[[int], bool] | None = None,
) -> int:
    """Rafraîchit l'état Powerplay de systèmes par la route documentée ; renvoie le nombre de fiches appliquées."""
    done = 0
    if max_requests <= 0:
        return done
    requested = 0
    for address in addresses:
        checked = False

        def check(target=address):
            nonlocal checked
            if not request_if(target):
                if checked:
                    raise collection_pass.CollectionUnavailable(tr(RETIRED_RETRY))
                raise _PowerplayTargetRetired
            checked = True

        try:
            record = fetch_system(client, address, before_send=check) if request_if else fetch_system(client, address)
        except _PowerplayTargetRetired:
            continue
        ops = system_record_ops(record, settings)
        if ops:
            _apply(conn, ops, write_lock)
            done += 1
        requested += 1
        if requested >= max_requests:
            break
    return done


def enrich_system(
    conn: sqlite3.Connection,
    client: HttpClient,
    settings: Settings,
    address: int,
    *,
    before_send: Callable[[], None] | None = None,
    write_lock: AbstractContextManager | None = None,
) -> dict[str, int]:
    """Dump complet d'un système : anneaux, hotspots, stations et marchés. Renvoie des comptes par type."""
    try:
        system = (
            fetch_dump(client, address) if before_send is None else fetch_dump(client, address, before_send=before_send)
        )
    except HttpError as error:
        if error.status == 404:
            _apply(conn, [(repo.mark_empty_dump, (address, now_iso()))], write_lock)
        raise
    if not system:
        _apply(conn, [(repo.mark_empty_dump, (address, now_iso()))], write_lock)
        return {}
    ops = dump_ops(system, settings)
    if ops:
        ops.append((repo.mark_enriched, (address, now_iso())))
    _apply(conn, ops, write_lock)
    counts: dict[str, int] = {}
    for fn, _ in ops:
        counts[fn.__name__] = counts.get(fn.__name__, 0) + 1
    return counts


# --- dump galactique ----------------------------------------------------------------------------------------------


def iter_dump(path: Path) -> Iterator[dict[str, Any]]:
    """Systèmes d'un dump galactique Spansh (JSON, un système par ligne, gzip ou texte), lus en flux."""
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as handle:
        for line in handle:
            text = line.strip()
            if text.startswith("["):
                text = text[1:].strip()
            if text.endswith("]"):
                text = text[:-1].strip()
            if text.endswith(","):
                text = text[:-1].rstrip()
            if not text:
                continue
            try:
                system = json.loads(text)
            except ValueError:
                log.warning("ligne illisible dans %s, ignorée", path.name)
                continue
            if isinstance(system, dict):
                yield system


@dataclass
class ImportReport:
    seen: int = 0
    kept: int = 0
    skipped_far: int = 0
    skipped_invalid: int = 0
    ops: int = 0
    started_at: str = ""
    finished_at: str = ""


def import_dump(
    conn: sqlite3.Connection,
    settings: Settings,
    path: Path,
    *,
    reference: tuple[float, float, float],
    radius_ly: float = DEFAULT_IMPORT_RADIUS_LY,
    progress: Callable[[ImportReport], None] | None = None,
    batch: int = 200,
) -> ImportReport:
    """Importe les systèmes du dump à moins de `radius_ly` de `reference`, par lots ; idempotent, reprise possible.

    Chaque système passe par `dump_ops` (état Powerplay daté, population, stations, marchés, anneaux, hotspots,
    corps posables) puis est marqué enrichi. Les valeurs déjà connues ne sont jamais effacées.
    """
    report = ImportReport(started_at=now_iso())
    snapshot_at = min(iso_utc(datetime.fromtimestamp(path.stat().st_mtime, UTC)), report.started_at)
    pending = 0
    conn.execute("BEGIN IMMEDIATE")
    try:
        for system in iter_dump(path):
            report.seen += 1
            coords = system.get("coords") if isinstance(system.get("coords"), dict) else None
            if coords:
                xyz = (_float(coords.get("x")), _float(coords.get("y")), _float(coords.get("z")))
            else:
                xyz = (None, None, None)
            if None in xyz:
                report.skipped_invalid += 1
                continue
            if math.dist(reference, (float(xyz[0]), float(xyz[1]), float(xyz[2]))) > radius_ly:
                report.skipped_far += 1
                continue
            ops = dump_ops(system, settings, snapshot_at=snapshot_at)
            address = _int(system.get("id64"))
            if not ops or address is None:
                report.skipped_invalid += 1
                continue
            date = min(_iso(system.get("date"), snapshot_at), snapshot_at)
            ops.append((repo.mark_enriched, (address, date)))
            repo.apply_owned_batch(conn, ops)
            report.kept += 1
            report.ops += len(ops)
            pending += 1
            if pending >= batch:
                conn.execute("COMMIT")
                conn.execute("BEGIN IMMEDIATE")
                pending = 0
            if progress is not None and report.seen % 1000 == 0:
                progress(report)
        report.finished_at = now_iso()
        repo.set_meta(conn, "import:galaxy_dump:at", report.finished_at)
        repo.set_meta(conn, "import:galaxy_dump:radius_ly", f"{radius_ly:g}")
        repo.set_meta(conn, "import:galaxy_dump:systems", str(report.kept))
        repo.set_meta(conn, "import:galaxy_dump:file", path.name)
        # un import complet donne aussi la faction de chaque station : la relecture des factions est faite
        repo.set_meta(conn, FACTIONS_IMPORT_META_KEY, report.finished_at)
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return report


FACTIONS_IMPORT_META_KEY = "import:galaxy_dump:factions_at"


def import_dump_factions(
    conn: sqlite3.Connection,
    path: Path,
    *,
    progress: Callable[[ImportReport], None] | None = None,
    batch: int = 500,
    should_stop: Callable[[], bool] | None = None,
) -> ImportReport:
    """Faction de chaque station et états de chaque faction, lus du dump galactique pour les systèmes déjà en base.

    Complément d'une base importée avant le schéma 24 : rien d'autre n'est réécrit (marchés, anneaux, corps). Une
    faction de station déjà connue n'est pas remplacée, un état de faction plus récent non plus. `should_stop` :
    arrêt demandé (fermeture de l'application) ; ce qui est lu reste acquis, la reprise repart du début.
    """
    report = ImportReport(started_at=now_iso())
    known = {int(row[0]) for row in conn.execute("SELECT system_address FROM systems")}
    pending = 0
    conn.execute("BEGIN IMMEDIATE")
    try:
        for system in iter_dump(path):
            report.seen += 1
            if should_stop is not None and report.seen % 1000 == 0 and should_stop():
                conn.execute("COMMIT")
                return report
            address = _int(system.get("id64"))
            if address is None or address not in known:
                report.skipped_far += 1
                continue
            stamps = system.get("timestamps") if isinstance(system.get("timestamps"), dict) else {}
            seen_at = _iso(system.get("date"), now_iso())
            ops: list[repo.Op] = []
            factions = factions_list(system)
            if factions:
                observed = _iso(stamps.get("factions"), seen_at)
                args = (address, factions, observed, SOURCE, roster_names(system, spansh=True) is not None)
                ops.append((repo.set_system_factions, args))
            for entry, _body in _station_entries(system):
                market_id = _int(entry.get("id") or entry.get("marketId") or entry.get("market_id"))
                owner = entry.get("controllingFaction")
                kind = entry.get("type")
                if market_id is not None and isinstance(owner, str) and owner and kind not in CARRIER_TYPES:
                    ops.append((repo.set_station_owner, (market_id, owner)))
            if not ops:
                continue
            repo.apply_many(conn, ops)
            report.kept += 1
            report.ops += len(ops)
            pending += 1
            if pending >= batch:
                conn.execute("COMMIT")
                conn.execute("BEGIN IMMEDIATE")
                pending = 0
            if progress is not None and report.seen % 5000 == 0:
                progress(report)
        report.finished_at = now_iso()
        repo.set_meta(conn, FACTIONS_IMPORT_META_KEY, report.finished_at)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return report
