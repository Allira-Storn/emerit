"""Proposed synthetic acceptance tests; no implementation or personal data.

These tests intentionally describe the desired behavior and have not been run.
The ``owner`` fixture creates a private temporary database and disables network,
journal and EDDN work. A reviewed synthetic runner must bind the delivered source.
"""

from dataclasses import replace
from datetime import timedelta
from threading import Event, Thread

import pytest

from emerit import mineral_search, ship_role_reader, ship_roles
from emerit.app import engine as engine_module
from emerit.app.jobs import Job, Scheduler
from emerit.collector import prepare_database
from tests.test_fleet_context_snapshot_20261112 import _commit, _seed
from tests.test_ship_roles_engine import NOW
from tests.test_ship_roles_engine import owner as owner


@pytest.fixture
def retry_rig(owner, monkeypatch):
    engine, settings, _captured = owner
    _seed(engine, settings)
    previous = engine.role_snapshot()
    assert previous is not None
    now = [NOW]
    elapsed = [1000.0]
    monkeypatch.setattr(engine, "clock", lambda: now[0])
    monkeypatch.setattr(engine_module.time, "monotonic", lambda: elapsed[0])
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    events = []
    scheduler = Scheduler(
        clock=lambda: now[0],
        on_start=lambda job, trigger: events.append(("start", job.name, trigger)),
        on_run=lambda job, status: events.append(("end", job.name, status, job.running)),
        record=lambda job, trigger, started, finished, status, summary: events.append(
            ("record", job.name, status, summary)
        ),
    )
    last_success = NOW - timedelta(hours=1)
    job = scheduler.add(Job("role_context", "synthetic roles", engine._job_role_context), last_finished_at=last_success)
    engine.scheduler = scheduler
    engine._role_inputs_changed("synthetic role input")
    now[0] += timedelta(seconds=2)
    elapsed[0] += 2
    assert scheduler.next_due() is job
    return engine, settings, scheduler, job, now, previous, last_success, elapsed, events


def _advance(rig, target):
    now, elapsed = rig[4], rig[7]
    seconds = (target - now[0]).total_seconds()
    assert seconds >= 0
    now[0] = target
    elapsed[0] += seconds


def _last_real_job_state(job):
    return (
        job.runs,
        job.failures,
        job.last_started_at,
        job.last_finished_at,
        job.last_ok_at,
        job.last_status,
        job.last_summary,
        job.last_outcome,
    )


def _fail_once_with_legacy_commit(rig, monkeypatch):
    engine, settings, scheduler, job, _now, _previous, _last_success, _elapsed, _events = rig
    original = ship_role_reader.read_document
    calls = []

    def document(connection):
        value = original(connection)
        calls.append(True)
        if len(calls) == 1:
            _commit(settings, "legacy")
        return value

    monkeypatch.setattr(ship_role_reader, "read_document", document)
    assert scheduler.run_job(job) == "erreur"
    assert job.last_summary == "RoleReadFailure: role_source_changed"
    assert len(calls) == 2
    return calls


def test_transient_role_failure_retries_after_quiet_without_early_reads(retry_rig, monkeypatch):
    engine, _settings, scheduler, job, now, previous, last_success, _elapsed, events = retry_rig
    calls = _fail_once_with_legacy_commit(retry_rig, monkeypatch)
    assert engine.role_snapshot() is None and engine._role_snapshot is previous
    assert job.last_ok_at == last_success
    assert job.due_at is not None and now[0] < job.due_at <= now[0] + timedelta(minutes=5)
    eligible = job.due_at
    last_real = _last_real_job_state(job)
    recorded = len([item for item in events if item[0] == "record"])

    # A direct worker request and many premature scheduler requests cannot read
    # the source, erase the scheduled recovery or turn a defer into success.
    with pytest.raises((mineral_search.SearchFailure, ship_role_reader.RoleReadFailure), match="roles_pending"):
        engine._roles_for_worker()
    for _ in range(20):
        scheduler.request("role_context", trigger="synthetic early request")
        if scheduler.next_due() is job:
            before_events = len(events)
            scheduler.run_job(job)
            emitted = events[before_events:]
            assert any(item[0] == "start" for item in emitted)
            assert any(item[0] == "end" and item[2] != "ok" and item[3] is False for item in emitted)
        assert len(calls) == 2
        assert _last_real_job_state(job) == last_real
        assert len([item for item in events if item[0] == "record"]) == recorded
        assert job.due_at is not None and job.due_at >= eligible
        assert "role_source_changed" in (job.last_summary or "")
        assert engine.role_snapshot() is None

    _advance(retry_rig, job.due_at + timedelta(milliseconds=1))
    assert scheduler.next_due() is job
    assert scheduler.run_job(job) == "ok"
    assert engine.role_snapshot() is not None
    assert engine._role_legacy_profile[1] == 55


