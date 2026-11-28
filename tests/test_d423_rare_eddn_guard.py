"""Bounded global rare admissions around synthetic EDDN Writer work."""

import json
import threading
import time
import zlib
from datetime import timedelta

from emerit.eddn import listener as listener_module
from emerit.eddn.normalize import SCHEMA_JOURNAL
from emerit.powerplay import iso_utc
from emerit.storage import db, repo
from emerit.storage.writer import Writer
from tests.test_ship_roles_engine import NOW, Frozen
from tests.test_ship_roles_engine import owner as owner


def _packet(at, *, event="FSDJump", state="Unoccupied", powers=(), conflict=None):
    stamp = iso_utc(at)
    return zlib.compress(
        json.dumps(
            {
                "$schemaRef": SCHEMA_JOURNAL,
                "header": {"gameversion": "4.4.1.1", "gatewayTimestamp": iso_utc(NOW)},
                "message": {
                    "event": event,
                    "timestamp": stamp,
                    "StarSystem": "Synthetic",
                    "SystemAddress": 1,
                    "StarPos": [0.0, 0.0, 0.0],
                    "PowerplayState": state,
                    "Powers": list(powers),
                    "PowerplayConflictProgress": conflict,
                },
            }
        ).encode("utf-8")
    )


def test_overlapping_tokens_and_failure_are_idempotent(owner):
    engine, settings, _requests = owner
    writer = Writer(settings.db_path)
    engine.writer = writer
    try:
        original = engine.rare_circuit_context_stamp
        semantic = engine.rare_circuit_semantic_key
        one = engine._rare_eddn_begin(writer)
        two = engine._rare_eddn_begin(writer)
        assert one is not None and two is not None
        assert engine.rare_eddn_state == "pending" and engine.rare_circuit_semantic_key is None
        assert not engine.rare_eddn_action_admitted(original)
        one(False)
        one(True)  # duplicate completion cannot change the outcome
        assert engine.rare_eddn_state == "pending" and engine.rare_circuit_semantic_key is None
        two(False)
        assert engine.rare_eddn_state == "ready" and engine.rare_circuit_semantic_key == semantic
        assert engine.rare_circuit_context_stamp != original
        assert not engine.rare_eddn_action_admitted(original)
        assert engine.rare_eddn_action_admitted(engine.rare_circuit_context_stamp)
    finally:
        engine.writer = None  # this synthetic Writer was never started


def test_personal_journal_pending_blocks_session_but_not_independent_future_role(owner):
    engine, settings, _requests = owner
    writer = Writer(settings.db_path)
    engine.writer = writer
    try:
        stamp = engine.rare_circuit_context_stamp
        role_stamp = (*stamp[:7], ("role", 0), (1, 1), ("role", "synthetic"), stamp[-1])
        with engine._rare_source_lock:
            engine._rare_personal_pending = 1
        assert not engine.rare_eddn_action_admitted(stamp)
        with engine._rare_source_lock:
            engine._rare_plan_source = "role"
        assert engine.rare_eddn_action_admitted(role_stamp)
        eddn = engine._rare_eddn_begin(writer)
        assert eddn is not None
        assert not engine.rare_eddn_action_admitted(role_stamp)
        eddn(False)
    finally:
        engine.writer = None


def test_success_unknown_and_retired_writer_do_not_authorize_an_old_stamp(owner):
    engine, settings, _requests = owner
    first = Writer(settings.db_path)
    engine.writer = first
    try:
        before = engine.rare_circuit_semantic_key
        finish = engine._rare_eddn_begin(first)
        assert finish is not None
        finish(True)
        assert engine.rare_eddn_state == "ready" and engine.rare_circuit_semantic_key != before
        uncertain = engine._rare_eddn_begin(first)
        assert uncertain is not None
        uncertain(None)
        assert engine.rare_eddn_state == "error" and engine.rare_circuit_semantic_key is None
        assert engine._rare_eddn_begin(first) is None
    finally:
        engine.writer = None


def test_completion_from_retired_writer_fails_closed(owner):
    engine, settings, _requests = owner
    first, second = Writer(settings.db_path), Writer(settings.db_path)
    engine.writer = first
    try:
        finish = engine._rare_eddn_begin(first)
        assert finish is not None
        engine.writer = second
        finish(True)
        assert engine.rare_eddn_state == "error" and engine.rare_circuit_semantic_key is None
    finally:
        engine.writer = None


