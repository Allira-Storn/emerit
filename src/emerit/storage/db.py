# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Connexions SQLite : une connexion d'écriture (l'écrivain unique) et des lectures en mode WAL."""

from __future__ import annotations

import os
import sqlite3
import threading
import weakref
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path

from emerit.storage.usage import Lease, UsageError

_JOURNAL_REVISION_TRIGGERS = {
    f"journal_event_revision_{op.lower()}": (
        f"CREATE TRIGGER journal_event_revision_{op.lower()} AFTER {op} ON journal_events"
        " BEGIN UPDATE journal_event_revision SET token=randomblob(16) WHERE id=1; END"
    )
    for op in ("INSERT", "UPDATE", "DELETE")
}


@contextmanager
def write_transaction(conn: sqlite3.Connection, lock: AbstractContextManager | None = None) -> Iterator[None]:
    """Serialize one complete SQLite write while callers wait for community data outside the lock."""
    with lock if lock is not None else nullcontext():
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise


def journal_snapshot_key(conn: sqlite3.Connection) -> tuple[int, int, int, int, bytes] | None:
    """Identify the journal rows visible in this transaction across independent read connections."""
    if not conn.in_transaction:
        return None
    try:
        version = conn.execute("PRAGMA main.user_version").fetchone()[0]
        if version < 65:
            return None
        paths = {name: path for _, name, path in conn.execute("PRAGMA database_list")}
        if (
            "temp" in paths
            and conn.execute("SELECT 1 FROM temp.sqlite_schema WHERE name='journal_events' COLLATE NOCASE").fetchone()
        ):
            return None
        source = os.stat(paths["main"])
        schema = conn.execute("PRAGMA main.schema_version").fetchone()[0]
        triggers = conn.execute(
            "SELECT name,sql FROM main.sqlite_schema WHERE type='trigger' AND tbl_name='journal_events'"
            " AND name IN (?,?,?)",
            tuple(_JOURNAL_REVISION_TRIGGERS),
        )
        if dict(triggers) != _JOURNAL_REVISION_TRIGGERS:
            return None
        revision = conn.execute("SELECT token FROM main.journal_event_revision WHERE id=1").fetchone()
        if source.st_ino and revision and type(revision[0]) is bytes and len(revision[0]) == 16:
            return source.st_dev, source.st_ino, version, schema, revision[0]
    except sqlite3.OperationalError as exc:
        if getattr(exc, "sqlite_errorcode", sqlite3.SQLITE_ERROR) & 0xFF != sqlite3.SQLITE_ERROR:
            raise
    except (OSError, KeyError):
        return None
    return None


class _Cursor(sqlite3.Cursor):
    def close(self) -> None:
        if getattr(self, "_closed", False):
            return
        super().close()
        self._closed = True


class _Connection(sqlite3.Connection):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._lease: Lease | None = None
        self._owns_lease = False
        self._cursors: weakref.WeakSet[sqlite3.Cursor] = weakref.WeakSet()
        self._closing = threading.RLock()

    def cursor(self, factory=None):
        cursor = super().cursor(factory=factory or _Cursor)
        self._cursors.add(cursor)
        return cursor

    def execute(self, *args, **kwargs):
        return self.cursor().execute(*args, **kwargs)

    def executemany(self, *args, **kwargs):
        return self.cursor().executemany(*args, **kwargs)

    def executescript(self, *args, **kwargs):
        return self.cursor().executescript(*args, **kwargs)

    def close_cursors(self) -> None:
        """Release unfinished statements before closing or handing an idle reader to another worker."""
        for cursor in tuple(self._cursors):
            cursor.close()
        self._cursors.clear()

    def close(self) -> None:
        with self._closing:
            self.close_cursors()
            super().close()
            if self._lease is not None and self._owns_lease:
                self._lease.close()
            self._lease = None

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


def _open(
    path: Path, *, readonly: bool, check_same_thread: bool, lease: Lease | None, immutable: bool = False
) -> _Connection:
    owned = lease is None
    if lease is not None and not lease.permits(path):
        raise UsageError("Invalid database installation guard")
    held = lease or Lease(path, timeout=30.0)
    conn = None
    try:
        if readonly:
            uri = f"{held.path.as_uri()}?mode=ro" + ("&immutable=1" if immutable else "")
            conn = sqlite3.connect(
                uri, uri=True, timeout=30.0, check_same_thread=check_same_thread, factory=_Connection
            )
        else:
            conn = sqlite3.connect(
                str(held.path),
                timeout=30.0,
                isolation_level=None,
                check_same_thread=check_same_thread,
                factory=_Connection,
            )
        conn._lease, conn._owns_lease = held, owned
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        return conn
    except BaseException:
        if conn is not None:
            conn.close()
        elif owned:
            held.close()
        raise


def connect(path: Path, *, check_same_thread: bool = True, _lease: Lease | None = None) -> sqlite3.Connection:
    """Connexion en écriture, transactions explicites (BEGIN/COMMIT gérés par l'appelant).

    `check_same_thread=False` autorise l'usage depuis plusieurs threads, à charge pour l'appelant de sérialiser.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = _open(path, readonly=False, check_same_thread=check_same_thread, lease=_lease)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
    except BaseException:
        conn.close()
        raise
    return conn


def connect_readonly(
    path: Path, *, check_same_thread: bool = True, _lease: Lease | None = None, _immutable: bool = False
) -> sqlite3.Connection:
    """Connexion en lecture seule ; échoue si la base n'existe pas encore."""
    if not path.is_file():
        raise FileNotFoundError(f"base introuvable : {path}")
    return _open(path, readonly=True, check_same_thread=check_same_thread, lease=_lease, immutable=_immutable)
