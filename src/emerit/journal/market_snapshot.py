# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Capture datée de Market.json dans le stockage d'Emerit.

Le jeu réécrit Market.json à chaque marché consulté : sans copie immédiate, le prix et la demande
affichés avant une vente sont perdus. La lecture tolère un fichier en cours d'écriture et vérifie
que le contenu correspond bien à l'événement `Market` qui l'a déclenchée.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
import zlib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any

from emerit.catalog import classify_station, commodity_symbol
from emerit.market_facts import RarityItemResult
from emerit.powerplay import iso_utc, parse_timestamp
from emerit.records import MarketItem, MarketSnapshot
from emerit.storage import repo
from emerit.storage.writer import Writer

log = logging.getLogger(__name__)
MATCH_TOLERANCE = timedelta(seconds=120)


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def items_from_market_json(data: dict[str, Any]) -> list[MarketItem]:
    items: list[MarketItem] = []
    for entry in data.get("Items") or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("Name"), str):
            continue
        items.append(
            MarketItem(
                commodity=commodity_symbol(entry["Name"]),
                sell_price=_int(entry.get("SellPrice")),
                buy_price=_int(entry.get("BuyPrice")),
                demand=_int(entry.get("Demand")),
                supply=_int(entry.get("Stock")),
                demand_bracket=_int(entry.get("DemandBracket")),
                supply_bracket=_int(entry.get("StockBracket")),
                mean_price=_int(entry.get("MeanPrice")),
            )
        )
    return items


def rarity_items(data: object) -> MappingProxyType[str, RarityItemResult]:
    """Project strict client Rare flags by technical Name, never localised prose.

    An absent flag is unknown. Contradictory canonical duplicates are conflicts;
    an invalid or missing duplicate cannot silently be replaced by a known value.
    Duplicate JSON object members are rejected upstream by the evidence reader.
    """
    if not isinstance(data, dict) or not isinstance(data.get("Items"), list):
        raise ValueError("invalid market Items")
    items: dict[str, RarityItemResult] = {}
    for entry in data["Items"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("Name"), str):
            continue
        key = commodity_symbol(entry["Name"])
        if not key:
            continue
        item = (
            RarityItemResult(entry["Rare"], "explicit")
            if type(entry.get("Rare")) is bool
            else RarityItemResult(None, "invalid" if "Rare" in entry else "missing")
        )
        old = items.get(key)
        if old is not None and old != item:
            if old.status == "conflict" or (old.status == item.status == "explicit" and old.value != item.value):
                item = RarityItemResult(None, "conflict", (False, True))
            else:
                item = RarityItemResult(None, "invalid")
        items[key] = item
    return MappingProxyType(items)


def snapshot_ops(raw: bytes, data: dict[str, Any], trigger: str, file_mtime: str | None) -> list[repo.Op]:
    """Opérations de stockage pour un Market.json valide : copie compressée, marché et ordres observés."""
    market_id = int(data["MarketID"])
    captured_at = iso_utc(parse_timestamp(data["timestamp"]))
    station = data.get("StationName") if isinstance(data.get("StationName"), str) else None
    system = data.get("StarSystem") if isinstance(data.get("StarSystem"), str) else None
    station_type = data.get("StationType") if isinstance(data.get("StationType"), str) else None
    is_carrier, _ = classify_station(station_type, station, market_id=market_id)
    items = items_from_market_json(data)
    snapshot = MarketSnapshot(
        market_id=market_id,
        station_name=station,
        star_system=system,
        station_type=station_type,
        captured_at=captured_at,
        file_mtime=file_mtime,
        sha256=hashlib.sha256(raw).hexdigest(),
        item_count=len(items),
        payload_zlib=zlib.compress(raw, 6),
        trigger=trigger,
    )
    return [
        (repo.insert_market_snapshot, (snapshot,)),
        (repo.upsert_market, (market_id, system, station, is_carrier, captured_at, "local")),
        (repo.record_local_market_observations, (market_id, captured_at, items)),
    ]


class MarketSnapshotter:
    def __init__(
        self,
        journal_dir: Path,
        writer: Writer,
        *,
        retries: int = 6,
        delay: float = 0.5,
        sleep: Callable[[float], None] = time.sleep,
        reserve_snapshot: Callable[[Writer], Callable[[bool | None], None] | None] | None = None,
    ) -> None:
        self.path = journal_dir / "Market.json"
        self.writer = writer
        self.retries = retries
        self.delay = delay
        self.sleep = sleep
        self._reserve_snapshot = reserve_snapshot
        self.captured = 0

    def capture(
        self,
        trigger: str,
        expected_market_id: int | None = None,
        expected_timestamp: str | None = None,
    ) -> bool:
        expected_moment = parse_timestamp(expected_timestamp) if expected_timestamp else None
        for attempt in range(self.retries):
            if attempt:
                self.sleep(self.delay)
            try:
                raw = self.path.read_bytes()
                data = json.loads(raw.decode("utf-8-sig"))
            except FileNotFoundError:
                log.debug("Market.json absent")
                return False
            except (OSError, ValueError):
                continue
            if (
                not isinstance(data, dict)
                or _int(data.get("MarketID")) is None
                or not isinstance(data.get("timestamp"), str)
            ):
                continue
            if expected_market_id is not None and data["MarketID"] != expected_market_id:
                continue
            if expected_moment is not None:
                try:
                    moment = parse_timestamp(data["timestamp"])
                except ValueError:
                    continue
                if abs(moment - expected_moment) > MATCH_TOLERANCE:
                    continue
            try:
                mtime = iso_utc(datetime.fromtimestamp(self.path.stat().st_mtime, tz=UTC))
            except OSError:
                mtime = None
            try:
                ops = snapshot_ops(raw, data, trigger, mtime)
            except (KeyError, ValueError, TypeError):
                continue
            if self._reserve_snapshot is None:
                accepted = self.writer.submit_many(ops, timeout=30)
            else:
                try:
                    terminal = self._reserve_snapshot(self.writer)
                except Exception:  # noqa: BLE001 - failed admission never submits snapshot data
                    log.error("capture de marché abandonnée : réservation indisponible")
                    return False
                if not callable(terminal):
                    log.error("capture de marché abandonnée : réservation indisponible")
                    return False
                try:
                    receipt = self.writer.submit_many_receipt(ops, timeout=30, on_terminal=terminal)
                except BaseException:
                    # An exception may occur after enqueue: an unknown outcome
                    # must never be mistaken for a confirmed rollback.
                    try:
                        terminal(None)
                    except BaseException:  # noqa: BLE001 - preserve the submission exception
                        log.error("notification de capture de marché indisponible")
                    raise
                accepted = receipt.accepted
            if not accepted:
                log.error("capture de marché abandonnée : file d'écriture saturée")
                return False
            self.captured += 1
            log.info("marché %s capturé (%s, déclencheur %s)", data.get("StationName"), data["MarketID"], trigger)
            return True
        log.debug(
            "Market.json ne correspond pas au marché attendu %s après %d lectures", expected_market_id, self.retries
        )
        return False
