# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Immutable calculation roles, separate from a ship being piloted.

This module performs no reads or writes. Native observations must already have
been admitted by the fleet owner; legacy inputs remain explicitly supplied.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

ROLE_KEYS = ("laser_mining", "planetary_mining", "bulk_cargo", "medium_cargo", "long_range_cargo")
MODES = ("automatic", "follow_latest", "pinned", "custom")
CARGO_ASSIGNMENTS = ("power_transport", "flood")
MAX_DOCUMENT_BYTES = 64 * 1024
MAX_MODULES = 256
FIELDS = (
    "capacity",
    "reserves",
    "useful_capacity",
    "loaded_range",
    "reference_load",
    "empty_range",
    "pad",
    "methods",
    "tools",
    "vehicle",
    "fuel",
    "maximum_jump_range",
    "model",
)
OVERRIDE_FIELDS = tuple(field for field in FIELDS if field not in ("useful_capacity", "maximum_jump_range", "model"))
ASSIGNMENTS = {
    "ring_mining": ("laser_mining",),
    "planetary_mining": ("planetary_mining",),
    "power_transport": ("bulk_cargo", "medium_cargo"),
    "flood": ("bulk_cargo", "medium_cargo"),
    "rare_goods": ("long_range_cargo", "bulk_cargo", "medium_cargo"),
}
ShipKey = tuple[str, str, int, str]


@dataclass(frozen=True, slots=True)
class LoadoutReference:
    event_id: int | None
    file_name: str
    line_no: int
    timestamp: str
    sha256: str

    @property
    def source_key(self) -> tuple[str, int, str, str]:
        """Stable source identity; a replay can allocate a different event id."""
        return self.file_name, self.line_no, self.timestamp, self.sha256


@dataclass(frozen=True, slots=True)
class EvidenceValue:
    value: Any = None
    origin: str = "unknown"
    unit: str | None = None
    at: str | None = None
    source: str | None = None
    reference: LoadoutReference | None = None


@dataclass(frozen=True, slots=True)
class RoleConfig:
    role: str
    mode: str = "automatic"
    ship_key: ShipKey | None = None
    loadout_reference: LoadoutReference | None = None
    overrides: tuple[tuple[str, EvidenceValue], ...] = ()

    @property
    def declares_cargo_dimensions(self) -> bool:
        """An explicit unknown is also a declaration about this hold or pad."""
        return any(name in ("capacity", "pad") and item.origin == "user" for name, item in self.overrides)


@dataclass(frozen=True, slots=True)
class RoleDocument:
    raw: str | None = None
    status: str = "absent"
    roles: tuple[RoleConfig, ...] = ()
    assignments: tuple[tuple[str, str], ...] = ()
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ShipObservation:
    ship_key: ShipKey
    reference: LoadoutReference
    fields: tuple[tuple[str, EvidenceValue], ...]
    modules: tuple[str, ...] = ()
    status: str = "received"


@dataclass(frozen=True, slots=True)
class ResolvedRole:
    role: str
    mode: str
    ship_key: ShipKey | None
    reference: LoadoutReference | None
    fields: tuple[tuple[str, EvidenceValue], ...]
    reasons: tuple[str, ...]
    fingerprint: str
    legacy: bool = False

    def field(self, name: str) -> EvidenceValue:
        return dict(self.fields).get(name, EvidenceValue())


@dataclass(frozen=True, slots=True)
class FleetShip:
    name: str | None
    ident: str | None
    equipment: str
    tool_counts: tuple[tuple[str, int], ...]
    source: str
    at: str | None = None
    ownership: str | None = None


