# SPDX-License-Identifier: GPL-3.0-or-later
"""Coordinate community requests for one profile across the window and command line."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from emerit.powerplay import parse_timestamp
from emerit.storage import db, repo, usage


class CollectionUnavailable(RuntimeError):
    """The service could not supply the collection. Its message can be displayed to the player."""


class CollectionPaced(RuntimeError):
    def __init__(self, wait: timedelta, *, running: bool = False):
        super().__init__("A community collection is already running" if running else "Community collection not due")
        self.wait = wait
        self.running = running


def _stamp(when: datetime) -> str:
    return when.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _write(path: Path, phase: str, when: datetime) -> None:
    pending = usage.canonical(path.with_name(path.name + ".tmp"))
    with pending.open("w", encoding="ascii") as handle:
        handle.write(f"{phase} {when.astimezone(UTC).isoformat()}\n")
        handle.flush()
        os.fsync(handle.fileno())
    pending.replace(path)


@dataclass
class CollectionPass:
    path: Path
    opened: datetime
    started: datetime | None = None
    success: bool = True
    summary: str | None = None
    recorded: bool = False
    requests: int = 0
    general_powerplay: bool = False

    def dispatch(self) -> None:
        """Date the first actual request after pacing and target checks."""
        if self.started is None:
            _write(self.path, "started-general" if self.general_powerplay else "started", self.opened)
            self.started = self.opened
        self.requests += 1


def _path(database: Path, name: str) -> Path:
    if not name.isascii() or not name.isalpha():
        raise ValueError("Invalid collection name")
    return usage.canonical(database.with_name(f"{database.name}.{name}.pass"))


def _last(path: Path, conn, name: str, now: datetime, write_lock) -> datetime | None:
    try:
        receipt = path.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        return None
    except UnicodeDecodeError:
        receipt = ""
    phase, _, value = receipt.partition(" ")
    try:
        started = parse_timestamp(value)
    except (ValueError, OverflowError):
        started = now
        phase = "unreadable"
    if phase == "finished":
        return started

    # The system lease proves the previous pass is no longer running. A completed CLI receipt or
    # an earlier recovery may already exist if the process stopped between the two durable writes.
    observed = max(now, started)
    with db.write_transaction(conn, write_lock):
        row = conn.execute(
            "SELECT finished_at FROM job_runs WHERE job=? AND started_at=? AND status IN ('ok','erreur')"
            " ORDER BY run_id DESC LIMIT 1",
            (name, _stamp(started)),
        ).fetchone()
        try:
            received = parse_timestamp(row[0]) if row is not None else None
        except (AttributeError, ValueError, OverflowError):
            received = None
        if received is not None:
            observed = max(started, received)
        else:
            repo.finish_collection(
                conn,
                name,
                "recovery",
                _stamp(started),
                _stamp(observed),
                "erreur",
                None,
                general_powerplay=phase == "started-general",
            )
    _write(path, "finished", observed)
    return observed


def last_attempt(database: Path, conn, name: str, clock: Callable[[], datetime], *, write_lock=None) -> datetime | None:
    """Recover the deadline on startup while respecting a pass still running in another process."""
    path = _path(database, name)
    if not path.is_file():
        return None
    try:
        lease = usage.Lease(path, exclusive=True, timeout=0)
    except usage.LeaseBusy:
        return None
    with lease:
        return _last(path, conn, name, clock(), write_lock)


@contextmanager
def reserve(
    database: Path,
    conn,
    name: str,
    floor: timedelta,
    clock: Callable[[], datetime],
    previous: Callable[[], datetime | None],
    *,
    trigger: str,
    started_at: datetime | None = None,
    write_lock=None,
) -> Iterator[CollectionPass]:
    """Keep one live pass and recover an interrupted transfer once on its first return."""
    path = _path(database, name)
    try:
        lease = usage.Lease(path, exclusive=True, timeout=0)
    except usage.LeaseBusy:
        raise CollectionPaced(min(floor, timedelta(minutes=1)), running=True) from None
    with lease:
        now = clock()
        latest = previous()
        when = _last(path, conn, name, now, write_lock)
        if when is not None:
            latest = max(when, latest) if latest is not None else when
        if latest is not None and now < latest + floor:
            raise CollectionPaced(latest + floor - now)
        attempt = CollectionPass(path, started_at or now)
        try:
            yield attempt
        except BaseException as exc:
            attempt.success = False
            attempt.summary = str(exc) if isinstance(exc, CollectionUnavailable) else f"{type(exc).__name__}: {exc}"
            raise
        finally:
            if attempt.started is not None:
                finished = max(attempt.started, clock())
                with db.write_transaction(conn, write_lock):
                    repo.finish_collection(
                        conn,
                        name,
                        trigger,
                        _stamp(attempt.started),
                        _stamp(finished),
                        "ok" if attempt.success else "erreur",
                        attempt.summary,
                        general_powerplay=attempt.general_powerplay,
                    )
                attempt.recorded = True
                _write(path, "finished", finished)
