# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Pure rare-role evidence, separate from the physical session's cargo."""

from __future__ import annotations

from dataclasses import asdict, dataclass

from emerit import rare_circuits, ship_role_reader, ship_roles


def _evidence(value: ship_roles.EvidenceValue) -> rare_circuits.BudgetEvidence:
    reference = tuple(asdict(value.reference).items()) if value.reference is not None else ()
    return rare_circuits.BudgetEvidence(value.value, value.origin, value.unit, value.at, value.source, reference)


@dataclass(frozen=True, slots=True)
class RareRoleContext:
    """An immutable result of the one relevant assignment, including refusal."""

    status: str
    reasons: tuple[str, ...]
    planning: rare_circuits.PlanningContext
    semantic_key: tuple
    source_dataset_id: str | None = None

    def packet(self) -> dict:
        packet = asdict(self.planning)
        packet.update(status=self.status, reasons=self.reasons)
        return packet


def from_snapshot(snapshot: ship_role_reader.Snapshot) -> RareRoleContext:
    """Ignore unrelated assignments; absent/invalid never select the session."""
    document = snapshot.document
    context = None
    reasons = ()
    if document.status == "valid":
        context = snapshot.context("rare_goods")
        if context is None:
            reasons = ("rare_role_assignment_unavailable",)
    elif document.status == "absent":
        reasons = ("rare_role_assignment_unavailable",)
    else:
        reasons = ("role_document_unavailable", *document.reasons)
    role = context.role if context is not None else None
    if role is not None:
        reasons = role.reasons
    refused = context is None or bool({"configuration_unavailable", "legacy_source_unavailable"}.intersection(reasons))

    def evidence(key: str) -> rare_circuits.BudgetEvidence:
        return _evidence(role.field(key)) if role is not None else rare_circuits.BudgetEvidence()

    rejected = []

    def cargo_evidence(key: str) -> rare_circuits.BudgetEvidence:
        received = evidence(key)
        if received.unit not in (None, "t") or (
            received.value is not None and (type(received.value) is not int or received.value < 0)
        ):
            rejected.append((key, received))
            return rare_circuits.BudgetEvidence(source="rejected_budget_evidence")
        return received

    capacity, reserves = cargo_evidence("capacity"), cargo_evidence("reserves")
    if rejected:
        reasons = (*reasons, "rare_budget_evidence_unavailable")
        refused = True
    budget = rare_circuits.FutureCargoBudget(
        capacity=capacity,
        reserves=reserves,
        role_key=role.role if role is not None else None,
        mode=role.mode if role is not None else None,
        role_fingerprint=context.fingerprint if context is not None else None,
        role_fields=tuple(
            (name, evidence(key))
            for name, key in (
                ("model", "model"),
                ("required_pad", "pad"),
                ("maximum_jump_range", "maximum_jump_range"),
                ("empty_range", "empty_range"),
                ("loaded_range", "loaded_range"),
                ("reference_load", "reference_load"),
            )
        ),
        rejected_budget_evidence=tuple(rejected),
    )
    maximum = evidence("maximum_jump_range")
    native_maximum = (
        maximum.value
        if maximum.origin == "observed"
        and maximum.reference
        and role is not None
        and role.ship_key is not None
        and role.reference is not None
        and maximum.reference == tuple(asdict(role.reference).items())
        else None
    )
    pad = evidence("pad")
    reference = tuple(asdict(role.reference).items()) if role is not None and role.reference is not None else ()
    planning = rare_circuits.PlanningContext(
        source_kind="role",
        selection_key=role.ship_key if role is not None else None,
        loadout_ref=reference,
        equipment_at=role.reference.timestamp if reference else None,
        ship_name=None,
        ship_model=evidence("model").value,
        scenario="future_configuration_budget",
        nominal_capacity=budget.capacity.value,
        usable_space=None,
        retained_cargo=None,
        cargo_at=None,
        required_pad=pad.value,
        reference_maximum_range=native_maximum,
        required_pad_source=pad.origin if pad.value is not None else None,
        future_budget=budget,
    )
    key = (
        document.status,
        context.fingerprint if context is not None else None,
        snapshot.fingerprint if document.status not in ("valid", "absent") else None,
        tuple(reasons),
    )
    return RareRoleContext(
        "unavailable" if refused else "received",
        tuple(reasons),
        planning,
        key,
        role.ship_key[0] if role is not None and role.ship_key is not None else None,
    )
