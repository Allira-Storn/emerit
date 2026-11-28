"""Synthetic, bounded PP impact and actual Writer/terminal witnesses."""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from emerit import rare_eddn_watch
from emerit import rare_pp_impact as impact_module
from emerit.app.engine import AppEngine
from emerit.records import PPObservation, StationSighting
from emerit.storage import repo, schema
from emerit.storage.writer import Writer

NOW = datetime(2026, 11, 4, 18, tzinfo=UTC)
OLD = "2026-11-04T17:00:00Z"
NEW = "2026-11-04T17:30:00Z"


def observation(at=NEW, **changes):
    return replace(
        PPObservation(
            1, "Target", at, at, "eddn", "FSDJump", "Arissa Lavigny-Duval", "Fortified", ["Arissa Lavigny-Duval"]
        ),
        **changes,
    )


def operations(at=NEW, **changes):
    return [
        (repo.upsert_system, (1, "Target", 1.0, 2.0, 3.0, at)),
        (repo.record_pp_observation, (observation(at, **changes),)),
    ]


def transact(conn, ops):
    conn.execute("BEGIN IMMEDIATE")
    try:
        repo.apply_many(conn, ops)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def apply(conn, ops):
    impact = impact_module.PpBatchImpact(NOW)
    conn.execute("BEGIN IMMEDIATE")
    try:
        impact_module.apply_pp_batch(conn, ops, impact)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return impact


@pytest.fixture
def connection():
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.row_factory = sqlite3.Row
    schema.initialize(conn)
    transact(conn, operations(OLD))
    yield conn
    conn.close()


def station(at=OLD, **changes):
    return replace(
        StationSighting(20, 2, "Supplier", "Port", "Coriolis", None, 50.0, None, None, False, False, at, "eddn", "L"),
        **changes,
    )


def shell(writer):
    """Use only the real Engine terminal method; no Engine/Main constructor."""
    engine = AppEngine.__new__(AppEngine)
    engine._collection_lock = threading.Lock()
    engine._rare_notifier_lock = threading.Lock()
    engine._rare_source_lock = threading.Lock()
    engine._rare_eddn_watch = rare_eddn_watch.Registry()
    engine.stop_event = threading.Event()
    engine._rare_eddn_notifier = object()
    engine._rare_eddn_notify_event = threading.Event()
    engine._rare_eddn_failed = False
    engine._rare_eddn_pending = engine._rare_eddn_epoch = engine._rare_source_revision = 0
    engine._rare_plan_source = "session"
    engine._rare_personal_failed = False
    engine._rare_personal_failed_batches = set()
    engine._rare_personal_pending = 0
    engine._rare_personal_needs_derive = False
    engine.writer = writer
    return engine


@pytest.mark.parametrize("state", ["pending", "failed", "failed_batch", "needs_derive"])
def test_action_admission_keeps_personal_fence_after_eddn_settles(state):
    engine = shell(object())
    stamp = ((0, 0, False),)
    assert engine.rare_eddn_action_admitted(stamp)
    if state == "pending":
        engine._rare_personal_pending = 1
    elif state == "failed":
        engine._rare_personal_failed = True
    elif state == "failed_batch":
        engine._rare_personal_failed_batches.add(object())
    else:
        engine._rare_personal_needs_derive = True
    assert not engine.rare_eddn_action_admitted(stamp)


def test_confirmation_really_writes_without_refreshing_business_identity(connection):
    box = apply(connection, operations(control_progress=0.9, reinforcement=50))
    row = connection.execute(
        "SELECT last_seen_at,pp_observed_at,reinforcement FROM systems WHERE system_address=1"
    ).fetchone()
    assert tuple(row) == (NEW, NEW, 50)
    assert box.state == impact_module.UNCHANGED and box.unchanged


@pytest.mark.parametrize(
    "change",
    [
        {"powerplay_state": "Unoccupied"},
        {"controlling_power": "Edmund Mahon"},
        {"powers": ["Edmund Mahon"]},
        {"conflict_progress": [{"Power": "Edmund Mahon"}]},
    ],
)
def test_eligibility_fields_invalidate_even_confirmed_kind(connection, change):
    assert apply(connection, operations(**change)).state == impact_module.CHANGED


