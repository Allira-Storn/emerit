# SPDX-License-Identifier: GPL-3.0-or-later
"""Cooperative cancellation of synthetic rare reads without changing evidence."""

import sqlite3
from threading import Event

import pytest

from emerit import rare_ship_plan, ship_role_reader, ship_roles
from emerit.app import engine as engine_module
from emerit.journal.market_snapshot import rarity_items
from emerit.market_facts import MarketRarityReader
from emerit.storage import db, repo
from tests.test_rare_circuit_reader import _prepare
from tests.test_rare_history_route_reader import read as read_history
from tests.test_rare_role_reader import document
from tests.test_rare_ship_plan import AT, CANDIDATE, NOW, RULES, fixture, selected
from tests.test_ship_roles_engine import _store
from tests.test_ship_roles_engine import owner as owner


def _read(engine, event):
    return engine.rare_circuit_plan(
        1,
        request=("synthetic cancellation",),
        context_stamp=engine.rare_circuit_context_stamp,
        cancelled=event.is_set,
    )


def test_already_cancelled_does_not_open_database(owner, monkeypatch):
    engine, _settings, _requests = _prepare(owner)
    event = Event()
    event.set()
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("cancelled read opened SQLite"))
    with pytest.raises(engine_module.RareReadCancelled):
        _read(engine, event)


def test_cancel_immediately_after_open_closes_the_owned_connection(owner, monkeypatch):
    engine, _settings, _requests = _prepare(owner)
    event, closed = Event(), []
    original = engine._read

    class Reader:
        def __init__(self):
            self.connection = original()
            event.set()

        def close(self):
            self.connection.close()
            closed.append(True)

        def __getattr__(self, name):
            return getattr(self.connection, name)

    monkeypatch.setattr(engine, "_read", Reader)
    with pytest.raises(engine_module.RareReadCancelled):
        _read(engine, event)
    assert closed == [True]