def test_full_queue_releases_guard_without_inventing_commit(owner, monkeypatch):
    engine, settings, _requests = owner
    monkeypatch.setattr(listener_module, "datetime", Frozen)
    writer = Writer(settings.db_path, maxsize=1)
    assert writer.submit_nowait(lambda _conn: None)
    engine.writer = writer
    try:
        before, semantic = engine.rare_circuit_context_stamp, engine.rare_circuit_semantic_key
        listener = listener_module.EddnListener(
            settings, writer, threading.Event(), rare_pp_begin=engine._rare_eddn_begin
        )
        listener.process_message(_packet(NOW))
        assert listener.dropped_backpressure == 1 and listener.kept == 0
        assert engine.rare_eddn_state == "ready" and engine.rare_circuit_semantic_key == semantic
        assert engine.rare_circuit_context_stamp != before
    finally:
        engine.writer = None


def test_conflict_only_confirmation_is_invalidated_after_real_commit(owner, monkeypatch):
    engine, settings, _requests = owner
    monkeypatch.setattr(listener_module, "datetime", Frozen)
    writer = Writer(settings.db_path, batch_size=1, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    engine.writer = writer
    listener = listener_module.EddnListener(settings, writer, threading.Event(), rare_pp_begin=engine._rare_eddn_begin)
    try:
        listener.process_message(_packet(NOW - timedelta(seconds=1), conflict=[{"Power": "Arissa Lavigny-Duval"}]))
        assert writer.barrier(10) and writer.failures == 0
        before = engine.rare_circuit_semantic_key
        listener.process_message(_packet(NOW, conflict=[{"Power": "Edmund Mahon"}]))
        assert writer.barrier(10) and writer.failures == 0
        assert engine.rare_eddn_state == "ready" and engine.rare_circuit_semantic_key != before
        conn = db.connect_readonly(settings.db_path)
        try:
            row = conn.execute("SELECT powers, conflict_progress FROM systems WHERE system_address=1").fetchone()
            assert (
                json.loads(row["powers"]) == [] and json.loads(row["conflict_progress"])[0]["Power"] == "Edmund Mahon"
            )
            assert conn.execute("SELECT COUNT(*) FROM pp_observations WHERE system_address=1").fetchone()[0] == 1
        finally:
            conn.close()
        assert listener.kept == 2
    finally:
        writer.stop(timeout=10)
        assert not writer.is_alive()
        engine.writer = None


def test_unrelated_eddn_batch_does_not_enter_rare_fence(owner, monkeypatch):
    engine, settings, _requests = owner
    monkeypatch.setattr(listener_module, "datetime", Frozen)
    writer = Writer(settings.db_path, batch_size=1, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    engine.writer = writer
    try:
        message = json.loads(zlib.decompress(_packet(NOW)).decode("utf-8"))
        for name in ("PowerplayState", "Powers", "PowerplayConflictProgress"):
            message["message"].pop(name, None)
        before = engine.rare_circuit_context_stamp
        listener = listener_module.EddnListener(
            settings, writer, threading.Event(), rare_pp_begin=engine._rare_eddn_begin
        )
        listener.process_message(zlib.compress(json.dumps(message).encode("utf-8")))
        assert listener.kept == 1 and writer.barrier(10) and writer.failures == 0
        assert engine.rare_eddn_state == "ready" and engine.rare_circuit_context_stamp == before
    finally:
        writer.stop(timeout=10)
        assert not writer.is_alive()
        engine.writer = None


def test_real_synthetic_burst_stays_pending_until_drained_and_coalesces(owner, monkeypatch):
    engine, settings, _requests = owner
    monkeypatch.setattr(listener_module, "datetime", Frozen)
    writer = Writer(settings.db_path, maxsize=64, batch_size=5, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    engine.writer = writer
    entered, release, ready_notice = threading.Event(), threading.Event(), threading.Event()
    notices = []

    def notice(kind, _payload):
        if kind == "rare_eddn":
            notices.append(engine.rare_eddn_state)
            if engine.rare_eddn_state == "ready":
                ready_notice.set()

    def block(_conn):
        entered.set()
        assert release.wait(10)

    engine.subscribe(notice)
    try:
        assert writer.submit_receipt(block, timeout=1).accepted and entered.wait(5)
        listener = listener_module.EddnListener(
            settings, writer, threading.Event(), rare_pp_begin=engine._rare_eddn_begin
        )
        started = time.monotonic()
        for second in range(20, 0, -1):
            listener.process_message(_packet(NOW - timedelta(seconds=second), powers=["Edmund Mahon"]))
        assert listener.kept == 20 and engine.rare_eddn_state == "pending"
        assert engine._rare_eddn_pending == 20 and engine.rare_circuit_semantic_key is None
        release.set()
        assert writer.barrier(10) and writer.failures == 0 and ready_notice.wait(5)
        elapsed = time.monotonic() - started
        assert engine.rare_eddn_state == "ready" and engine._rare_eddn_pending == 0
        assert len(notices) <= 2
        print(f"SYNTHETIC_EDDN_BURST batches=20 duration_ms={elapsed * 1000:.1f} notifications={len(notices)}")
    finally:
        release.set()
        engine.unsubscribe(notice)
        writer.stop(timeout=10)
        assert not writer.is_alive()
        engine.writer = None


def test_failed_notifier_keeps_admission_in_error(owner, monkeypatch):
    engine, settings, _requests = owner
    writer = Writer(settings.db_path)
    engine.writer = writer
    original_emit = engine._emit

    def fail(_kind, _payload):
        raise RuntimeError("synthetic notifier failure")

    monkeypatch.setattr(engine, "_emit", fail)
    try:
        finish = engine._rare_eddn_begin(writer)
        assert finish is not None
        engine._rare_eddn_notifier.join(5)
        assert not engine._rare_eddn_notifier.is_alive()
        assert engine.rare_eddn_state == "error" and engine.rare_circuit_semantic_key is None
        finish(False)
        assert engine.rare_eddn_state == "error" and engine._rare_eddn_begin(writer) is None
    finally:
        monkeypatch.setattr(engine, "_emit", original_emit)
        engine.writer = None


def test_stop_is_bounded_when_a_subscriber_is_blocked(owner):
    engine, settings, _requests = owner
    writer = Writer(settings.db_path)
    engine.writer = writer
    entered, release = threading.Event(), threading.Event()

    def slow(kind, _payload):
        if kind == "rare_eddn":
            entered.set()
            release.wait(10)

    engine.subscribe(slow)
    try:
        finish = engine._rare_eddn_begin(writer)
        assert finish is not None and entered.wait(5)
        engine.writer = None  # the synthetic Writer never started
        errors = []

        def stop():
            try:
                engine.stop()
            except Exception as error:
                errors.append(error)

        stopped = threading.Thread(target=stop)
        stopped.start()
        stopped.join(5)
        assert not stopped.is_alive(), "An unresponsive subscriber must not indefinitely block stop"
        assert not errors
    finally:
        release.set()
        engine.unsubscribe(slow)
        if engine._rare_eddn_notifier is not None:
            engine._rare_eddn_notifier.join(5)
        engine.writer = None


def test_subscriber_can_stop_reentrantly_without_joining_its_own_notifier(owner):
    engine, settings, _requests = owner
    writer = Writer(settings.db_path, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    engine.writer = writer
    completed = threading.Event()
    errors = []

    def stop_from_notification(kind, _payload):
        if kind == "rare_eddn":
            try:
                engine.stop()
            except Exception as error:
                errors.append(error)
            finally:
                completed.set()

    engine.subscribe(stop_from_notification)
    finish = None
    try:
        finish = engine._rare_eddn_begin(writer)
        assert finish is not None and completed.wait(10)
        assert not errors and engine.stop_event.is_set() and engine.writer is None
        engine._rare_eddn_notifier.join(5)
        assert not engine._rare_eddn_notifier.is_alive() and not writer.is_alive()
    finally:
        engine.unsubscribe(stop_from_notification)
        if finish is not None:
            finish(False)
        if writer.is_alive():
            writer.stop(timeout=10)
        engine.writer = None


def test_slow_subscriber_never_blocks_writer_and_burst_is_coalesced(owner):
    engine, settings, _requests = owner
    writer = Writer(settings.db_path, batch_size=1, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    engine.writer = writer
    entered, release = threading.Event(), threading.Event()
    notices = []

    def slow(kind, _payload):
        if kind == "rare_eddn":
            notices.append(kind)
            entered.set()
            release.wait(5)

    engine.subscribe(slow)
    try:
        finish = engine._rare_eddn_begin(writer)
        assert finish is not None and entered.wait(5)
        for _ in range(50):
            extra = engine._rare_eddn_begin(writer)
            assert extra is not None
            extra(False)
        received = writer.submit_receipt(repo.set_meta, "synthetic:burst", "done", on_terminal=finish)
        assert received.wait(5), "A blocked subscriber must not hold the database writer"
        assert engine.rare_eddn_state == "ready"
        release.set()
        engine.unsubscribe(slow)
        assert len(notices) <= 2
    finally:
        release.set()
        engine.unsubscribe(slow)
        writer.stop(timeout=10)
        assert not writer.is_alive()
        engine.writer = None