def test_input_request_during_failed_read_is_not_lost(retry_rig, monkeypatch):
    engine, settings, scheduler, job, now, previous, last_success, _elapsed, _events = retry_rig
    entered, release = Event(), Event()
    errors = []
    original = ship_role_reader.read_document
    calls = []

    def document(connection):
        value = original(connection)
        calls.append(True)
        if len(calls) == 1:
            entered.set()
            if not release.wait(5):
                raise AssertionError("Synthetic writer did not finish")
        return value

    def writer():
        try:
            if not entered.wait(5):
                raise AssertionError("Synthetic reader did not start")
            _commit(settings, "legacy")
            engine._role_inputs_changed("synthetic concurrent role input")
        except BaseException as exc:
            errors.append(exc)
        finally:
            release.set()

    monkeypatch.setattr(ship_role_reader, "read_document", document)
    thread = Thread(target=writer, daemon=True)
    thread.start()
    try:
        assert scheduler.run_job(job) == "erreur"
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive() and not errors
    assert job.last_ok_at == last_success and engine.role_snapshot() is None
    assert engine._role_snapshot is previous
    assert job.due_at is not None and job.requested is not None
    _advance(retry_rig, job.due_at + timedelta(milliseconds=1))
    assert scheduler.next_due() is job
    status = scheduler.run_job(job)
    if status == "roles_pending":
        assert engine.role_snapshot() is None and job.due_at is not None
        _advance(retry_rig, job.due_at + timedelta(milliseconds=1))
        assert scheduler.next_due() is job
        status = scheduler.run_job(job)
    assert status == "ok"
    assert engine.role_snapshot() is not None and engine._role_legacy_profile[1] == 55


def test_repeated_real_attempts_remain_spaced_despite_generation_churn(retry_rig, monkeypatch):
    engine, _settings, scheduler, job, now, _previous, last_success, elapsed, _events = retry_rig
    original = engine._read_role_inputs
    reads = []

    def transient(connection):
        reads.append(True)
        if len(reads) <= 5:
            raise ship_role_reader.RoleReadFailure("role_source_changed")
        return original(connection)

    monkeypatch.setattr(engine, "_read_role_inputs", transient)
    for expected_reads in range(1, 6):
        started = elapsed[0]
        assert scheduler.run_job(job) == "erreur"
        assert len(reads) == expected_reads and job.last_ok_at == last_success
        last_real = _last_real_job_state(job)
        for _ in range(10):
            engine._role_inputs_changed("synthetic generation churn")
            assert len(reads) == expected_reads
        assert job.due_at is not None
        if job.due_at - now[0] < timedelta(seconds=5):
            _advance(retry_rig, job.due_at)
            if scheduler.next_due() is job:
                scheduler.run_job(job)
            assert len(reads) == expected_reads and _last_real_job_state(job) == last_real
        minimum_remaining = max(0.0, started + 5.0 - elapsed[0])
        assert job.due_at is not None
        assert timedelta(seconds=minimum_remaining) <= job.due_at - now[0] <= timedelta(minutes=5)
        assert sum(item is job for item in scheduler.jobs) == 1
        _advance(retry_rig, job.due_at + timedelta(milliseconds=1))
        assert scheduler.next_due() is job
    assert scheduler.run_job(job) == "ok"
    assert len(reads) == 6 and engine.role_snapshot() is not None


