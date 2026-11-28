# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Pure mineral-search projection of the two received mining roles."""

from __future__ import annotations

from emerit import mineral_search, ship_role_reader, ship_roles
from emerit.rules import ASTEROID_METHODS, GameRules


def _equipment(context: ship_roles.RoleEvaluationContext, rules: GameRules) -> mineral_search.Context:
    role = context.role
    allowed = frozenset(ASTEROID_METHODS) if context.assignment == "ring_mining" else frozenset({"planetary"})
    methods = ship_role_reader.effective_methods(context, rules)
    vehicle = role.field("vehicle")
    vehicle_key = vehicle.value if vehicle.value in rules.rhino.vehicles else None
    capacity_field = role.field(context.capacity_field())
    return mineral_search.Context(
        # Unknown equipment keeps geological leads visible in this role's site
        # scope. methods_known=False forbids turning those leads into a rate.
        methods=allowed if methods is None else methods & allowed,
        capacity=capacity_field.value,
        capacity_source=capacity_field.origin,
        tools=role.field("tools").value,
        ship=role.field("model").value,
        loadout_at=role.reference.timestamp if role.reference is not None else role.field("tools").at,
        vehicle=vehicle_key,
        vehicle_at=vehicle.at if vehicle_key is not None else None,
        rig_limit=rules.rhino.max_rigs if vehicle_key is not None else None,
        role_key=role.role,
        role_fingerprint=context.fingerprint,
        methods_known=methods is not None,
    )


def from_snapshot(
    snapshot: ship_role_reader.Snapshot | None,
    *,
    methods: frozenset[str] | None,
    capacity: int | None,
    rules: GameRules,
) -> mineral_search.Context:
    """Freeze the received roles without SQL, configuration reads or a clock.

    Only an actually absent document retains the previous search context.
    Pending, invalid and unknown-version inputs never become default choices.
    """
    if snapshot is None:
        raise mineral_search.SearchFailure("roles_pending")
    if snapshot.document.status == "absent":
        if methods is None:
            raise mineral_search.SearchFailure("role_profile_unavailable")
        return mineral_search.Context(methods, capacity, "setting" if capacity is not None else "unknown")
    if snapshot.document.status != "valid":
        raise mineral_search.SearchFailure("role_document_unavailable")
    ring = snapshot.context("ring_mining")
    ground = snapshot.context("planetary_mining")
    if ring is None or ground is None:
        raise mineral_search.SearchFailure("role_document_unavailable")
    ring_context, ground_context = _equipment(ring, rules), _equipment(ground, rules)
    key = mineral_search.fingerprint((ring.fingerprint, ground.fingerprint))
    return mineral_search.Context(
        methods=ring_context.methods | ground_context.methods,
        role_fingerprint=key,
        ring_context=ring_context,
        ground_context=ground_context,
    )
