# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Conservative eligibility for current rare-goods merit advice."""

from __future__ import annotations

from typing import Any

from emerit.powerplay import canonical_power, stored_powers


def acquisition_presence(state: Any, power: Any, powers: Any, conflict: Any = None) -> bool | None:
    """Report only a received power's presence in an unoccupied system."""
    if state != "Unoccupied" or not isinstance(power, str) or not power.strip():
        return None
    present = stored_powers(powers, conflict)
    if present is None:
        return None
    return str(canonical_power(power)) in present


def decision(
    activity: Any,
    effect: Any,
    target_power: Any,
    *,
    state: Any = None,
    acquisition_power_present: Any = None,
) -> tuple[str, str | None]:
    """Return eligible, ineligible or unknown without assuming acquisition access."""
    if activity is None:
        return "unknown", "activity_rule_unavailable"
    if effect == "acquisition" or state == "Unoccupied":
        if acquisition_power_present is False:
            return "ineligible", "rare_acquisition_power_not_observed"
        if acquisition_power_present is not True or effect != "acquisition":
            return "unknown", "rare_activity_eligibility_unknown"
    if not isinstance(effect, str) or not effect:
        return "unknown", "rare_activity_eligibility_unknown"
    if not activity.pays(effect, target_power):
        return "ineligible", "effect_ineligible"
    return "eligible", None
