# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Single SQLite writer with operation-specific completion after COMMIT."""

from __future__ import annotations

import logging
import queue
import sqlite3
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import CancelledError
from pathlib import Path
from typing import Any

from emerit.storage import db, repo

log = logging.getLogger(__name__)
lock_log = logging.getLogger("emerit.diagnostics.collection")
LOCK_WAIT_REPORT_NS = 100_000_000


class WriteReceipt:
    """A submitted operation's terminal outcome, never inferred from a barrier."""

    def __init__(self, on_terminal: Callable[[bool | None], None] | None = None) -> None:
        self.accepted = False
        self.committed = False
        self.event = threading.Event()
        self.terminal_error = False
        self._on_terminal = on_terminal
        self._finish_lock = threading.Lock()
        self._finished = False

    def wait(self, timeout: float | None = None) -> bool:
        return self.event.wait(timeout) and self.committed

    def finish(self, committed: bool, *, known: bool = True) -> None:
        with self._finish_lock:
            if self._finished:
                return
            self._finished = True
        try:
            if self._on_terminal is not None:
                self._on_terminal(committed if known else None)
        except Exception:  # noqa: BLE001 - terminal hooks cannot undo or repeat a transaction
            self.terminal_error = True
            log.exception("Write terminal notification failed")
        finally:
            self.committed = committed
            self.event.set()


class _Barrier:
    def __init__(self) -> None:
        self.event = threading.Event()
        self.committed = False


class _Operation:
    def __init__(
        self,
        fn: Callable[..., Any],
        args: tuple[Any, ...],
        receipt: WriteReceipt,
        on_committed: Callable[[], None] | None,
    ) -> None:
        self.fn, self.args = fn, args
        self.receipt, self.on_committed = receipt, on_committed


