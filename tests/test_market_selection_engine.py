# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Committed market choices, delayed calculations and local read projections."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from emerit import candidates, checks, market_selection, trials
from emerit.app import present
from emerit.app.engine import AppEngine, _WindowWrites
from emerit.app.jobs import Job, Scheduler
from emerit.storage import db, repo
from tests.test_markets import _station

NOW = datetime(2026, 10, 8, 15, 0, tzinfo=UTC)


@pytest.fixture
def engine(settings, conn, monkeypatch):
    configured = replace(settings, jobs_enabled=False, offline_mode=True)
    app = AppEngine(configured, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    monkeypatch.setattr(app, "_pace", lambda: None)
    monkeypatch.setattr(candidates, "now_iso", lambda: NOW.isoformat())
    trials.ensure_derived(conn, configured, app.rules)
    app._job_role_context()
    assert app.role_snapshot() is not None
    assert app._connection() is app._job_conn
    app.scheduler.add(Job("candidates", "Synthetic", app._job_candidates, interval=timedelta(hours=1)))
    yield app
    app.stop()


def _wait_started_or_report(entered, release, future):
    """A preflight refusal must surface its actual worker result instead of only a timeout."""
    if not entered.wait(5):
        release.set()
        future.result(timeout=5)
        pytest.fail("The synthetic worker completed without reaching the controlled barrier")


def test_receipts_change_the_stamp_only_after_effective_commits(engine, conn):
    first = market_selection.load(conn)
    handle = engine.set_markets_excluded(100, {1001})
    assert handle.done.is_set() and handle.committed and handle.error is None
    selected = market_selection.load(conn)
    assert selected.revision == first.revision + 1
    assert selected.excluded(100) == frozenset({1001})
    engine.set_markets_excluded(100, {1001})
    assert market_selection.load(conn).stamp == selected.stamp
    engine.set_markets_excluded(100, set())
    restored = market_selection.load(conn)
    assert restored.signature == first.signature
    assert restored.stamp != first.stamp
    assert restored.revision == first.revision + 2
    assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0


def test_postcommit_failure_preserves_captured_choice_and_commit_result(engine, conn, monkeypatch):
    def refused_projection(*_args, **_kwargs):
        raise RuntimeError("synthetic projection failure")

    monkeypatch.setattr(engine, "_request_safely", refused_projection)
    handle = engine.set_markets_excluded(100, {1001})
    assert handle.done.is_set() and handle.committed
    assert handle.error is None and isinstance(handle.callback_error, RuntimeError)
    assert engine.write_failure is None
    current = market_selection.load(conn)
    assert current.excluded(100) == frozenset({1001})
    assert handle.selection_receipt["system_address"] == 100
    assert handle.selection_receipt["selection"]["stamp"] == current.stamp
    assert handle.selection_receipt["changed"]
    assert current.revision == 1
    assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0


def test_queued_different_systems_keep_both_choices_and_scoped_receipts(engine, conn):
    engine.background_writes = True
    first = engine.set_markets_excluded(100, {1001})
    second = engine.set_markets_excluded(200, {2001, 2002})
    assert first.done.wait(5) and second.done.wait(5)
    assert first.committed and second.committed
    selected = market_selection.load(conn)
    assert selected.excluded(100) == frozenset({1001})
    assert selected.excluded(200) == frozenset({2001, 2002})
    assert selected.revision == 2
    assert first.selection_receipt["selection"]["revision"] == 1
    assert first.selection_receipt["selection"]["ids"] == [1001]
    assert second.selection_receipt["selection"]["revision"] == 2
    assert second.selection_receipt["selection"]["ids"] == [2001, 2002]
    assert first.selection_receipt["selection"]["stamp"] != selected.stamp


@pytest.mark.parametrize("return_to_first", [False, True])
def test_old_generation_is_not_published_and_requests_local_replacement(
    engine,
    conn,
    monkeypatch,
    return_to_first,
):
    entered, release = threading.Event(), threading.Event()
    captured = []
    emitted = []
    engine.subscribe(lambda kind, data: emitted.append((kind, data)))

    def generate(*_args, **kwargs):
        captured.append(kwargs["selection"])
        entered.set()
        assert release.wait(5)
        return []

    monkeypatch.setattr(candidates, "generate", generate)
    with ThreadPoolExecutor(max_workers=1) as pool:
        job = engine.scheduler.get("candidates")
        delayed = pool.submit(engine.scheduler.run_job, job)
        try:
            _wait_started_or_report(entered, release, delayed)
            engine.set_markets_excluded(100, {1001})
            if return_to_first:
                engine.set_markets_excluded(100, set())
            current = market_selection.load(conn)
            assert current.stamp != captured[0].stamp
        finally:
            release.set()
        assert delayed.result(5) == "deferred"
        assert job.failures == 0 and job.last_summary is None
    assert conn.execute("SELECT count(*) FROM candidate_runs").fetchone()[0] == 0
    assert engine.last_candidates is None
    assert not any(kind == "candidates" for kind, _ in emitted)
    assert job.requested is not None and job.due_at is not None and not job.network
    next_moment = job.due_at
    engine.scheduler.clock = lambda: next_moment
    assert engine.scheduler.next_due() is job
    assert engine.scheduler.run_job(job) == "ok"
    run = repo.latest_candidate_run(conn)
    assert run is not None
    assert json.loads(run["parameters"])[market_selection.PARAMETER] == current.stamp
    assert engine.last_candidates["run_id"] == run["run_id"]
    assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0


@pytest.mark.parametrize("return_to_first", [False, True])
def test_fresh_result_captured_before_commit_cannot_replace_current_cache(
    engine,
    conn,
    monkeypatch,
    return_to_first,
):
    entered, release = threading.Event(), threading.Event()
    snapshots = []
    first_stamp = market_selection.load(conn).stamp

    def evaluate(*_args, **kwargs):
        selection = kwargs["selection"]
        snapshots.append(selection)
        row = {"stamp": selection.stamp}
        if selection.stamp == first_stamp:
            entered.set()
            assert release.wait(5)
        return SimpleNamespace(as_row=lambda: row)

    monkeypatch.setattr(candidates, "evaluate_one", evaluate)
    with ThreadPoolExecutor(max_workers=1) as pool:
        delayed = pool.submit(engine.fresh_candidate, 100, "Synthetic")
        try:
            _wait_started_or_report(entered, release, delayed)
            engine.set_markets_excluded(100, {1001})
            if return_to_first:
                engine.set_markets_excluded(100, set())
            current = market_selection.load(conn)
            fresh = engine.fresh_candidate(100, "Synthetic")
            assert fresh["stamp"] == current.stamp
        finally:
            release.set()
        with pytest.raises(candidates.CandidateSelectionChanged):
            delayed.result(5)
    assert engine.fresh_candidate(100, "Synthetic") is fresh
    assert len(snapshots) == 2
    assert all(value[1]["stamp"] != first_stamp for value in engine._fresh.values())


def test_stamp_checked_before_cache_lock_cannot_evict_a_newer_cache(engine, conn, monkeypatch):
    first_stamp = market_selection.load(conn).stamp
    entered, release = threading.Event(), threading.Event()
    worker_ident = []
    worker_locks = []
    real_lock = threading.Lock()

    class GateLock:
        def __enter__(self):
            if worker_ident and threading.get_ident() == worker_ident[0]:
                worker_locks.append(1)
                if len(worker_locks) == 2:
                    entered.set()
                    assert release.wait(5)
            real_lock.acquire()
            return self

        def __exit__(self, *_args):
            real_lock.release()

    def evaluate(*_args, **kwargs):
        row = {"stamp": kwargs["selection"].stamp}
        return SimpleNamespace(as_row=lambda: row)

    def old_calculation():
        worker_ident.append(threading.get_ident())
        return engine.fresh_candidate(100, "Synthetic")

    monkeypatch.setattr(engine, "_fresh_lock", GateLock())
    monkeypatch.setattr(candidates, "evaluate_one", evaluate)
    with ThreadPoolExecutor(max_workers=1) as pool:
        delayed = pool.submit(old_calculation)
        try:
            _wait_started_or_report(entered, release, delayed)
            engine.set_markets_excluded(100, {1001})
        finally:
            release.set()
        with pytest.raises(candidates.CandidateSelectionChanged):
            delayed.result(5)
    fresh = engine.fresh_candidate(100, "Synthetic")
    assert fresh["stamp"] != first_stamp
    assert any(value[1] is fresh for value in engine._fresh.values())
    assert all(value[1]["stamp"] != first_stamp for value in engine._fresh.values())


@pytest.mark.parametrize("change", ["selection", "aba", "foreign_commit", "stop"])
@pytest.mark.parametrize("cache_hit", [False, True])
def test_final_cache_wait_requalifies_real_source_and_releases_locks(engine, conn, monkeypatch, change, cache_hit):
    entered, release = threading.Event(), threading.Event()
    worker_ident, calls = [], []
    real_lock = threading.Lock()
    worker_lock_count = []

    class GateLock:
        def __enter__(self):
            if worker_ident and threading.get_ident() == worker_ident[0]:
                worker_lock_count.append(1)
                if len(worker_lock_count) == 2:
                    entered.set()
                    assert release.wait(5)
            real_lock.acquire()
            return self

        def __exit__(self, *_args):
            real_lock.release()

    def evaluate(*_args, **kwargs):
        calls.append(kwargs["selection"].stamp)
        return SimpleNamespace(as_row=lambda: {"stamp": kwargs["selection"].stamp})

    monkeypatch.setattr(candidates, "evaluate_one", evaluate)
    initial = market_selection.load(conn)
    first = engine.fresh_candidate(100, "Synthetic") if cache_hit else None
    monkeypatch.setattr(engine, "_fresh_lock", GateLock())

    def old_calculation():
        worker_ident.append(threading.get_ident())
        return engine.fresh_candidate(100, "Synthetic")

    with ThreadPoolExecutor(max_workers=1) as pool:
        delayed = pool.submit(old_calculation)
        try:
            _wait_started_or_report(entered, release, delayed)
            if change in {"selection", "aba"}:
                engine.set_markets_excluded(100, {1001})
                if change == "aba":
                    engine.set_markets_excluded(100, set())
            elif change == "foreign_commit":
                other = db.connect(engine.settings.db_path)
                try:
                    other.execute("BEGIN IMMEDIATE")
                    repo.set_meta(other, "synthetic:foreign-commit", "received")
                    other.execute("COMMIT")
                finally:
                    other.close()
            else:
                engine.stop_event.set()
        finally:
            release.set()
        try:
            with pytest.raises(candidates.CandidateSelectionChanged):
                delayed.result(5)
        finally:
            engine.stop_event.clear()
    current = market_selection.load(conn)
    if change == "aba":
        assert current.signature == initial.signature and current.stamp != initial.stamp
    elif change == "selection":
        assert current.stamp != initial.stamp and current.signature != initial.signature
    assert engine._job_lock.acquire(timeout=2)
    engine._job_lock.release()
    assert real_lock.acquire(timeout=2)
    real_lock.release()
    fresh = engine.fresh_candidate(100, "Synthetic")
    assert fresh["stamp"] == current.stamp
    if cache_hit and change != "stop":
        assert fresh is not first
    assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0


def test_final_validation_error_does_not_strand_locks_or_retain_a_new_row(engine, conn, monkeypatch):
    calls = []
    original = engine._ranking_job_versions

    def fail_at_final_validation():
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("synthetic validation failure")
        return original()

    with monkeypatch.context() as patched:
        patched.setattr(engine, "_ranking_job_versions", fail_at_final_validation)
        with pytest.raises(RuntimeError, match="synthetic validation failure"):
            engine.fresh_candidate(100, "Synthetic")
    assert calls == [1, 1] and engine._fresh == {}
    assert engine._job_lock.acquire(timeout=2)
    engine._job_lock.release()
    assert engine._fresh_lock.acquire(timeout=2)
    engine._fresh_lock.release()
    assert engine.fresh_candidate(100, "Synthetic")["evaluation_snapshot_at"]
    assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0


def test_store_compares_after_acquiring_the_write_transaction(engine, conn):
    expected = market_selection.load(conn).stamp
    writer = db.connect(engine.settings.db_path)
    entered = threading.Event()

    def store():
        target = db.connect(engine.settings.db_path)
        target.set_trace_callback(lambda sql: entered.set() if sql == "BEGIN IMMEDIATE" else None)
        try:
            return candidates.store(
                target,
                engine.settings,
                [],
                {market_selection.PARAMETER: expected},
                expected_selection_stamp=expected,
            )
        finally:
            target.close()

    writer.execute("BEGIN IMMEDIATE")
    repo.set_meta(writer, market_selection.META_KEY, market_selection.dump_excluded({100: {1001}}))
    repo.set_meta(writer, market_selection.REVISION_KEY, "1")
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            waiting = pool.submit(store)
            try:
                assert entered.wait(5)
            finally:
                writer.execute("COMMIT")
            with pytest.raises(candidates.CandidateSelectionChanged):
                waiting.result(5)
        assert conn.execute("SELECT count(*) FROM candidate_runs").fetchone()[0] == 0
        assert not conn.in_transaction
    finally:
        if writer.in_transaction:
            writer.execute("ROLLBACK")
        writer.close()


def test_store_rolls_back_run_and_partial_rows_when_one_insert_fails(engine, conn, monkeypatch):
    selection = market_selection.load(conn)
    rows = [candidates.Candidate(100, "Synthetic A"), candidates.Candidate(200, "Synthetic B")]
    original_insert = repo.insert_candidate
    inserted = []

    def fail_second(*args):
        inserted.append(args[2])
        if len(inserted) == 2:
            raise RuntimeError("synthetic row insertion failure")
        return original_insert(*args)

    monkeypatch.setattr(repo, "insert_candidate", fail_second)
    with pytest.raises(RuntimeError, match="synthetic row insertion failure"):
        candidates.store(conn, engine.settings, rows, {}, expected_selection_stamp=selection.stamp)
    assert inserted == [1, 2]
    assert not conn.in_transaction
    assert conn.execute("SELECT count(*) FROM candidate_runs").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM candidates").fetchone()[0] == 0
    monkeypatch.setattr(repo, "insert_candidate", original_insert)
    candidates.store(conn, engine.settings, rows, {}, expected_selection_stamp=selection.stamp)
    assert conn.execute("SELECT count(*) FROM candidate_runs").fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM candidates").fetchone()[0] == 2


def failure() -> None:
    raise RuntimeError("synthetic notification failure")


@pytest.mark.parametrize("failed_callback", ["after", "on_ok"])
def test_commit_survives_callback_failure_and_writer_keeps_running(
    settings,
    conn,
    failed_callback,
):
    errors = []
    writer = _WindowWrites(
        settings.db_path,
        lambda label, error: errors.append((label, error)),
        failure if failed_callback == "on_ok" else None,
    )
    try:
        handle = writer.submit(
            "synthetic",
            lambda c: repo.set_meta(c, "probe", "kept"),
            failure if failed_callback == "after" else None,
        )
        assert handle.done.wait(5)
        assert handle.committed is True
        assert handle.error is None
        assert isinstance(handle.callback_error, RuntimeError)
        assert errors == []
        handle.result(1)
        assert repo.get_meta(conn, "probe") == "kept"
        writer.on_ok = None
        next_handle = writer.submit("next", lambda c: repo.set_meta(c, "next", "kept"))
        assert next_handle.done.wait(5)
        assert next_handle.committed and next_handle.error is None
        assert next_handle.callback_error is None
        assert repo.get_meta(conn, "next") == "kept"
        assert errors == []
    finally:
        writer.stop(5)


def test_refused_transaction_rolls_back_and_keeps_its_receipt(settings, conn):
    callbacks = []
    writer = _WindowWrites(settings.db_path, lambda *args: callbacks.append(args))

    def write(c):
        repo.set_meta(c, "not_kept", "partial")
        raise RuntimeError("synthetic write refusal")

    try:
        handle = writer.submit("refused", write, lambda: callbacks.append("after"))
        assert handle.done.wait(5)
        assert not handle.committed
        assert isinstance(handle.error, RuntimeError)
        with pytest.raises(RuntimeError, match="synthetic write refusal"):
            handle.result(1)
        assert handle.callback_error is None
        assert repo.get_meta(conn, "not_kept") is None
        assert len(callbacks) == 1 and callbacks[0][0] == "refused"
        next_handle = writer.submit("next", lambda c: repo.set_meta(c, "next", "kept"))
        assert next_handle.done.wait(5)
        assert isinstance(handle.error, RuntimeError)
        assert next_handle.committed
    finally:
        writer.stop(5)


def test_commit_is_visible_while_projection_is_still_running(settings, conn):
    entered, release = threading.Event(), threading.Event()
    writer = _WindowWrites(settings.db_path, lambda *_: None)

    def after():
        entered.set()
        assert release.wait(5)

    try:
        handle = writer.submit("delayed", lambda c: repo.set_meta(c, "probe", "kept"), after)
        assert entered.wait(5)
        assert handle.committed
        assert not handle.done.is_set()
        assert repo.get_meta(conn, "probe") == "kept"
        release.set()
        assert handle.done.wait(5)
        assert handle.error is None and handle.callback_error is None
    finally:
        release.set()
        writer.stop(5)


def test_failed_error_notification_does_not_strand_the_next_write(settings, conn):
    def on_error(*_args):
        failure()

    writer = _WindowWrites(settings.db_path, on_error)
    entered, release = threading.Event(), threading.Event()

    def write(c):
        entered.set()
        assert release.wait(5)
        raise RuntimeError("synthetic write refusal")

    try:
        refused = writer.submit("refused", write)
        assert entered.wait(5)
        next_handle = writer.submit("next", lambda c: repo.set_meta(c, "next", "kept"))
        release.set()
        assert refused.done.wait(5)
        assert next_handle.done.wait(5)
        assert not refused.committed and isinstance(refused.error, RuntimeError)
        assert next_handle.committed and next_handle.error is None
        assert repo.get_meta(conn, "next") == "kept"
    finally:
        release.set()
        writer.stop(5)


def test_local_requeue_during_calculation_survives_job_completion():
    scheduler = Scheduler(clock=lambda: NOW, offline=True)
    calls = []

    def calculate():
        calls.append(1)
        scheduler.request("candidates", trigger="obsolete selection", delay=timedelta(seconds=2))
        return "obsolete"

    job = scheduler.add(Job("candidates", "Synthetic", calculate, interval=timedelta(hours=1)))
    assert scheduler.run_job(job) == "ok"
    assert calls == [1]
    assert job.requested == "obsolete selection"
    assert job.due_at == NOW + timedelta(seconds=2)
    assert not job.running
    scheduler.clock = lambda: NOW + timedelta(seconds=2)
    assert scheduler.next_due() is job


def save_one(conn, settings, stamp):
    from emerit import ranking_admission

    row = candidates.Candidate(100, "Synthetic", status="recommandable", merits_per_hour_est=123.0)
    parameters = {
        candidates.TERMS_PARAMETER: "fr",
        checks.PARAMETER: checks.SIGNATURE,
        ranking_admission.MINING_POLICY_PARAMETER: ranking_admission.MINING_POLICY_VERSION,
        ranking_admission.CARGO_POLICY_PARAMETER: ranking_admission.CARGO_POLICY_VERSION,
        ranking_admission.BGS_PRICE_POLICY_PARAMETER: ranking_admission.BGS_PRICE_POLICY_VERSION,
    }
    if stamp is not None:
        parameters[market_selection.PARAMETER] = stamp
    return candidates.store(conn, settings, [row], parameters)


@pytest.mark.parametrize("state", ["legacy", "current", "changed", "aba"])
def test_stored_projection_flags_follow_the_captured_run(engine, conn, state):
    first = market_selection.load(conn)
    run_id = save_one(conn, engine.settings, None if state == "legacy" else first.stamp)
    if state in {"changed", "aba"}:
        engine.set_markets_excluded(100, {1001})
    if state == "aba":
        engine.set_markets_excluded(100, set())
    current = market_selection.load(conn)
    before = conn.execute("SELECT count(*) FROM source_requests").fetchone()[0]
    stored = repo.latest_candidate_run(conn)
    assert stored is not None and stored["run_id"] == run_id
    assert engine._selection_pending(stored, current.stamp) is (state != "current")
    if state == "changed":
        assert current.signature != first.signature and current.revision == first.revision + 1
    elif state == "aba":
        assert current.signature == first.signature and current.stamp != first.stamp
        assert current.revision == first.revision + 2
    else:
        assert current.stamp == first.stamp
    page = engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 10)
    # A matching old market stamp does not prove that a legacy run was sealed or admitted.
    assert page["ranking_state"] == "unavailable" and page["run"] is None and page["rows"] == []
    assert engine.table_row(100) is None
    assert engine.table_row(999) is None and engine.table_row(None) is None
    assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == before == 0


