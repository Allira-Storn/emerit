# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Normalisation partagée : un événement de journal (local ou reçu par EDDN) devient des opérations de stockage.

Un même événement FSDJump produit les mêmes enregistrements qu'il vienne du journal du joueur ou du
flux public ; seule la source diffère. Les événements hors de la Bulle peuvent être écartés pour les
messages EDDN (`enforce_scope`), jamais pour les journaux personnels.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any

from emerit import ground, ring_hotspots, terms
from emerit.bgs import active_states_observed, game_word, roster_names
from emerit.catalog import (
    classify_signal,
    classify_station,
    max_pad_from_counts,
    mining_tool_signature,
)
from emerit.config import Settings
from emerit.powerplay import canonical_power, cycle_id, iso_utc, parse_timestamp
from emerit.records import PPObservation, SignalSighting, StationSighting
from emerit.rules import normalize_body_class
from emerit.storage import repo

LOCATION_EVENTS = frozenset({"Location", "FSDJump", "CarrierJump"})
PLANETARY_MINING_SIGNAL = "$PlanetaryMiningLocation_Name;"
SCOPED_EVENTS = LOCATION_EVENTS | {"Docked", "Scan", "SAASignalsFound", "FSSSignalDiscovered", "FSSBodySignals"}


def star_pos(ev: dict[str, Any]) -> tuple[float, float, float] | None:
    pos = ev.get("StarPos")
    if isinstance(pos, (list, tuple)) and len(pos) == 3:
        try:
            return (float(pos[0]), float(pos[1]), float(pos[2]))
        except (TypeError, ValueError):
            return None
    return None


def distance_from_sol(ev: dict[str, Any]) -> float | None:
    pos = star_pos(ev)
    if pos is None:
        return None
    return math.sqrt(pos[0] ** 2 + pos[1] ** 2 + pos[2] ** 2)


