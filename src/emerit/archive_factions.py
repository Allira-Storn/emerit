# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Keep the dated faction evidence of an ongoing archive job available until its last file."""

from __future__ import annotations

import json
import sqlite3
import zlib
from collections import defaultdict
from contextlib import closing, contextmanager
from contextvars import ContextVar
from itertools import count

from emerit import archive_zones
from emerit.storage import repo


class ArchiveFactions:
    """Recover actual observations when a new reading makes an earlier compressed interval disputed."""

    def __init__(self) -> None:
        self._db: sqlite3.Connection | None = None
        self._origins: dict[tuple[str, ...] | None, int] = {}
        self._files = count()
        self._receipts = {}
        self.confirmed: set[int] = set()
        self.changed: set[tuple[int, str]] = set()

    def close(self) -> None:
        if self._db is not None:
            self._db.close()

    def file(self, path, checks) -> int:
        number = next(self._files)
        if checks is not None:
            self._receipts.setdefault(id(checks), (checks, {}))[1][path] = number
        return number

    def confirm(self, checks, confirmed) -> None:
        entry = self._receipts.pop(id(checks), None)
        if entry is not None:
            self.confirmed.update(
                number
                for path, number in entry[1].items()
                if path in confirmed and confirmed[path] == checks.checked.get(path)
            )

    def remember(self, admitted, memberships) -> None:
        for operation, args in admitted:
            if operation == self.record_packet:
                address, factions, controlling, _, at, _, _, file_number = args
                if factions:
                    powers = None if memberships is None else tuple(sorted(memberships[address]))
                    self._append(address, factions, controlling, at, powers, file_number)

    def _append(self, address, factions, controlling, at, powers, file_number) -> None:
        if self._db is None:
            self._db = sqlite3.connect("", isolation_level=None)
            self._db.execute("BEGIN IMMEDIATE")
            self._db.execute(
                "CREATE TABLE packets(address INTEGER,at TEXT,origin INTEGER,"
                "controller TEXT,factions BLOB,file INTEGER)"
            )
            self._db.execute("CREATE INDEX by_address_time ON packets(address,at)")
        origin = self._origins.setdefault(powers, len(self._origins))
        packet = zlib.compress(json.dumps(factions, separators=(",", ":")).encode("utf-8"), 1)
        self._db.execute(
            "INSERT INTO packets VALUES (?,?,?,?,?,?)",
            (address, at, origin, controlling, packet, file_number),
        )

    def record_packet(self, conn, *args) -> None:
        self.record(conn, *args[:-1])

    def record(self, conn, *args) -> None:
        repo.record_faction_history(conn, *args, changed=self.changed.add)

    def reconcile(self, conn, apply, cancelled, batch_size, current_files) -> int | None:
        """Count buffered observations rechecked in disputed intervals. Return None on interruption."""
        rechecked = 0
        origins = {number: powers for powers, number in self._origins.items()}
        while self.changed and self._db is not None:
            changed, self.changed = self.changed, set()
            batches = defaultdict(list)
            for address, faction in sorted(changed):
                if cancelled():
                    return None
                for first, last in repo.disputed_faction_intervals(conn, address, faction):
                    packets = self._db.execute(
                        "SELECT origin,controller,at,factions,file FROM packets WHERE address=? AND at BETWEEN ? AND ?"
                        " ORDER BY at,rowid",
                        (address, first, last),
                    )
                    for index, (origin, controlling, at, packet, file_number) in enumerate(packets):
                        if index % 256 == 0 and cancelled():
                            return None
                        if file_number not in current_files and file_number not in self.confirmed:
                            continue
                        members = [row for row in json.loads(zlib.decompress(packet)) if row["name"] == faction]
                        if members:
                            rechecked += 1
                            batch = batches[origin]
                            batch.append((self.record, (address, members, controlling, [], at, "archive", True)))
                            if len(batch) >= batch_size:
                                self._apply(apply, origins[origin], batch)
                                batch.clear()
                                if cancelled():
                                    return None
            for origin, batch in batches.items():
                if cancelled():
                    return None
                if batch:
                    self._apply(apply, origins[origin], batch)
        return None if cancelled() else rechecked

    @staticmethod
    def _apply(apply, powers, batch) -> None:
        addresses = {args[0] for _, args in batch}
        scope = None if powers is None else archive_zones.ReplayScope({power: addresses for power in powers})
        apply(batch, scope)


_active: ContextVar[ArchiveFactions | None] = ContextVar("archive_faction_evidence", default=None)


def confirm_files(checks, confirmed) -> None:
    if (current := _active.get()) is not None:
        current.confirm(checks, confirmed)


@contextmanager
def buffering():
    """Share evidence across days in one job or own it for a standalone replay."""
    current = _active.get()
    if current is not None:
        yield current
        return
    with closing(ArchiveFactions()) as new:
        token = _active.set(new)
        try:
            yield new
        finally:
            _active.reset(token)
