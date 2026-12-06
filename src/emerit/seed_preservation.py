# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Bounded, lossless transfer of the named local settings during seed installation.

The installer owns exclusion, staging and transactions. This module never opens
a database, decodes a setting, decrypts a value, or makes an incoming seed a
fallback for a missing local choice. Public export and local restoration are
separate operations.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

PRESERVED_PREFIXES = (
    "ui:",
    "bgs:goals:v1:",
    "squadron:",
    "share:webhook:",
    "share:language:",
    "share:report:",
)
PRESERVED_KEYS = frozenset(
    {
        "share:auto",
        "share:activity:signature",
        "fleet:dataset_id",
        "job:markets:finished_at",
        "job:powerplay:finished_at",
        "job:powerplay:last_ok_at",
        "job:powerplay:last_error_at",
        "job:sites:finished_at",
        "job:enrich:finished_at",
        "job:history:finished_at",
        "job:update:finished_at",
        "job:update:started_at",
        "job:update:last_success_at",
        "job:update:last_error_at",
        "job:update:last_failure_at",
        "job:powerplay:general_finished_at",
        "job:powerplay:general_status",
        "job:powerplay:general_ok_at",
    }
)
PRIVATE_PREFIXES = ("ui:", "share:", "squadron:", "ground:", "bgs:goals:v1:", "fleet:", "ship:", "job:")
PRIVATE_KEYS = PRESERVED_KEYS | {
    "journal_context",
    "retention_signature",
    "powerplay:pledged_at",
    "powerplay:rank",
    "powerplay:merits",
    "trials_state",
    "trials_quay_cargo",
    "trials_backlog_cargo",
    "seed:installed",
    "seed:declined",
}

type SqlValue = str | bytes | int | float | None


class PreservationError(RuntimeError):
    """Refuse the whole installation without exposing a key or its value."""


@dataclass(frozen=True, slots=True)
class Limits:
    rows: int = 10_000
    value_bytes: int = 1 << 20
    total_bytes: int = 32 << 20


DEFAULT_LIMITS = Limits()


@dataclass(frozen=True, slots=True)
class MetaValue:
    key: str | bytes
    value: SqlValue
    key_type: str
    value_type: str
    key_bytes: int
    value_bytes: int


@dataclass(frozen=True, slots=True)
class Snapshot:
    values: tuple[MetaValue, ...]
    limits: Limits


def _predicate(prefixes: tuple[str, ...], keys: frozenset[str]) -> tuple[str, tuple[object, ...]]:
    # Text namespaces use characters; BLOB namespaces use their literal UTF-8
    # bytes independently of the database encoding. Neither classification
    # changes the stored key. LIKE would also introduce unwanted case folding.
    clauses = []
    params: list[object] = []
    for prefix in prefixes:
        binary = prefix.encode("utf-8")
        clauses.append(
            "((typeof(key) = 'text' AND substr(key, 1, ?) = ? COLLATE BINARY)"
            " OR (typeof(key) = 'blob' AND substr(key, 1, ?) = ?))"
        )
        params.extend((len(prefix), prefix, len(binary), binary))
    if keys:
        ordered = sorted(keys)
        marks = ",".join("?" for _ in ordered)
        clauses.append(f"(key COLLATE BINARY IN ({marks}) OR key IN ({marks}))")
        params.extend(ordered)
        params.extend(key.encode("utf-8") for key in ordered)
    return "(" + " OR ".join(clauses) + ")", tuple(params)


def _version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA data_version").fetchone()[0])


