# SPDX-License-Identifier: GPL-3.0-or-later
"""Cooperative nearby-search deadlines on synthetic SQLite snapshots."""

import hashlib
import sqlite3
from threading import Event

import pytest

from emerit import rare_nearby
from tests.test_rare_nearby import NOW, _site


class Clock:
    def __init__(self):
        self.value = 0.0

    def __call__(self):
        return self.value


class QueryBoundary:
    """Let the real SQLite progress handler interrupt the long source scan."""

    def __init__(self, conn, clock, cancel=None, error=None):
        self.conn, self.clock, self.cancel, self.error = conn, clock, cancel, error
        self.interrupt_code = None
        self.handler_calls = []

    def __getattr__(self, name):
        return getattr(self.conn, name)

    def set_progress_handler(self, handler, count):
        self.handler_calls.append((handler is not None, count))
        return self.conn.set_progress_handler(handler, count)

    def execute(self, sql, *args):
        if sql.startswith("WITH captured AS"):
            self.clock.value = 6.0
            if self.cancel is not None:
                self.cancel.set()
            if self.error is not None:
                raise self.error
        try:
            cursor = self.conn.execute(sql, *args)
            return InterruptCursor(cursor, self) if sql.startswith("WITH captured AS") else cursor
        except sqlite3.OperationalError as exc:
            self.interrupt_code = getattr(exc, "sqlite_errorcode", None)
            raise


class InterruptCursor:
    def __init__(self, cursor, boundary):
        self.cursor, self.boundary = cursor, boundary

    def __iter__(self):
        return self

    def __next__(self):
        try:
            return next(self.cursor)
        except sqlite3.OperationalError as exc:
            self.boundary.interrupt_code = getattr(exc, "sqlite_errorcode", None)
            raise


def _request():
    return rare_nearby.Request("Center", 50)


def _add_distant_captures(conn):
    stamp = "2026-09-14T18:00:00Z"
    conn.executemany(
        "INSERT INTO market_snapshots(market_id,captured_at,sha256,item_count,payload_zlib,trigger,ingested_at) "
        "VALUES (?,?,?,0,?,'synthetic',?)",
        (
            (100000 + index, stamp, hashlib.sha256(str(index).encode()).hexdigest(), b"synthetic", stamp)
            for index in range(2000)
        ),
    )


def test_default_and_unexpired_deadline_preserve_real_offer(conn):
    _site(conn)
    without = rare_nearby.read(conn, _request(), now=NOW, monotonic=lambda: pytest.fail("unused clock"))
    with_deadline = rare_nearby.read(conn, _request(), now=NOW, time_budget_seconds=5, monotonic=Clock())
    assert without == with_deadline
    assert len(with_deadline.offers) == 1 and with_deadline.offers[0].price == 100


@pytest.mark.parametrize("value", [0, -1, True, float("nan"), float("inf"), 10**1000, "5"])
def test_invalid_deadline_is_refused_before_opening_a_snapshot(conn, value):
    with pytest.raises(ValueError, match="time budget"):
        rare_nearby.read(conn, _request(), now=NOW, time_budget_seconds=value)
    assert not conn.in_transaction


def test_sqlite_deadline_interrupt_cleans_up_and_connection_remains_usable(conn):
    _site(conn, market=9999999)
    _add_distant_captures(conn)
    clock = Clock()
    wrapped = QueryBoundary(conn, clock)
    with pytest.raises(rare_nearby.NearbyDeadlineExceeded):
        rare_nearby.read(wrapped, _request(), now=NOW, time_budget_seconds=5, monotonic=clock)
    assert wrapped.interrupt_code == sqlite3.SQLITE_INTERRUPT
    assert wrapped.handler_calls == [(True, 5000), (False, 0)]
    assert not conn.in_transaction
    assert len(rare_nearby.read(conn, _request(), now=NOW).offers) == 1


def test_user_cancel_takes_precedence_when_deadline_also_expires(conn):
    _site(conn, market=9999999)
    _add_distant_captures(conn)
    clock, cancel = Clock(), Event()
    wrapped = QueryBoundary(conn, clock, cancel)
    with pytest.raises(rare_nearby.SearchFailure, match="cancelled"):
        rare_nearby.read(wrapped, _request(), now=NOW, cancel=cancel, time_budget_seconds=5, monotonic=clock)
    assert wrapped.interrupt_code == sqlite3.SQLITE_INTERRUPT
    assert not conn.in_transaction


