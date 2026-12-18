# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Bounded private rare-sale references, separate from current projections.

Payments remain assigned observations, never proof of an exclusive reward branch.
No merit tariff, volume scaling, route planner, persistence or localisation lives
here. Limits below are local software policy, adopted on 2026-10-10.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from itertools import groupby
from statistics import median
from typing import Any

from emerit import market_law, rare_eligibility
from emerit.catalog import classify_station, commodity_symbol
from emerit.journal import power_goods
from emerit.journal.cargo import construction_delivery
from emerit.journal.market_snapshot import rarity_items
from emerit.market_facts import MarketRarityReader, MarketSaleFact, RarityBudget
from emerit.powerplay import activity_for, canonical_power, parse_timestamp, stored_powers
from emerit.rules import GameRules
from emerit.storage import repo

METHOD_VERSION = "rare_local_2"
ACTIVITY = "sell_rare_goods"
EVENTS = (
    "LoadGame",
    "ShipyardSwap",
    "ShipyardNew",
    "Loadout",
    "Cargo",
    "CargoTransfer",
    "ColonisationContribution",
    "MarketBuy",
    "MarketSell",
    "Docked",
    "Undocked",
    "Location",
    "FSDJump",
    "Shutdown",
    "Died",
    "Powerplay",
    "PowerplayRank",
    "PowerplayMerits",
    "MissionCompleted",
    "PowerplayCollect",
    "PowerplayDeliver",
    "Bounty",
    "FactionKillBond",
    "CapShipBond",
    "RedeemVoucher",
    "SellExplorationData",
    "MultiSellExplorationData",
    "SellOrganicData",
    "ShipTargeted",
    "CollectCargo",
    "EjectCargo",
    "MiningRefined",
    "JoinedSquadron",
    "SquadronStartup",
    "SquadronStatus",
    "LeftSquadron",
    "Synthesis",
)
_POWER_CARGO = frozenset({"PowerplayCollect", "PowerplayDeliver"})
CONCURRENT = frozenset(
    {
        "MissionCompleted",
        "PowerplayDeliver",
        "Bounty",
        "FactionKillBond",
        "CapShipBond",
        "RedeemVoucher",
        "SellExplorationData",
        "MultiSellExplorationData",
        "SellOrganicData",
    }
)
INTERRUPTIONS = frozenset({"LoadGame", "Shutdown", "Died", "ShipyardSwap", "ShipyardNew", "CargoTransfer"})


@dataclass(frozen=True)
class ReadBudget:
    """Software resource limits; none describes a game mechanic."""

    history_days: int = 31
    max_events: int = 20_000
    max_sales: int = 256
    max_cycles: int = 256
    max_payload_bytes: int = 1_048_576
    max_total_payload_bytes: int = 33_554_432
    max_provenance_links: int = 100_000

    def __post_init__(self) -> None:
        caps = (31, 20_000, 256, 256, 1_048_576, 33_554_432, 100_000)
        if any(
            type(value) is not int or not 0 < value <= cap
            for value, cap in zip(asdict(self).values(), caps, strict=True)
        ):
            raise ValueError("invalid rare read budget")


DEFAULT_READ_BUDGET = ReadBudget()


def _cooperative(values, checkpoint):
    """Check cancellation during bounded Python scans, without changing their order."""
    charge = getattr(checkpoint, "_rare_work_charge", None)
    for index, value in enumerate(values):
        if charge is not None:
            charge()
        if checkpoint is not None and index % 32 == 0:
            checkpoint()
        yield value


def _integer(value: Any, *, nonnegative: bool = True) -> int | None:
    if type(value) is not int or (nonnegative and value < 0):
        return None
    try:
        return value if math.isfinite(value) else None
    except OverflowError:
        return None


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        return float(value) if math.isfinite(value) else None
    except OverflowError:
        return None


def _ratio(value: Any, denominator: Any, scale: float = 1.0) -> float | None:
    if value is None or denominator is None or denominator <= 0:
        return None
    try:
        return _finite(value / denominator * scale)
    except (ValueError, OverflowError, ZeroDivisionError):
        return None


def _moment(value: Any) -> datetime | None:
    if not isinstance(value, str) or "T" not in value:
        return None
    try:
        return parse_timestamp(value).astimezone(UTC)
    except (TypeError, ValueError, OverflowError):
        return None


def _stamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _key(value: Any) -> str | None:
    return _stamp(moment) if (moment := _moment(value)) is not None else None


