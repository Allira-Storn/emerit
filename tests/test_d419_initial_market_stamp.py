"""Strict initial market facts never normalise corrupt metadata."""

from __future__ import annotations

import sqlite3
import threading

import pytest

from emerit import candidates, market_selection
from emerit.app.engine import AppEngine
from emerit.storage import db, repo
from tests.test_contribution import NOW


def _memory_meta(choice=..., revision=...):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("BEGIN IMMEDIATE")
    for key, value in ((market_selection.META_KEY, choice), (market_selection.REVISION_KEY, revision)):
        if value is not ...:
            conn.execute("INSERT INTO meta VALUES (?, ?)", (key, value))
    conn.commit()
    return conn


@pytest.mark.parametrize(
    ("choice", "revision", "status", "expected"),
    [
        (..., ..., "initial", market_selection.Snapshot({}).stamp),
        ('{"1":[2,2]}', ..., "legacy", market_selection.Snapshot({1: frozenset({2})}).stamp),
        ('{"1":[2]}', "7", "received", market_selection.Snapshot({1: frozenset({2})}, 7).stamp),
        ("{}", "0", "received", market_selection.Snapshot({}).stamp),
        (None, ..., "null", None),
        ("{}", None, "null", None),
        (..., "1", "invalid", None),
        ("{", ..., "invalid", None),
        ("[]", ..., "invalid", None),
        ('{"x":[1]}', ..., "invalid", None),
        ('{"1":1}', ..., "invalid", None),
        ('{"1":[true]}', ..., "invalid", None),
        ('{"1":[1.5]}', ..., "invalid", None),
        ('{"1":[NaN]}', ..., "invalid", None),
        ('{"1":[1],"1":[2]}', ..., "invalid", None),
        ('{"1":[1],"01":[2]}', ..., "invalid", None),
        ('{"1":[1],"\\u0031":[2]}', ..., "invalid", None),
        ('{"1":[[1]]}', ..., "invalid", None),
        ('{"1":[9223372036854775808]}', ..., "invalid", None),
        ('{"999999999999999999999999":[1]}', ..., "invalid", None),
        ("{}", "-1", "invalid", None),
        ("{}", "9223372036854775808", "invalid", None),
        ("{}", "1e3", "invalid", None),
        ("{}", "", "invalid", None),
        (" " * (market_selection._INITIAL_STAMP_MAX_BYTES + 1), ..., "too_large", None),
        ("{}", " " * (market_selection._INITIAL_STAMP_MAX_BYTES + 1), "too_large", None),
        (sqlite3.Binary(b"{}"), ..., "invalid", None),
    ],
    ids=lambda value: "oversized" if isinstance(value, str) and len(value) > 1024 else None,
)
def test_strict_initial_receipt(choice, revision, status, expected):
    conn = _memory_meta(choice, revision)
    try:
        before = conn.total_changes
        traced = []
        conn.set_trace_callback(traced.append)
        assert market_selection.initial_stamp_strict(conn) == (status, expected)
        assert conn.total_changes == before
        assert len(traced) == 1 and traced[0].lstrip().upper().startswith("SELECT")
    finally:
        conn.close()


def test_ranking_can_use_a_valid_choice_larger_than_the_initial_window_receipt():
    conn = _memory_meta(" " * market_selection._INITIAL_STAMP_MAX_BYTES + '{"1":[2]}')
    try:
        assert market_selection.initial_stamp_strict(conn) == ("too_large", None)
        assert candidates.ranking_market_selection(conn).excluded(1) == {2}
    finally:
        conn.close()


def test_read_exception_closes_the_owned_reader(settings, monkeypatch):
    class FailedReader:
        closed = False

        def execute(self, *_args):
            raise sqlite3.OperationalError("synthetic read failure")

        def close(self):
            self.closed = True

    owner = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    reader = FailedReader()
    monkeypatch.setattr(owner, "_read", lambda: reader)
    assert owner.initial_market_selection_stamp() == ("unavailable", None)
    assert reader.closed


def test_choice_and_revision_are_received_from_one_snapshot(settings, conn):
    before = market_selection.Snapshot({1: frozenset({10})}, 1).stamp
    after = market_selection.Snapshot({1: frozenset({11})}, 2).stamp
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, market_selection.META_KEY, '{"1":[10]}')
    repo.set_meta(conn, market_selection.REVISION_KEY, "1")
    conn.commit()
    entered, resume = threading.Event(), threading.Event()
    output = []

    def read():
        reader = db.connect_readonly(settings.db_path)
        try:

            def block():
                if not entered.is_set():
                    entered.set()
                    assert resume.wait(8)
                return 0

            reader.set_progress_handler(block, 1)
            output.append(market_selection.initial_stamp_strict(reader))
        finally:
            reader.close()

    thread = threading.Thread(target=read)
    thread.start()
    try:
        assert entered.wait(8)
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, market_selection.META_KEY, '{"1":[11]}')
        repo.set_meta(conn, market_selection.REVISION_KEY, "2")
        conn.commit()
        resume.set()
        thread.join(8)
        assert not thread.is_alive()
        assert len(output) == 1 and output[0][0] == "received" and output[0][1] in (before, after)
    finally:
        resume.set()
        thread.join(8)
