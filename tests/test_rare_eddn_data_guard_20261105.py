"""Synthetic Engine/Writer contracts for non-PP rare-input mutations."""

import json
import threading
import zlib
from dataclasses import replace
from datetime import timedelta

import pytest

from emerit import candidates as candidate_engine
from emerit import rare_circuits, rare_ship_plan, ship_role_reader
from emerit import rare_eddn_watch as watch
from emerit.eddn import listener as listener_module
from emerit.eddn.normalize import SCHEMA_COMMODITY, SCHEMA_JOURNAL
from emerit.powerplay import iso_utc
from emerit.rare_plan_hint import NearbyHint, NearbyReference, OriginHint
from emerit.records import StationSighting
from emerit.storage import db, repo
from emerit.storage.writer import Writer
from tests.test_rare_circuit_reader import _prepare
from tests.test_ship_roles_engine import NOW, Frozen
from tests.test_ship_roles_engine import owner as owner


def register(engine, address=100, *, markets=(71,), extra_systems=()):
    recorder = watch.DependencyRecorder()
    recorder.target_system(address)
    for market in markets:
        recorder.market(market)
    for system in extra_systems:
        recorder.system(system)
    recorder.complete()
    engine._rare_register_dependencies(recorder, address)


def packet(at, *, market=71, price=200):
    return zlib.compress(
        json.dumps(
            {
                "$schemaRef": SCHEMA_COMMODITY,
                "header": {"gameversion": "4.4.1.1", "gatewayTimestamp": iso_utc(NOW)},
                "message": {
                    "timestamp": iso_utc(at),
                    "marketId": market,
                    "systemName": "Synthetic",
                    "stationName": "Synthetic Port",
                    "commodities": [{"name": "gold", "sellPrice": 100, "buyPrice": price, "demand": 3, "stock": 4}],
                },
            }
        ).encode("utf-8")
    )


def station_packet(at):
    return zlib.compress(
        json.dumps(
            {
                "$schemaRef": SCHEMA_JOURNAL,
                "header": {"gameversion": "4.4.1.1", "gatewayTimestamp": iso_utc(NOW)},
                "message": {
                    "event": "Docked",
                    "timestamp": iso_utc(at),
                    "StarSystem": "Synthetic",
                    "SystemAddress": 100,
                    "StarPos": [0.0, 0.0, 0.0],
                    "MarketID": 99,
                    "StationName": "New Port",
                    "StationType": "Coriolis",
                },
            }
        ).encode("utf-8")
    )


def power_packet(at, *, address=100, power="Arissa Lavigny-Duval", docked=False):
    message = {
        "event": "Location" if docked else "FSDJump",
        "timestamp": iso_utc(at),
        "StarSystem": "Synthetic",
        "SystemAddress": address,
        "StarPos": [0.0, 0.0, 0.0],
        "PowerplayState": "Fortified",
        "ControllingPower": power,
        "Powers": [power],
    }
    if docked:
        message.update(Docked=True, MarketID=71, StationName="Synthetic Port", StationType="Coriolis")
    return zlib.compress(
        json.dumps(
            {
                "$schemaRef": SCHEMA_JOURNAL,
                "header": {"gameversion": "4.4.1.1", "gatewayTimestamp": iso_utc(NOW)},
                "message": message,
            }
        ).encode("utf-8")
    )


def test_already_queued_market_is_promoted_before_snapshot_admission(owner):
    engine, settings, _ = owner
    writer = Writer(settings.db_path)
    engine.writer = writer
    try:
        before = engine.rare_circuit_context_stamp
        terminal = engine._rare_eddn_data_begin(writer, scope=watch.Scope.receive(markets=(71,)))
        assert terminal is not None and engine.rare_eddn_state == "ready"
        assert engine.rare_circuit_context_stamp == before
        register(engine)
        assert engine.rare_eddn_state == "pending"
        assert not engine.rare_eddn_action_admitted(before)
        terminal(False)
        terminal(True)
        assert engine.rare_eddn_state == "ready"
        assert engine.rare_circuit_context_stamp != before
        assert engine.rare_eddn_action_admitted(engine.rare_circuit_context_stamp)
    finally:
        engine.writer = None


