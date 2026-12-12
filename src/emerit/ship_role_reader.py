# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Receive one bounded calculation-role context, away from painting and ticks.

Fleet alone admits native equipment. This adapter groups the at most five
references, supplies the previous calculation's explicitly qualified inputs,
and keeps an immutable fingerprint of the effective assignments. It never
loads configuration or journals, opens files, writes, or replaces an invalid
document with defaults.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import asdict, dataclass, replace
from datetime import datetime

from emerit import fleet, ship_roles
from emerit.config import Settings
from emerit.powerplay import parse_timestamp
from emerit.rules import METHODS, GameRules
from emerit.storage import repo

META_KEY = "ui:ship_roles"
METHODS_META_KEY = repo.MINING_METHODS_META_KEY
PAD_META_KEY = "ui:required_pad"
# SQLite TEXT may be UTF-16. The codec separately enforces the 64 KiB UTF-8
# document budget; this is only the pre-materialization database-read ceiling.
MAX_STORED_BYTES = 2 * ship_roles.MAX_DOCUMENT_BYTES


class RoleReadFailure(RuntimeError):
    """A technical refusal key; presentation owns its translated explanation."""


@dataclass(frozen=True, slots=True)
class Snapshot:
    document: ship_roles.RoleDocument
    roles: tuple[ship_roles.ResolvedRole, ...]
    contexts: tuple[ship_roles.RoleEvaluationContext, ...]
    fingerprint: str
    problems: tuple[str, ...] = ()
    legacy_ships: repo.Fleet | None = None
    automatic_roles: tuple[ship_roles.ResolvedRole, ...] = ()
    ship_labels: tuple[tuple[str, str | None, str | None], ...] = ()
    fleet_mining: tuple[ship_roles.RoleEvaluationContext, ...] = ()
    fleet_planetary: tuple[ship_roles.RoleEvaluationContext, ...] = ()
    fleet_assignments: tuple[str, ...] = ()
    fleet_cargo: tuple[ship_roles.RoleEvaluationContext, ...] = ()

    def fleet_for(self, assignment: str) -> tuple[ship_roles.RoleEvaluationContext, ...]:
        if assignment == "ring_mining":
            return self.fleet_mining
        if assignment == "planetary_mining":
            return self.fleet_planetary
        return tuple(ctx for ctx in self.fleet_cargo if ctx.assignment == assignment)

    def for_context(self, context: ship_roles.RoleEvaluationContext) -> Snapshot:
        """Project this fleet option while retaining the other admitted assignments."""
        contexts = {choice.assignment: choice for choice in self.contexts}
        contexts[context.assignment] = context
        roles = {role.role: role for role in self.roles}
        roles[context.role.role] = context.role
        return replace(self, contexts=tuple(contexts.values()), roles=tuple(roles.values()))

    def context(self, assignment: str) -> ship_roles.RoleEvaluationContext | None:
        """Absent keeps the previous path; invalid never silently takes that path."""
        if self.document.status == "absent":
            return next((ctx for ctx in self.contexts if ctx.assignment == assignment and ctx.fleet_ship), None)
        if self.document.status != "valid":
            raise RoleReadFailure("role_document_unavailable")
        return next((context for context in self.contexts if context.assignment == assignment), None)


# A combat-only calculation has no ship evidence. The editor and sheets still
# receive all native observations, independently of this ranking input.
UNUSED = Snapshot(ship_roles.RoleDocument(), (), (), "unused")


def effective_capacity(context: ship_roles.RoleEvaluationContext) -> int | None:
    """Keep the previous full-hold model distinct from explicit usable capacity."""
    return context.role.field(context.capacity_field()).value


def effective_methods(context: ship_roles.RoleEvaluationContext, rules: GameRules) -> frozenset[str] | None:
    """Derive methods only from the selected role's declaration or native tools."""
    methods = context.role.field("methods")
    if methods.value is not None:
        return frozenset(methods.value)
    if methods.origin == "user":
        return None
    tools = context.role.field("tools")
    if context.assignment == "ring_mining" and tools.origin == "observed" and isinstance(tools.value, str):
        return rules.tool_methods(tools.value)
    return None