def test_distant_coordinates_are_not_ignored(connection):
    transact(connection, [(repo.upsert_system, (2, "Supplier", 10.0, 0.0, 0.0, OLD))])
    assert (
        apply(connection, [*operations(), (repo.upsert_system, (2, "Supplier", 20.0, 0.0, 0.0, NEW))]).state
        == impact_module.CHANGED
    )


@pytest.mark.parametrize(
    "change",
    [
        {"max_pad": "S"},
        {"is_carrier": True},
        {"system_address": 3},
        {"station_name": "Other"},
        {"dist_from_star_ls": 100.0},
    ],
)
def test_distant_station_material_changes_invalidate(connection, change):
    transact(
        connection, [(repo.upsert_system, (2, "Supplier", 10.0, 0.0, 0.0, OLD)), (repo.upsert_station, (station(),))]
    )
    box = apply(connection, [*operations(), (repo.upsert_station, (station(NEW, **change),))])
    assert box.state == impact_module.CHANGED


def test_station_confirmation_keeps_provenance_in_database_but_status_date_is_material(connection):
    transact(
        connection,
        [
            (repo.upsert_system, (2, "Supplier", 10.0, 0.0, 0.0, OLD)),
            (repo.upsert_station, (station(),)),
            (repo.set_station_status, (20, None, OLD)),
        ],
    )
    box = apply(connection, [*operations(), (repo.upsert_station, (station(NEW),))])
    assert box.unchanged
    assert connection.execute("SELECT last_seen_at FROM stations WHERE market_id=20").fetchone()[0] == NEW
    assert apply(connection, [*operations(), (repo.set_station_status, (20, None, NEW))]).state == impact_module.CHANGED


@pytest.mark.parametrize("at", ["", "invalid", "2026-11-04T19:00:00Z", "2026-11-04T17:00:00"])
def test_unknown_or_future_confirmation_never_proves_equivalence(connection, at):
    connection.execute("BEGIN IMMEDIATE")
    connection.execute("UPDATE systems SET last_seen_at=? WHERE system_address=1", (at,))
    connection.execute("COMMIT")
    assert apply(connection, operations()).state == impact_module.UNKNOWN


def test_future_microsecond_is_not_rounded_into_known_time(connection):
    ops = operations("2026-11-04T18:00:00.000001Z")
    assert apply(connection, ops).state == impact_module.UNKNOWN


@pytest.mark.parametrize(
    "extra",
    [
        [(repo.set_meta, ("synthetic:impact", "written"))],
        [(repo.upsert_system, (i, "Extra", 0, 0, 0, OLD)) for i in range(2, 7)],
        [(repo.set_station_status, (i, None, OLD)) for i in range(20, 29)],
        [(repo.record_pp_observation, (observation(),))],
    ],
)
def test_unknown_scope_still_executes_original_operations(connection, extra):
    box = apply(connection, [*operations(), *extra])
    assert box.state == impact_module.UNKNOWN and not box.unchanged
    assert connection.execute("SELECT pp_observed_at FROM systems WHERE system_address=1").fetchone()[0] == NEW
    if extra[0][0] is repo.set_meta:
        assert repo.get_meta(connection, "synthetic:impact") == "written"


def test_oversized_argument_falls_back_without_encoding_unbounded_text(connection):
    huge = "x" * (impact_module.MAX_PHASE_BYTES + 1)
    box = apply(connection, [*operations(), (repo.upsert_system, (2, huge, 0, 0, 0, OLD))])
    assert box.state == impact_module.UNKNOWN
    assert connection.execute("SELECT length(name) FROM systems WHERE system_address=2").fetchone()[0] == len(huge)


def test_dictionary_bound_keeps_original_write(connection, monkeypatch):
    monkeypatch.setattr(impact_module, "MAX_NODES", 12)
    extra = (
        repo.set_system_factions,
        (1, [{"name": "Faction", "active": [], "pending": [], "recovering": []}], OLD, "eddn"),
    )
    assert apply(connection, [*operations(), extra]).state == impact_module.UNKNOWN
    assert connection.execute("SELECT COUNT(*) FROM system_factions").fetchone()[0] == 1


