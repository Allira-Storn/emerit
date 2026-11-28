# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Committed personal counters retain the canonical rule without a writer barrier."""

from __future__ import annotations

import dataclasses
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from emerit import contribution
from emerit.app.engine import AppEngine
from emerit.journal.events import JournalContext, build_row
from emerit.observations import squadron_ops
from emerit.powerplay import cycle_id, iso_utc
from emerit.storage import db, repo, schema
from emerit.storage.writer import Writer

NOW = datetime(2026, 10, 16, 10, tzinfo=UTC)
POWER = "Arissa Lavigny-Duval"


@pytest.fixture
def counter_engine(settings):
    quiet = dataclasses.replace(settings, jobs_enabled=False, update_check=False, offline_mode=True)
    quiet.data_dir.mkdir(parents=True, exist_ok=True)
    with db.connect(quiet.db_path) as conn:
        schema.initialize(conn)
    engine = AppEngine(quiet, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    engine.start()
    writer = Writer(quiet.db_path, flush_interval=60)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    engine.writer = writer
    try:
        yield engine
    finally:
        engine.stop()


def event(kind: str, seconds: int = -10, **fields: Any) -> dict[str, Any]:
    return {"event": kind, "timestamp": iso_utc(NOW + timedelta(seconds=seconds)), **fields}


def received_rows(events):
    context = JournalContext(17, "Synthetic merits")
    rows = []
    offset = 0
    for index, values in enumerate(events, 1):
        context.update(values)
        row = build_row(values, index, offset, context)
        rows.append(row)
        offset += len(row.payload.encode("utf-8")) + 1
    return rows


def submit(engine, events, name="Journal.counter.01.log", *, callback=None):
    rows = received_rows(events)
    size = sum(len(row.payload.encode("utf-8")) + 1 for row in rows)
    after = callback if callback is not None else lambda: engine._on_fleet_committed(rows)
    receipt = engine.writer.submit_many_receipt(
        [(repo.ingest_journal_batch, (name, rows, size, size, len(rows), None))],
        on_committed=after,
    )
    return receipt, rows


def commit(engine, events, name="Journal.counter.01.log"):
    receipt, rows = submit(engine, events, name)
    assert engine.writer.barrier(10) and receipt.wait(0)
    return rows


def anchor():
    return event("Powerplay", -60, Power=POWER, Merits=1000, Rank=1)


def test_only_changed_committed_membership_refreshes_the_squadron_recap_and_ranking(counter_engine, monkeypatch):
    engine = counter_engine
    changes = []
    requests = []
    engine.subscribe(lambda kind, data: changes.append((kind, data)) if kind in {"squadron", "estimate_ship"} else None)
    monkeypatch.setattr(engine, "_request_safely", lambda *args: requests.append(args))
    commit(engine, [event("FSDJump", StarSystem="Synthetic")])
    joined = event("JoinedSquadron", SquadronName="Synthetic squadron")
    rows = received_rows([joined])
    operation = squadron_ops(joined, joined["event"])
    recap = engine.recap_generation()
    initial_epoch = engine._ranking_epoch
    receipt = engine.writer.submit_many_receipt(operation, on_committed=lambda: engine._on_fleet_committed(rows))
    assert receipt.accepted and not changes
    assert engine.writer.barrier(10) and receipt.wait(0)
    assert changes == [("squadron", {"membership": True})]
    assert requests == [("candidates", "escadron", timedelta(seconds=2))]
    assert engine.recap_generation() > recap
    recap = engine.recap_generation()
    epoch = engine._ranking_epoch
    assert epoch != initial_epoch

    for values in (joined, event("SquadronStartup", SquadronName="Synthetic squadron"), event("LeftSquadron", -50)):
        replay = received_rows([values])
        receipt = engine.writer.submit_many_receipt(
            squadron_ops(values, values["event"]),
            on_committed=lambda confirmed=replay: engine._on_fleet_committed(confirmed),
        )
        assert engine.writer.barrier(10) and receipt.wait(0)
    assert len(requests) == len(changes) == 1 and engine.recap_generation() == recap
    assert engine._ranking_epoch == epoch

    def fail(_conn):
        raise ValueError("Synthetic rollback")

    rejected = engine.writer.submit_receipt(fail, on_committed=lambda: engine._on_fleet_committed(rows))
    assert engine.writer.barrier(10) and not rejected.wait(0)
    assert len(requests) == len(changes) == 1 and engine.recap_generation() == recap


def test_only_durable_merit_lots_notify_and_an_unrelated_barrier_cannot_repair_failure(counter_engine):
    engine = counter_engine
    received = []
    engine.subscribe(lambda kind, data: received.append((kind, data)))
    receipt, _rows = submit(engine, [anchor(), event("PowerplayMerits", MeritsGained=100, TotalMerits=1100)])
    assert receipt.accepted and not receipt.wait(0.02)
    assert engine.merits_revision == 0 and not any(kind == "merits_committed" for kind, _ in received)
    assert engine.writer.barrier(10) and receipt.wait(0)
    assert engine.merits_revision == 1
    assert [(kind, data) for kind, data in received if kind == "merits_committed"] == [
        ("merits_committed", {"revision": 1})
    ]

    def fail(conn):
        repo.set_meta(conn, "counter:failed", "must not persist")
        raise ValueError("synthetic rejected operation")

    rejected = engine.writer.submit_receipt(fail, on_committed=lambda: engine._on_fleet_committed(_rows))
    successful = engine.writer.submit_receipt(repo.set_meta, "counter:control", "committed")
    assert engine.writer.barrier(10) and successful.wait(0)
    assert rejected.event.is_set() and not rejected.committed and engine.merits_revision == 1
    with db.connect_readonly(engine.settings.db_path) as conn:
        assert repo.get_meta(conn, "counter:failed") is None


@pytest.mark.parametrize("kind", ["Location", "PowerplayRank", "PowerplayCollect", "MarketSell", "Shutdown"])
def test_unrelated_committed_events_do_not_request_a_counter_read(counter_engine, kind):
    engine = counter_engine
    received = []
    engine.subscribe(lambda name, data: received.append((name, data)))
    commit(engine, [event(kind)])
    assert engine.merits_revision == 0
    assert not any(name == "merits_committed" for name, _data in received)


def test_empty_commit_notification_has_no_merit_work(counter_engine, monkeypatch):
    engine = counter_engine
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("notification must not read SQL"))
    engine._on_fleet_committed([])
    assert engine.merits_revision == 0


