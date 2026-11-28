# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Read bounded personal references without changing the destination ranking."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Mapping
from copy import deepcopy
from datetime import datetime
from typing import Any

from emerit import activity_scenarios, combat, rare_local
from emerit.app import navigation_trace
from emerit.rules import GameRules

log = logging.getLogger(__name__)
CURRENT_REASONS = frozenset(
    {
        "current_activity_family_mismatch",
        "current_power_mismatch",
        "player_power_not_in_observed_powers",
        "no_offensive_weapons",
        "known_context_difference",
        "comparison_context_unknown",
        "historical_cycle_difference",
        "synthesis_effect_not_modelled",
        "current_equipment_unknown",
        "consulted_system_unknown",
        "requested_power_unknown",
    }
)


def context_stamp(state: Mapping[str, Any], power: str) -> tuple[Any, ...]:
    """Correlate a reply with known ship, cargo, position and allegiance changes."""
    hold = state.get("hold") or {}
    result = (
        power,
        state.get("system_address"),
        state.get("ship"),
        state.get("activity_context_revision"),
        state.get("hold_known"),
        state.get("cargo_count"),
        tuple(sorted(hold.items())),
    )
    return result + (state["estimate_ship_stamp"],) if "estimate_ship_stamp" in state else result


def evaluations(
    native: list[dict[str, Any]],
    rules: GameRules,
    *,
    now: datetime,
    power: str,
    system_address: int,
    current: Mapping[str, Any],
    candidate: Mapping[str, Any],
    fleet_snapshot: Mapping[str, Any] | None = None,
    ship_plans: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Adapt already received facts, including agents, without another reader."""
    packet = activity_scenarios.evaluation_packet(
        native,
        candidate=candidate,
        rules=rules,
        at=now.isoformat(),
        context=(system_address, power, context_stamp(current, power)),
    )
    if fleet_snapshot is not None:
        from emerit.ship_activity_estimates import automatic_evaluations

        return automatic_evaluations(packet, native, fleet_snapshot, plans=ship_plans, rules=rules, candidate=candidate)
    return packet


def historical_references(data: list[dict[str, Any]], *, reason: str) -> list[dict[str, Any]]:
    """Keep dated observations while discarding every current projection."""
    result = deepcopy(data)
    for item in result:
        item.pop("selected_reward_reference", None)
        item.pop("selected_effort_reference", None)
        if isinstance(item.get("automatic"), dict):
            item["automatic"].pop("reward_reference", None)
            item["automatic"].pop("effort_reference", None)
        item["reason_codes"] = [code for code in item.get("reason_codes", []) if code not in CURRENT_REASONS] + [reason]
        item["eligibility"] = "unknown" if item["activity_key"] == "powerplay_cz" else {"status": "unknown"}
        item["conditions"] = []
        item["current_estimate"] = {"value": None, "confidence": "unknown", "context_fit": "unknown"}
        item["proposal"] = {
            "group_id": (item.get("proposal") or {}).get("group_id"),
            "merits_per_hour": None,
            "reasons": [reason],
        }
        item["current"] = {}
        if item.get("equipment"):
            item["equipment"]["current_profile"] = None
        if item.get("detail_data"):
            item["detail_data"]["proposals"] = []
            item["detail_data"]["profiles"]["current"] = None
            item["detail_data"]["context"] = {}
    return result


def retain_references(
    fresh: list[dict[str, Any]],
    previous: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Keep dated observations after a reader failure, never its old projection."""
    old = {item["activity_key"]: item for item in previous}
    result = []
    for item in fresh:
        before = old.get(item["activity_key"])
        if (
            "reader_failed" in item.get("reason_codes", [])
            and before is not None
            and before.get("system_address") == item.get("system_address")
            and before.get("power") == item.get("power")
        ):
            item = historical_references([before], reason="reader_failed")[0]
        result.append(item)
    return result


def load(
    conn: sqlite3.Connection,
    rules: GameRules,
    *,
    now: datetime,
    power: str,
    system_address: int,
    current: Mapping[str, Any],
    candidate: Mapping[str, Any],
    fleet_snapshot: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Keep both rows available when an independent personal reader fails."""
    result: list[dict[str, Any]] = []
    visit = navigation_trace.guide_visit(system_address)
    checkpoints = {"checkpoint": visit.check_target} if visit is not None else {}
    for key in ("sell_rare_goods", "powerplay_cz"):
        if visit is not None:
            visit.check_target()
        try:
            if key == "sell_rare_goods":
                with navigation_trace.phase("rare_history"):
                    facts = rare_local.load(
                        conn,
                        rules,
                        now=now,
                        power=power,
                        system_address=system_address,
                        current=current,
                        include_baskets=True,
                        **checkpoints,
                    )
            else:
                with navigation_trace.phase("combat_history"):
                    data = combat.load(conn, rules, now=now, power=power, system_address=system_address, **checkpoints)
                facts = combat.local_estimate(
                    data, system_address=system_address, power=power, candidate_context=candidate
                )
                facts["detail_data"] = data
            facts["power"] = power
            result.append(facts)
        except (sqlite3.Error, ValueError, TypeError, KeyError, OverflowError):
            if visit is not None:
                visit.check_target()
            # No exception text or payload is carried into a public diagnostic.
            log.warning("Personal activity reader failed: %s", key)
            result.append(
                {
                    "activity_key": key,
                    "system_address": system_address,
                    "computed_at": now.isoformat(),
                    "power": power,
                    "reason_codes": ["reader_failed"],
                }
            )
    if fleet_snapshot is not None:
        from emerit.ship_activity_estimates import selected_references

        return selected_references(result, fleet_snapshot, rules, system_address=system_address, power=power)
    return result