def test_union_covers_both_sheets_and_retires_only_after_material_commit(owner):
    engine, settings, _ = owner
    writer = Writer(settings.db_path)
    engine.writer = writer
    try:
        register(engine, 100, markets=(71,))
        register(engine, 200, markets=(72,))
        before = engine.rare_circuit_semantic_key
        first = engine._rare_eddn_data_begin(writer, scope=watch.Scope.receive(markets=(71,)))
        second = engine._rare_eddn_data_begin(writer, scope=watch.Scope.receive(systems=(200,)))
        assert first is not None and second is not None and engine._rare_eddn_pending == 2
        first(True)
        assert engine.rare_eddn_state == "pending" and engine._rare_eddn_pending == 1
        second(False)
        assert engine.rare_eddn_state == "ready" and engine.rare_circuit_semantic_key != before
        stale_union = engine._rare_eddn_data_begin(writer, scope=watch.Scope.receive(markets=(72,)))
        assert stale_union is not None and engine.rare_eddn_state == "ready"
        stale_union(False)
    finally:
        engine.writer = None


def test_unknown_dependency_and_unknown_operation_fail_conservatively(owner):
    engine, settings, _ = owner
    writer = Writer(settings.db_path)
    engine.writer = writer
    try:
        recorder = watch.DependencyRecorder()
        recorder.target_system(101)
        recorder.complete()
        engine._rare_register_dependencies(recorder, 100)  # wrong target is not a complete scope
        first = engine._rare_eddn_data_begin(writer, scope=watch.Scope.receive(markets=(999,)))
        assert first is not None and engine.rare_eddn_state == "pending"
        first(False)
        second = engine._rare_eddn_data_begin(writer, scope=watch.Scope.receive(unknown=True))
        assert second is not None and engine.rare_eddn_state == "pending"
        second(None)
        assert engine.rare_eddn_state == "error"
    finally:
        engine.writer = None


def test_bounded_saturation_fails_closed_and_releases_each_real_ticket(owner):
    engine, settings, _ = owner
    writer = Writer(settings.db_path)
    engine.writer = writer
    engine._rare_eddn_watch = watch.Registry(max_reservations=1, max_overflow_reservations=1)
    try:
        first = engine._rare_eddn_data_begin(writer, scope=watch.Scope.receive(markets=(1,)))
        second = engine._rare_eddn_data_begin(writer, scope=watch.Scope.receive(markets=(2,)))
        third = engine._rare_eddn_data_begin(writer, scope=watch.Scope.receive(markets=(3,)))
        assert first is not None and second is not None and third is not None
        assert engine.rare_eddn_state == "error"
        third(True)
        assert engine.rare_eddn_state == "error"
        second(False)
        assert engine.rare_eddn_state == "error"
        first(False)
        assert engine.rare_eddn_state == "error"
    finally:
        engine.writer = None


