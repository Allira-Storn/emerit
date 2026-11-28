"""Terminal writer outcomes must describe the actual transaction boundary."""

import logging
import sqlite3
import threading
import time
from contextlib import closing
from types import SimpleNamespace

import pytest

from emerit.storage import db, repo
from emerit.storage.writer import Writer, WriteReceipt


def test_terminal_runs_once_before_receipt_and_callback_failure_cannot_undo_outcome():
    calls = []
    receipt = None

    def terminal(value):
        calls.append((value, receipt.event.is_set()))
        raise RuntimeError("synthetic terminal failure")

    receipt = WriteReceipt(terminal)
    workers = [threading.Thread(target=receipt.finish, args=(True,)) for _ in range(8)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(5)
        assert not worker.is_alive()
    assert calls == [(True, False)]
    assert receipt.wait(1) and receipt.committed and receipt.terminal_error
    receipt.finish(False)
    assert calls == [(True, False)]


def test_real_writer_terminal_success_and_savepoint_rejection(tmp_path):
    path = tmp_path / "synthetic.db"
    writer = Writer(path, batch_size=1, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    outcomes = []

    def fail(conn):
        repo.set_meta(conn, "synthetic:rolled-back", "one")
        raise ValueError("synthetic savepoint failure")

    try:
        denied = writer.submit_receipt(fail, timeout=1, on_terminal=lambda state: outcomes.append(("bad", state)))
        assert denied.event.wait(10) and not denied.committed
        good = writer.submit_receipt(
            repo.set_meta,
            "synthetic:committed",
            "two",
            timeout=1,
            on_terminal=lambda state: outcomes.append(("ok", state)),
        )
        assert good.wait(10)
        conn = db.connect_readonly(path)
        try:
            assert repo.get_meta(conn, "synthetic:rolled-back") is None
            assert repo.get_meta(conn, "synthetic:committed") == "two"
        finally:
            conn.close()
        assert outcomes == [("bad", False), ("ok", True)]
    finally:
        writer.stop(timeout=10)
        assert not writer.is_alive()


def test_full_queue_and_stopped_writer_resolve_without_holding_submission_lock(tmp_path):
    writer = Writer(tmp_path / "synthetic.db", maxsize=1)
    assert writer.submit_nowait(lambda _conn: None)
    outcomes = []

    def terminal(value):
        assert writer._submission_lock.acquire(blocking=False)
        writer._submission_lock.release()
        outcomes.append(value)

    rejected = writer.submit_receipt(lambda _conn: None, timeout=0, on_terminal=terminal)
    assert not rejected.accepted and rejected.event.is_set() and outcomes == [False]
    writer._stopping.set()
    stopped = writer.submit_receipt(lambda _conn: None, timeout=0, on_terminal=terminal)
    assert not stopped.accepted and stopped.event.is_set() and outcomes == [False, False]


def test_startup_failure_rejects_queued_receipt_outside_submission_lock(tmp_path, monkeypatch):
    def unavailable(*_args, **_kwargs):
        raise OSError("synthetic startup failure")

    monkeypatch.setattr(db, "connect", unavailable)
    writer = Writer(tmp_path / "synthetic.db")
    outcomes = []

    def terminal(value):
        assert writer._submission_lock.acquire(blocking=False)
        writer._submission_lock.release()
        outcomes.append(value)

    queued = writer.submit_receipt(lambda _conn: None, timeout=0, on_terminal=terminal)
    assert queued.accepted
    writer.start()
    assert writer.wait_ready(10)
    writer.join(10)
    assert not writer.is_alive() and queued.event.is_set() and outcomes == [False]


@pytest.mark.parametrize("after_commit", [False, True])
def test_real_writer_commit_error_distinguishes_rollback_from_unknown(tmp_path, monkeypatch, after_commit):
    path = tmp_path / "synthetic.db"
    real_connect = db.connect
    armed = threading.Event()

    class ConnectionProxy:
        def __init__(self, connection):
            self.connection = connection

        def __getattr__(self, name):
            return getattr(self.connection, name)

        def execute(self, sql, *args):
            if sql == "COMMIT" and armed.is_set():
                armed.clear()
                if after_commit:
                    self.connection.execute(sql, *args)
                raise sqlite3.OperationalError("synthetic commit error")
            return self.connection.execute(sql, *args)

    monkeypatch.setattr(db, "connect", lambda *args, **kwargs: ConnectionProxy(real_connect(*args, **kwargs)))
    writer = Writer(path, batch_size=1, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    outcomes = []
    try:
        armed.set()
        result = writer.submit_receipt(repo.set_meta, "synthetic:commit-error", "value", on_terminal=outcomes.append)
        assert result.event.wait(10) and not result.committed
        writer.join(10)
        assert not writer.is_alive()
        assert outcomes == ([None] if after_commit else [False])
        conn = db.connect_readonly(path)
        try:
            assert repo.get_meta(conn, "synthetic:commit-error") == ("value" if after_commit else None)
        finally:
            conn.close()
    finally:
        if writer.is_alive():
            writer.stop(timeout=10)


@pytest.mark.parametrize("force_retry", [False, True])
def test_collector_records_contention_dates_after_releasing_its_transaction(tmp_path, monkeypatch, caplog, force_retry):
    from emerit.storage import writer as module

    path = tmp_path / "synthetic.db"
    real_connect = db.connect
    armed = threading.Event()
    requested = threading.Event()
    retried = threading.Event()
    reported = threading.Event()
    checked = []

    elapsed_ns = 0
    epoch_ns = 1_800_000_000_000_000_000

    def trace(sql):
        nonlocal elapsed_ns
        if armed.is_set():
            if sql == "BEGIN IMMEDIATE":
                requested.set()
            elif sql == "COMMIT":
                elapsed_ns += 8_000_000

    def connect(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        conn.execute("PRAGMA busy_timeout=" + ("10" if force_retry else "30000"))
        conn.set_trace_callback(trace)
        return conn

    clock = SimpleNamespace(
        monotonic=time.monotonic, monotonic_ns=lambda: elapsed_ns, time_ns=lambda: epoch_ns + elapsed_ns
    )
    monkeypatch.setattr(module, "time", clock)
    warning = module.log.warning

    def lock_warning(message, *args):
        warning(message, *args)
        if message.startswith("SQLite writer is waiting"):
            retried.set()

    info = module.lock_log.info

    def lock_info(message, *args):
        info(message, *args)
        try:
            with closing(real_connect(path)) as other:
                other.execute("PRAGMA busy_timeout=0")
                other.execute("BEGIN IMMEDIATE")
                checked.append(repo.get_meta(other, "private-key-that-must-stay-out-of-the-log"))
                other.execute("ROLLBACK")
        finally:
            reported.set()
        raise RuntimeError("synthetic logging failure")

    monkeypatch.setattr(module.db, "connect", connect)
    monkeypatch.setattr(module.log, "warning", lock_warning)
    monkeypatch.setattr(module.lock_log, "info", lock_info)
    monkeypatch.setattr(module, "LOCK_WAIT_REPORT_NS", 1_000_000)
    caplog.set_level(logging.INFO, logger=module.lock_log.name)
    writer = Writer(path, batch_size=1)
    writer.start()
    try:
        assert writer.wait_ready(10) and writer.startup_error is None
        with closing(real_connect(path)) as blocker:
            blocker.execute("BEGIN IMMEDIATE")
            armed.set()
            receipt = writer.submit_receipt(
                repo.set_meta, "private-key-that-must-stay-out-of-the-log", "opaque", timeout=1
            )
            assert requested.wait(10)
            if force_retry:
                assert retried.wait(10)
            elapsed_ns += 25_000_000
            blocker.execute("COMMIT")
        assert receipt.wait(10) and reported.wait(10)
        assert checked == ["opaque"]
        records = [r for r in caplog.records if r.name == module.lock_log.name]
        assert len(records) == 1
        start, acquired, terminal, delay, retries, outcome = records[0].args
        assert (start, acquired, terminal) == (epoch_ns, epoch_ns + 25_000_000, epoch_ns + 33_000_000)
        assert delay == 25 and bool(retries) == force_retry and outcome == "committed"
        assert "private-key" not in caplog.text and "opaque" not in caplog.text
    finally:
        writer.stop(10)
