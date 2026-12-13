# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Normalisation des messages EDDN : filtres de version, de temps, de doublons et de périmètre, puis
conversion en opérations de stockage. Fonctions pures, testables sans réseau."""

from __future__ import annotations

import hashlib
import json
import time
from collections import OrderedDict
from collections.abc import Hashable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from emerit.catalog import (
    classify_station,
    commodity_symbol,
)
from emerit.config import Settings
from emerit.observations import ops_from_journal_event, out_of_scope, signal_from_event
from emerit.powerplay import iso_utc, parse_timestamp
from emerit.records import MarketItem
from emerit.storage import repo

SCHEMA_PREFIX = "https://eddn.edcd.io/schemas/"
SCHEMA_JOURNAL = SCHEMA_PREFIX + "journal/1"
SCHEMA_FSS_SIGNALS = SCHEMA_PREFIX + "fsssignaldiscovered/1"
SCHEMA_BODY_SIGNALS = SCHEMA_PREFIX + "fssbodysignals/1"
SCHEMA_COMMODITY = SCHEMA_PREFIX + "commodity/3"
# `ApproachSettlement` des autres commandants : le corps des bases au sol, dans toute la Bulle
SCHEMA_APPROACH = SCHEMA_PREFIX + "approachsettlement/1"
HANDLED_SCHEMAS = frozenset(
    {SCHEMA_JOURNAL, SCHEMA_FSS_SIGNALS, SCHEMA_BODY_SIGNALS, SCHEMA_COMMODITY, SCHEMA_APPROACH}
)

DROP_REASONS = (
    "legacy",
    "time",
    "duplicate",
    "scope",
    "carrier",
    "unhandled",
    "malformed",
)


@dataclass(slots=True)
class Outcome:
    schema: str
    ops: list[repo.Op] = field(default_factory=list)
    dropped: str | None = None

    @property
    def kept(self) -> bool:
        return self.dropped is None


class Deduper:
    """Mémoire courte des clés déjà vues : un même événement téléversé par plusieurs outils ne compte qu'une fois."""

    def __init__(self, ttl_seconds: float = 900.0, max_items: int = 200_000) -> None:
        self.ttl = ttl_seconds
        self.max_items = max_items
        self._seen: OrderedDict[Hashable, float] = OrderedDict()

    def is_duplicate(self, key: Hashable, now: float | None = None) -> bool:
        moment = time.monotonic() if now is None else now
        self._purge(moment)
        if key in self._seen:
            return True
        self._seen[key] = moment + self.ttl
        return False

    def _purge(self, moment: float) -> None:
        while self._seen:
            oldest_key, expiry = next(iter(self._seen.items()))
            if expiry > moment and len(self._seen) <= self.max_items:
                break
            del self._seen[oldest_key]

    def __len__(self) -> int:
        return len(self._seen)


def short_schema(ref: str) -> str:
    return ref[len(SCHEMA_PREFIX) :] if ref.startswith(SCHEMA_PREFIX) else ref


def is_legacy(header: dict[str, Any]) -> bool:
    version = header.get("gameversion")
    if not isinstance(version, str):
        return False
    version = version.strip()
    return version.startswith("3.") or "legacy" in version.lower()


def _timing(
    message: dict[str, Any], header: dict[str, Any], received_at: datetime, settings: Settings
) -> tuple[datetime, datetime] | str:
    timestamp = message.get("timestamp")
    if not isinstance(timestamp, str):
        return "malformed"
    try:
        moment = parse_timestamp(timestamp)
    except ValueError:
        return "malformed"
    gateway = header.get("gatewayTimestamp")
    reference = received_at
    if isinstance(gateway, str):
        try:
            reference = parse_timestamp(gateway)
        except ValueError:
            reference = received_at
    if moment > reference + timedelta(seconds=settings.eddn_future_tolerance_seconds):
        return "time"
    if reference - moment > timedelta(hours=settings.eddn_max_age_hours):
        return "time"
    return moment, reference


def _market_items(commodities: Any) -> list[MarketItem]:
    items: list[MarketItem] = []
    if not isinstance(commodities, list):
        return items
    for entry in commodities:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            continue
        items.append(
            MarketItem(
                commodity=commodity_symbol(entry["name"]),
                sell_price=_int(entry.get("sellPrice")),
                buy_price=_int(entry.get("buyPrice")),
                demand=_int(entry.get("demand")),
                supply=_int(entry.get("stock")),
                demand_bracket=_int(entry.get("demandBracket")),
                supply_bracket=_int(entry.get("stockBracket")),
                mean_price=_int(entry.get("meanPrice")),
            )
        )
    return items


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _body_signals_valid(message: dict[str, Any]) -> bool:
    position = message.get("StarPos")
    return (
        message.get("event") == "FSSBodySignals"
        and all(type(message.get(k)) is int and 0 <= message[k] < 2**63 for k in ("BodyID", "SystemAddress"))
        and isinstance(message.get("StarSystem"), str)
        and bool(message["StarSystem"].strip())
        and ("BodyName" not in message or (isinstance(message["BodyName"], str) and bool(message["BodyName"].strip())))
        and isinstance(position, list)
        and len(position) == 3
        and all(type(n) in (float, int) and abs(n) < 1e100 for n in position)
        and isinstance(message.get("Signals"), list)
        and all(
            isinstance(item, dict)
            and isinstance(item.get("Type"), str)
            and type(item.get("Count")) is int
            and 0 <= item["Count"] < 2**31
            for item in message["Signals"]
        )
    )