def effective_pad(context: ship_roles.RoleEvaluationContext) -> str | None:
    """An unknown pad is never supplied by a role name or the current ship."""
    return context.role.field("pad").value


def input_revision(conn: sqlite3.Connection) -> int:
    """Read the transaction's durable revision of the inputs used by fleet roles."""
    row = conn.execute("SELECT revision FROM fleet_input_revision WHERE id=1").fetchone()
    if row is None or type(row[0]) is not int or row[0] < 0:
        raise RoleReadFailure("role_source_incomplete")
    return row[0]


def read_document(conn: sqlite3.Connection) -> ship_roles.RoleDocument:
    """Check the stored type and byte size before receiving the document."""
    row = conn.execute(
        "SELECT typeof(value), length(CAST(value AS BLOB)),"
        " CASE WHEN length(CAST(value AS BLOB)) <= ? THEN value ELSE NULL END"
        " FROM meta WHERE key = ?",
        (MAX_STORED_BYTES, META_KEY),
    ).fetchone()
    if row is None:
        return ship_roles.RoleDocument()
    kind, size, raw = tuple(row)
    if size is None or size > MAX_STORED_BYTES:
        return ship_roles.RoleDocument(status="invalid", reasons=("document_budget_exceeded",))
    if kind != "text":
        return ship_roles.RoleDocument(raw=raw, status="invalid", reasons=("document_type_invalid",))
    return ship_roles.parse_roles(raw)


def _stored_text(conn: sqlite3.Connection, key: str, limit: int) -> tuple[bool, str | None]:
    row = conn.execute(
        "SELECT typeof(value), length(CAST(value AS BLOB)),"
        " CASE WHEN typeof(value) = 'text' AND length(CAST(value AS BLOB)) <= ? THEN value END"
        " FROM meta WHERE key = ?",
        (limit, key),
    ).fetchone()
    if row is None:
        return False, None
    return True, row[2] if row[0] == "text" and row[1] <= limit else None


def _committed_pad(conn: sqlite3.Connection, initial_pad: str | None) -> tuple[str | None, tuple[str, ...]]:
    present, raw = _stored_text(conn, PAD_META_KEY, 8)
    if not present:
        return initial_pad, ()
    return (raw, ()) if raw in {"S", "M", "L"} else (None, ("legacy_pad_unavailable",))


def committed_profile(
    conn: sqlite3.Connection, initial_settings: Settings
) -> tuple[frozenset[str] | None, int | None, str | None, tuple[str, ...]]:
    """Read only committed legacy UI choices, without activating an edit.

    Missing methods/pad use the supplied immutable startup configuration. A
    present invalid value stays unknown and is reported. Capacity zero retains
    its previous automatic meaning; it is not a known zero-capacity ship.
    The caller owns the coherent-read boundary around this and other inputs.
    """
    pad, pad_problems = _committed_pad(conn, initial_settings.required_pad)
    problems = list(pad_problems)
    methods, capacity = initial_settings.mining_methods, None
    present, raw = _stored_text(conn, METHODS_META_KEY, 4096)
    if present:
        parts = raw.split(",") if raw is not None else []
        methods = (
            frozenset(parts)
            if parts and len(set(parts)) == len(parts) and all(part in METHODS for part in parts)
            else None
        )
        if methods is None:
            problems.append("legacy_methods_unavailable")
    present, raw = _stored_text(conn, repo.MINING_CAPACITY_META_KEY, 128)
    if present:
        if raw is not None and raw.isascii() and raw.isdigit():
            capacity = int(raw) or None
        else:
            problems.append("legacy_capacity_unavailable")
    return methods, capacity, pad, tuple(problems)


