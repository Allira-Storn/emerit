"""Synthetic end-to-end recovery from a stale role receipt and a real ranking."""

import pytest

from emerit import mineral_search
from emerit.app import engine as engine_module
from emerit.app import present
from emerit.app.jobs import Job, Scheduler
from emerit.storage import repo
from tests.test_fleet_context_snapshot_20261112 import _commit, _seed
from tests.test_ship_roles_engine import NOW
from tests.test_ship_roles_engine import owner as owner


def test_stale_roles_resume_a_real_ranking_once(owner, monkeypatch):
    engine, settings, _requests = owner
    _seed(engine, settings)
    monkeypatch.setattr(engine_module.candidate_engine, "now_iso", lambda: NOW.isoformat())
    engine._job_candidates()
    assert engine.ranking_still_current(engine.ranking_epoch())
    previous = engine.role_snapshot()
    read_roles = engine._read_role_inputs
    calculate_ranking = engine._job_candidates_spooled
    scheduler = Scheduler(clock=lambda: NOW)
    role_job = scheduler.add(Job("role_context", "synthetic roles", engine._job_role_context))
    ranking_job = scheduler.add(Job("candidates", "synthetic ranking", engine._job_candidates))
    engine.scheduler = scheduler
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    engine._role_inputs_changed("initial synthetic input")
    reads = []

    def stale_once(connection):
        result = read_roles(connection)
        reads.append(True)
        if len(reads) == 1:
            engine._role_inputs_changed("changed during synthetic read")
        return result

    actual_calculations = []

    def real_calculation(scope):
        actual_calculations.append(True)
        return calculate_ranking(scope)

    monkeypatch.setattr(engine, "_read_role_inputs", stale_once)
    monkeypatch.setattr(engine, "_job_candidates_spooled", real_calculation)
    with pytest.raises(mineral_search.SearchFailure, match="roles_pending"):
        engine._job_candidates()
    assert actual_calculations == [True]
    assert engine.role_snapshot() is None and engine._role_snapshot is previous
    assert engine._role_retry_waiting_ranking is True and role_job.requested is not None
    assert not engine.ranking_still_current(engine.ranking_epoch())
    assert scheduler.run_job(role_job) == "ok"
    received = engine.role_snapshot()
    assert received is not None and received.fingerprint == previous.fingerprint
    assert ranking_job.requested is not None
    assert scheduler.run_job(ranking_job) == "ok"
    assert actual_calculations == [True, True] and engine.ranking_still_current(engine.ranking_epoch())
    assert ranking_job.requested is None and ranking_job.due_at is None
    assert scheduler.run_job(role_job) == "ok"
    assert ranking_job.requested is None and ranking_job.due_at is None
    assert actual_calculations == [True, True]


def test_old_ranking_snapshot_retries_without_invalidating_new_roles(owner, monkeypatch):
    engine, settings, _requests = owner
    _seed(engine, settings)
    engine._job_role_context()
    monkeypatch.setattr(engine_module.candidate_engine, "now_iso", lambda: NOW.isoformat())
    scheduler = Scheduler(clock=lambda: NOW)
    scheduler.add(Job("role_context", "synthetic roles", engine._job_role_context))
    ranking = scheduler.add(Job("candidates", "synthetic ranking", engine._job_candidates))
    engine.scheduler = scheduler
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    original = engine._worker_role_inputs
    received = []

    def receive_after_reader_started(connection):
        if not received:
            _commit(settings, "legacy")
            engine._role_inputs_changed("synthetic change")
            engine._job_role_context()
            received.append(engine.role_snapshot())
        return original(connection)

    monkeypatch.setattr(engine, "_worker_role_inputs", receive_after_reader_started)
    assert scheduler.run_job(ranking) == "roles_pending"
    assert received[0] is not None and engine.role_snapshot() is received[0]
    assert ranking.requested is not None and ranking.failures == 0
    assert scheduler.run_job(ranking) == "ok"
    assert engine.role_snapshot() is received[0]
    assert engine.ranking_still_current(engine.ranking_epoch())


