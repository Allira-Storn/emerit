# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Target-payment decisions attached to a freshly evaluated system sheet."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from emerit import loops
from emerit.rules import GameRules


@dataclass(frozen=True, slots=True)
class ActivityTargetRule:
    rule_id: str
    activity: str
    address: int
    system_name: str
    effect: str
    target_power: str | None
    eligible: bool


def for_target(rules: GameRules, key: str, target: loops.Target) -> ActivityTargetRule | None:
    """Evaluate the catalogue's target condition with the payment target's own facts."""
    activity = rules.activities.get(key)
    if (
        activity is None
        or activity.key != key
        or not target.effect
        or not target.place.address
        or not target.place.name
    ):
        return None
    field = activity.target_rule_field(target.effect, target.power)
    if field is None:
        return None
    return ActivityTargetRule(
        f"powerplay.activities.{key}.{field}",
        key,
        target.place.address,
        target.place.name,
        target.effect,
        target.power,
        activity.pays(target.effect, target.power),
    )


def for_scores(
    rules: GameRules,
    scores: Sequence[Mapping[str, Any]],
    target: loops.Target,
    *,
    transport_target: loops.Target,
    flood_target: loops.Target,
) -> dict[str, tuple[ActivityTargetRule, ...]]:
    """Keep decisions for the rows actually produced, in the order of their component activities."""
    targets = {loops.TRANSPORT: transport_target, loops.FLOOD: flood_target}
    decisions = {}
    for score in scores:
        key = score["key"]
        parts = score.get("parts") or (key,)
        references = tuple(for_target(rules, part, targets.get(part, target)) for part in parts)
        if all(ref is not None for ref in references):
            decisions[key] = references
    return decisions
