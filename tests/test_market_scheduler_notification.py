"""Market-choice follow-ups remain distinct from durable synthetic writes."""

import pytest

from emerit import market_selection
from emerit.storage import repo
from tests.test_market_selection_engine import engine as engine


@pytest.mark.parametrize(
    "scheduler_failure,ground_failure,market_failure",
    [
        (False, False, False),
        (True, False, False),
        (False, True, False),
        (True, True, False),
        (False, True, True),
        (True, True, True),
        (False, False, True),
        (True, False, True),
    ],
)
def test_followups_attempted_after_commit_and_primary_failure_preserved(
    engine, conn, monkeypatch, caplog, scheduler_failure, ground_failure, market_failure
):
    schedule_error = RuntimeError("synthetic scheduler failure")
    ground_error = RuntimeError("synthetic ground failure")
    market_error = RuntimeError("synthetic market failure")
    attempts = []
    original_request = type(engine.scheduler).request
    original_emit = engine._emit

    def request(scheduler, name, *args, **kwargs):
        if scheduler is engine.scheduler and name == "candidates":
            attempts.append("schedule")
            if scheduler_failure:
                raise schedule_error
        return original_request(scheduler, name, *args, **kwargs)

    def emit(kind, payload):
        if kind in {"ground", "market_selection"}:
            attempts.append(kind)
            if kind == "ground" and ground_failure:
                raise ground_error
            if kind == "market_selection" and market_failure:
                raise market_error
        return original_emit(kind, payload)

    monkeypatch.setattr(type(engine.scheduler), "request", request)
    monkeypatch.setattr(engine, "_emit", emit)
    previous = market_selection.load(conn)
    handle = engine.set_markets_excluded(100, {1001})
    assert handle.done.is_set() and handle.committed and handle.error is None
    current = market_selection.load(conn)
    assert current.revision == previous.revision + 1 and current.excluded(100) == frozenset({1001})
    assert handle.selection_receipt["selection"]["stamp"] == current.stamp
    assert attempts == ["schedule", "ground", "market_selection"]
    expected = (
        schedule_error
        if scheduler_failure
        else ground_error
        if ground_failure
        else market_error
        if market_failure
        else None
    )
    assert handle.callback_error is expected
    if sum((scheduler_failure, ground_failure, market_failure)) > 1:
        secondary = [
            record.getMessage()
            for record in caplog.records
            if record.getMessage().startswith("Additional market selection follow-up failed:")
        ]
        assert secondary
        assert all(
            "synthetic ground failure" not in item and "synthetic market failure" not in item for item in secondary
        )


def test_async_committed_choice_notifies_despite_scheduler_failure(engine, conn, monkeypatch):
    error = RuntimeError("synthetic scheduler failure")
    kinds = []
    engine.background_writes = True
    engine.subscribe(lambda kind, _payload: kinds.append(kind))

    def refuse(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(engine, "_request_safely", refuse)
    handle = engine.set_markets_excluded(100, {1001})
    assert handle.done.wait(10) and handle.committed and handle.callback_error is error
    assert market_selection.load(conn).excluded(100) == frozenset({1001})
    assert [kind for kind in kinds if kind in {"ground", "market_selection"}] == ["ground", "market_selection"]


def test_unchanged_choice_only_notifies_selection(engine, conn, monkeypatch):
    engine.set_markets_excluded(100, {1001})
    before = market_selection.load(conn)
    attempts = []
    original_emit = engine._emit
    monkeypatch.setattr(engine, "_request_safely", lambda *_args, **_kwargs: attempts.append("schedule"))

    def emit(kind, payload):
        if kind in {"ground", "market_selection"}:
            attempts.append(kind)
        return original_emit(kind, payload)

    monkeypatch.setattr(engine, "_emit", emit)
    handle = engine.set_markets_excluded(100, {1001})
    assert handle.committed and handle.callback_error is None
    assert attempts == ["market_selection"]
    assert market_selection.load(conn).stamp == before.stamp


def test_failed_write_emits_no_selection_notifications(engine, conn, monkeypatch):
    before = market_selection.load(conn)
    attempts = []
    original_emit = engine._emit
    original_set = repo.set_meta

    def set_meta(connection, key, value):
        if key == market_selection.REVISION_KEY:
            raise RuntimeError("synthetic rollback")
        return original_set(connection, key, value)

    def emit(kind, payload):
        if kind in {"ground", "market_selection"}:
            attempts.append(kind)
        return original_emit(kind, payload)

    monkeypatch.setattr(repo, "set_meta", set_meta)
    monkeypatch.setattr(engine, "_emit", emit)
    with pytest.raises(RuntimeError, match="synthetic rollback"):
        engine.set_markets_excluded(100, {1001})
    assert market_selection.load(conn).stamp == before.stamp
    assert attempts == []


def test_local_repair_notifies_but_preserves_scheduler_error_without_writing(engine, conn, monkeypatch):
    engine.set_markets_excluded(100, {1001})
    before = market_selection.load(conn)
    error = RuntimeError("synthetic scheduler failure")
    events = []
    engine.subscribe(lambda kind, payload: events.append((kind, payload)))

    def refuse(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(engine, "_request_safely", refuse)
    monkeypatch.setattr(repo, "set_meta", lambda *_args, **_kwargs: pytest.fail("repair wrote configuration"))
    with pytest.raises(RuntimeError) as caught:
        engine.request_market_selection_refresh(100)
    assert caught.value is error
    selected = [(kind, payload) for kind, payload in events if kind == "market_selection"]
    assert len(selected) == 1 and selected[0][1]["selection"]["stamp"] == before.stamp
    assert market_selection.load(conn).stamp == before.stamp
