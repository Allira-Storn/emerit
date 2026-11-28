# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Verify scoped public facts and the real private writer's commit boundary."""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from emerit import bgs_goals, strategy
from emerit.app import engine as engine_module
from emerit.app.engine import AppEngine, BgsFactsChanged
from emerit.bgs_goals import Goal, GoalEntry, GoalWriteReceipt, RequestContext
from emerit.config import Settings
from emerit.journal import tailer
from emerit.records import StationSighting
from emerit.storage import db, repo, schema

ADDRESS = 8_200_000_001
OTHER = 8_200_000_002
FIRST = "Synthetic engine faction A"
SECOND = "Synthetic engine faction B"
NOW = datetime(2026, 10, 12, 10, 10, tzinfo=UTC)
AT = "2026-10-12T10:00:00Z"
LATER = "2026-10-12T10:05:00Z"
CHOSEN = "2026-10-12T10:10:00Z"


@pytest.fixture
def engine(tmp_path, monkeypatch):
    """Construct every owner only after its synthetic clocks have been installed."""

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)

    monkeypatch.setattr(engine_module, "datetime", FrozenDateTime)
    monkeypatch.setattr(tailer, "datetime", FrozenDateTime)
    monkeypatch.setattr(repo, "now_iso", lambda: CHOSEN)
    journal = tmp_path / "invented-journals"
    journal.mkdir()
    settings = Settings(
        journal_dir=journal, data_dir=tmp_path / "data", jobs_enabled=False, offline_mode=True, eddn_enabled=False
    )
    conn = db.connect(settings.db_path)
    schema.initialize(conn)
    conn.execute("BEGIN IMMEDIATE")
    repo.upsert_system(conn, ADDRESS, "Synthetic engine system", 0.0, 0.0, 0.0, AT)
    repo.set_system_faction(conn, ADDRESS, FIRST, "None", (), None, AT)
    repo.set_system_factions(
        conn,
        ADDRESS,
        [
            {"name": FIRST, "influence": 0.5, "government": "Corporate", "allegiance": "Independent"},
            {"name": SECOND, "influence": 0.3, "government": "Democracy", "allegiance": "Independent"},
        ],
        AT,
        "synthetic initial",
    )
    repo.upsert_system(conn, OTHER, "Synthetic unrelated system", 1.0, 0.0, 0.0, AT)
    repo.set_system_factions(conn, OTHER, [{"name": "Synthetic unrelated faction", "influence": 0.9}], AT, "synthetic")
    conn.execute("COMMIT")
    conn.close()
    result = AppEngine(settings, clock=lambda: NOW, enable_journal=False, enable_eddn=False)
    monkeypatch.setattr(result, "request", lambda *_args, **_kwargs: pytest.fail("BGS goal started a job"))
    try:
        yield result
        conn = result._read()
        try:
            assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
            assert conn.execute("SELECT count(*) FROM journal_events").fetchone()[0] == 0
        finally:
            conn.close()
    finally:
        result.stop()


def _goal(faction=FIRST, state="Boom"):
    return Goal(ADDRESS, faction, "observe_state", state_key=state)


def _document(engine):
    conn = engine._read()
    try:
        return repo.read_bgs_goal_document(conn, ADDRESS)
    finally:
        conn.close()


def _save(engine, goal, revision=0, request="synthetic"):
    handle = engine.set_bgs_goal(goal, expected_pair_revision=revision, request_id=request)
    assert handle.done.is_set() and handle.committed
    return handle


def test_receipt_is_published_only_after_commit_and_is_visible_to_the_callback(engine, monkeypatch):
    inside, release = threading.Event(), threading.Event()
    original = repo.write_bgs_goal
    candidate = []
    callbacks = []

    def blocked(conn, goal, **kwargs):
        candidate.append(original(conn, goal, **kwargs))
        inside.set()
        assert release.wait(5), "test did not release the synthetic transaction"
        return candidate[0]

    monkeypatch.setattr(repo, "write_bgs_goal", blocked)
    engine.background_writes = True
    handle = engine.set_bgs_goal(_goal(), expected_pair_revision=0, request_id="boundary")
    try:
        assert inside.wait(5)
        assert candidate and isinstance(candidate[0], GoalWriteReceipt)
        assert handle.receipt is None and not handle.committed and not handle.done.is_set()
        assert _document(engine).entries == ()

        def committed(kind, payload):
            if kind == "bgs_goal":
                callbacks.append((handle.committed, handle.receipt, _document(engine), payload))

        monkeypatch.setattr(engine, "_emit", committed)
    finally:
        release.set()
    assert handle.done.wait(5)
    assert handle.result(1) is None and handle.error is None and handle.callback_error is None
    assert handle.committed and handle.receipt is candidate[0]
    assert callbacks[0][:3] == (True, handle.receipt, handle.receipt.document)
    assert callbacks[0][3] == {"address": ADDRESS, "faction": FIRST, "request_id": "boundary"}
    assert handle.receipt.document.entry(FIRST).chosen_at == CHOSEN


