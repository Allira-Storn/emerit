# SPDX-License-Identifier: GPL-3.0-or-later
"""The real Engine supplies RAM cancellation without weakening admission."""

import sqlite3

import pytest

from emerit import rare_circuits, rare_ship_plan
from emerit.app import engine as engine_module
from emerit.storage import db
from tests.test_fleet import add, outfit
from tests.test_rare_circuit_reader import _read
from tests.test_rare_two_origin_basket_reader import sample
from tests.test_ship_roles_engine import owner as owner


def prepare(owner):
    engine, settings, requests = owner
    conn = db.connect(settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        sample(conn)
        conn.execute(
            "UPDATE systems SET controlling_power=?,powerplay_state='Fortified' WHERE system_address=1",
            (settings.power,),
        )
        conn.execute("COMMIT")
        rows = add(
            conn,
            [
                ("LoadGame", {"ShipID": 1}),
                ("GameModeChange", {"GameMode": "MainGame"}),
                ("Loadout", outfit(capacity=200)),
                ("Location", {"StarSystem": "Target", "SystemAddress": 1}),
                ("Cargo", {"Vessel": "Ship", "Count": 20, "Inventory": [{"Name": "gold", "Count": 20}]}),
            ],
        )
    finally:
        conn.close()
    engine.live.feed_rows(rows)
    engine._on_fleet_committed(rows)
    return engine, settings, requests


def test_real_worker_receives_one_tour_and_keeps_session_cargo_and_outbound_jobs(owner):
    engine, settings, requests = prepare(owner)
    before = tuple(requests)
    result = _read(engine)
    tour = result["plan"]["proposals"][0]["tour"]
    assert tour["quantity_total"] == 8 and tour["closing_load"] == 20
    assert [[leg["cargo_load"] for leg in order["legs"]] for order in tour["orders"]] == [[20, 24, 28]] * 2
    assert result["context_stamp"] == engine.rare_circuit_context_stamp
    assert tuple(requests) == before and not any(settings.journal_dir.iterdir())


@pytest.mark.parametrize("change", ["stop", "source_aba"])
def test_mid_pair_stop_or_full_stamp_aba_aborts_and_cleans_both_savepoints(owner, monkeypatch, change):
    engine, _settings, _requests = prepare(owner)
    original_core, original_read = rare_circuits.two_origin_basket, engine._read
    connections, trace = [], []

    def opened():
        conn = original_read()
        conn.set_trace_callback(trace.append)
        connections.append(conn)
        return conn

    def changed(*args, **kwargs):
        result = original_core(*args, **kwargs)
        if change == "stop":
            engine.stop_event.set()
        else:
            semantic = engine.rare_circuit_semantic_key
            engine.select_rare_plan_source("role")
            engine.select_rare_plan_source("session")
            assert engine.rare_circuit_semantic_key == semantic
        return result

    monkeypatch.setattr(engine, "_read", opened)
    monkeypatch.setattr(rare_circuits, "two_origin_basket", changed)
    with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged):
        _read(engine)
    assert any("RELEASE SAVEPOINT rare_ship_plan_read" in sql for sql in trace)
    assert any("RELEASE rare_circuit_inputs" in sql for sql in trace)
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connections[0].execute("SELECT 1")


def test_stop_before_reading_is_ram_only(owner, monkeypatch):
    engine, _settings, _requests = prepare(owner)
    engine.stop_event.set()
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("stop opened a database"))
    with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged):
        _read(engine)


def test_checkpoints_do_not_read_a_clock_or_open_another_database(owner, monkeypatch):
    engine, _settings, _requests = prepare(owner)
    original = rare_circuits.two_origin_basket

    def compute(*args, **kwargs):
        monkeypatch.setattr(engine, "clock", lambda: pytest.fail("checkpoint read a clock"))
        monkeypatch.setattr(engine, "_read", lambda: pytest.fail("checkpoint opened a database"))
        return original(*args, **kwargs)

    monkeypatch.setattr(rare_circuits, "two_origin_basket", compute)
    assert _read(engine)["plan"]["tour_coverage"]["tour_candidate_count"] == 1


def test_final_data_version_still_refuses_a_real_writer_after_tour_read(owner, monkeypatch):
    engine, settings, _requests = prepare(owner)
    original = rare_ship_plan.load

    def changed(conn, *args, **kwargs):
        result = original(conn, *args, **kwargs)
        writer = db.connect(settings.db_path)
        try:
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE market_observations SET sell_price=501 WHERE market_id=10")
            writer.execute("COMMIT")
        finally:
            writer.close()
        return result

    monkeypatch.setattr(rare_ship_plan, "load", changed)
    with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged, match="evidence changed"):
        _read(engine)