def capture(conn: sqlite3.Connection, *, limits: Limits = DEFAULT_LIMITS) -> Snapshot:
    """Read sizes and types before any payload, then receive the exact raw values.

    The caller must exclude writers through the exchange. The data-version and
    repeated metadata checks additionally refuse a changed observation; they are
    not substitutes for the installer's exclusion protocol.
    """
    if any(type(value) is not int or value < 0 for value in (limits.rows, limits.value_bytes, limits.total_bytes)):
        raise ValueError("Invalid preservation limits")
    where, params = _predicate(PRESERVED_PREFIXES, PRESERVED_KEYS)
    try:
        version = _version(conn)
        encoding = conn.execute("PRAGMA encoding").fetchone()[0]
        if encoding not in {"UTF-8", "UTF-16le", "UTF-16be"}:
            raise PreservationError("The database uses an unsupported text encoding")
        metadata = conn.execute(
            "SELECT rowid, typeof(key), length(CAST(key AS BLOB)),"
            " typeof(value), coalesce(length(CAST(value AS BLOB)), 0)"
            f" FROM meta WHERE {where} ORDER BY rowid LIMIT ?",
            (*params, limits.rows + 1),
        ).fetchall()
        if len(metadata) > limits.rows:
            raise PreservationError("Local settings exceed the row budget")
        total = 0
        expected: dict[int, tuple[str, int, str, int]] = {}
        for row in metadata:
            row_id, key_type, key_size, value_type, value_size = tuple(row)
            if key_type not in {"text", "blob"} or value_type not in {"text", "blob", "integer", "real", "null"}:
                raise PreservationError("Local settings have an unsupported SQLite type")
            if key_size is None or key_size < 0 or value_size < 0 or value_size > limits.value_bytes:
                raise PreservationError("A local setting exceeds the value budget")
            total += key_size + value_size
            if total > limits.total_bytes:
                raise PreservationError("Local settings exceed the byte budget")
            expected[row_id] = key_type, key_size, value_type, value_size
        values: list[MetaValue] = []
        ids = list(expected)
        for offset in range(0, len(ids), 128):
            batch = ids[offset : offset + 128]
            admitted = [(row_id, *expected[row_id]) for row_id in batch]
            rows = conn.execute(
                "WITH admitted(id, kt, ks, vt, vs) AS (VALUES "
                + ",".join("(?,?,?,?,?)" for _ in batch)
                + ") SELECT meta.rowid, key, value, typeof(key), length(CAST(key AS BLOB)),"
                " typeof(value), coalesce(length(CAST(value AS BLOB)), 0) FROM meta"
                " JOIN admitted ON meta.rowid = admitted.id"
                " WHERE typeof(key) = kt AND length(CAST(key AS BLOB)) = ks"
                " AND typeof(value) = vt AND coalesce(length(CAST(value AS BLOB)), 0) = vs"
                " ORDER BY meta.rowid",
                [part for item in admitted for part in item],
            ).fetchall()
            if len(rows) != len(batch):
                raise PreservationError("Local settings changed during capture")
            for row in rows:
                row_id, key, value, key_type, key_size, value_type, value_size = tuple(row)
                if (key_type, key_size, value_type, value_size) != expected[row_id]:
                    raise PreservationError("Local settings changed during capture")
                if type(key) not in {str, bytes} or type(value) not in {str, bytes, int, float, type(None)}:
                    raise PreservationError("A local setting could not be received losslessly")
                if isinstance(key, (str, bytes)):
                    key_raw = key.encode(encoding) if isinstance(key, str) else key
                    if len(key_raw) != key_size:
                        raise PreservationError("A local setting key could not be received losslessly")
                if isinstance(value, (str, bytes)):
                    raw = value.encode(encoding) if isinstance(value, str) else value
                    if len(raw) != value_size:
                        raise PreservationError("A local setting could not be received losslessly")
                values.append(MetaValue(key, value, key_type, value_type, key_size, value_size))
        if _version(conn) != version:
            raise PreservationError("Local settings changed during capture")
    except (sqlite3.Error, UnicodeError) as exc:
        raise PreservationError("Local settings could not be read losslessly") from exc
    return Snapshot(tuple(values), limits)


def restore(conn: sqlite3.Connection, snapshot: Snapshot) -> None:
    """Replace the stage's named choices and verify raw values and SQLite types.

    The caller owns a BEGIN IMMEDIATE transaction and must roll it back if this
    function refuses. Unselected incoming choices are removed, not adopted.
    """
    if not conn.in_transaction:
        raise PreservationError("Restoration requires the installer's write transaction")
    where, params = _predicate(PRESERVED_PREFIXES, PRESERVED_KEYS)
    conn.execute(f"DELETE FROM meta WHERE {where}", params)
    conn.executemany(
        "INSERT INTO meta (key, value) VALUES (?, ?)", [(item.key, item.value) for item in snapshot.values]
    )
    received = capture(conn, limits=snapshot.limits)
    # Row order is local to each database; the exact typed key identifies a row.
    original = {(item.key_type, item.key): (item.value_type, item.value) for item in snapshot.values}
    installed = {(item.key_type, item.key): (item.value_type, item.value) for item in received.values}
    if len(original) != len(snapshot.values) or original != installed:
        raise PreservationError("Local settings were not restored losslessly")


