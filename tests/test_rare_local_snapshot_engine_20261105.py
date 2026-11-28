"""Synthetic startup and takeover keep local market snapshots guarded."""

import json
import os
import threading
from dataclasses import replace

from emerit.app import engine as engine_module
from emerit.app import lock
from emerit.journal.market_snapshot import MarketSnapshotter
from emerit.storage import db
from emerit.storage.writer import Writer
from tests.conftest import market_json
from tests.test_ship_roles_engine import NOW, Frozen


def _setup(settings, monkeypatch):
    monkeypatch.setattr(engine_module, "datetime", Frozen)
    settings = replace(settings, jobs_enabled=False, offline_mode=True, update_check=False)
    settings.journal_dir.mkdir(parents=True, exist_ok=True)
    (settings.journal_dir / "Market.json").write_text(json.dumps(market_json()), encoding="utf-8")
    return settings


def _snapshot_count(settings):
    conn = db.connect(settings.db_path)
    try:
        return conn.execute("SELECT COUNT(*) FROM market_snapshots WHERE market_id=555").fetchone()[0]
    finally:
        conn.close()


def test_normal_startup_receives_present_snapshot_without_deadlock(settings, monkeypatch):
    settings = _setup(settings, monkeypatch)
    engine = engine_module.AppEngine(settings, enable_journal=True, enable_eddn=False, clock=lambda: NOW)
    engine.start()
    try:
        assert engine.collecting and engine.writer is not None and engine.writer.barrier(10)
        assert _snapshot_count(settings) == 1
        assert engine.rare_eddn_state == "ready"
        assert engine._rare_source_revision > 0
    finally:
        engine.stop()


def test_unexpected_reservation_exception_keeps_snapshot_and_closes_actions(settings, monkeypatch):
    settings = _setup(settings, monkeypatch)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    engine = engine_module.AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    writer = Writer(settings.db_path, batch_size=1, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    engine.writer = writer

    def failed_reservation(*_args, **_kwargs):
        raise RuntimeError("synthetic rare reservation failure")

    monkeypatch.setattr(engine, "_rare_eddn_data_begin", failed_reservation)
    try:
        stamp = engine.rare_circuit_context_stamp
        snapshotter = MarketSnapshotter(
            settings.journal_dir, writer, reserve_snapshot=engine._rare_local_snapshot_begin
        )
        assert snapshotter.capture("startup")
        assert writer.barrier(10) and writer.failures == 0
        assert _snapshot_count(settings) == 1
        assert engine.rare_eddn_state == "error" and not engine.rare_eddn_action_admitted(stamp)
        assert not engine.rare_eddn_action_admitted(engine.rare_circuit_context_stamp)
        assert engine._rare_local_snapshot_begin(Writer(settings.db_path)) is None
    finally:
        engine.stop()


def test_takeover_with_present_snapshot_and_simultaneous_stop_does_not_deadlock(settings, monkeypatch):
    settings = _setup(settings, monkeypatch)
    alive = {999999}
    monkeypatch.setattr(lock, "process_alive", lambda pid: pid in alive or pid == os.getpid())
    monkeypatch.setattr(engine_module, "TAKEOVER_SECONDS", 600)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    lock.write_heartbeat(settings.data_dir, "app", pid=999999, now=NOW)
    engine = engine_module.AppEngine(settings, enable_journal=True, enable_eddn=False, clock=lambda: NOW)
    engine.start()
    assert not engine.collecting
    original_capture = MarketSnapshotter.capture
    captured, release = threading.Event(), threading.Event()

    def hold_capture(self, *args, **kwargs):
        accepted = original_capture(self, *args, **kwargs)
        captured.set()
        assert release.wait(10)
        return accepted

    monkeypatch.setattr(MarketSnapshotter, "capture", hold_capture)
    alive.clear()
    takeover_result = []
    takeover = threading.Thread(target=lambda: takeover_result.append(engine.take_over_if_free()))
    stopping = threading.Thread(target=engine.stop)
    takeover.start()
    try:
        assert captured.wait(10)
        assert engine.writer is not None and engine.writer.barrier(10)
        assert _snapshot_count(settings) == 1
        stopping.start()
        assert engine.stop_event.wait(5)
    finally:
        release.set()
        takeover.join(15)
        if stopping.ident is not None:
            stopping.join(15)
        else:
            engine.stop()
    assert not takeover.is_alive() and not stopping.is_alive()
    assert takeover_result == [True]
    assert all(not thread.is_alive() for thread in engine.threads)
