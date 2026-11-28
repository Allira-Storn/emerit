# SPDX-License-Identifier: GPL-3.0-or-later
"""Native fleet advice has its own coherent reader and admission boundary."""

import pytest

from emerit import fleet, rare_ship_plan, ship_role_reader
from emerit.app import engine as engine_module
from emerit.storage import db, repo
from tests.test_rare_circuit_reader import _prepare
from tests.test_ship_roles_engine import owner as owner


def read(engine, stamp=None):
    return engine.advice_fleet(
        request=("synthetic-fleet", 1),
        context_stamp=engine.advice_fleet_context_stamp if stamp is None else stamp,
    )


def test_fleet_reads_without_system_markets_or_a_valid_role_and_keeps_real_selection(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    conn = db.connect(settings.db_path)
    try:
        repo.set_meta(conn, ship_role_reader.META_KEY, "{bad")
    finally:
        conn.close()
    engine._job_role_context()
    engine.select_rare_plan_source("role")
    statements = []
    original = engine._read

    def connection():
        reader = original()
        reader.set_trace_callback(statements.append)
        return reader

    monkeypatch.setattr(engine, "_read", connection)
    monkeypatch.setattr(engine, "guide", lambda *_args, **_kwargs: pytest.fail("Fleet advice called guide"))
    monkeypatch.setattr(rare_ship_plan, "load", lambda *_args, **_kwargs: pytest.fail("Fleet advice called markets"))
    result = read(engine)
    assert result["fleet"]["selected"]["status"] == "received"
    assert result["fleet"]["selected"]["capacity"] == 20
    assert result["context_stamp"] == engine.advice_fleet_context_stamp
    assert result["database_generation"] == engine._role_database_revision
    assert result["computed_at"]
    assert not any(
        "ui:ship_roles" in sql or "market_observations" in sql or "FROM stations" in sql for sql in statements
    )


def test_stamp_is_ram_only_and_independent_of_roles_source_and_cargo(owner, monkeypatch):
    engine, _settings, _requests = _prepare(owner)
    stamp = engine.advice_fleet_context_stamp
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("RAM fleet stamp opened SQLite"))
    monkeypatch.setattr(engine, "clock", lambda: pytest.fail("RAM fleet stamp read a clock"))
    engine.select_rare_plan_source("role")
    engine._role_inputs_changed("synthetic role pending")
    engine._rare_source_revision += 1
    assert engine.advice_fleet_context_stamp == stamp


def test_committed_inventory_revision_and_selection_aba_close_old_admission(owner):
    engine, _settings, _requests = _prepare(owner)
    stamp = engine.advice_fleet_context_stamp
    key = read(engine)["fleet"]["selected"]["selection_key"]
    engine.select_estimate_ship(tuple(key))
    engine.select_estimate_ship(None)
    assert engine.advice_fleet_context_stamp != stamp
    with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged, match="before reading"):
        read(engine, stamp)
    before = engine.advice_fleet_context_stamp
    engine._fleet_revision += 1
    assert engine.advice_fleet_context_stamp != before


def test_unrelated_commit_after_release_keeps_dated_inventory_and_closes_reader(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    original = engine._read
    closed = []

    class Reader:
        def __init__(self):
            self.connection = original()

        def execute(self, sql, *args):
            result = self.connection.execute(sql, *args)
            if sql == "RELEASE advice_fleet_inputs":
                writer = db.connect(settings.db_path)
                try:
                    writer.execute("BEGIN IMMEDIATE")
                    repo.set_meta(writer, "synthetic:commit", "done")
                    writer.execute("COMMIT")
                finally:
                    writer.close()
            return result

        def close(self):
            closed.append(True)
            self.connection.close()

        def __getattr__(self, name):
            return getattr(self.connection, name)

    monkeypatch.setattr(engine, "_read", Reader)
    result = read(engine)
    assert result["fleet"]["selected"]["capacity"] == 20
    assert closed == [True]


def test_selection_or_database_generation_change_during_read_cannot_be_admitted(owner, monkeypatch):
    engine, _settings, _requests = _prepare(owner)
    original = fleet.load

    def changed(*args, **kwargs):
        result = original(*args, **kwargs)
        engine._role_database_revision += 1
        return result

    monkeypatch.setattr(fleet, "load", changed)
    with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged, match="before admission"):
        read(engine)


def test_refused_fleet_selection_is_not_replaced_by_the_current_ship(owner):
    engine, _settings, _requests = _prepare(owner)
    current = read(engine)["fleet"]["selected"]["selection_key"]
    engine.select_estimate_ship((current[0], current[1], 999, current[3]))
    result = read(engine)
    assert result["fleet"]["selected"]["status"] != "received"