def _unique_members(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("ambiguous_legacy_vehicle")
        result[key] = value
    return result


def _legacy_vehicle(conn: sqlite3.Connection, rules: GameRules, now: datetime) -> ship_roles.EvidenceValue:
    """Keep the previous vehicle heuristic dated and separate from carrier proof."""
    rows = conn.execute(
        "SELECT timestamp, CASE WHEN length(CAST(payload AS BLOB)) <= 65536 THEN payload END"
        " FROM journal_events WHERE event='LaunchSRV' ORDER BY timestamp DESC, event_id DESC LIMIT 2"
    ).fetchall()
    unknown = ship_roles.EvidenceValue(source="previous_vehicle_unavailable")
    if not rows or len(rows) == 2 and rows[0][0] == rows[1][0]:
        return unknown
    at, raw = tuple(rows[0])
    if type(raw) is not str:
        return unknown
    try:
        instant = parse_timestamp(at)
        data = json.loads(raw, object_pairs_hook=_unique_members)
        if (
            instant > now
            or not isinstance(data, dict)
            or data.get("event") != "LaunchSRV"
            or parse_timestamp(data.get("timestamp")) != instant
            or type(data.get("SRVType")) is not str
        ):
            return unknown
        key = data["SRVType"].lower()
        if key not in rules.rhino.vehicles:
            return unknown
    except (ValueError, TypeError, AttributeError, RecursionError, OverflowError):
        return unknown
    return ship_roles.EvidenceValue(key, "legacy", at=at, source="previous_vehicle")


def _legacy_fields(
    role: str,
    ships: repo.Fleet | None,
    capacity: int | None,
    capacity_source: str,
    pad: str | None,
    methods: frozenset[str] | None,
    vehicle: ship_roles.EvidenceValue,
) -> tuple[tuple[str, ship_roles.EvidenceValue], ...]:
    mining = role in {"laser_mining", "planetary_mining"}
    ship = (ships.mining if mining else ships.transport) if ships is not None else None
    values = {
        "capacity": capacity if mining else ship.capacity if ship is not None else None,
        "pad": pad,
        "model": ship.key if ship is not None else None,
        "tools": ship.tools if ship is not None else None,
    }
    if mining:
        values["methods"] = tuple(method for method in METHODS if method in methods) if methods is not None else None
    fields = tuple(
        (
            field,
            ship_roles.EvidenceValue(
                value,
                "legacy" if value is not None else "unknown",
                "t" if field == "capacity" else None,
                ship.at if ship is not None else None,
                capacity_source if field == "capacity" and mining else "previous_calculation",
            ),
        )
        for field, value in values.items()
    )
    return fields + (("vehicle", vehicle),) if role == "planetary_mining" else fields


def _fingerprint(document: ship_roles.RoleDocument, contexts: tuple[ship_roles.RoleEvaluationContext, ...]) -> str:
    if document.status == "valid":
        value = sorted((context.assignment, context.fingerprint) for context in contexts)
    else:
        raw = document.raw
        opaque = raw.encode("utf-8") if isinstance(raw, str) else raw if isinstance(raw, bytes) else b""
        value = [document.status, document.reasons, hashlib.sha256(opaque).hexdigest()]
    return hashlib.sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()


def _fleet_context(
    ship: dict,
    rules: GameRules,
    config: ship_roles.RoleConfig,
    assignment: str,
    counts: tuple[tuple[str, int], ...],
    methods: tuple[str, ...],
    equipment: str,
    source: str,
    vehicle: str | None = None,
) -> ship_roles.RoleEvaluationContext:
    native = ship.get("mining_equipment") or {}
    model = ship["model"].lower()
    reference = ship_roles.LoadoutReference(**ship["loadout_ref"]) if ship.get("loadout_ref") else None
    at = reference.timestamp if reference else ship.get("location_at")
    receipt = ship_roles.FleetShip(
        ship["name"] if isinstance(ship["name"], str) and len(ship["name"]) <= 128 else None,
        ship["ident"] if isinstance(ship["ident"], str) and len(ship["ident"]) <= 128 else None,
        equipment,
        counts,
        source,
        native.get("vehicle_at") if source == "LaunchSRV" else at,
        ship.get("ownership"),
    )

    def observed(value, unit=None):
        return (
            ship_roles.EvidenceValue(value, "observed", unit, at, "Loadout", reference)
            if value is not None
            else ship_roles.EvidenceValue()
        )

    origin = "observed" if equipment == "observed" else "estimated"
    fields = {
        "model": ship_roles.EvidenceValue(model, "observed", at=at, source="Loadout" if reference else "StoredShips"),
        "pad": ship_roles.EvidenceValue(rules.hull_pads.get(model), "documented", source="hull_size"),
        "capacity": observed(native.get("capacity"), "t"),
        "maximum_jump_range": observed(native.get("maximum_jump_range")),
    }
    if assignment not in ship_roles.CARGO_ASSIGNMENTS:
        fields["methods"] = ship_roles.EvidenceValue(methods, origin, at=at, source=source)
        fields["tools"] = ship_roles.EvidenceValue("+".join(key for key, _ in counts), origin, at=at, source=source)
    if equipment == "proposed" and fields["capacity"].value is not None:
        fields["capacity"] = replace(fields["capacity"], origin="estimated", source="last_outfit_assuming_same_hold")
    if vehicle:
        fields["vehicle"] = (
            dict(config.overrides)["vehicle"]
            if source == "declared_vehicle"
            else ship_roles.EvidenceValue(vehicle, origin, at=receipt.at, source=source)
        )
    overrides = dict(config.overrides)
    for key in ("reserves", "loaded_range", "reference_load", "empty_range"):
        if key in overrides and overrides[key].origin == "user":
            fields[key] = overrides[key]
    capacity = fields["capacity"].value
    reserve = fields.get("reserves")
    reasons = ()
    if assignment in ship_roles.CARGO_ASSIGNMENTS:
        reasons = ship_roles.derive_planning_fields(fields)
    elif capacity is not None and reserve and reserve.value is not None:
        if capacity >= reserve.value:
            fields["useful_capacity"] = ship_roles.EvidenceValue(
                capacity - reserve.value, "estimated", "t", source="reserves"
            )
        else:
            reasons = ("reserves_exceed_capacity",)
    # Replays can reallocate sqlite event ids. All durable identity goes through
    # the stable journal reference and native ship continuity.
    proof = [
        ship["key"],
        model,
        reference.source_key if reference else None,
        asdict(receipt),
        assignment,
        [(key, item.value, item.origin, item.source) for key, item in sorted(fields.items())],
    ]
    if assignment in ship_roles.CARGO_ASSIGNMENTS:
        proof.append(
            (
                config.role,
                [
                    (name, value.at, value.reference.source_key if value.reference else None)
                    for name, value in sorted(overrides.items())
                    if name in fields and value.origin == "user"
                ],
            )
        )
    digest = hashlib.sha256(json.dumps(proof, separators=(",", ":")).encode()).hexdigest()
    role = ship_roles.ResolvedRole(
        config.role, "automatic", ship["key"], reference, tuple(fields.items()), reasons, digest
    )
    return ship_roles.RoleEvaluationContext(role, assignment, digest, receipt)


def _fleet_options(
    native: dict, rules: GameRules, configs: tuple[ship_roles.RoleConfig, ...], allowed: frozenset[str] | None
) -> tuple[tuple, tuple]:
    by_role = {config.role: config for config in configs}
    ring = by_role.get("laser_mining", ship_roles.RoleConfig("laser_mining"))
    ground = by_role.get("planetary_mining", ship_roles.RoleConfig("planetary_mining"))
    # Legacy methods were copied from a previously global setting. A deliberate
    # role-specific declaration is still respected inside the allowed method set.
    permitted = allowed or frozenset()
    ring_declaration = dict(ring.overrides).get("methods")
    if ring_declaration and ring_declaration.origin == "user":
        permitted = permitted.intersection(ring_declaration.value or ())
    ground_declaration = dict(ground.overrides).get("methods")
    vehicle_declaration = dict(ground.overrides).get("vehicle")
    ground_allowed = allowed and "planetary" in allowed
    if ground_declaration and ground_declaration.origin == "user":
        ground_allowed = ground_allowed and "planetary" in (ground_declaration.value or ())
    mining, planetary = [], []
    for ship in native.get("mining_ships", ()):
        if not isinstance(ship.get("model"), str):
            continue
        data = ship.get("mining_equipment") or {}
        model = ship["model"].lower()
        if ring.mode == "automatic":
            counts = data.get("tool_counts") or ()
            mounted = dict(counts)
            fits = [(counts, "observed", "native_tools")] if counts else []
            proposed = rules.mining_refits.get(model) or rules.mining_refits.get("default")
            current_methods = rules.tool_methods("+".join(key for key, _ in counts))
            if (
                model in rules.hull_pads
                and proposed
                and any(mounted.get(key, 0) < quantity for key, quantity in proposed)
                and (model in rules.mining_refits or "laser" not in current_methods)
                and all(
                    (tool := rules.tools.get(key.split("_", 1)[0])) is not None
                    and (not tool.compatible_ships or model in tool.compatible_ships)
                    for key, _ in proposed
                )
            ):
                fits.append((proposed, "proposed", "compatible_refit"))
            for tools, equipment, source in fits:
                methods = rules.tool_methods("+".join(key for key, _ in tools))
                effective = tuple(key for key in METHODS if key in methods and key in permitted)
                if effective:
                    mining.append(_fleet_context(ship, rules, ring, "ring_mining", tools, effective, equipment, source))
        if ground.mode == "automatic" and ground_allowed:
            options = [(key, "proposed", "compatible_hangar") for key in data.get("hangars", ())]
            if data.get("vehicle"):
                options = [(data["vehicle"], "observed", data.get("vehicle_source", "native_vehicle"))]
            if vehicle_declaration and vehicle_declaration.origin == "user":
                options = [
                    (key, equipment, source if equipment == "observed" else "declared_vehicle")
                    for key, equipment, source in options
                    if key == vehicle_declaration.value
                ]
            for vehicle, equipment, source in options:
                planetary.append(
                    _fleet_context(
                        ship, rules, ground, "planetary_mining", (), ("planetary",), equipment, source, vehicle
                    )
                )
    return tuple(mining), tuple(planetary)


def _include_fleet(snapshot: Snapshot, native: dict, rules: GameRules, allowed: frozenset[str] | None) -> Snapshot:
    # A ship number from a startup, or a listing of stored ships, does not
    # establish the fitted hold of any hull. The historical profile remains
    # independently usable until a documented hull has its own native hold.
    documented = tuple(
        ship
        for ship in native.get("mining_ships", ())
        if ship.get("loadout_ref")
        and (ship.get("model") or "").lower() in rules.hull_pads
        and (ship.get("mining_equipment") or {}).get("capacity") is not None
    )
    if native.get("status") != "received" or not documented:
        return snapshot
    configs = {config.role: config for config in snapshot.document.roles}
    assigned = dict(snapshot.document.assignments)
    assignments = []
    cargo = []
    for key, choices in ship_roles.ASSIGNMENTS.items():
        if key == "rare_goods":
            continue
        role = assigned.get(key, choices[0])
        config = configs.get(role, ship_roles.RoleConfig(role))
        if config.mode != "automatic":
            continue
        if key in ship_roles.CARGO_ASSIGNMENTS:
            # A declared hold or pad describes one profile. It cannot certify
            # those dimensions for every hull in the player's hangar.
            if config.declares_cargo_dimensions:
                continue
            cargo.extend(
                _fleet_context(ship, rules, config, key, (), (), "observed", "Loadout")
                for ship in documented
                if ship["mining_equipment"]["capacity"] > 0
            )
        assignments.append(key)
    if not assignments:
        return snapshot
    mining, planetary = _fleet_options(native, rules, snapshot.document.roles, allowed)
    fingerprints = sorted(ctx.fingerprint for ctx in (*mining, *planetary, *cargo))
    digest = hashlib.sha256(json.dumps([snapshot.fingerprint, assignments, fingerprints]).encode()).hexdigest()
    return replace(
        snapshot,
        fingerprint=digest,
        fleet_mining=mining,
        fleet_planetary=planetary,
        fleet_assignments=tuple(assignments),
        fleet_cargo=tuple(cargo),
    )


def _selected_observation(selected: dict, role: str, rules: GameRules) -> ship_roles.ShipObservation | None:
    equipment = selected.get("mining_equipment") or {}
    counts = equipment.get("tool_counts")
    tools = "+".join(key for key, _ in counts) if counts is not None else None
    observation = ship_roles.observation_from_selected(selected, tools=tools)
    if observation is None:
        return None
    fields = dict(observation.fields)
    model = fields["model"].value
    pad = rules.hull_pads.get(model.lower()) if isinstance(model, str) else None
    if pad is not None:
        fields["pad"] = ship_roles.EvidenceValue(pad, "documented", source="hull_size")
    if role == "planetary_mining":
        vehicle = equipment.get("vehicle")
        origin, source = "observed", equipment.get("vehicle_source", "native_vehicle")
        at = equipment.get("vehicle_at") or observation.reference.timestamp
        if not vehicle and len(equipment.get("hangars", ())) == 1:
            vehicle, origin, source = equipment["hangars"][0], "estimated", "compatible_hangar"
        if vehicle:
            fields["vehicle"] = ship_roles.EvidenceValue(vehicle, origin, at=at, source=source)
            fields["methods"] = ship_roles.EvidenceValue(("planetary",), origin, at=at, source=source)
    return replace(observation, fields=tuple(fields.items()))


def load(
    conn: sqlite3.Connection,
    settings: Settings,
    rules: GameRules,
    now: datetime,
    *,
    methods: frozenset[str] | None = None,
    rare_goods_only: bool = False,
) -> Snapshot:
    """Read the ranking roles or just the committed assignment for a rare circuit."""
    return _load(conn, settings, rules, now, methods=methods, editor=False, rare_goods_only=rare_goods_only)[0]


def load_with_fleet(
    conn: sqlite3.Connection,
    settings: Settings,
    rules: GameRules,
    now: datetime,
    *,
    methods: frozenset[str] | None = None,
) -> tuple[Snapshot, dict]:
    """Return the editor's inventory and calculation from the same native read."""
    return _load(conn, settings, rules, now, methods=methods, editor=True, rare_goods_only=False)


def _load(
    conn: sqlite3.Connection,
    settings: Settings,
    rules: GameRules,
    now: datetime,
    *,
    methods: frozenset[str] | None,
    editor: bool,
    rare_goods_only: bool,
) -> tuple[Snapshot, dict]:
    """Read the role document and native references as one coherent observation.

    A later fleet observation unrelated to a pinned role does not change this
    context's fingerprint. Callers must still use their existing database and
    worker generation guards when admitting a result.
    """
    if methods is not None and (type(methods) is not frozenset or not methods <= set(METHODS)):
        raise ValueError("invalid_requested_methods")
    for attempt in range(2):
        version = conn.execute("PRAGMA data_version").fetchone()[0]
        document = read_document(conn)
        native = {}
        if document.status != "valid":
            snapshot = Snapshot(document, (), (), _fingerprint(document, ()), document.reasons)
            if editor or (
                not rare_goods_only
                and document.status == "absent"
                and conn.execute("SELECT 1 FROM journal_files LIMIT 1").fetchone()
            ):
                native = fleet.load(conn, rules, now)
            if document.status == "absent" and native:
                allowed = committed_profile(conn, settings)[0] if methods is None else methods
                snapshot = _include_fleet(snapshot, native, rules, allowed)
            if conn.execute("PRAGMA data_version").fetchone()[0] != version:
                if not attempt:
                    continue
                raise RoleReadFailure("role_source_changed")
            return snapshot, native
        assignments = document.assignments
        configs = document.roles
        if rare_goods_only:
            assigned = dict(assignments)["rare_goods"]
            configs = tuple(config for config in configs if config.role == assigned)
            assignments = (("rare_goods", assigned),)
        destination_roles = {role for key, role in assignments if key != "rare_goods"}
        needs_legacy = any(config.mode == "automatic" for config in configs)
        legacy_ships = None
        capacity, source = None, "unknown"
        legacy_problem = None
        legacy_pad = settings.required_pad
        legacy_methods = methods if methods is not None else settings.mining_methods
        setting_problems = []
        if needs_legacy:
            if rare_goods_only:
                legacy_pad, profile_problems = _committed_pad(conn, settings.required_pad)
                stored_capacity = None
            else:
                stored_methods, stored_capacity, legacy_pad, profile_problems = committed_profile(conn, settings)
                if methods is None:
                    legacy_methods = stored_methods
            setting_problems.extend(profile_problems)
            try:
                legacy_ships = repo.fleet(conn)
                if not rare_goods_only and "legacy_capacity_unavailable" not in profile_problems:
                    capacity, source = (
                        (stored_capacity, "previous_setting")
                        if stored_capacity is not None
                        else repo.mining_capacity(conn, legacy_ships)
                    )
            except sqlite3.OperationalError as exc:
                # An unrelated malformed retained payload must not erase a
                # separately admitted native/custom role. Busy, corrupt/schema
                # errors and source changes are not converted to this refusal.
                if exc.sqlite_errorcode != sqlite3.SQLITE_ERROR or str(exc) != "malformed JSON":
                    raise
                legacy_ships = None
                legacy_problem = "legacy_source_unavailable"
        vehicle = (
            _legacy_vehicle(conn, rules, now)
            if any(config.mode == "automatic" and config.role == "planetary_mining" for config in configs)
            else ship_roles.EvidenceValue()
        )
        native_configs = tuple(config for config in configs if config.mode in {"follow_latest", "pinned"})
        requested = tuple(
            (config.ship_key, asdict(config.loadout_reference) if config.loadout_reference is not None else None)
            for config in native_configs
        )
        observations = {}
        ship_labels = []
        problems = setting_problems + ([legacy_problem] if legacy_problem is not None else [])
        if requested:
            batch = fleet.load_many(conn, rules, now, requested, inventory_current=not rare_goods_only)
            native = batch["snapshot"]
            if len(batch["selections"]) != len(native_configs):
                raise RoleReadFailure("role_source_incomplete")
            for config, selected in zip(native_configs, batch["selections"], strict=True):
                if selected.get("status") != "received":
                    problems.extend(selected.get("reasons") or ("configuration_unavailable",))
                    continue
                observation = _selected_observation(selected, config.role, rules)
                if observation is not None:
                    observations[config.role] = (observation,)
                    ship = selected.get("ship")
                    if isinstance(ship, dict) and ship.get("key") == config.ship_key:

                        def safe_label(value: object) -> str | None:
                            return value if isinstance(value, str) and 0 < len(value) <= 128 else None

                        ship_labels.append((config.role, safe_label(ship.get("name")), safe_label(ship.get("ident"))))
        elif editor or any(c.mode == "automatic" and c.role in destination_roles for c in configs):
            native = fleet.load(conn, rules, now)
        legacy_fields = {
            config.role: _legacy_fields(
                config.role,
                legacy_ships,
                capacity,
                source,
                legacy_pad,
                legacy_methods,
                vehicle,
            )
            for config in configs
        }

        cargo_roles = {role for key, role in assignments if key in ship_roles.CARGO_ASSIGNMENTS}
        resolved = tuple(
            ship_roles.resolve_role(
                config,
                observations.get(config.role, ()),
                legacy_fields=legacy_fields[config.role],
                legacy_problem=legacy_problem,
                destination_cargo=config.role in cargo_roles,
            )
            for config in configs
        )
        # Reuse the same admitted observation to preview removal of an override.
        # No additional fleet read or change to the effective fingerprint.
        automatic_roles = tuple(
            ship_roles.resolve_role(
                replace(config, overrides=()),
                observations.get(config.role, ()),
                legacy_fields=legacy_fields[config.role],
                legacy_problem=legacy_problem,
            )
            for config in configs
        )
        by_role = {role.role: role for role in resolved}
        # A shared cargo role still has the original circuit semantics when
        # queried for rare goods, including old explicitly converted settings.
        rare_role = dict(assignments).get("rare_goods")
        rare = by_role.get(rare_role)
        if rare_role in cargo_roles and rare.mode in ("follow_latest", "pinned"):
            config = next(c for c in configs if c.role == rare_role)
            if any(name in ("capacity", "pad") and item.origin == "legacy" for name, item in config.overrides):
                rare = ship_roles.resolve_role(config, observations.get(rare_role, ()))
        contexts = tuple(
            ship_roles.evaluation_context(rare if assignment == "rare_goods" else by_role[role], assignment, document)
            for assignment, role in assignments
        )
        if conn.execute("PRAGMA data_version").fetchone()[0] == version:
            snapshot = Snapshot(
                document,
                resolved,
                contexts,
                _fingerprint(document, contexts),
                tuple(dict.fromkeys(problems)),
                legacy_ships,
                automatic_roles,
                tuple(ship_labels),
            )
            return (snapshot if rare_goods_only else _include_fleet(snapshot, native, rules, legacy_methods)), native
        if attempt:
            raise RoleReadFailure("role_source_changed")
    raise RoleReadFailure("role_source_changed")
