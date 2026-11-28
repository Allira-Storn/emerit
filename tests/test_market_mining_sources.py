# SPDX-License-Identifier: GPL-3.0-or-later
"""Local mining inputs share a read snapshot and committed, bounded source fences."""

from __future__ import annotations

import json
import sqlite3

import pytest

from emerit import mining_presence
from emerit.app import engine as engine_module
from emerit.records import EventRow
from emerit.storage import db, repo
from tests.test_markets import FRESH, HOME, HOME_NAME
from tests.test_markets import engine as engine  # noqa: F401


def event(kind, address=HOME):
    return EventRow(1, 0, FRESH, kind, address, HOME_NAME, None, 1, json.dumps({"event": kind, "timestamp": FRESH}))


def test_local_facts_and_quotes_share_the_same_readonly_sql_snapshot(engine, settings, monkeypatch):  # noqa: F811
    writer = db.connect(settings.db_path)
    try:
        repo.upsert_body(
            writer, HOME, HOME_NAME, 3, f"{HOME_NAME} 3", "Rocky body", "rocky", True, 1, 1, FRESH, "local"
        )
        original = engine_module.markets_engine.system_markets

        def change_after_quotes(conn, address, name):
            result = original(conn, address, name)
            writer.execute("BEGIN IMMEDIATE")
            try:
                writer.execute(
                    "UPDATE bodies SET planet_class = 'Icy body', body_class = 'icy' WHERE system_address = ?", (HOME,)
                )
                writer.execute("COMMIT")
            except BaseException:
                writer.execute("ROLLBACK")
                raise
            return result

        monkeypatch.setattr(engine_module.markets_engine, "system_markets", change_after_quotes)
        before = engine.markets_here(HOME, HOME_NAME)
        assert "thortveitite" in before["local_mining"]["possible"]
        assert before["local_mining"]["address"] == before["address"] == HOME
        monkeypatch.setattr(engine_module.markets_engine, "system_markets", original)
        after = engine.markets_here(HOME, HOME_NAME)
        assert "thortveitite" not in after["local_mining"]["possible"]
        assert after["local_mining"]["facts_revision"] != before["local_mining"]["facts_revision"]
        assert after["markets"] == before["markets"] and after["listings"] == before["listings"]
    finally:
        writer.close()


def test_snapshot_exception_rolls_back_releases_and_closes_without_a_partial_packet(engine, monkeypatch):  # noqa: F811
    original_read = engine._read
    calls = []

    class Connection:
        def __init__(self):
            self.conn = original_read()

        def execute(self, sql, *args):
            calls.append(sql)
            return self.conn.execute(sql, *args)

        def close(self):
            calls.append("CLOSE")
            self.conn.close()

    monkeypatch.setattr(engine, "_read", Connection)

    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("synthetic local read failure")

    monkeypatch.setattr(mining_presence, "read", fail)
    with pytest.raises(sqlite3.OperationalError, match="synthetic"):
        engine.markets_here(HOME, HOME_NAME)
    assert calls[0] == "SAVEPOINT markets_here_read"
    assert calls[-3:] == ["ROLLBACK TO markets_here_read", "RELEASE markets_here_read", "CLOSE"]


def test_local_budget_refusal_keeps_the_successful_market_packet(engine, monkeypatch):  # noqa: F811
    before = engine.markets_here(HOME, HOME_NAME)
    # A body makes the real presence reader cross a deliberately tiny local budget.
    writer = engine._connection()
    repo.upsert_body(writer, HOME, HOME_NAME, 3, f"{HOME_NAME} 3", "Rocky body", "rocky", True, 1, 1, FRESH, "local")
    monkeypatch.setattr(mining_presence, "MAX_ROWS", 0)
    refused = engine.markets_here(HOME, HOME_NAME)
    assert refused["markets"] == before["markets"] and refused["listings"] == before["listings"]
    assert refused["local_mining"]["status"] == "failed"
    assert refused["local_mining"]["reasons"] == ("budget_exceeded",)