def test_other_role_failure_does_not_start_transient_retry(retry_rig, monkeypatch):
    engine, _settings, scheduler, job, _now, _previous, last_success, _elapsed, _events = retry_rig

    def fail(_connection):
        raise ship_role_reader.RoleReadFailure("role_source_incomplete")

    monkeypatch.setattr(engine, "_read_role_inputs", fail)
    assert scheduler.run_job(job) == "erreur"
    assert job.last_ok_at == last_success
    assert job.due_at is None and job.requested is None


def test_concurrent_request_during_early_dispatch_is_not_erased(retry_rig, monkeypatch):
    engine, _settings, scheduler, job, _now, _previous, _last_success, _elapsed, events = retry_rig
    calls = _fail_once_with_legacy_commit(retry_rig, monkeypatch)
    last_real = _last_real_job_state(job)
    eligible = job.due_at
    revision = job.inputs_revision
    recorded = len([item for item in events if item[0] == "record"])

    def requested_during_dispatch(current, trigger):
        events.append(("start", current.name, trigger))
        scheduler.request("role_context", trigger="synthetic concurrent request", inputs_changed=True)

    scheduler.on_start = requested_during_dispatch
    # Dispatch directly to model a due-time race independent of request clamping.
    scheduler.run_job(job)
    assert len(calls) == 2 and engine.role_snapshot() is None
    assert _last_real_job_state(job) == last_real
    assert len([item for item in events if item[0] == "record"]) == recorded
    assert job.running is False and job.inputs_revision == revision + 1
    assert job.requested == "synthetic concurrent request"
    assert job.due_at is not None and job.due_at >= eligible
    assert events[-1][0] == "end" and events[-1][2] != "ok" and events[-1][3] is False


def test_direct_failure_then_early_job_without_history_stays_pending(owner, monkeypatch):
    engine, settings, _captured = owner
    _seed(engine, settings)
    now, elapsed, events = [NOW], [1000.0], []
    monkeypatch.setattr(engine, "clock", lambda: now[0])
    monkeypatch.setattr(engine_module.time, "monotonic", lambda: elapsed[0])
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    scheduler = Scheduler(
        clock=lambda: now[0],
        on_start=lambda job, trigger: events.append(("start", job.name, trigger)),
        on_run=lambda job, status: events.append(("end", job.name, status, job.running)),
        record=lambda job, trigger, started, finished, status, summary: events.append(
            ("record", job.name, status, summary)
        ),
    )
    job = scheduler.add(Job("role_context", "synthetic roles", engine._job_role_context))
    engine.scheduler = scheduler
    engine._role_inputs_changed("synthetic input")
    original = ship_role_reader.read_document
    calls = []

    def document(connection):
        value = original(connection)
        calls.append(True)
        if len(calls) == 1:
            _commit(settings, "legacy")
        return value

    monkeypatch.setattr(ship_role_reader, "read_document", document)
    with pytest.raises(ship_role_reader.RoleReadFailure, match="role_source_changed"):
        engine._roles_for_worker()
    assert len(calls) == 2 and engine.role_snapshot() is None
    assert job.due_at is not None and job.due_at > now[0]
    assert job.last_status is None and job.last_started_at is None and job.last_finished_at is None
    assert job.last_ok_at is None and job.runs == 0 and job.failures == 0
    scheduler.run_job(job)  # Deliberate early dispatch with no previous Scheduler run.
    assert len(calls) == 2 and engine.role_snapshot() is None
    assert job.due_at is not None and job.due_at > now[0] and job.running is False
    assert job.last_status is None and job.last_started_at is None and job.last_finished_at is None
    assert job.last_ok_at is None and job.runs == 0 and job.failures == 0
    assert not any(item[0] == "record" for item in events)
    assert events[-1] == ("end", "role_context", "roles_pending", False)


