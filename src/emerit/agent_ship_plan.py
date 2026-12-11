# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Local per-rank agent rewards, separate from selected-ship combat cadence."""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Mapping
from copy import deepcopy
from datetime import datetime
from statistics import median
from typing import Any

from emerit.powerplay import cycle_id, cycle_start, iso_utc, parse_timestamp
from emerit.rules import GameRules

MAX_UNIT_ROWS = 128  # Software evidence budget, never a forecast bound.


def _field(value: Any, name: str) -> Any:
    return value.get(name) if isinstance(value, Mapping) else getattr(value, name, None)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        return float(value) if value >= 0 and math.isfinite(value) else None
    except OverflowError:
        return None


def load(
    conn: sqlite3.Connection,
    rules: GameRules,
    *,
    now: datetime,
    system_address: int,
    selected: Mapping[str, Any],
    candidate: Any,
) -> dict[str, Any]:
    """Read a bounded current-cycle local unit, without borrowing another cadence."""
    key = selected.get("selection_key")
    result: dict[str, Any] = {
        "status": "unknown",
        "reasons": [],
        "selected_key": deepcopy(key),
        "loadout_ref": deepcopy(selected.get("loadout_ref")),
        "at": iso_utc(now),
        "equipment_at": selected.get("at"),
        "weapon_profile": deepcopy(selected.get("weapon_profile")),
        "unit": None,
        "ranks": [],
        "merits_per_hour": None,
        "kills_per_hour": None,
        "duration_seconds": None,
        "source": "local_measured_unit",
        "confidence": None,
        "coverage": {"complete": True, "scope": "current_cycle_local_owner", "samples": 0},
    }
    if selected.get("status") != "received" or not selected.get("loadout_ref"):
        result.update(status="unavailable", reasons=["selected_equipment_unavailable"])
        return result
    if not isinstance(key, tuple | list) or len(key) != 4 or not key[0] or not key[1]:
        result["reasons"] = ["selected_owner_unknown"]
        return result
    activity = rules.activities.get("power_kills")
    effect, power = _field(candidate, "pp_activity"), _field(candidate, "controlling_power")
    if activity is not None and effect and not activity.pays(effect, power):
        result.update(status="ineligible", reasons=["agent_activity_ineligible"])
        return result
    if activity is None or not effect:
        result["reasons"] = ["agent_activity_eligibility_unknown"]
        return result
    if _field(candidate, "population") == 0:
        result.update(status="ineligible", reasons=["no_received_population"])
        return result
    law = rules.power_kills
    conn.execute("SAVEPOINT agent_ship_plan_read")
    try:
        collection = conn.execute("SELECT value FROM meta WHERE key='fleet:dataset_id'").fetchone()
        if collection is None or collection[0] != key[0]:
            result["reasons"] = ["selected_dataset_changed"]
            return result
        rows = list(
            conn.execute(
                "SELECT b.event_id,b.merits_event_id,b.victim_faction AS victim_power,b.victim_rank,"
                " b.merits,b.killed_at AS at,b.powerplay_state,0 AS murder,f.game_version FROM bounties b"
                " JOIN journal_events j ON j.event_id=b.event_id AND j.event='Bounty'"
                " AND j.system_address=b.system_address LEFT JOIN journal_files f ON f.file_id=j.file_id"
                " WHERE b.system_address=? AND b.pp_activity=? AND j.commander_scope=?"
                " AND b.killed_at>=? AND b.killed_at<=? AND b.merits>0"
                " UNION ALL SELECT h.event_id,NULL,h.controlling_power,h.detail,h.merits,h.handed_at,"
                " h.powerplay_state,1,f.game_version FROM handins h JOIN journal_events j ON j.event_id=h.event_id"
                " AND j.system_address=h.system_address LEFT JOIN journal_files f ON"
                " f.file_id=j.file_id WHERE h.system_address=? AND h.pp_activity=?"
                " AND h.kind='power_kill' AND j.commander_scope=? AND h.handed_at>=?"
                " AND h.handed_at<=? AND h.merits>0 ORDER BY at DESC LIMIT ?",
                (
                    system_address,
                    effect,
                    key[1],
                    iso_utc(cycle_start(cycle_id(now))),
                    iso_utc(now),
                    system_address,
                    effect,
                    key[1],
                    iso_utc(cycle_start(cycle_id(now))),
                    iso_utc(now),
                    MAX_UNIT_ROWS + 1,
                ),
            )
        )
        if len(rows) > MAX_UNIT_ROWS:
            result["coverage"]["complete"] = False
            result["reasons"] = ["local_unit_row_limit"]
            return result
        sources, current_sources, seen = [], [], set()
        state = _field(candidate, "powerplay_state")
        for row in rows:
            weight = law.weight(row["victim_rank"])
            if (
                row["event_id"] in seen
                or row["victim_power"] not in rules.headquarters
                or not weight
                or not state
                or row["powerplay_state"] != state
            ):
                continue
            if effect == "undermining" and row["victim_power"] != power:
                continue
            if effect == "reinforcement" and row["victim_power"] == power:
                continue
            legacy = law.legacy_reward(row["at"], row["game_version"])
            if row["murder"] and not legacy or legacy and bool(row["murder"]) != (effect == "undermining"):
                continue
            try:
                moment = parse_timestamp(row["at"])
            except (ValueError, TypeError, OverflowError):
                continue
            if not cycle_start(cycle_id(now)) <= moment <= now:
                continue
            gain = _number(row["merits"])
            share = law.crime_share if row["murder"] else 0.0
            divisor = weight + share
            unit = gain / divisor if gain is not None and divisor > 0 else None
            if unit is None or not math.isfinite(unit) or unit <= 0:
                continue
            seen.add(row["event_id"])
            selected = sources if legacy else current_sources
            selected.append(
                {
                    "event_id": row["event_id"],
                    "merits_event_id": row["merits_event_id"],
                    "at": row["at"],
                    "rank": row["victim_rank"],
                    "merits": row["merits"],
                    "murder": bool(row["murder"]),
                    "unit": unit,
                }
            )
        sources = current_sources or sources
        units = [source["unit"] for source in sources]
        result["coverage"]["samples"] = len(units)
        if not units:
            result["reasons"] = ["local_unit_unavailable", "search_and_combat_cadence_unknown"]
            return result
        unit = median(units)
        share = law.crime_share if effect == "undermining" and law.legacy_reward(iso_utc(now)) else 0.0
        result.update(
            status="conditional",
            unit=unit,
            confidence="C",
            unit_sources=sources,
            unit_at=max(source["at"] for source in sources),
            law_source=law.source,
            ranks=[
                {"rank": rank, "merits": unit * (weight + share), "measured_rank": rank in law.measured_ranks}
                for rank, weight in law.rank_weights.items()
            ],
            reasons=[
                "same_local_payment_conditions_required",
                "search_and_combat_cadence_unknown",
                "agent_law_not_power_cz_or_operations",
            ],
        )
        return result
    except sqlite3.Error:
        result.update(status="unknown", reasons=["local_unit_read_unavailable"])
        result["coverage"]["complete"] = False
        return result
    finally:
        conn.execute("RELEASE SAVEPOINT agent_ship_plan_read")