@pytest.mark.parametrize("kind", ["commodity", "powerplay"])
def test_listener_keeps_eddn_after_watch_saturation(owner, monkeypatch, kind):
    engine, settings, _ = owner
    monkeypatch.setattr(listener_module, "datetime", Frozen)
    settings = replace(settings, commodity_watchlist=None)
    writer = Writer(settings.db_path, maxsize=10, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    engine.writer = writer
    engine._rare_eddn_watch = watch.Registry(max_reservations=1, max_overflow_reservations=1)
    listener = listener_module.EddnListener(
        settings, writer, threading.Event(), rare_data_begin=engine._rare_eddn_data_begin
    )
    try:
        first = engine._rare_eddn_data_begin(writer, scope=watch.Scope.receive(markets=(1,)))
        second = engine._rare_eddn_data_begin(writer, scope=watch.Scope.receive(markets=(2,)))
        assert first is not None and second is not None
        event = (
            packet(NOW - timedelta(seconds=1), market=3)
            if kind == "commodity"
            else power_packet(NOW - timedelta(seconds=1), address=3)
        )
        listener.process_message(event)
        assert writer.barrier(10) and writer.failures == 0
        assert listener.dropped_backpressure == 0 and listener.kept == 1
        assert engine.rare_eddn_state == "error"
        assert not engine.rare_eddn_action_admitted(engine.rare_circuit_context_stamp)
        conn = db.connect(settings.db_path)
        try:
            table = "market_observations" if kind == "commodity" else "pp_observations"
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 1
        finally:
            conn.close()
        second(False)
        first(False)
        assert engine.rare_eddn_state == "error"
    finally:
        writer.stop(timeout=10)
        assert not writer.is_alive()
        engine.writer = None


def test_writer_full_counts_drop_and_releases_only_its_market_guard(owner, monkeypatch):
    engine, settings, _ = owner
    monkeypatch.setattr(listener_module, "datetime", Frozen)
    settings = replace(settings, commodity_watchlist=None)
    writer = Writer(settings.db_path, maxsize=1)
    assert writer.submit_nowait(lambda _conn: None)
    engine.writer = writer
    listener = listener_module.EddnListener(
        settings, writer, threading.Event(), rare_data_begin=engine._rare_eddn_data_begin
    )
    try:
        register(engine)
        before, stamp = engine.rare_circuit_semantic_key, engine.rare_circuit_context_stamp
        listener.process_message(packet(NOW - timedelta(seconds=1)))
        assert listener.dropped_backpressure == 1 and listener.kept == 0 and writer.backlog == 1
        assert engine.rare_eddn_state == "ready" and engine.rare_circuit_semantic_key == before
        assert engine.rare_circuit_context_stamp != stamp
    finally:
        engine.writer = None


def test_unknown_generic_batch_is_guarded_but_still_written(owner):
    engine, settings, _ = owner
    writer = Writer(settings.db_path, batch_size=1, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    engine.writer = writer
    try:
        batch = watch.prepare_batch([(repo.set_meta, ("synthetic:unknown-operation", "written"))])
        assert batch.scope is not None and batch.scope.unknown
        terminal = engine._rare_eddn_data_begin(writer, scope=batch.scope)
        assert terminal is not None
        received = writer.submit_receipt(watch.apply_batch, batch, timeout=0, on_terminal=terminal)
        assert received.accepted and received.wait(10) and writer.barrier(10)
        conn = db.connect_readonly(settings.db_path)
        try:
            assert repo.get_meta(conn, "synthetic:unknown-operation") == "written"
        finally:
            conn.close()
    finally:
        writer.stop(timeout=10)
        assert not writer.is_alive()
        engine.writer = None


def test_real_writer_commodity_changes_invalidate_but_confirmations_do_not(owner, monkeypatch):
    engine, settings, _ = owner
    monkeypatch.setattr(listener_module, "datetime", Frozen)
    settings = replace(settings, commodity_watchlist=None)
    writer = Writer(settings.db_path, batch_size=1, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    engine.writer = writer
    listener = listener_module.EddnListener(
        settings, writer, threading.Event(), rare_data_begin=engine._rare_eddn_data_begin
    )
    try:
        register(engine)
        before = engine.rare_circuit_semantic_key
        listener.process_message(packet(NOW - timedelta(seconds=4)))
        assert writer.barrier(10) and writer.failures == 0
        assert engine.rare_circuit_semantic_key != before
        register(engine)
        before, stamp = engine.rare_circuit_semantic_key, engine.rare_circuit_context_stamp
        listener.process_message(packet(NOW - timedelta(seconds=3)))
        assert writer.barrier(10) and writer.failures == 0
        assert engine.rare_circuit_semantic_key == before
        assert engine.rare_circuit_context_stamp != stamp
        register(engine)
        before, stamp = engine.rare_circuit_semantic_key, engine.rare_circuit_context_stamp
        listener.process_message(packet(NOW - timedelta(seconds=2), market=999))
        assert writer.barrier(10) and writer.failures == 0
        assert engine.rare_circuit_semantic_key == before
        assert engine.rare_circuit_context_stamp == stamp
        listener.process_message(packet(NOW - timedelta(seconds=1), price=201))
        assert writer.barrier(10) and writer.failures == 0
        assert engine.rare_circuit_semantic_key != before
        assert listener.kept == 4
    finally:
        writer.stop(timeout=10)
        assert not writer.is_alive()
        engine.writer = None


def test_foreign_pp_commits_do_not_bounce_guard_but_target_change_does(owner, monkeypatch):
    engine, settings, _ = owner
    monkeypatch.setattr(listener_module, "datetime", Frozen)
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
        register(engine)
        before, stamp = engine.rare_circuit_semantic_key, engine.rare_circuit_context_stamp
        listener.process_message(power_packet(NOW - timedelta(seconds=3), address=999))
        assert writer.barrier(10) and writer.failures == 0
        assert engine.rare_circuit_context_stamp == stamp and engine.rare_circuit_semantic_key == before
        listener.process_message(power_packet(NOW - timedelta(seconds=2), address=999, power="Edmund Mahon"))
        assert writer.barrier(10) and writer.failures == 0
        assert engine.rare_circuit_context_stamp == stamp and engine.rare_circuit_semantic_key == before
        listener.process_message(power_packet(NOW - timedelta(seconds=1), address=100))
        assert writer.barrier(10) and writer.failures == 0
        assert engine.rare_circuit_context_stamp != stamp and engine.rare_circuit_semantic_key != before
        register(engine)
        before, stamp = engine.rare_circuit_semantic_key, engine.rare_circuit_context_stamp
        listener.process_message(power_packet(NOW, address=100))
        assert writer.barrier(10) and writer.failures == 0
        assert engine.rare_circuit_context_stamp != stamp and engine.rare_circuit_semantic_key == before
        assert listener.kept == 4
    finally:
        writer.stop(timeout=10)
        assert not writer.is_alive()
        engine.writer = None


def test_foreign_pp_burst_does_not_disturb_watched_calculation(owner, monkeypatch):
    engine, settings, _ = owner
    monkeypatch.setattr(listener_module, "datetime", Frozen)
    writer = Writer(settings.db_path, batch_size=5, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    engine.writer = writer
    listener = listener_module.EddnListener(
        settings, writer, threading.Event(), rare_data_begin=engine._rare_eddn_data_begin
    )
    try:
        register(engine)
        before, stamp = engine.rare_circuit_semantic_key, engine.rare_circuit_context_stamp
        for address in range(1000, 1020):
            listener.process_message(power_packet(NOW - timedelta(seconds=1), address=address))
        assert writer.barrier(10) and writer.failures == 0 and listener.kept == 20
        assert engine.rare_circuit_context_stamp == stamp and engine.rare_circuit_semantic_key == before
    finally:
        writer.stop(timeout=10)
        assert not writer.is_alive()
        engine.writer = None


def test_failed_rare_admission_keeps_collecting_market_and_pp_without_reopening_actions(owner, monkeypatch):
    engine, settings, _ = owner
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
        register(engine)
        stamp = engine.rare_circuit_context_stamp
        failed = engine._rare_eddn_data_begin(writer, scope=watch.Scope.receive(markets=(71,)))
        assert failed is not None
        failed(None)
        assert engine.rare_eddn_state == "error" and not engine.rare_eddn_action_admitted(stamp)
        listener.process_message(packet(NOW - timedelta(seconds=2), market=71, price=321))
        listener.process_message(power_packet(NOW - timedelta(seconds=1), address=100))
        assert writer.barrier(10) and writer.failures == 0
        assert listener.kept == 2 and listener.dropped_backpressure == 0
        conn = db.connect(settings.db_path)
        try:
            assert (
                conn.execute("SELECT buy_price FROM market_observations WHERE market_id=71 AND is_latest=1").fetchone()[
                    0
                ]
                == 321
            )
            assert conn.execute("SELECT COUNT(*) FROM pp_observations WHERE system_address=100").fetchone()[0] == 1
        finally:
            conn.close()
        assert engine.rare_eddn_state == "error" and not engine.rare_eddn_action_admitted(
            engine.rare_circuit_context_stamp
        )
        other_writer = Writer(settings.db_path)
        assert engine._rare_eddn_data_begin(other_writer, scope=watch.Scope.receive(markets=(71,))) is None
        assert engine._rare_eddn_begin(other_writer) is None
    finally:
        writer.stop(timeout=10)
        assert not writer.is_alive()
        engine.writer = None


def test_notifier_creation_failure_keeps_eddn_and_never_reopens_rare_actions(owner, monkeypatch):
    engine, settings, _ = owner
    monkeypatch.setattr(listener_module, "datetime", Frozen)
    settings = replace(settings, commodity_watchlist=None)
    writer = Writer(settings.db_path, batch_size=1, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    engine.writer = writer
    listener = listener_module.EddnListener(
        settings, writer, threading.Event(), rare_data_begin=engine._rare_eddn_data_begin
    )
    start = threading.Thread.start
    attempted = []

    def fail_only_notifier(thread):
        if thread.name == "emerit-rare-eddn":
            attempted.append(thread.name)
            raise RuntimeError("synthetic notifier startup failure")
        return start(thread)

    monkeypatch.setattr(threading.Thread, "start", fail_only_notifier)
    try:
        stamp = engine.rare_circuit_context_stamp
        listener.process_message(packet(NOW - timedelta(seconds=2), market=71, price=321))
        listener.process_message(packet(NOW - timedelta(seconds=1), market=72, price=322))
        assert writer.barrier(10) and writer.failures == 0
        assert listener.kept == 2 and listener.dropped_backpressure == 0 and len(attempted) == 1
        conn = db.connect(settings.db_path)
        try:
            assert (
                conn.execute("SELECT COUNT(*) FROM market_observations WHERE market_id IN (71,72)").fetchone()[0] == 2
            )
        finally:
            conn.close()
        assert engine.rare_eddn_state == "error" and not engine.rare_eddn_action_admitted(stamp)
        assert not engine.rare_eddn_action_admitted(engine.rare_circuit_context_stamp)
        engine.stop_event.set()
        assert engine._rare_eddn_listener_begin(writer, scope=watch.Scope.receive(markets=(71,))) is None
    finally:
        writer.stop(timeout=10)
        assert not writer.is_alive()
        engine.writer = None


@pytest.mark.parametrize("legacy", [False, True])
def test_stale_writer_is_refused_before_any_notifier_start(owner, monkeypatch, legacy):
    engine, settings, _ = owner
    writer = Writer(settings.db_path)
    stale = Writer(settings.db_path)
    engine.writer = writer
    starts = []

    def forbidden_start(_thread):
        starts.append(True)
        raise RuntimeError("synthetic notifier start failure")

    monkeypatch.setattr(threading.Thread, "start", forbidden_start)
    try:
        terminal = (
            engine._rare_eddn_begin(stale)
            if legacy
            else engine._rare_eddn_data_begin(stale, scope=watch.Scope.receive(markets=(71,)))
        )
        assert terminal is None and starts == [] and engine.rare_eddn_state == "ready"
        assert engine._rare_eddn_notifier is None
    finally:
        engine.writer = None


@pytest.mark.parametrize("outcome", ["replacement_failure", "replacement_success", "stop_failure"])
def test_writer_replacement_or_stop_during_notifier_start_does_not_fail_current_guard(owner, monkeypatch, outcome):
    engine, settings, _ = owner
    original = Writer(settings.db_path)
    replacement = Writer(settings.db_path)
    engine.writer = original
    entered, release = threading.Event(), threading.Event()
    original_start = threading.Thread.start
    results = []

    def delayed_start(thread):
        if thread.name != "emerit-rare-eddn":
            return original_start(thread)
        entered.set()
        assert release.wait(10)
        if outcome.endswith("failure"):
            raise RuntimeError("synthetic notifier start failure")
        return original_start(thread)

    monkeypatch.setattr(threading.Thread, "start", delayed_start)
    worker = threading.Thread(
        target=lambda: results.append(engine._rare_eddn_data_begin(original, scope=watch.Scope.receive(markets=(71,))))
    )
    worker.start()
    try:
        assert entered.wait(5)
        with engine._rare_source_lock:
            if outcome == "stop_failure":
                engine.stop_event.set()
            else:
                engine.writer = replacement
        release.set()
        worker.join(10)
        assert not worker.is_alive() and results == [None]
        assert engine.rare_eddn_state == "ready"
    finally:
        release.set()
        worker.join(10)
        with engine._rare_source_lock:
            engine.writer = None


def test_impact_claim_failure_keeps_eddn_and_never_reopens_rare_actions(owner, monkeypatch):
    engine, settings, _ = owner
    monkeypatch.setattr(listener_module, "datetime", Frozen)
    settings = replace(settings, commodity_watchlist=None)
    writer = Writer(settings.db_path, batch_size=1, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    engine.writer = writer
    listener = listener_module.EddnListener(
        settings, writer, threading.Event(), rare_data_begin=engine._rare_eddn_data_begin
    )

    def fail_claim(_self):
        raise RuntimeError("synthetic impact claim failure")

    monkeypatch.setattr(watch.CommodityImpact, "claim", fail_claim)
    try:
        stamp = engine.rare_circuit_context_stamp
        listener.process_message(packet(NOW - timedelta(seconds=1), market=71, price=321))
        assert writer.barrier(10) and writer.failures == 0
        assert listener.kept == 1 and listener.dropped_backpressure == 0
        conn = db.connect(settings.db_path)
        try:
            assert conn.execute("SELECT buy_price FROM market_observations WHERE market_id=71").fetchone()[0] == 321
        finally:
            conn.close()
        assert engine.rare_eddn_state == "error" and not engine.rare_eddn_action_admitted(stamp)
    finally:
        writer.stop(timeout=10)
        assert not writer.is_alive()
        engine.writer = None


@pytest.mark.parametrize("kind", ["commodity", "powerplay"])
def test_unexpected_reservation_exception_keeps_one_eddn_write(owner, monkeypatch, kind):
    engine, settings, _ = owner
    monkeypatch.setattr(listener_module, "datetime", Frozen)
    settings = replace(settings, commodity_watchlist=None)
    writer = Writer(settings.db_path, batch_size=1, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    engine.writer = writer

    def fail_reservation(*_args, **_kwargs):
        raise RuntimeError("synthetic unexpected reservation failure")

    monkeypatch.setattr(engine, "_rare_eddn_data_begin", fail_reservation)
    listener = listener_module.EddnListener(
        settings, writer, threading.Event(), rare_data_begin=engine._rare_eddn_listener_begin
    )
    try:
        stamp = engine.rare_circuit_context_stamp
        wrong = Writer(settings.db_path)
        assert engine._rare_eddn_listener_begin(wrong, scope=watch.Scope.receive(markets=(71,))) is None
        assert engine.rare_eddn_state == "ready"
        event = (
            packet(NOW - timedelta(seconds=1), market=71, price=321)
            if kind == "commodity"
            else power_packet(NOW - timedelta(seconds=1), address=100)
        )
        listener.process_message(event)
        assert writer.barrier(10) and writer.failures == 0
        assert listener.kept == 1 and listener.dropped_backpressure == 0
        conn = db.connect(settings.db_path)
        try:
            table = "market_observations" if kind == "commodity" else "pp_observations"
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 1
        finally:
            conn.close()
        assert engine.rare_eddn_state == "error" and not engine.rare_eddn_action_admitted(stamp)
        assert not engine.rare_eddn_action_admitted(engine.rare_circuit_context_stamp)
        engine.stop_event.set()
        assert engine._rare_eddn_listener_begin(writer, scope=watch.Scope.receive(markets=(71,))) is None
    finally:
        writer.stop(timeout=10)
        assert not writer.is_alive()
        engine.writer = None


@pytest.mark.parametrize("scoped", [True, False])
def test_pp_station_batch_remains_material_even_for_an_identical_confirmation(owner, monkeypatch, scoped):
    engine, settings, _ = owner
    monkeypatch.setattr(listener_module, "datetime", Frozen)
    writer = Writer(settings.db_path, batch_size=1, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    engine.writer = writer
    received_impacts = []

    def begin(writer_arg, *, scope, impact=None):
        received_impacts.append(impact)
        return engine._rare_eddn_data_begin(writer_arg, scope=scope, impact=impact)

    def legacy_begin(writer_arg, *, impact=None):
        received_impacts.append(impact)
        return engine._rare_eddn_begin(writer_arg, impact=impact)

    listener = listener_module.EddnListener(
        settings, writer, threading.Event(), rare_pp_begin=legacy_begin, rare_data_begin=begin if scoped else None
    )
    try:
        register(engine)
        listener.process_message(power_packet(NOW - timedelta(seconds=2), docked=True))
        assert writer.barrier(10) and writer.failures == 0
        register(engine)
        before = engine.rare_circuit_semantic_key
        listener.process_message(power_packet(NOW - timedelta(seconds=1), docked=True))
        assert writer.barrier(10) and writer.failures == 0
        assert engine.rare_circuit_semantic_key != before
        assert listener.kept == 2 and received_impacts == [None, None]
    finally:
        writer.stop(timeout=10)
        assert not writer.is_alive()
        engine.writer = None


def test_new_station_in_target_system_fences_real_writer_before_commit(owner):
    engine, settings, _ = owner
    writer = Writer(settings.db_path, batch_size=1, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    engine.writer = writer
    entered, release = threading.Event(), threading.Event()

    def block(_conn):
        entered.set()
        assert release.wait(10)

    try:
        register(engine, 100, markets=(71,))
        before = engine.rare_circuit_semantic_key
        assert writer.submit_receipt(block, timeout=1).accepted and entered.wait(5)
        station = StationSighting(
            99, 100, "Synthetic", "New Port", None, None, None, None, None, False, False, iso_utc(NOW), "eddn"
        )
        batch = watch.prepare_batch([(repo.upsert_station, (station,))])
        assert batch.scope == watch.Scope.receive(markets=(99,), systems=(100,))
        terminal = engine._rare_eddn_data_begin(writer, scope=batch.scope, impact=batch.commodity_impact)
        assert terminal is not None
        assert writer.submit_receipt(watch.apply_batch, batch, timeout=0, on_terminal=terminal).accepted
        assert engine.rare_eddn_state == "pending"
        assert not engine.rare_eddn_action_admitted(engine.rare_circuit_context_stamp)
        release.set()
        assert writer.barrier(10) and writer.failures == 0
        assert engine.rare_eddn_state == "ready" and engine.rare_circuit_semantic_key != before
    finally:
        release.set()
        writer.stop(timeout=10)
        assert not writer.is_alive()
        engine.writer = None


def test_new_station_from_non_pp_eddn_is_guarded_and_written(owner, monkeypatch):
    engine, settings, _ = owner
    monkeypatch.setattr(listener_module, "datetime", Frozen)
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
    entered, release = threading.Event(), threading.Event()

    def block(_conn):
        entered.set()
        assert release.wait(10)

    try:
        register(engine, 100, markets=(71,))
        before = engine.rare_circuit_semantic_key
        assert writer.submit_receipt(block, timeout=1).accepted and entered.wait(5)
        listener.process_message(station_packet(NOW - timedelta(seconds=1)))
        assert listener.kept == 1 and engine.rare_eddn_state == "pending"
        release.set()
        assert writer.barrier(10) and writer.failures == 0
        assert engine.rare_eddn_state == "ready" and engine.rare_circuit_semantic_key != before
        conn = db.connect_readonly(settings.db_path)
        try:
            row = conn.execute("SELECT system_address,station_name FROM stations WHERE market_id=99").fetchone()
            assert (row[0], row[1]) == (100, "New Port")
        finally:
            conn.close()
    finally:
        release.set()
        writer.stop(timeout=10)
        assert not writer.is_alive()
        engine.writer = None


@pytest.mark.parametrize("kind", ["commodity", "powerplay"])
def test_provisional_packet_is_rejected_when_queued_input_is_promoted(owner, monkeypatch, kind):
    engine, settings, _ = owner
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
    reading, continue_read, writer_entered, release_writer = (threading.Event() for _ in range(4))
    errors = []

    def fake_load(*_args, dependency_recorder, **_kwargs):
        reading.set()
        assert continue_read.wait(10)
        dependency_recorder.market(71)
        dependency_recorder.system(999)
        dependency_recorder.complete()
        return {"status": "synthetic", "proposals": []}

    def block(_conn):
        writer_entered.set()
        assert release_writer.wait(10)

    def compute():
        try:
            stamp = engine.rare_circuit_context_stamp
            engine.rare_circuit_plan(100, request=(1, 1, 100), context_stamp=stamp, cancelled=lambda: False)
        except BaseException as error:  # only a synthetic worker is inspected
            errors.append(error)

    monkeypatch.setattr(rare_ship_plan, "load", fake_load)
    worker = threading.Thread(target=compute)
    try:
        worker.start()
        assert reading.wait(10)
        assert writer.submit_receipt(block, timeout=1).accepted and writer_entered.wait(5)
        event = (
            packet(NOW - timedelta(seconds=1))
            if kind == "commodity"
            else power_packet(NOW - timedelta(seconds=1), address=999)
        )
        listener.process_message(event)
        assert listener.kept == 1 and engine.rare_eddn_state == "ready"
        continue_read.set()
        worker.join(10)
        assert not worker.is_alive()
        assert len(errors) == 1 and isinstance(errors[0], candidate_engine.CandidateSelectionChanged)
        assert engine.rare_eddn_state == "pending"
        release_writer.set()
        assert writer.barrier(10) and writer.failures == 0
        assert engine.rare_eddn_state == "ready"
    finally:
        continue_read.set()
        release_writer.set()
        worker.join(10)
        writer.stop(timeout=10)
        assert not worker.is_alive() and not writer.is_alive()
        engine.writer = None


def test_compatible_nearby_hint_watches_all_candidates_not_only_the_first(owner, monkeypatch):
    engine, _settings, _ = owner
    source = engine.rare_nearby_source()
    hint = NearbyHint(
        source,
        100,
        "Synthetic",
        50.0,
        iso_utc(NOW),
        (OriginHint(71, "rare_a", 201), OriginHint(72, "rare_b", 202)),
        (),
        2,
        2,
        2,
    )
    nearby = NearbyReference(100, source, 1, "synthetic", hint)

    def fake_load(*_args, dependency_recorder, **_kwargs):
        dependency_recorder.complete()
        return {"status": "synthetic", "proposals": []}

    monkeypatch.setattr(rare_ship_plan, "load", fake_load)
    stamp = engine.rare_circuit_context_stamp
    result = engine.rare_circuit_plan(100, request=(1, 1, 100), context_stamp=stamp, nearby=nearby)
    assert result["nearby_admission"] == "compatible"
    writer = Writer(engine.settings.db_path)
    engine.writer = writer
    try:
        for scope in (watch.Scope.receive(markets=(72,)), watch.Scope.receive(systems=(202,))):
            terminal = engine._rare_eddn_data_begin(writer, scope=scope)
            assert terminal is not None and engine.rare_eddn_state == "pending"
            terminal(False)
            assert engine.rare_eddn_state == "ready"
    finally:
        engine.writer = None


def test_history_reader_must_seal_its_dependencies_and_watches_every_port(owner, monkeypatch):
    engine, _settings, _ = owner
    one = rare_circuits.HistoryRoutePurchase((201, 71), "rare_a", 1, "2026-09-14T18:00:00Z")
    two = rare_circuits.HistoryRoutePurchase((202, 72), "rare_b", 2, "2026-09-14T18:01:00Z")
    seed = rare_circuits.HistoryTwoOriginRouteSeed("synthetic", (one, two), (100, 70), (3, 4), None)

    def covered(*_args, dependency_recorder, **_kwargs):
        dependency_recorder.complete()
        return {"status": "synthetic", "lines": []}

    monkeypatch.setattr(rare_ship_plan, "load_history_draft", covered)
    stamp = engine.rare_circuit_context_stamp
    result = engine.rare_circuit_plan(
        100, request=(1, 1, 100), context_stamp=stamp, history_seed=seed, history_revision=1
    )
    assert result["history_draft"]["status"] == "synthetic"
    writer = Writer(engine.settings.db_path)
    engine.writer = writer
    try:
        for scope in (
            watch.Scope.receive(markets=(70,)),
            watch.Scope.receive(markets=(72,)),
            watch.Scope.receive(systems=(201,)),
        ):
            terminal = engine._rare_eddn_data_begin(writer, scope=scope)
            assert terminal is not None and engine.rare_eddn_state == "pending"
            terminal(False)
            assert engine.rare_eddn_state == "ready"
    finally:
        engine.writer = None


def test_early_history_reader_does_not_seal_and_forces_global_guard(owner, monkeypatch):
    engine, _settings, _ = owner
    seed = rare_circuits.HistoryRouteSeed("synthetic", (201, 71), (100, 70), ("rare_a",), (1,), (2,), None)

    def unavailable(*_args, **_kwargs):
        return {"status": "unavailable", "lines": []}

    monkeypatch.setattr(rare_ship_plan, "load_history_draft", unavailable)
    stamp = engine.rare_circuit_context_stamp
    result = engine.rare_circuit_plan(
        100, request=(1, 1, 100), context_stamp=stamp, history_seed=seed, history_revision=1
    )
    assert result["history_draft"]["status"] == "unavailable"
    writer = Writer(engine.settings.db_path)
    engine.writer = writer
    try:
        terminal = engine._rare_eddn_data_begin(writer, scope=watch.Scope.receive(markets=(999,)))
        assert terminal is not None and engine.rare_eddn_state == "pending"
        terminal(False)
        assert engine.rare_eddn_state == "ready"
    finally:
        engine.writer = None


def test_real_history_reader_missing_equipment_keeps_dependencies_global(owner):
    engine, settings, _ = owner
    seed = rare_circuits.HistoryRouteSeed("synthetic", (201, 71), (100, 70), ("rare_a",), (1,), (2,), None)
    stamp = engine.rare_circuit_context_stamp
    result = engine.rare_circuit_plan(
        100, request=(1, 1, 100), context_stamp=stamp, history_seed=seed, history_revision=1
    )
    assert result["history_draft"]["status"] == "unavailable"
    assert "selected_equipment_unavailable" in result["history_draft"]["reasons"]
    writer = Writer(settings.db_path)
    engine.writer = writer
    try:
        terminal = engine._rare_eddn_data_begin(writer, scope=watch.Scope.receive(markets=(999,)))
        assert terminal is not None and engine.rare_eddn_state == "pending"
        terminal(False)
        assert engine.rare_eddn_state == "ready"
    finally:
        engine.writer = None


def test_refused_role_watches_target_without_globally_watching_markets(owner):
    engine, settings, _ = _prepare(owner)
    conn = db.connect(settings.db_path)
    try:
        repo.set_meta(conn, ship_role_reader.META_KEY, "{bad")
    finally:
        conn.close()
    engine._job_role_context()
    engine.select_rare_plan_source("role")
    stamp = engine.rare_circuit_context_stamp
    result = engine.rare_circuit_plan(1, request=(1, 1, 1), context_stamp=stamp)
    assert result["plan"]["status"] == "unavailable"
    assert "role_document_unavailable" in result["plan"]["reasons"]
    writer = Writer(settings.db_path)
    engine.writer = writer
    try:
        unrelated = engine._rare_eddn_data_begin(writer, scope=watch.Scope.receive(markets=(999,)))
        assert unrelated is not None and engine.rare_eddn_state == "ready"
        unrelated(False)
        target = engine._rare_eddn_data_begin(writer, scope=watch.Scope.receive(systems=(1,)))
        assert target is not None and engine.rare_eddn_state == "pending"
        target(False)
        assert engine.rare_eddn_state == "ready"
    finally:
        engine.writer = None


def test_refused_role_does_not_seal_unread_historical_draft(owner):
    engine, settings, _ = _prepare(owner)
    conn = db.connect(settings.db_path)
    try:
        repo.set_meta(conn, ship_role_reader.META_KEY, "{bad")
    finally:
        conn.close()
    engine._job_role_context()
    engine.select_rare_plan_source("role")
    seed = rare_circuits.HistoryRouteSeed("synthetic", (201, 71), (1, 70), ("rare_a",), (1,), (2,), None)
    result = engine.rare_circuit_plan(
        1, request=(1, 1, 1), context_stamp=engine.rare_circuit_context_stamp, history_seed=seed, history_revision=1
    )
    assert result["history_draft"]["status"] == "unavailable"
    writer = Writer(settings.db_path)
    engine.writer = writer
    try:
        terminal = engine._rare_eddn_data_begin(writer, scope=watch.Scope.receive(markets=(999,)))
        assert terminal is not None and engine.rare_eddn_state == "pending"
        terminal(False)
        assert engine.rare_eddn_state == "ready"
    finally:
        engine.writer = None