ALERT_COLUMNS = (
    "kind",
    "alert_key",
    "system_address",
    "label",
    "headline",
    "level",
    "cycle_id",
    "active",
    "first_seen_at",
    "last_seen_at",
    "notified_at",
    "cleared_at",
)


def capture_alert_receipts(
    conn: sqlite3.Connection, *, limits: Limits = DEFAULT_LIMITS
) -> tuple[tuple[SqlValue, ...], ...]:
    """Capture bounded alert memory while the installer excludes all writers."""
    if int(conn.execute("PRAGMA user_version").fetchone()[0]) < 32:
        return ()
    sizes = ", ".join(f"coalesce(length(cast({name} as blob)), 0)" for name in ALERT_COLUMNS)
    try:
        metadata = conn.execute(f"SELECT {sizes} FROM share_alerts LIMIT ?", (limits.rows + 1,)).fetchall()
        if len(metadata) > limits.rows:
            raise PreservationError("Alert memory exceeds the row budget")
        total = 0
        for row in metadata:
            for size in row:
                if type(size) is not int or size < 0 or size > limits.value_bytes:
                    raise PreservationError("An alert value exceeds the byte budget")
                total += size
                if total > limits.total_bytes:
                    raise PreservationError("Alert memory exceeds the byte budget")
        columns = ", ".join(ALERT_COLUMNS)
        rows = tuple(tuple(row) for row in conn.execute(f"SELECT {columns} FROM share_alerts ORDER BY kind, alert_key"))
    except (sqlite3.Error, UnicodeError, ValueError):
        raise PreservationError("Alert memory could not be read") from None
    if len(rows) != len(metadata) or any(
        type(value) not in {str, bytes, int, float, type(None)} for row in rows for value in row
    ):
        raise PreservationError("Alert memory changed or contains an unsupported value")
    return rows


def restore_alert_receipts(conn: sqlite3.Connection, rows: tuple[tuple[SqlValue, ...], ...]) -> None:
    """Restore only the old alert memory and verify its values and SQLite storage types."""
    if not conn.in_transaction:
        raise PreservationError("Alert restoration requires the installer's write transaction")
    columns = ", ".join(ALERT_COLUMNS)
    conn.execute("DELETE FROM share_alerts")
    conn.executemany(f"INSERT INTO share_alerts ({columns}) VALUES ({', '.join('?' for _ in ALERT_COLUMNS)})", rows)
    received = capture_alert_receipts(conn)

    def typed(items: tuple[tuple[SqlValue, ...], ...]) -> dict[tuple[object, ...], tuple[object, ...]]:
        return {
            (type(row[0]), row[0], type(row[1]), row[1]): tuple((type(value), value) for value in row) for row in items
        }

    original, restored = typed(rows), typed(received)
    if len(original) != len(rows) or len(restored) != len(received) or original != restored:
        raise PreservationError("Alert memory was not restored losslessly")


def purge_private_meta(conn: sqlite3.Connection) -> None:
    """Remove private incoming metadata before restoring any local choices."""
    if not conn.in_transaction:
        raise PreservationError("Expurgation requires the installer's write transaction")
    where, params = _predicate(PRIVATE_PREFIXES, frozenset(PRIVATE_KEYS))
    # Non-text keys have no admitted public meaning in a seed. Do not adopt one
    # merely because its binary spelling evaded a public-prefix comparison.
    predicate = f"(typeof(key) != 'text' OR {where})"
    conn.execute(f"DELETE FROM meta WHERE {predicate}", params)
    if conn.execute(f"SELECT 1 FROM meta WHERE {predicate} LIMIT 1", params).fetchone() is not None:
        raise PreservationError("Private incoming metadata remains in the stage")