def test_merit_notification_is_lightweight_even_for_multiple_gains(counter_engine, monkeypatch):
    engine = counter_engine
    receipt, _rows = submit(
        engine,
        [
            anchor(),
            event("PowerplayMerits", -12, MeritsGained=100, TotalMerits=1100),
            event("PowerplayMerits", -11, MeritsGained=50, TotalMerits=1150),
        ],
    )
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("callback must not read SQL"))
    assert engine.writer.barrier(10) and receipt.wait(0) and engine.merits_revision == 1


def test_the_fast_counter_drops_duplicates_and_accepts_a_legitimate_decrease(counter_engine):
    engine = counter_engine
    commit(engine, [anchor(), event("PowerplayMerits", -30, MeritsGained=100, TotalMerits=1100)])
    first = engine.committed_merits()
    assert first == {"revision": 1, "cycle": cycle_id(NOW), "at": iso_utc(NOW), "merits": 100}
    commit(engine, [event("PowerplayMerits", -29, MeritsGained=100, TotalMerits=1100)], "Journal.counter.02.log")
    assert engine.committed_merits()["merits"] == 100
    commit(engine, [event("PowerplayMerits", -28, MeritsGained=50, TotalMerits=1050)], "Journal.counter.03.log")
    corrected = engine.committed_merits()
    assert corrected["revision"] == 3 and corrected["merits"] == 50
    assert corrected["merits"] == engine.activity("tick")["totals"]["total_merits"]


def test_the_counter_uses_gains_instead_of_the_latest_game_total(counter_engine):
    engine = counter_engine
    commit(
        engine,
        [
            anchor(),
            event("PowerplayMerits", -30, MeritsGained=300, TotalMerits=1300),
            event("Powerplay", -20, Power=POWER, Merits=1290, Rank=1),
            event("PowerplayMerits", -10, MeritsGained=100, TotalMerits=1390),
        ],
    )
    assert engine.committed_merits()["merits"] == 400


