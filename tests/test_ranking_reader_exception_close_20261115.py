"""Synthetic reader ownership when ranking acquisition fails."""

import sqlite3
from contextlib import ExitStack, contextmanager

import pytest

from emerit import ship_role_reader
from emerit.app import engine as engine_module
from emerit.app import present
from tests.test_ship_roles_engine import NOW
from tests.test_ship_roles_engine import owner as owner


@pytest.fixture
def ranking_owner(owner, monkeypatch):
    engine, _settings, _requests = owner
    monkeypatch.setattr(engine_module.candidate_engine, "now_iso", lambda: NOW.isoformat())
    engine._job_candidates()
    origin = engine._ranking_origin
    assert origin is not None and not origin._readers
    opened = []
    original = origin.open_reader

    @contextmanager
    def track():
        with original() as reader:
            opened.append(reader)
            yield reader

    monkeypatch.setattr(origin, "open_reader", track)
    return engine, origin, opened


def assert_closed(origin, reader):
    assert not reader.active and reader not in origin._readers
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        reader.connection.execute("SELECT 1")


@pytest.mark.parametrize(
    "error_type",
    [ship_role_reader.RoleReadFailure, RuntimeError, KeyboardInterrupt],
)
@pytest.mark.parametrize("location", ["roles", "later"])
def test_failure_closes_reader_before_propagating_same_exception(ranking_owner, monkeypatch, error_type, location):
    engine, origin, opened = ranking_owner
    error = error_type("role_source_changed" if error_type is ship_role_reader.RoleReadFailure else "synthetic")
    cause = LookupError("synthetic cause")

    def fail(*_args, **_kwargs):
        try:
            raise cause
        except LookupError:
            raise error from cause

    monkeypatch.setattr(
        engine,
        "_read_role_inputs" if location == "roles" else "_plain_ranking_rules",
        fail,
    )
    with pytest.raises(type(error)) as captured:
        engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 25)
    assert captured.value is error and error.__cause__ is cause and error.__context__ is cause
    frames = []
    trace = error.__traceback__
    while trace is not None:
        frames.append(trace.tb_frame.f_code.co_name)
        trace = trace.tb_next
    assert "fail" in frames and "_ranking_acquire" in frames
    assert len(opened) == 1
    assert_closed(origin, opened[0])


def test_handled_failure_keeps_refusal_and_closes(ranking_owner, monkeypatch):
    engine, origin, opened = ranking_owner

    def fail(_conn):
        raise ValueError("synthetic handled")

    monkeypatch.setattr(engine, "_read_role_inputs", fail)
    page = engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 25)
    assert page["ranking_state"] == "unavailable"
    assert len(opened) == 1
    assert_closed(origin, opened[0])


def test_success_transfers_open_reader_to_caller(ranking_owner):
    engine, origin, opened = ranking_owner
    acquired = engine._ranking_acquire("destinations")
    assert acquired is not None and len(opened) == 1
    stack, current, *_rest = acquired
    reader = opened[0]
    try:
        assert current.reader is reader and reader.active and reader in origin._readers
        assert reader.connection.execute("SELECT 1").fetchone()[0] == 1
    finally:
        stack.close()
    assert_closed(origin, reader)


def test_early_return_does_not_open_reader(ranking_owner):
    engine, _origin, opened = ranking_owner
    engine.stop_event.set()
    try:
        assert engine._ranking_acquire("destinations") is None
        assert opened == []
    finally:
        engine.stop_event.clear()


def test_transferred_stack_keeps_normal_close_failure(ranking_owner, monkeypatch):
    engine, origin, opened = ranking_owner
    original_reader = origin.open_reader
    failure = RuntimeError("synthetic cleanup")

    @contextmanager
    def fail_after_close():
        with original_reader() as reader:
            yield reader
        raise failure

    monkeypatch.setattr(origin, "open_reader", fail_after_close)
    acquired = engine._ranking_acquire("destinations")
    assert acquired is not None and len(opened) == 1
    with pytest.raises(RuntimeError) as captured:
        acquired[0].close()
    assert captured.value is failure
    assert_closed(origin, opened[0])


def test_cleanup_failure_preserves_original_and_attempts_remaining_callbacks(ranking_owner, monkeypatch):
    engine, origin, opened = ranking_owner
    original = ship_role_reader.RoleReadFailure("role_source_changed")
    events = []

    class FailureOnClose(BaseException):
        pass

    class ObservedStack(ExitStack):
        def __init__(self):
            super().__init__()
            self.callback(events.append, "remaining callback")

    reader_context = origin.open_reader

    @contextmanager
    def fail_after_close():
        with reader_context() as reader:
            yield reader
        events.append("reader closed")
        raise FailureOnClose()

    def fail_roles(_conn):
        raise original

    monkeypatch.setattr(engine_module, "ExitStack", ObservedStack)
    monkeypatch.setattr(origin, "open_reader", fail_after_close)
    monkeypatch.setattr(engine, "_read_role_inputs", fail_roles)
    with pytest.raises(ship_role_reader.RoleReadFailure) as captured:
        engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 25)
    assert captured.value is original
    assert events == ["reader closed", "remaining callback"]
    assert len(opened) == 1
    assert_closed(origin, opened[0])


def test_capture_failure_survives_cleanup_failure(ranking_owner, monkeypatch):
    engine, origin, opened = ranking_owner
    failure = RuntimeError("synthetic capture failure")
    reader_context = origin.open_reader

    @contextmanager
    def fail_after_close():
        with reader_context() as reader:
            yield reader
        raise OSError("synthetic cleanup failure")

    class RefusedCapture(list):
        def append(self, _value):
            raise failure

    monkeypatch.setattr(origin, "open_reader", fail_after_close)
    with pytest.raises(RuntimeError) as captured:
        engine._ranking_acquire("destinations", _captured_roles=RefusedCapture())
    assert captured.value is failure
    assert len(opened) == 1
    assert_closed(origin, opened[0])
