# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Bounded local mining possibilities for existing market rows, without ranking."""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from collections.abc import Mapping, Sequence
from typing import Any

from emerit.candidates import is_belt, ring_key
from emerit.catalog import MINEABLE_COMMODITIES
from emerit.rules import ASTEROID_METHODS, GameRules, normalize_body_class, normalize_ring_class

MAX_ROWS = 100_000
MAX_BYTES = 32 * 1024 * 1024
TABLE_COLUMNS = {
    "body_rings": "system_address, body_id, body_name, rings, observed_at, source",
    "ring_signals": "system_address, body_id, body_name, signals, observed_at, source",
    "bodies": "system_address, body_id, body_name, body_class, planet_class, landable, observed_at, source",
    "ground_spots": "id, system_address, body_name, deposits, state, updated_at, source",
    "ground_deposits": "id, system_address, body_name, commodity, state, updated_at, source, capture_separate",
    "mining_sessions": "session_id, system_address, body_name, refined, vehicle, started_at, ended_at",
}


def _encoded(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("utf-8")


def _fingerprint(value: Any) -> str:
    return hashlib.sha256(_encoded(value)).hexdigest()


def _rules_revision(rules: GameRules) -> str:
    return _fingerprint({"asteroid": rules.asteroid, "planetary": rules.planetary})


def _unavailable(address: int, rules: GameRules, status: str, reason: str) -> dict[str, Any]:
    return {
        "address": address,
        "status": status,
        "possible": frozenset(),
        "unknown": MINEABLE_COMMODITIES,
        "not_matched": frozenset(),
        "known_sites": 0,
        "unknown_sites": 0,
        "facts_revision": None,
        "rules_revision": _rules_revision(rules),
        "reasons": (reason,),
        "evidence": {},
    }


def _json(value: Any, default: Any) -> Any:
    try:
        return json.loads(value) if isinstance(value, str) else default
    except (TypeError, ValueError):
        return default


def _positive(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def read(conn: sqlite3.Connection, address: int, rules: GameRules, *, system_name: str | None = None) -> dict[str, Any]:
    """Read one target once; the caller owns the enclosing read-only snapshot."""
    if type(address) is not int or address <= 0:
        raise ValueError("Invalid local-mining address")
    if not system_name:
        row = conn.execute("SELECT name FROM systems WHERE system_address = ?", (address,)).fetchone()
        system_name = str(row[0] or "") if row else ""
    facts: dict[str, list[dict[str, Any]]] = {}
    count = size = 0
    for table, columns in TABLE_COLUMNS.items():
        rows = []
        for raw in conn.execute(
            f"SELECT {columns} FROM {table} WHERE system_address = ? LIMIT ?",
            (address, MAX_ROWS - count + 1),
        ):
            row = dict(raw)
            count += 1
            size += len(_encoded(row))
            if count > MAX_ROWS or size > MAX_BYTES:
                return _unavailable(address, rules, "failed", "budget_exceeded")
            rows.append(row)
        facts[table] = rows
    return classify(address, system_name or "", facts, rules)


def _site(kind: str, name: str, cls: str | None, landable: bool | None, row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "kind": kind,
        "site": name,
        "class": cls,
        "landable": landable,
        "source": row.get("source"),
        "observed_at": row.get("observed_at") or row.get("updated_at") or row.get("ended_at"),
        "observed": {},
    }


def classify(
    address: int,
    system_name: str,
    facts: Mapping[str, Sequence[Mapping[str, Any]]],
    rules: GameRules,
) -> dict[str, Any]:
    """Partition canonical ores using all mining methods and only this target's facts."""
    if type(address) is not int or address <= 0 or set(facts) != set(TABLE_COLUMNS):
        raise ValueError("Invalid local-mining facts")
    canonical = {}
    for table in TABLE_COLUMNS:
        rows = [dict(row) for row in facts[table]]
        if any(type(row.get("system_address")) is not int or row["system_address"] != address for row in rows):
            raise ValueError("Foreign local-mining facts")
        canonical[table] = sorted(rows, key=_encoded)
    revision = _fingerprint({"address": address, "system_name": system_name, "facts": canonical})
    rings: dict[str, dict[str, Any]] = {}
    bodies: dict[str, dict[str, Any]] = {}
    for row in canonical["body_rings"]:
        values = _json(row.get("rings"), [])
        for ring in values if isinstance(values, list) else ():
            if not isinstance(ring, dict) or is_belt(ring.get("name")):
                continue
            key = ring_key(ring.get("name"), system_name)
            if key:
                rings[key] = _site(
                    "ring", key, normalize_ring_class(ring.get("class") or ring.get("ring_class")), None, row
                )
    for row in canonical["ring_signals"]:
        name = row.get("body_name")
        key = ring_key(name, system_name)
        if not key or is_belt(name):
            continue
        # A parent-body aggregate is not an observation of each of its rings.
        if key not in rings and (not isinstance(name, str) or "ring" not in name.casefold().split()):
            continue
        signals = _json(row.get("signals"), {})
        if not isinstance(signals, dict):
            continue
        positive = {ore for ore, amount in signals.items() if ore in MINEABLE_COMMODITIES and _positive(amount)}
        if positive:
            site = rings.setdefault(key, _site("ring", key, None, None, row))
            for ore in positive:
                site["observed"][ore] = (row.get("source"), row.get("observed_at"))
    for row in canonical["bodies"]:
        name = row.get("body_name")
        if not isinstance(name, str) or not name.strip():
            continue
        raw_landable = row.get("landable")
        landable = bool(raw_landable) if type(raw_landable) in (bool, int) and raw_landable in (0, 1) else None
        bodies[name.strip().casefold()] = _site(
            "ground",
            name.strip(),
            normalize_body_class(row.get("planet_class") or row.get("body_class")),
            landable,
            row,
        )

    def ground_evidence(row: Mapping[str, Any], ores: Sequence[str]) -> None:
        name = row.get("body_name")
        if not isinstance(name, str) or not name.strip():
            return
        received = [ore for ore in ores if ore in MINEABLE_COMMODITIES]
        if not received:
            return
        site = bodies.setdefault(name.strip().casefold(), _site("ground", name.strip(), None, None, row))
        for ore in received:
            site["observed"][ore] = (row.get("source"), row.get("updated_at") or row.get("ended_at"))

    for row in canonical["ground_spots"]:
        deposits = _json(row.get("deposits"), [])
        ground_evidence(
            row,
            [
                item["commodity"]
                for item in deposits
                if isinstance(item, dict) and isinstance(item.get("commodity"), str)
            ]
            if isinstance(deposits, list)
            else (),
        )
    for row in canonical["ground_deposits"]:
        if isinstance(row.get("commodity"), str):
            ground_evidence(row, (row["commodity"],))
    for row in canonical["mining_sessions"]:
        mined = _json(row.get("refined"), {})
        ores = (
            [ore for ore, amount in mined.items() if ore in MINEABLE_COMMODITIES and _positive(amount)]
            if isinstance(mined, dict)
            else []
        )
        if row.get("vehicle"):
            ground_evidence({**row, "source": "journal"}, ores)
        else:
            name = row.get("body_name")
            key = ring_key(name, system_name)
            if not ores or not key or is_belt(name):
                continue
            # A localized ring session needs an actual ring identity, not merely a body name.
            if key not in rings and (not isinstance(name, str) or "ring" not in name.casefold().split()):
                continue
            site = rings.setdefault(key, _site("ring", key, None, None, row))
            for ore in ores:
                site["observed"][ore] = ("journal", row.get("ended_at") or row.get("started_at"))
    sites = sorted(
        [*rings.values(), *(body for body in bodies.values() if body["landable"] is not False)],
        key=lambda site: (site["kind"], site["site"]),
    )
    known = sum(site["class"] is not None or bool(site["observed"]) for site in sites)
    if not known:
        result = _unavailable(address, rules, "insufficient", "insufficient_site_data")
        result.update(facts_revision=revision, unknown_sites=len(sites))
        return result
    asteroid = rules.entries(ASTEROID_METHODS)
    possible, unknown, not_matched = set(), set(), set()
    evidence = {}
    available_kinds = {site["kind"] for site in sites}
    for ore in sorted(MINEABLE_COMMODITIES):
        witnesses = []
        relevant = set()
        if ore in asteroid:
            relevant.add("ring")
        if ore in rules.planetary:
            relevant.add("ground")
        uncertain = bool(relevant - available_kinds)
        for site in sites:
            observed = ore in site["observed"]
            if not observed and site["kind"] not in relevant:
                continue
            compatible = (
                (site["class"] in asteroid[ore][0] if site["class"] is not None and ore in asteroid else None)
                if site["kind"] == "ring"
                else rules.planetary_compatible(ore, site["class"])
            )
            if observed or compatible is True:
                source, at = site["observed"].get(ore, (site["source"], site["observed_at"]))
                methods = (
                    tuple(
                        method
                        for method in ASTEROID_METHODS
                        if method in rules.asteroid.get(ore, {}).get(site["class"], ())
                    )
                    if site["kind"] == "ring"
                    else ("planetary",)
                )
                witnesses.append(
                    {
                        "kind": site["kind"],
                        "site": site["site"],
                        "class": site["class"],
                        "methods": methods,
                        "presence": "observed" if observed else "possible",
                        "landable": site["landable"],
                        "source": source,
                        "observed_at": at,
                    }
                )
            elif compatible is None:
                uncertain = True
        if witnesses:
            possible.add(ore)
            evidence[ore] = min(
                witnesses, key=lambda item: (item["presence"] != "observed", item["kind"], item["site"])
            )
        elif uncertain or not relevant:
            unknown.add(ore)
        else:
            not_matched.add(ore)
    reasons = ["known_sites_only"]
    if len(sites) > known:
        reasons.append("unclassified_sites")
    if any(site["kind"] == "ground" and site["landable"] is None for site in sites):
        reasons.append("accessibility_unknown")
    return {
        "address": address,
        "status": "ready",
        "possible": frozenset(possible),
        "unknown": frozenset(unknown),
        "not_matched": frozenset(not_matched),
        "known_sites": known,
        "unknown_sites": len(sites) - known,
        "facts_revision": revision,
        "rules_revision": _rules_revision(rules),
        "reasons": tuple(reasons),
        "evidence": evidence,
    }
