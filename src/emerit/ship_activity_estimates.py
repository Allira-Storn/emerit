# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Private automatic advice from an admitted ship and already received evidence.

No equipment, reward, duration or historical cargo is invented here. Nominal
weapon DPS is never converted to a kill cadence or merit rate.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any

from emerit import combat, rare_forecast, rare_local
from emerit.catalog import ship_name


def _rare_personal_reference(facts: Mapping[str, Any]) -> dict[str, Any] | None:
    """Project only the retained group's identity and actual measurement period."""
    group_id = (facts.get("proposal") or {}).get("group_id")
    groups = [group for group in facts.get("groups", ()) if group_id is not None and group.get("group_id") == group_id]
    if len(groups) != 1:
        return None
    group = groups[0]
    context = group.get("context") or {}

    def scalar(value: Any, kind: type) -> Any:
        return value if type(value) is kind else None

    identities = group.get("source_loadout_ids") or ()
    identities = tuple(identities) if all(value is None or type(value) is int for value in identities) else ()
    # Display identity belongs to the group's recorded loadout, never today's selection.
    values = (
        ("group_id", scalar(group_id, str)),
        ("ship", scalar(context.get("ship"), str)),
        ("ship_name", scalar(context.get("ship_name"), str)),
        ("ship_ident", scalar(context.get("ship_ident"), str)),
        ("commodity", scalar(group.get("commodity"), str)),
        ("ship_id", scalar(group.get("ship_id"), int)),
        ("first_at", scalar(group.get("first_at"), str)),
        ("last_at", scalar(group.get("last_at"), str)),
        ("quantity", scalar(group.get("quantity"), int)),
        ("source_loadout_ids", identities),
    )
    return dict(values)


def selected_references(
    native: Sequence[Mapping[str, Any]],
    fleet: Mapping[str, Any],
    rules: Any,
    *,
    system_address: int,
    power: str,
) -> list[dict[str, Any]]:
    """Reconsider native personal references for one exact admitted continuity."""
    result = deepcopy(list(native))
    selected = fleet.get("selected") or {}
    admitted = set(selected.get("admissible_loadout_ids") or [])
    for index, facts in enumerate(result):
        if "reader_failed" in facts.get("reason_codes", []):
            continue
        if facts["activity_key"] == "sell_rare_goods":
            result[index] = rare_local.project_for_ship(facts, selected)
        elif facts["activity_key"] == "powerplay_cz":
            # The returned detail is already detached. Only these two nested fields change for the projection.
            detail = facts.get("detail_data") or {}
            data = dict(detail, profiles=dict(detail.get("profiles") or {}), context=dict(detail.get("context") or {}))
            reward_reference = combat.selected_reward_reference(
                data, selected, system_address=system_address, power=power
            )
            passages = {value["id"]: value for value in data.get("passages", [])}
            groups = []
            for group in data.get("groups", []):
                ids = [
                    identity
                    for pid in group.get("passage_ids", [])
                    for identity in passages.get(pid, {}).get("profile_event_ids", [])
                ]
                if ids and all(identity in admitted for identity in ids):
                    groups.append(group)
            data["groups"] = groups if selected.get("status") == "received" else []
            data["profiles"]["current"] = selected.get("weapon_profile")
            data["context"].update(
                ship=(selected.get("payload") or {}).get("Ship"),
                ship_id=(selected.get("payload") or {}).get("ShipID"),
            )
            projection = combat.local_estimate(data, system_address=system_address, power=power)
            if (projection.get("historical_reference") or {}).get("value") is None:
                projection["historical_reference"] = deepcopy(facts.get("historical_reference") or {})
                projection["sample"] = deepcopy(facts.get("sample") or {})
            projection["detail_data"] = facts.get("detail_data")
            projection["power"] = power
            if reward_reference is not None:
                projection["selected_reward_reference"] = reward_reference
            result[index] = projection
    return result