def test_admitted_market_ranking_is_revoked_and_rebuilt_across_changed_and_aba_choices(engine, conn, monkeypatch):
    from tests.test_destinations import _publish_synthetic_ranking

    rows = [candidates.Candidate(100, "Synthetic", status="recommandable", merits_per_hour_est=123.0)]
    first = market_selection.load(conn)
    _publish_synthetic_ranking(engine, monkeypatch, rows)
    initial = engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 10)
    assert initial["ranking_state"] == "current" and initial["market_selection_stamp"] == first.stamp
    assert initial["market_selection_pending"] is False and initial["rows"][0]["merits_per_hour_est"] == 123.0
    first_run = initial["run"]["run_id"]
    assert engine.table_row(100)["merits_per_hour_est"] == 123.0

    engine.set_markets_excluded(100, {1001})
    changed = market_selection.load(conn)
    assert changed.stamp != first.stamp and changed.signature != first.signature
    assert engine.table_row(100) is None
    assert engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 10)["ranking_state"] != "current"
    engine.set_markets_excluded(100, set())
    restored = market_selection.load(conn)
    assert restored.signature == first.signature and restored.stamp != first.stamp
    assert restored.revision == first.revision + 2 and engine.table_row(100) is None
    assert engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 10)["ranking_state"] != "current"

    _publish_synthetic_ranking(engine, monkeypatch, rows)
    final = engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 10)
    assert final["ranking_state"] == "current" and final["run"]["run_id"] != first_run
    assert final["market_selection_stamp"] == restored.stamp and final["market_selection_pending"] is False
    assert final["rows"][0]["merits_per_hour_est"] == engine.table_row(100)["merits_per_hour_est"] == 123.0
    assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0