def test_cancelled_role_read_cannot_mark_changed_role_inputs(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    _store(engine, document())
    engine.select_rare_plan_source("role")
    stamp = engine.rare_circuit_context_stamp
    writer = db.connect(settings.db_path)
    try:
        writer.execute("BEGIN IMMEDIATE")
        repo.set_meta(writer, ship_role_reader.META_KEY, ship_roles.dump_roles(document(capacity=9, reserves=1)))
        writer.execute("COMMIT")
    finally:
        writer.close()

    event, reads = Event(), []
    original = ship_role_reader.load

    def cancel_after_role_read(*args, **kwargs):
        result = original(*args, **kwargs)
        reads.append(True)
        event.set()
        return result

    monkeypatch.setattr(ship_role_reader, "load", cancel_after_role_read)
    monkeypatch.setattr(engine, "_role_inputs_changed", lambda *_a, **_k: pytest.fail("obsolete role mutated inputs"))
    with pytest.raises(engine_module.RareReadCancelled):
        _read(engine, event)
    assert reads == [True] and engine.rare_circuit_context_stamp == stamp


def test_cancellation_during_role_projection_prevents_role_mutation(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    _store(engine, document())
    engine.select_rare_plan_source("role")
    stamp = engine.rare_circuit_context_stamp
    writer = db.connect(settings.db_path)
    try:
        writer.execute("BEGIN IMMEDIATE")
        repo.set_meta(writer, ship_role_reader.META_KEY, ship_roles.dump_roles(document(capacity=9, reserves=1)))
        writer.execute("COMMIT")
    finally:
        writer.close()

    event, loaded, projected = Event(), [], []
    original_load = ship_role_reader.load
    original_projection = engine_module.rare_role_context.from_snapshot

    def load(*args, **kwargs):
        result = original_load(*args, **kwargs)
        loaded.append(result)
        return result

    def project(snapshot):
        result = original_projection(snapshot)
        if loaded and snapshot is loaded[0]:
            projected.append(True)
            event.set()
        return result

    monkeypatch.setattr(ship_role_reader, "load", load)
    monkeypatch.setattr(engine_module.rare_role_context, "from_snapshot", project)
    monkeypatch.setattr(engine, "_role_inputs_changed", lambda *_a, **_k: pytest.fail("obsolete role mutated inputs"))
    with pytest.raises(engine_module.RareReadCancelled):
        _read(engine, event)
    assert len(loaded) == 1 and projected == [True] and engine.rare_circuit_context_stamp == stamp


@pytest.mark.parametrize(
    ("boundary", "next_unit"),
    [
        ("_discover_origins", "_read_quotes"),
        ("_read_quotes", "_origin_facts"),
        ("_origin_facts", "_buyer_facts"),
    ],
)
def test_cancelled_phase_releases_snapshot_before_next_unit(owner, monkeypatch, boundary, next_unit):
    engine, _settings, _requests = _prepare(owner)
    event, lifecycle = Event(), []
    original_phase = getattr(rare_ship_plan, boundary)
    original_read = engine._read

    def cancel_after(*args, **kwargs):
        result = original_phase(*args, **kwargs)
        event.set()
        return result

    class Reader:
        def __init__(self):
            self.connection = original_read()

        def execute(self, statement, *args):
            result = self.connection.execute(statement, *args)
            if statement.startswith("RELEASE"):
                lifecycle.append(statement)
            return result

        def close(self):
            self.connection.close()
            lifecycle.append("closed")

        def __getattr__(self, name):
            return getattr(self.connection, name)

    monkeypatch.setattr(rare_ship_plan, boundary, cancel_after)
    monkeypatch.setattr(rare_ship_plan, next_unit, lambda *_a, **_k: pytest.fail("obsolete work continued"))
    monkeypatch.setattr(engine, "_read", Reader)
    with pytest.raises(engine_module.RareReadCancelled):
        _read(engine, event)
    assert "RELEASE SAVEPOINT rare_ship_plan_read" in lifecycle
    assert "RELEASE rare_circuit_inputs" in lifecycle
    assert lifecycle[-1] == "closed"


def test_cancellation_between_p0_neighbors_and_payload_is_not_missing_evidence(owner, monkeypatch):
    engine, _settings, _requests = _prepare(owner)
    event = Event()
    original = repo.MarketSnapshotSource.neighbors
    calls = []

    def neighbors(source, *args):
        result = original(source, *args)
        calls.append(True)
        event.set()
        return result

    monkeypatch.setattr(repo.MarketSnapshotSource, "neighbors", neighbors)
    monkeypatch.setattr(
        repo.MarketSnapshotSource,
        "open_payload",
        lambda *_a, **_k: pytest.fail("obsolete P0 opened a payload"),
    )
    with pytest.raises(engine_module.RareReadCancelled):
        _read(engine, event)
    assert calls == [True]


def test_p0_default_and_inert_checkpoint_preserve_evidence_and_usage(conn):
    fixture(conn)
    fact = rare_ship_plan._fact(1, {"market_id": 11, "commodity": "syntheticrare"}, AT)
    first = MarketRarityReader(repo.MarketSnapshotSource(conn), rarity_items)
    second = MarketRarityReader(repo.MarketSnapshotSource(conn), rarity_items)
    baseline = first.resolve_many([fact])
    checks = []
    controlled = second.resolve_many([fact], checkpoint=lambda: checks.append(True))
    assert controlled == baseline and second.usage == first.usage
    assert checks


def test_cancel_after_close_takes_precedence_over_real_version_conflict(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    event = Event()
    original_phase, original_read = rare_ship_plan.load, engine._read

    def changed(conn, *args, **kwargs):
        result = original_phase(conn, *args, **kwargs)
        writer = db.connect(settings.db_path)
        try:
            writer.execute("BEGIN IMMEDIATE")
            repo.set_meta(writer, "synthetic:cancel_version", "committed")
            writer.execute("COMMIT")
        finally:
            writer.close()
        return result

    class Reader:
        def __init__(self):
            self.connection = original_read()

        def close(self):
            self.connection.close()
            event.set()

        def __getattr__(self, name):
            return getattr(self.connection, name)

    monkeypatch.setattr(rare_ship_plan, "load", changed)
    monkeypatch.setattr(engine, "_read", Reader)
    with pytest.raises(engine_module.RareReadCancelled):
        _read(engine, event)


def test_cleanup_failure_is_not_reported_as_clean_cancellation(owner, monkeypatch):
    engine, _settings, _requests = _prepare(owner)
    event = Event()
    original_read = engine._read

    class Reader:
        def __init__(self):
            self.connection = original_read()
            event.set()

        def close(self):
            self.connection.close()
            raise RuntimeError("synthetic close failure")

        def __getattr__(self, name):
            return getattr(self.connection, name)

    monkeypatch.setattr(engine, "_read", Reader)
    with pytest.raises(RuntimeError, match="synthetic close failure"):
        _read(engine, event)


@pytest.mark.parametrize("side", ["automatic", "history"])
def test_simultaneous_sql_error_is_preserved_by_both_cancellable_facades(conn, monkeypatch, side):
    fixture(conn)
    event = Event()

    def failing(*_args, **_kwargs):
        event.set()
        raise sqlite3.OperationalError("synthetic native SQL failure")

    def check():
        if event.is_set():
            raise engine_module.RareReadCancelled("synthetic cancellation")

    if side == "automatic":
        monkeypatch.setattr(rare_ship_plan, "_discover_origins", failing)

        def read(**kwargs):
            return rare_ship_plan.load(
                conn, RULES, now=NOW, system_address=1, selected=selected(), candidate=CANDIDATE, **kwargs
            )

    else:
        monkeypatch.setattr(rare_ship_plan, "_history_port", failing)

        def read(**kwargs):
            return read_history(conn, **kwargs)

    with pytest.raises(sqlite3.OperationalError, match="synthetic native SQL failure"):
        read(checkpoint=check, strict_sql_errors=True)
    event.clear()
    result = read()
    assert result["status"] in ("unknown", "unavailable")
    assert "local_market_read_unavailable" in result["reasons"]


@pytest.mark.parametrize("phase", ["open", "length", "read", "close"])
def test_p0_strict_preserves_wrapped_sql_failures_before_cancellation(conn, phase):
    fixture(conn)
    event = Event()
    base = repo.MarketSnapshotSource(conn)
    fact = rare_ship_plan._fact(1, {"market_id": 11, "commodity": "syntheticrare"}, AT)

    def fail():
        event.set()
        try:
            raise sqlite3.OperationalError(f"synthetic {phase} failure")
        except sqlite3.Error as exc:
            raise ValueError("wrapped BLOB access failure") from exc

    class Handle:
        def __init__(self, underlying):
            self.underlying = underlying

        def __enter__(self):
            self.underlying.__enter__()
            return self

        def __exit__(self, *args):
            self.underlying.__exit__(*args)
            if phase == "close":
                fail()

        def __len__(self):
            if phase == "length":
                fail()
            return len(self.underlying)

        def read(self, size):
            if phase == "read":
                fail()
            return self.underlying.read(size)

    class Source:
        def neighbors(self, *args):
            return base.neighbors(*args)

        def open_payload(self, identity):
            if phase == "open":
                fail()
            return Handle(base.open_payload(identity))

    def check():
        if event.is_set():
            raise engine_module.RareReadCancelled("synthetic cancellation")

    strict = MarketRarityReader(Source(), rarity_items)
    with pytest.raises(sqlite3.OperationalError, match=f"synthetic {phase} failure"):
        strict.resolve_many([fact], checkpoint=check, strict_sql_errors=True)
    event.clear()
    default = MarketRarityReader(Source(), rarity_items).resolve_many([fact])
    assert default[0].rarity.status == "invalid"


def test_p0_strict_keeps_ordinary_invalid_payload_invalid(conn):
    fixture(conn)
    base = repo.MarketSnapshotSource(conn)
    fact = rare_ship_plan._fact(1, {"market_id": 11, "commodity": "syntheticrare"}, AT)

    class Source:
        def neighbors(self, *args):
            return base.neighbors(*args)

        def open_payload(self, _identity):
            raise ValueError("ordinary invalid payload")

    result = MarketRarityReader(Source(), rarity_items).resolve_many([fact], strict_sql_errors=True)
    assert result[0].rarity.status == "invalid"


def test_engine_cancellable_read_preserves_real_sql_exception_before_cancel(owner, monkeypatch):
    engine, _settings, _requests = _prepare(owner)
    event = Event()

    def fail(*_args, **_kwargs):
        event.set()
        raise sqlite3.OperationalError("synthetic engine SQL failure")

    monkeypatch.setattr(repo.MarketSnapshotSource, "neighbors", fail)
    with pytest.raises(sqlite3.OperationalError, match="synthetic engine SQL failure"):
        _read(engine, event)