def test_ranking_retries_when_role_receipt_changes_during_capture(owner, monkeypatch):
    engine, settings, _requests = owner
    _seed(engine, settings)
    engine._job_role_context()
    monkeypatch.setattr(engine_module.candidate_engine, "now_iso", lambda: NOW.isoformat())
    scheduler = Scheduler(clock=lambda: NOW)
    scheduler.add(Job("role_context", "synthetic roles", engine._job_role_context))
    ranking = scheduler.add(Job("candidates", "synthetic ranking", engine._job_candidates))
    engine.scheduler = scheduler
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    original = engine._read_role_inputs
    received = []

    def receive_during_capture(connection):
        result = original(connection)
        if connection.in_transaction and not received:
            received.append(None)
            _commit(settings, "legacy")
            engine._role_inputs_changed("synthetic change")
            engine._job_role_context()
            received[0] = engine.role_snapshot()
        return result

    monkeypatch.setattr(engine, "_read_role_inputs", receive_during_capture)
    assert scheduler.run_job(ranking) == "roles_pending"
    assert received[0] is not None and engine.role_snapshot() is received[0]
    assert ranking.requested is not None and ranking.failures == 0
    assert scheduler.run_job(ranking) == "ok"
    assert engine.ranking_still_current(engine.ranking_epoch())


def test_ranking_retries_when_newer_receipt_arrives_during_fresh_proof(owner, monkeypatch):
    engine, settings, _requests = owner
    _seed(engine, settings)
    engine._job_role_context()
    monkeypatch.setattr(engine_module.candidate_engine, "now_iso", lambda: NOW.isoformat())
    scheduler = Scheduler(clock=lambda: NOW)
    scheduler.add(Job("role_context", "synthetic roles", engine._job_role_context))
    ranking = scheduler.add(Job("candidates", "synthetic ranking", engine._job_candidates))
    engine.scheduler = scheduler
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    original_worker, original_read = engine._worker_role_inputs, engine._read_role_inputs
    staged, received = [], []

    def receive_after_reader_started(connection):
        if not staged:
            staged.append(True)
            _commit(settings, "legacy")
            engine._role_inputs_changed("first synthetic change")
            engine._job_role_context()

            def receive_during_proof(reader):
                result = original_read(reader)
                if reader is not connection and not received:
                    received.append(None)
                    _commit(settings, "document")
                    engine._role_inputs_changed("second synthetic change")
                    engine._job_role_context()
                    received[0] = engine.role_snapshot()
                return result

            monkeypatch.setattr(engine, "_read_role_inputs", receive_during_proof)
        return original_worker(connection)

    monkeypatch.setattr(engine, "_worker_role_inputs", receive_after_reader_started)
    assert scheduler.run_job(ranking) == "roles_pending"
    assert received[0] is not None and engine.role_snapshot() is received[0]
    assert ranking.requested is not None and ranking.failures == 0
    assert scheduler.run_job(ranking) == "ok"
    assert engine.ranking_still_current(engine.ranking_epoch())


def test_waiting_ranking_keeps_previous_stored_result_as_history(owner, monkeypatch):
    engine, settings, _requests = owner
    _seed(engine, settings)
    monkeypatch.setattr(engine_module.candidate_engine, "now_iso", lambda: NOW.isoformat())
    engine._job_candidates()
    with engine._job_lock:
        before = dict(repo.latest_candidate_run(engine._connection()))
    scheduler = Scheduler(clock=lambda: NOW, on_start=engine._job_started, record=engine._record_job)
    scheduler.add(Job("role_context", "synthetic roles", engine._job_role_context))
    ranking = scheduler.add(Job("candidates", "synthetic ranking", engine._job_candidates))
    engine.scheduler = scheduler
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    engine._role_inputs_changed("synthetic change")

    def pending(_scope):
        raise engine_module.RoleRetryPending("roles_pending")

    monkeypatch.setattr(engine, "_job_candidates_spooled", pending)
    assert scheduler.run_job(ranking) == "roles_pending"
    assert ranking.failures == 0 and ranking.last_ok_at is None
    with engine._job_lock:
        assert dict(repo.latest_candidate_run(engine._connection())) == before
    page = engine.historical_candidates_page(present.CandidateFilter(hide_excluded=False), present.DEFAULT_SORT, 30)
    assert page["ranking_state"] == "historical" and page["run"]["run_id"] == before["run_id"]