@pytest.mark.parametrize("parameters", [None, {}, [], "broken", {"market_selection": "old"}])
def test_startup_requests_only_local_recalculation_for_legacy_or_malformed_parameters(
    engine,
    conn,
    monkeypatch,
    parameters,
):
    run_id = save_one(conn, engine.settings, None)
    if parameters is not None:
        stored = parameters if parameters == "broken" else json.dumps(parameters)
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE candidate_runs SET parameters=? WHERE run_id=?", (stored, run_id))
        conn.execute("COMMIT")
    requests = []
    monkeypatch.setattr(engine, "_request_safely", lambda *args: requests.append(args))
    assert engine._rank_in_terms("fr")
    assert len(requests) == 1 and requests[0][0] == "candidates"
    assert conn.execute("SELECT count(*) FROM candidate_runs").fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0


def test_startup_accepts_current_contract_and_empty_database_is_not_an_old_run(
    engine,
    conn,
    monkeypatch,
):
    requests = []
    monkeypatch.setattr(engine, "_request_safely", lambda *args: requests.append(args))
    assert not engine._rank_in_terms("fr")
    page = engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 10)
    assert page["run"] is None and page["rows"] == []
    save_one(conn, engine.settings, market_selection.load(conn).stamp)
    assert not engine._rank_in_terms("fr")
    assert requests == []