def out_of_scope(ev: dict[str, Any], settings: Settings) -> bool:
    distance = distance_from_sol(ev)
    return distance is not None and distance > settings.bubble_radius_ly


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _as_float(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def pp_observation_from_event(ev: dict[str, Any], *, source: str, gateway_at: str | None) -> PPObservation | None:
    if "PowerplayState" not in ev and "ControllingPower" not in ev:
        return None
    address = _as_int(ev.get("SystemAddress"))
    timestamp = ev.get("timestamp")
    if address is None or not isinstance(timestamp, str):
        return None
    moment = parse_timestamp(timestamp)
    powers = [canonical_power(p) for p in ev.get("Powers") or [] if isinstance(p, str) and p]
    conflict_raw = ev.get("PowerplayConflictProgress")
    conflict = None
    if isinstance(conflict_raw, list):
        conflict = [
            {"Power": canonical_power(entry.get("Power")), "ConflictProgress": _as_float(entry.get("ConflictProgress"))}
            for entry in conflict_raw
            if isinstance(entry, dict)
        ]
    return PPObservation(
        system_address=address,
        star_system=ev.get("StarSystem"),
        observed_at=iso_utc(moment),
        gateway_at=gateway_at,
        source=source,
        event=str(ev.get("event", "")),
        controlling_power=canonical_power(ev.get("ControllingPower")),
        powerplay_state=ev.get("PowerplayState"),
        powers=[p for p in powers if p],
        control_progress=_as_float(ev.get("PowerplayStateControlProgress")),
        reinforcement=_as_int(ev.get("PowerplayStateReinforcement")),
        undermining=_as_int(ev.get("PowerplayStateUndermining")),
        conflict_progress=conflict,
        cycle_id=cycle_id(moment),
    )


def station_from_event(
    ev: dict[str, Any], *, source: str, seen_at: str, carrier_names: Iterable[str]
) -> StationSighting | None:
    market_id = _as_int(ev.get("MarketID"))
    name = ev.get("StationName")
    if market_id is None or not isinstance(name, str) or not name:
        return None
    station_type = ev.get("StationType") or None
    is_carrier, is_stronghold = classify_station(station_type, name, carrier_names, market_id)
    pads_raw = ev.get("LandingPads")
    pads = None
    if isinstance(pads_raw, dict):
        pads = {str(key): int(value) for key, value in pads_raw.items() if _as_int(value) is not None}
    services = ev.get("StationServices")
    # à quai au sol, `Location` nomme la planète (BodyType « Planet ») ; à quai en orbite, c'est la station
    body = ev.get("Body") if ev.get("BodyType") == "Planet" and isinstance(ev.get("Body"), str) else None
    faction = ev.get("StationFaction") if isinstance(ev.get("StationFaction"), dict) else {}
    owner = faction.get("Name") if isinstance(faction.get("Name"), str) and faction.get("Name") else None
    return StationSighting(
        market_id=market_id,
        system_address=_as_int(ev.get("SystemAddress")),
        star_system=ev.get("StarSystem"),
        station_name=name,
        station_type=station_type,
        landing_pads=pads,
        dist_from_star_ls=_as_float(ev.get("DistFromStarLS")),
        station_economy=ev.get("StationEconomy"),
        services=[str(s) for s in services] if isinstance(services, list) else None,
        is_carrier=is_carrier,
        is_stronghold_carrier=is_stronghold,
        seen_at=seen_at,
        source=source,
        max_pad=max_pad_from_counts(pads),
        body_name=body or None,
        controlling_faction=None if is_carrier else owner,
    )


def signal_from_event(
    ev: dict[str, Any],
    *,
    source: str,
    seen_at: str,
    carrier_names: Iterable[str],
    system_address: int | None = None,
    star_system: str | None = None,
) -> SignalSighting | None:
    name = ev.get("SignalName")
    if not isinstance(name, str) or not name:
        return None
    signal_class = classify_signal(name, ev.get("SignalType"), ev.get("IsStation"), carrier_names)
    if signal_class is None:
        return None
    address = _as_int(ev.get("SystemAddress"))
    if address is None:
        address = system_address
    if address is None:
        return None
    is_station = ev.get("IsStation")
    return SignalSighting(
        system_address=address,
        star_system=ev.get("StarSystem") or star_system,
        signal_name=name,
        signal_type=ev.get("SignalType") or "",
        is_station=bool(is_station) if isinstance(is_station, bool) else None,
        signal_class=signal_class,
        seen_at=seen_at,
        source=source,
        threat_level=_as_int(ev.get("ThreatLevel")),
        spawning_power=canonical_power(ev.get("SpawningPower")),
        opposing_power=canonical_power(ev.get("OpposingPower")),
    )


def _gravity_g(value: Any) -> float | None:
    """Gravité de surface du journal (m/s²) en g ; None si absente."""
    number = _as_float(value)
    return None if number is None else round(number / 9.80665, 3)


def economy_name(value: Any) -> str | None:
    """`$economy_Extraction;` -> `Extraction` ; un libellé déjà lisible est gardé tel quel."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.startswith("$economy_"):
        text = text[len("$economy_") :]
    return text.rstrip(";") or None


def symbolic_name(value: Any, prefix: str) -> str | None:
    """`$SYSTEM_SECURITY_medium;` -> `medium`, `$government_Corporate;` -> `Corporate` ; libellé lisible gardé."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.lower().startswith(prefix.lower()):
        text = text[len(prefix) :]
    return text.rstrip(";") or None


def _state_names(entries: Any) -> list[str]:
    if not isinstance(entries, list):
        return []
    return [s["State"] for s in entries if isinstance(s, dict) and isinstance(s.get("State"), str)]


def factions_list(ev: dict[str, Any], game_version: str | None = None) -> list[dict[str, Any]]:
    """Toutes les factions d'un `FSDJump`/`Location`/`CarrierJump` avec leurs états actifs, en attente, en
    récupération : chacune fait les prix des stations qu'elle contrôle."""
    out: list[dict[str, Any]] = []
    members = ev.get("Factions")
    modern = _law_generation(game_version)
    for entry in members if isinstance(members, list) else ():
        if not isinstance(entry, dict) or not isinstance(entry.get("Name"), str) or not entry["Name"].strip():
            continue
        state = entry.get("FactionState") if isinstance(entry.get("FactionState"), str) else "None"
        active = _state_names(entry.get("ActiveStates"))
        out.append(
            {
                "name": entry["Name"],
                "influence": _as_float(entry.get("Influence")),
                "state": state,
                "active": active or ([state] if state and state != "None" else []),
                "active_observed": active_states_observed(
                    entry.get("FactionState"), entry.get("ActiveStates"), "State"
                ),
                "pending": _state_names(entry.get("PendingStates")),
                "recovering": _state_names(entry.get("RecoveringStates")),
                "allegiance": game_word(entry.get("Allegiance")),
                "government": "Criminal"
                if modern and terms.canonical("government", game_word(entry.get("Government"))) == "Anarchy"
                else game_word(entry.get("Government")),
            }
        )
    return out


def conflicts_list(ev: dict[str, Any]) -> list[dict[str, Any]]:
    """Conflits d'un `FSDJump`/`Location` (guerre, guerre civile, élection) : camps, enjeux, jours gagnés.

    Les deux camps sont rangés par nom, pour qu'un même conflit garde la même clé d'un relevé à l'autre."""
    out: list[dict[str, Any]] = []
    for entry in ev.get("Conflicts") or []:
        if not isinstance(entry, dict):
            continue
        sides = []
        for key in ("Faction1", "Faction2"):
            side = entry.get(key)
            name = side.get("Name") if isinstance(side, dict) else None
            if not isinstance(name, str) or not name:
                break
            stake = side.get("Stake")
            sides.append((name, stake if isinstance(stake, str) and stake else None, _as_int(side.get("WonDays"))))
        if len(sides) != 2:
            continue
        sides.sort(key=lambda side: side[0])
        (name1, stake1, won1), (name2, stake2, won2) = sides
        out.append(
            {
                "war_type": entry["WarType"] if isinstance(entry.get("WarType"), str) else None,
                "status": entry["Status"] if isinstance(entry.get("Status"), str) else None,
                "faction1": name1,
                "stake1": stake1,
                "won_days1": won1,
                "faction2": name2,
                "stake2": stake2,
                "won_days2": won2,
            }
        )
    return out


def faction_controller(ev, factions):
    """Read the named controller, including the member states that belong to this packet."""
    faction = ev.get("SystemFaction")
    name = faction.get("Name") if isinstance(faction, dict) else None
    economy = economy_name(ev.get("SystemEconomy"))
    if not isinstance(name, str) or not name.strip():
        return (None, None, [], economy, []) if economy is not None else None
    member = next((row for row in factions if row["name"] == name), {})
    state = faction.get("FactionState") if isinstance(faction.get("FactionState"), str) else member.get("state", "None")
    states = member.get("active") or ([state] if state != "None" else [])
    return name, state, states, economy, member.get("pending", [])


def _law_generation(raw: Any) -> bool | None:
    parts = str(raw or "").split(".")
    if len(parts) < 2 or not all(p.isascii() and p.isdigit() and len(p) <= 3 for p in parts[:2]):
        return None
    return tuple(map(int, parts[:2])) >= (4, 5)


def faction_ops(
    ev: dict[str, Any], address: int | None, seen_at: str, source: str = "journal", game_version: str | None = None
) -> list[repo.Op]:
    """Faction contrôlante, état BGS et états actifs d'un `FSDJump`/`Location`, économie du système ; et l'état
    de chaque faction présente, qui fait les prix de ses propres stations. Dans la zone d'une puissance suivie,
    le relevé entre aussi dans l'historique des factions et des conflits."""
    if address is None:
        return []
    modern = _law_generation(game_version)
    government = symbolic_name(ev.get("SystemGovernment"), "$government_")
    factions = factions_list(ev, game_version)
    if modern and government and terms.canonical("government", government) == "Anarchy":
        government = "Criminal"
    owner = faction_controller(ev, factions)
    complete = roster_names(ev) is not None
    listed: list[repo.Op] = []
    if factions:
        listed.append(
            (repo.set_system_factions, (address, factions, seen_at, source, complete, owner if complete else None))
        )
        history = (address, factions, owner[0] if owner else None, conflicts_list(ev), seen_at, source)
        listed.append((repo.record_faction_history, history))
    if government:
        listed.append((repo.set_system_government, (address, government, seen_at)))
    security = symbolic_name(ev.get("SystemSecurity"), "$SYSTEM_SECURITY_")
    if security:
        if terms.canonical("security", security) == "anarchy":
            if modern is True:
                security = "uncontrolled"
            elif modern is None:
                localized = terms.canonical("security", ev.get("SystemSecurity_Localised"))
                security = localized if localized in ("anarchy", "uncontrolled") else "unversioned"
        listed.append((repo.set_system_security, (address, security, seen_at)))
    details = (
        repo.set_system_details,
        (
            address,
            None,
            ev.get("SystemAllegiance") if isinstance(ev.get("SystemAllegiance"), str) else None,
            None,
            economy_name(ev.get("SystemSecondEconomy")),
            None,
        ),
    )
    if owner is None:
        return listed + ([details] if any(details[1][1:5]) else [])
    if not complete:
        name, state, states, economy, pending = owner
        listed.append((repo.set_system_faction, (address, name, state, states, economy, seen_at, pending, True)))
    return [details, *listed]


def station_faction_ops(ev: dict[str, Any], market_id: int | None, seen_at: str) -> list[repo.Op]:
    """État BGS de la faction de la station (`Docked`, `StationFaction`) et économie de la station."""
    if market_id is None:
        return []
    faction = ev.get("StationFaction") if isinstance(ev.get("StationFaction"), dict) else None
    economy = economy_name(ev.get("StationEconomy"))
    status = ev.get("StationState") if isinstance(ev.get("StationState"), str) else None
    ops: list[repo.Op] = [(repo.set_station_status, (market_id, status, seen_at))]
    if faction is None and economy is None:
        return ops
    state = faction.get("FactionState") if faction and isinstance(faction.get("FactionState"), str) else None
    ops.append((repo.set_station_faction, (market_id, state if faction else None, economy, seen_at, faction or {})))
    return ops


def mining_locations_from_signals(signals: Any) -> int | None:
    """Nombre d'emplacements d'extraction planétaire annoncés par un signal de corps, ou None."""
    if not isinstance(signals, list):
        return None
    for entry in signals:
        if isinstance(entry, dict) and entry.get("Type") == PLANETARY_MINING_SIGNAL:
            count = entry.get("Count")
            return count if type(count) is int and 0 <= count < 2**31 else None
    return None


def is_ring_name(name: Any) -> bool:
    """Recognize a planetary ring name while excluding planet and asteroid belt cluster names."""
    return ring_hotspots.is_ring(name)


def hotspots_from_signals(signals: Any) -> dict[str, int]:
    """Ne garde que les hotspots de marchandises (les signaux `$SAA_SignalType_*` sont biologiques, etc.)."""
    return ring_hotspots.native_signals(signals)[0]


# Membership and its start date come from the journal. The player supplies squadron advantages and effective dates.
SQUADRON_EVENTS = frozenset(
    {"JoinedSquadron", "SquadronStartup", "LeftSquadron", "KickedFromSquadron", "DisbandedSquadron"}
)
SQUADRON_LEFT_EVENTS = frozenset({"LeftSquadron", "KickedFromSquadron", "DisbandedSquadron"})


def squadron_ops(ev: dict[str, Any], event: str) -> list[repo.Op]:
    """Ce que ton escadron laisse dans les journaux : son nom, son identifiant, ta date d'entrée.

    Quitter un escadron (ou en être exclu, ou le voir dissous) efface aussi les avantages choisis : ils ne
    valent plus rien, et les garder gonflerait le score. L'historique, lui, reste (2 octobre 2026) : la période en
    cours se ferme à la date du départ, et les gains d'avant gardent leurs avantages."""
    try:
        moment = datetime.fromisoformat(ev["timestamp"])
    except (TypeError, ValueError, KeyError):
        return []
    if moment.tzinfo is None:
        return []
    name = ev.get("SquadronName")
    if event not in SQUADRON_LEFT_EVENTS and (not isinstance(name, str) or not name.strip()):
        return []
    raw_id = ev.get("SquadronID")
    if isinstance(raw_id, str) and raw_id.isascii() and raw_id.isdecimal():
        squad_id = raw_id.lstrip("0")
    else:
        identifier = _as_int(raw_id) if not isinstance(raw_id, bool) else None
        squad_id = str(identifier) if identifier and identifier > 0 else ""
    kind = "ended" if event in SQUADRON_LEFT_EVENTS else "joined" if event == "JoinedSquadron" else "startup"
    return [(repo.observe_squadron_membership, (kind, moment, name if isinstance(name, str) else "", squad_id))]


def ops_from_journal_event(
    ev: dict[str, Any],
    *,
    source: str,
    gateway_at: str | None,
    settings: Settings,
    enforce_scope: bool,
    game_version: str | None = None,
) -> list[repo.Op]:
    """Opérations de stockage dérivées d'un événement de journal. Liste vide si rien n'est à retenir."""
    event = ev.get("event")
    timestamp = ev.get("timestamp")
    if not isinstance(event, str) or not isinstance(timestamp, str):
        return []
    try:
        seen_at = iso_utc(parse_timestamp(timestamp))
    except (ValueError, OverflowError):
        return []
    if enforce_scope and event in SCOPED_EVENTS and out_of_scope(ev, settings):
        return []

    ops: list[repo.Op] = []
    address = _as_int(ev.get("SystemAddress"))
    name = ev.get("StarSystem") if isinstance(ev.get("StarSystem"), str) else None
    pos = star_pos(ev)
    carriers = settings.stronghold_carrier_names

    if event in LOCATION_EVENTS:
        if address is not None:
            x, y, z = pos if pos is not None else (None, None, None)
            ops.append((repo.upsert_system, (address, name, x, y, z, seen_at, _as_int(ev.get("Population")))))
            ops.extend(faction_ops(ev, address, seen_at, source, game_version))
        observation = pp_observation_from_event(ev, source=source, gateway_at=gateway_at)
        if observation is not None:
            ops.append((repo.record_pp_observation, (observation, settings.pp_sample_interval_minutes)))
        if event == "Location" and ev.get("Docked") is True:
            station = station_from_event(ev, source=source, seen_at=seen_at, carrier_names=carriers)
            if station is not None and not station.is_carrier:
                ops.append((repo.upsert_station, (station,)))
                ops.extend(station_faction_ops(ev, station.market_id, seen_at))
    elif event == "Docked":
        if address is not None and pos is not None:
            ops.append((repo.upsert_system, (address, name, pos[0], pos[1], pos[2], seen_at)))
        station = station_from_event(ev, source=source, seen_at=seen_at, carrier_names=carriers)
        if station is not None and not station.is_carrier:
            ops.append((repo.upsert_station, (station,)))
            ops.extend(station_faction_ops(ev, station.market_id, seen_at))
    elif event == "ApproachSettlement":
        # A settlement approach supplies the parent body that Docked omits.
        market_id = _as_int(ev.get("MarketID"))
        body = ev.get("BodyName")
        if market_id is not None and isinstance(body, str) and body:
            station_name = ev.get("Name") if isinstance(ev.get("Name"), str) else None
            ops.append((repo.set_station_body, (market_id, address, station_name, body, seen_at, source)))
    elif event in SQUADRON_EVENTS and source == "journal":
        ops.extend(squadron_ops(ev, event))
    elif event == "Powerplay":
        power = ev.get("Power")
        if isinstance(power, str) and power:
            ops.append((repo.set_meta, ("powerplay:power", str(canonical_power(power) or power))))
        merits = _as_int(ev.get("Merits"))
        if merits is not None:
            ops.append((repo.set_meta, (repo.POWERPLAY_MERITS_META_KEY, str(merits))))
        rank = _as_int(ev.get("Rank"))
        if rank is not None:
            ops.append((repo.set_meta, (repo.POWERPLAY_RANK_META_KEY, str(rank))))
        pledged = _as_int(ev.get("TimePledged"))
        if pledged is not None:
            since = iso_utc(parse_timestamp(timestamp) - timedelta(seconds=pledged))
            ops.append((repo.set_meta, (repo.PLEDGED_AT_META_KEY, since)))
        ops.append((repo.set_meta, ("powerplay:observed_at", seen_at)))
    elif event == "Loadout":
        capacity = _as_int(ev.get("CargoCapacity"))
        if capacity is not None:
            ops.append((repo.set_meta, (repo.CARGO_CAPACITY_META_KEY, str(capacity))))
            ship = ev.get("Ship")
            if isinstance(ship, str) and ship:
                ops.append((repo.set_meta, (repo.SHIP_META_KEY, ship)))
        modules = ev.get("Modules")
        if isinstance(modules, list):
            tools = mining_tool_signature(m.get("Item") for m in modules if isinstance(m, dict))
            ops.append((repo.set_meta, (repo.TOOLS_META_KEY, tools)))
    elif event == "SAAScanComplete":
        body_id = _as_int(ev.get("BodyID"))
        body_name = ev.get("BodyName")
        if ring_hotspots.exact_identity(ev.get("SystemAddress"), ev.get("BodyID"), body_name):
            ops.append((repo.mark_ring_scanned, (address, name, body_id, body_name, seen_at, source)))
    elif event in ("SAASignalsFound", "FSSBodySignals"):
        body_id = _as_int(ev.get("BodyID"))
        if event == "SAASignalsFound" and address is not None and body_id is not None:
            hotspots, complete = ring_hotspots.native_signals(ev.get("Signals"))
            body = ev.get("BodyName")
            if hotspots or is_ring_name(body):
                ops.append(
                    (
                        repo.upsert_ring_signals,
                        (
                            address,
                            name,
                            body_id,
                            body,
                            hotspots,
                            seen_at,
                            source,
                            complete
                            and source in ("journal", "eddn")
                            and ring_hotspots.exact_identity(ev.get("SystemAddress"), ev.get("BodyID"), body),
                        ),
                    )
                )
        locations = mining_locations_from_signals(ev.get("Signals"))
        if address is not None and body_id is not None and locations is not None:
            ops.append(
                (
                    repo.upsert_body_mining_locations,
                    (address, name, body_id, ev.get("BodyName"), locations, seen_at, source),
                )
            )
    elif event == "Scan":
        body_id = _as_int(ev.get("BodyID"))
        planet_class = ev.get("PlanetClass")
        if address is not None and body_id is not None and isinstance(planet_class, str) and planet_class:
            ops.append(
                (
                    repo.upsert_body,
                    (
                        address,
                        name,
                        body_id,
                        ev.get("BodyName"),
                        planet_class,
                        normalize_body_class(planet_class),
                        ev.get("Landable") if isinstance(ev.get("Landable"), bool) else None,
                        _as_float(ev.get("DistanceFromArrivalLS")),
                        _gravity_g(ev.get("SurfaceGravity")),
                        seen_at,
                        source,
                        ground.volcanism_reading(ev.get("Volcanism"), seen_at, scan=True),
                    ),
                )
            )
        rings_raw = ev.get("Rings")
        if address is not None and body_id is not None and isinstance(rings_raw, list) and rings_raw:
            rings = [
                {
                    "name": ring.get("Name"),
                    "class": ring.get("RingClass"),
                    "mass_mt": _as_float(ring.get("MassMT")),
                    "inner_rad": _as_float(ring.get("InnerRad")),
                    "outer_rad": _as_float(ring.get("OuterRad")),
                }
                for ring in rings_raw
                if isinstance(ring, dict)
            ]
            ops.append(
                (
                    repo.upsert_body_rings,
                    (
                        address,
                        name,
                        body_id,
                        ev.get("BodyName"),
                        ev.get("ReserveLevel"),
                        rings,
                        _as_float(ev.get("DistanceFromArrivalLS")),
                        seen_at,
                        source,
                    ),
                )
            )
    elif event == "FSSSignalDiscovered":
        sighting = signal_from_event(ev, source=source, seen_at=seen_at, carrier_names=carriers)
        if sighting is not None:
            ops.append((repo.upsert_signal_sighting, (sighting,)))
    return ops