def normalize_eddn(
    msg: dict[str, Any],
    received_at: datetime,
    settings: Settings,
    deduper: Deduper,
) -> Outcome:
    ref = msg.get("$schemaRef")
    if not isinstance(ref, str):
        return Outcome("(inconnu)", dropped="malformed")
    schema = short_schema(ref)
    if ref not in HANDLED_SCHEMAS:
        return Outcome(schema, dropped="unhandled")
    header = msg.get("header") if isinstance(msg.get("header"), dict) else {}
    message = msg.get("message")
    if not isinstance(message, dict):
        return Outcome(schema, dropped="malformed")
    if is_legacy(header):
        return Outcome(schema, dropped="legacy")
    timing = _timing(message, header, received_at, settings)
    if isinstance(timing, str):
        return Outcome(schema, dropped=timing)
    moment, reference = timing
    observed_at = iso_utc(moment)
    gateway_at = iso_utc(reference)

    if ref == SCHEMA_BODY_SIGNALS and not _body_signals_valid(message):
        return Outcome(schema, dropped="malformed")
    if ref in (SCHEMA_JOURNAL, SCHEMA_APPROACH, SCHEMA_BODY_SIGNALS):
        key = (
            schema,
            message.get("SystemAddress"),
            message.get("event"),
            message.get("timestamp"),
            _int(message.get("MarketID")),
        )
        if message.get("event") in ("Scan", "SAASignalsFound", "FSSBodySignals"):
            # A single discovery can resolve multiple bodies at the same journal timestamp.
            key += (_int(message.get("BodyID")),)
        if deduper.is_duplicate(key):
            return Outcome(schema, dropped="duplicate")
        if out_of_scope(message, settings) and "PowerplayState" not in message:
            return Outcome(schema, dropped="scope")
        ops = ops_from_journal_event(
            message,
            source="eddn",
            gateway_at=gateway_at,
            settings=settings,
            enforce_scope=True,
            game_version=header.get("gameversion"),
        )
        return Outcome(schema, ops)

    if ref == SCHEMA_FSS_SIGNALS:
        key = (schema, message.get("SystemAddress"), message.get("timestamp"))
        if deduper.is_duplicate(key):
            return Outcome(schema, dropped="duplicate")
        if out_of_scope(message, settings):
            return Outcome(schema, dropped="scope")
        address = _int(message.get("SystemAddress"))
        star_system = message.get("StarSystem") if isinstance(message.get("StarSystem"), str) else None
        ops: list[repo.Op] = []
        for signal in message.get("signals") or []:
            if not isinstance(signal, dict):
                continue
            seen_at = observed_at
            if isinstance(signal.get("timestamp"), str):
                try:
                    seen_at = iso_utc(parse_timestamp(signal["timestamp"]))
                except ValueError:
                    pass
            sighting = signal_from_event(
                signal,
                source="eddn",
                seen_at=seen_at,
                carrier_names=settings.stronghold_carrier_names,
                system_address=address,
                star_system=star_system,
            )
            if sighting is not None:
                ops.append((repo.upsert_signal_sighting, (sighting,)))
        return Outcome(schema, ops)

    # commodity/3
    market_id = _int(message.get("marketId"))
    if market_id is None:
        return Outcome(schema, dropped="malformed")
    key = (schema, market_id, message.get("timestamp"))
    duplicate = deduper.is_duplicate(key)
    banned = message.get("prohibited", [])
    if duplicate and not banned:
        return Outcome(schema, dropped="duplicate")
    station = message.get("stationName") if isinstance(message.get("stationName"), str) else None
    # Squadron carriers can have only a squadron tag and a carrier-range market ID. Also use station type when given.
    station_type = message.get("stationType") if isinstance(message.get("stationType"), str) else None
    is_carrier, stronghold = classify_station(station_type, station, settings.stronghold_carrier_names, market_id)
    is_carrier = is_carrier or "carrierDockingAccess" in message
    mobile_market = is_carrier or stronghold or station_type == "StrongholdCarrier"
    system_name = message.get("systemName") if isinstance(message.get("systemName"), str) else None
    fixed = (
        market_id > 0
        and station
        and station.strip()
        and system_name
        and system_name.strip()
        and not mobile_market
        and isinstance(message.get("commodities"), list)
        and isinstance(banned, list)
        and all(isinstance(name, str) and name.strip() for name in banned)
    )
    prohibited = ()
    if fixed and banned:
        symbols = {commodity_symbol(name) for name in banned}
        symbols.discard("")
        if settings.commodity_watchlist is not None:
            symbols.intersection_update(settings.commodity_watchlist)
        prohibited = tuple(sorted(symbols))
    if prohibited:
        signature = hashlib.sha256(json.dumps(prohibited, ensure_ascii=True).encode("ascii")).digest()
        repeated_ban = deduper.is_duplicate((*key, signature))
        if duplicate and repeated_ban:
            return Outcome(schema, dropped="duplicate")
    elif duplicate:
        return Outcome(schema, dropped="duplicate")
    if is_carrier and not settings.keep_carrier_markets:
        return Outcome(schema, dropped="carrier")
    # A second uploader can add prohibitions to the same snapshot, but its ordinary orders were received already.
    items = [] if duplicate else _market_items(message.get("commodities"))
    write = repo.record_public_market_observations if fixed else repo.record_market_observations
    arguments = (market_id, observed_at, gateway_at, "eddn", items, settings.commodity_watchlist)
    if prohibited:
        arguments += (prohibited,)
    if duplicate:
        return Outcome(schema, [(write, arguments)])
    ops = [
        (repo.upsert_market, (market_id, system_name, station, mobile_market, observed_at, "eddn")),
        (write, arguments),
    ]
    return Outcome(schema, ops)