def test_wall_clock_jumps_do_not_cause_early_read_and_next_request_can_recover(retry_rig, monkeypatch):
    engine, _settings, scheduler, job, now, _previous, _last_success, elapsed, _events = retry_rig
    calls = _fail_once_with_legacy_commit(retry_rig, monkeypatch)
    last_real = _last_real_job_state(job)
    # A wall-clock jump forward is not elapsed monotonic time.
    now[0] += timedelta(days=1)
    if scheduler.next_due() is job:
        scheduler.run_job(job)
    assert len(calls) == 2 and _last_real_job_state(job) == last_real
    assert job.due_at is not None and engine.role_snapshot() is None
    # After a backward jump, an explicit new request can recover once the
    # monotonic interval has elapsed; the global Scheduler still uses wall time.
    now[0] -= timedelta(days=2)
    elapsed[0] += 301
    now[0] += timedelta(seconds=301)
    scheduler.request("role_context", trigger="synthetic new source request")
    assert scheduler.next_due() is job
    assert scheduler.run_job(job) == "ok"
    assert engine.role_snapshot() is not None


def test_stopping_during_pending_retry_prevents_further_reads(retry_rig, monkeypatch):
    engine, _settings, scheduler, job, _now, _previous, last_success, _elapsed, events = retry_rig
    calls = _fail_once_with_legacy_commit(retry_rig, monkeypatch)
    recorded = len([item for item in events if item[0] == "record"])
    _advance(retry_rig, job.due_at + timedelta(milliseconds=1))
    engine.stop_event.set()
    scheduler.run_job(job)
    assert len(calls) == 2 and engine.role_snapshot() is None
    assert job.due_at is None and job.requested is None
    assert job.last_ok_at == last_success
    assert len([item for item in events if item[0] == "record"]) == recorded
    assert not events or events[-1][0] != "end" or events[-1][2] != "ok"


def test_replaced_engine_does_not_reuse_old_pending_receipt(retry_rig, monkeypatch):
    old, settings, scheduler, job, _now, _previous, _last_success, _elapsed, _events = retry_rig
    calls = _fail_once_with_legacy_commit(retry_rig, monkeypatch)
    new_settings = replace(settings, data_dir=settings.data_dir.parent / "synthetic_replacement")
    prepare_database(new_settings)
    new = engine_module.AppEngine(
        new_settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW, background_writes=False
    )
    try:
        new._job_role_context()
        assert new.role_snapshot() is not None and new.role_snapshot().document.status == "absent"
        old_reads = len(calls)
        old.stop_event.set()
        _advance(retry_rig, job.due_at + timedelta(milliseconds=1))
        scheduler.run_job(job)
        assert len(calls) == old_reads and old.role_snapshot() is None
        assert job.due_at is None and job.requested is None
        assert new.role_snapshot().document.status == "absent"
    finally:
        new.stop()


