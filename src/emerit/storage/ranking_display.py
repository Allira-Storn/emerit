# SPDX-License-Identifier: GPL-3.0-or-later
"""Keep ranking display choices in the profile without losing track of other SQLite writers."""

from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path

from emerit.storage import db, schema, usage

DISPLAY_PREFERENCES = frozenset({"candidates_sort", "candidates_columns"})


@dataclass(frozen=True)
class DisplaySample:
    lifetime: object
    other_version: int
    source_changes: int
    display_changes: int


class DisplayWriter:
    """The sole writer of certified display choices. Its data_version sees every other writer."""

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()
        self._connection: sqlite3.Connection | None = None
        self._lease: usage.Lease | None = None
        self._credited = 0

    def _open(self) -> sqlite3.Connection:
        if self._connection is None:
            conn = db.connect(self.path, check_same_thread=False)
            try:
                conn.execute("PRAGMA busy_timeout=0")
            except BaseException:
                conn.close()
                raise
            self._connection = conn
            self._lease = conn._lease
        return self._connection

    def _profile_matches(self, conn: sqlite3.Connection) -> bool:
        lease = self._lease
        if (
            type(conn) is not db._Connection
            or not conn._owns_lease
            or conn._lease is not lease
            or lease is None
            or lease.closed
            or lease.exclusive
            or lease.handle is None
            or conn.in_transaction
            # An unfinished SELECT can still pin a WAL snapshot in SQLite autocommit mode.
            or any(not getattr(cursor, "_closed", False) for cursor in tuple(conn._cursors))
        ):
            return False
        main = next((row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "main"), None)
        return bool(main and Path(main) == lease.path)

    def _save_once(self, key: str, value: str) -> bool:
        """Return whether a committed choice had effects other than its one display row."""
        if type(key) is not str or type(value) is not str or key not in DISPLAY_PREFERENCES:
            raise ValueError("Unsupported ranking display preference")
        conn = self._open()
        if not self._profile_matches(conn):
            raise usage.UsageError("The display writer no longer owns its idle profile connection")
        name = f"ui:{key}"
        with db.write_transaction(conn):
            select = "SELECT value FROM main.meta WHERE key=?"
            old = conn.execute(select, (name,)).fetchone()
            if old is not None and old[0] == value:
                return False
            table = conn.execute("SELECT sql FROM main.sqlite_schema WHERE type='table' AND name='meta'").fetchone()
            plain = table is not None and "".join(table[0].lower().split()) == (
                "createtablemeta(keytextprimarykey,valuetextnotnull)"
            )
            # A profile has five native fleet triggers. Admit their exact stored SQL, including their
            # conditions and bodies. Any changed definition or additional trigger keeps the conservative path.
            triggers = conn.execute(
                "SELECT sql FROM main.sqlite_schema WHERE type='trigger' AND tbl_name='meta' COLLATE NOCASE LIMIT 6"
            ).fetchall()
            known_triggers = all(row[0] in schema.FLEET_META_TRIGGERS_V63 for row in triggers)
            temporary_trigger = conn.execute(
                "SELECT 1 FROM temp.sqlite_schema WHERE type='trigger' AND tbl_name='meta' COLLATE NOCASE LIMIT 1"
            ).fetchone()
            before = conn.total_changes
            cursor = conn.execute(
                "INSERT INTO main.meta(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (name, value),
            )
            saved = conn.execute(select, (name,)).fetchone()
            isolated = (
                type(conn) is db._Connection
                and plain
                and known_triggers
                and temporary_trigger is None
                and cursor.rowcount == 1
                and conn.total_changes == before + 1
                and saved is not None
                and saved[0] == value
            )
        if isolated:
            self._credited += 1
        return not isolated

    def save(self, key: str, value: str) -> bool:
        # Never keep the observation lock while waiting for another SQLite writer. A ranking
        # transaction may need a final sample before its COMMIT frees the database.
        deadline = time.monotonic() + 60
        while True:
            try:
                with self.lock:
                    return self._save_once(key, value)
            except sqlite3.OperationalError as exc:
                code = getattr(exc, "sqlite_errorcode", 0) & 255
                if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or time.monotonic() >= deadline:
                    raise
            time.sleep(0.025)

    def sample(self, writer: sqlite3.Connection) -> tuple[int, DisplaySample | None]:
        with self.lock:
            before = writer.execute("PRAGMA main.data_version").fetchone()[0]
            try:
                observer = self._open()
                sample = None
                if (
                    self._profile_matches(observer)
                    and writer._lease is not None
                    and self._lease is not writer._lease
                    and self._lease.path == writer._lease.path
                ):
                    version = observer.execute("PRAGMA main.data_version").fetchone()[0]
                    sample = DisplaySample(
                        self._lease, version, observer.total_changes - self._credited, self._credited
                    )
            except (sqlite3.Error, usage.UsageError, OSError):
                sample = None
            # An unrelated commit between the two observations cannot become part of the witness.
            after = writer.execute("PRAGMA main.data_version").fetchone()[0]
            return after, sample if before == after else None

    def close(self) -> None:
        with self.lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None
                self._lease = None
                self._credited = 0


def publication_guard(writer: sqlite3.Connection):
    """Keep display commits outside the ranking commit and its physical post-commit check."""
    display = getattr(writer, "_ranking_display_writer", None)
    return display.lock if display is not None else nullcontext()