def test_rollback_does_not_publish_a_receipt_and_restores_the_previous_document(engine, monkeypatch):
    _save(engine, _goal())
    previous = _document(engine)
    original = repo.write_bgs_goal

    def rejected(conn, goal, **kwargs):
        original(conn, goal, **kwargs)
        raise sqlite3.OperationalError("synthetic rollback after writing")

    monkeypatch.setattr(repo, "write_bgs_goal", rejected)
    engine.background_writes = True
    handle = engine.set_bgs_goal(_goal(state="Famine"), expected_pair_revision=1, request_id="rollback")
    assert handle.done.wait(5)
    assert not handle.committed and handle.receipt is None and handle.callback_error is None
    assert isinstance(handle.error, sqlite3.OperationalError)
    with pytest.raises(sqlite3.OperationalError, match="synthetic rollback"):
        handle.result(1)
    assert _document(engine) == previous
    assert engine.bgs_goal_context(ADDRESS).advice.entry.goal == previous.entry(FIRST).goal


def test_callback_failure_after_commit_keeps_the_saved_receipt_and_rereading_does_not_write(engine, monkeypatch):
    original = repo.write_bgs_goal
    writes = []

    def tracked(conn, goal, **kwargs):
        writes.append(goal)
        return original(conn, goal, **kwargs)

    def failing_callback(kind, _payload):
        if kind == "bgs_goal":
            raise RuntimeError("synthetic post-commit callback")

    monkeypatch.setattr(repo, "write_bgs_goal", tracked)
    monkeypatch.setattr(engine, "_emit", failing_callback)
    handle = _save(engine, _goal(), request="callback-error")
    assert handle.error is None and isinstance(handle.callback_error, RuntimeError)
    assert isinstance(handle.receipt, GoalWriteReceipt) and handle.result(1) is None
    assert _document(engine) == handle.receipt.document
    context = engine.bgs_goal_context(ADDRESS)
    assert context.advice.entry.goal == _goal() and len(writes) == 1


def test_real_noop_emits_no_bgs_event_and_never_schedules_a_job(engine, monkeypatch):
    events = []
    monkeypatch.setattr(engine, "_emit", lambda kind, payload: events.append((kind, payload)))
    first = _save(engine, _goal(), request="first")
    noop = _save(engine, _goal(), 1, request="noop")
    assert not noop.receipt.changed and noop.receipt.document == first.receipt.document
    assert [kind for kind, _payload in events] == ["bgs_goal"]
    assert all(
        item == _document(engine).entry(FIRST)
        for item in (noop.receipt.document.entry(FIRST), first.receipt.document.entry(FIRST))
    )


def test_saved_goal_retains_an_absent_faction_and_scoped_facts_exclude_other_systems(engine):
    saved = _save(engine, _goal(SECOND))
    conn = db.connect(engine.settings.db_path)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_system_factions(conn, ADDRESS, [{"name": FIRST, "influence": 0.8}], LATER, "synthetic newer")
    repo.set_system_faction(conn, ADDRESS, FIRST, "None", (), None, LATER)
    conn.execute("COMMIT")
    conn.close()
    context = engine.bgs_goal_context(ADDRESS)
    assert context.document == saved.receipt.document and context.document.selected_faction == SECOND
    assert context.advice.entry.faction == SECOND and context.advice.status == "unavailable"
    assert context.facts.faction(SECOND) is None and context.facts.controlling_faction == FIRST
    assert tuple(faction.name for faction in context.facts.factions) == (FIRST,)
    assert "Synthetic unrelated faction" not in tuple(faction.name for faction in context.facts.factions)


@pytest.mark.parametrize("change_twice", [False, True])
def test_document_and_facts_use_one_connection_with_at_most_one_retry(engine, monkeypatch, change_twice):
    _save(engine, _goal())
    original_facts, original_read = strategy.bgs_facts, engine._read
    connections, passes = [], []

    def read():
        conn = original_read()
        connections.append(conn)
        return conn

    def crossed(conn, rules, address, now):
        facts = original_facts(conn, rules, address, now)
        passes.append(conn)
        if len(passes) == 1 or change_twice:
            writer = db.connect(engine.settings.db_path)
            try:
                writer.execute("BEGIN IMMEDIATE")
                if len(passes) == 1:
                    repo.write_bgs_goal(
                        writer, _goal(state="Famine"), expected_pair_revision=1, chosen_at=CHOSEN, request_id="outside"
                    )
                repo.set_meta(writer, "bgs:reference:retry_marker", str(len(passes)))
                writer.execute("COMMIT")
            finally:
                writer.close()
        return facts

    monkeypatch.setattr(engine, "_read", read)
    monkeypatch.setattr(strategy, "bgs_facts", crossed)
    capture = RequestContext(ADDRESS, FIRST, pair_revision=1, document_revision=1, request_seq=7)
    if change_twice:
        with pytest.raises(BgsFactsChanged):
            engine.bgs_goal_context(ADDRESS, context=capture)
    else:
        context = engine.bgs_goal_context(ADDRESS, context=capture)
        assert context.context is capture and context.document.entry(FIRST).revision == 2
        assert context.advice.entry.goal.state_key == "Famine"
    assert len(connections) == 1 and len(passes) == 2
    assert passes[0] is passes[1] is connections[0]