def test_ranking_waiting_for_equivalent_roles_resumes_once(owner, monkeypatch):
    engine, _settings, _captured = owner
    _seed(engine, engine.settings)
    monkeypatch.setattr(engine_module.candidate_engine, "now_iso", lambda: NOW.isoformat())
    engine._job_candidates()
    assert engine.ranking_still_current(engine.ranking_epoch())
    now = [NOW]
    elapsed = [1000.0]
    monkeypatch.setattr(engine, "clock", lambda: now[0])
    monkeypatch.setattr(engine_module.time, "monotonic", lambda: elapsed[0])
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    scheduler = Scheduler(clock=lambda: now[0])
    role_job = scheduler.add(Job("role_context", "synthetic roles", engine._job_role_context))
    ranking_job = scheduler.add(
        Job("candidates", "synthetic ranking", engine._job_candidates, interval=timedelta(minutes=30))
    )
    engine.scheduler = scheduler
    prior = engine._role_snapshot
    original = engine._read_role_inputs
    calls = []

    def fail_once(connection):
        calls.append(True)
        if len(calls) == 1:
            raise ship_role_reader.RoleReadFailure("role_source_changed")
        return original(connection)

    monkeypatch.setattr(engine, "_read_role_inputs", fail_once)
    engine._role_inputs_changed("synthetic input")
    now[0] += timedelta(seconds=2)
    elapsed[0] += 2
    assert scheduler.run_job(role_job) == "erreur"
    retry_due = role_job.due_at
    assert retry_due is not None and retry_due > now[0]
    scheduler.request("candidates", trigger="synthetic ranking requested")
    assert scheduler.run_job(ranking_job) != "ok"
    assert engine.role_snapshot() is None
    assert not engine.ranking_still_current(engine.ranking_epoch())

    target = retry_due + timedelta(milliseconds=1)
    elapsed[0] += (target - now[0]).total_seconds()
    now[0] = target
    assert scheduler.run_job(role_job) == "ok"
    fresh = engine.role_snapshot()
    assert fresh is not None and fresh.fingerprint == prior.fingerprint
    assert ranking_job.due_at is not None and ranking_job.due_at <= now[0] + timedelta(seconds=5)
    target = ranking_job.due_at + timedelta(milliseconds=1)
    elapsed[0] += (target - now[0]).total_seconds()
    now[0] = target
    assert scheduler.run_job(ranking_job) == "ok"
    assert engine.ranking_still_current(engine.ranking_epoch())
    after_ranking_due = ranking_job.due_at
    assert ranking_job.requested is None and after_ranking_due is not None and after_ranking_due > now[0]
    assert scheduler.run_job(role_job) == "ok"
    assert ranking_job.requested is None and ranking_job.due_at == after_ranking_due


def test_equivalent_role_receipt_without_waiting_ranking_does_not_request_one(owner, monkeypatch):
    engine, _settings, _captured = owner
    _seed(engine, engine.settings)
    previous = engine.role_snapshot()
    assert previous is not None
    scheduler = Scheduler(clock=lambda: NOW)
    role_job = scheduler.add(Job("role_context", "synthetic roles", engine._job_role_context))
    ranking_job = scheduler.add(
        Job("candidates", "synthetic ranking", lambda: "synthetic", interval=timedelta(minutes=30))
    )
    initial_due = ranking_job.due_at
    engine.scheduler = scheduler
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    engine._role_inputs_changed("synthetic input")
    assert scheduler.run_job(role_job) == "ok"
    assert engine.role_snapshot() is not None and engine.role_snapshot().fingerprint == previous.fingerprint
    assert ranking_job.requested is None and ranking_job.due_at == initial_due


@pytest.mark.parametrize("reason", ["role_source_changed", "role_source_unstable"])
def test_same_exception_reused_after_a_real_retry_is_rearmed(retry_rig, monkeypatch, reason):
    engine, _settings, scheduler, job, _now, _previous, _last_success, _elapsed, _events = retry_rig
    failure = ship_role_reader.RoleReadFailure(reason)
    original = engine._read_role_inputs
    reads = []

    def reused(connection):
        reads.append(True)
        if len(reads) <= (4 if reason == "role_source_unstable" else 2):
            raise failure
        return original(connection)

    monkeypatch.setattr(engine, "_read_role_inputs", reused)
    expected = "roles_pending" if reason == "role_source_unstable" else "erreur"
    assert scheduler.run_job(job) == expected
    assert job.due_at is not None
    _advance(retry_rig, job.due_at + timedelta(milliseconds=1))
    assert scheduler.run_job(job) == expected
    attempts = 4 if reason == "role_source_unstable" else 2
    assert len(reads) == attempts and job.due_at is not None and job.requested is not None
    _advance(retry_rig, job.due_at + timedelta(milliseconds=1))
    assert scheduler.run_job(job) == "ok"
    assert len(reads) == attempts + 1 and engine.role_snapshot() is not None


