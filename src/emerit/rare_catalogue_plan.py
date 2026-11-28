# SPDX-License-Identifier: GPL-3.0-or-later
"""Dated prospective offers from a reference catalogue, separate from sale evidence."""

from __future__ import annotations

import math
import sqlite3
import time
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from emerit import market_selection, markets, rare_catalogue, rare_eligibility, ship_role_reader, ship_roles
from emerit.catalog import PAD_RANK
from emerit.powerplay import iso_utc, parse_timestamp
from emerit.travel_estimates import positive

MAX_ORIGINS = 16
MAX_DESTINATIONS = 32
MAX_OFFERS = 16


def _positive(value: Any) -> bool:
    return type(value) is int and value > 0


def _dated(value: Any, now: datetime) -> str | None:
    try:
        moment = parse_timestamp(value) if isinstance(value, str) else None
        return iso_utc(moment) if moment is not None and moment <= now else None
    except (TypeError, ValueError, OverflowError):
        return None


def _matched_role(selected, snapshot: ship_role_reader.Snapshot | None) -> ship_roles.ResolvedRole | None:
    if snapshot is None or snapshot.document.status != "valid":
        return None
    context = snapshot.context("rare_goods")
    reference = selected.get("loadout_ref")
    key = selected.get("selection_key")
    if context is None or not isinstance(reference, Mapping) or not isinstance(key, tuple | list):
        return None
    role = context.role
    if role.ship_key != tuple(key) or role.reference is None or "configuration_unavailable" in role.reasons:
        return None
    source = tuple(reference.get(field) for field in ("file_name", "line_no", "timestamp", "sha256"))
    return role if role.reference.source_key == source else None


def _declared_range(role: ship_roles.ResolvedRole | None, load: int, capacity: int) -> float | None:
    if role is None:
        return None
    if load:
        reference = role.field("reference_load")
        if (
            reference.origin not in {"user", "observed", "legacy"}
            or reference.unit not in {None, "t"}
            or type(reference.value) is not int
            or not load <= reference.value <= capacity
        ):
            return None
    value = ship_roles.range_for_load(role, load)
    return (
        positive(value.value) if value.origin in {"user", "observed", "legacy"} and value.unit in {None, "ly"} else None
    )


def _port(conn, market, selected, selection, now):
    row = conn.execute(
        "SELECT s.*, y.name AS system_name, y.x, y.y, y.z, m.is_carrier AS market_carrier FROM stations s "
        "JOIN systems y ON y.system_address=s.system_address "
        "LEFT JOIN markets m ON m.market_id=s.market_id WHERE s.market_id=?",
        (market,),
    ).fetchone()
    if row is None:
        return None
    value = dict(row)
    address = value["system_address"]
    if (
        value["is_carrier"] != 0
        or value["is_stronghold_carrier"] != 0
        or value["market_carrier"] == 1
        or market in selection.excluded(address)
    ):
        return None
    station = markets.Market(market, value["station_name"], status=value.get("status"))
    if station.moves or (station.closed and _dated(value.get("status_at"), now)):
        return None
    required, offered = selected.get("required_pad"), value.get("max_pad")
    if required in PAD_RANK and offered in PAD_RANK and PAD_RANK[required] > PAD_RANK[offered]:
        return None
    coordinates = tuple(value.get(axis) for axis in ("x", "y", "z"))
    if not all(type(number) in (float, int) and math.isfinite(number) for number in coordinates):
        return None
    return {
        "system_address": address,
        "market_id": market,
        "system_name": value["system_name"],
        "station_name": value["station_name"],
        "coordinates": coordinates,
        "approach_ls": value.get("dist_from_star_ls"),
        "max_pad": offered,
        "pad_known": required in PAD_RANK and offered in PAD_RANK,
    }