def test_recent_faction_and_station_records_do_not_renew_retained_identity_owner_or_service_proofs(engine):
    station = StationSighting(
        9101,
        ADDRESS,
        "Synthetic engine system",
        "Synthetic retained station",
        "Orbis",
        None,
        10.0,
        None,
        ["missions", "commodities"],
        False,
        False,
        AT,
        "synthetic initial",
        controlling_faction=SECOND,
    )
    conn = db.connect(engine.settings.db_path)
    conn.execute("BEGIN IMMEDIATE")
    repo.upsert_station(conn, station)
    repo.record_faction_history(
        conn, ADDRESS, [{"name": FIRST, "influence": 0.5}], FIRST, [], AT, "synthetic initial", zone_checked=True
    )
    repo.set_system_factions(
        conn,
        ADDRESS,
        [
            {"name": FIRST, "influence": 0.0, "active": ["Boom"]},
            {"name": SECOND, "influence": None, "pending": ["Famine"]},
        ],
        LATER,
        "synthetic recent",
    )
    repo.upsert_station(
        conn, replace(station, services=None, controlling_faction=None, seen_at=LATER, source="synthetic recent")
    )
    conn.execute("COMMIT")
    conn.close()
    facts = engine.bgs_goal_context(ADDRESS).facts
    first, second = facts.faction(FIRST), facts.faction(SECOND)
    assert first.influence == 0.0 and second.influence is None
    assert first.government == "Corporate" and first.government_evidence.quality == "retained"
    assert first.government_evidence.last_seen_at is None and first.government_evidence.source is None
    assert first.control_evidence.quality == "retained" and first.control_evidence.last_seen_at is None
    assert first.states_evidence.quality == "observation" and first.states_evidence.last_seen_at == LATER
    location = facts.locations[0]
    assert location.owner == SECOND and location.services == ("missions", "commodities")
    assert location.owner_evidence.quality == location.services_evidence.quality == "retained"
    assert location.owner_evidence.last_seen_at is location.services_evidence.last_seen_at is None


@pytest.mark.parametrize("status", ["pending", "recovering", "historical_active"])
def test_received_conflict_phase_and_party_attribution_do_not_become_current_combat(engine, status):
    received_type = "war"
    state = engine.rules.bgs_goals.conflict_state(received_type).key
    phase = "recovering" if status == "historical_active" else status
    rows = [
        {"name": FIRST, "influence": 0.5, "state": state, phase: [state]},
        {"name": SECOND, "influence": 0.3, "state": state, phase: [state]},
    ]
    history = AT if status == "historical_active" else LATER
    conflict = {
        "faction1": SECOND,
        "faction2": FIRST,
        "war_type": received_type,
        "status": "active" if status == "historical_active" else status,
        "stake1": "Synthetic second stake",
        "won_days1": 2,
        "stake2": "Synthetic first stake",
        "won_days2": 1,
    }
    conn = db.connect(engine.settings.db_path)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_system_factions(conn, ADDRESS, rows, LATER, "synthetic states")
    repo.record_faction_history(
        conn, ADDRESS, rows, FIRST, [conflict], history, "synthetic conflicts", zone_checked=True
    )
    conn.execute("COMMIT")
    conn.close()
    facts = engine.bgs_goal_context(ADDRESS).facts
    received = facts.conflicts[0]
    assert (received.faction1, received.faction2, received.stake1, received.stake2) == (
        SECOND,
        FIRST,
        conflict["stake1"],
        conflict["stake2"],
    )
    assert received.status == conflict["status"] and received.current == (status != "historical_active")
    assert facts.faction(FIRST).active == () and getattr(facts.faction(FIRST), phase) == (state,)
    entry = GoalEntry(FIRST, 1, CHOSEN, Goal(ADDRESS, FIRST, "resolve_state", state_key=state))
    advice = bgs_goals.advise(facts, entry, engine.rules.bgs_goals, now=NOW)
    assert not any(action.rule_id == "BGO-A10" for action in advice.actions)


def test_malformed_states_have_missing_proof_while_influence_retains_its_own_observation(engine):
    conn = db.connect(engine.settings.db_path)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "UPDATE system_factions SET state = 'Boom', active_states = 'invalid-json' WHERE system_address = ? AND faction = ?",
        (ADDRESS, FIRST),
    )
    conn.execute("COMMIT")
    conn.close()
    facts = engine.bgs_goal_context(ADDRESS).facts
    faction = facts.faction(FIRST)
    assert faction.active == () and faction.states_evidence.quality == "missing"
    assert faction.states_evidence.reason_codes == ("malformed_states",)
    assert faction.influence_evidence.quality == "observation" and faction.influence == 0.5
    assert f"states:{FIRST}" in facts.missing