def test_unstable_attempt_is_recorded_pending_then_succeeds(retry_rig, monkeypatch):
    engine, _settings, scheduler, job, _now, _previous, last_success, _elapsed, events = retry_rig
    original = engine._read_role_inputs
    monkeypatch.setattr(
        engine,
        "_read_role_inputs",
        lambda _connection: (_ for _ in ()).throw(ship_role_reader.RoleReadFailure("role_source_unstable")),
    )
    assert scheduler.run_job(job) == "roles_pending"
    assert job.runs == 1 and job.failures == 0 and job.last_ok_at == last_success
    assert job.last_status == "roles_pending" and not job.last_summary and job.due_at is not None
    assert any(item[0] == "record" and item[2] == "roles_pending" for item in events)
    _advance(retry_rig, job.due_at + timedelta(milliseconds=1))
    monkeypatch.setattr(engine, "_read_role_inputs", original)
    assert scheduler.run_job(job) == "ok" and engine.role_snapshot() is not None


def test_unstable_attempt_does_not_erase_an_unresolved_prior_error(retry_rig, monkeypatch):
    engine, _settings, scheduler, job, _now, _previous, last_success, _elapsed, events = retry_rig
    job.last_status = "erreur"
    job.last_summary = "synthetic storage failure"
    job.last_outcome = "storage"
    job.last_finished_at = last_success
    job.failures = 1
    monkeypatch.setattr(
        engine,
        "_read_role_inputs",
        lambda _connection: (_ for _ in ()).throw(ship_role_reader.RoleReadFailure("role_source_unstable")),
    )
    assert scheduler.run_job(job) == "roles_pending"
    assert (job.last_status, job.last_summary, job.last_outcome, job.last_finished_at) == (
        "erreur",
        "synthetic storage failure",
        "storage",
        last_success,
    )
    assert job.runs == 1 and job.failures == 1 and job.last_ok_at == last_success and job.due_at is not None
    assert any(item[0] == "record" and item[2] == "roles_pending" for item in events)
    emitted = []
    monkeypatch.setattr(engine, "_emit", lambda kind, data: emitted.append((kind, data)))
    engine._job_done(job, "roles_pending")
    assert emitted[-1][1]["status"] == "roles_pending" and emitted[-1][1]["summary"] == ""


def test_unstable_network_attempt_still_counts_for_its_floor():
    scheduler = Scheduler(clock=lambda: NOW)

    def unstable():
        raise ship_role_reader.RoleReadFailure("role_source_unstable")

    job = scheduler.add(
        Job("role_context", "synthetic network job", unstable, network=True, min_gap=timedelta(minutes=30))
    )
    assert scheduler.run_job(job) == "erreur"
    assert job.last_finished_at == NOW and job.failures == 1
    scheduler.request("role_context", trigger="synthetic")
    assert job.due_at is not None and job.due_at >= NOW + timedelta(minutes=30)


def test_stopping_during_an_unstable_read_does_not_promise_a_retry(retry_rig, monkeypatch, caplog):
    engine, _settings, scheduler, job, _now, _previous, _last_success, _elapsed, _events = retry_rig

    def unstable(_connection):
        engine.stop_event.set()
        raise ship_role_reader.RoleReadFailure("role_source_unstable")

    monkeypatch.setattr(engine, "_read_role_inputs", unstable)
    with caplog.at_level("INFO", logger="emerit.app.jobs"):
        assert scheduler.run_job(job) == "roles_pending"
    assert job.requested is None and job.due_at is None and engine.role_snapshot() is None
    assert "observation is unstable" in caplog.text and "retry is pending" not in caplog.text


def test_ranking_requested_during_unstable_retry_waits_then_is_requested_again(retry_rig, monkeypatch):
    engine, _settings, scheduler, role_job, _now, _previous, _last_success, _elapsed, _events = retry_rig
    ranking = scheduler.add(Job("candidates", "synthetic ranking", engine._job_candidates))
    original = engine._read_role_inputs

    def unstable(_connection):
        raise ship_role_reader.RoleReadFailure("role_source_unstable")

    monkeypatch.setattr(engine, "_read_role_inputs", unstable)
    assert scheduler.run_job(role_job) == "roles_pending" and role_job.due_at is not None
    monkeypatch.setattr(engine, "_job_candidates_spooled", lambda _scope: engine._roles_for_worker())
    assert scheduler.run_job(ranking) == "roles_pending"
    assert ranking.runs == 1 and ranking.failures == 0 and ranking.last_ok_at is None
    assert ranking.last_status == "roles_pending" and not ranking.last_summary
    assert engine._role_retry_waiting_ranking
    _advance(retry_rig, role_job.due_at + timedelta(milliseconds=1))
    monkeypatch.setattr(engine, "_read_role_inputs", original)
    assert scheduler.run_job(role_job) == "ok"
    assert engine.role_snapshot() is not None and ranking.requested is not None and ranking.due_at is not None


