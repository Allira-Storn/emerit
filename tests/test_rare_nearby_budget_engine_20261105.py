# SPDX-License-Identifier: GPL-3.0-or-later
"""Engine admission and closure for the optional nearby-search budget."""

import sqlite3
from dataclasses import replace
from threading import Event

import pytest

from emerit import rare_nearby
from tests.test_rare_nearby_engine import _seed
from tests.test_ship_roles_engine import owner as owner


def _request():
    return rare_nearby.Request("Center", 50)


class TrackedConnection:
    def __init__(self, conn, *, close_error=None):
        self.conn, self.close_error, self.closed = conn, close_error, False

    def __getattr__(self, name):
        return getattr(self.conn, name)

    def close(self):
        self.conn.close()
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


def test_existing_call_does_not_pass_new_keywords(owner, monkeypatch):
    engine, settings, _requests = owner
    _seed(settings.db_path)
    original = rare_nearby.read
    received = []

    def legacy(conn, request, *, now, cancel):
        received.append((request, cancel))
        return original(conn, request, now=now, cancel=cancel)

    monkeypatch.setattr(rare_nearby, "read", legacy)
    result = engine.search_rare_nearby(_request())
    assert received == [(_request(), None)]
    assert (result.database_identity, result.database_generation) == (
        engine.rare_nearby_source()[:3],
        engine.rare_nearby_source()[3],
    )


def test_budget_and_clock_reach_the_real_reader(owner):
    engine, settings, _requests = owner
    _seed(settings.db_path)
    ticks = []

    def clock():
        ticks.append(1)
        return 0.0

    result = engine.search_rare_nearby(_request(), time_budget_seconds=5, monotonic=clock)
    assert ticks and result.center_address == 1
    assert (*result.database_identity, result.database_generation) == engine.rare_nearby_source()


def test_deadline_remains_distinct_and_connection_is_closed(owner, monkeypatch):
    engine, settings, _requests = owner
    _seed(settings.db_path)
    original = engine._read
    opened = []

    def tracking():
        opened.append(TrackedConnection(original()))
        return opened[-1]

    monkeypatch.setattr(engine, "_read", tracking)
    ticks = iter((0.0, 6.0))
    with pytest.raises(rare_nearby.NearbyDeadlineExceeded):
        engine.search_rare_nearby(_request(), time_budget_seconds=5, monotonic=lambda: next(ticks))
    assert len(opened) == 1 and opened[0].closed


def test_precancelled_request_does_not_inspect_or_open_source(owner, monkeypatch):
    engine, _settings, _requests = owner
    cancel = Event()
    cancel.set()
    monkeypatch.setattr(engine, "rare_nearby_source", lambda: pytest.fail("source inspected after cancellation"))
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("connection opened after cancellation"))
    with pytest.raises(rare_nearby.SearchFailure, match="cancelled"):
        engine.search_rare_nearby(_request(), cancel=cancel, time_budget_seconds=5)


def test_cancellation_after_source_capture_prevents_connection_open(owner, monkeypatch):
    engine, settings, _requests = owner
    _seed(settings.db_path)
    cancel = Event()
    original = engine.rare_nearby_source

    def capture():
        source = original()
        cancel.set()
        return source

    monkeypatch.setattr(engine, "rare_nearby_source", capture)
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("connection opened after cancellation"))
    with pytest.raises(rare_nearby.SearchFailure, match="cancelled"):
        engine.search_rare_nearby(_request(), cancel=cancel)


def test_cancellation_during_open_closes_connection_without_starting_reader(owner, monkeypatch):
    engine, settings, _requests = owner
    _seed(settings.db_path)
    cancel, opened = Event(), []
    original = engine._read

    def open_then_cancel():
        opened.append(TrackedConnection(original()))
        cancel.set()
        return opened[-1]

    monkeypatch.setattr(engine, "_read", open_then_cancel)
    monkeypatch.setattr(rare_nearby, "read", lambda *args, **kwargs: pytest.fail("reader started after cancellation"))
    with pytest.raises(rare_nearby.SearchFailure, match="cancelled"):
        engine.search_rare_nearby(_request(), cancel=cancel)
    assert len(opened) == 1 and opened[0].closed


