# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Resolve an already admitted role for one Markets sheet, without I/O."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from emerit import ship_role_reader, ship_roles


@dataclass(frozen=True, slots=True)
class MarketRole:
    """A local role choice; unknown is distinct from unrestricted pad browsing."""

    role: str
    status: str
    fingerprint: str | None = None
    revision: tuple[Any, ...] | None = None
    mode: str | None = None
    pad: str | None = None
    pad_origin: str = "unknown"
    model: str | None = None
    ship_key: ship_roles.ShipKey | None = None
    ship_name: str | None = None
    ship_ident: str | None = None
    reference_at: str | None = None


def resolve(snapshot: ship_role_reader.Snapshot | None, role_key: str, revision: tuple[Any, ...] | None) -> MarketRole:
    """Use only received role evidence; do not infer a pad or a ship from a role."""
    if role_key not in ship_roles.ROLE_KEYS:
        raise ValueError("invalid_role")
    if snapshot is None:
        return MarketRole(role_key, "pending", revision=revision)
    if snapshot.document.status != "valid":
        return MarketRole(role_key, "unavailable", revision=revision)
    role = next((item for item in snapshot.roles if item.role == role_key), None)
    if role is None:
        return MarketRole(role_key, "unavailable", revision=revision)
    if role.mode in {"follow_latest", "pinned"} and (
        "configuration_unavailable" in role.reasons or role.ship_key is None or role.reference is None
    ):
        return MarketRole(role_key, "unavailable", role.fingerprint, revision, role.mode)
    evidence = role.field("pad")
    value = evidence.value if evidence.value in {"S", "M", "L"} else None
    model = role.field("model").value
    confirmed_ship = (
        role.mode in {"follow_latest", "pinned"} and role.ship_key is not None and role.reference is not None
    )
    labels = next((item for item in getattr(snapshot, "ship_labels", ()) if item[0] == role_key), None)
    return MarketRole(
        role_key,
        "known" if value is not None else "unknown",
        role.fingerprint,
        revision,
        role.mode,
        value,
        evidence.origin,
        model if confirmed_ship and isinstance(model, str) else None,
        role.ship_key if confirmed_ship else None,
        labels[1] if confirmed_ship and labels else None,
        labels[2] if confirmed_ship and labels else None,
        role.reference.timestamp if confirmed_ship else None,
    )
