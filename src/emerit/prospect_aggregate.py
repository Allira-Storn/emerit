# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Exact, coverage-aware aggregates of independently interpreted events.

The caller owns the encoded-size policy and must also bound any SQLite read
before transferring the encoded document into Python. A refused document or an
uncovered result is unknown, not a zero measurement.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from fractions import Fraction

from emerit.catalog import commodity_symbol
from emerit.prospect_event import ProspectEvent, ProspectMaterial

MAX_EVENTS = (1 << 63) - 1  # SQLite signed integer representation, not a game limit.
_UNIT_BITS = 1074
_SCALE = 1 << _UNIT_BITS
_MAX_JSON_INTEGER_DIGITS = len(str(100 * MAX_EVENTS))
_SCHEMA = 1


def _count(value: object, maximum: int = MAX_EVENTS) -> bool:
    return type(value) is int and 0 <= value <= maximum


def _number(value: object, maximum: int | float) -> bool:
    return type(value) in (int, float) and 0 <= value <= maximum and math.isfinite(value)


def _units(value: float) -> int:
    numerator, denominator = value.as_integer_ratio()
    return numerator << (_UNIT_BITS - (denominator.bit_length() - 1))


def _rounded(units: int) -> float:
    return float(Fraction(units, _SCALE))


@dataclass(frozen=True, slots=True)
class MaterialAggregate:
    known_events: int = 0
    positive_events: int = 0
    unknown_named_events: int = 0
    known_sum_units: int = 0
    known_max: float | None = None