@pytest.mark.parametrize("reason", ["role_source_changed", "role_source_unstable"])
def test_new_role_receipt_between_ranking_error_and_catch_is_not_invalidated(owner, monkeypatch, reason):
    engine, settings, _captured = owner
    _seed(engine, settings)
    scheduler = Scheduler(clock=lambda: NOW)
    scheduler.add(Job("role_context", "synthetic roles", engine._job_role_context))
    ranking = scheduler.add(Job("candidates", "synthetic ranking", engine._job_candidates))
    engine.scheduler = scheduler
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    old = engine.role_snapshot()
    admitted = []
    original = engine_module.AppEngine._coherent_role_read
    calls = []

    def fail_old_read(connection, read):
        calls.append(True)
        if len(calls) == 1:
            raise ship_role_reader.RoleReadFailure(reason)
        return original(connection, read)

    def admit_new_receipt():
        engine._role_inputs_changed("new synthetic input")
        engine._job_role_context()
        admitted.append(engine.role_snapshot())

    def stale_result(scope):
        connection = engine._read()
        scope.callback(admit_new_receipt)
        scope.callback(connection.close)
        return engine._read_role_inputs(connection)

    monkeypatch.setattr(engine_module.AppEngine, "_coherent_role_read", staticmethod(fail_old_read))
    monkeypatch.setattr(engine, "_job_candidates_spooled", stale_result)
    with pytest.raises(ship_role_reader.RoleReadFailure, match=reason):
        engine._job_candidates()
    assert admitted[0] is not None and admitted[0] is not old
    assert engine.role_snapshot() is admitted[0]
    assert ranking.requested is not None and ranking.due_at is not None
    assert engine._role_retry_sequence == 0


@pytest.mark.parametrize(("language", "label"), [("fr", "en attente"), ("en", "pending")])
@pytest.mark.parametrize("attempted", [False, True])
def test_deferred_scheduler_event_shows_translated_pending(owner, monkeypatch, language, label, attempted):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from emerit import i18n
    from emerit.app.jobs import RoleRetryDeferred
    from emerit.app.qt import MainWindow

    engine, settings, _captured = owner
    app = QApplication.instance() or QApplication([])
    saved = i18n.capture_interface()
    window = None
    try:
        assert i18n.preview(language)
        window = MainWindow(engine, settings)
        monkeypatch.setattr(engine, "_emit", window.on_engine_event)
        scheduler = Scheduler(clock=lambda: NOW, on_run=engine._job_done)

        def defer():
            if attempted:
                raise ship_role_reader.RoleReadFailure("role_source_unstable")
            raise RoleRetryDeferred(timedelta(seconds=5))

        job = scheduler.add(Job("role_context", "synthetic roles", defer))
        assert scheduler.run_job(job) == "roles_pending"
        text = window.statusBar().currentMessage()
        assert label in text and "roles_pending" not in text and "role_source_unstable" not in text
        assert "()" not in text
        assert job.last_status == ("roles_pending" if attempted else None)
        assert job.runs == int(attempted) and job.failures == 0 and job.last_ok_at is None
    finally:
        if window is not None:
            window.close()
        i18n.restore_interface(saved)
        app.processEvents()


