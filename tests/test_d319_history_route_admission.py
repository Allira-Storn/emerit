# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Historical-route opt-ins retain the real engine's source and snapshot admission."""

from threading import Event

import pytest

from emerit import fleet, rare_circuits, rare_ship_plan
from emerit.app import engine as engine_module
from emerit.storage import db
from emerit.storage.writer import Writer
from tests.test_rare_circuit_reader import _prepare, _read
from tests.test_rare_role_reader import document
from tests.test_rare_ship_plan import AT
from tests.test_ship_roles_engine import _store
from tests.test_ship_roles_engine import owner as owner


def _seed():
    """Supply an already admitted immutable seed; native extraction has its own tests."""
    return rare_circuits.HistoryRouteSeed(
        basket_id="synthetic-history-route",
        origin_key=(2, 11),
        sale_key=(1, 10),
        commodity_keys=("syntheticrare",),
        purchase_event_ids=(1001,),
        sale_event_ids=(1002,),
        last_sale_at=AT,
    )


def _history(engine, seed=None, revision=7):
    return engine.rare_circuit_plan(
        1,
        request=("synthetic-history-route", revision),
        context_stamp=engine.rare_circuit_context_stamp,
        history_seed=seed or _seed(),
        history_revision=revision,
    )


def test_history_result_has_its_own_namespace_and_leaves_automatic_packet_exact(owner):
    engine, _settings, _requests = _prepare(owner)
    before = _read(engine)
    assert before["plan"]["proposals"]
    seed = _seed()
    received = _history(engine, seed)
    assert received["history_revision"] == 7 and received["history_draft"]["kind"] == "history_route"
    assert "plan" not in received and "history_draft" not in before and "history_revision" not in before
    assert received["context_stamp"] == before["context_stamp"]
    assert received["semantic_key"] == before["semantic_key"] and received["source_mode"] == "session"
    assert (
        received["fleet"] == before["fleet"] and received["market_selection_stamp"] == before["market_selection_stamp"]
    )
    assert rare_circuits._typed_fact_key(_read(engine)) == rare_circuits._typed_fact_key(before)
    assert seed == _seed()


