# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Remote-loop work stays opt-in and independent of the native circuit."""

import sqlite3
import threading
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from threading import Event
from types import SimpleNamespace

import pytest

from emerit import rare_eddn_watch as watch
from emerit import rare_remote_search
from emerit.app import engine as engine_module
from emerit.eddn import listener as listener_module
from emerit.storage import db
from emerit.storage.writer import Writer
from tests.test_rare_circuit_reader import _prepare
from tests.test_rare_eddn_data_guard_20261105 import packet, power_packet
from tests.test_rare_role_reader import document
from tests.test_ship_roles_engine import NOW, Frozen, _store
from tests.test_ship_roles_engine import owner as owner


def read(engine, **options):
    return engine.rare_circuit_plan(
        1, request=("synthetic", 1, 7), context_stamp=engine.rare_circuit_context_stamp, **options
    )


def test_remote_is_opt_in_and_admitted_in_same_snapshot(owner, monkeypatch):
    engine, _settings, requests = _prepare(owner)
    initial_requests = tuple(requests)
    calls = []

    def fake(conn, rules, **kwargs):
        calls.append((conn.in_transaction, kwargs["departure_address"], kwargs["selected"]["status"]))
        kwargs["checkpoint"]()
        return {"status": "empty", "coverage": {"complete": False}, "synthetic": True}

    monkeypatch.setattr(rare_remote_search, "read", fake)
    native = read(engine)
    assert "remote_plan" not in native and calls == []
    result = read(engine, include_remote=True)
    assert calls == [(True, 1, "received")]
    assert result["plan"] == native["plan"]
    assert result["remote_plan"]["synthetic"] is True
    assert result["remote_plan"]["dated_snapshot"] is True
    assert result["remote_plan"]["actions_current"] is False
    assert result["remote_plan"]["coverage"]["complete"] is False
    assert result["remote_plan"]["at"] == result["computed_at"]
    assert tuple(requests) == initial_requests


def test_role_source_uses_the_admitted_role_without_fabricating_a_ship(owner, monkeypatch):
    engine, _settings, _requests = _prepare(owner)
    _store(engine, document())
    engine.select_rare_plan_source("role")
    calls = []

    def role_read(conn, _rules, **kwargs):
        role = kwargs["role_context"]
        calls.append((conn.in_transaction, kwargs["selected"], role.semantic_key))
        return {"status": "empty", "source_kind": "role", "role_identity": role.semantic_key, "ship_key": None}

    monkeypatch.setattr(rare_remote_search, "read", role_read)
    result = read(engine, include_remote=True)
    assert result["plan"]["proposals"]
    assert result["remote_plan"]["status"] == "empty"
    in_transaction, selected, identity = calls[0]
    assert in_transaction and identity == engine.rare_circuit_semantic_key[1]
    assert selected == {
        "status": "received",
        "source_kind": "role",
        "capacity": 200,
        "required_pad": "M",
        "role_identity": identity,
        "selection_key": None,
        "maximum_jump_range": None,
    }


def test_remote_role_mismatch_cannot_be_admitted(owner, monkeypatch):
    engine, _settings, _requests = _prepare(owner)
    _store(engine, document())
    engine.select_rare_plan_source("role")
    monkeypatch.setattr(
        rare_remote_search,
        "read",
        lambda *_args, **_kwargs: {"status": "empty", "source_kind": "role", "role_identity": ("other",)},
    )
    with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged):
        read(engine, include_remote=True)


def test_remote_role_aba_is_rejected_during_read(owner, monkeypatch):
    engine, _settings, _requests = _prepare(owner)
    _store(engine, document())
    engine.select_rare_plan_source("role")

    def changed(_conn, _rules, **kwargs):
        engine.select_rare_plan_source("session")
        engine.select_rare_plan_source("role")
        kwargs["checkpoint"]()
        pytest.fail("Obsolete role read passed its checkpoint")

    monkeypatch.setattr(rare_remote_search, "read", changed)
    with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged):
        read(engine, include_remote=True)


@pytest.mark.parametrize(
    ("exception", "reason"),
    [(sqlite3.OperationalError("synthetic"), "remote_read_failed"), (TimeoutError("synthetic"), "remote_deadline")],
)
def test_remote_failure_keeps_native_plan(owner, monkeypatch, exception, reason):
    engine, _settings, _requests = _prepare(owner)
    native = read(engine)["plan"]

    def fail(*_args, **_kwargs):
        raise exception

    monkeypatch.setattr(rare_remote_search, "read", fail)
    result = read(engine, include_remote=True)
    assert result["plan"] == native
    assert result["remote_plan"]["reasons"] == [reason]