@pytest.mark.parametrize("kind", sorted(engine_module.MARKET_MINING_EVENTS))
def test_site_events_invalidate_here_before_and_after_commit_without_touching_around(engine, monkeypatch, kind):  # noqa: F811
    published = []
    requested = []
    monkeypatch.setattr(engine, "_emit", lambda name, payload: published.append((name, payload)))
    monkeypatch.setattr(engine, "_ensure_derived", lambda _conn: False)
    monkeypatch.setattr(
        type(engine.scheduler), "request", lambda _owner, name, **kwargs: requested.append((name, kwargs))
    )
    row = event(kind)
    engine._on_rows([row])
    assert all(name == "derive" for name, _kwargs in requested)
    if kind == "MiningRefined":
        assert len(requested) == 1  # Observe the real request without dispatching an unconfigured fixture job.
    early = next(payload for name, payload in published if name == "journal")
    domains = dict(early["cache_changes"])[HOME]
    assert "markets:here" in domains and "markets:around" not in domains
    assert "SAAScanComplete" not in engine_module.GROUND_EVENTS
    engine._cache_rows_committed([row])
    engine._job_derive()
    received = next(payload for name, payload in published if name == "derived")
    domains = dict(received["cache_changes"])[HOME]
    assert "markets:here" in domains and "markets:around" not in domains
    assert engine._cache_committed_mining == set()


def test_failed_derivation_restores_committed_mining_sources_for_retry(engine, monkeypatch):  # noqa: F811
    engine._cache_rows_committed([event("SAAScanComplete")])

    def fail(_conn):
        raise RuntimeError("synthetic derivation failure")

    monkeypatch.setattr(engine, "_ensure_derived", fail)
    with pytest.raises(RuntimeError, match="synthetic"):
        engine._job_derive()
    assert engine._cache_committed_mining == {HOME}
    published = []
    monkeypatch.setattr(engine, "_emit", lambda name, payload: published.append((name, payload)))
    monkeypatch.setattr(engine, "_ensure_derived", lambda _conn: False)
    engine._job_derive()
    hint = next(payload["cache_changes"] for name, payload in published if name == "derived")
    assert dict(hint)[HOME] == ("markets:here",)


def test_committed_source_overflow_is_bounded_and_uses_the_conservative_fallback(engine, monkeypatch):  # noqa: F811
    limit = engine_module.CACHE_JOURNAL_HINT_MAX
    engine._cache_rows_committed([event("SAAScanComplete", HOME + index) for index in range(limit + 10)])
    assert len(engine._cache_committed_mining) == 0 and engine._cache_committed_mining_overflow is True
    published = []
    monkeypatch.setattr(engine, "_emit", lambda name, payload: published.append((name, payload)))
    monkeypatch.setattr(engine, "_ensure_derived", lambda _conn: False)
    engine._job_derive()
    assert next(payload["cache_changes"] for name, payload in published if name == "derived") is None
    assert not engine._cache_committed_mining_overflow


@pytest.mark.parametrize("kind", ["FSDJump", "CarrierJump", "Location", "Docked", "Market"])
def test_market_prices_follow_committed_local_observations(engine, monkeypatch, kind):  # noqa: F811
    published = []
    monkeypatch.setattr(engine, "_emit", lambda name, payload: published.append((name, payload)))
    monkeypatch.setattr(engine, "_ensure_derived", lambda _conn: False)
    monkeypatch.setattr(type(engine.scheduler), "request", lambda *_args, **_kwargs: None)
    row = event(kind)
    engine._on_rows([row])
    engine._cache_rows_committed([row])
    engine._job_derive()
    for event_name in ("journal", "derived"):
        changes = next(payload["cache_changes"] for name, payload in published if name == event_name)
        assert "markets:here" in dict(changes)[HOME]
