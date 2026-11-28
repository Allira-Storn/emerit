# SPDX-License-Identifier: GPL-3.0-or-later
"""Hand off the personal calibration from a sheet preview to its next read."""

from __future__ import annotations

import os
import sqlite3
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import fields, is_dataclass
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, Any

from emerit import terms
from emerit.app import navigation_trace
from emerit.storage import db

if TYPE_CHECKING:
    from emerit.rules import GameRules
    from emerit.score import Calibration
    from emerit.ship_roles import RoleEvaluationContext


_MAX_BYTES = 4 * 1024 * 1024


def _sizes(value: Any) -> Iterator[int]:
    """Charge repeated references conservatively and stop on an unfamiliar shape."""
    yield sys.getsizeof(value)
    if isinstance(value, dict):
        children = chain.from_iterable(value.items())
    elif isinstance(value, (list, tuple, set, frozenset)):
        children = value
    elif is_dataclass(value):
        children = (vars(value),) if hasattr(value, "__dict__") else (getattr(value, f.name) for f in fields(value))
    elif value is None or isinstance(value, (str, bytes, int, float)):
        return
    else:
        yield _MAX_BYTES + 1
        return
    for child in children:
        yield from _sizes(child)


class _Calibration:
    def __init__(self):
        self.entry = None
        self.preview = True

    def read(
        self,
        conn: sqlite3.Connection,
        rules: GameRules,
        power: str | None,
        mining_context: RoleEvaluationContext | None,
        include_market_facts: bool,
        compute: Callable[..., Calibration],
    ) -> Calibration:
        # The slot travels with this exclusively borrowed connection. The
        # pragma inside the guide's read transaction describes its pinned view.
        version = conn.execute("PRAGMA main.data_version").fetchone()[0]
        key = version, power, terms.current(), mining_context, include_market_facts
        entry, self.entry = self.entry, None
        if entry is not None and entry[0] is rules and entry[1] == key:
            with navigation_trace.phase("personal_calibration_reuse"):
                if self.preview:
                    self.entry = entry
                    return deepcopy(entry[2])
                return entry[2]
        with navigation_trace.phase("personal_calibration"):
            result = compute(conn, rules, power, mining_context, include_market_facts)
        if self.preview and not any(
            obs.reason == "unreadable_payload" for sale in result.market_sale_facts for obs in sale.rarity.observations
        ):
            remaining = _MAX_BYTES
            for size in _sizes(result):
                remaining -= size
                if remaining < 0:
                    break
            else:
                self.entry = rules, key, deepcopy(result)
        return result


class GuideReaders:
    """Keep at most one idle preview reader, with no transaction between requests."""

    def __init__(self):
        self._lock = threading.Lock()
        self._idle = None
        self._closed = False

    @contextmanager
    def open(
        self, path: Path, ordinary: Callable[[], sqlite3.Connection], *, preview: bool
    ) -> Iterator[sqlite3.Connection]:
        with self._lock:
            idle, self._idle = self._idle, None
        if idle is not None:
            try:
                matches = idle[0] == path and os.path.samestat(idle[2], path.stat())
            except OSError:
                matches = False
            if not matches:
                idle[1].close()
                idle = None
        if idle is not None:
            conn, source = idle[1:]
        elif preview:
            source = path.stat()
            conn = db.connect_readonly(path, check_same_thread=False)
            conn._guide_calibration = _Calibration()
        else:
            conn = ordinary()
        memo = getattr(conn, "_guide_calibration", None)
        if memo is not None:
            memo.preview = preview
        try:
            yield conn
            if preview and memo.entry is not None and not conn.in_transaction:
                # A live SELECT cursor can hold a WAL snapshot even after RELEASE.
                conn.close_cursors()
                with self._lock:
                    if not self._closed and self._idle is None:
                        self._idle = path, conn, source
                        conn = None
        finally:
            if conn is not None:
                conn.close()

    def close(self):
        with self._lock:
            self._closed = True
            idle, self._idle = self._idle, None
        if idle is not None:
            idle[1].close()
