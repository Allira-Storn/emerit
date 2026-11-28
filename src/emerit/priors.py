# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Measured mining priors: how often a commodity shows up in prospected asteroids, per ring class, with and without
a hotspot of that commodity on the ring; and on which ring classes hotspots of each commodity are observed.

Everything is read from a local database: `journal_events` (`ProspectedAsteroid`, kept by the collector),
`mining_sessions` (which ring each asteroid was prospected on), `body_rings` (ring classes) and `ring_signals`
(hotspots seen by DSS scans, from the player's journals and from EDDN). Nothing is written. The result is rendered
as `data/measured_priors.toml`, shipped with Emerit so that every player starts with measured priors instead of a
speculative abundances. A reading can revisit the same asteroid. Hotspot context describes the ring,
not the exact position of the prospector within a hotspot.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections import defaultdict
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from emerit import prospect_event, ring_hotspots
from emerit.rules import RING_CLASSES, normalize_ring_class

MIN_REPORTED = 30  # a (commodity, class) pair is written only when this many asteroids back it


@dataclass(slots=True)
class Tally:
    n: int = 0
    hits: int = 0
    proportion: float = 0.0  # sum of the proportions where present, in percent

    @property
    def rate(self) -> float:
        return self.hits / self.n if self.n else 0.0

    def interval(self) -> tuple[float, float]:
        """Wilson 95 % interval of the rate."""
        if not self.n:
            return (0.0, 1.0)
        z = 1.96
        p = self.rate
        denominator = 1 + z * z / self.n
        centre = (p + z * z / (2 * self.n)) / denominator
        half = z * math.sqrt(p * (1 - p) / self.n + z * z / (4 * self.n * self.n)) / denominator
        return (max(0.0, centre - half), min(1.0, centre + half))


@dataclass(slots=True)
class Measurement:
    asteroids: int = 0  # prospected asteroids attached to a ring of known class
    sessions: int = 0
    rings_with_hotspots: int = 0  # rings whose hotspots and class are both known
    plain: dict[str, dict[str, Tally]] = field(default_factory=lambda: defaultdict(dict))  # no hotspot of it
    spot: dict[str, dict[str, Tally]] = field(default_factory=lambda: defaultdict(dict))  # hotspot of it on the ring
    hotspots: dict[str, dict[str, int]] = field(default_factory=lambda: defaultdict(dict))  # rings per class


def _ring_entries(text: str) -> list[dict[str, Any]]:
    try:
        data = json.loads(text)
    except ValueError:
        return []
    if isinstance(data, dict):
        data = data.get("rings") or list(data.values())
    return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []


def ring_classes(conn: sqlite3.Connection) -> dict[tuple[int, str], str]:
    """(system address, ring name in lower case) -> ring class, from every body with rings."""
    out: dict[tuple[int, str], str] = {}
    for address, rings in conn.execute("SELECT system_address, rings FROM body_rings"):
        for entry in _ring_entries(rings):
            name = entry.get("name")
            klass = normalize_ring_class(entry.get("class"))
            if isinstance(name, str) and klass:
                out[(int(address), name.strip().lower())] = klass
    return out


def _documented_hotspots(conn: sqlite3.Connection) -> dict[tuple[int, str], dict[str, int]]:
    """Positive, unambiguous ring surveys; body-level signals cannot locate a hotspot."""
    found = {}
    for (address,) in conn.execute("SELECT DISTINCT system_address FROM ring_signals"):
        _, records = ring_hotspots.read(conn, address, None)
        for record in records.values():
            if record["scope"] == "ring" and record["coverage"] != "conflicting" and record["signals"]:
                found[(address, record["ring"].strip().lower())] = record["signals"]
    return found


def measure(conn: sqlite3.Connection, table_frequency: Mapping[str, Collection[str]] | None = None) -> Measurement:
    """Measure the priors from a database opened read-only. The supplied eligible laser classes widen the
    set of commodities counted against every asteroid of a class, so a commodity never seen still gets a rate of 0."""
    classes = ring_classes(conn)
    by_name = _documented_hotspots(conn)
    result = Measurement()
    for (address, name), types in by_name.items():
        klass = classes.get((address, name))
        if klass is None:
            continue
        result.rings_with_hotspots += 1
        for commodity in types:
            result.hotspots[commodity][klass] = result.hotspots[commodity].get(klass, 0) + 1
    sessions = conn.execute(
        "SELECT system_address, body_id, body_name, started_at, ended_at FROM mining_sessions"
        " WHERE prospected > 0 AND body_name IS NOT NULL ORDER BY started_at"
    ).fetchall()
    result.sessions = len(sessions)
    asteroids: list[tuple[str, dict[str, int], dict[str, float]]] = []
    for stamp, address, payload in conn.execute(
        "SELECT timestamp, system_address, payload FROM journal_events WHERE event = 'ProspectedAsteroid'"
        " ORDER BY timestamp"
    ):
        matching = {str(s[2]).strip().lower() for s in sessions if s[0] == address and s[3] <= stamp <= (s[4] or "9")}
        if len(matching) != 1:
            continue
        key = matching.pop()
        klass = classes.get((address, key))
        if klass is None:
            continue
        try:
            ev = json.loads(payload)
        except ValueError:
            continue
        hotspots = by_name.get((address, key), {})
        reading = prospect_event.interpret(ev)
        if reading.unattributable or any(material.value is None for material in reading.materials.values()):
            continue
        present = {symbol: item.value for symbol, item in reading.materials.items() if item.value and item.value > 0}
        asteroids.append((klass, hotspots, present))
    result.asteroids = len(asteroids)
    universe = {c for _k, _h, present in asteroids for c in present}
    universe.update(table_frequency or {})
    seen_in_class: dict[str, set[str]] = defaultdict(set)
    for klass, _hotspots, present in asteroids:
        seen_in_class[klass].update(present)
    for klass, hotspots, present in asteroids:
        for commodity in universe:
            expected = commodity in seen_in_class[klass] or klass in (table_frequency or {}).get(commodity, {})
            if not expected:
                continue  # neither seen in this class nor expected there: not a measurement of anything
            table = result.spot if commodity in hotspots else result.plain
            tally = table[commodity].get(klass)
            if tally is None:
                tally = table[commodity][klass] = Tally()
            tally.n += 1
            if commodity in present:
                tally.hits += 1
                tally.proportion += present[commodity]
    return result


def _fmt(value: float) -> str:
    return f"{value:.3f}".rstrip("0").rstrip(".") if value else "0"


def render_toml(result: Measurement, measured_at: datetime | None = None, min_reported: int = MIN_REPORTED) -> str:
    """The `measured_priors.toml` text: only pairs backed by at least `min_reported` asteroids are written."""
    moment = (measured_at or datetime.now(UTC)).astimezone(UTC)
    lines = [
        "# Generated by tools/measure_priors.py: do not edit by hand, run the tool again.",
        "# Share of prospect readings reporting the commodity in Materials. Readings may revisit an asteroid.",
        "# Rings with a documented hotspot for this mineral are counted separately from other rings.",
        "# Each row gives readings, hits, rate, a nominal Wilson interval and mean content when present. "
        "Hotspots: rings",
        "# with a hotspot of each commodity, per ring class, from DSS scans (journals and EDDN).",
        "# GameRules.frequency_of prefers a measured rate backed by at least [verification] prior_min_asteroids.",
        f'measured = "{moment:%Y-%m-%d}"',
        f"asteroids = {result.asteroids}",
        f"sessions = {result.sessions}",
        f"rings_with_hotspots = {result.rings_with_hotspots}",
        "",
    ]
    for section, table in (("frequency", result.plain), ("hotspot_frequency", result.spot)):
        for commodity in sorted(table):
            entries = {k: t for k, t in table[commodity].items() if t.n >= min_reported and k in RING_CLASSES}
            if not entries:
                continue
            lines.append(f"[{section}.{commodity}]")
            for klass in sorted(entries):
                tally = entries[klass]
                low, high = tally.interval()
                mean = tally.proportion / tally.hits if tally.hits else 0.0
                lines.append(
                    f"{klass} = {{ n = {tally.n}, hits = {tally.hits}, rate = {_fmt(tally.rate)},"
                    f" low = {_fmt(low)}, high = {_fmt(high)}, proportion = {mean:.1f} }}"
                )
            lines.append("")
    lines.append("[hotspots]")
    for commodity in sorted(result.hotspots):
        counts = {k: v for k, v in sorted(result.hotspots[commodity].items()) if k in RING_CLASSES}
        if counts:
            lines.append(f"{commodity} = {{ " + ", ".join(f"{k} = {v}" for k, v in counts.items()) + " }")
    lines.append("")
    return "\n".join(lines)
