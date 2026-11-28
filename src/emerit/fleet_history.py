# SPDX-License-Identifier: GPL-3.0-or-later
"""Reuse immutable journal inputs while the application checks its fleet."""

from __future__ import annotations

import marshal
import sqlite3
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from emerit.storage import db

if TYPE_CHECKING:
    from emerit.storage.repo import Fleet


_active: ContextVar[tuple[sqlite3.Connection, FleetHistory] | None] = ContextVar("fleet_history", default=None)


def for_reader(conn: sqlite3.Connection) -> FleetHistory | None:
    bound = _active.get()
    return bound[1] if bound is not None and bound[0] is conn else None


class FleetHistory:
    def __init__(self, *, max_bytes: int = 8 * 1024 * 1024, max_entries: int = 2048) -> None:
        self._lock = threading.Lock()
        self._max_bytes = max_bytes
        self._max_entries = max_entries
        self._bytes = 0
        self._payloads: OrderedDict[bytes, bytes] = OrderedDict()
        self._legacy: tuple[tuple, Fleet] | None = None

    @contextmanager
    def using(self, conn: sqlite3.Connection) -> Iterator[None]:
        token = _active.set((conn, self))
        try:
            yield
        finally:
            _active.reset(token)

    def payload(self, raw: bytes, text: str, decode: Callable[[str], dict[str, Any]]) -> dict[str, Any]:
        """Restore a fresh tree only for the exact bytes previously accepted by the native decoder."""
        if len(raw) >= self._max_bytes or self._max_entries < 1:
            return decode(text)
        with self._lock:
            packed = self._payloads.get(raw)
            if packed is not None:
                self._payloads.move_to_end(raw)
        if packed is not None:
            # These bytes only come from marshal.dumps below and never leave this engine.
            return marshal.loads(packed)
        result = decode(text)
        packed = marshal.dumps(result)
        size = len(raw) + len(packed)
        if size <= self._max_bytes:
            with self._lock:
                if raw not in self._payloads:
                    while len(self._payloads) >= self._max_entries or self._bytes + size > self._max_bytes:
                        old, value = self._payloads.popitem(last=False)
                        self._bytes -= len(old) + len(value)
                    self._payloads[raw] = packed
                    self._bytes += size
        return result

    def legacy(self, conn: sqlite3.Connection, read: Callable[[sqlite3.Connection], Fleet]) -> Fleet:
        """Share the three immutable historical ships only within one verified journal revision."""
        source = db.journal_snapshot_key(conn)
        if source is None:
            return read(conn)
        with self._lock:
            if self._legacy is not None and self._legacy[0] == source:
                return self._legacy[1]
        result = read(conn)
        characters = sum(
            len(field)
            for ship in (result.current, result.mining, result.transport)
            if ship is not None
            for field in (ship.key, ship.name, ship.tools, ship.at)
        )
        if characters <= 16_384:
            with self._lock:
                self._legacy = source, result
        return result
