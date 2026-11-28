# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
import sqlite3

import pytest

from emerit import seed
from emerit.storage import repo, schema


@pytest.fixture
def connection():
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    yield conn
    conn.close()


def at_v50(conn, monkeypatch):
    with monkeypatch.context() as old:
        old.setattr(schema, "SCHEMA_VERSION", 50)
        schema.initialize(conn)


def visit():
    row = dict.fromkeys(repo.VISIT_COLUMNS)
    row.update(
        visit_id=1,
        arrived_at="2026-01-01T00:00:00Z",
        last_event_at="2026-01-01T00:00:00Z",
        arrival_event="Location",
        res_classes="[]",
        res_drops=0,
        res_drop_list="[]",
        docked="[]",
        first_event_id=1,
        last_event_id=1,
    )
    return row


def session():
    row = dict.fromkeys(repo.SESSION_COLUMNS)
    row.pop("prospect_event_summary")
    row.update(
        session_id=2,
        visit_id=1,
        started_at="2026-01-01T00:00:00Z",
        ended_at="2026-01-01T01:00:00Z",
        end_reason="test",
        duration_s=3600,
        tons=1,
        refined="{}",
        prospected=1,
        prospect_summary="{}",
        prospectors=0,
        collectors=0,
        collections="{}",
        rigs="{}",
        ejected="{}",
    )
    return row


