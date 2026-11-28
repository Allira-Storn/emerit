# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Attribute extraction and sales to mining methods without discarding the player's history."""

from __future__ import annotations

import json
from bisect import bisect_left
from dataclasses import dataclass
from itertools import groupby

from emerit.rules import GameRules, parse_tool_signature


@dataclass(frozen=True)
class MethodHistory:
    session_ids: frozenset[int]
    sale_ids: frozenset[int]
    systems: frozenset[int]
    timed_sale_ids: frozenset[int] = frozenset()


@dataclass(frozen=True)
class MiningHistory:
    session_methods: dict[int, str]
    laser: MethodHistory


def method_of(session, rules: GameRules, cracked: list[str]) -> str | None:
    if session["vehicle"]:
        return "planetary"
    tools = (rules.tools.get(family) for family, _ in parse_tool_signature(session["tools"] or ""))
    methods = {tool.method if tool is not None else None for tool in tools}
    if len(methods) != 1 or None in methods:
        return None
    method = methods.pop()
    start, end = session["started_at"], session["ended_at"]
    index = bisect_left(cracked, start) if start else len(cracked)
    opened = bool(end and index < len(cracked) and cracked[index] <= end)
    return method if (method == "core") == opened else None


def measured_history(conn, sessions, rules: GameRules, *, hold_events=None) -> MiningHistory:
    """Classify every productive session before applying a throughput duration threshold."""
    if not sessions:
        return MiningHistory({}, MethodHistory(frozenset(), frozenset(), frozenset()))
    cracked = [
        ts
        for (ts,) in conn.execute(
            "SELECT timestamp FROM journal_events WHERE event = 'AsteroidCracked' ORDER BY timestamp"
        )
    ]
    methods = {}
    systems = set()
    for session in sessions:
        if (session["tons"] or 0) <= 0:
            continue
        method = method_of(session, rules, cracked)
        if method is not None:
            methods[session["session_id"]] = method
            if method == "laser" and session["system_address"] is not None:
                systems.add(session["system_address"])
    laser_ids = frozenset(key for key, method in methods.items() if method == "laser")
    if not laser_ids:
        return MiningHistory(methods, MethodHistory(laser_ids, frozenset(), frozenset()))
    # A missing method still contributes to stock and can make a later sale ambiguous.
    if hold_events is None:
        from emerit.storage import repo

        hold_events = repo.mining_loop_events(conn)
    starts = {row["session_id"]: row["started_at"] for row in sessions}
    breaks = sorted(
        row["started_at"]
        for row in sessions
        if row["session_id"] not in laser_ids and (row["tons"] or row["prospected"] or (row["duration_s"] or 0) >= 60)
    )
    periods = _empty_hold_periods(hold_events, sessions)
    sales = single_origin_sales(
        conn, lambda r: (methods.get(r["session_id"]),), lambda origin: origin == ("laser",), periods=periods
    )
    timed = set()
    for sale_id, (session_id, at) in sales.items():
        i = bisect_left(breaks, starts[session_id])
        if i == len(breaks) or breaks[i] > at:
            timed.add(sale_id)
    return MiningHistory(methods, MethodHistory(laser_ids, frozenset(sales), frozenset(systems), frozenset(timed)))


def _empty_hold_periods(events, sessions) -> list[tuple[str, bool]]:
    """Start a fresh stock count only after a witnessed empty hold on an identified ship."""
    spans = sorted((s["started_at"], s["ended_at"]) for s in sessions if s["tons"] > 0)
    starts = [start for start, _ in spans]
    ends = []
    for _, end in spans:
        ends.append(max(ends[-1], end) if ends else end)
    changes = []
    hull = None
    active = False
    for row in events:
        at, event = row["timestamp"], row["event"]
        if event in ("ShipyardSwap", "ShipyardNew", "ClearSavedGame", "NewCommander", "Shutdown", "Died"):
            hull = None
        elif event in ("LoadGame", "Loadout"):
            ship_id = row["ship_id"]
            observed = (row["commander_scope"], ship_id) if type(ship_id) is int and ship_id >= 0 else None
            if observed == hull:
                continue
            hull = observed
        elif event == "Cargo" and hull is not None and row["vessel"] == "Ship" and row["empty_ship_hold"]:
            # Derived sessions carry the whole refined amount. A mid-session inventory
            # cannot locate those tonnes on either side of the inventory timestamp.
            before = bisect_left(starts, at)
            if (before and ends[before - 1] >= at) or (before < len(starts) and starts[before] == at):
                continue
            changes.append((at, True))
            active = True
            continue
        else:
            continue
        if active:
            changes.append((at, False))
            active = False
    return changes


def single_origin_sales(conn, identify, usable, *, periods=()) -> dict[int, tuple[int, str]]:
    """Preserve uncertain stock across ship changes. A witnessed empty hold qualifies its own sales."""
    events = conn.execute("""
        SELECT started_at AS at, 0 AS sale, session_id AS id, session_id, system_address,
               body_name, vehicle, refined, NULL AS commodity, tons, 0 AS from_carrier
        FROM mining_sessions WHERE tons > 0
        UNION ALL
        SELECT sold_at, 1, sale_id, session_id, NULL, NULL, NULL, NULL, commodity, tons, from_carrier
        FROM sales WHERE mined = 1 AND tons > 0
        ORDER BY at, sale, id
    """)
    if not periods:
        return _stock_sales(events, identify, usable)
    rows = list(events)
    result = _stock_sales(rows, identify, usable)
    stamps = [at for at, _ in periods]

    def period(row):
        at = row["at"]
        i = bisect_left(stamps, at) - 1
        if i >= 0 and periods[i][1] and (i + 1 == len(stamps) or stamps[i + 1] != at):
            return i
        return None

    for epoch, segment in groupby(rows, key=period):
        if epoch is None:
            continue
        members = list(segment)
        for row in members:
            if row["sale"]:
                result.pop(row["id"], None)
        result.update(_stock_sales(members, identify, usable))
    return result


def _stock_sales(events, identify, usable):
    owners = {}
    stocks: dict[str, set[tuple]] = {}
    totals: dict[str, int] = {}
    result = {}
    for row in events:
        if not row["sale"]:
            owner = identify(row)
            owners[row["session_id"]] = owner
            for commodity, tons in json.loads(row["refined"] or "{}").items():
                if tons > 0:
                    stocks.setdefault(commodity, set()).add(owner)
                    totals[commodity] = totals.get(commodity, 0) + tons
            continue
        commodity, sold = row["commodity"], row["tons"]
        owner = owners.get(row["session_id"])
        if row["from_carrier"] or owner is None or commodity not in stocks:
            continue
        stock, total = stocks[commodity], totals[commodity]
        if len(stock) == 1 and owner in stock and usable(owner) and sold <= total:
            result[row["id"]] = (row["session_id"], row["at"])
        remaining = max(0, total - sold)
        # After a partial mixed sale each contributing origin might still own
        # any of the remaining tons. A fully sold load clears all origins.
        totals[commodity] = remaining
        if not remaining:
            del stocks[commodity]
    return result