class Writer(threading.Thread):
    def __init__(
        self, db_path: Path, *, maxsize: int = 20000, batch_size: int = 500, flush_interval: float = 1.0
    ) -> None:
        super().__init__(name="emerit-writer", daemon=True)
        self.db_path = db_path
        self.batch_size, self.flush_interval = batch_size, flush_interval
        self._queue: queue.Queue[Any] = queue.Queue(maxsize=maxsize)
        self._submission_lock = threading.Lock()
        self._stopping = threading.Event()
        self._ready = threading.Event()
        self._startup_cancelled = threading.Event()
        self.applied = self.failures = 0
        self.startup_error: BaseException | None = None
        self._slow_lock: tuple[int, int, int, int] | None = None

    def submit(self, fn: Callable[..., Any], *args: Any, timeout: float | None = None) -> bool:
        """Preserve the legacy queue-admission API."""
        try:
            self._queue.put((fn, args), timeout=timeout)
            return True
        except queue.Full:
            return False

    def submit_nowait(self, fn: Callable[..., Any], *args: Any) -> bool:
        try:
            self._queue.put_nowait((fn, args))
            return True
        except queue.Full:
            return False

    def submit_many(self, ops: Sequence[repo.Op], *, timeout: float | None = None) -> bool:
        return self.submit(repo.apply_owned_batch, list(ops), timeout=timeout)

    def submit_many_nowait(self, ops: Sequence[repo.Op]) -> bool:
        return self.submit_nowait(repo.apply_owned_batch, list(ops))

    def submit_receipt(
        self,
        fn: Callable[..., Any],
        *args: Any,
        timeout: float | None = None,
        on_committed: Callable[[], None] | None = None,
        on_terminal: Callable[[bool | None], None] | None = None,
    ) -> WriteReceipt:
        """Receive this operation's COMMIT, including rejection and failure."""
        receipt = WriteReceipt(on_terminal)
        deadline = None if timeout is None else time.monotonic() + max(0, timeout)
        operation = _Operation(fn, args, receipt, on_committed)
        while True:
            with self._submission_lock:
                if self._stopping.is_set() or self.startup_error is not None:
                    rejected = True
                else:
                    rejected = False
                    try:
                        self._queue.put_nowait(operation)
                    except queue.Full:
                        pass
                    else:
                        receipt.accepted = True
                        return receipt
            if rejected:
                receipt.finish(False)
                return receipt
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                receipt.finish(False)
                return receipt
            self._stopping.wait(0.05 if remaining is None else min(0.05, remaining))

    def submit_many_receipt(
        self,
        ops: Sequence[repo.Op],
        *,
        timeout: float | None = None,
        on_committed: Callable[[], None] | None = None,
        on_terminal: Callable[[bool | None], None] | None = None,
    ) -> WriteReceipt:
        return self.submit_receipt(
            repo.apply_owned_batch, list(ops), timeout=timeout, on_committed=on_committed, on_terminal=on_terminal
        )

    def barrier(self, timeout: float | None = None) -> bool:
        """Flush preceding work; this does not prove any earlier operation succeeded."""
        if self._stopping.is_set() or self.startup_error is not None:
            return False
        marker = _Barrier()
        try:
            self._queue.put(marker, timeout=timeout)
        except queue.Full:
            return False
        return marker.event.wait(timeout) and marker.committed

    def wait_ready(self, timeout: float = 10.0) -> bool:
        return self._ready.wait(timeout)

    def cancel_startup(self) -> None:
        """Abandon an unpublished writer, even if it just signalled readiness."""
        self._startup_cancelled.set()
        self._stopping.set()

    def _check_startup(self) -> None:
        if self._startup_cancelled.is_set():
            raise CancelledError

    def stop(self, timeout: float = 60.0) -> None:
        self._stopping.set()
        self.join(timeout)

    @property
    def backlog(self) -> int:
        return self._queue.qsize()

    def _begin(self, conn: sqlite3.Connection) -> None:
        requested = time.time_ns()
        started = time.monotonic_ns()
        retries = 0
        while True:
            try:
                conn.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc) and "busy" not in str(exc):
                    raise
                retries += 1
                log.warning(
                    "SQLite writer is waiting for a write lock requested_unix_ns=%d wait_ms=%.3f retries=%d",
                    requested,
                    (time.monotonic_ns() - started) / 1_000_000,
                    retries,
                )
                if self._stopping.is_set() and self._queue.empty():
                    raise
            else:
                waited = time.monotonic_ns() - started
                if retries or waited >= LOCK_WAIT_REPORT_NS:
                    self._slow_lock = requested, time.time_ns(), waited, retries
                return

    def _complete(self, pending: list[_Operation], committed: bool, *, known: bool = True) -> None:
        wait = self._slow_lock
        self._slow_lock = None
        terminal = time.time_ns() if wait is not None else 0
        for operation in pending:
            operation.receipt.finish(committed, known=known)
            if committed and operation.on_committed is not None:
                try:
                    operation.on_committed()
                except Exception:  # noqa: BLE001 - a callback cannot undo a committed transaction
                    log.exception("Post-commit notification failed")
        pending.clear()
        if wait is not None:
            requested, acquired, elapsed, retries = wait
            outcome = "committed" if committed else "rolled_back"
            try:
                lock_log.info(
                    "collector_lock requested_unix_ns=%d acquired_unix_ns=%d terminal_unix_ns=%d "
                    "wait_ms=%.3f retries=%d outcome=%s",
                    requested,
                    acquired,
                    terminal,
                    elapsed / 1_000_000,
                    retries,
                    outcome if known else "unknown",
                )
            except Exception:  # noqa: BLE001 - diagnostics must not change the outcome of an operation
                pass

    def _reject_queue(self) -> None:
        rejected: list[_Operation | _Barrier] = []
        with self._submission_lock:
            while True:
                try:
                    item = self._queue.get_nowait()
                except queue.Empty:
                    break
                if isinstance(item, (_Operation, _Barrier)):
                    rejected.append(item)
        for item in rejected:
            if isinstance(item, _Operation):
                item.receipt.finish(False)
            else:
                item.event.set()

    def run(self) -> None:
        conn = None
        try:
            self._check_startup()
            conn = db.connect_initialized(self.db_path)
            from emerit.fleet import initialize_dataset

            self._check_startup()
            conn.execute("BEGIN IMMEDIATE")
            self._check_startup()
            initialize_dataset(conn)
            self._check_startup()
            conn.execute("COMMIT")
        except BaseException as exc:  # noqa: BLE001 - reported to the starter
            # The caller can retain the traceback. Release SQLite and the lease here.
            if conn is not None:
                try:
                    conn.close()
                except BaseException as cleanup:
                    exc.add_note(f"Writer cleanup failed: {type(cleanup).__name__}")
            self.startup_error = exc
            self._stopping.set()
            self._reject_queue()
            self._ready.set()
            return
        self._ready.set()
        in_tx = False
        failed = False
        pending_count = 0
        receipts: list[_Operation] = []
        active: Any = None
        last_flush = time.monotonic()
        try:
            while True:
                try:
                    item = self._queue.get(timeout=0.25)
                except queue.Empty:
                    item = None
                active = item
                if item is None:
                    if self._stopping.is_set() and self._queue.empty():
                        break
                elif isinstance(item, _Barrier):
                    if in_tx:
                        conn.execute("COMMIT")
                        in_tx = False
                        self._complete(receipts, True)
                        pending_count = 0
                        last_flush = time.monotonic()
                    item.committed = True
                    item.event.set()
                    continue
                else:
                    if isinstance(item, _Operation):
                        fn, args = item.fn, item.args
                    else:
                        fn, args = item
                    if not in_tx:
                        self._begin(conn)
                        in_tx = True
                    try:
                        conn.execute("SAVEPOINT op")
                        repo.apply_owned_op(conn, fn, args)
                        conn.execute("RELEASE op")
                        self.applied += 1
                        if isinstance(item, _Operation):
                            receipts.append(item)
                    except Exception:
                        conn.execute("ROLLBACK TO op")
                        conn.execute("RELEASE op")
                        self.failures += 1
                        if isinstance(item, _Operation):
                            item.receipt.finish(False)
                        log.exception("SQLite write operation rejected (%s)", getattr(fn, "__name__", "operation"))
                    pending_count += 1
                if in_tx and (pending_count >= self.batch_size or time.monotonic() - last_flush >= self.flush_interval):
                    conn.execute("COMMIT")
                    in_tx = False
                    self._complete(receipts, True)
                    pending_count = 0
                    last_flush = time.monotonic()
        except BaseException:  # noqa: BLE001 - a fatal writer failure must retire its receipts
            failed = True
            log.exception("Fatal SQLite writer error")
        finally:
            known = True
            try:
                if in_tx:
                    if failed:
                        try:
                            if not conn.in_transaction:
                                known = False
                            else:
                                conn.execute("ROLLBACK")
                        except sqlite3.Error:
                            known = False
                            log.exception("SQLite rollback outcome unknown")
                        self._complete(receipts, False, known=known)
                    else:
                        try:
                            conn.execute("COMMIT")
                        except sqlite3.Error:
                            known = False
                            self._complete(receipts, False, known=False)
                            raise
                        else:
                            self._complete(receipts, True)
            finally:
                self._stopping.set()
                self._complete(receipts, False, known=known)
                if isinstance(active, _Operation):
                    active.receipt.finish(False, known=known)
                elif isinstance(active, _Barrier):
                    active.event.set()
                self._reject_queue()
                conn.close()