def test_markets_payload_has_scoped_committed_provenance_and_keeps_station_facts(engine, conn):
    conn.execute("BEGIN IMMEDIATE")
    _station(conn, 1001, 100, "Synthetic A", "Known A")
    _station(conn, 2001, 200, "Synthetic B", "Known B")
    conn.execute("COMMIT")
    engine.set_markets_excluded(100, {1001, 9999, 2001})
    engine.set_markets_excluded(200, {2001})
    a = engine.markets_here(100, "Synthetic A")
    b = engine.markets_here(200, "Synthetic B")
    selection = market_selection.load(conn)
    assert a["excluded"] == frozenset({1001, 9999, 2001})
    assert b["excluded"] == frozenset({2001})
    assert a["market_selection"]["stamp"] == b["market_selection"]["stamp"] == selection.stamp
    assert a["market_selection"]["names"] == ["Known A"]
    assert a["market_selection"]["unknown_count"] == 2
    assert b["market_selection"]["names"] == ["Known B"]
    assert conn.execute("SELECT count(*) FROM stations").fetchone()[0] == 2
    assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0


@pytest.mark.parametrize("address", [None, 100, 200])
def test_repair_reads_selection_without_repeating_write_or_losing_around_cache(
    engine,
    conn,
    monkeypatch,
    address,
):
    engine.set_markets_excluded(100, {1001})
    selection = market_selection.load(conn)
    cached_around = {("synthetic",): object()}
    engine._markets_around = cached_around
    calls, events = [], []
    engine.subscribe(lambda kind, data: events.append((kind, data)))
    monkeypatch.setattr(engine, "_write", lambda *_args, **_kwargs: pytest.fail("repair must not write"))
    monkeypatch.setattr(engine, "_request_safely", lambda *args: calls.append(args))
    engine.request_market_selection_refresh(address)
    assert market_selection.load(conn).stamp == selection.stamp
    assert calls and all(call[0] == "candidates" for call in calls)
    assert engine._markets_around is cached_around
    event = next(data for kind, data in events if kind == "market_selection")
    assert event["system_address"] == address
    assert event["selection"]["stamp"] == selection.stamp
    assert not event["changed"]
    assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