def _hash(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def _unique(items: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _symbol(value: Any) -> str:
    return commodity_symbol(value) if isinstance(value, str) else ""


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _reject_constant(value: str) -> Any:
    raise ValueError("non-JSON constant")


def _unique_members(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    output = {}
    for key, value in pairs:
        if key in output:
            raise ValueError("duplicate JSON member")
        output[key] = value
    return output


def _safe_json(value: Any) -> Any:
    """Keep facts serialisable without turning an invalid number into zero."""
    if isinstance(value, Mapping):
        return {key: _safe_json(item) for key, item in value.items() if isinstance(key, str)}
    if isinstance(value, list | tuple):
        return [_safe_json(item) for item in value]
    if value is None or isinstance(value, str | bool):
        return value
    if isinstance(value, int | float):
        return value if _finite(value) is not None else None
    return None


def _profile(data: Mapping[str, Any], event_id: int, at: str) -> dict[str, Any]:
    modules = []
    for module in data.get("Modules", []) if isinstance(data.get("Modules"), list) else []:
        if not isinstance(module, dict):
            continue
        item = module.get("Item")
        if isinstance(item, str) and any(
            part in item.lower() for part in ("hyperdrive", "fsd", "fueltank", "fuelscoop", "engine", "cargorack")
        ):
            engineering = module.get("Engineering")
            modules.append(
                {
                    "slot": module.get("Slot"),
                    "item": item,
                    "engineering": _safe_json(engineering) if isinstance(engineering, dict) else None,
                }
            )
    ship_id = _integer(data.get("ShipID"))
    capacity = _integer(data.get("CargoCapacity"))
    jump_range = _finite(data.get("MaxJumpRange"))
    technical = {
        "ship": data.get("Ship") if isinstance(data.get("Ship"), str) else None,
        "capacity": capacity,
        "maximum_jump_range": jump_range,
        "unladen_mass": _finite(data.get("UnladenMass")),
        "modules": modules,
    }
    return {
        "ship_id": ship_id,
        "ship": data.get("Ship") if isinstance(data.get("Ship"), str) else None,
        "ship_name": _text(data.get("ShipName")),
        "ship_ident": _text(data.get("ShipIdent")),
        "loadout_event_id": event_id,
        "loadout_at": at,
        "cargo_capacity": capacity,
        "maximum_jump_range": jump_range,
        "travel_signature": _hash(technical) if modules else None,
    }


def _events(
    rows: Iterable[Mapping[str, Any]],
    budget: ReadBudget,
    coverage: dict[str, Any],
    *,
    received_seeds=None,
    checkpoint=None,
) -> list[dict[str, Any]]:
    result, used, seen, count, seeds = [], 0, set(), 0, 0
    for row in _cooperative(rows, checkpoint):
        row = dict(row)
        if received_seeds is not None and row.get("_context_seed") is True:
            received_seeds.add(_integer(row.get("event_id")))
        seeded = row.pop("_context_seed", False) is True
        if (seeded and seeds >= 5) or (not seeded and count >= budget.max_events):
            coverage["reasons"].append("event_limit")
            break
        seeds += int(seeded)
        count += int(not seeded)
        event_id = _integer(row.get("event_id"))
        at = _key(row.get("timestamp"))
        event = row.get("event")
        if event_id is None or at is None or not isinstance(event, str):
            coverage["reasons"].append("invalid_event_metadata")
            continue
        if at > coverage["end"] or (at < coverage["start"] and not seeded):
            continue
        if event_id in seen:
            coverage["reasons"].append("duplicate_event_identity")
            continue
        seen.add(event_id)
        payload = row.get("payload", row)
        try:
            size = (
                len(payload.encode())
                if isinstance(payload, str)
                else len(json.dumps(payload, allow_nan=False).encode())
            )
            if size > budget.max_payload_bytes or size > budget.max_total_payload_bytes - used:
                coverage["reasons"].append("payload_budget_exceeded")
                payload = {}
            else:
                used += size
                payload = (
                    json.loads(payload, parse_constant=_reject_constant, object_pairs_hook=_unique_members)
                    if isinstance(payload, str)
                    else payload
                )
            if not isinstance(payload, dict):
                raise ValueError("invalid payload")
        except (ValueError, TypeError, OverflowError, RecursionError):
            coverage["reasons"].append("invalid_payload")
            payload = {}
        result.append({**row, "event_id": event_id, "timestamp": at, "payload": payload})
    coverage["payload_bytes"] = used
    result.sort(key=lambda row: (row["timestamp"], row["event_id"]))
    return result


def _cargo(
    data: Mapping[str, Any], hold: Mapping[str, int] | None = None, *, capacity: int | None = None
) -> dict[str, int] | None:
    """Read an inventory or corroborate a native Ship cargo notification."""
    inventory = data.get("Inventory")
    total = _integer(data.get("Count"))
    if capacity is not None and total is not None and total > capacity:
        return None
    if "Inventory" not in data:
        if total == 0:
            return {}
        if data.get("Vessel") == "Ship" and total is not None and hold is not None and sum(hold.values()) == total:
            return dict(hold)
        return None
    if not isinstance(inventory, list) or ("Count" in data and total is None):
        return None
    result = {}
    for entry in inventory:
        if not isinstance(entry, dict) or not isinstance(entry.get("Name"), str):
            return None
        count = _integer(entry.get("Count"))
        if count is None:
            return None
        key = _symbol(entry["Name"])
        if not key:
            return None
        result[key] = result.get(key, 0) + count
    measured = sum(result.values())
    if (total is not None and measured != total) or (capacity is not None and measured > capacity):
        return None
    return {key: count for key, count in result.items() if count}


def _trade_cargo_delta(event, data):
    key = _symbol(data.get("Type"))
    if event == "PowerplayDeliver" and power_goods.delivery_symbol(data.get("Type")):
        # A competing merit source, but nothing left the ship's cargo hold.
        return key, 0
    count = _integer(data.get("Count"))
    if not key or count is None:
        return key, None
    return key, count if event in ("PowerplayCollect", "MarketBuy") else -count


def _move_stock(hold, key, delta, capacity):
    """Update a known hold. An unsupported movement cannot establish an inventory."""
    if hold is None or delta is None:
        return None
    remaining = hold.get(key, 0) + delta
    if remaining < 0 or (capacity is not None and delta > 0 and sum(hold.values()) + delta > capacity):
        return None
    if remaining:
        hold[key] = remaining
    else:
        hold.pop(key, None)
    return hold


def _ordered_cargo_events(events, current_stock):
    """Order tied cargo events from physical evidence. Row identities do not establish their sequence."""
    for _at, bucket in groupby(events, key=lambda row: row["timestamp"]):
        rows = list(bucket)
        if len(rows) < 2 or not any(row["event"] in _POWER_CARGO for row in rows):
            yield from rows
            continue
        pair = [row for row in rows if row["event"] != "PowerplayMerits"]
        snapshots = [row for row in pair if row["event"] == "Cargo" and row["payload"].get("Vessel") in (None, "Ship")]
        changes = [row for row in pair if row["event"] in (*_POWER_CARGO, "MarketBuy", "MarketSell")]
        if len(snapshots) + len(changes) < 2:
            yield from rows
            continue
        hold, capacity = current_stock()
        order = None
        if len(pair) == 2 and hold is not None:
            if snapshots and changes:
                snapshot, movement = snapshots[0], changes[0]
                key, delta = _trade_cargo_delta(movement["event"], movement["payload"])
                after = _move_stock(dict(hold), key, delta, capacity)
                total = _integer(snapshot["payload"].get("Count"))
                if after is not None:
                    if total == sum(hold.values()):
                        order = (snapshot, movement)
                    elif total == sum(after.values()):
                        order = (movement, snapshot)
            elif len(changes) == 2:
                # Distinct goods commute within capacity. A receipt concerning the same
                # good still disqualifies its market origin in both chronological readers.
                for trial in (changes, list(reversed(changes))):
                    stock = dict(hold)
                    for movement in trial:
                        key, delta = _trade_cargo_delta(movement["event"], movement["payload"])
                        stock = _move_stock(stock, key, delta, capacity)
                    if stock is not None:
                        order = trial
                        break
        if order is None:
            yield from ({**row, "_unknown_cargo_order": True} for row in rows)
        else:
            ordered = iter(order)
            for row in rows:
                yield row if row["event"] == "PowerplayMerits" else next(ordered)


def _contexts(events: list[dict[str, Any]], *, checkpoint=None) -> tuple[dict[int, dict[str, Any]], dict[str, Any]]:
    # A database identity does not order two physical movements at the same native time.
    coincident_power_goods = {}
    for row in _cooperative(events, checkpoint):
        if row["event"] in _POWER_CARGO:
            key, delta = _trade_cargo_delta(row["event"], row["payload"])
            if delta != 0:
                coincident_power_goods.setdefault(row["timestamp"], set()).add(key)
    profile, hold, buys, sale_context = {}, None, {}, {}
    market, address, carrier, power, rank, station = None, None, None, None, None, None
    ship_id = None

    def current_stock():
        # The previous timestamp can establish a different ship or inventory.
        return hold, profile.get("cargo_capacity")

    for row in _ordered_cargo_events(_cooperative(events, checkpoint), current_stock):
        data, event, at = row["payload"], row["event"], row["timestamp"]
        if row.get("_unknown_cargo_order"):
            hold, buys = None, {}
        if row.get("system_address") is not None:
            address = row["system_address"]
        if event in {"LoadGame", "ShipyardSwap", "ShipyardNew"}:
            ship_id = _integer(data.get("ShipID"))
            profile, hold, buys = {}, None, {}
        elif event == "Loadout":
            received = _profile(data, row["event_id"], at)
            if ship_id is None or received["ship_id"] == ship_id:
                profile, ship_id = received, received["ship_id"]
            else:
                profile = {}
        elif event in {"Location", "FSDJump"}:
            address = _integer(data.get("SystemAddress")) or address
            market, carrier = None, None
            station = None
        elif event == "Docked":
            market = _integer(data.get("MarketID")) or _integer(row.get("market_id"))
            station_type = data.get("StationType")
            station = data.get("StationName") if isinstance(data.get("StationName"), str) else None
            carrier = (
                classify_station(
                    station_type,
                    data.get("StationName") if isinstance(data.get("StationName"), str) else None,
                    market_id=market,
                )[0]
                if isinstance(station_type, str)
                else None
            )
        elif event == "Undocked":
            market, carrier = None, None
            station = None
        elif event == "Powerplay":
            power = data.get("Power") if isinstance(data.get("Power"), str) else power
            rank = _integer(data.get("Rank"))
        elif event == "PowerplayRank":
            rank = _integer(data.get("Rank"))
        elif event == "Cargo":
            if data.get("Vessel") == "SRV":
                continue
            vessel = data.get("Vessel")
            received = (
                _cargo(data, hold, capacity=profile.get("cargo_capacity"))
                if vessel in (None, "Ship") and not row.get("_unknown_cargo_order")
                else None
            )
            if received is None or received != hold:
                buys = {}
            hold = received
            if hold == {}:
                buys = {}
        elif event in _POWER_CARGO:
            key, delta = _trade_cargo_delta(event, data)
            hold = _move_stock(hold, key, delta, profile.get("cargo_capacity"))
            if hold is None:
                buys = {}
            elif delta:
                buys.pop(key, None)
        elif event == "ColonisationContribution":
            for key, quantity in construction_delivery(data).items():
                hold = _move_stock(hold, key, -quantity, profile.get("cargo_capacity"))
                buys.pop(key, None)
        elif event in {"CargoTransfer", "CollectCargo", "MiningRefined", "EjectCargo", "Died", "Shutdown"}:
            hold, buys = None, {}
        elif event == "MarketBuy":
            commodity = _symbol(data.get("Type"))
            quantity = _integer(data.get("Count"))
            concurrent = coincident_power_goods.get(at, ())
            if commodity and quantity is not None:
                buys.setdefault(commodity, []).append(
                    {
                        "event_id": row["event_id"],
                        "at": at,
                        "quantity": quantity,
                        "market_id": _integer(data.get("MarketID")) or market,
                        "station": station,
                        "system_address": address,
                        "from_carrier": carrier,
                        "stolen": data.get("StolenGoods") if type(data.get("StolenGoods")) is bool else None,
                        "initial_known": hold is not None
                        and hold.get(commodity, 0) == 0
                        and commodity not in concurrent
                        and "" not in concurrent,
                    }
                )
                if hold is not None:
                    hold = _move_stock(hold, commodity, quantity, profile.get("cargo_capacity"))
                    if hold is None:
                        buys = {}
        elif event == "MarketSell":
            commodity = _symbol(data.get("Type"))
            quantity = _integer(data.get("Count"))
            concurrent = coincident_power_goods.get(at, ())
            candidates = [] if commodity in concurrent or "" in concurrent else buys.get(commodity, [])
            purchase = (
                candidates[0]
                if len(candidates) == 1 and candidates[0]["initial_known"] and quantity == candidates[0]["quantity"]
                else None
            )
            sale_context[row["event_id"]] = {
                "profile": dict(profile),
                "purchase": purchase,
                "player_power": power,
                "rank": rank,
                "ship_id": ship_id,
                "station": station,
                "sale_market_id": market,
                "sale_carrier": carrier
                if carrier is not False or (isinstance(station_type, str) and station_type.strip())
                else None,
                "sale_legal": market_law.sale_legality(data, at),
            }
            buys.pop(commodity, None)
            if hold is not None and quantity is not None:
                hold = _move_stock(hold, commodity, -quantity, profile.get("cargo_capacity"))
                if hold is None:
                    buys = {}
        elif event == "Synthesis":
            profile = {**profile, "travel_signature": None}
    return sale_context, {
        **profile,
        "ship_id": ship_id,
        "hold": hold,
        "player_power": power,
        "rank": rank,
        "system_address": address,
        "unknowns": [] if profile else ["current_loadout_unknown"],
    }


def _travel_timing(events: list[dict[str, Any]], *, checkpoint=None) -> dict[str, Any]:
    """Summarise received travel and purchase stops without requiring a sale cycle.

    Only consecutive jumps in a native configuration qualify. A purchase handling
    sample starts at Docked and ends at Undocked; missing boundaries stay unknown.
    The sample includes incidental time and never estimates a replenishment rule.
    """
    loadout = last_jump = dock = None
    signatures = {}
    intervals: dict[int, list[float]] = {}
    purchases: dict[str, int] = {}
    acquisitions = []
    for row in _cooperative(events, checkpoint):
        event, data = row["event"], row["payload"]
        if event in INTERRUPTIONS or event in {"Loadout", "Synthesis"}:
            loadout = row["event_id"] if event == "Loadout" else None
            if loadout is not None:
                signatures[loadout] = _profile(data, loadout, row["timestamp"])["travel_signature"]
            last_jump = dock = None
            purchases = {}
        elif event == "FSDJump":
            if last_jump is not None and loadout is not None:
                seconds = (_moment(row["timestamp"]) - _moment(last_jump["timestamp"])).total_seconds()
                if seconds > 0:
                    intervals.setdefault(loadout, []).append(seconds)
            last_jump, dock, purchases = row, None, {}
        elif event == "Docked":
            dock, last_jump, purchases = row, None, {}
        elif event == "MarketBuy" and dock is not None:
            market = _integer(dock["payload"].get("MarketID"))
            if market is not None and data.get("MarketID", market) == market:
                key, quantity = _symbol(data.get("Type")), _integer(data.get("Count"))
                if key and quantity is not None:
                    purchases[key] = purchases.get(key, 0) + quantity
        elif event == "Undocked":
            market = _integer(dock["payload"].get("MarketID")) if dock is not None else None
            if market and loadout is not None and _integer(data.get("MarketID", market)) == market:
                seconds = (_moment(row["timestamp"]) - _moment(dock["timestamp"])).total_seconds()
                if seconds > 0:
                    for key, quantity in purchases.items():
                        acquisitions.append(
                            {
                                "loadout_event_id": loadout,
                                "travel_signature": signatures.get(loadout),
                                "market_id": market,
                                "commodity": key,
                                "quantity": quantity,
                                "seconds": seconds,
                                "start_at": dock["timestamp"],
                                "end_at": row["timestamp"],
                                "source_refs": [dock["event_id"], row["event_id"]],
                            }
                        )
            dock, last_jump, purchases = None, None, {}
    return {
        "configurations": [
            {
                "loadout_event_id": key,
                "travel_signature": signatures.get(key),
                "jump_seconds": median(values),
                "jump_sample_count": len(values),
            }
            for key, values in list(intervals.items())[-256:]
        ],
        "acquisitions": acquisitions[-256:],
        "incidental_time_included": True,
    }


def _rarity(value: Any) -> dict[str, Any]:
    if hasattr(value, "__dataclass_fields__"):
        value = asdict(value)
    value = value if isinstance(value, dict) else {}
    return {
        "value": value.get("value") if type(value.get("value")) is bool else None,
        "status": value.get("status") if isinstance(value.get("status"), str) else "unavailable",
        "relation": value.get("relation") if isinstance(value.get("relation"), str) else "unavailable",
        "observed_at": _key(value.get("observed_at")),
        "snapshot_ids": [_integer(item) for item in value.get("snapshot_ids", ()) if _integer(item) is not None]
        if isinstance(value.get("snapshot_ids", ()), list | tuple)
        else [],
        "sha256s": [item for item in value.get("sha256s", ()) if isinstance(item, str)]
        if isinstance(value.get("sha256s", ()), list | tuple)
        else [],
        "observations": _safe_json(value.get("observations", [])),
        "reason": value.get("reason") if isinstance(value.get("reason"), str) else "",
    }


def _lots(sales, rarity, contexts, events, address, budget, coverage, rules, *, received_sales=None, checkpoint=None):
    output, seen, payments = [], set(), {}
    by_event = {row["event_id"]: row for row in _cooperative(events, checkpoint)}
    candidate_times = {}
    for row in _cooperative(events, checkpoint):
        if row["event"] in CONCURRENT or row["event"] in {"MarketSell", "ShipTargeted"}:
            candidate_times.setdefault(row["event"], []).append(row["timestamp"])
    for count, source in enumerate(_cooperative(sales, checkpoint)):
        if count >= budget.max_sales:
            coverage["reasons"].append("sale_limit")
            break
        source = asdict(source) if isinstance(source, MarketSaleFact) else dict(source)
        if received_sales is not None:
            received_sales.append(deepcopy(source))
        if source.get("system_address") != address:
            continue
        event_id = _integer(source.get("event_id"))
        at = _key(source.get("native_sold_at") or source.get("sold_at"))
        if event_id is None or at is None or event_id in seen:
            coverage["reasons"].append("invalid_or_duplicate_sale_identity")
            continue
        seen.add(event_id)
        if not coverage["start"] <= at <= coverage["end"]:
            continue
        commodity = _symbol(source.get("commodity"))
        proof = _rarity(rarity.get(event_id, source.get("rarity")))
        if proof["value"] is False:
            continue
        quantity = _integer(source.get("tons"))
        merits = _integer(source.get("merits"))
        payment_id = _integer(source.get("merits_event_id"))
        context = contexts.get(event_id, {})
        purchase = context.get("purchase") or {}
        reasons = ["payment_branch_not_exclusive", "squadron_bonus_unknown"]
        if proof["value"] is not True:
            reasons.append("rarity_unknown")
        if proof["status"] in {"budget_exhausted", "invalid", "conflict"}:
            reasons.append("rarity_" + proof["status"])
        if proof["relation"] == "after":
            reasons.append("rarity_observed_after")
        if not purchase:
            reasons.append("origin_unknown")
        elif purchase.get("system_address") == address:
            reasons.append("origin_same_system")
        if purchase.get("stolen") is True:
            reasons.append("illegal_cargo")
        if purchase.get("from_carrier") is not False:
            reasons.append("from_carrier" if purchase.get("from_carrier") else "carrier_origin_unknown")
        if merits is None or payment_id is None:
            reasons.append("payment_unmeasured")
            merits = None
        payment = by_event.get(payment_id)
        if payment and _integer(payment["payload"].get("MeritsGained")) is None:
            reasons.append("invalid_payment_notification")
            merits = None
        if payment_id is not None and payment is None:
            reasons.append("payment_notification_outside_window")
        # The pairing owner's amount is preserved. Nearby competitors only qualify it.
        if payment:
            moment = _moment(payment["timestamp"])
            windows = rules.verification
            competing = False
            for kind, instants in candidate_times.items():
                follow = (
                    windows.merits_pairing_seconds
                    if kind == "MarketSell"
                    else max(windows.bounty_pairing_seconds, windows.bounty_fallback_seconds)
                    if kind in {"Bounty", "FactionKillBond", "CapShipBond"}
                    else max(windows.donation_merits_follow_seconds, windows.handin_follow_seconds)
                    if kind == "MissionCompleted"
                    else windows.handin_follow_seconds
                )
                lead = windows.donation_merits_lead_seconds if kind == "MissionCompleted" else 0
                low, high = _stamp(moment - timedelta(seconds=follow)), _stamp(moment + timedelta(seconds=lead))
                count = bisect_right(instants, high) - bisect_left(instants, low)
                if kind == "MarketSell" and low <= at <= high:
                    count -= 1
                competing |= count > 0
            if competing:
                reasons.append("concurrent_payment_sources")
        profile = context.get("profile") or {}
        lot = {
            "sale_event_id": event_id,
            "merits_event_id": payment_id,
            "sold_at": at,
            "derived_sold_at": _key(source.get("sold_at")),
            "timestamp_source": "journal" if source.get("native_sold_at") is not None else "provided",
            "commodity": commodity,
            "market_id": _integer(source.get("market_id")),
            "source_market_id": purchase.get("market_id"),
            "source_station": purchase.get("station"),
            "sale_station": source.get("station_name")
            if isinstance(source.get("station_name"), str)
            else context.get("station"),
            "source_system_address": purchase.get("system_address"),
            "purchase_event_id": purchase.get("event_id"),
            "quantity": quantity,
            "sale_credits": _integer(source.get("total_sale")),
            "unit_price": _ratio(_integer(source.get("total_sale")), quantity),
            "avg_price_paid": _integer(source.get("avg_price_paid")),
            "merits": merits,
            "observed_merits_per_ton": _ratio(merits, quantity),
            "rarity": proof,
            "context": {
                "ship": profile.get("ship"),
                "ship_name": profile.get("ship_name"),
                "ship_ident": profile.get("ship_ident"),
                "ship_id": context.get("ship_id"),
                "travel_signature": profile.get("travel_signature"),
                "loadout_at": profile.get("loadout_at"),
                "loadout_event_id": profile.get("loadout_event_id"),
                "cargo_capacity": profile.get("cargo_capacity"),
                "maximum_jump_range": profile.get("maximum_jump_range"),
                "effect": _text(source.get("pp_activity", source.get("target"))),
                "target_power": _text(source.get("controlling_power")),
                "state": _text(source.get("powerplay_state")),
                "player_power": context.get("player_power"),
                "rank": context.get("rank"),
                "origin_same_system": purchase.get("system_address") == address if purchase else None,
            },
            "limitations": _unique(reasons),
        }
        native = by_event.get(event_id) or {}
        payload = native.get("payload") or {}
        native_price = _integer(payload.get("SellPrice"))
        native_count = _integer(payload.get("Count"))
        if (
            native.get("event") == "MarketSell"
            and lot["timestamp_source"] == "journal"
            and context.get("sale_carrier") is False
            and context.get("sale_legal") is True
            and lot["market_id"] is not None
            and lot["market_id"] == context.get("sale_market_id") == _integer(payload.get("MarketID"))
            and commodity == _symbol(payload.get("Type"))
            and native_price is not None
            and native_price > 0
            and native_count is not None
            and native_count > 0
            and native_count == quantity
            and _integer(payload.get("TotalSale")) == native_price * native_count == lot["sale_credits"]
            and _key(native.get("timestamp")) == at
        ):
            lot["native_sale_quote"] = {
                "commodity": commodity,
                "market_id": lot["market_id"],
                "price": native_price,
                "observed_at": at,
                "source": "native_personal_sale",
                "sale_event_id": event_id,
            }
        output.append(lot)
        if payment_id is not None:
            payments.setdefault(payment_id, []).append(lot)
    for values in payments.values():
        if len(values) > 1:
            conflict = len({lot["merits"] for lot in values if lot["merits"] is not None}) > 1
            for lot in values:
                lot["limitations"].append("shared_payment_identity")
                if conflict:
                    lot["limitations"].append("payment_identity_conflict")
    output.sort(key=lambda lot: (lot["sold_at"], lot["sale_event_id"]))
    return output


def _cycle_key(lot):
    """Keep economic and travel conditions separate from proof qualifications.

    Current rare-payment rules do not use the player's numerical rank. Effects
    that can change the applicable payment remain part of this context.
    """
    return (
        lot["commodity"],
        lot["source_market_id"],
        lot["market_id"],
        lot["quantity"],
        lot["unit_price"],
        lot["avg_price_paid"],
        tuple(
            lot["context"].get(key)
            for key in ("ship_id", "travel_signature", "effect", "target_power", "state", "player_power")
        ),
    )


def _group_key(lot):
    """Keep unknown or conflicting evidence out of a fully received subtotal."""
    material = {
        "payment_unmeasured",
        "invalid_payment_notification",
        "shared_payment_identity",
        "payment_identity_conflict",
        "from_carrier",
        "carrier_origin_unknown",
        "illegal_cargo",
        "origin_unknown",
        "origin_same_system",
    }
    return (
        *_cycle_key(lot),
        lot["rarity"]["value"],
        lot["rarity"]["status"] if lot["rarity"]["status"] in {"conflict", "invalid", "budget_exhausted"} else None,
        tuple(sorted(material.intersection(lot["limitations"]))),
    )


def _cycles(lots, events, budget, coverage, *, checkpoint=None):
    previous, cycles, links = {}, [], 0
    positions = {row["event_id"]: index for index, row in enumerate(_cooperative(events, checkpoint))}
    for lot in _cooperative(lots, checkpoint):
        key = (lot["commodity"], lot["market_id"])
        before = previous.get(key)
        previous[key] = lot
        if before is None:
            continue
        if len(cycles) >= budget.max_cycles:
            coverage["reasons"].append("cycle_limit")
            break
        start, end = positions.get(before["sale_event_id"]), positions.get(lot["sale_event_id"])
        reasons = []
        size = end - start if start is not None and end is not None and start < end else 0
        if size > budget.max_provenance_links - links:
            coverage["reasons"].append("provenance_limit")
            break
        segment = events[start + 1 : end + 1] if size else []
        links += len(segment)
        if not segment:
            reasons.append("cycle_events_missing")
        if _cycle_key(before) != _cycle_key(lot):
            reasons.append("cycle_context_changed")
        if any(row["event"] in INTERRUPTIONS for row in _cooperative(segment, checkpoint)):
            reasons.append("cycle_interrupted")
        if any(
            row["event"] in {"Synthesis", "JoinedSquadron", "SquadronStartup", "SquadronStatus", "LeftSquadron"}
            or (
                row["event"] == "Loadout"
                and _profile(row["payload"], row["event_id"], row["timestamp"])["travel_signature"]
                != lot["context"]["travel_signature"]
            )
            for row in _cooperative(segment, checkpoint)
        ):
            reasons.append("cycle_context_changed")
        purchase = next(
            (row for row in _cooperative(segment, checkpoint) if row["event_id"] == lot["purchase_event_id"]), None
        )
        if purchase is None or lot["source_market_id"] is None or lot["source_market_id"] == lot["market_id"]:
            reasons.append("cycle_origin_unknown")
        source_dock = any(
            row["event"] == "Docked"
            and row["payload"].get("MarketID") == lot["source_market_id"]
            and (purchase is None or row["timestamp"] <= purchase["timestamp"])
            for row in _cooperative(segment, checkpoint)
        )
        destination_dock = any(
            row["event"] == "Docked"
            and row["payload"].get("MarketID") == lot["market_id"]
            and (purchase is None or row["timestamp"] >= purchase["timestamp"])
            for row in _cooperative(segment, checkpoint)
        )
        if not source_dock or not destination_dock:
            reasons.append("cycle_docking_missing")
        seconds = (_moment(lot["sold_at"]) - _moment(before["sold_at"])).total_seconds()
        if seconds <= 0:
            reasons.append("invalid_duration")
        if "concurrent_payment_sources" in lot["limitations"]:
            reasons.append("concurrent_payment_sources")
        cycles.append(
            {
                "start_sale_event_id": before["sale_event_id"],
                "end_sale_event_id": lot["sale_event_id"],
                "started_at": before["sold_at"],
                "ended_at": lot["sold_at"],
                "anchor": "sale_to_sale",
                "seconds": seconds,
                "quantity": lot["quantity"],
                "merits": lot["merits"],
                "complete": not reasons,
                "source_refs": [row["event_id"] for row in _cooperative(segment, checkpoint)],
                "limitations": _unique([*reasons, *lot["limitations"], "incidental_time_included"]),
            }
        )
    coverage["provenance_links"] = links
    return cycles


def _groups(lots, cycles, *, checkpoint=None):
    grouped = {}
    cycle_map = {cycle["end_sale_event_id"]: cycle for cycle in cycles}
    for lot in _cooperative(lots, checkpoint):
        grouped.setdefault(_group_key(lot), []).append(lot)
    output = []
    for key, values in _cooperative(grouped.items(), checkpoint):
        first = values[0]
        complete = [
            cycle_map[value["sale_event_id"]]
            for value in values
            if value["sale_event_id"] in cycle_map and cycle_map[value["sale_event_id"]]["complete"]
        ]
        payments: dict[int, set[int]] = {}
        for value in values:
            if (
                value["merits"] is not None
                and value["merits_event_id"] is not None
                and "payment_identity_conflict" not in value["limitations"]
            ):
                payments.setdefault(value["merits_event_id"], set()).add(value["merits"])
        conflicts = any(len(amounts) > 1 for amounts in payments.values()) or any(
            "payment_identity_conflict" in value["limitations"] for value in values
        )
        paid = [next(iter(amounts)) for amounts in payments.values() if len(amounts) == 1]
        known = len(paid) == len(values) and not any(
            "shared_payment_identity" in value["limitations"] for value in values
        )
        lot_rate_known = known and all("concurrent_payment_sources" not in value["limitations"] for value in values)
        cycle_known = complete and all(cycle["merits"] is not None for cycle in complete) and known
        seconds = sum(cycle["seconds"] for cycle in complete)
        cycle_merits = sum(cycle["merits"] for cycle in complete) if cycle_known else None
        rates = [_ratio(cycle["merits"], cycle["seconds"], 3600) for cycle in complete] if cycle_known else []
        observed_rate = _ratio(cycle_merits, seconds, 3600)
        reasons = _unique(reason for value in values for reason in value["limitations"])
        if conflicts:
            reasons.append("payment_identity_conflict")
        if not known:
            reasons.append("payment_total_incomplete")
        if cycle_known and (observed_rate is None or any(rate is None for rate in rates)):
            reasons.append("numeric_result_unrepresentable")
        output.append(
            {
                "group_id": _hash(key),
                "commodity": first["commodity"],
                "source_market_id": first["source_market_id"],
                "sale_market_id": first["market_id"],
                "source_station": first["source_station"],
                "sale_station": first["sale_station"],
                "ship_id": first["context"]["ship_id"],
                "travel_signature": first["context"]["travel_signature"],
                "effect": first["context"]["effect"],
                "power": first["context"]["player_power"],
                "context": first["context"],
                "quantity": first["quantity"],
                "unit_price": first["unit_price"],
                "avg_price_paid": first["avg_price_paid"],
                "lot_count": len(values),
                "cycle_count": len(complete),
                "first_at": values[0]["sold_at"],
                "last_at": values[-1]["sold_at"],
                "observed_merits_per_lot": _ratio(sum(paid), len(values)) if lot_rate_known else None,
                "observed_merits_per_ton": _ratio(sum(paid), sum(value["quantity"] or 0 for value in values))
                if lot_rate_known
                else None,
                "recorded_merits": sum(paid),
                "known_payment_count": len(paid),
                "complete_seconds": seconds,
                "complete_cycle_merits": cycle_merits,
                "observed_merits_per_hour": observed_rate,
                "observed_hour_range": [min(rates), max(rates)]
                if rates and all(rate is not None for rate in rates)
                else None,
                "rarity_status": first["rarity"],
                "payment_status": "assigned_nonexclusive" if known else "incomplete",
                "sale_event_ids": [value["sale_event_id"] for value in values],
                "source_loadout_ids": list(dict.fromkeys(value["context"].get("loadout_event_id") for value in values)),
                "limitations": reasons,
            }
        )
    return sorted(output, key=lambda group: (group["last_at"], group["group_id"]), reverse=True)


def _proposal(groups, current, eligibility, coverage):
    result = {
        "status": "incomplete",
        "group_id": None,
        "quantity": None,
        "duration_s": None,
        "merits": None,
        "merits_per_hour": None,
        "sale_credits": None,
        "evidence_kind": "none",
        "assumptions": [],
        "reasons": [],
    }
    if groups:
        group = groups[0]
        result.update(group_id=group["group_id"], quantity=group["quantity"], evidence_kind="observed_reference")
    if eligibility["status"] == "blocked":
        return {**result, "status": "blocked", "reasons": eligibility["reasons"]}
    if not groups:
        return {**result, "reasons": ["no_local_observations"]}
    reasons = [*eligibility["reasons"]]
    if not coverage["complete"]:
        reasons.append("coverage_incomplete")
    if not current.get("travel_signature") or not group["travel_signature"]:
        reasons.append("current_loadout_unknown")
    elif current["travel_signature"] != group["travel_signature"] or current.get("ship_id") != group["ship_id"]:
        reasons.append("ship_context_changed")
    capacity = _integer(current.get("cargo_capacity"))
    if capacity is None:
        reasons.append("capacity_unknown")
    elif group["quantity"] is None or capacity < group["quantity"]:
        reasons.append("lot_exceeds_capacity")
    for name in ("effect", "target_power", "state", "player_power"):
        observed, present = group["context"].get(name), current.get(name)
        if observed is not None and present is not None and observed != present:
            reasons.append("payment_context_changed")
        elif observed is None or present is None:
            result["assumptions"].append("same_" + name)
    if not group["cycle_count"] or group["observed_merits_per_hour"] is None:
        reasons.append("complete_cycle_rate_unknown")
    if group["payment_status"] == "incomplete":
        reasons.append("payment_total_incomplete")
    if "from_carrier" in group["limitations"]:
        reasons.append("from_carrier")
    if group["context"].get("origin_same_system") is True:
        reasons.append("origin_same_system")
    if "illegal_cargo" in group["limitations"]:
        reasons.append("illegal_cargo")
    if "rarity_conflict" in group["limitations"]:
        reasons.append("rarity_conflict")
    for name in (
        "rarity_unknown",
        "rarity_observed_after",
        "origin_unknown",
        "carrier_origin_unknown",
        "concurrent_payment_sources",
        "payment_branch_not_exclusive",
        "squadron_bonus_unknown",
    ):
        if name in group["limitations"]:
            result["assumptions"].append(name)
    result["reasons"] = _unique(reasons)
    material = {
        "coverage_incomplete",
        "current_loadout_unknown",
        "ship_context_changed",
        "capacity_unknown",
        "lot_exceeds_capacity",
        "payment_context_changed",
        "complete_cycle_rate_unknown",
        "payment_total_incomplete",
        "from_carrier",
        "origin_same_system",
        "illegal_cargo",
        "rarity_conflict",
        "activity_rule_unavailable",
        "rare_activity_eligibility_unknown",
        "powerplay_context_unknown",
    }
    if not material.intersection(reasons):
        result.update(
            status="conditional",
            duration_s=group["complete_seconds"] / group["cycle_count"],
            merits=_ratio(group["complete_cycle_merits"], group["cycle_count"]),
            merits_per_hour=group["observed_merits_per_hour"],
            sale_credits=_finite(group["quantity"] * group["unit_price"])
            if group["quantity"] is not None and group["unit_price"] is not None
            else None,
        )
        result["assumptions"].extend(
            ["same_lot_and_prices", "same_route_and_purchase_availability", "same_payment_conditions"]
        )
    elif {"lot_exceeds_capacity", "from_carrier", "origin_same_system", "illegal_cargo"}.intersection(reasons):
        result["status"] = "blocked"
    return result


BASKET_METHOD_VERSION = "rare_baskets_3"
BASKET_ID_VERSION = "rare_baskets_1"
_BASKET_EXCLUSIONS = (
    "basket_multiple_origins",
    "basket_multiple_purchases_same_commodity",
    "basket_purchase_after_sales_started",
)
_BASKET_PARTIAL = (
    "chronological_order_ambiguous",
    "basket_sale_exceeds_remainder",
    "basket_inventory_mismatch",
    "basket_cargo_provenance_interrupted",
    "basket_initial_absence_unproven",
    "initial_context_unqualified",
    "invalid_event_metadata",
    "invalid_or_duplicate_sale_identity",
    "duplicate_event_identity",
    "invalid_payload",
    "payload_budget_exceeded",
    "event_limit",
    "sale_limit",
    "provenance_limit",
    "context_seed_limit",
    "origin_unknown",
    "cycle_interrupted",
    "cycle_context_changed",
    "cycle_docking_missing",
    "cycle_events_missing",
    "history_clipped",
    "coverage_incomplete",
    "basket_quantity_remaining",
)
_BASKET_STRUCTURAL = frozenset(
    {
        "LoadGame",
        "ShipyardSwap",
        "ShipyardNew",
        "Loadout",
        "Cargo",
        "MarketBuy",
        "MarketSell",
        "Docked",
        "Undocked",
        "Location",
        "FSDJump",
        "Shutdown",
        "Died",
        "Synthesis",
    }
)
_BASKET_MUTATIONS = _POWER_CARGO | {
    "EjectCargo",
    "CollectCargo",
    "CargoTransfer",
    "MiningRefined",
    "ColonisationContribution",
}


@dataclass(frozen=True, slots=True)
class HistoryRouteMembership:
    admitted: bool
    reasons: tuple[str, ...]


def history_route_membership(packet: Mapping[str, Any], basket_id: str) -> HistoryRouteMembership:
    """Qualify emitted route members in RAM, independently of their quantities.

    This is a projection of the ledger's received identities, not another ledger
    or a completeness claim about payments, cargo allocation or a full circuit.
    """
    refuse = HistoryRouteMembership(False, ("history_membership_unqualified",))
    if not isinstance(packet, Mapping) or packet.get("method_version") != BASKET_METHOD_VERSION:
        return refuse
    coverage, baskets = packet.get("coverage"), packet.get("baskets")
    if not isinstance(coverage, Mapping) or not isinstance(baskets, list | tuple):
        return refuse
    if (
        coverage.get("complete") is not True
        or type(coverage.get("omitted_count")) is not int
        or coverage["omitted_count"]
    ):
        return HistoryRouteMembership(False, ("coverage_incomplete",))
    matches = [row for row in baskets if isinstance(row, Mapping) and row.get("basket_id") == basket_id]
    if not isinstance(basket_id, str) or not basket_id or len(matches) != 1:
        return refuse
    basket = matches[0]
    # The ledger's quantitative/cargo qualifications are not new port facts.
    # Capture, native metadata, order and explicit exclusions remain binding.
    quantity_only = {
        "basket_sale_exceeds_remainder",
        "basket_inventory_mismatch",
        "basket_cargo_provenance_interrupted",
        "basket_initial_absence_unproven",
        "initial_context_unqualified",
        "basket_quantity_remaining",
    }
    structural = set((*_BASKET_EXCLUSIONS, *_BASKET_PARTIAL)).difference(quantity_only)
    limitations = basket.get("limitations")
    if not isinstance(limitations, list | tuple) or any(not isinstance(item, str) for item in limitations):
        return refuse
    reasons = tuple(
        reason for reason in (*_BASKET_EXCLUSIONS, *_BASKET_PARTIAL) if reason in limitations and reason in structural
    )
    if reasons:
        return HistoryRouteMembership(False, reasons)
    origin, sale, lines = basket.get("origin_key"), basket.get("sale_key"), basket.get("lines")
    if (
        not isinstance(origin, list | tuple)
        or not isinstance(sale, list | tuple)
        or len(origin) != 2
        or len(sale) != 2
        or any(type(value) is not int or value <= 0 for value in (*origin, *sale))
        or origin[1] == sale[1]
        or not isinstance(lines, list | tuple)
        or not lines
    ):
        return HistoryRouteMembership(False, ("history_port_identity_unknown",))
    purchases, sales = basket.get("purchase_event_ids"), basket.get("sale_event_ids")
    if not isinstance(purchases, list | tuple) or not isinstance(sales, list | tuple):
        return refuse
    if any(type(value) is not int or value <= 0 for value in (*purchases, *sales)):
        return refuse
    if not purchases or not sales or len(set(purchases)) != len(purchases) or len(set(sales)) != len(sales):
        return refuse
    if set(purchases).intersection(sales):
        return refuse
    line_purchases, part_sales = [], []
    for line in lines:
        if (
            not isinstance(line, Mapping)
            or line.get("origin_key") not in (list(origin), tuple(origin))
            or type(line.get("purchase_event_id")) is not int
            or not isinstance(line.get("commodity"), str)
            or not line["commodity"]
            or not isinstance(line.get("sale_parts"), list | tuple)
        ):
            return refuse
        line_purchases.append(line["purchase_event_id"])
        for part in line["sale_parts"]:
            if not isinstance(part, Mapping) or type(part.get("sale_event_id")) is not int:
                return refuse
            part_sales.append(part["sale_event_id"])
    if (
        len(set(line_purchases)) != len(line_purchases)
        or len(set(part_sales)) != len(part_sales)
        or set(line_purchases) != set(purchases)
        or set(part_sales) != set(sales)
    ):
        return refuse
    return HistoryRouteMembership(True, ())


@dataclass(frozen=True, slots=True)
class HistoryTwoOriginRouteMembership:
    admitted: bool
    reasons: tuple[str, ...]
    ordered_purchase_event_ids: tuple[int, ...]


def _history_two_origin_basket_membership(basket: Mapping[str, Any]) -> HistoryTwoOriginRouteMembership:
    """Revalidate one received basket in RAM, without another ledger or capture.

    The seed factory shares this check so an old admission boolean or forged
    ordered IDs cannot replace the current members, references or chronology.
    """

    def refuse(reason: str = "history_membership_unqualified") -> HistoryTwoOriginRouteMembership:
        return HistoryTwoOriginRouteMembership(False, (reason,), ())

    if not isinstance(basket, Mapping) or not isinstance(basket.get("basket_id"), str) or not basket["basket_id"]:
        return refuse()
    lines = basket.get("lines")
    if (
        basket.get("origin_key") is not None
        or not isinstance(lines, list | tuple)
        or len(lines) != 2
        or any(not isinstance(line, Mapping) for line in lines)
    ):
        return refuse()
    sale = basket.get("sale_key")
    origins = [line.get("origin_key") for line in lines]
    if any(
        not isinstance(key, list | tuple) or len(key) != 2 or any(type(value) is not int or value <= 0 for value in key)
        for key in [*origins, sale]
    ):
        return refuse("history_port_identity_unknown")
    if len({key[1] for key in [*origins, sale]}) != 3:
        return refuse("history_port_identity_unknown")
    commodities = [line.get("commodity") for line in lines]
    if any(not isinstance(key, str) or not key or key != key.strip() for key in commodities):
        return refuse()
    if len(set(commodities)) != 2:
        return refuse()
    purchases, sales = basket.get("purchase_event_ids"), basket.get("sale_event_ids")
    if (
        not isinstance(purchases, list | tuple)
        or len(purchases) != 2
        or not isinstance(sales, list | tuple)
        or len(sales) < 2
        or any(type(value) is not int or value <= 0 for value in (*purchases, *sales))
        or len(set(purchases)) != 2
        or len(set(sales)) != len(sales)
        or set(purchases).intersection(sales)
    ):
        return refuse()
    limitations = basket.get("limitations")
    if not isinstance(limitations, list | tuple) or any(not isinstance(reason, str) for reason in limitations):
        return refuse()
    limitations = list(limitations)
    line_purchases, part_sales, purchase_times, sale_times = [], [], [], []
    for line in lines:
        identity, parts = line.get("purchase_event_id"), line.get("sale_parts")
        reasons = line.get("limitations")
        if (
            type(identity) is not int
            or identity <= 0
            or not isinstance(parts, list | tuple)
            or not parts
            or not isinstance(reasons, list | tuple)
            or any(not isinstance(reason, str) for reason in reasons)
        ):
            return refuse()
        limitations.extend(reasons)
        line_purchases.append(identity)
        purchase_times.append(_key(line.get("purchase_at")))
        for part in parts:
            if (
                not isinstance(part, Mapping)
                or type(part.get("sale_event_id")) is not int
                or part["sale_event_id"] <= 0
            ):
                return refuse()
            part_sales.append(part["sale_event_id"])
            sale_times.append(_key(part.get("sold_at")))
    if (
        len(set(line_purchases)) != 2
        or len(set(part_sales)) != len(part_sales)
        or set(line_purchases) != set(purchases)
        or set(part_sales) != set(sales)
    ):
        return refuse()
    # Quantities/payments do not establish or invalidate these native port facts.
    quantity_only = {
        "basket_sale_exceeds_remainder",
        "basket_inventory_mismatch",
        "basket_cargo_provenance_interrupted",
        "basket_initial_absence_unproven",
        "initial_context_unqualified",
        "basket_quantity_remaining",
    }
    order_reasons = {"chronological_order_ambiguous", "basket_purchase_after_sales_started"}
    structural = set((*_BASKET_EXCLUSIONS, *_BASKET_PARTIAL)).difference(quantity_only, order_reasons)
    reasons = tuple(
        reason for reason in (*_BASKET_EXCLUSIONS, *_BASKET_PARTIAL) if reason in limitations and reason in structural
    )
    if reasons:
        return HistoryTwoOriginRouteMembership(False, reasons, ())
    if any(moment is None for moment in [*purchase_times, *sale_times]):
        return refuse("history_order_unknown")
    first_sale = min(sale_times)
    if purchase_times[0] == purchase_times[1] or first_sale in purchase_times:
        return refuse("chronological_order_ambiguous")
    if max(purchase_times) > first_sale:
        return refuse("history_purchase_after_sale")
    if "chronological_order_ambiguous" in limitations:
        return refuse("chronological_order_ambiguous")
    if "basket_purchase_after_sales_started" in limitations:
        return refuse("basket_purchase_after_sales_started")
    ordered = tuple(
        identity for _, identity in sorted(zip(purchase_times, line_purchases, strict=True), key=lambda item: item[0])
    )
    return HistoryTwoOriginRouteMembership(True, (), ordered)


def history_two_origin_route_membership(packet: Mapping[str, Any], basket_id: str) -> HistoryTwoOriginRouteMembership:
    """Admit two native purchases and a sale fraction per member from one complete capture."""
    refuse = HistoryTwoOriginRouteMembership(False, ("history_membership_unqualified",), ())
    if not isinstance(packet, Mapping) or packet.get("method_version") != BASKET_METHOD_VERSION:
        return refuse
    coverage, baskets = packet.get("coverage"), packet.get("baskets")
    if not isinstance(coverage, Mapping) or not isinstance(baskets, list | tuple):
        return refuse
    if (
        coverage.get("complete") is not True
        or type(coverage.get("omitted_count")) is not int
        or coverage["omitted_count"]
    ):
        return HistoryTwoOriginRouteMembership(False, ("coverage_incomplete",), ())
    matches = [row for row in baskets if isinstance(row, Mapping) and row.get("basket_id") == basket_id]
    if not isinstance(basket_id, str) or not basket_id or len(matches) != 1:
        return refuse
    return _history_two_origin_basket_membership(matches[0])


def _basket_profile_reason(reference, current):
    fields = ("ship_id", "travel_signature")
    if any(profile.get(key) is None for profile in (reference, current) for key in fields):
        return "initial_context_unqualified"
    return "cycle_context_changed" if any(reference[key] != current[key] for key in fields) else None


def _basket_mutation_effect(row, keys):
    data = row["payload"]
    if row["event"] == "ColonisationContribution":
        delivery = construction_delivery(data)
        return bool(keys.intersection(delivery)), False, bool(delivery)
    received = data.get("Transfers") if row["event"] == "CargoTransfer" else [data]
    entries = received if isinstance(received, list) else []
    certain, possible, changes = False, not isinstance(received, list), False
    for entry in entries:
        if not isinstance(entry, dict):
            possible = True
            changes = True
            continue
        key, quantity = _symbol(entry.get("Type")), _integer(entry.get("Count"))
        if quantity == 0:
            continue
        changes = True
        if key in keys:
            certain |= quantity is not None and quantity > 0
            possible |= quantity is None
        elif not key:
            possible = True
    return certain, possible, changes


def _basket_reasons(quantitative, other=()):
    received = set(quantitative)
    return [reason for reason in (*_BASKET_EXCLUSIONS, *_BASKET_PARTIAL) if reason in received] + sorted(
        set(other).difference(_BASKET_EXCLUSIONS, _BASKET_PARTIAL)
    )


def _port(address, market):
    address, market = _integer(address), _integer(market)
    return (address, market) if address is not None and market is not None else None


def _empty_port_observation():
    return {"system_name": None, "station_name": None, "observed_at": None, "event_id": None}


def _reference_occurrences(value):
    """Count emitted native references, including repeated nested occurrences."""
    if isinstance(value, Mapping):
        count = 0
        for key, item in value.items():
            if not isinstance(key, str):
                continue
            if key == "event_id" or key.endswith("_event_id"):
                count += int(_integer(item) is not None)
            elif key.endswith("_event_ids") or key == "source_refs":
                count += sum(_integer(identity) is not None for identity in item) if isinstance(item, list) else 0
            else:
                count += _reference_occurrences(item)
        return count
    return sum(_reference_occurrences(item) for item in value) if isinstance(value, list | tuple) else 0


def _native_metadata(row):
    data = row["payload"]
    return ("timestamp" not in data or _key(data["timestamp"]) == row["timestamp"]) and (
        "event" not in data or data["event"] == row["event"]
    )


def _two_origin_basket(group):
    """Admit only two distinct keys bought once each, away from their sale port."""
    return (
        len(group["ports"]) == 2
        and len(group["lines"]) == 2
        and len({line["key"] for line in group["lines"]}) == 2
        and group["sale_port"] is not None
        and all(line["port"] is not None and line["port"] != group["sale_port"] for line in group["lines"])
    )


class _BasketLedger:
    """One bounded walk of decoded facts; no allocation or pairing owner."""

    def __init__(self, events, sources, rarity, coverage, seeds, diagnostics):
        self.events, self.rarity, self.coverage = events, rarity, coverage
        self.seeds, self.diagnostics = seeds, diagnostics or {}
        self.sources, self.duplicate_sales = {}, set()
        for source in sources:
            identity = _integer(source.get("event_id"))
            if identity is not None:
                if identity in self.sources:
                    self.duplicate_sales.add(identity)
                else:
                    self.sources[identity] = source
        buckets = {}
        self.buckets, self.mutation_buckets = {}, {}
        for row in events:
            self.buckets.setdefault(row["timestamp"], []).append(row)
            if row["event"] in _BASKET_STRUCTURAL:
                buckets.setdefault(row["timestamp"], []).append(row["event_id"])
            if row["event"] in _BASKET_MUTATIONS:
                self.mutation_buckets.setdefault(row["timestamp"], []).append(row)
        self.ambiguous = {identity for ids in buckets.values() if len(ids) > 1 for identity in ids}
        self.qualified_buckets, self.bucket_mutation_refs = set(), {}
        self.barriers, self.groups, self.active, self.last_closed = [], [], None, None
        self.issues = []
        self.hold, self.inventory, self.inventory_ref = None, None, None
        self.cargo_reasons, self.profile_reasons = [], []
        self.profile, self.ship_id, self.power, self.rank = {}, None, None, None
        self.address, self.market, self.dock = None, None, None

    def qualify_bucket(self, at):
        if at in self.qualified_buckets:
            return
        self.qualified_buckets.add(at)
        mutations = self.mutation_buckets.get(at)
        if not mutations:
            return
        rows = self.buckets[at]
        keys = {line["key"] for line in self.active["lines"]} if self.active else set()
        keys.update(
            key
            for row in rows
            if row["event"] == "MarketBuy"
            and (_integer(row["payload"].get("Count")) or 0) > 0
            and (key := _symbol(row["payload"].get("Type")))
        )
        affected = [row for row in mutations if any(_basket_mutation_effect(row, keys)[:2])]
        structural = [
            row
            for row in rows
            if row["event"] in _BASKET_STRUCTURAL
            and (row["event"] not in {"MarketBuy", "MarketSell"} or _symbol(row["payload"].get("Type")) in keys)
        ]
        if not affected or not keys or (not structural and len(affected) < 2):
            return
        refs = [row["event_id"] for row in affected]
        self.bucket_mutation_refs[at] = refs
        self.ambiguous.update(row["event_id"] for row in [*affected, *structural])
        self.barriers.append(at)
        if self.active:
            self.active["reasons"].append("chronological_order_ambiguous")
            self.active["cargo"].extend(refs)

    def qualification(self, row):
        reasons = []
        if row["event_id"] in self.ambiguous:
            reasons.append("chronological_order_ambiguous")
        if row["event_id"] in self.seeds:
            diagnostic = self.diagnostics.get(row["event_id"], {})
            if diagnostic.get("qualified") is not True or diagnostic.get("ambiguous") is True:
                reasons.append("initial_context_unqualified")
            if diagnostic.get("ambiguous") is True:
                reasons.append("chronological_order_ambiguous")
        if not _native_metadata(row):
            reasons.append("invalid_event_metadata")
        return reasons

    def port(self, row):
        data = row["payload"]
        if any(
            value is not None and _integer(value) is None
            for value in (
                row.get("system_address"),
                data.get("SystemAddress"),
                row.get("market_id"),
                data.get("MarketID"),
            )
        ):
            return None
        addresses = {_integer(value) for value in (row.get("system_address"), data.get("SystemAddress"))}
        markets = {_integer(value) for value in (row.get("market_id"), data.get("MarketID"))}
        addresses.discard(None)
        markets.discard(None)
        if len(addresses) > 1 or len(markets) > 1:
            return None
        return _port(next(iter(addresses), self.address), next(iter(markets), self.market))

    def observation(self, port, row):
        dock = self.dock
        if dock and dock["port"] == port and dock["at"] < row["timestamp"] and not dock["reasons"]:
            return {
                "system_name": _text(dock["row"]["payload"].get("StarSystem")),
                "station_name": _text(dock["row"]["payload"].get("StationName")),
                "observed_at": dock["at"],
                "event_id": dock["row"]["event_id"],
            }
        return _empty_port_observation()

    def finish(self, at=None):
        if self.active is not None:
            self.active["observed_until"] = at or self.active["ended_at"] or self.active["started_at"]
            if _two_origin_basket(self.active):
                self.active["reasons"] = [
                    reason for reason in self.active["reasons"] if reason != "basket_multiple_origins"
                ]
            self.last_closed = self.active if self.active["closed"] else None
            self.groups.append(self.active)
            self.active = None

    def buy(self, row, reasons):
        data = row["payload"]
        key, quantity, port = _symbol(data.get("Type")), _integer(data.get("Count")), self.port(row)
        if not key or quantity is None:
            if self.active:
                self.active["reasons"].append("invalid_event_metadata")
            self.barriers.append(row["timestamp"])
            return
        if quantity == 0:
            return
        if self.active is None:
            self.last_closed = None
            self.active = {
                "lines": [],
                "sales": [],
                "cargo": [],
                "ports": set(),
                "sale_port": None,
                "reasons": [],
                "profile": dict(self.profile),
                "power": self.power,
                "rank": self.rank,
                "origin_observation": self.observation(port, row),
                "sale_observation": _empty_port_observation(),
                "started_at": row["timestamp"],
                "ended_at": None,
                "closed": False,
                "other_reasons": [],
            }
        group = self.active
        group["cargo"].extend(self.bucket_mutation_refs.get(row["timestamp"], ()))
        if self.dock and self.dock["port"] == port and not self.dock["reasons"]:
            dock_data = self.dock["row"]["payload"]
            station_type = dock_data.get("StationType")
            carrier = (
                classify_station(station_type, _text(dock_data.get("StationName")), market_id=port[1])[0]
                if port and isinstance(station_type, str)
                else None
            )
        else:
            carrier = None
        if carrier is not False:
            group["other_reasons"].append("from_carrier" if carrier else "carrier_origin_unknown")
        if data.get("StolenGoods") is True:
            group["other_reasons"].append("illegal_cargo")
        if group["sales"] and group["sales"][0]["row"]["timestamp"] < row["timestamp"]:
            group["reasons"].append("basket_purchase_after_sales_started")
        if any(line["key"] == key for line in group["lines"]):
            group["reasons"].append("basket_multiple_purchases_same_commodity")
        if port is not None:
            group["ports"].add(port)
            if len(group["ports"]) > 1:
                group["reasons"].append("basket_multiple_origins")
        line_reasons = [*reasons, *self.cargo_reasons, *self.profile_reasons]
        initial = self.hold.get(key, 0) if self.hold is not None else None
        # A dated inventory must itself support the initial absence. No later
        # Cargo repairs this proof, and no old purchase is allocated to it.
        if initial != 0 or self.inventory is None or self.inventory.get(key, 0) != 0:
            line_reasons.append("basket_initial_absence_unproven")
        if (profile_reason := _basket_profile_reason(group["profile"], self.profile)) is not None:
            line_reasons.append(profile_reason)
        if port is None:
            line_reasons.append("origin_unknown")
        group["lines"].append(
            {
                "key": key,
                "row": row,
                "quantity": quantity,
                "initial": initial,
                "inventory_ref": self.inventory_ref,
                "sold": 0,
                "parts": [],
                "reasons": line_reasons,
                "port": port,
                "origin_observation": self.observation(port, row),
                "remaining": quantity,
            }
        )
        group["reasons"].extend(line_reasons)
        if self.hold is not None:
            self.hold = _move_stock(self.hold, key, quantity, self.profile.get("cargo_capacity"))
            if self.hold is None:
                line_reasons.append("coverage_incomplete")
                group["reasons"].append("coverage_incomplete")

    def sell(self, row, reasons):
        data = row["payload"]
        key, quantity, port = _symbol(data.get("Type")), _integer(data.get("Count")), self.port(row)
        group = self.active
        lines = [line for line in group["lines"] if line["key"] == key] if group else []
        if not lines:
            self.barriers.append(row["timestamp"])
            if key and quantity:
                self.issues.append("coverage_incomplete")
        elif quantity is None or quantity == 0 or port is None:
            group["reasons"].append("invalid_event_metadata" if port is not None else "coverage_incomplete")
            self.barriers.append(row["timestamp"])
            self.issues.append("coverage_incomplete")
        else:
            source = self.sources.get(row["event_id"])
            part = {"row": row, "source": source, "quantity": quantity, "reasons": list(reasons), "port": port}
            if source is None:
                part["reasons"].append("coverage_incomplete")
            elif (
                row["event_id"] in self.duplicate_sales
                or _key(source.get("native_sold_at") or source.get("sold_at")) != row["timestamp"]
                or _symbol(source.get("commodity")) != key
                or _port(source.get("system_address"), source.get("market_id")) != port
                or _integer(source.get("tons")) != quantity
            ):
                part["reasons"].append("invalid_or_duplicate_sale_identity")
            if group["sale_port"] is None:
                group["sale_port"] = port
                group["sale_observation"] = self.observation(port, row)
                group["sale_source"] = source or {}
            elif group["sale_port"] != port:
                part["reasons"].append("cycle_context_changed")
                self.barriers.append(row["timestamp"])
            if (profile_reason := _basket_profile_reason(group["profile"], self.profile)) is not None:
                part["reasons"].append(profile_reason)
            part["reasons"].extend(self.profile_reasons)
            group["sales"].append(part)
            group["reasons"].extend(part["reasons"])
            group["ended_at"] = row["timestamp"]
            if len(lines) == 1:
                line = lines[0]
                line["parts"].append(part)
                if quantity > line["remaining"] and not reasons:
                    line["reasons"].append("basket_sale_exceeds_remainder")
                    group["reasons"].append("basket_sale_exceeds_remainder")
                line["sold"] += quantity
                line["remaining"] -= quantity
            # Repeated purchases remain separate, without FIFO or invented
            # allocation of this sale to one of their purchase lines.
            if len(lines) > 1:
                group["reasons"].append("basket_multiple_purchases_same_commodity")
        if self.hold is not None and key and quantity is not None:
            self.hold = _move_stock(self.hold, key, -quantity, self.profile.get("cargo_capacity"))
        if group and group["sales"] and all(line["remaining"] == 0 for line in group["lines"]):
            group["closed"] = True
            self.finish(row["timestamp"])

    def mutation(self, row):
        group = self.active
        stock_group = group or self.last_closed
        if (
            stock_group
            and not stock_group.get("stock_endpoint")
            and any(_basket_mutation_effect(row, {line["key"] for line in stock_group["lines"]})[:2])
        ):
            stock_group["stock_movement"] = True
            stock_group["observed_until"] = row["timestamp"]
        keys = {line["key"] for line in group["lines"]} if group else set()
        certain, possible, changes = _basket_mutation_effect(row, keys)
        if group and (certain or possible):
            reason = (
                "chronological_order_ambiguous"
                if row["event_id"] in self.ambiguous
                else "basket_cargo_provenance_interrupted"
                if certain
                else "coverage_incomplete"
            )
            group["reasons"].append(reason)
            group["cargo"].append(row["event_id"])
            self.barriers.append(row["timestamp"])
        # A mutation never establishes a fresh inventory or a purchase origin.
        if row["event"] in _POWER_CARGO:
            key, delta = _trade_cargo_delta(row["event"], row["payload"])
            held_before = self.hold
            self.hold = _move_stock(held_before, key, delta, self.profile.get("cargo_capacity"))
            if group and held_before is not None and self.hold is None and not (certain or possible):
                group["reasons"].append("coverage_incomplete")
                group["cargo"].append(row["event_id"])
                self.barriers.append(row["timestamp"])
        elif changes or possible:
            self.hold = None

    def run(self):
        for row in _ordered_cargo_events(self.events, lambda: (self.hold, self.profile.get("cargo_capacity"))):
            data, event, at = row["payload"], row["event"], row["timestamp"]
            if row.get("_unknown_cargo_order"):
                self.hold, self.inventory = None, None
                self.ambiguous.add(row["event_id"])
            self.qualify_bucket(at)
            reasons = self.qualification(row)
            if _integer(row.get("system_address")) is not None:
                self.address = row["system_address"]
            if event in {"LoadGame", "ShipyardSwap", "ShipyardNew", "Shutdown", "Died"}:
                if self.active:
                    self.active["reasons"].append("cycle_interrupted")
                    self.finish(at)
                self.barriers.append(at)
                self.hold, self.inventory, self.inventory_ref = None, None, None
                self.profile, self.ship_id, self.profile_reasons = {}, _integer(data.get("ShipID")), reasons
                self.market, self.dock = None, None
                self.last_closed = None
            elif event == "Loadout":
                received = _profile(data, row["event_id"], at)
                self.profile_reasons = list(reasons)
                if self.ship_id is None or self.ship_id == received["ship_id"]:
                    self.profile, self.ship_id = received, received["ship_id"]
                else:
                    self.profile = {}
                    self.profile_reasons.append("initial_context_unqualified")
            elif event in {"Location", "FSDJump"}:
                self.address = _integer(data.get("SystemAddress")) if "SystemAddress" in data else self.address
                self.market, self.dock = None, None
            elif event == "Docked":
                port = self.port(row)
                self.market = port[1] if port else None
                self.dock = {"port": port, "at": at, "row": row, "reasons": reasons}
            elif event == "Undocked":
                self.market, self.dock = None, None
            elif event == "Powerplay":
                self.power, self.rank = _text(data.get("Power")), _integer(data.get("Rank"))
            elif event == "PowerplayRank":
                self.rank = _integer(data.get("Rank"))
            elif event == "Cargo" and data.get("Vessel") != "SRV":
                received = (
                    _cargo(data, self.hold, capacity=self.profile.get("cargo_capacity"))
                    if data.get("Vessel") in (None, "Ship") and not row.get("_unknown_cargo_order")
                    else None
                )
                checked = self.active or self.last_closed
                if checked:
                    if not checked.get("stock_endpoint"):
                        checked["observed_until"] = at
                    checked["cargo"].append(row["event_id"])
                    checked["reasons"].extend(reasons)
                    if received is None:
                        checked["reasons"].append("coverage_incomplete")
                    elif not reasons:
                        for key in {line["key"] for line in checked["lines"]}:
                            lines = [line for line in checked["lines"] if line["key"] == key]
                            if len(lines) == 1 and received.get(key, 0) != lines[0]["remaining"]:
                                checked["reasons"].append("basket_inventory_mismatch")
                    keys = {line["key"] for line in checked["lines"]}
                    if (
                        not checked.get("stock_endpoint")
                        and received is not None
                        and not reasons
                        and keys
                        and all(received.get(key, 0) == 0 for key in keys)
                    ):
                        checked["stock_endpoint"] = {
                            "inventory_event_id": row["event_id"],
                            "at": at,
                            "kind": "tracked_keys_zero",
                        }
                        checked["observed_until"] = at
                        if self.active:
                            self.finish(at)
                self.hold = dict(received) if received is not None else None
                self.inventory = dict(received) if received is not None else None
                self.inventory_ref, self.cargo_reasons = row["event_id"], reasons
                if received is None:
                    self.cargo_reasons = [*reasons, "initial_context_unqualified"]
            elif event == "MarketBuy":
                self.buy(row, reasons)
            elif event == "MarketSell":
                self.sell(row, reasons)
            elif event in _BASKET_MUTATIONS:
                self.mutation(row)
            elif event == "Synthesis":
                self.profile = {**self.profile, "travel_signature": None}
                if self.active:
                    self.active["reasons"].append("cycle_context_changed")
        self.finish(self.events[-1]["timestamp"] if self.events else None)
        return self.groups


def _stock_entries(row, key):
    """Read signed Ship effects without assigning a transfer to any purchase lot."""
    data, event = row["payload"], row["event"]
    if event == "CargoTransfer":
        entries = data.get("Transfers")
        if not isinstance(entries, list):
            return [(None, None, None)]
        effects = []
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                effects.append((None, index, None))
                continue
            native_key = _symbol(entry.get("Type"))
            if native_key and native_key != key:
                continue
            count, direction = _integer(entry.get("Count")), entry.get("Direction")
            delta = (
                count
                if direction == "toship"
                else -count
                if count is not None and isinstance(direction, str) and direction in {"tocarrier", "tosrv"}
                else None
            )
            if not native_key:
                delta = None
            effects.append((delta, index, entry))
        return effects
    if event in _POWER_CARGO:
        native_key, delta = _trade_cargo_delta(event, data)
        return [] if native_key and native_key != key else [(delta, None, None)]
    if event in {"MarketBuy", "MarketSell", *_BASKET_MUTATIONS}:
        native_key = _symbol(data.get("Type"))
        if native_key and native_key != key:
            return []
        count = _integer(data.get("Count"))
        delta = count if event == "MarketBuy" else -count if event == "MarketSell" and count is not None else None
        return [(delta if native_key else None, None, None)]
    return []


def _basket_stock(group, ledger):
    """Conserve captured key quantities; keep lot allocation and old remainders separate."""
    start, end = group["started_at"], group["observed_until"]
    capacity = group["profile"].get("cargo_capacity")
    events = ledger.events
    anchors = [
        row
        for row in events
        if row["timestamp"] < start
        and row["event"] == "Cargo"
        and row["payload"].get("Vessel") in {None, "Ship"}
        and not ledger.qualification(row)
        and _cargo(row["payload"], capacity=capacity) is not None
    ]
    anchor = anchors[-1] if anchors else None
    initial = _cargo(anchor["payload"], capacity=capacity) if anchor else None
    anchor_at = anchor["timestamp"] if anchor else start
    segment = [row for row in events if anchor_at <= row["timestamp"] <= end]
    capture_complete = ledger.coverage["complete"] and anchor is not None and anchor_at >= ledger.coverage["start"]
    keys, all_limits = [], []
    for key in sorted({line["key"] for line in group["lines"]}):
        limits = [] if capture_complete else ["stock_prefix_incomplete"]
        prefix_complete, flow_complete = capture_complete, capture_complete
        prefix, purchased, sold, incoming, outgoing = 0, 0, 0, 0, 0
        purchase_known = sale_known = transfer_known = ledger.coverage["complete"]
        expected = initial.get(key, 0) if initial is not None else None
        observed, observation = None, None
        prefix_ids, movements, source_refs, affected_times = [], [], [], {}
        last_effect, contradictions = anchor_at, []
        for row in segment:
            at, event, data = row["timestamp"], row["event"], row["payload"]
            is_prefix = at < start
            effects = _stock_entries(row, key)
            ship_cargo = event == "Cargo" and data.get("Vessel") in {None, "Ship"}
            interruption = event in {"LoadGame", "ShipyardSwap", "ShipyardNew", "Shutdown", "Died"}
            profile_change = (
                event == "Loadout"
                and _basket_profile_reason(group["profile"], _profile(data, row["event_id"], at)) is not None
            )
            relevant = bool(effects) or ship_cargo or interruption or profile_change
            if not relevant:
                continue
            source_refs.append(row["event_id"])
            affected_times.setdefault(at, []).append(row["event_id"])
            qualified = not ledger.qualification(row)
            if not qualified or interruption or profile_change:
                flow_complete = False
                if is_prefix:
                    prefix_complete = False
                limits.append("stock_context_unqualified")
            if effects:
                if any(delta != 0 for delta, _index, _entry in effects):
                    last_effect = at
                if is_prefix:
                    prefix_ids.append(row["event_id"])
                for delta, index, entry in effects:
                    if delta is None:
                        flow_complete = False
                        prefix_complete &= not is_prefix
                        limits.append("stock_movement_unknown")
                    elif expected is not None:
                        expected += delta
                        if expected < 0:
                            flow_complete = False
                            limits.append("stock_negative_quantity")
                    if is_prefix:
                        prefix += delta or 0
                    elif event == "MarketBuy":
                        purchase_known &= delta is not None
                        purchased += delta or 0
                    elif event == "MarketSell":
                        sale_known &= delta is not None
                        sold -= delta or 0
                    elif event == "CargoTransfer":
                        transfer_known &= delta is not None
                        incoming += max(delta or 0, 0)
                        outgoing += max(-(delta or 0), 0)
                    if event in _POWER_CARGO:
                        movements.append(
                            {
                                "event_id": row["event_id"],
                                "kind": event,
                                "at": at,
                                "quantity": _integer(data.get("Count")),
                                "ship_delta": delta,
                                "phase": "prefix" if is_prefix else "basket",
                            }
                        )
                    if event == "CargoTransfer":
                        direction = entry.get("Direction") if entry else None
                        movements.append(
                            {
                                "event_id": row["event_id"],
                                "transfer_index": index,
                                "at": at,
                                "direction": direction if isinstance(direction, str) else None,
                                "quantity": _integer(entry.get("Count")) if entry else None,
                                "ship_delta": delta,
                                "phase": "prefix" if is_prefix else "basket",
                                "counterpart_kind": "carrier"
                                if direction == "tocarrier"
                                else "srv"
                                if direction == "tosrv"
                                else "unknown",
                                "limitations": ["transfer_lot_origin_unproven"]
                                + (["source_compartment_unknown"] if direction == "toship" else []),
                            }
                        )
            if ship_cargo:
                received = _cargo(data, capacity=capacity)
                if received is None or not qualified:
                    flow_complete = False
                    if is_prefix:
                        prefix_complete = False
                    limits.append("stock_inventory_unqualified")
                    observed, observation = None, row
                else:
                    observed, observation = received.get(key, 0), row
                    if flow_complete and expected is not None and observed != expected:
                        contradictions.append(
                            {
                                "inventory_event_id": row["event_id"],
                                "at": at,
                                "expected_ship_quantity": expected,
                                "observed_ship_quantity": observed,
                            }
                        )
                        limits.append("stock_inventory_contradiction")
        ambiguous_times = [at for at, ids in affected_times.items() if len(ids) > 1]
        if ambiguous_times:
            flow_complete = False
            if any(at <= start for at in ambiguous_times):
                prefix_complete = False
            contradictions = [control for control in contradictions if control["at"] < min(ambiguous_times)]
            limits.append("chronological_order_ambiguous")
        at_same_point = observation is not None and observation["timestamp"] >= last_effect
        if not at_same_point:
            limits.append("stock_observation_stale")
        status = "unknown"
        if flow_complete and observed is not None and at_same_point:
            status = "balanced" if observed == expected else "contradiction"
        lines = [line for line in group["lines"] if line["key"] == key]
        allocated = (
            len(lines) == 1
            and not movements
            and not set([*lines[0]["reasons"], *group["reasons"]]).intersection((*_BASKET_EXCLUSIONS, *_BASKET_PARTIAL))
        )
        if not allocated:
            limits.append("stock_lot_allocation_unproven")
        key_value = {
            "commodity": key,
            "initial_quantity": initial.get(key, 0) if initial is not None else None,
            "initial_inventory_event_id": anchor["event_id"] if anchor else None,
            "prefix_ship_delta": prefix if prefix_complete else None,
            "prefix_event_ids": _unique(prefix_ids),
            "prefix_complete": prefix_complete,
            "purchased_quantity": purchased if purchase_known else None,
            "sold_quantity": sold if sale_known else None,
            "transfer_in_quantity": incoming if transfer_known else None,
            "transfer_out_quantity": outgoing if transfer_known else None,
            "expected_ship_quantity": expected if flow_complete else None,
            "observed_ship_quantity": observed,
            "inventory_event_id": observation["event_id"] if observation else None,
            "observed_at": observation["timestamp"] if observation else None,
            "balance_status": status,
            "lot_allocation_status": "unique" if allocated else "unallocated",
            "purchase_event_ids": [line["row"]["event_id"] for line in lines],
            "sale_event_ids": [
                part["row"]["event_id"] for part in group["sales"] if _symbol(part["row"]["payload"].get("Type")) == key
            ],
            "movements": movements,
            "contradictions": contradictions,
            "source_refs": _unique(source_refs),
            "limitations": _unique(limits),
            "complete": flow_complete,
        }
        keys.append(key_value)
        all_limits.extend(limits)
    return {
        "method_version": "rare_stock_balance_1",
        "keys": keys,
        "endpoint": deepcopy(group.get("stock_endpoint")),
        "complete": all(value["complete"] for value in keys),
        "limitations": _unique(all_limits),
    }


def _basket_payment_pool(sources, events, rules, start, end):
    by_event = {row["event_id"]: row for row in events}
    related = {}
    for source in sources:
        identity = _integer(source.get("merits_event_id"))
        at = _key(source.get("native_sold_at") or source.get("sold_at"))
        if identity is not None and at is not None and start <= at <= end:
            related.setdefault(identity, []).append(source)
    times = {}
    for row in events:
        if row["event"] in CONCURRENT or row["event"] in {"MarketSell", "ShipTargeted"}:
            times.setdefault(row["event"], []).append(row["timestamp"])
    pool = {}
    for identity, values in sorted(related.items()):
        amounts = {_integer(value.get("merits")) for value in values}
        amounts.discard(None)
        sale_ids = sorted(
            {_integer(value.get("event_id")) for value in values if _integer(value.get("event_id")) is not None}
        )
        native = by_event.get(identity)
        dated = native is not None and native["event"] == "PowerplayMerits" and _native_metadata(native)
        reasons = ["payment_branch_not_exclusive", "payment_total_incomplete", "squadron_bonus_unknown"]
        valid = dated and _integer(native["payload"].get("MeritsGained")) is not None
        if len(amounts) > 1:
            status, amount = "conflict", None
            reasons.append("payment_identity_conflict")
        elif not valid or any(_integer(value.get("merits")) is None for value in values):
            status, amount = "unavailable", None
            reasons.append(
                "invalid_payment_notification" if native is not None else "payment_notification_outside_window"
            )
        else:
            status, amount = "shared" if len(sale_ids) > 1 else "assigned", next(iter(amounts), None)
        if len(sale_ids) > 1:
            reasons.append("shared_payment_identity")
        if dated:
            moment, windows = _moment(native["timestamp"]), rules.verification
            for kind, instants in times.items():
                follow = (
                    windows.merits_pairing_seconds
                    if kind == "MarketSell"
                    else max(windows.bounty_pairing_seconds, windows.bounty_fallback_seconds)
                    if kind in {"Bounty", "FactionKillBond", "CapShipBond"}
                    else max(windows.donation_merits_follow_seconds, windows.handin_follow_seconds)
                    if kind == "MissionCompleted"
                    else windows.handin_follow_seconds
                )
                lead = windows.donation_merits_lead_seconds if kind == "MissionCompleted" else 0
                low, high = _stamp(moment - timedelta(seconds=follow)), _stamp(moment + timedelta(seconds=lead))
                count = bisect_right(instants, high) - bisect_left(instants, low)
                if kind == "MarketSell":
                    count -= sum(
                        low <= _key(value.get("native_sold_at") or value.get("sold_at")) <= high for value in values
                    )
                if count > 0:
                    reasons.append("concurrent_payment_sources")
        pool[identity] = {
            "merits_event_id": identity,
            "sale_event_ids": sale_ids,
            "assigned_merits": amount,
            "status": status,
            "limitations": _unique(reasons),
            "payment_at": native["timestamp"] if dated else None,
        }
    return pool


def _basket_payment_union(
    sale_ids, sources, pool, emitted_pool, *, coverage_complete, concurrent_sources=(), incomplete_reasons=()
):
    """Qualify received canonical references without allocating an exclusive reward branch."""
    complete = coverage_complete is True
    limitations = ["payment_branch_not_exclusive"]

    def refuse(reason):
        nonlocal complete
        complete = False
        limitations.append(reason)

    def native_id(value):
        return _integer(value) is not None and value > 0

    if not complete:
        refuse("coverage_incomplete")
    if isinstance(incomplete_reasons, list | tuple | set | frozenset):
        for reason in incomplete_reasons:
            refuse(reason if type(reason) is str and reason else "coverage_incomplete")
    else:
        refuse("coverage_incomplete")
    if concurrent_sources:
        refuse("concurrent_source_present")
    wanted = []
    for identity in sale_ids if isinstance(sale_ids, list | tuple) else ():
        if native_id(identity):
            if identity not in wanted:
                wanted.append(identity)
        else:
            refuse("invalid_or_duplicate_sale_identity")
    if not wanted:
        refuse("payment_unmeasured")
    by_sale = {identity: [] for identity in wanted}
    for source in sources if isinstance(sources, list | tuple) else ():
        if isinstance(source, Mapping) and native_id(source.get("event_id")) and source["event_id"] in by_sale:
            by_sale[source["event_id"]].append(source)
    linked, payment_ids, blocked = {}, [], set()
    for sale_id, values in by_sale.items():
        references = [value.get("merits_event_id") for value in values]
        valid = _unique(identity for identity in references if native_id(identity))
        payment_ids.extend(identity for identity in valid if identity not in payment_ids)
        if not values or len(valid) != 1 or any(not native_id(identity) for identity in references):
            refuse("payment_reference_missing" if not valid else "payment_identity_conflict")
            blocked.update(valid)
            continue
        identity = valid[0]
        linked.setdefault(identity, []).extend((sale_id, value.get("merits")) for value in values)
    available = (
        {identity: value for identity, value in pool.items() if native_id(identity)}
        if isinstance(pool, Mapping)
        else {}
    )
    emitted = (
        {identity for identity in emitted_pool if native_id(identity)}
        if isinstance(emitted_pool, list | tuple | set | frozenset)
        else set()
    )
    known, external = [], False
    for identity in payment_ids:
        if identity in blocked:
            continue
        values, payment = linked.get(identity, []), available.get(identity)
        if (
            not isinstance(payment, Mapping)
            or not native_id(payment.get("merits_event_id"))
            or payment["merits_event_id"] != identity
        ):
            refuse("payment_unmeasured")
            continue
        if (
            isinstance(payment.get("limitations"), list | tuple | set | frozenset)
            and "concurrent_payment_sources" in payment["limitations"]
        ):
            refuse("concurrent_source_present")
        refs = payment.get("sale_event_ids")
        if not isinstance(refs, list | tuple) or not refs or any(not native_id(ref) for ref in refs):
            refuse("payment_reference_missing")
            continue
        if set(refs).difference(wanted):
            external = True
            refuse("payment_external_reference")
            continue  # A shared external amount cannot be allocated to these retained sales.
        if {sale_id for sale_id, _amount in values} != set(refs):
            refuse("payment_identity_conflict")
            continue
        if identity not in emitted:
            refuse("provenance_limit")
            continue
        amounts = {_integer(amount) for _sale_id, amount in values}
        amount = _integer(payment.get("assigned_merits"))
        if payment.get("status") == "conflict" or len(amounts.difference({None})) > 1:
            refuse("payment_identity_conflict")
            continue
        if None in amounts or amount is None or payment.get("status") not in {"assigned", "shared"}:
            refuse("payment_unmeasured")
            continue
        if amounts != {amount}:
            refuse("payment_identity_conflict")
            continue
        if (payment["status"] == "shared") != (len(set(refs)) > 1):
            refuse("payment_identity_conflict")
            continue
        if len(set(refs)) > 1:
            limitations.append("shared_payment_identity")
        known.append(amount)
    subtotal = _integer(sum(known)) if known else None
    if known and subtotal is None:
        refuse("payment_amount_unrepresentable")
    return {
        "complete": complete,
        "merits": subtotal if complete else None,
        "known_merits": subtotal,
        "payment_event_ids": payment_ids,
        "external_status": "known_external" if external else "not_established",
        "branch_exclusive": False,
        "limitations": _unique(limitations),
    }


def _union_native_rows(rows):
    """Decode separate union inputs without changing the inherited capture."""
    received, reasons, seen = [], [], set()
    for source in rows:
        row = dict(source)
        identity, at = _integer(row.get("event_id")), _key(row.get("timestamp"))
        if identity is None or identity <= 0 or at is None or identity in seen:
            reasons.append("invalid_event_metadata")
            continue
        seen.add(identity)
        try:
            payload = row.get("payload")
            payload = (
                json.loads(payload, parse_constant=_reject_constant, object_pairs_hook=_unique_members)
                if isinstance(payload, str)
                else deepcopy(payload)
            )
            if not isinstance(payload, dict):
                raise ValueError("invalid payload")
        except (ValueError, TypeError, OverflowError, RecursionError):
            reasons.append("invalid_payload")
            continue
        row.update(timestamp=at, payload=payload)
        if _key(payload.get("timestamp")) != at or payload.get("event") != row.get("event"):
            reasons.append("invalid_event_metadata")
            continue
        received.append(row)
    received.sort(key=lambda row: (row["timestamp"], row["event_id"]))
    return received, _unique(reasons)


def _union_payment_intervals(events, payment_ids, rules):
    """Close received notification chains using the pairing owner's windows."""
    from emerit.trials import HANDIN_LEAD

    windows = rules.verification
    follow = max(
        windows.merits_pairing_seconds,
        windows.bounty_pairing_seconds,
        windows.bounty_fallback_seconds,
        windows.handin_follow_seconds,
        windows.donation_merits_follow_seconds,
    )
    lead = max(HANDIN_LEAD.total_seconds(), windows.donation_merits_lead_seconds)
    chain = max(HANDIN_LEAD.total_seconds(), windows.handin_follow_seconds, windows.bounty_fallback_seconds)
    payments = [row for row in events if row["event"] == "PowerplayMerits"]
    positions = {row["event_id"]: index for index, row in enumerate(payments)}
    intervals, reasons = [], []
    covered = [row["timestamp"] for row in events if row.get("_context_seed") is not True]
    for identity in payment_ids:
        if identity not in positions:
            reasons.append("payment_notification_outside_window")
            continue
        first = last = positions[identity]
        while (
            first
            and (_moment(payments[first]["timestamp"]) - _moment(payments[first - 1]["timestamp"])).total_seconds()
            <= chain
        ):
            first -= 1
        while (
            last + 1 < len(payments)
            and (_moment(payments[last + 1]["timestamp"]) - _moment(payments[last]["timestamp"])).total_seconds()
            <= chain
        ):
            last += 1
        low = _stamp(_moment(payments[first]["timestamp"]) - timedelta(seconds=follow))
        high = _stamp(_moment(payments[last]["timestamp"]) + timedelta(seconds=lead))
        if not covered or low < min(covered) or high > max(covered):
            reasons.append("payment_envelope_incomplete")
            if first != last:
                reasons.append("payment_chain_incomplete")
        intervals.append((low, high))
    merged = []
    for low, high in sorted(set(intervals)):
        if merged and low <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(high, merged[-1][1]))
        else:
            merged.append((low, high))
    return merged, _unique(reasons)


def _capture_union_sources(conn, intervals, rows, rules, budget, payload_used):
    """Read only missing owner source kinds within the remaining parent budgets."""
    from emerit.trials import ASSIGNMENT_SOURCES

    remaining_events = max(0, budget.max_events - len(rows))
    remaining_bytes = max(0, budget.max_total_payload_bytes - payload_used)
    coverage = {"complete": True, "reasons": [], "event_count": 0, "payload_bytes": 0, "omitted_count": 0}
    missing = sorted(set(ASSIGNMENT_SOURCES).difference(EVENTS))
    if not intervals or not missing:
        return [], coverage
    if not remaining_events or not remaining_bytes:
        coverage["reasons"].extend(
            (["union_event_limit"] if not remaining_events else [])
            + (["union_payload_budget_exceeded"] if not remaining_bytes else [])
        )
        coverage["complete"] = False
        return [], coverage
    marks = ",".join("?" for _ in missing)
    envelope = " OR ".join("(rare_utc_key(timestamp)>=? AND rare_utc_key(timestamp)<=?)" for _ in intervals)
    lower = _stamp(_moment(intervals[0][0]) - timedelta(days=2))
    upper = _stamp(_moment(intervals[-1][1]) + timedelta(days=2))
    cursor = conn.execute(
        "SELECT event_id,timestamp,event,system_address,market_id,length(CAST(payload AS BLOB)) AS payload_bytes,"
        " CASE WHEN length(CAST(payload AS BLOB))<=? THEN payload ELSE NULL END AS payload"
        f" FROM journal_events WHERE event IN ({marks}) AND timestamp>=? AND timestamp<=?"
        f" AND (({envelope}) OR rare_utc_key(timestamp) IS NULL) ORDER BY rare_utc_key(timestamp),event_id LIMIT ?",
        (
            budget.max_payload_bytes,
            *missing,
            lower,
            upper,
            *(value for interval in intervals for value in interval),
            remaining_events + 1,
        ),
    )
    captured = []
    for index, source in enumerate(cursor):
        if index == remaining_events:
            coverage["reasons"].append("union_event_limit")
            coverage["omitted_count"] += 1
            break
        coverage["event_count"] += 1
        row = dict(source)
        size = _integer(row.get("payload_bytes"))
        if row["payload"] is None or size is None or size > remaining_bytes - coverage["payload_bytes"]:
            coverage["reasons"].append("union_payload_budget_exceeded")
            coverage["omitted_count"] += 1
            continue
        coverage["payload_bytes"] += size
        captured.append(row)
    received, reasons = _union_native_rows(captured)
    coverage["reasons"] = _unique([*coverage["reasons"], *reasons])
    coverage["complete"] = not coverage["reasons"]
    return received, coverage


def _capture_union_metadata(conn, baskets, events, budget, payload_used):
    """Read identity columns only for journal references already emitted by the parent."""
    wanted = set()

    def references(value):
        if isinstance(value, Mapping):
            for key, item in value.items():
                if key == "event_id" or key.endswith("_event_id"):
                    if _integer(item) is not None and item > 0:
                        wanted.add(item)
                elif key.endswith("_event_ids") or key == "source_refs":
                    if isinstance(item, list):
                        wanted.update(identity for identity in item if _integer(identity) is not None and identity > 0)
                else:
                    references(item)
        elif isinstance(value, list | tuple):
            for item in value:
                references(item)

    references(baskets)
    available = {row["event_id"] for row in events}
    identities = sorted(wanted.intersection(available))
    coverage = {"reasons": [], "event_count": 0, "payload_bytes": 0, "omitted_count": 0}
    if wanted.difference(available):
        coverage["reasons"].append("payment_context_incomplete")
    if not identities:
        return {}, coverage
    remaining_bytes = max(0, budget.max_total_payload_bytes - payload_used)
    marks = ",".join("?" for _ in identities)
    cursor = conn.execute(
        "SELECT j.event_id,j.file_id,f.file_id AS received_file_id,j.fleet_ship_id,"
        " length(CAST(j.commander_scope AS BLOB)) AS scope_bytes,"
        " CASE WHEN length(CAST(j.commander_scope AS BLOB))<=? THEN j.commander_scope ELSE NULL END AS commander_scope"
        f" FROM journal_events j LEFT JOIN journal_files f ON f.file_id=j.file_id WHERE j.event_id IN ({marks})"
        " ORDER BY j.event_id",
        (budget.max_payload_bytes, *identities),
    )
    metadata = {}
    for source in cursor:
        coverage["event_count"] += 1
        row = dict(source)
        size = _integer(row["scope_bytes"])
        if size is not None and (size > budget.max_payload_bytes or size > remaining_bytes - coverage["payload_bytes"]):
            coverage["reasons"].append("union_payload_budget_exceeded")
            coverage["omitted_count"] += 1
            continue
        coverage["payload_bytes"] += size or 0
        if (
            not _text(row["commander_scope"])
            or not row["commander_scope"].strip()
            or _integer(row["file_id"]) is None
            or row["file_id"] <= 0
            or row["file_id"] != row["received_file_id"]
        ):
            coverage["reasons"].append("payment_context_incomplete")
        metadata[row["event_id"]] = row
    if set(identities).difference(metadata):
        coverage["reasons"].append("payment_context_incomplete")
    coverage["reasons"] = _unique(coverage["reasons"])
    return metadata, coverage


def _attach_basket_payment_unions(conn, result, rows, sales, rules, budget, payload_used):
    """Attach bounded payment-reference totals after every inherited admission."""
    from emerit.trials import ASSIGNMENT_SOURCES

    observations = result["basket_observations"]
    baskets = observations["baskets"]
    if not baskets:
        return
    events, native_reasons = _union_native_rows(rows)
    by_event = {row["event_id"]: row for row in events}
    metadata, metadata_capture = _capture_union_metadata(conn, baskets, events, budget, payload_used)
    pool = {payment["merits_event_id"]: payment for payment in observations["payments"]}
    emitted_pool = set(pool)
    intervals_by_basket = {}
    envelope_reasons = {}
    intervals = []
    for basket in baskets:
        values, reasons = _union_payment_intervals(events, basket["payment_event_ids"], rules)
        intervals_by_basket[basket["basket_id"]] = values
        envelope_reasons[basket["basket_id"]] = reasons
        intervals.extend(values)
    merged = []
    for low, high in sorted(set(intervals)):
        if merged and low <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(high, merged[-1][1]))
        else:
            merged.append((low, high))
    captured, capture = _capture_union_sources(
        conn, merged, rows, rules, budget, payload_used + metadata_capture["payload_bytes"]
    )
    competitors = [row for row in [*events, *captured] if row["event"] in {*ASSIGNMENT_SOURCES, "MarketSell"}]
    remaining_links = max(0, budget.max_provenance_links - observations["coverage"]["combined_provenance_links"])
    for basket in baskets:
        sale_ids = basket["sale_event_ids"]
        wanted = set(sale_ids)
        reasons = [
            *native_reasons,
            *envelope_reasons[basket["basket_id"]],
            *metadata_capture["reasons"],
            *capture["reasons"],
        ]
        if result["coverage"]["complete"] is not True or observations["coverage"]["complete"] is not True:
            reasons.append("coverage_incomplete")
        structural = set((*_BASKET_EXCLUSIONS, *_BASKET_PARTIAL)).difference({"basket_quantity_remaining"})
        if structural.intersection(basket["limitations"]) or any(
            structural.intersection(line["limitations"]) for line in basket["lines"]
        ):
            reasons.append("payment_membership_incomplete")
        context = basket["source_context"]
        loadout = metadata.get(context.get("loadout_event_id"), {})
        scope, ship_id = _text(loadout.get("commander_scope")), _integer(context.get("ship_id"))
        if scope is None or ship_id is None or _integer(loadout.get("fleet_ship_id")) != ship_id:
            reasons.append("payment_context_incomplete")
        context_ids = [
            *sale_ids,
            *basket["payment_event_ids"],
            *basket["purchase_event_ids"],
            *basket["cargo_event_ids"],
            context.get("loadout_event_id"),
            context["sale_port_observation"]["event_id"],
            *(line["origin_port_observation"]["event_id"] for line in basket["lines"]),
        ]
        if context["origin_port_observation"]["event_id"] is not None:
            context_ids.append(context["origin_port_observation"]["event_id"])
        for identity in context_ids:
            source = metadata.get(identity, {})
            if (
                identity is None
                or scope is None
                or _text(source.get("commander_scope")) != scope
                or (source.get("fleet_ship_id") is not None and _integer(source["fleet_ship_id"]) != ship_id)
            ):
                reasons.append("payment_context_incomplete")
        if (
            not sale_ids
            or any(type(identity) is not int or identity <= 0 for identity in sale_ids)
            or len(wanted) != len(sale_ids)
        ):
            reasons.append("payment_membership_incomplete")
        parts = [part for line in basket["lines"] for part in line["sale_parts"]]
        if {part["sale_event_id"] for part in parts} != wanted:
            reasons.append("payment_membership_incomplete")
        for identity in sale_ids:
            canonical = [source for source in sales if source.get("event_id") == identity]
            native = by_event.get(identity)
            if (
                len(canonical) != 1
                or native is None
                or native["event"] != "MarketSell"
                or _key(canonical[0].get("native_sold_at") or canonical[0].get("sold_at")) != native["timestamp"]
                or canonical[0].get("system_address") != result["system_address"]
                or native.get("system_address") != result["system_address"]
                or _symbol(native["payload"].get("Type")) != _symbol(canonical[0].get("commodity"))
                or not _integer(canonical[0].get("tons"))
                or _integer(native["payload"].get("Count")) != canonical[0]["tons"]
                or not _integer(canonical[0].get("market_id"))
                or _integer(native["payload"].get("MarketID")) != canonical[0]["market_id"]
                or (native.get("market_id") is not None and _integer(native["market_id"]) != canonical[0]["market_id"])
            ):
                reasons.append("payment_membership_incomplete")
            for part in (part for part in parts if part["sale_event_id"] == identity):
                proof = part["rarity"]
                if (
                    proof["value"] is not True
                    or proof["status"] != "explicit"
                    or proof["relation"] != "at_or_before"
                    or not proof["sha256s"]
                    or proof["observed_at"] is None
                    or proof["observed_at"] > part["sold_at"]
                ):
                    reasons.append("payment_membership_incomplete")
        player_power = canonical_power(_text(basket["source_context"].get("player_power")))
        for identity in basket["payment_event_ids"]:
            payment = by_event.get(identity)
            if (
                player_power is None
                or payment is None
                or payment["event"] != "PowerplayMerits"
                or canonical_power(_text(payment["payload"].get("Power"))) != player_power
            ):
                reasons.append("payment_context_incomplete")
        concurrent = []
        for row in competitors:
            if row["event_id"] in wanted:
                continue
            if not any(low <= row["timestamp"] <= high for low, high in intervals_by_basket[basket["basket_id"]]):
                continue
            if row["event"] == "CommitCrime":
                crime = row["payload"].get("CrimeType")
                if not isinstance(crime, str) or not crime:
                    reasons.append("invalid_payload")
                elif crime != "murder":
                    continue
            concurrent.append(row["event_id"])
        union = _basket_payment_union(
            sale_ids,
            sales,
            pool,
            emitted_pool,
            coverage_complete=not reasons,
            concurrent_sources=concurrent,
            incomplete_reasons=_unique(reasons),
        )
        union.update(version=1, basis="canonical_pairing", scope="retained_basket_sales", sale_event_ids=list(sale_ids))
        cost = _reference_occurrences(union)
        omitted = 0
        if cost > remaining_links:
            union.update(complete=False, merits=None, sale_event_ids=[], payment_event_ids=[])
            union["limitations"] = _unique([*union["limitations"], "union_provenance_limit"])
            reasons.append("union_provenance_limit")
            omitted, cost = cost, 0
        remaining_links -= cost
        union["coverage"] = {
            "complete": union["complete"],
            "reasons": _unique([*reasons, *([] if not concurrent else ["concurrent_source_present"])]),
            "event_count": capture["event_count"],
            "payload_bytes": metadata_capture["payload_bytes"] + capture["payload_bytes"],
            "metadata_event_count": metadata_capture["event_count"],
            "metadata_payload_bytes": metadata_capture["payload_bytes"],
            "provenance_links": cost,
            "omitted_count": metadata_capture["omitted_count"] + capture["omitted_count"],
            "omitted_provenance_links": omitted,
        }
        basket["payment_union"] = union


def _basket_candidate(group):
    return (
        len({line["key"] for line in group["lines"]}) >= 2
        and bool(group["sales"])
        and group["sale_port"] is not None
        and any(port != group["sale_port"] for port in group["ports"])
    )


def _basket_identity(group):
    return _hash(
        [
            BASKET_ID_VERSION,
            sorted(group["ports"]),
            group["sale_port"],
            [line["row"]["event_id"] for line in group["lines"]],
            [part["row"]["event_id"] for part in group["sales"]],
        ]
    )


def _basket_context(group):
    profile, source = group["profile"], group.get("sale_source", {})
    unique_origin = len(group["ports"]) == 1 and all(line["port"] is not None for line in group["lines"])
    return {
        "ship": profile.get("ship"),
        "ship_name": profile.get("ship_name"),
        "ship_ident": profile.get("ship_ident"),
        "ship_id": profile.get("ship_id"),
        "travel_signature": profile.get("travel_signature"),
        "loadout_at": profile.get("loadout_at"),
        "loadout_event_id": profile.get("loadout_event_id"),
        "cargo_capacity": profile.get("cargo_capacity"),
        "maximum_jump_range": profile.get("maximum_jump_range"),
        "effect": _text(source.get("pp_activity", source.get("target"))),
        "target_power": _text(source.get("controlling_power")),
        "state": _text(source.get("powerplay_state")),
        "player_power": group["power"],
        "rank": group["rank"],
        "origin_same_system": next(iter(group["ports"]))[0] == group["sale_port"][0]
        if unique_origin and group["sale_port"]
        else None,
        "origin_port_observation": group["origin_observation"] if unique_origin else _empty_port_observation(),
        "sale_port_observation": group["sale_observation"],
    }


def _basket_quantities(group, capture_reasons):
    reasons = [*group["reasons"], *capture_reasons]
    excluded = set(reasons).intersection(_BASKET_EXCLUSIONS)
    unknown = set(reasons).intersection(_BASKET_PARTIAL)
    known = not excluded and not unknown
    purchased = sum(line["quantity"] for line in group["lines"])
    sold = sum(part["quantity"] for part in group["sales"])
    remaining = purchased - sold if known else None
    if remaining is not None and remaining > 0:
        reasons.append("basket_quantity_remaining")
    status = "excluded" if excluded else "complete" if known and remaining == 0 else "partial"
    return purchased if known else None, sold if known else None, remaining, status, reasons


def _basket_cost(group, context, payment_ids, rarity):
    count = len(group["lines"]) + len(group["sales"]) + len(_unique(group["cargo"])) + len(payment_ids)
    count += _reference_occurrences(context)
    for line in group["lines"]:
        count += 1 + int(line["inventory_ref"] is not None)
        count += _reference_occurrences(line["origin_observation"])
        for part in line["parts"]:
            source = part["source"] or {}
            count += 1 + int(_integer(source.get("merits_event_id")) is not None)
            proof = _rarity(rarity.get(part["row"]["event_id"], source.get("rarity")))
            count += _reference_occurrences(proof)
    return count


def _basket_record(group, context, quantities, pool, emitted_pool, rarity):
    purchased, sold, remaining, status, reasons = quantities
    sale_ids = [part["row"]["event_id"] for part in group["sales"]]
    payment_ids = sorted(
        {
            identity
            for part in group["sales"]
            if (identity := _integer((part["source"] or {}).get("merits_event_id"))) is not None
        }
    )
    payment_reasons, known_merits, conflict = (
        [
            *group["other_reasons"],
            "payment_total_incomplete",
            "payment_branch_not_exclusive",
        ],
        0,
        False,
    )
    if context["origin_same_system"] is True:
        payment_reasons.append("origin_same_system")
    if len(group["ports"]) > 1:
        payment_reasons.append("basket_multi_origin_cycle_outside_scope")
    for identity in payment_ids:
        payment = pool.get(identity)
        if payment is None:
            payment_reasons.append("payment_unmeasured")
            continue
        payment_reasons.extend(payment["limitations"])
        conflict |= payment["status"] == "conflict"
        if (
            identity in emitted_pool
            and payment["status"] in {"assigned", "shared"}
            and set(payment["sale_event_ids"]).issubset(sale_ids)
        ):
            known_merits += payment["assigned_merits"]
        elif not set(payment["sale_event_ids"]).issubset(sale_ids):
            payment_reasons.append("shared_payment_identity")
    lines = []
    for line in sorted(group["lines"], key=lambda item: (item["key"], item["row"]["event_id"])):
        parts = []
        for part in line["parts"]:
            source, row = part["source"] or {}, part["row"]
            proof = _rarity(rarity.get(row["event_id"], source.get("rarity")))
            if proof["value"] is None:
                payment_reasons.append("rarity_unknown")
            if proof["relation"] == "after":
                payment_reasons.append("rarity_observed_after")
            if proof["status"] in {"budget_exhausted", "invalid", "conflict"}:
                payment_reasons.append("rarity_" + proof["status"])
            parts.append(
                {
                    "sale_event_id": row["event_id"],
                    "sold_at": row["timestamp"],
                    "quantity": part["quantity"],
                    "total_sale": _integer(source.get("total_sale")),
                    "avg_price_paid": _integer(source.get("avg_price_paid")),
                    "merits_event_id": _integer(source.get("merits_event_id")),
                    "assigned_merits": _integer(source.get("merits")),
                    "rarity": proof,
                }
            )
        line_known = not set([*line["reasons"], *group["reasons"], *reasons]).intersection(
            (*_BASKET_EXCLUSIONS, *_BASKET_PARTIAL[:-1])
        )
        lines.append(
            {
                "commodity": line["key"],
                "purchase_event_id": line["row"]["event_id"],
                "purchase_at": line["row"]["timestamp"],
                "origin_key": list(line["port"]) if line["port"] is not None else None,
                "origin_port_observation": deepcopy(line["origin_observation"]),
                "initial_inventory_event_id": line["inventory_ref"],
                "initial_quantity": line["initial"],
                "purchased_quantity": line["quantity"],
                "sold_quantity": line["sold"] if line_known else None,
                "remaining_quantity": line["remaining"] if line_known else None,
                "sale_parts": parts,
                "limitations": _basket_reasons([*line["reasons"], *group["reasons"], *reasons]),
            }
        )
    return {
        "basket_id": _basket_identity(group),
        "origin_key": list(next(iter(group["ports"])))
        if len(group["ports"]) == 1 and all(line["port"] is not None for line in group["lines"])
        else None,
        "sale_key": list(group["sale_port"]),
        "source_context": deepcopy(context),
        "purchase_event_ids": [line["row"]["event_id"] for line in group["lines"]],
        "sale_event_ids": sale_ids,
        "cargo_event_ids": _unique(group["cargo"]),
        "first_purchase_at": group["started_at"],
        "last_sale_at": group["ended_at"],
        "lines": lines,
        "purchased_quantity": purchased,
        "sold_quantity": sold,
        "remaining_quantity": remaining,
        "quantity_status": status,
        "payment_event_ids": payment_ids,
        "known_assigned_merits": known_merits,
        "assigned_merits": None,
        "payment_status": "conflict" if conflict else "incomplete",
        "limitations": _basket_reasons(reasons, payment_reasons),
    }


def _basket_comparison(group):
    context = _basket_context(group)
    fields = ("ship_id", "travel_signature", "effect", "target_power", "state", "player_power")
    return (
        sorted(group["ports"]),
        group["sale_port"],
        sorted((line["key"], line["quantity"]) for line in group["lines"]),
        tuple(context.get(key) for key in fields),
    ), all(context.get(key) is not None for key in fields)


def _basket_observations(events, sources, rarity, budget, legacy, rules, address, seeds, diagnostics, legacy_cycles):
    capture_reasons = [reason for reason in legacy["reasons"] if reason in _BASKET_PARTIAL]
    reasons = list(capture_reasons)
    ledger = _BasketLedger(events, sources, rarity, legacy, seeds, diagnostics)
    groups = ledger.run()
    reasons.extend(ledger.issues)
    pool = _basket_payment_pool(sources, events, rules, legacy["start"], legacy["end"])
    payments, baskets, cycles, used, lines_used, omitted = [], [], [], 0, 0, 0
    remaining_links = budget.max_provenance_links - legacy["provenance_links"]
    for payment in pool.values():
        cost = 1 + len(payment["sale_event_ids"])
        if cost > remaining_links - used:
            reasons.append("provenance_limit")
            continue
        used += cost
        payments.append(deepcopy(payment))
    emitted_pool = {payment["merits_event_id"] for payment in payments}
    emitted, quantitative = {}, {}
    for group in sorted(groups, key=lambda item: (item["ended_at"] or "", _basket_identity(item))):
        if not _basket_candidate(group):
            if group["sales"] and group["sale_port"] is None:
                reasons.append("coverage_incomplete")
            continue
        # The consulted system never supplies a missing sale identity.
        if group["sale_port"][0] != address:
            continue
        quantities = _basket_quantities(group, capture_reasons)
        quantitative[id(group)] = quantities
        context = _basket_context(group)
        payment_ids = {
            identity
            for part in group["sales"]
            if (identity := _integer((part["source"] or {}).get("merits_event_id"))) is not None
        }
        cost = _basket_cost(group, context, payment_ids, rarity)
        if len(group["lines"]) > budget.max_sales - lines_used or cost > remaining_links - used:
            omitted += 1
            reasons.append("provenance_limit")
            continue
        stock = _basket_stock(group, ledger)
        group["stock_movement"] = group.get("stock_movement", False) or any(key["movements"] for key in stock["keys"])
        cost += _reference_occurrences(stock)
        if len(group["lines"]) > budget.max_sales - lines_used or cost > remaining_links - used:
            omitted += 1
            reasons.append("provenance_limit")
            continue
        used += cost
        lines_used += len(group["lines"])
        record = _basket_record(group, context, quantities, pool, emitted_pool, rarity)
        record["stock_balance"] = stock
        baskets.append(record)
        emitted[id(group)] = record
    # Raw completions and barriers are indexed before any admission or output
    # quota. An excluded, mono-key, same-port or omitted predecessor is not skipped.
    previous = {}
    for group in groups:
        if not group["sales"]:
            if group.get("stock_endpoint"):
                previous.clear()
            continue
        port = group["sales"][-1]["port"]
        before = previous.get(port)
        for part in group["sales"]:
            if part["row"]["timestamp"] == group["ended_at"]:
                previous[part["port"]] = group
        record = emitted.get(id(group))
        if before is None or record is None or record["quantity_status"] != "complete":
            continue
        # Keep the raw predecessor above, including omitted/excluded groups.
        # Multi-origin observations never establish either end of a cycle.
        if len(before["ports"]) != 1 or len(group["ports"]) != 1:
            continue
        if any(item.get("stock_endpoint") and not item["closed"] for item in (before, group)):
            continue
        if any(
            item.get("stock_movement") or len({line["key"] for line in item["lines"]}) != len(item["lines"])
            for item in (before, group)
        ):
            continue
        if len(cycles) >= budget.max_cycles - legacy_cycles:
            reasons.append("cycle_limit")
            continue
        start, end = before["sales"][-1]["row"], group["sales"][-1]["row"]
        segment = [row for row in events if start["timestamp"] < row["timestamp"] <= end["timestamp"]]
        cycle_reasons = []
        key_before, known_before = _basket_comparison(before)
        key_after, known_after = _basket_comparison(group)
        if key_before != key_after or not known_before or not known_after:
            cycle_reasons.append("cycle_context_changed")
        if id(before) not in emitted or emitted[id(before)]["quantity_status"] != "complete":
            cycle_reasons.append("coverage_incomplete")
        if any(start["timestamp"] < at <= end["timestamp"] for at in ledger.barriers):
            cycle_reasons.append("cycle_events_missing")
        if any(row["event_id"] in ledger.ambiguous for row in segment):
            cycle_reasons.append("chronological_order_ambiguous")
        if any(row["event"] in INTERRUPTIONS for row in segment):
            cycle_reasons.append("cycle_interrupted")
        if any(row["event"] == "Synthesis" for row in segment):
            cycle_reasons.append("cycle_context_changed")
        for row in segment:
            if row["event"] == "Loadout":
                qualification = ledger.qualification(row)
                if qualification:
                    cycle_reasons.extend(qualification)
                elif (
                    profile_reason := _basket_profile_reason(
                        group["profile"], _profile(row["payload"], row["event_id"], row["timestamp"])
                    )
                ) is not None:
                    cycle_reasons.append(profile_reason)
        context = record["source_context"]
        if any(
            (observation := context[name])["event_id"] is None
            or not start["timestamp"] < observation["observed_at"] < end["timestamp"]
            for name in ("origin_port_observation", "sale_port_observation")
        ):
            cycle_reasons.append("cycle_docking_missing")
        if any(not start["timestamp"] < line["purchase_at"] <= end["timestamp"] for line in record["lines"]):
            cycle_reasons.append("cycle_events_missing")
        seconds = (_moment(end["timestamp"]) - _moment(start["timestamp"])).total_seconds()
        if seconds <= 0:
            cycle_reasons.append("invalid_duration")
        cost = 2 + len(segment) + len(record["sale_event_ids"]) + len(record["payment_event_ids"])
        if cost > remaining_links - used:
            reasons.append("provenance_limit")
            continue
        used += cost
        cycles.append(
            {
                "start_basket_id": _basket_identity(before),
                "end_basket_id": record["basket_id"],
                "start_sale_event_id": start["event_id"],
                "end_sale_event_id": end["event_id"],
                "started_at": start["timestamp"],
                "ended_at": end["timestamp"],
                "anchor": "sale_to_sale",
                "scope": "basket_completion",
                "seconds": seconds,
                "complete": not cycle_reasons,
                "source_refs": [row["event_id"] for row in segment],
                "sale_event_ids": list(record["sale_event_ids"]),
                "payment_event_ids": list(record["payment_event_ids"]),
                "assigned_merits": None,
                "merits_per_hour": None,
                "limitations": _unique([*cycle_reasons, *record["limitations"], "incidental_time_included"]),
            }
        )
    reasons = _unique(reasons)
    coverage = {
        "complete": not reasons,
        "reasons": reasons,
        "basket_count": len(baskets),
        "complete_basket_count": sum(item["quantity_status"] == "complete" for item in baskets),
        "partial_basket_count": sum(item["quantity_status"] == "partial" for item in baskets),
        "excluded_basket_count": sum(item["quantity_status"] == "excluded" for item in baskets),
        "cycle_count": len(cycles),
        "payment_count": len(payments),
        "omitted_count": omitted,
        "legacy_cycle_count": legacy_cycles,
        "combined_cycle_count": legacy_cycles + len(cycles),
        "legacy_provenance_links": legacy["provenance_links"],
        "basket_provenance_links": used,
        "combined_provenance_links": legacy["provenance_links"] + used,
    }
    return {
        "method_version": BASKET_METHOD_VERSION,
        "scope": "received_local_one_or_two_origin_baskets",
        "baskets": baskets,
        "cycles": cycles,
        "payments": payments,
        "coverage": coverage,
    }


def derive(
    events,
    sales,
    rarity=None,
    *,
    now: datetime,
    power: str | None,
    system_address: int,
    current=None,
    rules: GameRules,
    coverage=None,
    budget: ReadBudget = DEFAULT_READ_BUDGET,
    include_baskets: bool = False,
) -> dict[str, Any]:
    """Project supplied local observations; never infer rarity from a reward."""
    if type(include_baskets) is not bool:
        raise TypeError("include_baskets must be a bool")
    return _derive(
        events,
        sales,
        rarity,
        now=now,
        power=power,
        system_address=system_address,
        current=current,
        rules=rules,
        coverage=coverage,
        budget=budget,
        include_baskets=include_baskets,
    )


def _derive(
    events,
    sales,
    rarity,
    *,
    now,
    power,
    system_address,
    current,
    rules,
    coverage,
    budget,
    include_baskets,
    seed_diagnostics=None,
    checkpoint=None,
):
    info = {
        "start": _stamp(now - timedelta(days=budget.history_days)),
        "end": _stamp(now),
        "complete": True,
        "event_count": 0,
        "sale_count": 0,
        "omitted_count": 0,
        "reasons": [],
        "rarity_usage": {},
    }
    if coverage:
        info.update(coverage)
        info["reasons"] = list(coverage.get("reasons", []))
    received_seeds = set() if include_baskets else None
    received_sales = [] if include_baskets else None
    ordered = _events(events, budget, info, received_seeds=received_seeds, checkpoint=checkpoint)
    contexts, observed_current = _contexts(ordered, checkpoint=checkpoint)
    # Live navigation/cargo facts do not replace a confirmed native Loadout.
    live = dict(current) if current else {}
    if live.get("hold_known") is not True:
        live.pop("hold", None)
    active = {
        **observed_current,
        **{
            key: _safe_json(value)
            for key, value in live.items()
            if key
            not in {
                "ship_id",
                "cargo_capacity",
                "maximum_jump_range",
                "travel_signature",
                "loadout_at",
                "loadout_event_id",
            }
        },
    }
    if power is not None or active.get("player_power") is None:
        active["player_power"] = power
    lots = _lots(
        sales,
        rarity or {},
        contexts,
        ordered,
        system_address,
        budget,
        info,
        rules,
        received_sales=received_sales,
        checkpoint=checkpoint,
    )
    cycles = _cycles(lots, ordered, budget, info, checkpoint=checkpoint)
    groups = _groups(lots, cycles, checkpoint=checkpoint)
    reasons = []
    activity = rules.activities.get(ACTIVITY)
    effect = active.get("effect")
    effect_status, effect_reason = rare_eligibility.decision(
        activity,
        effect,
        active.get("target_power"),
        state=active.get("state"),
        acquisition_power_present=active.get("rare_acquisition_power_present"),
    )
    if effect_reason:
        reasons.append(effect_reason)
    if active.get("carrier_blocks") and activity and not activity.works_with_stronghold_carrier:
        reasons.append("stronghold_carrier_blocks")
    for field, reason in (
        ("market_open", "market_closed"),
        ("pad_fits", "pad_incompatible"),
        ("legality", "illegal_cargo"),
    ):
        if active.get(field) is False:
            reasons.append(reason)
        elif active.get(field) is not True:
            reasons.append(field + "_unknown")
    blocked = {
        "effect_ineligible",
        "rare_acquisition_power_not_observed",
        "stronghold_carrier_blocks",
        "market_closed",
        "pad_incompatible",
        "illegal_cargo",
    }
    eligibility = {
        "status": "blocked" if blocked.intersection(reasons) else "conditional" if reasons else "applicable",
        "effect_eligibility": effect_status,
        "reasons": reasons,
    }
    info.update(event_count=len(ordered), sale_count=len(lots), reasons=_unique(info["reasons"]))
    info["complete"] = info["complete"] and not info["reasons"]
    proposals = [_proposal([group], active, eligibility, info) for group in _cooperative(groups, checkpoint)]
    proposal = next(
        (value for value in proposals if value["status"] == "conditional"),
        next(
            (
                value
                for group, value in zip(groups, proposals, strict=True)
                if group["observed_merits_per_hour"] is not None
            ),
            proposals[0] if proposals else _proposal([], active, eligibility, info),
        ),
    )
    result = {
        "method_version": METHOD_VERSION,
        "activity_key": ACTIVITY,
        "system_address": system_address,
        "at": _stamp(now),
        "eligibility": eligibility,
        "current": active,
        "lots": lots,
        "cycles": cycles,
        "groups": groups,
        "proposal": proposal,
        "coverage": info,
        "travel_timing": _travel_timing(ordered, checkpoint=checkpoint),
    }
    if include_baskets:
        result["basket_observations"] = _basket_observations(
            ordered,
            received_sales,
            rarity or {},
            budget,
            info,
            rules,
            system_address,
            received_seeds,
            seed_diagnostics,
            len(cycles),
        )
    return result


def project_for_ship(data: Mapping[str, Any], selected: Mapping[str, Any]) -> dict[str, Any]:
    """Re-evaluate received cycles for an admitted private identity, without I/O or volume scaling."""
    from copy import deepcopy

    result = deepcopy(data)
    active = result.setdefault("current", {})
    payload = selected.get("payload") or {}
    profile = _profile(payload, (selected.get("loadout_ref") or {}).get("event_id"), selected.get("at"))
    active.update(profile)
    if selected.get("is_current") is not True or selected.get("cargo_qualified") is not True:
        active.update(hold_known=False, cargo_count=None, hold={})
    else:
        active.update(hold_known=True, cargo_count=selected.get("cargo_count"))
    admitted = set(selected.get("admissible_loadout_ids") or [])
    compatible = (
        [
            group
            for group in result.get("groups", [])
            if group.get("source_loadout_ids") and all(identity in admitted for identity in group["source_loadout_ids"])
        ]
        if selected.get("status") == "received"
        else []
    )
    proposals = [
        _proposal(
            [group],
            active,
            result.get("eligibility") or {"status": "unknown", "reasons": []},
            result.get("coverage") or {"complete": False},
        )
        for group in compatible
    ]
    result["proposal"] = next(
        (value for value in proposals if value["status"] == "conditional"),
        proposals[0]
        if proposals
        else {
            "status": "incomplete",
            "merits_per_hour": None,
            "reasons": ["selected_ship_reference_missing"],
        },
    )
    return result


def _forecast_payment_scopes(lots, rows, *, checkpoint=None):
    """Tie a received sale and its assigned payment to one native owner."""
    scoped = {
        row["event_id"]: (row["event"], row["commander_scope"])
        for row in _cooperative(rows, checkpoint)
        if row.get("commander_scope") is not None
    }
    result = {}
    for lot in _cooperative(lots, checkpoint):
        sale = scoped.get(lot["sale_event_id"])
        if (
            sale is not None
            and sale[0] == "MarketSell"
            and scoped.get(lot["merits_event_id"])
            == (
                "PowerplayMerits",
                sale[1],
            )
        ):
            result[lot["sale_event_id"]] = sale[1]
    return result


def _capture_common(conn, *, now, budget, include_baskets, checkpoint=None, include_price_proof=False):
    """Acquire native events and seeds once inside the caller snapshot."""
    end = _stamp(now)
    start = _stamp(now - timedelta(days=budget.history_days))
    native_start = _stamp(now - timedelta(days=budget.history_days + 2))
    native_end = _stamp(now + timedelta(days=2))
    seed_end = _stamp(now - timedelta(days=budget.history_days - 2))
    conn.create_function("rare_utc_key", 1, _key, deterministic=True)
    extra_events = ("CarrierJump", "ClearSavedGame", "NewCommander") if include_price_proof else ()
    captured_events = (*EVENTS, *extra_events)
    marks = ",".join("?" for _ in captured_events)
    info = {"start": start, "end": end, "complete": True, "reasons": [], "omitted_count": 0, "rarity_usage": {}}
    seed_diagnostics = {} if include_baskets else None
    rows = []
    used = 0
    scope_condition = "" if include_price_proof else "event IN ('MarketSell','PowerplayMerits') AND "
    # Select compact index entries before opening payloads and charging their quota in UTC order.
    cursor = conn.execute(
        "WITH chosen AS MATERIALIZED (SELECT event_id AS chosen_id, rare_utc_key(timestamp) AS utc"
        f" FROM journal_events WHERE event IN ({marks}) AND timestamp>=? AND timestamp<=?"
        " AND rare_utc_key(timestamp) BETWEEN ? AND ? ORDER BY utc DESC,event_id DESC LIMIT ?)"
        " SELECT event_id,timestamp,event,system_address,market_id,length(CAST(payload AS BLOB)) AS payload_bytes,"
        f" CASE WHEN {scope_condition}typeof(commander_scope)='text'"
        " AND length(CAST(commander_scope AS BLOB))=64 THEN commander_scope END AS commander_scope,"
        " CASE WHEN length(CAST(payload AS BLOB)) <= ? THEN payload ELSE NULL END AS payload"
        " FROM chosen CROSS JOIN journal_events ON event_id=chosen_id ORDER BY utc DESC,chosen_id DESC",
        (*captured_events, native_start, native_end, start, end, budget.max_events + 1, budget.max_payload_bytes),
    )
    for index, row in enumerate(_cooperative(cursor, checkpoint)):
        if index == budget.max_events:
            info["reasons"].append("event_limit")
            info["omitted_count"] += 1
            break
        row = dict(row)
        if row["payload"] is None or row["payload_bytes"] > budget.max_total_payload_bytes - used:
            row["payload"] = "{}"
            info["reasons"].append("payload_budget_exceeded")
        else:
            used += row["payload_bytes"]
        rows.append(row)
    # Metadata and payloads share this read snapshot; seeds are contextual only.
    for family in _cooperative(
        (
            ("LoadGame", "ShipyardSwap", "ShipyardNew"),
            ("Loadout",),
            ("Cargo",),
            ("Powerplay",),
            ("PowerplayRank",),
        ),
        checkpoint,
    ):
        family_marks = ",".join("?" for _ in family)
        seeds = conn.execute(
            "SELECT event_id,timestamp,event,system_address,market_id,"
            "length(CAST(payload AS BLOB)) AS payload_bytes"
            f" FROM journal_events WHERE event IN ({family_marks}) AND timestamp < ?"
            " ORDER BY timestamp DESC,event_id DESC LIMIT 129",
            (*family, seed_end),
        ).fetchall()
        valid = [row for row in seeds if _key(row["timestamp"]) is not None and _key(row["timestamp"]) < start]
        if len(seeds) == 129:
            info["reasons"].append("context_seed_limit")
            valid = []
        seed = max(valid, key=lambda row: (_key(row["timestamp"]), row["event_id"]), default=None)
        if seed is not None:
            seeded = dict(seed)
            size = seeded["payload_bytes"]
            if seed_diagnostics is not None:
                seed_diagnostics[seeded["event_id"]] = {
                    "qualified": True,
                    "ambiguous": sum(_key(row["timestamp"]) == _key(seed["timestamp"]) for row in valid) > 1,
                }
            if size > budget.max_payload_bytes or size > budget.max_total_payload_bytes - used:
                seeded["payload"] = "{}"
                info["reasons"].append("payload_budget_exceeded")
                if seed_diagnostics is not None:
                    seed_diagnostics[seeded["event_id"]]["qualified"] = False
            else:
                used += size
                seeded["payload"] = conn.execute(
                    "SELECT payload FROM journal_events WHERE event_id=?", (seeded["event_id"],)
                ).fetchone()[0]
            seeded["_context_seed"] = True
            rows.append(seeded)
    return rows, used, info, seed_diagnostics, start, end, native_start, native_end


def _native_sale_proofs(rows, lots, *, budget, coverage, checkpoint):
    """Attest strictly scoped Docked-to-sale pairs from the captured native stream."""
    from emerit.rare_nearby import _known_fixed_type

    info = {**coverage, "reasons": list(coverage.get("reasons") or ())}
    events = _events(rows, budget, info, checkpoint=checkpoint)
    if info["reasons"]:
        return {}
    quotes = {
        lot["sale_event_id"]: lot
        for lot in _cooperative(lots, checkpoint)
        if isinstance(lot.get("native_sale_quote"), Mapping)
    }
    if not quotes:
        return {}
    reset_events = {
        "Location",
        "FSDJump",
        "CarrierJump",
        "Undocked",
        "LoadGame",
        "Shutdown",
        "Died",
        "ShipyardSwap",
        "ShipyardNew",
        "ClearSavedGame",
        "NewCommander",
    }
    ambiguous = {
        row["timestamp"] for row in _cooperative(events, checkpoint) if row["event"] in reset_events | {"Docked"}
    }
    transition_counts = {}
    for row in _cooperative(events, checkpoint):
        if row["event"] in reset_events | {"Docked"}:
            transition_counts[row["timestamp"]] = transition_counts.get(row["timestamp"], 0) + 1
    address = None
    dock = None
    proofs = {}
    for row in _cooperative(events, checkpoint):
        payload, kind, scope = row["payload"], row["event"], row.get("commander_scope")
        if dock is not None and scope != dock["scope"]:
            dock = None
        if row.get("system_address") is not None:
            address = _integer(row["system_address"])
        if kind in {"Location", "FSDJump", "CarrierJump"}:
            address = _integer(payload.get("SystemAddress")) or address
        if kind in reset_events:
            dock = None
        elif kind == "Docked":
            market = _integer(payload.get("MarketID"))
            station_type = payload.get("StationType")
            station_name = payload.get("StationName")
            carrier = (
                classify_station(
                    station_type,
                    station_name if isinstance(station_name, str) else None,
                    market_id=market,
                )[0]
                if isinstance(station_type, str) and station_type.strip()
                else None
            )
            dock = (
                {
                    "event_id": row["event_id"],
                    "at": row["timestamp"],
                    "scope": scope,
                    "market_id": market,
                    "system_address": address,
                }
                if carrier is False
                and _known_fixed_type(station_type)
                and market is not None
                and market > 0
                and row.get("market_id") in (None, market)
                and isinstance(scope, str)
                and len(scope.encode("utf-8")) == 64
                else None
            )
        elif kind == "MarketSell" and dock is not None and row["event_id"] in quotes:
            lot = quotes[row["event_id"]]
            quote = lot["native_sale_quote"]
            quantity = _integer(payload.get("Count"))
            price = _integer(payload.get("SellPrice"))
            if (
                row["timestamp"] in ambiguous
                or transition_counts.get(dock["at"], 0) != 1
                or dock["at"] >= row["timestamp"]
                or type(dock["event_id"]) is not int
                or dock["event_id"] <= 0
                or type(row["event_id"]) is not int
                or row["event_id"] <= 0
                or address != dock["system_address"]
                or dock["market_id"] != quote.get("market_id")
                or _integer(payload.get("MarketID")) != dock["market_id"]
                or _symbol(payload.get("Type")) != quote.get("commodity")
                or _key(quote.get("observed_at")) != row["timestamp"]
                or market_law.sale_legality(payload, row["timestamp"]) is not True
                or price is None
                or price <= 0
                or price != quote.get("price")
                or quantity is None
                or quantity <= 0
                or quantity != lot.get("quantity")
                or _integer(payload.get("TotalSale")) != price * quantity
            ):
                continue
            proofs[row["event_id"]] = {
                "version": "native_sale_1",
                "sale_event_id": row["event_id"],
                "dock_event_id": dock["event_id"],
                "system_address": address,
                "market_id": dock["market_id"],
                "commodity": quote["commodity"],
                "observed_at": quote["observed_at"],
                "price": price,
                "quantity": quantity,
                "scope": scope,
            }
    return proofs


def _enrich_station_names(conn, result):
    """Attach existing station names to qualified lots without new observations."""
    market_ids = sorted(
        {value[key] for value in result["lots"] for key in ("market_id", "source_market_id") if value[key] is not None}
    )
    if market_ids:
        # At most two native identities per retained local lot, no global lookup.
        marks = ",".join("?" for _ in market_ids)
        names = {
            row["market_id"]: row["station_name"]
            for row in conn.execute(
                f"SELECT m.market_id,COALESCE(s.station_name,m.station_name) AS station_name FROM markets m"
                f" LEFT JOIN stations s ON s.market_id=m.market_id WHERE m.market_id IN ({marks})"
                f" UNION ALL SELECT s.market_id,s.station_name FROM stations s WHERE s.market_id IN ({marks})"
                " AND NOT EXISTS(SELECT 1 FROM markets m WHERE m.market_id=s.market_id)",
                (*market_ids, *market_ids),
            )
        }
        for value in result["lots"]:
            value["source_station"] = value["source_station"] or names.get(value["source_market_id"])
            value["sale_station"] = value["sale_station"] or names.get(value["market_id"])
        for value in result["groups"]:
            value["source_station"] = value["source_station"] or names.get(value["source_market_id"])
            value["sale_station"] = value["sale_station"] or names.get(value["sale_market_id"])


def load(
    conn: sqlite3.Connection,
    rules: GameRules,
    *,
    now: datetime,
    power: str | None,
    system_address: int,
    current=None,
    budget: ReadBudget = DEFAULT_READ_BUDGET,
    include_baskets: bool = False,
    checkpoint=None,
) -> dict[str, Any]:
    """Read one coherent local snapshot, with pre-window seeds and no writes."""
    if type(include_baskets) is not bool:
        raise TypeError("include_baskets must be a bool")
    conn.execute("SAVEPOINT rare_local_read")
    try:
        rows, used, info, seed_diagnostics, start, end, native_start, native_end = _capture_common(
            conn, now=now, budget=budget, include_baskets=include_baskets, checkpoint=checkpoint
        )
        sales = [
            dict(row)
            for row in conn.execute(
                "SELECT s.*,j.timestamp AS native_sold_at FROM sales s"
                " LEFT JOIN journal_events j ON j.event_id=s.event_id AND j.event='MarketSell'"
                " WHERE s.system_address=? AND s.mined=0 AND s.avg_price_paid>0"
                " AND s.sold_at>=? AND s.sold_at<=?"
                " AND rare_utc_key(COALESCE(j.timestamp,s.sold_at))>=?"
                " AND rare_utc_key(COALESCE(j.timestamp,s.sold_at))<=?"
                " ORDER BY rare_utc_key(COALESCE(j.timestamp,s.sold_at)) DESC,s.event_id DESC LIMIT ?",
                (system_address, native_start, native_end, start, end, budget.max_sales + 1),
            )
        ]
        if len(sales) > budget.max_sales:
            sales.pop()
            info["reasons"].append("sale_limit")
            info["omitted_count"] += 1
        facts = []
        for sale in sales:
            quantity = _integer(sale.get("tons"))
            total, avg = _integer(sale.get("total_sale")), _integer(sale.get("avg_price_paid"))
            if not quantity or total is None or not avg:
                continue
            facts.append(
                MarketSaleFact(
                    sale["event_id"],
                    sale["native_sold_at"] or sale["sold_at"],
                    sale["market_id"],
                    system_address,
                    sale["commodity"],
                    sale["star_system"],
                    sale["pp_activity"],
                    quantity,
                    total,
                    avg,
                    _ratio(total / quantity - avg, avg) or 0.0,
                    _integer(sale["merits"]),
                    sale["merits_event_id"],
                    None,
                )
            )
        reader = MarketRarityReader(repo.MarketSnapshotSource(conn), rarity_items)
        resolved = reader.resolve_many(facts, budget=RarityBudget())
        rarity = {fact.event_id: fact.rarity for fact in resolved}
        info["rarity_usage"] = asdict(reader.usage)
        context = dict(current) if current else {}
        system = conn.execute(
            "SELECT controlling_power,powerplay_state,powers,conflict_progress FROM systems WHERE system_address=?",
            (system_address,),
        ).fetchone()
        if system:
            context.update(
                target_power=system["controlling_power"],
                state=system["powerplay_state"],
                rare_acquisition_power_present=rare_eligibility.acquisition_presence(
                    system["powerplay_state"], power, system["powers"], system["conflict_progress"]
                ),
                effect=activity_for(
                    system["controlling_power"],
                    system["powerplay_state"],
                    power or "",
                    rules.hostile_states,
                    stored_powers(system["powers"], system["conflict_progress"]),
                ),
            )
        result = _derive(
            rows,
            sales,
            rarity,
            now=now,
            power=power,
            system_address=system_address,
            current=context,
            rules=rules,
            coverage=info,
            budget=budget,
            include_baskets=include_baskets,
            seed_diagnostics=seed_diagnostics,
            checkpoint=checkpoint,
        )
        result["forecast_payment_scopes"] = _forecast_payment_scopes(result["lots"], rows, checkpoint=checkpoint)
        _enrich_station_names(conn, result)
        if include_baskets:
            _attach_basket_payment_unions(conn, result, rows, sales, rules, budget, used)
        return result
    finally:
        conn.execute("RELEASE SAVEPOINT rare_local_read")


def load_many(
    conn: sqlite3.Connection,
    rules: GameRules,
    *,
    now: datetime,
    power: str,
    system_addresses: tuple[int, ...] | list[int],
    checkpoint,
    cleanup,
    budget: ReadBudget = DEFAULT_READ_BUDGET,
    max_systems: int = 16,
    rarity_budget=None,
) -> dict[str, Any]:
    """Read bounded B facts from one native capture and the caller's snapshot.

    Incomplete B results are withheld: a truncated history must never imply an
    absent payment. The caller owns the database/power identity and cancellation.
    """
    if (
        not isinstance(now, datetime)
        or now.tzinfo is None
        or now.utcoffset() is None
        or not isinstance(power, str)
        or not power.strip()
        or not isinstance(system_addresses, (tuple, list))
        or len(system_addresses) > 80
        or any(type(address) is not int or address <= 0 for address in system_addresses)
        or type(max_systems) is not int
        or not 0 < max_systems <= 16
        or not callable(checkpoint)
        or not callable(cleanup)
        or not isinstance(budget, ReadBudget)
    ):
        raise ValueError("Invalid bounded rare measurement request")
    ordered = tuple(dict.fromkeys(system_addresses))
    targets = ordered[:max_systems]
    report: dict[str, Any] = {
        "facts_by_system": {},
        "coverage": {
            "requested": len(ordered),
            "examined": 0,
            "complete": len(ordered) == len(targets),
            "reasons": [] if len(ordered) == len(targets) else ["system_limit"],
        },
    }
    if not targets:
        return report
    parent_checkpoint = checkpoint
    work_left = min(640_000, max(32_768, 32 * budget.max_events))

    class _SharedWorkLimit(Exception):
        pass

    def charge_work():
        nonlocal work_left
        if work_left <= 0:
            raise _SharedWorkLimit
        work_left -= 1

    def check_work():
        parent_checkpoint()

    check_work._rare_work_charge = charge_work
    checkpoint = check_work
    checkpoint()
    conn.execute("SAVEPOINT rare_local_multi")
    try:
        proof_rows, _used, info, _seeds, start, end, native_start, native_end = _capture_common(
            conn, now=now, budget=budget, include_baskets=False, checkpoint=checkpoint, include_price_proof=True
        )
        rows = [row for row in _cooperative(proof_rows, checkpoint) if row["event"] in EVENTS]
        checkpoint()
        marks = ",".join("?" for _ in targets)
        cursor = conn.execute(
            "SELECT s.*,j.timestamp AS native_sold_at FROM sales s"
            " LEFT JOIN journal_events j ON j.event_id=s.event_id AND j.event='MarketSell'"
            f" WHERE s.system_address IN ({marks}) AND s.mined=0 AND s.avg_price_paid>0"
            " AND s.sold_at>=? AND s.sold_at<=?"
            " AND rare_utc_key(COALESCE(j.timestamp,s.sold_at))>=?"
            " AND rare_utc_key(COALESCE(j.timestamp,s.sold_at))<=?"
            " ORDER BY rare_utc_key(COALESCE(j.timestamp,s.sold_at)) DESC,s.event_id DESC LIMIT ?",
            (*targets, native_start, native_end, start, end, budget.max_sales + 1),
        )
        sales = [dict(row) for row in _cooperative(cursor, checkpoint)]
        if len(sales) > budget.max_sales:
            sales.pop()
            info["reasons"].append("sale_limit")
            info["omitted_count"] += 1
        # The derived table has no uniqueness constraint on merit references.
        # Check all systems, dates and sale kinds within this same snapshot.
        payments = {
            sale["merits_event_id"]
            for sale in _cooperative(sales, checkpoint)
            if type(sale.get("merits_event_id")) is int and sale["merits_event_id"] > 0
        }
        payment_owners = {}
        if payments:
            payment_marks = ",".join("?" for _ in payments)
            cursor = conn.execute(
                "SELECT merits_event_id,COUNT(*) AS owner_count,MIN(event_id) AS sale_event_id "
                f"FROM sales WHERE merits_event_id IN ({payment_marks}) GROUP BY merits_event_id",
                tuple(sorted(payments)),
            )
            payment_owners = {
                row["merits_event_id"]: (row["owner_count"], row["sale_event_id"])
                for row in _cooperative(cursor, checkpoint)
            }
        unverified_payments = set()
        native_rows = {
            row["event_id"]: row
            for row in _cooperative(rows, checkpoint)
            if row.get("event") in {"MarketSell", "PowerplayMerits"}
        }
        unverified_corrections = set()
        for sale in _cooperative(sales, checkpoint):
            payment = sale.get("merits_event_id")
            if sale.get("merits") is None and payment is None:
                continue
            if (
                type(payment) is not int
                or payment <= 0
                or type(sale.get("event_id")) is not int
                or sale["event_id"] <= 0
                or payment_owners.get(payment) != (1, sale["event_id"])
            ):
                unverified_payments.add(sale["system_address"])
                continue
            native_sale = native_rows.get(sale["event_id"]) or {}
            native_payment = native_rows.get(payment) or {}
            try:
                raw = json.loads(
                    native_payment.get("payload", "{}"),
                    parse_constant=_reject_constant,
                    object_pairs_hook=_unique_members,
                )
                gained = _integer(raw.get("MeritsGained")) if isinstance(raw, dict) else None
            except (ValueError, TypeError, OverflowError, RecursionError):
                gained = None
            scope = native_sale.get("commander_scope")
            if (
                native_sale.get("event") != "MarketSell"
                or native_payment.get("event") != "PowerplayMerits"
                or not isinstance(scope, str)
                or native_payment.get("commander_scope") != scope
                or type(sale.get("merits")) is not int
                or sale["merits"] < 0
                or gained is None
                or sale["merits"] != gained
            ):
                unverified_corrections.add(sale["system_address"])
        grouped_sales = {address: [] for address in targets}
        anchors = []
        for sale in _cooperative(sales, checkpoint):
            grouped_sales[sale["system_address"]].append(sale)
            quantity = _integer(sale.get("tons"))
            total, avg = _integer(sale.get("total_sale")), _integer(sale.get("avg_price_paid"))
            if not quantity or total is None or not avg:
                continue
            anchors.append(
                MarketSaleFact(
                    sale["event_id"],
                    sale["native_sold_at"] or sale["sold_at"],
                    sale["market_id"],
                    sale["system_address"],
                    sale["commodity"],
                    sale["star_system"],
                    sale["pp_activity"],
                    quantity,
                    total,
                    avg,
                    _ratio(total / quantity - avg, avg) or 0.0,
                    _integer(sale["merits"]),
                    sale["merits_event_id"],
                    None,
                )
            )
        reader = MarketRarityReader(repo.MarketSnapshotSource(conn), rarity_items)
        try:
            resolved = reader.resolve_many(
                anchors,
                budget=rarity_budget.remaining() if rarity_budget is not None else RarityBudget(),
                checkpoint=checkpoint,
                strict_sql_errors=True,
            )
        finally:
            if rarity_budget is not None:
                rarity_budget.charge(reader.usage)
        rarity = {fact.event_id: fact.rarity for fact in resolved}
        info["rarity_usage"] = asdict(reader.usage)
        if info["reasons"]:
            report["coverage"]["complete"] = False
            report["coverage"]["reasons"].extend(_unique(info["reasons"]))
            return report
        remaining_links = budget.max_provenance_links
        native_sales = {
            row["event_id"]: row["commander_scope"]
            for row in _cooperative(rows, checkpoint)
            if row.get("event") == "MarketSell" and row.get("commander_scope") is not None
        }
        for address in targets:
            checkpoint()
            if address in unverified_payments:
                report["coverage"]["complete"] = False
                report["coverage"]["reasons"].append("payment_identity_unverified")
                continue
            if address in unverified_corrections:
                report["coverage"]["complete"] = False
                report["coverage"]["reasons"].append("payment_correction_unverified")
                continue
            if remaining_links <= 0:
                report["coverage"]["complete"] = False
                report["coverage"]["reasons"].append("shared_work_limit")
                break
            system = conn.execute(
                "SELECT controlling_power,powerplay_state,powers,conflict_progress FROM systems WHERE system_address=?",
                (address,),
            ).fetchone()
            if system is None:
                report["coverage"]["complete"] = False
                report["coverage"]["reasons"].append("system_context_unavailable")
                continue
            context = {
                "target_power": system["controlling_power"],
                "state": system["powerplay_state"],
                "rare_acquisition_power_present": rare_eligibility.acquisition_presence(
                    system["powerplay_state"], power, system["powers"], system["conflict_progress"]
                ),
                "effect": activity_for(
                    system["controlling_power"],
                    system["powerplay_state"],
                    power,
                    rules.hostile_states,
                    stored_powers(system["powers"], system["conflict_progress"]),
                ),
            }
            local_budget = replace(budget, max_provenance_links=remaining_links)
            facts = _derive(
                rows,
                grouped_sales[address],
                rarity,
                now=now,
                power=power,
                system_address=address,
                current=context,
                rules=rules,
                coverage=info,
                budget=local_budget,
                include_baskets=False,
                checkpoint=checkpoint,
            )
            remaining_links -= facts["coverage"].get("provenance_links", 0)
            report["coverage"]["examined"] += 1
            if not facts["coverage"].get("complete"):
                report["coverage"]["complete"] = False
                report["coverage"]["reasons"].extend(facts["coverage"].get("reasons") or ["incomplete"])
                continue
            if any(
                lot.get("rarity", {}).get("status") in {"budget_exhausted", "invalid", "conflict"}
                for lot in _cooperative(facts["lots"], checkpoint)
            ):
                report["coverage"]["complete"] = False
                report["coverage"]["reasons"].append("rarity_unverified")
                continue
            if facts["current"].get("player_power") != power or facts["system_address"] != address:
                report["coverage"]["complete"] = False
                report["coverage"]["reasons"].append("context_unavailable")
                continue
            _enrich_station_names(conn, facts)
            facts["power"] = power
            facts["forecast_payment_scopes"] = _forecast_payment_scopes(facts["lots"], rows, checkpoint=checkpoint)
            facts["forecast_sale_scopes"] = {
                lot["sale_event_id"]: native_sales[lot["sale_event_id"]]
                for lot in facts["lots"]
                if lot["sale_event_id"] in native_sales
            }
            report["facts_by_system"][address] = facts
        proof_lots = [lot for facts in report["facts_by_system"].values() for lot in facts["lots"]]
        proofs = _native_sale_proofs(proof_rows, proof_lots, budget=budget, coverage=info, checkpoint=checkpoint)
        for address, facts in report["facts_by_system"].items():
            facts["forecast_sale_proofs"] = {
                lot["sale_event_id"]: proofs[lot["sale_event_id"]]
                for lot in facts["lots"]
                if lot["sale_event_id"] in proofs and proofs[lot["sale_event_id"]]["system_address"] == address
            }
        report["coverage"]["reasons"] = _unique(report["coverage"]["reasons"])
        checkpoint()
        return report
    except _SharedWorkLimit:
        parent_checkpoint()
        report["coverage"]["complete"] = False
        report["coverage"]["reasons"] = _unique([*report["coverage"]["reasons"], "shared_work_limit"])
        return report
    finally:
        cleanup(lambda: conn.execute("RELEASE SAVEPOINT rare_local_multi"))
