# SPDX-License-Identifier: GPL-3.0-or-later
"""Identify ring surveys whose coverage can qualify a named mineral's absence."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from emerit.catalog import MINEABLE_COMMODITIES, commodity_symbol


def ring_key(name: str | None, system_name: str | None) -> str | None:
    if not isinstance(name, str) or not name.strip():
        return None
    text = name.strip().lower()
    if system_name and text.startswith(system_name.strip().lower() + " "):
        text = text[len(system_name.strip()) + 1 :]
    return " ".join(part for part in text.split() if part != "ring") or None


def is_ring(name: Any) -> bool:
    return isinstance(name, str) and name.strip().lower().endswith(" ring")


def exact_identity(address: Any, body_id: Any, ring: Any) -> bool:
    return type(address) is int and address > 0 and type(body_id) is int and body_id > 0 and is_ring(ring)


def native_signals(raw: Any) -> tuple[dict[str, int], bool]:
    """Preserve useful positives even when the native list is incomplete."""
    if not isinstance(raw, list):
        return {}, False
    found: dict[str, int] = {}
    complete = True
    for item in raw:
        if not isinstance(item, dict):
            complete = False
            continue
        kind, count = item.get("Type"), item.get("Count")
        if not isinstance(kind, str) or not kind.isascii() or not kind.isalnum():
            complete = False
            continue
        symbol = commodity_symbol(kind)
        if isinstance(count, float) and count.is_integer():
            complete = False
            count = int(count)
        if type(count) is not int or count <= 0:
            complete = False
            continue
        if symbol in found or symbol not in MINEABLE_COMMODITIES:
            complete = False
        found[symbol] = max(found.get(symbol, 0), count)
    return found, complete


def _stored_signals(raw: str) -> tuple[dict[str, int], bool]:
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}, False
    if not isinstance(value, dict):
        return {}, False
    valid = {key: count for key, count in value.items() if key and type(count) is int and count > 0}
    return valid, len(valid) == len(value)


def _witnesses(raw: str | None) -> dict[str, list[str]] | None:
    if raw is None:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if isinstance(value, dict) and all(
        isinstance(w, list) and len(w) == 2 and all(isinstance(s, str) for s in w) for w in value.values()
    ):
        return value
    return None


def read(conn: sqlite3.Connection, address: int, name: str | None) -> tuple[dict[str, int], dict[str, dict[str, Any]]]:
    merged: dict[str, int] = {}
    by_ring: dict[str, dict[str, Any]] = {}
    columns = "SELECT body_id,body_name,signals,observed_at,source,"
    selector = " FROM ring_signals WHERE system_address=? ORDER BY body_id"
    try:
        rows = conn.execute(columns + "coverage,later_positives" + selector, (address,))
    except sqlite3.OperationalError as exc:
        if str(exc) != "no such column: coverage":
            raise
        # A readonly inspection of an older database cannot run a migration.
        rows = conn.execute(columns + "NULL,NULL" + selector, (address,))
    for body_id, ring, raw, at, source, coverage, confirmation in rows:
        signals, valid = _stored_signals(raw)
        proofs = _witnesses(confirmation)
        for ore, count in signals.items():
            merged[ore] = max(count, merged.get(ore, 0))
        key = ring_key(ring, name)
        if not key:
            continue
        scope = "ring" if is_ring(ring) else "body"
        state = "complete" if valid and exact_identity(address, body_id, ring) and coverage == "complete" else "partial"
        if coverage == "conflicting" or proofs is None:
            state, signals = "conflicting", {}
        record = {
            "ring": ring,
            "signals": signals,
            "observed_at": at,
            "source": source,
            "coverage": state,
            "scope": scope,
        }
        if coverage == "local_scan":
            record["mapped"] = True
        if proofs and state == "partial":
            record["signal_witnesses"] = {
                ore: {"observed_at": stamp, "source": origin}
                for ore, (stamp, origin) in proofs.items()
                if ore in signals
            }
        if key in by_ring:
            # Different BodyIDs resolve to this name. Only common positives
            # survive the ambiguity; no absence can be certified.
            earlier = by_ring[key]
            previous = earlier["signals"]
            signals = {ore: min(count, previous[ore]) for ore, count in signals.items() if ore in previous}
            if scope != "ring" or earlier["scope"] != "ring":
                signals = {}
            if earlier["observed_at"] > at:
                record = earlier
            record.update(coverage="conflicting", signals=signals)
            record.pop("signal_witnesses", None)
        by_ring[key] = record
    return merged, by_ring


def store(conn, address, system, body_id, ring, signals, at, source, coverage):
    """Reconcile equal-date observations and prevent partial data erasing a complete survey."""
    owns_transaction = not conn.in_transaction
    if owns_transaction:
        conn.execute("BEGIN IMMEDIATE")
    try:
        _store(conn, address, system, body_id, ring, signals, at, source, coverage)
        if owns_transaction and (conn.autocommit is True or conn.isolation_level is None):
            conn.execute("COMMIT")
    except BaseException:
        if owns_transaction:
            conn.execute("ROLLBACK")
        raise


def _store(conn, address, system, body_id, ring, signals, at, source, coverage):
    former = conn.execute(
        "SELECT body_name,signals,observed_at,source,coverage,later_positives FROM ring_signals"
        " WHERE system_address=? AND body_id=?",
        (address, body_id),
    ).fetchone()
    later = {}
    if former is not None:
        old_ring, raw, old_at, old_source, old_coverage, confirmation = former
        witnesses = _witnesses(confirmation)
        if witnesses is None:
            old_coverage = "conflicting"
        later = witnesses or {}
        old, valid = _stored_signals(raw)
        old_full = valid and old_coverage == "complete"
        different_ring = bool(
            old_ring
            and ring
            and (ring_key(old_ring, system) != ring_key(ring, system) or is_ring(old_ring) != is_ring(ring))
        )
        old_partial = old_coverage in (None, "partial") and is_ring(ring)
        if at < old_at and old_coverage != "local_scan" and (not old_partial or different_ring):
            return
        if old_partial:
            # A partial source need not repeat every mineral observed earlier.
            # Keep the date of each positive so an intervening list can resolve it.
            for ore in old:
                later.setdefault(ore, [old_at, old_source])
        if coverage == "complete":
            # A compatible partial source can corroborate one mineral after this
            # native survey. An intervening list must respect that dated proof.
            contrary = [witness for ore, witness in later.items() if ore not in signals and witness[0] >= at]
            if contrary:
                coverage = "conflicting"
                at, source = max(contrary)
            later = {ore: witness for ore, witness in later.items() if witness[0] > at}
        if different_ring:
            coverage = "conflicting"
        elif old_coverage == "local_scan":
            pass  # The subsequent list can predate the independent mapping event.
        elif old_coverage == "conflicting" and (at == old_at or coverage != "complete"):
            coverage = "conflicting"
        elif old_full and coverage != "complete":
            if coverage != "conflicting" and not (signals.keys() - old.keys()):
                corroborated = {ore: [at, source] for ore in signals if ore not in later or later[ore][0] < at}
                if at > old_at and corroborated:
                    later.update(corroborated)
                    conn.execute(
                        "UPDATE ring_signals SET later_positives=? WHERE system_address=? AND body_id=?",
                        (json.dumps(later, sort_keys=True, separators=(",", ":")), address, body_id),
                    )
                return
            coverage = "conflicting"
        elif old_partial and coverage == "partial":
            if not signals and old:
                return
            for ore in signals:
                if ore not in later or later[ore][0] <= at:
                    later[ore] = [at, source]
            combined = {**old, **signals}
            for ore in old.keys() & signals.keys():
                if later[ore][0] > at:
                    combined[ore] = old[ore]
            signals = combined
            at, source = max([at, source], [old_at, old_source])
            later = {ore: proof for ore, proof in later.items() if proof != [at, source]}
        elif at == old_at and old_full and old != signals:
            coverage = "conflicting"
        if coverage == "conflicting":
            signals = {**old, **{ore: max(count, old.get(ore, 0)) for ore, count in signals.items()}}
    conn.execute(
        "INSERT INTO ring_signals (system_address,body_id,star_system,body_name,signals,observed_at,source,"
        " coverage,later_positives)"
        " VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(system_address,body_id) DO UPDATE SET"
        " star_system=COALESCE(excluded.star_system,ring_signals.star_system),"
        " body_name=COALESCE(excluded.body_name,ring_signals.body_name), signals=excluded.signals,"
        " observed_at=excluded.observed_at, source=excluded.source, coverage=excluded.coverage,"
        " later_positives=excluded.later_positives",
        (
            address,
            body_id,
            system,
            ring,
            json.dumps(signals, sort_keys=True, separators=(",", ":")),
            at,
            source,
            coverage,
            json.dumps(later, sort_keys=True, separators=(",", ":")) if later else None,
        ),
    )