def test_v50_existing_sessions_get_null_and_migration_is_idempotent(connection, monkeypatch):
    conn = connection
    at_v50(conn, monkeypatch)
    conn.execute(
        "INSERT INTO system_visits (visit_id,arrived_at,last_event_at,arrival_event,res_classes,docked,"
        "first_event_id,last_event_id) VALUES (1,'a','b','Location','[]','[]',1,1)"
    )
    conn.execute(
        "INSERT INTO mining_sessions (session_id,visit_id,started_at,ended_at,end_reason,duration_s,tons,refined,"
        "prospect_summary) VALUES (2,1,'a','b','test',1,1,'{}','{}')"
    )
    with monkeypatch.context() as v51:
        v51.setattr(schema, "SCHEMA_VERSION", 51)
        schema.initialize(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 51
    col = {row[1]: tuple(row) for row in conn.execute("PRAGMA table_info(mining_sessions)")}
    assert col["prospect_event_summary"][2:5] == ("TEXT", 0, None)
    assert conn.execute("SELECT prospect_event_summary FROM mining_sessions").fetchone()[0] is None
    conn.execute("UPDATE mining_sessions SET prospect_event_summary = ?", ('{"observations":1}',))
    schema.migrate_v51(conn)
    schema.initialize(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION
    assert conn.execute("SELECT prospect_event_summary FROM mining_sessions").fetchone()[0] == '{"observations":1}'


def test_partial_v50_repair_keeps_existing_value(connection, monkeypatch):
    conn = connection
    at_v50(conn, monkeypatch)
    conn.execute("ALTER TABLE mining_sessions ADD COLUMN prospect_event_summary TEXT")
    conn.execute(
        "INSERT INTO system_visits (visit_id,arrived_at,last_event_at,arrival_event,res_classes,docked,"
        "first_event_id,last_event_id) VALUES (1,'a','b','Location','[]','[]',1,1)"
    )
    conn.execute(
        "INSERT INTO mining_sessions (session_id,visit_id,started_at,ended_at,end_reason,duration_s,tons,refined,"
        "prospect_summary,prospect_event_summary) VALUES (2,1,'a','b','test',1,1,'{}','{}','partial')"
    )
    schema.initialize(conn)
    assert (
        len([row for row in conn.execute("PRAGMA table_info(mining_sessions)") if row[1] == "prospect_event_summary"])
        == 1
    )
    assert conn.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION
    assert conn.execute("SELECT prospect_event_summary FROM mining_sessions").fetchone()[0] == "partial"


@pytest.mark.parametrize(
    "definition",
    [
        "prospect_event_summary INTEGER NOT NULL DEFAULT 0",
        "prospect_event_summary TEXT COLLATE NOCASE",
        "prospect_event_summary TEXT CHECK(length(prospect_event_summary) < 4)",
        "prospect_event_summary TEXT GENERATED ALWAYS AS (refined) VIRTUAL",
        "PROSPECT_EVENT_SUMMARY TEXT",
    ],
)
def test_partial_v50_noncanonical_column_is_refused_without_change(connection, monkeypatch, definition):
    at_v50(connection, monkeypatch)
    connection.execute(
        "INSERT INTO system_visits (visit_id,arrived_at,last_event_at,arrival_event,res_classes,docked,"
        "first_event_id,last_event_id) VALUES (1,'a','b','Location','[]','[]',1,1)"
    )
    connection.execute(
        "INSERT INTO mining_sessions (session_id,visit_id,started_at,ended_at,end_reason,duration_s,tons,refined,"
        "prospect_summary) VALUES (2,1,'a','b','test',1,1,'{}','{}')"
    )
    connection.execute(f"ALTER TABLE mining_sessions ADD COLUMN {definition}")
    before = connection.execute("SELECT sql FROM sqlite_master WHERE name='mining_sessions'").fetchone()[0]
    with pytest.raises(RuntimeError, match="Noncanonical prospect evidence"):
        schema.initialize(connection)
    assert connection.execute("PRAGMA user_version").fetchone()[0] == 50
    assert connection.execute("SELECT sql FROM sqlite_master WHERE name='mining_sessions'").fetchone()[0] == before
    assert connection.execute("SELECT session_id,refined FROM mining_sessions").fetchone()[:] == (2, "{}")
    assert not connection.in_transaction


def test_new_and_old_rows_round_trip_without_mutating_callers_and_reset(connection):
    conn = connection
    schema.initialize(conn)
    old = session()
    original = old.copy()
    conn.execute("BEGIN IMMEDIATE")
    repo.replace_derived(conn, [visit()], [old], [])
    conn.execute("COMMIT")
    assert old == original and "prospect_event_summary" not in old
    assert conn.execute("SELECT prospect_event_summary FROM mining_sessions").fetchone()[0] is None
    new = dict(old, prospect_event_summary='{"observations":1}')
    conn.execute("BEGIN IMMEDIATE")
    repo.replace_derived(conn, [visit()], [new], [])
    conn.execute("COMMIT")
    assert (
        conn.execute("SELECT prospect_event_summary FROM mining_sessions").fetchone()[0]
        == new["prospect_event_summary"]
    )
    conn.execute("BEGIN IMMEDIATE")
    repo.replace_derived(conn, [], [], [])
    conn.execute("COMMIT")
    assert conn.execute("SELECT COUNT(*) FROM mining_sessions").fetchone()[0] == 0
    schema.initialize(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION


def test_refuses_newer_version_without_downgrade(connection):
    conn = connection
    schema.initialize(conn)
    future = schema.SCHEMA_VERSION + 1
    conn.execute(f"PRAGMA user_version = {future}")
    with pytest.raises(RuntimeError):
        schema.initialize(conn)
    with pytest.raises(RuntimeError):
        schema.migrate_v51(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == future
    assert not conn.in_transaction


def test_fresh_schema_matches_seed_admission(connection):
    schema.initialize(connection)
    seed._admit_schema(connection)


def test_vehicle_launch_upgrade_preserves_old_rows_and_witnesses(connection, monkeypatch):
    conn = connection
    with monkeypatch.context() as old:
        old.setattr(schema, "SCHEMA_VERSION", 58)
        schema.initialize(conn)
    seed._admit_schema(conn)
    conn.execute(
        "INSERT INTO system_visits (visit_id,arrived_at,last_event_at,arrival_event,res_classes,docked,"
        "first_event_id,last_event_id) VALUES (1,'a','b','Location','[]','[]',1,1)"
    )
    conn.execute(
        "INSERT INTO mining_sessions (session_id,visit_id,started_at,ended_at,end_reason,duration_s,tons,refined,"
        "prospect_summary,vehicle) VALUES (2,1,'a','b','test',1,1,'{}','{}','mev_rhino')"
    )
    repo.set_meta(conn, "trials_state", "39|old")

    def launch_reading():
        return repo.mining_session_timings(conn, " WHERE s.session_id=?", (2,)).fetchone()["vehicle_launched_at"]

    assert launch_reading() == "a"
    schema.migrate_v59(conn)
    assert conn.execute("SELECT vehicle_launched_at FROM mining_sessions").fetchone()[0] is None
    assert launch_reading() == "a"
    repo.set_meta(conn, "trials_state", "40|current")
    assert launch_reading() is None
    row = session()
    row.pop("vehicle_launched_at", None)
    for expected in (None, "2026-01-01T00:00:00Z"):
        if expected:
            row["vehicle_launched_at"] = expected
        conn.execute("BEGIN IMMEDIATE")
        repo.replace_derived(conn, [visit()], [row], [])
        conn.execute("COMMIT")
        schema.migrate_v59(conn)
        assert conn.execute("SELECT vehicle_launched_at FROM mining_sessions").fetchone()[0] == expected
    seed._admit_schema(conn)


def test_vehicle_launch_upgrade_refuses_an_incompatible_column(connection, monkeypatch):
    conn = connection
    with monkeypatch.context() as old:
        old.setattr(schema, "SCHEMA_VERSION", 58)
        schema.initialize(conn)
    conn.execute("ALTER TABLE mining_sessions ADD COLUMN vehicle_launched_at TEXT COLLATE NOCASE")
    with pytest.raises(RuntimeError, match="Noncanonical"):
        schema.migrate_v59(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 58 and not conn.in_transaction


def test_donation_overlap_upgrade_keeps_an_old_sale_and_can_resume(connection, monkeypatch):
    conn = connection
    with monkeypatch.context() as old:
        old.setattr(schema, "SCHEMA_VERSION", 59)
        schema.initialize(conn)
    conn.execute("INSERT INTO sales (sale_id,event_id,sold_at,commodity,tons,merits) VALUES (1,2,'a','tritium',5,81)")
    schema.migrate_v60(conn)
    assert tuple(conn.execute("SELECT merits,donation_overlap FROM sales").fetchone()) == (81, None)
    conn.execute("UPDATE sales SET merits=NULL,donation_overlap=1 WHERE sale_id=1")
    schema.migrate_v60(conn)
    assert tuple(conn.execute("SELECT merits,donation_overlap FROM sales").fetchone()) == (None, 1)
    seed._admit_schema(conn)


@pytest.mark.parametrize("definition", ["TEXT DEFAULT 'yes'", "INTEGER CHECK(donation_overlap IS NULL)"])
def test_donation_overlap_upgrade_refuses_incompatible_storage(connection, monkeypatch, definition):
    conn = connection
    with monkeypatch.context() as old:
        old.setattr(schema, "SCHEMA_VERSION", 59)
        schema.initialize(conn)
    conn.execute(f"ALTER TABLE sales ADD COLUMN donation_overlap {definition}")
    with pytest.raises(RuntimeError, match="Incompatible donation"):
        schema.migrate_v60(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 59 and not conn.in_transaction
