# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""COMMIT receipts cannot be replaced by queue admission or an unrelated barrier."""

import sqlite3
import threading

from emerit.storage import db, repo
from emerit.storage.writer import Writer


def start(settings):
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    writer = Writer(settings.db_path, flush_interval=60)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    return writer


def test_receipt_and_callback_follow_actual_commit(settings):
    writer = start(settings)
    calls = []
    observed = threading.Event()
    receipt = writer.submit_receipt(
        repo.set_meta, "synthetic", "value", on_committed=lambda: (calls.append(1), observed.set())
    )
    assert receipt.accepted and not receipt.wait(0.02)
    assert writer.barrier(10) and receipt.wait(0) and observed.wait(1)
    assert calls == [1]
    writer.stop()


def test_savepoint_failure_stays_failed_after_successful_barrier(settings):
    writer = start(settings)
    calls = []

    def fail(conn):
        repo.set_meta(conn, "rollback", "must not persist")
        raise ValueError("invented failure")

    receipt = writer.submit_receipt(fail, on_committed=lambda: calls.append(1))
    success = writer.submit_receipt(repo.set_meta, "success", "value")
    assert writer.barrier(10) and success.wait(0)
    assert receipt.event.is_set() and not receipt.committed and calls == []
    writer.stop()
    with db.connect_readonly(settings.db_path) as conn:
        assert repo.get_meta(conn, "rollback") is None


def test_full_queue_and_stopped_writer_terminate_the_receipt(settings):
    writer = Writer(settings.db_path, maxsize=1)
    first = writer.submit_receipt(repo.set_meta, "a", "b", timeout=0)
    assert first.accepted
    second = writer.submit_receipt(repo.set_meta, "c", "d", timeout=0)
    assert not second.accepted and second.event.is_set() and not second.committed
    writer._stopping.set()
    third = writer.submit_receipt(repo.set_meta, "e", "f", timeout=0)
    assert not third.accepted and third.event.is_set()


def test_callback_failure_does_not_undo_commit(settings):
    writer = start(settings)

    def fail():
        raise ValueError("invented callback failure")

    receipt = writer.submit_receipt(repo.set_meta, "durable", "value", on_committed=fail)
    assert writer.barrier(10) and receipt.wait(0)
    writer.stop()
    with db.connect_readonly(settings.db_path) as conn:
        assert repo.get_meta(conn, "durable") == "value"


def test_commit_failure_rejects_pending_operation_and_flush(settings, monkeypatch):
    original = db.connect
    connections = []

    class Connection:
        fail = False

        def __init__(self, conn):
            self.conn = conn

        def execute(self, statement, *args):
            if statement == "COMMIT" and self.fail:
                self.fail = False
                raise sqlite3.OperationalError("invented commit failure")
            return self.conn.execute(statement, *args)

        def __getattr__(self, name):
            return getattr(self.conn, name)

    def connect(*args, **kwargs):
        conn = Connection(original(*args, **kwargs))
        connections.append(conn)
        return conn

    monkeypatch.setattr(db, "connect", connect)
    writer = start(settings)
    connections[0].fail = True
    receipt = writer.submit_receipt(repo.set_meta, "failed", "value")
    assert not writer.barrier(10)
    assert receipt.event.wait(1) and not receipt.committed
    writer.stop()