def automatic_evaluations(
    packet: Sequence[Mapping[str, Any]],
    native: Sequence[Mapping[str, Any]],
    fleet: Mapping[str, Any],
    *,
    plans: Mapping[str, Any] | None = None,
    rules: Any = None,
    candidate: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Expose useful automatic capabilities and compatible rates without opening a dialog."""
    result = deepcopy(list(packet))
    selected = fleet.get("selected") or {}
    by_family = {value["activity_key"]: value for value in native}
    weapon = selected.get("weapon_profile") or {}
    for item in result:
        family = item["activity_key"]
        facts = item["conditions"]
        reasons = list(facts.get("reason_codes") or [])
        unavailable = selected.get("status") != "received"
        if unavailable:
            reasons.append("selected_ship_unavailable")
        if family == "sell_rare_goods":
            cargo = facts.setdefault("cargo", {}) or {}
            cargo["capacity"] = selected.get("capacity")
            if selected.get("is_current") is not True:
                cargo.update(occupied=None, free=None)
            facts["cargo"] = cargo
            if selected.get("capacity") is not None:
                reasons = [code for code in reasons if code != "capacity_unknown"]
            proposal = (by_family.get(family) or {}).get("proposal") or {}
            value = proposal.get("merits_per_hour")
            duration, quantity, gain = proposal.get("duration_s"), proposal.get("quantity"), proposal.get("merits")
            reasons.extend(proposal.get("reasons") or [])
            rare_plan = (plans or {}).get(family) or {}
            forecast = rare_forecast.estimate(
                by_family.get(family) or {},
                selected,
                rare_plan.get("catalogue_plan", rare_plan),
                rules=rules,
                candidate=candidate,
            )
            if forecast.get("duration_seconds") is not None:
                duration, quantity, gain = (forecast.get(key) for key in ("duration_seconds", "quantity", "merits"))
                value = forecast.get("merits_per_hour")
                reasons = [
                    code
                    for code in reasons
                    if code not in {"complete_cycle_rate_unknown", "selected_ship_reference_missing"}
                ]
                reasons.extend(forecast.get("reasons") or [])
        else:
            facts["equipment_at"] = selected.get("at")
            facts["blockers"] = [code for code in facts.get("blockers", []) if code != "no_offensive_weapons"]
            reasons = [code for code in reasons if code != "no_offensive_weapons"]
            if weapon.get("coverage_complete") is True and weapon.get("weapon_count") == 0:
                facts["blockers"] = list(dict.fromkeys([*facts.get("blockers", []), "no_offensive_weapons"]))
                reasons.append("no_offensive_weapons")
            if weapon.get("coverage_complete") is True:
                reasons = [code for code in reasons if code != "current_equipment_unknown"]
            estimate = (by_family.get(family) or {}).get("current_estimate") or {}
            value = estimate.get("value")
            duration = quantity = gain = None
            if family == "power_kills":
                value = None
                reasons.append("selected_ship_agents_cadence_missing")
        if (
            unavailable
            or facts.get("blockers")
            or (family == "sell_rare_goods" and facts.get("rare_eligibility") != "eligible")
        ):
            value = None
        facts["reason_codes"] = list(dict.fromkeys(reasons))
        facts["status"] = "blocked" if facts.get("blockers") else "verify" if reasons else "possible"
        item["automatic"] = {
            "merits_per_hour": value,
            "confidence": "limited" if value is not None else "unknown",
            "duration_seconds": duration,
            "quantity": quantity,
            "merits": gain,
            "ship_name": (selected.get("ship") or {}).get("name")
            or ship_name((selected.get("ship") or {}).get("model")),
            "ship_key": selected.get("selection_key"),
            "equipment_at": selected.get("at"),
            "capacity": selected.get("capacity"),
            "maximum_jump_range": selected.get("maximum_jump_range"),
            "nominal_dps": weapon.get("total_nominal_dps"),
            "known_nominal_dps": weapon.get("known_nominal_dps"),
            "weapon_count": weapon.get("weapon_count"),
            "weapon_coverage_complete": weapon.get("coverage_complete"),
            "reason_codes": list(facts["reason_codes"]),
            "plan": deepcopy((plans or {}).get(family)),
        }
        if family == "sell_rare_goods":
            item["automatic"]["forecast"] = (
                forecast
                if not unavailable and not facts.get("blockers") and facts.get("rare_eligibility") == "eligible"
                else {"status": "blocked", "reasons": list(facts["reason_codes"])}
            )
            item["automatic"]["personal_reference"] = _rare_personal_reference(by_family.get(family) or {})
            if facts.get("rare_eligibility") != "eligible" or facts.get("blockers"):
                item["automatic"]["plan"] = None
        elif family == "powerplay_cz" and not unavailable:
            reference = (by_family.get(family) or {}).get("selected_reward_reference")
            if reference is not None and not {"reader_failed", "scenario_context_changed"}.intersection(reasons):
                item["automatic"]["reward_reference"] = deepcopy(reference)
    return result


def with_selected_effort(
    native: Sequence[Mapping[str, Any]],
    evaluations: Sequence[Mapping[str, Any]],
    fleet: Mapping[str, Any],
    *,
    system_address: int,
    power: str,
    capture: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Attach only the new RAM observation after the guide snapshot is released."""
    result = [dict(item) for item in native]
    reference = None
    for item in result:
        if item.get("activity_key") != "powerplay_cz":
            continue
        item.pop("selected_effort_reference", None)
        if "reader_failed" not in (item.get("reason_codes") or []):
            reference = combat.selected_effort_reference(
                item.get("detail_data") or {},
                fleet.get("selected") or {},
                system_address=system_address,
                power=power,
                capture=capture,
            )
            if reference is not None:
                item["selected_effort_reference"] = reference
    projected = [dict(item) for item in evaluations]
    for item in projected:
        if item.get("activity_key") == "powerplay_cz" and item.get("automatic") is not None:
            automatic = dict(item["automatic"])
            if reference is not None and not automatic.get("stale"):
                automatic["effort_reference"] = deepcopy(reference)
            else:
                automatic.pop("effort_reference", None)
            item["automatic"] = automatic
    return result, projected