@dataclass(frozen=True, slots=True)
class RoleEvaluationContext:
    role: ResolvedRole
    assignment: str
    fingerprint: str
    fleet_ship: FleetShip | None = None

    @property
    def physical_mining_outfit(self) -> bool:
        """Whether the selected hold and mining equipment belong to a documented fleet hull."""
        if self.assignment not in ("ring_mining", "planetary_mining"):
            return False
        if self.fleet_ship is not None:
            return True
        if self.role.mode not in ("follow_latest", "pinned") or not self.role.ship_key or not self.role.reference:
            return False
        if self.role.field("capacity").origin != "observed" or self.role.field("pad").origin != "documented":
            return False
        field = self.role.field("vehicle" if self.assignment == "planetary_mining" else "tools")
        return bool(field.value and (field.origin == "observed" or field.source == "compatible_hangar"))

    @property
    def physical_cargo_outfit(self) -> bool:
        """Whether this destination cargo configuration uses the documented hull, hold and pad."""
        role = self.role
        if self.assignment not in CARGO_ASSIGNMENTS or not role.ship_key or not role.reference:
            return False
        if role.mode not in ("follow_latest", "pinned") and not (
            role.mode == "automatic" and self.fleet_ship is not None and self.fleet_ship.equipment == "observed"
        ):
            return False
        hold, pad = role.field("capacity"), role.field("pad")
        return bool(hold.origin == "observed" and hold.value and pad.origin == "documented" and pad.value)

    def capacity_field(self) -> str:
        """Name the capacity admitted for this calculation, preserving its original provenance."""
        role = self.role
        if self.fleet_ship is not None and role.field("reserves") == EvidenceValue():
            return "capacity"
        if (
            self.assignment in ("ring_mining", "planetary_mining", *CARGO_ASSIGNMENTS)
            and role.mode in ("follow_latest", "pinned")
            and role.field("capacity").origin == "observed"
            and role.field("reserves") == EvidenceValue()
        ):
            return "capacity"
        if role.legacy:
            return "capacity"
        if self.assignment in ("ring_mining", "planetary_mining") and role.mode == "automatic" and not role.reasons:
            total, reserves = role.field("capacity"), role.field("reserves")
            if total.origin == "legacy" and total.value is not None and reserves == EvidenceValue():
                return "capacity"
        return "useful_capacity"


def _pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate_member")
        result[key] = value
    return result


def _nonfinite(_value: str) -> Any:
    raise ValueError("nonfinite_value")


def _closed(value: Any, required: set[str], optional: set[str] = frozenset()) -> dict[str, Any]:
    if type(value) is not dict or not required <= value.keys() or value.keys() - required - optional:
        raise ValueError("invalid_members")
    return value


def _text(value: Any, *, optional: bool = False) -> bool:
    return (value is None and optional) or (type(value) is str and bool(value) and len(value) <= 4096)


def _reference(value: Any) -> LoadoutReference | None:
    if value is None:
        return None
    data = _closed(value, {"event_id", "file_name", "line_no", "timestamp", "sha256"})
    ref = LoadoutReference(**data)
    if (
        not (ref.event_id is None or type(ref.event_id) is int and ref.event_id >= 0)
        or type(ref.line_no) is not int
        or ref.line_no < 1
        or not _text(ref.file_name)
        or not _text(ref.timestamp)
        or type(ref.sha256) is not str
        or len(ref.sha256) != 64
        or any(char not in "0123456789abcdef" for char in ref.sha256)
    ):
        raise ValueError("invalid_reference")
    return ref


def _ship_key(value: Any) -> ShipKey | None:
    if value is None:
        return None
    if (
        type(value) not in (list, tuple)
        or len(value) != 4
        or not all(_text(value[index]) for index in (0, 1, 3))
        or type(value[2]) is not int
        or value[2] < 0
    ):
        raise ValueError("invalid_ship_identity")
    return tuple(value)


def _number(value: Any) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def _field(name: str, evidence: EvidenceValue, *, override: bool = False) -> None:
    if name not in FIELDS or not isinstance(evidence, EvidenceValue):
        raise ValueError("invalid_field")
    if evidence.origin not in (
        ("user", "legacy") if override else ("observed", "documented", "estimated", "user", "legacy", "unknown")
    ):
        raise ValueError("invalid_origin")
    if not all(_text(value, optional=True) for value in (evidence.unit, evidence.at, evidence.source)):
        raise ValueError("invalid_provenance")
    if evidence.reference is not None:
        _reference(asdict(evidence.reference))
    value = evidence.value
    if value is None:
        return
    if name in ("capacity", "reserves", "useful_capacity", "reference_load"):
        if type(value) is not int or value < 0:
            raise ValueError("invalid_capacity")
    elif name in ("loaded_range", "empty_range", "maximum_jump_range"):
        if not _number(value):
            raise ValueError("invalid_range")
    elif name == "pad":
        if value not in ("S", "M", "L"):
            raise ValueError("invalid_pad")
    elif name == "methods":
        if (
            type(value) is not tuple
            or len(set(value)) != len(value)
            or not set(value)
            <= {
                "laser",
                "abrasion",
                "subsurface",
                "core",
                "planetary",
            }
        ):
            raise ValueError("invalid_methods")
    elif not (name == "tools" and value == "") and not _text(value):
        raise ValueError("invalid_field_value")