def test_cancel_interrupts_sql_and_uninstalls_handler(owner, monkeypatch):
    engine, _settings, _requests = _prepare(owner)
    cancelled = Event()
    events = []
    original = engine._read

    class ConnectionProxy:
        def __init__(self, conn):
            self.conn = conn

        def __getattr__(self, name):
            return getattr(self.conn, name)

        def set_progress_handler(self, handler, count):
            events.append((handler is not None, count))
            self.conn.set_progress_handler(handler, count)

    monkeypatch.setattr(engine, "_read", lambda: ConnectionProxy(original()))

    def running(conn, _rules, **_kwargs):
        cancelled.set()
        conn.execute(
            "WITH RECURSIVE n(x) AS (VALUES(1) UNION ALL SELECT x+1 FROM n WHERE x<100000) SELECT sum(x) FROM n"
        ).fetchone()
        pytest.fail("SQLite was not interrupted")

    monkeypatch.setattr(rare_remote_search, "read", running)
    with pytest.raises(engine_module.RareReadCancelled):
        read(engine, include_remote=True, cancelled=cancelled.is_set)
    assert events == [(True, 1000), (False, 0)]


def test_deadline_interrupts_sql_without_losing_native_plan(owner, monkeypatch):
    engine, _settings, _requests = _prepare(owner)
    native = read(engine)["plan"]
    clock = [100.0]
    monkeypatch.setattr(engine_module, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    def running(conn, _rules, **_kwargs):
        conn.execute("SAVEPOINT synthetic_remote")
        try:
            clock[0] = 104.0
            conn.execute(
                "WITH RECURSIVE n(x) AS (VALUES(1) UNION ALL SELECT x+1 FROM n WHERE x<100000) SELECT sum(x) FROM n"
            ).fetchone()
            pytest.fail("SQLite was not interrupted")
        finally:
            conn.execute("RELEASE synthetic_remote")

    monkeypatch.setattr(rare_remote_search, "read", running)
    result = read(engine, include_remote=True)
    assert result["plan"] == native
    assert result["remote_plan"]["reasons"] == ["remote_deadline"]


def test_commit_during_remote_read_rejects_whole_packet(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)

    def changed(_conn, _rules, **_kwargs):
        writer = db.connect(settings.db_path)
        try:
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE market_observations SET sell_price=999 WHERE market_id=10")
            writer.execute("COMMIT")
        finally:
            writer.close()
        return {"status": "unavailable", "coverage": {"complete": False}}

    monkeypatch.setattr(rare_remote_search, "read", changed)
    with pytest.raises(engine_module.RareReadVersionChanged):
        read(engine, include_remote=True)


def remote_packet():
    def port(market, system):
        return {
            "port": {"market_id": market, "system_address": system},
            "quote": {"market_id": market, "obs_id": market, "commodity": "soontillrelics"},
        }

    origin, buyer, fallback = port(71, 1001), port(72, 1002), port(73, 1003)
    buyer["powerplay_guard"] = {"system_address": 1002}
    return {
        "status": "conditional",
        "purchase": fallback,
        "best": {
            "purchase": origin,
            "offer": buyer,
            "circuit": {"buy_port": origin["port"], "base": buyer["port"]},
        },
        "coverage": {"complete": False},
    }


@pytest.mark.parametrize("case", ["origin", "buyer", "fallback", "buyer_power", "unrelated"])
def test_remote_display_ports_guard_real_listener_and_writer(owner, monkeypatch, case):
    engine, settings, _ = _prepare(owner)
    monkeypatch.setattr(rare_remote_search, "read", lambda *_a, **_kw: remote_packet())
    monkeypatch.setattr(listener_module, "datetime", Frozen)
    settings = replace(settings, commodity_watchlist=None)
    writer = Writer(settings.db_path, batch_size=1, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    engine.writer = writer
    listener = listener_module.EddnListener(
        settings,
        writer,
        threading.Event(),
        rare_pp_begin=engine._rare_eddn_begin,
        rare_data_begin=engine._rare_eddn_data_begin,
    )
    try:
        assert read(engine, include_remote=True)["remote_plan"]["best"] is not None
        stamp = engine.rare_circuit_context_stamp
        if case == "buyer_power":
            listener.process_message(power_packet(NOW - timedelta(seconds=1), address=1002))
        else:
            market = {"origin": 71, "buyer": 72, "fallback": 73, "unrelated": 999}[case]
            listener.process_message(packet(NOW - timedelta(seconds=1), market=market))
        assert writer.barrier(10) and writer.failures == 0
        assert (engine.rare_circuit_context_stamp != stamp) is (case != "unrelated")
        assert not engine._rare_eddn_watch.global_watch
    finally:
        writer.stop(timeout=10)
        assert not writer.is_alive()
        engine.writer = None


@pytest.mark.parametrize("case", ["bad_buy", "bad_sale", "bad_pp", "bad_circuit"])
def test_contradictory_remote_identity_is_not_published(owner, monkeypatch, case):
    engine, _settings, _ = _prepare(owner)
    remote = deepcopy(remote_packet())
    if case == "bad_buy":
        remote["best"]["purchase"]["quote"]["market_id"] = 999
    elif case == "bad_sale":
        remote["best"]["offer"]["port"]["market_id"] = 999
    elif case == "bad_pp":
        remote["best"]["offer"]["powerplay_guard"]["system_address"] = 999
    else:
        remote["best"]["circuit"]["base"]["system_address"] = 999
    monkeypatch.setattr(rare_remote_search, "read", lambda *_a, **_kw: remote)
    result = read(engine, include_remote=True)["remote_plan"]
    assert result["status"] == "unavailable" and result["reasons"] == ["remote_read_failed"]


@pytest.mark.parametrize("has_purchase", [False, True])
def test_empty_or_purchase_only_scope_is_bounded(owner, monkeypatch, has_purchase):
    engine, _settings, _ = _prepare(owner)
    remote = remote_packet()
    remote.update(status="unavailable" if has_purchase else "empty", best=None)
    if not has_purchase:
        remote["purchase"] = None
    monkeypatch.setattr(rare_remote_search, "read", lambda *_a, **_kw: remote)
    result = read(engine, include_remote=True)["remote_plan"]
    assert result["status"] == remote["status"]
    from emerit.rare_eddn_watch import Scope

    ticket, promoted, _ = engine._rare_eddn_watch.reserve(Scope.receive(markets=(73,)))
    assert promoted is has_purchase
    engine._rare_eddn_watch.finish(ticket)
    assert not engine._rare_eddn_watch.global_watch


@pytest.mark.parametrize("timing", ["before_registration", "after_registration"])
def test_remote_market_commit_during_snapshot_rejects_packet(owner, monkeypatch, timing):
    engine, settings, _ = _prepare(owner)
    monkeypatch.setattr(listener_module, "datetime", Frozen)
    settings = replace(settings, commodity_watchlist=None)
    writer = Writer(settings.db_path, batch_size=1, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    engine.writer = writer
    listener = listener_module.EddnListener(
        settings, writer, threading.Event(), rare_data_begin=engine._rare_eddn_data_begin
    )

    def mutate():
        listener.process_message(packet(NOW - timedelta(seconds=1), market=71))
        assert writer.barrier(10) and writer.failures == 0

    def remote(*_a, **_kw):
        if timing == "before_registration":
            mutate()
        return remote_packet()

    register = engine._rare_register_dependencies

    def register_then_mutate(recorder, address):
        register(recorder, address)
        if timing == "after_registration" and 71 in recorder.freeze().markets:
            mutate()

    monkeypatch.setattr(rare_remote_search, "read", remote)
    monkeypatch.setattr(engine, "_rare_register_dependencies", register_then_mutate)
    try:
        with pytest.raises(
            (engine_module.RareReadVersionChanged, engine_module.candidate_engine.CandidateSelectionChanged)
        ):
            read(engine, include_remote=True)
    finally:
        writer.stop(timeout=10)
        assert not writer.is_alive()
        engine.writer = None


def test_pending_remote_market_is_promoted_at_snapshot_registration(owner, monkeypatch):
    engine, settings, _ = _prepare(owner)
    writer = Writer(settings.db_path)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    engine.writer = writer
    terminals = []

    def remote(*_a, **_kw):
        terminal = engine._rare_eddn_data_begin(writer, scope=watch.Scope.receive(markets=(71,)))
        assert terminal is not None and engine.rare_eddn_state == "ready"
        terminals.append(terminal)
        return remote_packet()

    monkeypatch.setattr(rare_remote_search, "read", remote)
    try:
        with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged) as failure:
            read(engine, include_remote=True)
        assert terminals, str(failure.value)
        assert engine.rare_eddn_state == "pending"
    finally:
        for terminal in terminals:
            terminal(False)
        writer.stop(timeout=10)
        assert not writer.is_alive()
        engine.writer = None