def test_unrelated_sqlite_error_is_not_reclassified_when_cancelled_and_expired(conn):
    _site(conn)
    clock, cancel = Clock(), Event()
    error = sqlite3.OperationalError("synthetic busy")
    error.sqlite_errorcode = sqlite3.SQLITE_BUSY
    wrapped = QueryBoundary(conn, clock, cancel, error)
    with pytest.raises(sqlite3.OperationalError) as caught:
        rare_nearby.read(wrapped, _request(), now=NOW, cancel=cancel, time_budget_seconds=5, monotonic=clock)
    assert caught.value is error
    assert not conn.in_transaction


def test_snapshot_release_failure_is_not_reported_as_deadline(conn):
    _site(conn)

    class FailedRelease(QueryBoundary):
        def execute(self, sql, *args):
            if sql == "RELEASE rare_nearby_read":
                raise sqlite3.OperationalError("synthetic release failure")
            return self.conn.execute(sql, *args)

    wrapped = FailedRelease(conn, Clock())
    try:
        with pytest.raises(sqlite3.OperationalError, match="release failure"):
            rare_nearby.read(wrapped, _request(), now=NOW, time_budget_seconds=5, monotonic=wrapped.clock)
        assert wrapped.handler_calls == [(True, 5000), (False, 0)]
    finally:
        conn.execute("RELEASE rare_nearby_read")


def test_payload_close_sqlite_failure_is_not_converted_to_invalid(conn, monkeypatch):
    _site(conn)
    original = rare_nearby._TrackedCaptureSource.open_payload
    error = sqlite3.OperationalError("synthetic blob close failure")

    class BrokenClose:
        def __init__(self, context):
            self.context = context

        def __enter__(self):
            return self.context.__enter__()

        def __exit__(self, *args):
            self.context.__exit__(*args)
            raise ValueError("synthetic payload close") from error

    monkeypatch.setattr(
        rare_nearby._TrackedCaptureSource,
        "open_payload",
        lambda source, identity: BrokenClose(original(source, identity)),
    )
    with pytest.raises(sqlite3.OperationalError) as caught:
        rare_nearby.read(conn, _request(), now=NOW, time_budget_seconds=5, monotonic=Clock())
    assert caught.value is error
    assert not conn.in_transaction


def test_deadline_raised_inside_capture_parser_is_not_mistaken_for_invalid_data(conn, monkeypatch):
    _site(conn)

    def deadline(_data):
        raise rare_nearby.NearbyDeadlineExceeded()

    monkeypatch.setattr(rare_nearby, "rarity_items", deadline)
    with pytest.raises(rare_nearby.NearbyDeadlineExceeded):
        rare_nearby.read(conn, _request(), now=NOW, time_budget_seconds=5, monotonic=Clock())
    assert not conn.in_transaction


@pytest.mark.parametrize("phase", [1, 2])
def test_deadline_in_either_rarity_resolution_is_not_converted_to_invalid(conn, monkeypatch, phase):
    _site(conn)
    clock = Clock()
    original = rare_nearby.MarketRarityReader.resolve_many
    calls = []

    def observed(reader, *args, **kwargs):
        calls.append(len(calls) + 1)
        assert callable(kwargs["checkpoint"]) and kwargs["strict_sql_errors"] is True
        if len(calls) == phase:
            clock.value = 6.0
        return original(reader, *args, **kwargs)

    monkeypatch.setattr(rare_nearby.MarketRarityReader, "resolve_many", observed)
    with pytest.raises(rare_nearby.NearbyDeadlineExceeded):
        rare_nearby.read(conn, _request(), now=NOW, time_budget_seconds=5, monotonic=clock)
    assert calls == list(range(1, phase + 1))
    assert not conn.in_transaction


@pytest.mark.parametrize("phase", [1, 2])
def test_expiration_during_capture_parser_propagates_after_parser(conn, monkeypatch, phase):
    _site(conn)
    clock = Clock()
    original = rare_nearby.rarity_items
    calls = []

    def expire_after_parse(data):
        value = original(data)
        calls.append(1)
        if len(calls) == phase:
            clock.value = 6.0
        return value

    monkeypatch.setattr(rare_nearby, "rarity_items", expire_after_parse)
    with pytest.raises(rare_nearby.NearbyDeadlineExceeded):
        rare_nearby.read(conn, _request(), now=NOW, time_budget_seconds=5, monotonic=clock)
    assert len(calls) == phase
    assert not conn.in_transaction