@pytest.mark.parametrize("reason", ["role_source_changed", "role_source_unstable"])
def test_failure_after_receiving_roles_within_same_ranking_arms_retry(owner, monkeypatch, reason):
    engine, settings, _captured = owner
    _seed(engine, settings)
    now, elapsed = [NOW], [1000.0]
    monkeypatch.setattr(engine, "clock", lambda: now[0])
    monkeypatch.setattr(engine_module.time, "monotonic", lambda: elapsed[0])
    scheduler = Scheduler(clock=lambda: now[0])
    role_job = scheduler.add(Job("role_context", "synthetic roles", engine._job_role_context))
    scheduler.add(Job("candidates", "synthetic ranking", engine._job_candidates))
    engine.scheduler = scheduler
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    engine._role_inputs_changed("synthetic input")
    original = engine_module.AppEngine._coherent_role_read
    calls = []

    def read_then_fail(connection, read):
        calls.append(True)
        if len(calls) == 2 or reason == "role_source_unstable" and len(calls) == 3:
            raise ship_role_reader.RoleReadFailure(reason)
        return original(connection, read)

    def calculate(scope):
        connection = engine._read()
        scope.callback(connection.close)
        return engine._worker_role_inputs(connection)

    monkeypatch.setattr(engine_module.AppEngine, "_coherent_role_read", staticmethod(read_then_fail))
    monkeypatch.setattr(engine, "_job_candidates_spooled", calculate)
    with pytest.raises(ship_role_reader.RoleReadFailure, match=reason):
        engine._job_candidates()
    attempts = 3 if reason == "role_source_unstable" else 2
    assert len(calls) == attempts
    assert engine.role_snapshot() is None and engine._role_retry_sequence == 1
    assert role_job.requested is not None and role_job.due_at == NOW + timedelta(seconds=2)
    assert engine._role_retry_waiting_ranking is True
    now[0] += timedelta(seconds=2)
    elapsed[0] += 2
    assert scheduler.next_due() is role_job
    assert scheduler.run_job(role_job) == "roles_pending"
    assert len(calls) == attempts and engine.role_snapshot() is None
    assert role_job.due_at is not None and role_job.due_at >= NOW + timedelta(seconds=5)
    seconds = (role_job.due_at - now[0]).total_seconds() + 0.001
    now[0] += timedelta(seconds=seconds)
    elapsed[0] += seconds
    assert scheduler.next_due() is role_job
    assert scheduler.run_job(role_job) == "ok"
    assert len(calls) == attempts + 1 and engine.role_snapshot() is not None


@pytest.mark.parametrize("reason", ["role_source_changed", "role_source_unstable"])
def test_absent_role_reread_arms_the_ranking_retry(owner, monkeypatch, reason):
    engine, settings, _captured = owner
    _seed(engine, settings)
    scheduler = Scheduler(clock=lambda: NOW)
    role_job = scheduler.add(Job("role_context", "synthetic roles", engine._job_role_context))
    scheduler.add(Job("candidates", "synthetic ranking", engine._job_candidates))
    engine.scheduler = scheduler
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    monkeypatch.setattr(engine_module.time, "monotonic", lambda: 1000.0)
    engine._role_inputs_changed("synthetic input")
    original = engine_module.AppEngine._coherent_role_read
    calls = []

    def fail_second(connection, read):
        calls.append(True)
        if len(calls) == 2:
            raise ship_role_reader.RoleReadFailure(reason)
        return original(connection, read)

    def calculate(scope):
        engine._job_role_context()
        roles = replace(engine.role_snapshot(), document=ship_roles.RoleDocument())
        connection = engine._read()
        scope.callback(connection.close)
        return engine._ranking_evaluation_inputs(
            connection, roles, engine._role_legacy_profile, settings, engine.rules, NOW
        )

    monkeypatch.setattr(engine_module.AppEngine, "_coherent_role_read", staticmethod(fail_second))
    monkeypatch.setattr(engine, "_job_candidates_spooled", calculate)
    with pytest.raises(ship_role_reader.RoleReadFailure, match=reason):
        engine._job_candidates()
    assert len(calls) == 2 and engine.role_snapshot() is None
    assert role_job.requested is not None and engine._role_retry_waiting_ranking