def test_the_committed_counter_does_not_use_a_global_writer_barrier(counter_engine, monkeypatch):
    engine = counter_engine
    commit(engine, [anchor(), event("PowerplayMerits", MeritsGained=100, TotalMerits=1100)])
    monkeypatch.setattr(engine.writer, "barrier", lambda *_args: pytest.fail("no later global writer barrier"))
    assert engine.committed_merits()["merits"] == 100


def test_a_revision_changed_during_the_read_is_not_admitted(counter_engine, monkeypatch):
    engine = counter_engine
    commit(engine, [anchor(), event("PowerplayMerits", -30, MeritsGained=100, TotalMerits=1100)])
    original = contribution.cycle_merits

    def interleaved(conn, now):
        value = original(conn, now)
        commit(engine, [event("PowerplayMerits", -29, MeritsGained=50, TotalMerits=1050)], "Journal.counter.02.log")
        return value

    monkeypatch.setattr(contribution, "cycle_merits", interleaved)
    assert engine.committed_merits() is None


@pytest.mark.parametrize("reader", ["committed_merits", "context"])
def test_the_read_snapshot_survives_a_commit_before_its_callback(counter_engine, monkeypatch, reader):
    engine = counter_engine
    commit(engine, [anchor(), event("PowerplayMerits", -30, MeritsGained=100, TotalMerits=1100)])
    callback_entered, release_callback = threading.Event(), threading.Event()
    new_receipt = []
    canonical = contribution._real_merits

    def interleaved(conn, begin, finish):
        result = canonical(conn, begin, finish)
        if new_receipt:
            return result
        rows = received_rows([event("PowerplayMerits", -20, MeritsGained=50, TotalMerits=1050)])

        def delayed_callback():
            callback_entered.set()
            assert release_callback.wait(5)
            engine._on_fleet_committed(rows)

        receipt, _ = submit(
            engine,
            [event("PowerplayMerits", -20, MeritsGained=50, TotalMerits=1050)],
            "Journal.counter.02.log",
            callback=delayed_callback,
        )
        new_receipt.append(receipt)
        # The operation is durable before its callback; a separate reader sees it.
        engine.writer.submit_receipt(repo.set_meta, "counter:flush", "1")
        # A barrier would wait for the retained callback: use a zero-interval writer flush instead.
        engine.writer.flush_interval = 0
        assert callback_entered.wait(5) and receipt.wait(0)
        with db.connect_readonly(engine.settings.db_path) as fresh:
            assert fresh.execute("SELECT COUNT(*) FROM journal_events WHERE event='PowerplayMerits'").fetchone()[0] == 2
        assert engine.merits_revision == 1
        return result

    monkeypatch.setattr(contribution, "_real_merits", interleaved)
    try:
        result = getattr(engine, reader)()
        assert result["merits"] == 100
        assert result.get("revision", result.get("merits_revision")) == 1
    finally:
        release_callback.set()
    assert engine.writer.barrier(10) and new_receipt[0].wait(0)
    assert engine.merits_revision == 2 and engine.committed_merits()["merits"] == 50


def test_the_reader_releases_its_connection_on_error(counter_engine, monkeypatch):
    engine = counter_engine
    original = engine._read
    connections = []

    def read():
        conn = original()
        connections.append(conn)
        return conn

    def fail(*_args):
        raise sqlite3.OperationalError("synthetic read failure")

    monkeypatch.setattr(engine, "_read", read)
    monkeypatch.setattr(contribution, "cycle_merits", fail)
    with pytest.raises(sqlite3.OperationalError, match="synthetic"):
        engine.committed_merits()
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connections[0].execute("SELECT 1")


def test_readers_are_read_only_and_do_not_use_deferred_begin(counter_engine, monkeypatch):
    engine = counter_engine
    original = engine._read
    statements = []

    def read():
        conn = original()
        conn.set_trace_callback(statements.append)
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("CREATE TABLE must_not_exist (value INTEGER)")
        return conn

    monkeypatch.setattr(engine, "_read", read)
    assert engine.committed_merits()["merits"] == 0
    assert "SAVEPOINT committed_merits_snapshot" in statements
    assert "RELEASE committed_merits_snapshot" in statements
    assert not any(statement.strip().upper().startswith("BEGIN") for statement in statements)