def test_same_projection_cannot_be_replayed_as_a_fresh_box(connection):
    box = apply(connection, operations())
    engine = shell(object())
    terminal = engine._rare_eddn_begin(engine.writer, impact=box)
    terminal(True)
    assert engine._rare_source_revision == 1 and not box.unchanged


def test_detached_batch_binds_projection_and_actual_writes(connection, monkeypatch):
    ops = operations()
    original = ops[-1][1][0]
    real = repo.apply_many

    def changing_alias(conn, received):
        original.powerplay_state = "Unoccupied"
        return real(conn, received)

    monkeypatch.setattr(repo, "apply_many", changing_alias)
    assert apply(connection, ops).unchanged
    assert original.powerplay_state == "Unoccupied"
    assert connection.execute("SELECT powerplay_state FROM systems WHERE system_address=1").fetchone()[0] == "Fortified"


def test_business_sql_failure_is_not_hidden(connection):
    box = impact_module.PpBatchImpact(NOW)
    connection.execute("BEGIN IMMEDIATE")
    with pytest.raises(sqlite3.Error):
        impact_module.apply_pp_batch(
            connection, [(lambda conn: conn.execute("INSERT INTO table_that_does_not_exist VALUES(1)"), ())], box
        )
    connection.execute("ROLLBACK")
    assert not box.unchanged


def test_projection_sql_failure_preserves_the_error_and_stops_writes(connection, monkeypatch):
    box = impact_module.PpBatchImpact(NOW)

    def unavailable(*_args):
        raise sqlite3.OperationalError("synthetic SQLite interruption")

    monkeypatch.setattr(impact_module, "_project", unavailable)
    connection.execute("BEGIN IMMEDIATE")
    with pytest.raises(sqlite3.OperationalError, match="synthetic SQLite interruption"):
        impact_module.apply_pp_batch(connection, operations(), box)
    connection.execute("ROLLBACK")
    assert not box.unchanged
    assert connection.execute("SELECT pp_observed_at FROM systems WHERE system_address=1").fetchone()[0] == OLD


def test_actual_writer_commit_and_engine_terminal_preserve_fence_and_detect_aba(tmp_path):
    path = tmp_path / "synthetic.sqlite3"
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    schema.initialize(conn)
    transact(conn, operations(OLD))
    conn.close()
    writer = Writer(path, batch_size=1, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(5) and writer.startup_error is None
    engine = shell(writer)

    def submit(ops):
        box = impact_module.PpBatchImpact(NOW)
        before = engine._rare_eddn_epoch
        terminal = engine._rare_eddn_begin(writer, impact=box)
        assert terminal is not None and engine.rare_eddn_state == "pending"
        assert not engine.rare_eddn_action_admitted(((before, 0, False),))
        receipt = writer.submit_receipt(impact_module.apply_pp_batch, ops, box, timeout=1, on_terminal=terminal)
        assert receipt.accepted and receipt.wait(5) and engine.rare_eddn_state == "ready"
        return box

    try:
        assert submit(operations()).unchanged and engine._rare_source_revision == 0
        assert submit(operations(powerplay_state="Unoccupied")).state == impact_module.CHANGED
        assert submit(operations()).state == impact_module.CHANGED
        assert engine._rare_source_revision == 2
        assert submit([*operations(), (repo.set_meta, ("synthetic:key", "yes"))]).state == impact_module.UNKNOWN
        assert engine._rare_source_revision == 3 and writer.failures == 0
    finally:
        writer.stop(timeout=5)
        assert not writer.is_alive()


@pytest.mark.parametrize("outcome", [False, None])
def test_rollback_and_unknown_terminal_never_use_unsettled_equivalence(outcome):
    engine = shell(object())
    terminal = engine._rare_eddn_begin(engine.writer, impact=impact_module.PpBatchImpact(NOW))
    terminal(outcome)
    assert engine._rare_source_revision == 0
    assert engine.rare_eddn_state == ("ready" if outcome is False else "error")
