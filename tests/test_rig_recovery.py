# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""A declared recovery suppresses only current estimates, never historical harvests."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import UTC, datetime, timedelta

import pytest

from emerit import ground
from emerit.app.engine import AppEngine
from emerit.journal.status import SurfaceStatus
from emerit.powerplay import iso_utc
from emerit.storage import repo

NOW = datetime(2026, 10, 7, 12, 10, tzinfo=UTC)
LAUNCH = "2026-10-07T12:00:00Z"
HARVEST = "2026-10-07T12:02:00Z"


def _feed_sortie(engine: AppEngine, launch: str = LAUNCH) -> None:
    engine.live.feed_events(
        [
            {"timestamp": launch, "event": "Location", "SystemAddress": 42, "StarSystem": "Fixture", "Docked": False},
            {"timestamp": launch, "event": "LaunchSRV", "SRVType": "mev_rhino", "ID": 1},
        ]
    )


def _sample(conn: sqlite3.Connection, at: str = HARVEST, longitude: float = 0.0) -> None:
    repo.insert_ground_sample(
        conn, at, "harvest", 42, "Fixture 1", 0.0, longitude, 1.0, 0.0, 6_000_000.0, "mev_rhino", "iridium", 16
    )


@pytest.fixture
def engine(conn, settings):
    app = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    status = SurfaceStatus(iso_utc(NOW), "Fixture 1", 0.0, 0.05, 1.0, 0.0, 6_000_000.0, "srv")
    app.surface_status = lambda: status
    _feed_sortie(app)
    yield app
    app.stop()


def test_empty_sortie_and_finished_sortie_never_report_rigs(conn, engine) -> None:
    assert engine.rig_range() is None
    assert not engine.rigs_recovered()
    assert not engine.mark_rigs_recovered()
    _sample(conn)
    with engine._rigs_lock:
        engine._rigs = None
    assert engine.rig_range() is not None
    engine.live.feed_events([{"timestamp": iso_utc(NOW), "event": "DockSRV"}])
    assert engine.rig_range() is None
    assert not engine.mark_rigs_recovered()


def test_recovery_keeps_history_and_survives_restart(conn, settings, engine) -> None:
    _sample(conn)
    before = [dict(row) for row in repo.ground_samples(conn, 42)]
    assert engine.rig_range().level == "alert"
    events = []
    engine.subscribe(lambda kind, payload: events.append((kind, payload)))
    assert engine.mark_rigs_recovered()
    assert engine.rig_range() is None and engine.rigs_recovered()
    assert [dict(row) for row in repo.ground_samples(conn, 42)] == before
    assert any(kind == "ground" and payload.get("rig_recovery") for kind, payload in events)
    stored = json.loads(repo.get_meta(conn, ground.RIG_RECOVERY_META_KEY))
    assert stored == {"system_address": 42, "body": "Fixture 1", "launched_at": LAUNCH, "cutoff_at": iso_utc(NOW)}
    restarted = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    restarted.surface_status = engine.surface_status
    _feed_sortie(restarted)
    try:
        assert restarted.rig_range() is None and restarted.rigs_recovered()
        assert restarted.undo_rigs_recovered()
        assert restarted.rig_range() is not None and not restarted.rigs_recovered()
    finally:
        restarted.stop()


def test_later_harvest_restarts_only_new_positions(conn, engine) -> None:
    _sample(conn)
    assert engine.mark_rigs_recovered()
    _sample(conn, iso_utc(NOW), 0.01)  # Equal timestamps still belong to the declared recovery.
    _sample(conn, iso_utc(NOW + timedelta(seconds=1)), 0.049)
    with engine._rigs_lock:
        engine._rigs = None
    rigs = engine.rig_range()
    assert rigs is not None and rigs.rigs == 1 and rigs.level is None
    assert rigs.positions == ((0.0, 0.049),)
    assert not engine.rigs_recovered() and not engine.undo_rigs_recovered()
    state = engine.live.snapshot(NOW)
    state["vehicle"]["rigs"] = 6
    corrected = engine.with_rig_recovery(state)
    assert corrected["vehicle"]["rigs"] == 1
    assert state["vehicle"]["rigs"] == 6