def load(
    conn: sqlite3.Connection,
    rules,
    *,
    now: datetime,
    system_address: int,
    selected: Mapping[str, Any],
    candidate: Mapping[str, Any],
    selection: market_selection.Snapshot | None = None,
    role_snapshot: ship_role_reader.Snapshot | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    budget_seconds: float = 3.0,
) -> dict[str, Any]:
    """Read a bounded snapshot; a reference identity never fabricates stock or merit."""
    result = {
        "status": "conditional",
        "planning_offers": [],
        "at": iso_utc(now),
        "reasons": [],
        "coverage": {"complete": False, "scope": "catalogue_and_local_quotes"},
    }
    if selected.get("status") != "received" or not _positive(selected.get("capacity")):
        result.update(status="unavailable", reasons=["selected_equipment_unavailable"])
        return result
    evidence = candidate.get("evidence") or {}
    eligibility, reason = rare_eligibility.decision(
        rules.activities.get("sell_rare_goods"),
        candidate.get("pp_activity"),
        candidate.get("controlling_power"),
        state=candidate.get("powerplay_state"),
        acquisition_power_present=candidate.get(
            "rare_acquisition_power_present", evidence.get("rare_acquisition_power_present")
        ),
    )
    if eligibility != "eligible":
        result.update(status="ineligible" if eligibility == "ineligible" else "unavailable", reasons=[reason])
        return result
    capacity = selected["capacity"]
    role = _matched_role(selected, role_snapshot)
    empty_range = _declared_range(role, 0, capacity)
    selection = selection or market_selection.load(conn)
    deadline = monotonic() + budget_seconds
    ports = {}
    offers = []
    quoted_offer = None
    candidates = 0
    examined = 0
    conn.execute("SAVEPOINT rare_catalogue_plan")
    try:
        target_rows = conn.execute(
            "SELECT market_id FROM stations WHERE system_address=? AND is_carrier=0 "
            "AND is_stronghold_carrier=0 ORDER BY market_id LIMIT ?",
            (system_address, MAX_DESTINATIONS + 1),
        ).fetchall()
        if len(target_rows) > MAX_DESTINATIONS:
            result["reasons"].append("destination_limit")
        targets = []
        for row in target_rows[:MAX_DESTINATIONS]:
            port = _port(conn, row[0], selected, selection, now)
            if port:
                ports[row[0]] = port
                targets.append(row[0])
        for symbol in rare_catalogue.symbols():
            if monotonic() >= deadline:
                result["reasons"].append("time_budget")
                break
            examined += 1
            origins = conn.execute(
                "SELECT o.market_id,o.buy_price,o.supply,COALESCE(o.last_confirmed_at,o.observed_at) "
                "FROM market_observations o "
                "JOIN stations s ON s.market_id=o.market_id "
                "WHERE o.commodity=? AND o.is_latest=1 AND o.buy_price>0 AND o.supply>0 "
                "AND s.is_carrier=0 AND s.is_stronghold_carrier=0 "
                "ORDER BY o.observed_at DESC,o.market_id LIMIT ?",
                (symbol, MAX_ORIGINS + 1),
            ).fetchall()
            if len(origins) > MAX_ORIGINS and "origin_limit" not in result["reasons"]:
                result["reasons"].append("origin_limit")
            for origin in origins[:MAX_ORIGINS]:
                if monotonic() >= deadline:
                    break
                market, ask, stock, at = tuple(origin)
                date = _dated(at, now)
                if not _positive(ask) or not _positive(stock) or date is None:
                    continue
                duplicates = conn.execute(
                    "SELECT obs_id FROM market_observations WHERE market_id=? AND commodity=? AND is_latest=1 LIMIT 2",
                    (market, symbol),
                ).fetchall()
                if len(duplicates) != 1:
                    continue
                if market not in ports:
                    ports[market] = _port(conn, market, selected, selection, now)
                port = ports[market]
                if not port or port["system_address"] == system_address:
                    continue
                for target in targets:
                    if monotonic() >= deadline:
                        break
                    rows = conn.execute(
                        "SELECT sell_price,demand,COALESCE(last_confirmed_at,observed_at) FROM market_observations "
                        "WHERE market_id=? AND commodity=? AND is_latest=1 LIMIT 2",
                        (target, symbol),
                    ).fetchall()
                    if len(rows) > 1:
                        continue
                    bid, demand, sale_at = tuple(rows[0]) if rows else (None, None, None)
                    sale_date = _dated(sale_at, now)
                    if sale_date is None:
                        bid = demand = None
                    if bid is not None and not _positive(bid):
                        continue
                    quantity = min(stock, capacity)
                    if rules.state_prices.demand_limits_sale:
                        if not _positive(demand):
                            continue
                        quantity = min(quantity, demand)
                    destination = ports[target]
                    distance = math.dist(port["coordinates"], destination["coordinates"])
                    offer = {
                        "commodity": symbol,
                        "origin": port,
                        "destination": destination,
                        "stock": stock,
                        "quantity": quantity,
                        "capacity_budget": capacity,
                        "ask": ask,
                        "bid": bid,
                        "demand": demand,
                        "purchase_price_at": date,
                        "sale_price_at": sale_date,
                        "distance_ly": distance,
                        "range_empty_ly": empty_range,
                        "range_laden_ly": _declared_range(role, quantity, capacity),
                        "rarity_source": "EDCD_reference_catalogue",
                        "status": "conditional",
                        "assumptions": [
                            "empty_hold_plan",
                            "observed_stock_not_allocation",
                            "access_and_legality_to_check",
                        ],
                    }
                    offers.append(offer)
                    if bid is not None and sale_date is not None:
                        # Keep one priced alternative from the same bounded scan.
                        # Existing measured routes retain their sixteen places.
                        def quote_key(item):
                            return (
                                item["distance_ly"],
                                -item["quantity"],
                                -min(
                                    parse_timestamp(item["purchase_price_at"]), parse_timestamp(item["sale_price_at"])
                                ).timestamp(),
                                item["commodity"],
                                item["origin"]["market_id"],
                                item["destination"]["market_id"],
                            )

                        if quoted_offer is None or quote_key(offer) < quote_key(quoted_offer):
                            quoted_offer = offer
                    candidates += 1
                    offers.sort(
                        key=lambda item: (
                            item["distance_ly"],
                            -item["quantity"],
                            item["commodity"],
                            item["origin"]["market_id"],
                            item["destination"]["market_id"],
                        )
                    )
                    del offers[MAX_OFFERS:]
        if monotonic() >= deadline and "time_budget" not in result["reasons"]:
            result["reasons"].append("time_budget")
        result["planning_offers"] = offers
        if quoted_offer is not None and quoted_offer not in offers:
            result["quoted_alternative"] = quoted_offer
        result["coverage"].update(
            catalogue_size=len(rare_catalogue.symbols()),
            examined=examined,
            candidates=candidates,
            shown=len(offers),
            quoted_alternative_count=int("quoted_alternative" in result),
        )
        return result
    finally:
        conn.execute("RELEASE rare_catalogue_plan")