def test_open_failure_is_not_hidden_by_concurrent_cancellation(owner, monkeypatch):
    engine, settings, _requests = owner
    _seed(settings.db_path)
    cancel = Event()

    def failed_open():
        cancel.set()
        raise sqlite3.OperationalError("synthetic open failure")

    monkeypatch.setattr(engine, "_read", failed_open)
    with pytest.raises(rare_nearby.SearchFailure, match="source_unavailable"):
        engine.search_rare_nearby(_request(), cancel=cancel, time_budget_seconds=5)


def test_cancellation_after_read_prevents_admission_and_closes_connection(owner, monkeypatch):
    engine, settings, _requests = owner
    _seed(settings.db_path)
    cancel, opened = Event(), []
    original_open, original_read = engine._read, rare_nearby.read

    def tracking():
        opened.append(TrackedConnection(original_open()))
        return opened[-1]

    def read_then_cancel(*args, **kwargs):
        result = original_read(*args, **kwargs)
        cancel.set()
        return result

    monkeypatch.setattr(engine, "_read", tracking)
    monkeypatch.setattr(rare_nearby, "read", read_then_cancel)
    with pytest.raises(rare_nearby.SearchFailure, match="cancelled"):
        engine.search_rare_nearby(_request(), cancel=cancel, time_budget_seconds=5, monotonic=lambda: 0.0)
    assert len(opened) == 1 and opened[0].closed


def test_cancellation_during_final_source_check_prevents_admission(owner, monkeypatch):
    engine, settings, _requests = owner
    _seed(settings.db_path)
    cancel, captures = Event(), []
    original = engine.rare_nearby_source

    def capture():
        value = original()
        captures.append(value)
        if len(captures) == 2:
            cancel.set()
        return value

    monkeypatch.setattr(engine, "rare_nearby_source", capture)
    with pytest.raises(rare_nearby.SearchFailure, match="cancelled"):
        engine.search_rare_nearby(_request(), cancel=cancel, time_budget_seconds=5, monotonic=lambda: 0.0)
    assert len(captures) == 2 and captures[0] == captures[1]


def test_close_failure_is_not_hidden_by_deadline(owner, monkeypatch):
    engine, settings, _requests = owner
    _seed(settings.db_path)
    original = engine._read
    error = sqlite3.OperationalError("synthetic close failure")
    opened = []

    def tracking():
        opened.append(TrackedConnection(original(), close_error=error))
        return opened[-1]

    def deadline(*_args, **_kwargs):
        raise rare_nearby.NearbyDeadlineExceeded()

    monkeypatch.setattr(engine, "_read", tracking)
    monkeypatch.setattr(rare_nearby, "read", deadline)
    with pytest.raises(sqlite3.OperationalError) as caught:
        engine.search_rare_nearby(_request(), time_budget_seconds=5)
    assert caught.value is error and len(opened) == 1 and opened[0].closed


def test_sqlite_failure_is_not_reclassified_as_deadline(owner, monkeypatch):
    engine, settings, _requests = owner
    _seed(settings.db_path)

    def failed(*_args, **_kwargs):
        raise sqlite3.OperationalError("synthetic unavailable")

    monkeypatch.setattr(rare_nearby, "read", failed)
    with pytest.raises(rare_nearby.SearchFailure, match="source_unavailable"):
        engine.search_rare_nearby(_request(), time_budget_seconds=5)


def test_budgeted_read_still_refuses_changed_database(owner, monkeypatch, tmp_path):
    engine, settings, _requests = owner
    _seed(settings.db_path)
    other = tmp_path / "synthetic-other"
    other.mkdir()
    changed = replace(settings, data_dir=other)
    _seed(changed.db_path)
    original = rare_nearby.read

    def switch(*args, **kwargs):
        result = original(*args, **kwargs)
        engine.settings = changed
        return result

    monkeypatch.setattr(rare_nearby, "read", switch)
    try:
        with pytest.raises(rare_nearby.SearchFailure, match="source_changed"):
            engine.search_rare_nearby(_request(), time_budget_seconds=5, monotonic=lambda: 0.0)
    finally:
        engine.settings = settings
