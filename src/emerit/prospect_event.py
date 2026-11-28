# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Interpret the surface material readings of one prospecting event.

An event is an observation, not proof of a distinct asteroid or hotspot.
An omitted commodity does not establish zero. Core observations are owned
separately and are not inferred from surface readings.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

from emerit.catalog import commodity_symbol


@dataclass(frozen=True, slots=True)
class ProspectMaterial:
    """One named commodity; ``None`` means its event value is unknown.

    ``numeric_mentions`` counts non-boolean numeric entries, including invalid
    numeric values; it is not a count of events or valid measurements.
    """

    value: float | None
    numeric_mentions: int


@dataclass(frozen=True, slots=True)
class ProspectEvent:
    """Attributed named readings and whether some input was incomplete.

    A missing key does not mean the material was absent. ``unattributable``
    also covers named entries with missing or invalid numeric values.
    """

    materials: dict[str, ProspectMaterial]
    unattributable: bool


def interpret(event: object) -> ProspectEvent:
    """Read one raw event without changing it or combining separate events."""
    if not isinstance(event, Mapping):
        return ProspectEvent({}, True)
    materials = event.get("Materials")
    if not isinstance(materials, list):
        return ProspectEvent({}, True)

    counts: dict[str, int] = {}
    readings: dict[str, list[float]] = {}
    invalid: set[str] = set()
    unattributable = False
    for material in materials:
        if not isinstance(material, Mapping):
            unattributable = True
            continue
        name = material.get("Name")
        if not isinstance(name, str) or not (symbol := commodity_symbol(name)):
            unattributable = True
            continue

        value = material.get("Proportion")
        numeric = isinstance(value, int | float) and not isinstance(value, bool)
        counts[symbol] = counts.get(symbol, 0) + int(numeric)
        if not numeric or not 0 <= value <= 100 or not math.isfinite(value):
            invalid.add(symbol)
            unattributable = True
            continue
        readings.setdefault(symbol, []).append(float(value))

    result: dict[str, ProspectMaterial] = {}
    for symbol, count in counts.items():
        values = readings.get(symbol, [])
        value = values[0] if symbol not in invalid and values and all(item == values[0] for item in values) else None
        result[symbol] = ProspectMaterial(value, count)
    return ProspectEvent(result, unattributable)