def _validate_config(config: RoleConfig) -> None:
    if config.role not in ROLE_KEYS or config.mode not in MODES:
        raise ValueError("invalid_role")
    _ship_key(config.ship_key)
    if config.ship_key is not None and type(config.ship_key) is not tuple:
        raise ValueError("mutable_ship_identity")
    if config.loadout_reference is not None:
        _reference(asdict(config.loadout_reference))
    if config.mode in ("follow_latest", "pinned") and config.ship_key is None:
        raise ValueError("ship_identity_missing")
    if config.mode == "automatic" and config.ship_key is not None:
        raise ValueError("unexpected_ship_identity")
    if config.mode == "pinned" and config.loadout_reference is None:
        raise ValueError("loadout_reference_missing")
    if config.mode != "pinned" and config.loadout_reference is not None:
        raise ValueError("unexpected_reference")
    if type(config.overrides) is not tuple or len(dict(config.overrides)) != len(config.overrides):
        raise ValueError("invalid_overrides")
    for name, evidence in config.overrides:
        if name not in OVERRIDE_FIELDS:
            raise ValueError("invalid_override")
        _field(name, evidence, override=True)


def validate_roles(document: RoleDocument) -> RoleDocument:
    """Reject invalid edits without changing the original raw document."""
    if document.status != "valid" or type(document.roles) is not tuple or len(document.roles) != len(ROLE_KEYS):
        raise ValueError("invalid_document")
    if {role.role for role in document.roles} != set(ROLE_KEYS):
        raise ValueError("invalid_roles")
    for config in document.roles:
        _validate_config(config)
    if type(document.assignments) is not tuple or len(dict(document.assignments)) != len(document.assignments):
        raise ValueError("invalid_assignments")
    if set(dict(document.assignments)) != set(ASSIGNMENTS):
        raise ValueError("invalid_assignments")
    if any(role not in ASSIGNMENTS[assignment] for assignment, role in document.assignments):
        raise ValueError("invalid_assignment_role")
    return document


def _data(document: RoleDocument) -> dict[str, Any]:
    roles = {}
    for config in document.roles:
        roles[config.role] = {
            "mode": config.mode,
            "ship_key": config.ship_key,
            "loadout_reference": asdict(config.loadout_reference) if config.loadout_reference else None,
            "overrides": {key: asdict(value) for key, value in config.overrides},
        }
    return {"version": 1, "roles": roles, "assignments": dict(document.assignments)}


