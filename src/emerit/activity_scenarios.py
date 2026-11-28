# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Evaluate local conditions and explicit private assumptions without preset reward rates."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any

from emerit import rare_eligibility

FAMILIES = ("sell_rare_goods", "powerplay_cz", "power_kills")
CURRENT_BLOCKERS = frozenset(
    {
        "current_activity_family_mismatch",
        "current_power_mismatch",
        "player_power_not_in_observed_powers",
        "no_offensive_weapons",
    }
)


def _count(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        return float(value) if math.isfinite(value) and value >= 0 else None
    except OverflowError:
        return None


def cargo_space(current: Mapping[str, Any]) -> dict[str, int | None]:
    """Keep capacity, occupied space, zero and unknown separate."""
    capacity = _count(current.get("cargo_capacity"))
    occupied = _count(current.get("cargo_count")) if current.get("hold_known") is True else None
    free = capacity - occupied if capacity is not None and occupied is not None and occupied <= capacity else None
    return {"capacity": capacity, "occupied": occupied, "free": free}


def conditions(
    family: str,
    *,
    local: Mapping[str, Any],
    candidate: Mapping[str, Any],
    rules: Any,
) -> dict[str, Any]:
    """Use received native facts; an absent observation never means zero yield."""
    if family not in FAMILIES:
        raise ValueError("family")
    codes: list[str] = []
    blocked: list[str] = []
    equipment_at = None
    rare_status = None
    current = local.get("current") or {}
    space = cargo_space(current)
    if family == "sell_rare_goods":
        equipment_at = current.get("loadout_at")
        eligibility = local.get("eligibility") or {}
        codes.extend(eligibility.get("reasons") or [])
        if eligibility.get("status") == "blocked":
            blocked.extend(codes or ["local_conditions_incompatible"])
        evidence = candidate.get("evidence") or {}
        presence = candidate.get("rare_acquisition_power_present")
        if presence is None and isinstance(evidence, Mapping):
            presence = evidence.get("rare_acquisition_power_present")
        candidate_status, candidate_reason = rare_eligibility.decision(
            rules.activities.get(family) if rules is not None else None,
            candidate.get("pp_activity"),
            candidate.get("controlling_power"),
            state=candidate.get("powerplay_state"),
            acquisition_power_present=presence,
        )
        local_status = eligibility.get("effect_eligibility")
        if candidate_status == "ineligible":
            rare_status = "ineligible"
            blocked.append(candidate_reason or "effect_ineligible")
        elif local_status == "ineligible":
            rare_status = "ineligible"
            blocked.extend(eligibility.get("reasons") or ["local_conditions_incompatible"])
        elif candidate_status != "eligible" or local_status != "eligible":
            rare_status = "unknown"
            codes.append("rare_activity_eligibility_unknown")
        elif current.get("effect") and current.get("effect") != candidate.get("pp_activity"):
            rare_status = "unknown"
            codes.append("rare_activity_eligibility_unknown")
        elif (
            current.get("target_power") is not None
            and candidate.get("controlling_power") is not None
            and current.get("target_power") != candidate.get("controlling_power")
        ):
            rare_status = "unknown"
            codes.append("rare_activity_eligibility_unknown")
        else:
            rare_status = "eligible"
        codes.extend(("confirm_rare_origin", "confirm_rare_stock"))
        if space["capacity"] is None:
            codes.append("capacity_unknown")
        if space["free"] is None:
            codes.append("free_cargo_unknown")
        if "reader_failed" in local.get("reason_codes", []):
            codes.append("reader_failed")
    else:
        profile = (local.get("equipment") or {}).get("current_profile") or {}
        equipment_at = profile.get("at")
        no_weapons = (
            profile.get("coverage_complete") is True
            and type(profile.get("weapon_count")) is int
            and profile.get("weapon_count") == 0
            and not profile.get("unknown_module_slots")
        )
        if no_weapons:
            blocked.append("no_offensive_weapons")
        elif not profile or profile.get("coverage_complete") is not True or _count(profile.get("weapon_count")) is None:
            codes.append("current_equipment_unknown")
        if family == "powerplay_cz":
            blocked.extend(code for code in local.get("reason_codes", []) if code in CURRENT_BLOCKERS)
            codes.extend(
                code
                for code in local.get("reason_codes", [])
                if code in {"requested_power_unknown", "consulted_system_unknown"}
            )
            codes.extend(
                code
                for code in local.get("conditions", [])
                if code in {"confirm_current_typed_zone", "confirm_chosen_camp", "confirm_local_power_context"}
            )
            if not local or local.get("eligibility") not in {"applicable", "conditional"}:
                codes.append("confirm_current_typed_zone")
            if "reader_failed" in local.get("reason_codes", []):
                codes.append("reader_failed")
        else:
            if ((local.get("detail_data") or {}).get("context") or {}).get("mode") == "Operation":
                blocked.append("current_activity_family_mismatch")
            activity = rules.activities.get(family)
            effect = candidate.get("pp_activity")
            if activity is None:
                codes.append("activity_rule_unavailable")
            elif effect is None:
                codes.append("powerplay_context_unknown")
            elif not activity.pays(effect, candidate.get("controlling_power")):
                blocked.append("effect_ineligible")
            population = _count(candidate.get("population"))
            if population == 0:
                codes.append("agents_no_population")
            elif population is None:
                codes.append("agents_population_unknown")
            codes.extend(("confirm_eligible_target", "confirm_search_and_crime"))
    codes = list(dict.fromkeys([*blocked, *codes]))
    return {
        "status": "blocked" if blocked else "verify" if codes else "possible",
        "reason_codes": codes,
        "blockers": list(dict.fromkeys(blocked)),
        "cargo": space if family == "sell_rare_goods" else None,
        "equipment_at": equipment_at,
        **({"rare_eligibility": rare_status} if family == "sell_rare_goods" else {}),
        "context_facts": {
            "effect": candidate.get("pp_activity"),
            "target_power": candidate.get("controlling_power"),
            "state": candidate.get("powerplay_state"),
            "population": candidate.get("population") if family == "power_kills" else None,
            "transport_signature": current.get("travel_signature") if family == "sell_rare_goods" else None,
        },
    }


def evaluation_packet(
    local: Sequence[Mapping[str, Any]],
    *,
    candidate: Mapping[str, Any],
    rules: Any,
    at: str,
    context: tuple[Any, ...],
) -> list[dict[str, Any]]:
    """Compose three families from one received snapshot without extra I/O."""
    native = {item["activity_key"]: item for item in local}
    return [
        {
            "activity_key": family,
            "computed_at": at,
            "context": context,
            "conditions": conditions(
                family,
                local=native.get("powerplay_cz" if family == "power_kills" else family, {}),
                candidate=candidate,
                rules=rules,
            ),
            "scenario": None,
        }
        for family in FAMILIES
    ]


def calculate(
    family: str,
    *,
    quantity: int | None,
    assumed_gain: int | None,
    total_seconds: int | float | None,
    evaluation: Mapping[str, Any],
    entered_at: str,
) -> dict[str, Any]:
    """Calculate totals and hourly rates from explicit assumptions, without a game reward formula."""
    if family not in FAMILIES or evaluation.get("activity_key") != family:
        raise ValueError("family")
    if quantity is not None and _count(quantity) is None:
        raise ValueError("quantity")
    if assumed_gain is not None and _count(assumed_gain) is None:
        raise ValueError("assumed_gain")
    duration = _finite(total_seconds)
    if total_seconds is not None and (duration is None or duration <= 0):
        raise ValueError("total_seconds")
    if quantity == 0 and assumed_gain not in (None, 0):
        raise ValueError("zero_quantity_gain")
    missing = [
        key
        for key, value in (("quantity", quantity), ("total_seconds", duration), ("assumed_gain", assumed_gain))
        if value is None
    ]
    lot_gain = (
        assumed_gain
        if family == "sell_rare_goods" and quantity is not None
        else quantity * assumed_gain
        if quantity is not None and assumed_gain is not None
        else None
    )
    try:
        effort = quantity * 3600 / duration if quantity is not None and duration is not None else None
        rate = lot_gain * 3600 / duration if lot_gain is not None and duration is not None else None
        if any(value is not None and not math.isfinite(value) for value in (lot_gain, effort, rate)):
            raise ValueError("numeric_result_unrepresentable")
    except OverflowError as exc:
        raise ValueError("numeric_result_unrepresentable") from exc
    facts = deepcopy(evaluation.get("conditions") or {})
    blockers = list(facts.get("blockers") or [])
    if family == "sell_rare_goods" and quantity is not None:
        cargo = facts.get("cargo") or {}
        if cargo.get("capacity") is not None and quantity > cargo["capacity"]:
            blockers.append("lot_exceeds_capacity")
        elif cargo.get("free") is not None and quantity > cargo["free"]:
            blockers.append("lot_exceeds_free_space")
    facts["blockers"] = list(dict.fromkeys(blockers))
    facts["reason_codes"] = list(dict.fromkeys([*blockers, *(facts.get("reason_codes") or [])]))
    if blockers:
        facts["status"] = "blocked"
    return {
        "activity_key": family,
        "kind": "private_hypothesis",
        "entered_at": entered_at,
        "context": deepcopy(evaluation.get("context")),
        "evaluation_identity": deepcopy(evaluation.get("conditions")),
        "quantity": quantity,
        "assumed_gain": assumed_gain,
        "gain_basis": "lot" if family == "sell_rare_goods" else "action",
        "total_seconds": duration,
        "assumed_lot_merits": lot_gain,
        "effort_per_hour": effort,
        "arithmetic_merits_per_hour": rate,
        "proposed_merits_per_hour": rate
        if not blockers and (family != "sell_rare_goods" or facts.get("rare_eligibility") == "eligible")
        else None,
        "conditions": facts,
        "missing": missing,
    }


class ScenarioMemory:
    """Keep at most three private results for one currently admitted context."""

    def __init__(self) -> None:
        self.context: tuple[Any, ...] | None = None
        self._results: dict[str, dict[str, Any]] = {}

    def invalidate(self, context: tuple[Any, ...] | None) -> bool:
        changed = context != self.context
        if changed:
            self._results.clear()
            self.context = deepcopy(context)
        return changed

    def admit(self, result: Mapping[str, Any]) -> bool:
        family = result.get("activity_key")
        if family not in FAMILIES or self.context is None or result.get("context") != self.context:
            return False
        self._results[family] = deepcopy(dict(result))
        return True

    def overlay(self, evaluations: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        result = deepcopy(list(evaluations))
        for item in result:
            saved = self._results.get(item["activity_key"]) if item.get("context") == self.context else None
            if saved is not None and item["activity_key"] == "sell_rare_goods":
                previous = saved.get("evaluation_identity") or {}
                current = item.get("conditions") or {}
                keys = ("rare_eligibility", "blockers", "context_facts")
                if any(previous.get(key) != current.get(key) for key in keys):
                    self._results.pop(item["activity_key"], None)
                    saved = None
            item["scenario"] = deepcopy(saved)
        return result