def test_history_read_waits_for_the_real_writer_commit_before_its_snapshot(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    writer = Writer(settings.db_path, flush_interval=60)
    entered = Event()
    original = rare_ship_plan.load_history_draft
    captures = []
    previous_writer = engine.writer
    assert previous_writer is None

    def update_price(connection):
        connection.execute("UPDATE market_observations SET sell_price=777 WHERE market_id=10 AND is_latest=1")
        entered.set()

    def received_after_commit(connection, *args, **kwargs):
        assert connection.in_transaction
        captures.append(
            connection.execute("SELECT sell_price FROM market_observations WHERE market_id=10").fetchone()[0]
        )
        return original(connection, *args, **kwargs)

    writer.start()
    try:
        assert writer.wait_ready(3) and writer.startup_error is None
        receipt = writer.submit_receipt(update_price)
        assert receipt.accepted and entered.wait(3) and not receipt.committed
        reader = db.connect_readonly(settings.db_path)
        try:
            assert reader.execute("SELECT sell_price FROM market_observations WHERE market_id=10").fetchone()[0] == 500
        finally:
            reader.close()
        engine.writer = writer
        monkeypatch.setattr(rare_ship_plan, "load_history_draft", received_after_commit)
        result = _history(engine)
        assert result["history_draft"]["kind"] == "history_route"
        assert captures == [777] and receipt.committed and receipt.wait(0)
    finally:
        engine.writer = previous_writer
        writer.stop(5)
        assert not writer.is_alive()


def test_history_read_refuses_a_stopped_writer_before_opening_any_reader(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    writer = Writer(settings.db_path)
    previous_writer = engine.writer
    assert previous_writer is None
    writer.start()
    try:
        assert writer.wait_ready(3) and writer.startup_error is None
        writer.stop(5)
        assert not writer.is_alive()
        engine.writer = writer
        monkeypatch.setattr(engine, "_read", lambda: pytest.fail("Uncommitted history opened its reader"))
        with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged, match="commit is pending"):
            _history(engine)
    finally:
        engine.writer = previous_writer
        if writer.is_alive():
            writer.stop(5)
        assert not writer.is_alive()


def test_committed_wal_change_during_history_read_cannot_be_admitted(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    original = rare_ship_plan.load_history_draft
    snapshots = []

    def committed_during_read(connection, *args, **kwargs):
        assert connection.in_transaction
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        value = original(connection, *args, **kwargs)
        writer = db.connect(settings.db_path)
        try:
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE market_observations SET sell_price=501 WHERE market_id=10 AND is_latest=1")
            writer.execute("COMMIT")
            assert writer.execute("SELECT sell_price FROM market_observations WHERE market_id=10").fetchone()[0] == 501
        finally:
            writer.close()
        snapshots.append(
            connection.execute("SELECT sell_price FROM market_observations WHERE market_id=10").fetchone()[0]
        )
        return value

    monkeypatch.setattr(rare_ship_plan, "load_history_draft", committed_during_read)
    with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged, match="evidence changed"):
        _history(engine)
    assert snapshots == [500]
    reader = db.connect_readonly(settings.db_path)
    try:
        assert reader.execute("SELECT sell_price FROM market_observations WHERE market_id=10").fetchone()[0] == 501
    finally:
        reader.close()


def test_pending_role_history_refuses_before_sql_and_never_falls_back_to_session(owner, monkeypatch):
    engine, _settings, _requests = _prepare(owner)
    _store(engine, document())
    engine.select_rare_plan_source("role")
    before = engine.rare_circuit_context_stamp
    engine._role_inputs_changed("synthetic unreceived role")
    assert engine.rare_circuit_semantic_key is None and engine.rare_plan_source == "role"
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("A pending role opened a history reader"))
    monkeypatch.setattr(
        fleet, "load", lambda *_args, **_kwargs: pytest.fail("A pending role adopted the session fleet")
    )
    with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged, match="pending"):
        _history(engine)
    with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged, match="changed before reading"):
        engine.rare_circuit_plan(
            1, request=("stale-role",), context_stamp=before, history_seed=_seed(), history_revision=7
        )


def test_unavailable_received_role_keeps_a_history_refusal_and_no_session_fleet(owner, monkeypatch):
    engine, _settings, _requests = _prepare(owner)
    engine._job_role_context()
    engine.select_rare_plan_source("role")
    assert engine.rare_circuit_semantic_key is not None
    monkeypatch.setattr(
        fleet, "load", lambda *_args, **_kwargs: pytest.fail("An unavailable role adopted session equipment")
    )
    monkeypatch.setattr(
        rare_ship_plan,
        "load_history_draft",
        lambda *_args, **_kwargs: pytest.fail("An unavailable role entered the market readmission"),
    )
    result = _history(engine)
    assert result["source_mode"] == "role" and result["fleet"] is None and "plan" not in result
    assert result["history_draft"]["status"] == "unavailable"
    assert result["history_draft"]["source_context"]["source_kind"] == "role"
    assert result["history_revision"] == 7


def test_source_aba_inside_the_real_history_reader_revokes_its_response(owner, monkeypatch):
    engine, _settings, _requests = _prepare(owner)
    before, semantic = engine.rare_circuit_context_stamp, engine.rare_circuit_semantic_key
    original = rare_ship_plan.load_history_draft
    calls = []

    def source_changed(connection, *args, **kwargs):
        result = original(connection, *args, **kwargs)
        engine.select_rare_plan_source("role")
        engine.select_rare_plan_source("session")
        calls.append(True)
        return result

    monkeypatch.setattr(rare_ship_plan, "load_history_draft", source_changed)
    with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged, match="changed"):
        _history(engine)
    assert calls == [True] and engine.rare_circuit_semantic_key == semantic
    assert engine.rare_circuit_context_stamp != before and engine.rare_plan_source == "session"