def dump_roles(document: RoleDocument) -> str:
    """Serialise a validated edit; never normalise an invalid stored document."""
    validate_roles(document)
    raw = json.dumps(_data(document), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    if len(raw.encode("utf-8")) > MAX_DOCUMENT_BYTES:
        raise ValueError("document_budget_exceeded")
    return raw


def parse_roles(raw: str | None) -> RoleDocument:
    """Preserve absent, malformed and unknown-version input without any repair."""
    if raw is None:
        return RoleDocument()
    try:
        if type(raw) is not str or len(raw.encode("utf-8")) > MAX_DOCUMENT_BYTES:
            raise ValueError("document_budget_exceeded")
        data = _closed(
            json.loads(raw, object_pairs_hook=_pairs, parse_constant=_nonfinite), {"version", "roles", "assignments"}
        )
        if type(data["version"]) is not int:
            raise ValueError("invalid_version")
        if data["version"] != 1:
            return RoleDocument(raw=raw, status="unsupported", reasons=("unsupported_version",))
        roles = _closed(data["roles"], set(ROLE_KEYS))
        configs = []
        for role in ROLE_KEYS:
            value = _closed(roles[role], {"mode", "ship_key", "loadout_reference", "overrides"})
            overrides = _closed(value["overrides"], set(), set(OVERRIDE_FIELDS))
            fields = []
            for name, item in overrides.items():
                evidence = _closed(item, {"value", "origin", "unit", "at", "source", "reference"})
                fields.append(
                    (
                        name,
                        EvidenceValue(
                            value=tuple(evidence["value"])
                            if name == "methods" and type(evidence["value"]) is list
                            else evidence["value"],
                            origin=evidence["origin"],
                            unit=evidence["unit"],
                            at=evidence["at"],
                            source=evidence["source"],
                            reference=_reference(evidence["reference"]),
                        ),
                    )
                )
            configs.append(
                RoleConfig(
                    role,
                    value["mode"],
                    _ship_key(value["ship_key"]),
                    _reference(value["loadout_reference"]),
                    tuple(fields),
                )
            )
        assignments = _closed(data["assignments"], set(ASSIGNMENTS))
        document = RoleDocument(raw, "valid", tuple(configs), tuple(assignments.items()))
        validate_roles(document)
        return document
    except (ValueError, TypeError, AttributeError, KeyError, RecursionError, OverflowError, UnicodeError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) and exc.args else "invalid_document"
        return RoleDocument(raw=raw, status="invalid", reasons=(reason,))


def resolve_assignments(document: RoleDocument) -> tuple[tuple[str, str], ...]:
    return validate_roles(document).assignments


def convert_legacy(
    *,
    mining_capacity: int | None = None,
    methods: tuple[str, ...] = (),
    pad: str | None = None,
) -> RoleDocument:
    """Build an explicit conversion draft; opening a screen must not store it."""
    if mining_capacity is not None and (type(mining_capacity) is not int or mining_capacity < 0):
        raise ValueError("invalid_capacity")
    configs = []
    for role in ROLE_KEYS:
        fields = []
        if pad is not None:
            fields.append(("pad", EvidenceValue(pad, "legacy", source="previous_setting")))
        if role in ("laser_mining", "planetary_mining"):
            if mining_capacity:
                fields.append(("capacity", EvidenceValue(mining_capacity, "legacy", "t", source="previous_setting")))
            if methods:
                fields.append(("methods", EvidenceValue(methods, "legacy", source="previous_setting")))
        configs.append(RoleConfig(role, overrides=tuple(fields)))
    assignments = tuple((name, values[0]) for name, values in ASSIGNMENTS.items())
    return validate_roles(RoleDocument(status="valid", roles=tuple(configs), assignments=assignments))


def observation_from_selected(selected: Mapping[str, Any], *, tools: str | None = None) -> ShipObservation | None:
    """Freeze an already admitted fleet loadout; never repair an unknown one."""
    if selected.get("status") != "received":
        return None
    key = _ship_key(selected.get("selection_key"))
    reference = _reference(selected.get("loadout_ref"))
    payload = selected.get("payload")
    if key is None or reference is None or not isinstance(payload, Mapping):
        raise ValueError("invalid_observation")
    modules = payload.get("Modules")
    if type(modules) is not list or len(modules) > MAX_MODULES:
        raise ValueError("observation_budget_exceeded")
    values = {
        "capacity": selected.get("capacity"),
        "maximum_jump_range": selected.get("maximum_jump_range"),
        "model": payload.get("Ship"),
        "tools": tools,
    }
    fields = tuple(
        (name, EvidenceValue(value, "observed", at=reference.timestamp, source="Loadout", reference=reference))
        for name, value in values.items()
    )
    for name, evidence in fields:
        _field(name, evidence)
    frozen_modules = tuple(json.dumps(item, sort_keys=True, separators=(",", ":"), allow_nan=False) for item in modules)
    return ShipObservation(key, reference, fields, frozen_modules)


def derive_planning_fields(fields: dict[str, EvidenceValue]) -> tuple[str, ...]:
    """Resolve the usable hold and range requirements for this single outfit."""
    reasons = []
    capacity, reserves = fields["capacity"], fields.get("reserves", EvidenceValue())
    useful = EvidenceValue()
    if capacity.value is not None and reserves.value is not None:
        if reserves.value <= capacity.value:
            origin = next(
                (value for value in ("user", "legacy", "unknown") if value in (capacity.origin, reserves.origin)),
                "observed",
            )
            useful = EvidenceValue(
                capacity.value - reserves.value, origin, "t", capacity.at, "capacity_minus_reserves", capacity.reference
            )
        else:
            reasons.append("reserves_exceed_capacity")
    fields["useful_capacity"] = useful
    if (
        fields.get("loaded_range", EvidenceValue()).value is not None
        and fields.get("reference_load", EvidenceValue()).value is None
    ):
        reasons.append("loaded_range_reference_missing")
    return tuple(reasons)


def resolve_role(
    config: RoleConfig,
    observations: tuple[ShipObservation, ...] = (),
    *,
    legacy_fields: tuple[tuple[str, EvidenceValue], ...] = (),
    legacy_problem: str | None = None,
    destination_cargo: bool = False,
) -> ResolvedRole:
    """Resolve already-admitted evidence, keeping explicit unknown overrides."""
    _validate_config(config)
    legacy = (
        config.mode == "automatic"
        and config.ship_key is None
        and all(item.origin == "legacy" for _, item in config.overrides)
        and legacy_problem is None
    )
    if type(legacy_fields) is not tuple or len(dict(legacy_fields)) != len(legacy_fields):
        raise ValueError("invalid_legacy_fields")
    reasons: list[str] = []
    if config.mode == "automatic" and legacy_problem is not None:
        if type(legacy_problem) is not str or not legacy_problem:
            raise ValueError("invalid_legacy_problem")
        reasons.append(legacy_problem)
    fields = {name: EvidenceValue() for name in FIELDS}
    chosen = None
    if config.mode == "automatic":
        fields.update(dict(legacy_fields))
    elif config.mode != "custom":
        matches = []
        for item in observations:
            _ship_key(item.ship_key)
            if type(item.ship_key) is not tuple:
                raise ValueError("mutable_ship_identity")
            _reference(asdict(item.reference))
            if type(item.fields) is not tuple or len(dict(item.fields)) != len(item.fields):
                raise ValueError("invalid_observation")
            if (
                type(item.modules) is not tuple
                or len(item.modules) > MAX_MODULES
                or not all(type(module) is str for module in item.modules)
            ):
                raise ValueError("observation_budget_exceeded")
            for name, evidence in item.fields:
                _field(name, evidence)
            if item.ship_key == config.ship_key and item.status == "received":
                matches.append(item)
        if config.mode == "pinned":
            matches = [item for item in matches if item.reference.source_key == config.loadout_reference.source_key]
        if matches:
            # The fleet owner supplies native order, after refusing ambiguous sources.
            chosen = matches[-1]
            fields.update(dict(chosen.fields))
        else:
            reasons.append("configuration_unavailable")
    for name, evidence in config.overrides:
        if (
            config.mode in ("follow_latest", "pinned")
            and evidence.origin == "legacy"
            and (
                config.role in ("laser_mining", "planetary_mining")
                and name in ("capacity", "pad", "methods")
                or destination_cargo
                and name in ("capacity", "pad")
            )
        ):
            # Old conversions carried the global ship's fields into a newly
            # selected hull. Retain the document and apply that hull's own facts.
            continue
        fields[name] = evidence
    for name, evidence in fields.items():
        _field(name, evidence)
    reasons.extend(derive_planning_fields(fields))
    pairs = tuple((name, fields[name]) for name in FIELDS)
    identity = config.ship_key if chosen is None else chosen.ship_key
    reference = config.loadout_reference if chosen is None else chosen.reference
    evidence_data = []
    for name, item in pairs:
        data = asdict(item)
        if item.reference is not None:
            data["reference"] = item.reference.source_key
        evidence_data.append((name, data))
    value = {
        "role": config.role,
        "mode": config.mode,
        "ship_key": identity,
        "reference": reference.source_key if reference else None,
        "fields": evidence_data,
        "reasons": reasons,
        "legacy": legacy,
    }
    digest = hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()
    return ResolvedRole(config.role, config.mode, identity, reference, pairs, tuple(reasons), digest, legacy)


def evaluation_context(role: ResolvedRole, assignment: str, document: RoleDocument) -> RoleEvaluationContext:
    """Bind one resolved configuration to the document's explicit assignment."""
    assignments = dict(resolve_assignments(document))
    if assignments.get(assignment) != role.role:
        raise ValueError("assignment_mismatch")
    key = (role.fingerprint, assignment, assignments[assignment])
    digest = hashlib.sha256(json.dumps(key, separators=(",", ":")).encode()).hexdigest()
    return RoleEvaluationContext(role, assignment, digest)


def range_for_load(role: ResolvedRole, load: int) -> EvidenceValue:
    """A declared loaded range is conditional and never extrapolated upward."""
    if type(load) is not int or load < 0:
        raise ValueError("invalid_load")
    if load == 0:
        return role.field("empty_range")
    reference = role.field("reference_load").value
    if reference is None or load > reference:
        return EvidenceValue()
    return role.field("loaded_range")
