# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Pure, conservative weapon observations from one native Loadout event."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from decimal import Decimal, localcontext
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from emerit.rules import CombatRules


type Engineering = tuple[dict[str, Any] | None, Decimal | None, str]


def _number(value: Any, *, nonnegative: bool = False) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
        return None
    number = Decimal(str(value))
    if not number.is_finite() or (nonnegative and number < 0):
        return None
    try:
        converted = float(number)
        finite_float = math.isfinite(converted) and (number == 0 or converted != 0)
    except (OverflowError, ValueError):
        return None
    return number if finite_float else None


def _decimal_text(number: Decimal) -> str:
    # Avoid Decimal.normalize(), which rounds under the ambient decimal context.
    if number == 0:
        return "0"
    text = format(number, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _technical(value: Any) -> str | None:
    return value.casefold() if isinstance(value, str) and value and value == value.strip() else None


def _family(item: str, families: tuple[str, ...]) -> bool:
    return any(item == key.casefold() or item.startswith(key.casefold() + "_") for key in families)


def _classification(item: str | None, slot: str, rules: CombatRules) -> str:
    if item is None:
        return "unknown"
    weapon = _family(item, rules.weapon_families)
    nonweapon = _family(item, rules.nonweapon_families)
    if weapon and not nonweapon:
        return "weapon"
    if nonweapon and not weapon:
        return "nonweapon"
    if weapon or nonweapon or item.startswith("hpt_") or "hardpoint" in slot:
        return "unknown"
    return "nonweapon"


def _modifier_rows(rows: Any) -> tuple[list[dict[str, Any]], bool]:
    if not isinstance(rows, list):
        return [], False
    result: list[dict[str, Any]] = []
    labels: set[str] = set()
    valid = True
    for raw in rows:
        if not isinstance(raw, Mapping) or not isinstance(raw.get("Label"), str) or not raw["Label"]:
            valid = False
            continue
        label = raw["Label"]
        if label in labels:
            valid = False
        labels.add(label)
        row: dict[str, Any] = {"Label": label}
        for name in ("Value", "OriginalValue"):
            if name in raw:
                number = _number(raw[name])
                if number is None:
                    valid = False
                    row[name] = None
                else:
                    row[name] = _decimal_text(number)
        if "ValueStr" in raw:
            if not isinstance(raw["ValueStr"], str):
                valid = False
            else:
                row["ValueStr"] = raw["ValueStr"]
        if "LessIsGood" in raw:
            if not isinstance(raw["LessIsGood"], bool):
                valid = False
            else:
                row["LessIsGood"] = raw["LessIsGood"]
        result.append(row)
    return sorted(result, key=lambda row: json.dumps(row, sort_keys=True)), valid


def _engineering(raw: Any, present: bool) -> Engineering:
    if not present:
        return None, None, "missing_engineering"
    if not isinstance(raw, Mapping):
        return None, None, "invalid_engineering"
    definition: dict[str, Any] = {}
    valid = True
    for name in ("BlueprintName", "ExperimentalEffect"):
        if name in raw:
            value = _technical(raw[name])
            if value is None:
                valid = False
            else:
                definition[name] = value
    for name in ("BlueprintID", "Level", "Quality"):
        if name in raw:
            value = _number(raw[name], nonnegative=True)
            if value is None:
                valid = False
            else:
                definition[name] = _decimal_text(value)
    arrays = [_modifier_rows(raw[key]) for key in ("Modifiers", "Modifications") if key in raw]
    if any(not ok for _, ok in arrays):
        valid = False
    if len(arrays) == 2 and arrays[0][0] != arrays[1][0]:
        valid = False
    rows = arrays[0][0] if arrays else []
    definition["modifiers"] = rows
    if not valid:
        return definition, None, "ambiguous_engineering"
    candidates = [row for row in rows if row["Label"] == "DamagePerSecond"]
    if not candidates or "Value" not in candidates[0]:
        return definition, None, "missing_dps"
    value = candidates[0]["Value"]
    dps = Decimal(value) if isinstance(value, str) else None
    if dps is None or dps < 0:
        return definition, None, "invalid_dps"
    return definition, dps, "known"


def _operational(module: Mapping[str, Any]) -> dict[str, Any]:
    """Keep instantaneous state separate from the equipment definition."""
    values: dict[str, Any] = {}
    for key in ("AmmoInClip", "AmmoInHopper", "Health", "Priority"):
        if key in module:
            value = _number(module[key], nonnegative=True)
            values[key] = float(value) if value is not None else None
    if "On" in module:
        values["On"] = module["On"] if isinstance(module["On"], bool) else None
    return values


class LoadoutDefinitions:
    """Reuse equipment definitions within one pass over normalized journal events."""

    def __init__(self, rules: CombatRules) -> None:
        self.rules = rules
        self._classes: dict[tuple[str | None, bool], str] = {}
        self._engineering: dict[str, Engineering] = {}
        self._bytes = 0

    def classify(self, item: str | None, slot: str) -> str:
        key = item, "hardpoint" in slot
        if key in self._classes:
            return self._classes[key]
        kind = _classification(item, slot, self.rules)
        if len(self._classes) < 1024 and (item is None or len(item) <= 256):
            self._classes[key] = kind
        return kind

    def engineering(self, module: Mapping[str, Any], *, weapon: bool) -> Engineering:
        raw = module.get("Engineering")
        if not isinstance(raw, dict):
            return _engineering(raw, "Engineering" in module)
        # The caller supplies normalized JSON. Preserve every input, including
        # unusual or conflicting modifiers, in the key for this observation.
        try:
            key = json.dumps(raw, separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError, RecursionError):
            return _engineering(raw, True)
        cached = self._engineering.get(key)
        if cached is None:
            cached = _engineering(raw, True)
            if len(key) > 16 * 1024 or len(self._engineering) >= 512:
                return cached
            charge = len(key) + len(json.dumps(cached[0], separators=(",", ":")))
            if self._bytes + charge > 1024 * 1024:
                return cached
            self._engineering[key] = cached
            self._bytes += charge
        definition, dps, status = cached
        # Only weapon definitions leave the signature builder in a mutable profile.
        if weapon and definition is not None:
            # All other normalized fields, including values in each modifier, are scalars.
            definition = {**definition, "modifiers": [row.copy() for row in definition["modifiers"]]}
        return definition, dps, status


def _sum(values: list[Decimal]) -> Decimal:
    if not values:
        return Decimal(0)
    # Exact decimal addition even if a caller has lowered its decimal precision.
    lowest = min(value.as_tuple().exponent for value in values)
    highest = max(value.adjusted() for value in values)
    with localcontext() as context:
        context.prec = max(28, highest - lowest + len(str(len(values))) + 2)
        return sum(values, Decimal(0))


def profile_from_loadout(
    payload: Mapping[str, Any],
    combat_rules: CombatRules,
    *,
    source_event_id: int | None = None,
    at: str | None = None,
    definitions: LoadoutDefinitions | None = None,
) -> dict[str, Any]:
    """Observe explicit nominal DPS without deriving sustained or applied damage.

    Each unique weapon slot contributes at most once. Native DamagePerSecond
    Value is already final: pellets, rate of fire and effects are not applied
    again. Missing values and conflicting schemas remain unknown. The caller
    selects the current ship; this function never searches another Loadout.
    """
    if not isinstance(payload, Mapping):
        payload = {}
    ship = _technical(payload.get("Ship"))
    ship_id = payload.get("ShipID")
    if not isinstance(ship_id, int) or isinstance(ship_id, bool) or ship_id < 0:
        ship_id = None
    if not isinstance(source_event_id, int) or isinstance(source_event_id, bool) or source_event_id < 0:
        source_event_id = None
    timestamp = payload.get("timestamp")
    profile: dict[str, Any] = {
        "ship": ship,
        "ship_id": ship_id,
        "at": at if isinstance(at, str) else timestamp if isinstance(timestamp, str) else None,
        "source_event_id": source_event_id,
        "known_nominal_dps": None,
        "total_nominal_dps": None,
        "known_weapon_count": 0,
        "weapon_count": 0,
        "unknown_weapon_slots": [],
        "unknown_module_slots": [],
        "unclassified_modules": [],
        "coverage_complete": False,
        "weapons": [],
        "signature": None,
        "sustained_dps": None,
        "applied_dps": None,
    }
    modules = payload.get("Modules")
    if not isinstance(modules, list) or payload.get("event", "Loadout") != "Loadout":
        return profile
    if definitions is not None and definitions.rules is not combat_rules:
        definitions = None
    groups: dict[str, list[Mapping[str, Any]]] = {}
    complete = True
    for index, module in enumerate(modules):
        if not isinstance(module, Mapping):
            profile["unknown_module_slots"].append(f"@{index}")
            profile["unclassified_modules"].append({"slot": None, "item": None, "status": "invalid_module"})
            complete = False
            continue
        slot = _technical(module.get("Slot"))
        if slot is None:
            profile["unknown_module_slots"].append(f"@{index}")
            profile["unclassified_modules"].append(
                {"slot": None, "item": _technical(module.get("Item")), "status": "missing_slot"}
            )
            complete = False
            continue
        groups.setdefault(slot, []).append(module)
    signature_parts: list[dict[str, Any]] = []
    signature_complete = complete and ship is not None
    dps_values: list[Decimal] = []
    for slot, entries in sorted(groups.items()):
        if definitions is not None:
            classifications = [definitions.classify(_technical(entry.get("Item")), slot) for entry in entries]
        else:
            classifications = [_classification(_technical(entry.get("Item")), slot, combat_rules) for entry in entries]
        if len(entries) != 1:
            complete = signature_complete = False
            profile["unknown_module_slots"].append(slot)
            profile["unclassified_modules"].append(
                {
                    "slot": slot,
                    "items": [_technical(entry.get("Item")) for entry in entries],
                    "status": "duplicate_slot",
                }
            )
            if "weapon" in classifications:
                profile["weapon_count"] += 1
                profile["unknown_weapon_slots"].append(slot)
                profile["weapons"].append(
                    {
                        "slot": slot,
                        "item": None,
                        "nominal_dps": None,
                        "status": "duplicate_slot",
                        "engineering": None,
                        "operational": {},
                    }
                )
            continue
        module = entries[0]
        item = _technical(module.get("Item"))
        kind = classifications[0]
        if definitions is not None:
            engineering, dps, status = definitions.engineering(module, weapon=kind == "weapon")
        else:
            engineering, dps, status = _engineering(module.get("Engineering"), "Engineering" in module)
        if status in {"invalid_engineering", "ambiguous_engineering", "invalid_dps"}:
            signature_complete = False
        signature_parts.append({"slot": slot, "item": item, "engineering": engineering})
        if kind == "unknown":
            profile["unknown_module_slots"].append(slot)
            profile["unclassified_modules"].append({"slot": slot, "item": item, "status": "unknown_family"})
            complete = signature_complete = False
            continue
        if kind != "weapon":
            continue
        if status == "missing_engineering" or not module.get("Engineering"):
            signature_complete = False
        profile["weapon_count"] += 1
        profile["weapons"].append(
            {
                "slot": slot,
                "item": item,
                "nominal_dps": float(dps) if dps is not None else None,
                "status": status,
                "engineering": engineering,
                "operational": _operational(module),
            }
        )
        if dps is None:
            profile["unknown_weapon_slots"].append(slot)
            complete = False
        else:
            profile["known_weapon_count"] += 1
            dps_values.append(dps)
    total = _sum(dps_values)
    if not math.isfinite(float(total)) or (not dps_values and not complete):
        complete = False
        profile["known_nominal_dps"] = None
    else:
        profile["known_nominal_dps"] = float(total)
        if complete:
            profile["total_nominal_dps"] = float(total)
    profile["coverage_complete"] = complete
    if signature_complete:
        encoded = json.dumps(
            {"ship": ship, "modules": signature_parts}, ensure_ascii=True, sort_keys=True, separators=(",", ":")
        )
        profile["signature"] = hashlib.sha256(encoded.encode("ascii")).hexdigest()
    return profile
