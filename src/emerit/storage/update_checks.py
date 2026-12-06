# SPDX-License-Identifier: GPL-3.0-or-later
"""Share version-check deadlines and outcomes between the application and CLI."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from emerit.powerplay import parse_timestamp
from emerit.storage import repo

FINISHED = "job:update:finished_at"
STARTED = "job:update:started_at"
SUCCEEDED = "job:update:last_success_at"
FAILED = "job:update:last_error_at"
FAILURE_HISTORY = "job:update:last_failure_at"


def _date(value: object) -> datetime | None:
    if isinstance(value, str) and value:
        try:
            return parse_timestamp(value)
        except ValueError:
            pass
    return None


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class CheckState:
    started: datetime | None
    finished: datetime | None
    status: str | None
    succeeded: datetime | None
    failed: datetime | None = None

    def next_allowed(self, floor: timedelta) -> datetime | None:
        last = max((date for date in (self.started, self.finished) if date is not None), default=None)
        return last + floor if last is not None else None


def load(conn: sqlite3.Connection) -> CheckState:
    """Read legacy application failures alongside the shared CLI success timestamp."""
    conn.execute("SAVEPOINT update_check_state")
    try:
        entries = dict(
            conn.execute(
                "SELECT key,value FROM meta WHERE key IN (?,?,?,?,?)",
                (STARTED, FINISHED, SUCCEEDED, FAILED, FAILURE_HISTORY),
            )
        )
        started, finished = _date(entries.get(STARTED)), _date(entries.get(FINISHED))
        failed = _date(entries.get(FAILURE_HISTORY)) or _date(entries.get(FAILED))
        if failed is None:
            # Older versions cleared their error marker on success. A retained job may still date the failure.
            failed = _date(
                conn.execute("SELECT MAX(finished_at) FROM job_runs WHERE job='update' AND status='erreur'").fetchone()[
                    0
                ]
            )
        if SUCCEEDED in entries and finished is not None:
            if _date(entries.get(FAILED)) == finished:
                return CheckState(started, finished, "erreur", _date(entries[SUCCEEDED]), failed)
            return CheckState(started, finished, "ok", finished, failed)
        last = conn.execute(
            "SELECT finished_at,status FROM job_runs WHERE job='update' AND status IN ('erreur','ok') "
            "ORDER BY finished_at DESC, run_id DESC LIMIT 1"
        ).fetchone()
        ledger_end = _date(last[0]) if last else None
        if ledger_end is None or finished is not None and finished > ledger_end:
            return CheckState(
                started,
                finished,
                "ok" if finished is not None else None,
                finished,
                failed,
            )
        if last[1] == "ok":
            return CheckState(started, ledger_end, "ok", ledger_end, failed)
        latest_ok = _date(
            conn.execute("SELECT MAX(finished_at) FROM job_runs WHERE job='update' AND status='ok'").fetchone()[0]
        )
        # Before attempts were persisted, the shared marker only dated a success.
        succeeded = max((date for date in (finished, latest_ok) if date is not None), default=None)
        return CheckState(started, ledger_end, "erreur", succeeded, ledger_end)
    finally:
        conn.execute("RELEASE update_check_state")


def admit(
    conn: sqlite3.Connection, clock: Callable[[], datetime], floor: timedelta, *, on_demand: bool = False
) -> tuple[CheckState, timedelta | None]:
    """Reserve the GET. Explicit requests can run immediately and still count toward the automatic floor."""
    conn.execute("BEGIN IMMEDIATE")
    with conn:
        state = load(conn)
        now = clock()
        due = state.next_allowed(floor)
        if not on_demand and due is not None and now < due:
            return state, due - now
        if state.started is None or now > state.started:
            repo.set_meta(conn, STARTED, _stamp(now))
        return state, None


def finish(conn: sqlite3.Connection, now: datetime, *, success: bool) -> None:
    """Date this manifest result without releasing an overlapping request's reservation."""
    conn.execute("BEGIN IMMEDIATE")
    with conn:
        state = load(conn)
        last_ok = state.succeeded
        last_error = max((date for date in (state.failed, None if success else now) if date is not None), default=None)
        if last_error:
            repo.set_meta(conn, FAILURE_HISTORY, _stamp(last_error))
        if success and (last_ok is None or now > last_ok):
            last_ok = now
        repo.set_meta(conn, SUCCEEDED, _stamp(last_ok) if last_ok else "")
        if state.finished is None or now >= state.finished:
            finished, status = now, "ok" if success else "erreur"
        else:
            finished, status = state.finished, state.status
        stamp = _stamp(finished)
        repo.set_meta(conn, FINISHED, stamp)
        if status == "erreur":
            repo.set_meta(conn, FAILED, stamp)
        else:
            repo.delete_meta(conn, FAILED)
