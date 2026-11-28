# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Cooperative ranking origin under Emerit's existing database leases.

This does not expose or identify SQLite's OS handles. Supported replacement
owners acquire an exclusive lease; these native reader/writer leases exclude
that replacement while ordinary concurrent SQLite writes remain possible.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from emerit.storage import db, usage
from emerit.storage.ranking_display import DisplaySample

_OWNER = object()


class RankingOriginError(RuntimeError):
    """A ranking no longer belongs to its cooperative connection lifetime."""


@dataclass(frozen=True)
class WriterTimeline:
    origin: object
    data_version: int
    total_changes: int
    display: DisplaySample | None = field(default=None, compare=False)

    @property
    def source_key(self) -> tuple[object, object, int]:
        sample = self.display
        observed = (sample.lifetime, sample.other_version, sample.source_changes) if sample else self.data_version
        return self.origin, observed, self.total_changes

    def same_sources(self, other: WriterTimeline | None) -> bool:
        if other is None or self.origin is not other.origin or self.source_key != other.source_key:
            return False
        return self.data_version == other.data_version or (
            self.display is not None
            and other.display is not None
            and self.display.display_changes != other.display.display_changes
        )


class RankingReader:
    def __init__(self, origin: RankingOrigin, connection: sqlite3.Connection, baseline: WriterTimeline, key: object):
        if key is not _OWNER:
            raise RankingOriginError("Ranking reader ownership is unavailable")
        self.origin, self.connection, self.baseline = origin, connection, baseline
        self.active = True

    def check(self) -> None:
        # Reader computation runs outside the writer owner's lock. Inspect its
        # retained lease/lifetime only; never issue SQL on W from this phase.
        if (
            not self.origin.active
            or getattr(self.origin.writer, "_lease", None) is not self.origin._lease
            or self.origin._lease.closed
            or self.origin._lease.handle is None
        ):
            raise RankingOriginError("The ranking writer lifetime is closed")
        if not self.active or not self.connection.in_transaction:
            raise RankingOriginError("The ranking reader snapshot is closed")
        self.origin._check_connection(self.connection)


class RankingOrigin:
    def __init__(self, writer: sqlite3.Connection, key: object):
        if key is not _OWNER:
            raise RankingOriginError("Ranking origin ownership is unavailable")
        self.writer = writer
        self._lease = getattr(writer, "_lease", None)
        self._epoch = object()
        self._readers: list[RankingReader] = []
        self.active = True
        self._check_connection(writer)
        if writer.in_transaction:
            raise RankingOriginError("Open the ranking origin outside a write transaction")

    def _check_connection(self, connection: sqlite3.Connection) -> None:
        lease = getattr(connection, "_lease", None)
        if (
            not self.active
            or type(connection) is not db._Connection
            or not getattr(connection, "_owns_lease", False)
            or lease is None
            or lease.closed
            or lease.exclusive
            or lease.handle is None
            or self._lease is None
            or self._lease.closed
            or self._lease.handle is None
        ):
            raise RankingOriginError("Ranking capture requires an open native owned lease")
        try:
            if usage.canonical(lease.path) != usage.canonical(self._lease.path):
                raise RankingOriginError("Ranking connections use different leased names")
            rows = connection.execute("PRAGMA database_list").fetchall()
            main = next((row[2] for row in rows if row[1] == "main"), None)
            if not main or usage.canonical(lease.path) != usage.canonical(Path(main)):
                raise RankingOriginError("The native database no longer matches its leased name")
        except (sqlite3.Error, OSError, usage.UsageError) as exc:
            raise RankingOriginError("The ranking connection lifetime is unavailable") from exc

    def check_writer(self, writer: sqlite3.Connection) -> WriterTimeline:
        """Read W only while its existing owner serializes access."""
        if writer is not self.writer or getattr(writer, "_lease", None) is not self._lease:
            raise RankingOriginError("The ranking writer was replaced")
        self._check_connection(writer)
        try:
            display = getattr(writer, "_ranking_display_writer", None)
            if display is None:
                version, sample = int(writer.execute("PRAGMA data_version").fetchone()[0]), None
            else:
                version, sample = display.sample(writer)
            return WriterTimeline(self._epoch, version, writer.total_changes, sample)
        except sqlite3.Error as exc:
            raise RankingOriginError("The ranking writer was closed") from exc

    @contextmanager
    def open_reader(self) -> Iterator[RankingReader]:
        """Establish a real snapshot while the caller serializes initial W use."""
        baseline = self.check_writer(self.writer)
        if self.writer.in_transaction:
            raise RankingOriginError("Open the reader before the candidate write transaction")
        connection = db.connect_readonly(self._lease.path)
        reader = RankingReader(self, connection, baseline, _OWNER)
        try:
            self._check_connection(connection)
            connection.execute("SAVEPOINT ranking_capture")
            connection.execute("SELECT rootpage FROM sqlite_schema LIMIT 1").fetchone()
            reader.check()
            self._readers.append(reader)
            yield reader
        finally:
            reader.active = False
            if reader in self._readers:
                self._readers.remove(reader)
            connection.close()

    def invalidate(self) -> None:
        """Revoke RAM receipts without SQL or closing a foreign thread's reader.

        Each reader context closes its own connection in its finally block.
        Ordinary source commits do not end this origin; their freshness is
        checked separately on the owned writer timeline.
        """
        self.active = False
        for reader in tuple(self._readers):
            reader.active = False

    def close(self) -> None:
        self.invalidate()

    def __enter__(self) -> RankingOrigin:
        self.check_writer(self.writer)
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


def open_origin(writer: sqlite3.Connection) -> RankingOrigin:
    return RankingOrigin(writer, _OWNER)