class ProspectAggregate:
    """One event per add; merge preserves exact binary64 sums across sessions."""

    def __init__(self) -> None:
        self.events = 0
        self.unattributable_events = 0
        self.materials: dict[str, MaterialAggregate] = {}

    def add(self, event: ProspectEvent) -> None:
        """Admit one interpreted event without retaining its individual values."""
        if not isinstance(event, ProspectEvent) or type(event.unattributable) is not bool:
            raise ValueError("Invalid prospect event")
        if self.events >= MAX_EVENTS:
            raise ValueError("Prospect event count exceeds storage limit")
        entries = dict(self.materials)
        for name, material in event.materials.items():
            if (
                not isinstance(name, str)
                or not name
                or commodity_symbol(name) != name
                or not isinstance(material, ProspectMaterial)
                or not _count(material.numeric_mentions)
            ):
                raise ValueError("Invalid prospect material")
            old = entries.get(name, MaterialAggregate())
            value = material.value
            if value is None:
                entries[name] = MaterialAggregate(
                    old.known_events,
                    old.positive_events,
                    old.unknown_named_events + 1,
                    old.known_sum_units,
                    old.known_max,
                )
                continue
            if not _number(value, 100) or material.numeric_mentions == 0:
                raise ValueError("Invalid prospect reading")
            reading = float(value)
            entries[name] = MaterialAggregate(
                old.known_events + 1,
                old.positive_events + int(reading > 0),
                old.unknown_named_events,
                old.known_sum_units + _units(reading),
                reading if old.known_max is None else max(old.known_max, reading),
            )
        self.events += 1
        self.unattributable_events += int(event.unattributable)
        self.materials = entries

    def merge(self, other: ProspectAggregate) -> None:
        """Merge exact subtotals; coverage remains conservative."""
        if not isinstance(other, ProspectAggregate) or not _valid(other):
            raise ValueError("Invalid prospect aggregate")
        if not _valid(self) or self.events + other.events > MAX_EVENTS:
            raise ValueError("Prospect event count exceeds storage limit")
        entries = dict(self.materials)
        for name, item in other.materials.items():
            old = entries.get(name, MaterialAggregate())
            maximum = item.known_max if old.known_max is None else old.known_max
            if item.known_max is not None and maximum is not None:
                maximum = max(maximum, item.known_max)
            entries[name] = MaterialAggregate(
                old.known_events + item.known_events,
                old.positive_events + item.positive_events,
                old.unknown_named_events + item.unknown_named_events,
                old.known_sum_units + item.known_sum_units,
                maximum,
            )
        self.events += other.events
        self.unattributable_events += other.unattributable_events
        self.materials = entries

    def _covered(self, name: str) -> MaterialAggregate | None:
        item = self.materials.get(name)
        if (
            self.events == 0
            or self.unattributable_events != 0
            or item is None
            or item.known_events != self.events
            or item.unknown_named_events != 0
        ):
            return None
        return item

    def presence(self, name: str) -> float | None:
        item = self._covered(name)
        return None if item is None else item.positive_events / self.events

    def mass_fraction(self, name: str) -> float | None:
        item = self._covered(name)
        if item is None:
            return None
        result = float(Fraction(item.known_sum_units, _SCALE * 100 * self.events))
        return None if item.known_sum_units and result == 0.0 else result

    def to_json(self, *, max_bytes: int) -> str | None:
        """Return a bounded versioned document, or None if it is too large."""
        if not _count(max_bytes) or max_bytes == 0:
            raise ValueError("A positive byte limit is required")
        if not _valid(self):
            raise ValueError("Invalid prospect aggregate")
        values = {
            name: {
                "known_events": item.known_events,
                "positive_events": item.positive_events,
                "unknown_named_events": item.unknown_named_events,
                "known_sum_units": str(item.known_sum_units),
                "known_sum": _rounded(item.known_sum_units),
                "known_max": item.known_max,
            }
            for name, item in self.materials.items()
        }
        result = json.dumps(
            {
                "schema": _SCHEMA,
                "events": self.events,
                "unattributable_events": self.unattributable_events,
                "materials": values,
            },
            ensure_ascii=True,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        return result if len(result.encode("utf-8")) <= max_bytes else None


def _valid(aggregate: ProspectAggregate) -> bool:
    if not _count(aggregate.events) or not _count(aggregate.unattributable_events, aggregate.events):
        return False
    if not isinstance(aggregate.materials, dict):
        return False
    for name, item in aggregate.materials.items():
        if (
            not isinstance(name, str)
            or not name
            or commodity_symbol(name) != name
            or not isinstance(item, MaterialAggregate)
            or not _count(item.known_events, aggregate.events)
            or not _count(item.positive_events, item.known_events)
            or not _count(item.unknown_named_events, aggregate.events - item.known_events)
            or item.known_events + item.unknown_named_events == 0
            or type(item.known_sum_units) is not int
            or item.known_sum_units < 0
        ):
            return False
        if item.known_events == 0:
            if item.known_max is not None or item.known_sum_units != 0:
                return False
            continue
        if not _number(item.known_max, 100):
            return False
        maximum = _units(float(item.known_max))
        if item.positive_events == 0:
            if item.known_sum_units != 0 or maximum != 0:
                return False
        elif not (
            maximum > 0
            and maximum + item.positive_events - 1 <= item.known_sum_units <= item.positive_events * maximum
            and item.known_sum_units <= 100 * item.positive_events * _SCALE
        ):
            return False
    return True


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _json_int(value: str) -> int:
    if len(value.lstrip("-")) > _MAX_JSON_INTEGER_DIGITS:
        raise ValueError("JSON integer exceeds storage bound")
    return int(value)


def from_json(payload: object, *, expected_events: int, max_bytes: int) -> ProspectAggregate | None:
    """Admit a bounded document, or return None for legacy/invalid evidence."""
    if not _count(expected_events) or not _count(max_bytes) or max_bytes == 0:
        raise ValueError("Invalid expected event count or byte limit")
    try:
        if isinstance(payload, bytes):
            if len(payload) > max_bytes:
                return None
            text = payload.decode("utf-8")
        elif isinstance(payload, str):
            if len(payload) > max_bytes or len(payload.encode("utf-8")) > max_bytes:
                return None
            text = payload
        else:
            return None
        doc = json.loads(text, object_pairs_hook=_unique_pairs, parse_int=_json_int)
        if (
            not isinstance(doc, dict)
            or type(doc.get("schema")) is not int
            or doc["schema"] != _SCHEMA
            or not _count(doc.get("events"))
            or doc["events"] != expected_events
            or not _count(doc.get("unattributable_events"), expected_events)
            or not isinstance(doc.get("materials"), dict)
        ):
            return None
        aggregate = ProspectAggregate()
        aggregate.events = expected_events
        aggregate.unattributable_events = doc["unattributable_events"]
        for name, item in doc["materials"].items():
            if not isinstance(item, dict):
                return None
            known = item.get("known_events")
            positive = item.get("positive_events")
            unknown = item.get("unknown_named_events")
            encoded = item.get("known_sum_units")
            if (
                not _count(known, expected_events)
                or not _count(positive, known)
                or not _count(unknown, expected_events - known)
                or not isinstance(encoded, str)
                or not encoded
                or not encoded.isascii()
                or not encoded.isdecimal()
                or (len(encoded) > 1 and encoded[0] == "0")
            ):
                return None
            bound = 100 * positive * _SCALE
            if len(encoded) > len(str(bound)):
                return None
            units = int(encoded)
            if units > bound or not _number(item.get("known_sum"), 100 * positive):
                return None
            if item["known_sum"] != _rounded(units):
                return None
            aggregate.materials[name] = MaterialAggregate(known, positive, unknown, units, item.get("known_max"))
        return aggregate if _valid(aggregate) else None
    except (ValueError, TypeError, OverflowError, UnicodeError, RecursionError):
        return None
