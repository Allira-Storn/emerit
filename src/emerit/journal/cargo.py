# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Lecture de `Cargo.json`, l'inventaire de soute que le jeu réécrit à chaque changement (lecture seule).

Le journal n'écrit l'inventaire complet qu'au démarrage ; ensuite l'événement `Cargo` ne porte qu'un total et
le détail vit dans `Cargo.json`, à côté des journaux. Comme eux, ce fichier n'est jamais modifié.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from emerit.catalog import commodity_symbol
from emerit.powerplay import parse_timestamp

LIMPETS = "drones"


@dataclass(frozen=True, slots=True)
class CargoSnapshot:
    """A complete, dated ship inventory; its total also includes limpets and stolen cargo."""

    at: datetime
    hold: dict[str, int]
    count: int | None


def construction_delivery(data: dict[str, Any]) -> dict[str, int]:
    """Decode a depot hand-in as one ship movement. Ignore incomplete receipts."""
    received = data.get("Contributions")
    amounts: dict[str, int] = {}
    if isinstance(received, list):
        for item in received:
            if not isinstance(item, dict):
                return {}
            name, count = item.get("Name"), item.get("Amount")
            if not isinstance(name, str) or not (key := commodity_symbol(name)) or type(count) is not int or count <= 0:
                return {}
            amounts[key] = amounts.get(key, 0) + count
    return amounts


def parse_cargo_snapshot(data: Any) -> CargoSnapshot | None:
    """Require an actual ship inventory, or an explicit empty ship total, and a valid date."""
    if not isinstance(data, dict) or data.get("Vessel") not in (None, "Ship"):
        return None
    count = data.get("Count")
    count = count if isinstance(count, int) and not isinstance(count, bool) and count >= 0 else None
    if not isinstance(data.get("Inventory"), list) and count != 0:
        return None
    stamp = data.get("timestamp")
    if not isinstance(stamp, str):
        return None
    try:
        at = parse_timestamp(stamp)
    except ValueError:
        return None
    hold = {} if count == 0 and not isinstance(data.get("Inventory"), list) else parse_cargo(data)
    if hold is not None and count is not None and sum(hold.values()) > count:
        return None
    return CargoSnapshot(at, hold, count) if hold is not None else None


def parse_cargo(data: Any) -> dict[str, int] | None:
    """Soute du vaisseau : symbole de marchandise -> tonnes, limpets et marchandises volées exclus."""
    if not isinstance(data, dict) or data.get("Vessel") not in (None, "Ship"):
        return None
    inventory = data.get("Inventory") or []
    if not isinstance(inventory, list):
        return None
    hold: dict[str, int] = {}
    for item in inventory:
        if not isinstance(item, dict):
            continue
        name = commodity_symbol(str(item.get("Name") or ""))
        count = item.get("Count")
        if not name or name == LIMPETS or not isinstance(count, int) or isinstance(count, bool) or count <= 0:
            continue
        if item.get("Stolen"):
            continue
        hold[name] = hold.get(name, 0) + count
    return hold


def _read_data(path: Path) -> Any:
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except ValueError:
        return None


def read_cargo(path: Path) -> dict[str, int] | None:
    """Lit `Cargo.json` ; None si le fichier manque ou est en cours d'écriture."""
    return parse_cargo(_read_data(path))


def read_cargo_snapshot(path: Path) -> CargoSnapshot | None:
    """Read the dated ship snapshot without confusing an SRV inventory with its parent ship."""
    return parse_cargo_snapshot(_read_data(path))