def test_recovery_is_scoped_to_body_system_and_sortie(conn, engine) -> None:
    _sample(conn)
    assert engine.mark_rigs_recovered()
    scope = (42, "Fixture 1", LAUNCH)
    assert engine._rig_recovery_cutoff(conn, scope) == iso_utc(NOW)
    assert engine._rig_recovery_cutoff(conn, (43, "Fixture 1", LAUNCH)) is None
    assert engine._rig_recovery_cutoff(conn, (42, "Fixture 2", LAUNCH)) is None
    next_launch = iso_utc(NOW + timedelta(minutes=2))
    _feed_sortie(engine, next_launch)
    assert engine.rig_range() is None and not engine.rigs_recovered()
    _sample(conn, iso_utc(NOW + timedelta(minutes=3)))
    with engine._rigs_lock:
        engine._rigs = None
    assert engine.rig_range() is not None


def test_live_projection_forgets_lift_instructions_but_not_history(conn, engine) -> None:
    _sample(conn)
    state = engine.live.snapshot(NOW)
    state["vehicle"]["rigs"] = 6
    state["session"] = {"last_mining_at": HARVEST}
    assert engine.mark_rigs_recovered()
    result = engine.with_rig_recovery(state)
    assert result["vehicle"]["rigs"] == 0 and result["vehicle"]["rigs_recovered"]
    assert state["vehicle"]["rigs"] == 6 and "rigs_recovered" not in state["vehicle"]
    state["session"] = {"last_mining_at": iso_utc(NOW + timedelta(seconds=1))}
    result = engine.with_rig_recovery(state)
    assert result["vehicle"]["rigs"] is None and not result["vehicle"]["rigs_recovered"]
    # A missing location does not turn a later harvest into an assertion of zero deployed rigs.
    engine.surface_status = lambda: None
    assert engine.with_rig_recovery(state) == state


def test_queued_confirmation_does_not_hide_alert_before_commit(conn, engine) -> None:
    _sample(conn)
    engine.background_writes = True
    held, release = threading.Event(), threading.Event()

    def waiting(_conn):
        held.set()
        assert release.wait(5)

    engine._write("fixture", waiting)
    try:
        assert held.wait(5)
        assert engine.mark_rigs_recovered()
        assert engine.rig_range() is not None and not engine.rigs_recovered()
    finally:
        release.set()
    assert engine.flush_writes(5)
    assert engine.rig_range() is None and engine.rigs_recovered()


def test_failed_confirmation_preserves_alert(conn, engine, monkeypatch) -> None:
    _sample(conn)
    original = repo.set_meta

    def refuse(connection, key, value):
        if key == ground.RIG_RECOVERY_META_KEY:
            raise sqlite3.OperationalError("synthetic failure")
        original(connection, key, value)

    monkeypatch.setattr(repo, "set_meta", refuse)
    with pytest.raises(sqlite3.OperationalError, match="synthetic failure"):
        engine.mark_rigs_recovered()
    assert engine.rig_range() is not None and not engine.rigs_recovered()
    assert repo.get_meta(conn, ground.RIG_RECOVERY_META_KEY) is None


def test_queued_undo_waits_for_commit_and_cannot_restore_rigs_after_new_harvest(conn, engine) -> None:
    _sample(conn)
    assert engine.mark_rigs_recovered()
    engine.background_writes = True
    held, release = threading.Event(), threading.Event()

    def waiting(_conn):
        held.set()
        assert release.wait(5)

    engine._write("fixture", waiting)
    try:
        assert held.wait(5)
        assert engine.undo_rigs_recovered()
        assert engine.rig_range() is None and engine.rigs_recovered()
        # The journal can deliver the next harvest before its own database write has settled.
        engine.live.feed_events(
            [{"timestamp": iso_utc(NOW + timedelta(seconds=1)), "event": "MiningRefined", "Type": "iridium"}]
        )
    finally:
        release.set()
    assert engine.flush_writes(5)
    assert repo.get_meta(conn, ground.RIG_RECOVERY_META_KEY) is not None
    assert engine.rig_range() is None and not engine.rigs_recovered()
