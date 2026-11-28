# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Native Engine producer snapshot and writer-bound ranking publication."""

import copy
import json
import sqlite3
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import timedelta
from threading import Event
from types import SimpleNamespace

import pytest

from emerit import i18n, market_selection, ranking_admission, trials
from emerit.app import engine as engine_module
from emerit.app import present
from emerit.app.jobs import Job
from emerit.powerplay import cycle_id
from emerit.storage import db, repo
from tests.test_candidates import _market, _res, _ring, _site, _station, _system
from tests.test_d418_derived_consistency import _seed
from tests.test_ship_roles_engine import NOW, _changed_document, _external_roles

pytest_plugins = ("tests.test_ship_roles_engine",)


@pytest.fixture(autouse=True)
def frozen_candidate_commit_clock(monkeypatch):
    monkeypatch.setattr(engine_module.candidate_engine, "now_iso", lambda: NOW.isoformat())


def _begin_candidate_attempt(engine):
    job = Job("candidates", "Synthetic", engine._job_candidates, last_started_at=NOW)
    engine._job_started(job, "synthetic")
    engine._job_candidates()
    job.runs += 1  # Scheduler updates this before its recording callback.
    return job


def _change_owner_aba(engine, change):
    from emerit import terms
    from emerit.records import EventRow

    if change == "profile":
        original = engine.settings.reference_system
        engine._replace_configuration_settings(reference_system="Synthetic transient")
        engine._replace_configuration_settings(reference_system=original)
    elif change == "terms":
        original = terms.current()
        engine._install_configuration_terms("en" if original == "fr" else "fr")
        engine._install_configuration_terms(original)
    elif change == "live":
        rows = [
            EventRow(
                index,
                index * 10,
                engine_module.iso_utc(NOW),
                "FSDJump",
                address,
                name,
                None,
                None,
                json.dumps({"StarSystem": name, "SystemAddress": address}),
            )
            for index, (address, name) in enumerate(
                ((1001, "Synthetic A"), (1002, "Synthetic B"), (1001, "Synthetic A")), start=1
            )
        ]
        engine.live.feed_rows(rows)
    else:
        raise AssertionError(change)


def _foreign_commit_during_second_versions(engine, settings, monkeypatch):
    original = engine._ranking_job_versions
    calls = []

    def versions():
        result = original()
        calls.append(True)
        if len(calls) == 2:
            foreign = db.connect(settings.db_path)
            try:
                foreign.execute("BEGIN IMMEDIATE")
                repo.set_meta(foreign, "synthetic:last-version-foreign-commit", "yes")
                foreign.execute("COMMIT")
            finally:
                foreign.close()
        return result

    monkeypatch.setattr(engine, "_ranking_job_versions", versions)
    return calls


def test_real_empty_ranking_is_received_on_the_engine_writer(owner):
    engine, _settings, _requests = owner
    engine._job_candidates()
    publication = engine._ranking_publication
    assert publication is not None and publication.origin.writer is engine._job_conn
    assert publication.current and publication.proof.count == 0
    assert engine.last_candidates["run_id"] == publication.proof.run_id
    run = repo.latest_candidate_run(engine._job_conn)
    assert ranking_admission.parse_proof(json.loads(run["parameters"])) == publication.proof
    assert engine.last_candidates["generated_at"] == publication.proof.snapshot_at
    page = engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 20)
    assert page["ranking_state"] == "current" and page["ranking_snapshot_at"] == publication.proof.snapshot_at
    assert page["ranking_epoch"] == engine._ranking_epoch and engine.ranking_still_current(page["ranking_epoch"])
    # The sheet cache accepts strings, and reconstituting a value does not
    # preserve object identity.  Its token is only a RAM revocation fence.
    epoch_copy = page["ranking_epoch"].encode().decode()
    assert engine.ranking_epoch_matches(epoch_copy)
    assert not engine.ranking_epoch_matches(object())
    assert not engine.ranking_epoch_matches(epoch_copy + "0")


def test_navigation_can_borrow_from_the_current_ranking_batch_without_restarting_its_budget(owner, monkeypatch):
    engine, _, _ = owner
    writer = engine._connection()
    with writer:
        writer.execute("BEGIN IMMEDIATE")
        for address in range(9500, 9542):
            _system(writer, address, f"Synthetic {address}", "Edmund Mahon", "Fortified", address - 9500)
            _res(writer, address, "res_hazardous", "eddn", 3)
    engine._job_role_context()

    def ranked_rows():
        rows = writer.execute(
            "SELECT * FROM candidates WHERE run_id=(SELECT MAX(run_id) FROM candidate_runs) ORDER BY rank"
        )
        return [tuple(row[key] for key in row.keys() if key not in ("candidate_id", "run_id")) for row in rows]

    engine._job_candidates()
    baseline = ranked_rows()
    clock = [100.0]
    monkeypatch.setattr(engine_module, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=lambda _seconds: None))
    batch_size = engine_module.candidate_engine.PACE_EVERY
    budget = engine_module.VISIBLE_READ_PACE_SECONDS
    waits = []
    count = 0
    generate = engine_module.candidate_engine.generate_messages

    def during_generation(*args, **kwargs):
        sink = kwargs["_stream_sink"]

        def visit_after_row(candidate):
            nonlocal count
            count += 1

            def wait_for_read(timeout):
                # The first view finishes early. Further clicks keep asking for the whole allowance.
                spent = min(timeout, budget / 40) if count == 2 else timeout
                waits.append((count, spent))
                clock[0] += spent
                return True

            engine._priority_visit = (
                SimpleNamespace(yield_to_priority_read=wait_for_read)
                if count == 2 or 7 <= count <= 2 * batch_size
                else None
            )
            sink(candidate)

        try:
            return generate(*args, **dict(kwargs, _stream_sink=visit_after_row))
        finally:
            engine._priority_visit = None

    monkeypatch.setattr(engine_module.candidate_engine, "generate_messages", during_generation)
    engine._job_candidates()
    assert ranked_rows() == baseline
    assert count == engine._ranking_publication.proof.count and count >= 2 * batch_size
    assert waits and waits[0][0] == 2
    assert any(7 <= row < batch_size for row, _ in waits)
    for start in (0, batch_size):
        spent = sum(duration for row, duration in waits if start < row <= start + batch_size)
        assert 0 < spent <= budget + 1e-9


def test_consecutive_archive_batches_leave_the_global_ranking_time_to_run(owner, monkeypatch):
    engine, _, _ = owner
    now = [1.0]
    waits = []
    monkeypatch.setattr(engine_module, "time", SimpleNamespace(monotonic=lambda: now[0]))

    def use_budget(timeout):
        waits.append(timeout)
        now[0] += timeout
        return False

    with engine._archive_batch_writing():
        first = engine._archive_batch_done
        monkeypatch.setattr(first, "wait", use_budget)
        engine._pace_global_ranking_for_archive()
    assert first.is_set()
    with engine._archive_batch_writing():
        second = engine._archive_batch_done
        monkeypatch.setattr(second, "wait", use_budget)
        engine._pace_ranking_preparation()
        assert waits == [engine_module.ARCHIVE_WRITE_PACE_SECONDS]
        now[0] += waits[0] + 0.001
        engine._pace_ranking_preparation()
    assert second.is_set() and engine._archive_batch_done is None
    engine._pace_global_ranking_for_archive()
    assert waits == [engine_module.ARCHIVE_WRITE_PACE_SECONDS] * 2


def test_candidate_job_bookkeeping_preserves_its_admitted_publication(owner):
    engine, _settings, _requests = owner
    job = _begin_candidate_attempt(engine)
    epoch = engine.ranking_epoch()
    assert engine.ranking_still_current(epoch)
    engine._record_job(job, "synthetic", NOW, NOW, "ok", "done")
    assert engine.ranking_still_current(epoch)


def test_background_validation_leaves_the_engine_writer_free(owner, monkeypatch):
    engine, _settings, _requests = owner
    spool_type = engine_module.candidate_engine._RankingSpool
    read_frames = spool_type.frames
    callbacks = []

    def record_action():
        with engine._job_lock:
            target = engine._connection()
            target.execute("BEGIN IMMEDIATE")
            repo.set_meta(target, "synthetic:action-during-preparation", "saved")
            target.execute("COMMIT")

    with ThreadPoolExecutor(max_workers=1) as other:
        prepare = engine_module.candidate_engine.prepare_ranking_store

        def prepare_while_writing(rows, **kwargs):
            def observed_frames(spool):
                if not callbacks:
                    callbacks.append(other.submit(record_action))
                    callbacks[0].result(timeout=5)
                yield from read_frames(spool)

            with monkeypatch.context() as patch:
                patch.setattr(spool_type, "frames", observed_frames)
                return prepare(rows, **kwargs)

        monkeypatch.setattr(engine_module.candidate_engine, "prepare_ranking_store", prepare_while_writing)
        engine._job_candidates()
    assert len(callbacks) == 1 and repo.get_meta(engine._job_conn, "synthetic:action-during-preparation") == "saved"
    assert engine._ranking_publication.proof.freshness == "dated"


@pytest.mark.parametrize("streamed", [True, False])
def test_visible_board_receives_time_in_each_stage_before_the_ranking_takes_the_writer(
    owner, monkeypatch, caplog, streamed
):
    from emerit.app import navigation_trace

    engine, settings, _requests = owner
    writer = engine._connection()
    _system(writer, 9500, "Kamadhenu", settings.power, "Stronghold")
    _system(writer, 9501, "Synthetic target", "Edmund Mahon", "Fortified", 5)
    _res(writer, 9501, "res_hazardous", "eddn", 3)
    engine._job_role_context()
    if not streamed:
        generate = engine_module.candidate_engine.generate_messages

        def return_candidates(*args, **kwargs):
            kwargs.pop("_stream_sink")
            return generate(*args, **kwargs)

        monkeypatch.setattr(engine_module.candidate_engine, "generate_messages", return_candidates)
    visit = navigation_trace.Visit("strategy", "now", 0)
    visit.window_visible(True)
    engine.prioritize_navigation_read(visit, lambda: None)
    monkeypatch.setattr(engine_module, "VISIBLE_READ_PACE_SECONDS", 0)
    with caplog.at_level("INFO"), visit.board_work(1):
        engine._job_candidates()
    stage = ""
    pauses = set()
    for message in caplog.messages:
        if message.startswith("calculation_stage "):
            stage = message.split("stage=")[1].split()[0]
        elif "event=ranking_yield " in message:
            pauses.add(stage)
    assert {"ordered", "rows_ready", "sealed"} <= pauses
    assert pauses <= {"generation_started", "ordered", "rows_ready", "sealed"}
    assert engine._ranking_publication.current and engine._ranking_publication.proof.count > 0


def test_real_scheduler_records_one_candidate_job_and_preserves_current_photo(owner, monkeypatch):
    engine, _settings, _requests = owner
    original = engine_module.candidate_engine.generate_messages
    bound = []

    def capture(_connection, _settings, rules, **kwargs):
        bound.append(kwargs["rules_source"] is not None and kwargs["rules_source"].rules is rules)
        return original(_connection, _settings, rules, **kwargs)

    monkeypatch.setattr(engine_module.candidate_engine, "generate_messages", capture)
    job = Job("candidates", "Synthetic", engine._job_candidates, requested="synthetic")
    assert engine.scheduler.run_job(job) == "ok"
    assert bound == [True]
    assert engine._rules_source.rules is engine.rules
    epoch = engine.ranking_epoch()
    assert engine.ranking_still_current(epoch)
    rows = engine._job_conn.execute("SELECT job,trigger,status FROM job_runs WHERE job='candidates'").fetchall()
    assert [tuple(row) for row in rows] == [("candidates", "synthetic", "ok")]
    assert repo.get_meta(engine._job_conn, "job:candidates:finished_at") == engine_module.iso_utc(NOW)


@pytest.mark.parametrize("previous_table", [False, True])
def test_startup_verifies_the_saved_ranking_on_its_ordinary_deadline(owner, previous_table):
    engine, settings, _requests = owner
    if previous_table:
        engine._job_candidates()
    engine.stop()
    restarted = engine_module.AppEngine(
        replace(settings, jobs_enabled=True), clock=lambda: NOW, enable_journal=False, enable_eddn=False
    )
    try:
        restarted._register_jobs()
        job = restarted.scheduler.get("candidates")
        original_due = job.due_at
        restarted._job_role_context()
        restarted._job_derive()
        assert job.requested == "startup validation"
        assert job.due_at == (original_due if previous_table else NOW + engine_module.ROLE_CONTEXT_DELAY)
        description = job.describe(NOW)
        assert "vérification au démarrage" in present.job_row(description, NOW, lang=i18n.lang("fr"))[1]
        assert "startup check" in present.job_row(description, NOW, lang=i18n.lang("en"))[1]
        assert not restarted.ranking_still_current(restarted.ranking_epoch())
        assert restarted.scheduler.run_job(job) == "ok"
        assert job.requested is None and restarted.ranking_still_current(restarted.ranking_epoch())
        recorded = restarted._job_conn.execute("SELECT trigger,status FROM job_runs WHERE job='candidates'").fetchall()
        assert [tuple(row) for row in recorded] == [("startup validation", "ok")]
    finally:
        restarted.stop()


def test_initial_fleet_keeps_a_requested_manual_ranking(owner, monkeypatch):
    engine, _settings, _requests = owner
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    engine._register_jobs()
    engine.request("candidates")
    job = engine.scheduler.get("candidates")
    before = (job.requested, job.due_at, job.inputs_revision)
    engine._job_role_context()
    assert before[0] == "manuel" and (job.requested, job.due_at, job.inputs_revision) == before


def test_first_ranking_receives_roles_without_queuing_the_same_calculation_again(owner, monkeypatch):
    engine, _settings, _requests = owner
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    job = Job("candidates", "Synthetic", engine._job_candidates, requested="startup")
    engine.scheduler.add(job)
    assert engine.role_snapshot() is None

    assert engine.scheduler.run_job(job) == "ok"
    assert engine.role_snapshot() is not None
    assert engine.ranking_still_current(engine.ranking_epoch())
    assert job.requested is None


@contextmanager
def _startup_with_external_fleet(engine, monkeypatch, *, hold_notification=False):
    """Let a second worker receive the fleet after the ranking has opened its reader."""
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    job = engine.scheduler.add(Job("candidates", "Synthetic", engine._job_candidates, interval=timedelta(hours=3)))
    read = engine._worker_role_inputs
    received, release = Event(), Event()
    reads = []

    def on_roles(kind, _payload):
        if kind == "ship_roles":
            received.set()
            if hold_notification:
                assert release.wait(10)

    engine.subscribe(on_roles)
    with ThreadPoolExecutor(max_workers=1) as worker:

        def capture(connection):
            if not reads:
                reads.append(worker.submit(engine._job_role_context))
                if hold_notification:
                    assert received.wait(10)
                else:
                    reads[0].result(timeout=10)
            return read(connection)

        monkeypatch.setattr(engine, "_worker_role_inputs", capture)
        try:
            yield job
        finally:
            release.set()
            for future in reads:
                future.result(timeout=10)
            engine.unsubscribe(on_roles)


@pytest.mark.parametrize("other_request", [None, "before", "after"])
@pytest.mark.parametrize("dated", [False, True])
def test_startup_ranking_receives_fleet_from_another_worker_once(owner, monkeypatch, other_request, dated):
    engine, settings, _requests = owner
    generate = engine_module.candidate_engine.generate_messages
    delay = timedelta(minutes=7)
    freshness = []

    def market_request(kind, payload):
        if kind == "candidates":
            freshness.append(engine._ranking_publication.proof.freshness)
        before = other_request == "before" and kind == "job" and payload.get("running")
        after = other_request == "after" and kind == "candidates"
        if before or after:
            engine._request_safely("candidates", "markets", delay)

    def market_observation(*args, **kwargs):
        if dated:
            foreign = db.connect(settings.db_path)
            try:
                foreign.execute("BEGIN IMMEDIATE")
                repo.set_meta(foreign, "synthetic:observed-market", "changed")
                foreign.execute("COMMIT")
            finally:
                foreign.close()
        return generate(*args, **kwargs)

    engine.subscribe(market_request)
    monkeypatch.setattr(engine_module.candidate_engine, "generate_messages", market_observation)
    with _startup_with_external_fleet(engine, monkeypatch, hold_notification=dated) as job:
        assert engine.scheduler.run_job(job) == "ok"
    assert engine.role_snapshot() is not None
    assert freshness == ["dated" if dated else "current_at_commit"]
    assert engine._job_conn.execute("SELECT COUNT(*) FROM candidate_runs").fetchone()[0] == 1
    assert job.requested == ("markets" if other_request else None)
    assert job.inputs_revision == int(other_request is not None)
    assert job.due_at == NOW + (delay if other_request else job.interval)


@pytest.mark.parametrize("phase", ["notification", "dispatch", "before_dispatch"])
def test_first_fleet_received_during_start_notification_is_part_of_the_ranking(owner, monkeypatch, phase):
    engine, _settings, _requests = owner
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    job = engine.scheduler.add(Job("candidates", "Synthetic", engine._job_candidates, interval=timedelta(hours=3)))

    with ThreadPoolExecutor(max_workers=1) as worker:

        def receive_on_start(kind, payload):
            if kind == "job" and payload.get("running"):
                worker.submit(engine._job_role_context).result(timeout=10)

        if phase == "notification":
            engine.subscribe(receive_on_start)
        elif phase == "dispatch":
            started = engine.scheduler.on_start

            def receive_before_notification(job, trigger):
                worker.submit(engine._job_role_context).result(timeout=10)
                started(job, trigger)

            monkeypatch.setattr(engine.scheduler, "on_start", receive_before_notification)
        entered, release = Event(), Event()

        def pause_notification(kind, _payload):
            if kind == "ship_roles":
                entered.set()
                assert release.wait(10)

        if phase == "before_dispatch":
            engine.subscribe(pause_notification)
            read = worker.submit(engine._job_role_context)
            assert entered.wait(10)
        try:
            assert engine.scheduler.run_job(job) == "ok"
        finally:
            release.set()
        if phase == "before_dispatch":
            read.result(timeout=10)
    assert engine._ranking_publication.current and job.requested is None and job.due_at == NOW + job.interval


@pytest.mark.parametrize(
    "outcome",
    ["failed", "blocked", "deferred", "unpublished", "market_pending", "stopped", "new_fleet", "superseded", "pending"],
)
def test_external_initial_fleet_keeps_its_retry_until_publication(owner, monkeypatch, outcome):
    engine, settings, _requests = owner
    delay = timedelta(minutes=8)

    def interrupt(*args, **kwargs):
        if outcome == "blocked":
            raise engine_module.candidate_engine.RankingDataRejected("synthetic data")
        if outcome == "deferred":
            raise engine_module.JobDeferred(delay)
        if outcome == "unpublished":
            raise engine_module.candidate_engine.RankingMarketChanged("changed")
        if outcome in ("market_pending", "superseded", "pending"):
            engine._request_safely("candidates", "markets", delay)
        if outcome == "superseded":
            raise engine_module.RoleCaptureSuperseded("synthetic capture")
        if outcome == "pending":
            raise engine_module.RoleRetryPending("roles_pending")
        if outcome == "new_fleet":
            from tests.test_ship_roles_engine import _changed_document, _external_roles

            _external_roles(settings, _changed_document())
            engine._role_inputs_changed("synthetic fleet change")
            engine._job_role_context()
        if outcome == "stopped":
            engine.stop_event.set()
        raise RuntimeError("synthetic interruption")

    step = "generate_messages" if outcome in ("superseded", "pending") else "store_received"
    monkeypatch.setattr(engine_module.candidate_engine, step, interrupt)
    with _startup_with_external_fleet(engine, monkeypatch) as job:
        status = engine.scheduler.run_job(job)
    assert repo.latest_candidate_run(engine._job_conn) is None
    expected = {
        "deferred": "deferred",
        "unpublished": "deferred",
        "superseded": "roles_pending",
        "pending": "roles_pending",
    }
    assert status == expected.get(outcome, "erreur")
    if outcome == "blocked":
        assert job.blocked_inputs_revision == job.inputs_revision and job.requested is None
    elif outcome == "stopped":
        assert job.requested is None
    elif outcome == "unpublished":
        assert job.requested == "market selection changed during calculation"
    elif outcome in ("market_pending", "superseded", "pending"):
        assert job.requested == "markets" and job.due_at == NOW + delay
    elif outcome == "new_fleet":
        assert job.requested == "vaisseaux" and job.inputs_revision == 1
    else:
        assert job.requested and (outcome != "deferred" or job.due_at == NOW + delay)


def test_fleet_receipt_exposes_its_ranking_epoch_together_with_its_snapshot(owner, monkeypatch):
    engine, _settings, _requests = owner
    locks = engine._role_receipt_locks
    unlocked, resume = Event(), Event()
    before = engine.ranking_epoch()

    @contextmanager
    def pause_after_unlock(deadline):
        with locks(deadline):
            yield
        unlocked.set()
        assert resume.wait(10)

    monkeypatch.setattr(engine, "_role_receipt_locks", pause_after_unlock)
    with ThreadPoolExecutor(max_workers=1) as worker:
        reception = worker.submit(engine._job_role_context)
        try:
            assert unlocked.wait(10)
            assert engine.role_snapshot() is not None
            assert engine.ranking_epoch() != before
        finally:
            resume.set()
        reception.result(timeout=10)


def test_initial_fleet_can_join_the_worker_without_a_start_notification(owner, monkeypatch):
    engine, _settings, _requests = owner
    monkeypatch.setattr(engine.scheduler, "on_start", None)
    with _startup_with_external_fleet(engine, monkeypatch) as job:
        assert engine.scheduler.run_job(job) == "ok"
    assert repo.latest_candidate_run(engine._job_conn) is not None
    assert job.requested is None and job.due_at == NOW + job.interval


def test_new_database_fleet_after_storage_keeps_its_own_ranking_request(owner, monkeypatch):
    from emerit.collector import prepare_database

    engine, settings, _requests = owner
    replacement = replace(settings, data_dir=settings.data_dir.parent / "new_fleet_database")
    prepare_database(replacement)
    engine._job_role_context()
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    job = engine.scheduler.add(Job("candidates", "Synthetic", engine._job_candidates))
    received = []

    def replace_after_storage(kind, _payload):
        if kind == "candidates":
            engine.settings = replacement
            engine._job_role_context()
            assert engine.role_snapshot() is None
            engine._job_role_context()
            received.append(engine.role_snapshot())

    engine.subscribe(replace_after_storage)
    assert engine.scheduler.run_job(job) == "ok"
    assert len(received) == 1 and received[0] is not None
    assert job.requested == "vaisseaux" and job.inputs_revision == 1


def test_role_change_during_first_ranking_still_requests_a_new_calculation(owner, monkeypatch):
    from tests.test_ship_roles_engine import _changed_document, _external_roles

    engine, settings, _requests = owner
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    job = Job("candidates", "Synthetic", engine._job_candidates, requested="startup")
    engine.scheduler.add(job)
    original = engine_module.candidate_engine.generate_messages

    def change_roles(*args, **kwargs):
        result = original(*args, **kwargs)
        _external_roles(settings, _changed_document())
        engine._role_inputs_changed("synthetic role change")
        engine._job_role_context()
        return result

    monkeypatch.setattr(engine_module.candidate_engine, "generate_messages", change_roles)
    assert engine.scheduler.run_job(job) != "ok"
    assert job.requested == "vaisseaux"
    assert repo.latest_candidate_run(engine._job_conn) is None


@pytest.mark.parametrize("waiting", [False, True])
@pytest.mark.parametrize("failure", ["admission", "role", "blocked"])
def test_failed_first_ranking_keeps_role_retry_unless_inputs_are_blocked(owner, monkeypatch, waiting, failure):
    engine, _settings, _requests = owner
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    job = Job("candidates", "Synthetic", engine._job_candidates, requested="startup")
    engine.scheduler.add(job)
    engine._role_retry_waiting_ranking = waiting

    def fail(*_args, **_kwargs):
        if failure == "blocked":
            raise engine_module.JobInputsRejected("synthetic", reason="capacity")
        if failure == "role":
            raise engine_module.ship_role_reader.RoleReadFailure("synthetic")
        raise ranking_admission.RankingAdmissionError("synthetic")

    monkeypatch.setattr(engine_module.candidate_engine, "generate_messages", fail)
    assert engine.scheduler.run_job(job) == "erreur"
    assert job.requested == (None if failure == "blocked" else "vaisseaux")
    assert (job.blocked_inputs_revision is not None) is (failure == "blocked")


def test_real_scheduler_preserves_current_with_received_explicit_roles(owner):
    from emerit import ship_roles
    from tests.test_ship_roles_engine import _store

    engine, _settings, _requests = owner
    _store(engine, ship_roles.convert_legacy())
    assert engine.role_snapshot().document.status == "valid"
    job = Job("candidates", "Synthetic", engine._job_candidates, requested="synthetic roles")
    assert engine.scheduler.run_job(job) == "ok"
    assert engine.ranking_still_current(engine.ranking_epoch())
    assert engine._job_conn.execute("SELECT COUNT(*) FROM job_runs WHERE job='candidates'").fetchone()[0] == 1


def test_new_scheduler_pass_without_publication_records_once_without_reusing_previous(owner):
    engine, _settings, _requests = owner
    job = Job("candidates", "Synthetic", engine._job_candidates, requested="first")
    assert engine.scheduler.run_job(job) == "ok"
    first_publication = engine._ranking_publication
    assert first_publication is not None and engine.ranking_still_current(engine.ranking_epoch())
    job.fn = lambda: "Synthetic source changed; no new ranking"
    job.requested = "second"
    assert engine.scheduler.run_job(job) == "ok"
    rows = engine._job_conn.execute(
        "SELECT trigger,status FROM job_runs WHERE job='candidates' ORDER BY run_id"
    ).fetchall()
    assert [tuple(row) for row in rows] == [("first", "ok"), ("second", "ok")]
    assert engine._ranking_publication is None
    assert not engine.ranking_still_current(engine.ranking_epoch())


def test_direct_candidate_call_does_not_authorize_an_unrelated_scheduler_record(owner):
    engine, _settings, _requests = owner
    engine._job_candidates()
    job = Job("candidates", "Synthetic", lambda: "done")
    engine._record_job(job, "synthetic", NOW, NOW, "ok", "done")
    assert engine._job_conn.execute("SELECT COUNT(*) FROM job_runs WHERE job='candidates'").fetchone()[0] == 1
    assert engine._ranking_publication is None
    assert not engine.ranking_still_current(engine.ranking_epoch())


def test_rules_owner_rejects_mutation_root_replacement_and_retired_use(owner):
    engine, _settings, _requests = owner
    source = engine._rules_source
    original = dict(engine.rules.power_kills.rank_weights)
    with pytest.raises(TypeError):
        engine.rules.power_kills.rank_weights["synthetic"] = 1
    with pytest.raises(AttributeError):
        engine.rules = copy.deepcopy(engine.rules)
    with pytest.raises(AttributeError):
        engine._rules_source = None
    assert dict(engine.rules.power_kills.rank_weights) == original
    plain, plain_source = engine._plain_ranking_rules()
    assert plain_source.rules is plain and source.rules is engine.rules and plain is not engine.rules
    plain.power_kills.rank_weights["synthetic"] = 1
    assert "synthetic" not in engine.rules.power_kills.rank_weights
    owner = engine._rules_owner
    engine.stop()
    with pytest.raises(engine_module.rules_snapshot.RulesSnapshotError):
        owner.stamp(engine.rules, source)


def test_engine_without_loader_provenance_never_publishes_current(owner, monkeypatch):
    engine, settings, _requests = owner
    unreceipted = copy.deepcopy(engine.rules)
    monkeypatch.setattr(engine_module, "load_rules", lambda _path: unreceipted)
    other = engine_module.AppEngine(
        settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW, background_writes=True
    )
    try:
        assert other._rules_source is None
        with pytest.raises(engine_module.rules_snapshot.RulesSnapshotError):
            other._job_candidates()
        assert other._ranking_publication is None
        assert (
            other.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 20)["ranking_state"] == "unavailable"
        )
    finally:
        other.stop()


def test_candidate_job_record_exact_retry_never_duplicates(owner):
    engine, _settings, _requests = owner
    job = _begin_candidate_attempt(engine)
    engine._record_job(job, "synthetic", NOW, NOW, "ok", "done")
    renewed = engine._ranking_publication
    assert renewed is not None and engine.ranking_still_current(engine.ranking_epoch())
    engine._record_job(job, "synthetic", NOW, NOW, "ok", "done")
    assert engine._ranking_publication is renewed
    assert engine._job_conn.execute("SELECT COUNT(*) FROM job_runs WHERE job='candidates'").fetchone()[0] == 1


def test_candidate_job_record_rollback_fallback_writes_once_without_continuity(owner, monkeypatch):
    engine, _settings, _requests = owner
    job = _begin_candidate_attempt(engine)
    original = engine._ranking_job_inputs
    calls = []

    def fail_after_insert(view):
        calls.append(1)
        if len(calls) == 3:
            raise ValueError("synthetic after-insert refusal")
        return original(view)

    monkeypatch.setattr(engine, "_ranking_job_inputs", fail_after_insert)
    engine._record_job(job, "synthetic", NOW, NOW, "ok", "done")
    assert len(calls) == 3
    assert engine._ranking_publication is None
    assert engine._job_conn.execute("SELECT COUNT(*) FROM job_runs WHERE job='candidates'").fetchone()[0] == 1
    assert not engine.ranking_still_current(engine.ranking_epoch())


@pytest.mark.parametrize("outcome", ["ambiguous", "recorded_without_continuity"])
def test_candidate_job_unknown_or_recorded_outcome_never_falls_back(owner, monkeypatch, outcome):
    engine, _settings, _requests = owner
    job = _begin_candidate_attempt(engine)
    original = ranking_admission.record_candidates_job

    def intercept(publication, **kwargs):
        if outcome == "recorded_without_continuity":
            actual = original(publication, **kwargs)
            assert actual.state == "recorded"
        return ranking_admission.CandidatesJobOutcome(outcome, reason="synthetic")

    monkeypatch.setattr(ranking_admission, "record_candidates_job", intercept)
    engine._record_job(job, "synthetic", NOW, NOW, "ok", "done")
    assert engine._ranking_publication is None
    expected = 1 if outcome == "recorded_without_continuity" else 0
    assert engine._job_conn.execute("SELECT COUNT(*) FROM job_runs WHERE job='candidates'").fetchone()[0] == expected
    engine._record_job(job, "synthetic", NOW, NOW, "ok", "done")
    assert engine._job_conn.execute("SELECT COUNT(*) FROM job_runs WHERE job='candidates'").fetchone()[0] == expected
    job.runs += 1
    engine._record_job(job, "next-run", NOW, NOW, "ok", "done")
    assert (
        engine._job_conn.execute("SELECT COUNT(*) FROM job_runs WHERE job='candidates'").fetchone()[0] == expected + 1
    )


@pytest.mark.parametrize("change", ["configuration_aba", "terms_aba", "live_aba", "market_aba"])
def test_candidate_job_record_refuses_actual_owner_changes_and_records_once(owner, monkeypatch, change):
    from emerit import terms
    from emerit.records import EventRow

    engine, settings, _requests = owner
    job = _begin_candidate_attempt(engine)
    original = engine._ranking_job_inputs
    initial_terms = terms.current()
    changed = []

    def change_during_read(view):
        value = original(view)
        if changed:
            return value
        changed.append(True)
        if change == "configuration_aba":
            initial_reference = engine.settings.reference_system
            engine._replace_configuration_settings(reference_system="Synthetic transient")
            engine._replace_configuration_settings(reference_system=initial_reference)
        elif change == "terms_aba":
            engine._install_configuration_terms("en" if initial_terms == "fr" else "fr")
            engine._install_configuration_terms(initial_terms)
        elif change == "live_aba":
            rows = [
                EventRow(
                    i,
                    i * 10,
                    engine_module.iso_utc(NOW),
                    "FSDJump",
                    address,
                    name,
                    None,
                    None,
                    json.dumps({"StarSystem": name, "SystemAddress": address}),
                )
                for i, (address, name) in enumerate(
                    ((1001, "Synthetic A"), (1002, "Synthetic B"), (1001, "Synthetic A")), start=1
                )
            ]
            engine.live.feed_rows(rows)
        else:
            foreign = db.connect(settings.db_path)
            try:
                before = repo.get_meta(foreign, market_selection.META_KEY)
                foreign.execute("BEGIN IMMEDIATE")
                repo.set_meta(foreign, market_selection.META_KEY, market_selection.dump_excluded({1: {2}}))
                foreign.execute("COMMIT")
                foreign.execute("BEGIN IMMEDIATE")
                if before is None:
                    repo.delete_meta(foreign, market_selection.META_KEY)
                else:
                    repo.set_meta(foreign, market_selection.META_KEY, before)
                foreign.execute("COMMIT")
            finally:
                foreign.close()
        return value

    monkeypatch.setattr(engine, "_ranking_job_inputs", change_during_read)
    try:
        engine._record_job(job, "synthetic", NOW, NOW, "ok", "done")
        assert changed == [True]
        assert engine._ranking_publication is None
        assert engine._job_conn.execute("SELECT COUNT(*) FROM job_runs WHERE job='candidates'").fetchone()[0] == 1
        assert not engine.ranking_still_current(engine.ranking_epoch())
    finally:
        terms.install(initial_terms)


def test_page_rejects_current_after_ram_reference_changes_during_read(owner, monkeypatch):
    engine, _settings, _requests = owner
    engine._job_candidates()
    original = engine_module.views.candidates_page

    def page_then_change(*args, **kwargs):
        result = original(*args, **kwargs)
        engine.settings = replace(engine.settings, reference_system="Synthetic new departure")
        return result

    monkeypatch.setattr(engine_module.views, "candidates_page", page_then_change)
    result = engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 20)
    assert result["ranking_state"] != "current"


@pytest.mark.parametrize("change", ["profile", "terms", "live"])
def test_final_automatic_admission_refuses_ram_aba_during_recomposition(owner, monkeypatch, change):
    engine, _settings, _requests = owner
    engine._job_candidates()
    acquired = engine._ranking_acquire("automatic")
    assert acquired is not None and acquired[2].state == "current"
    stack, current, _decision, epoch, publication = acquired
    original = engine._ranking_context
    called = []

    def recompute(*args, **kwargs):
        result = original(*args, **kwargs)
        called.append(True)
        _change_owner_aba(engine, change)
        return result

    monkeypatch.setattr(engine, "_ranking_context", recompute)
    try:
        assert engine._ranking_finish(current, epoch, publication, "automatic").state == "unavailable"
        assert called == [True]
    finally:
        stack.close()


def test_final_automatic_admission_refuses_stop_during_recomposition(owner, monkeypatch):
    engine, _settings, _requests = owner
    engine._job_candidates()
    acquired = engine._ranking_acquire("automatic")
    assert acquired is not None and acquired[2].state == "current"
    stack, current, _decision, epoch, publication = acquired
    original = engine._ranking_context

    def recompute(*args, **kwargs):
        result = original(*args, **kwargs)
        engine.stop_event.set()
        return result

    monkeypatch.setattr(engine, "_ranking_context", recompute)
    try:
        assert engine._ranking_finish(current, epoch, publication, "automatic").state == "unavailable"
    finally:
        stack.close()


def test_final_rank_check_allows_navigation_while_reading_the_fleet(owner, monkeypatch):
    engine, _, _ = owner
    engine._job_candidates()
    entered, release = Event(), Event()
    original = engine._read_role_inputs

    def read_fleet(connection):
        entered.set()
        assert release.wait(6)
        return original(connection)

    def check():
        acquired = engine._ranking_acquire("automatic")
        assert acquired is not None and acquired[2].state == "current"
        stack, current, _, epoch, publication = acquired
        with stack:
            monkeypatch.setattr(engine, "_read_role_inputs", read_fleet)
            return engine._ranking_finish(current, epoch, publication, "automatic").state

    with ThreadPoolExecutor(2) as workers:
        checked = workers.submit(check)
        try:
            assert entered.wait(6)
            assert workers.submit(engine.prepare_ranking_origin).result(timeout=1)
        finally:
            release.set()
        assert checked.result(timeout=6) == "current"


def test_final_automatic_admission_refuses_commit_during_last_version_read(owner, monkeypatch):
    engine, settings, _requests = owner
    engine._job_candidates()
    acquired = engine._ranking_acquire("automatic")
    assert acquired is not None and acquired[2].state == "current"
    stack, current, _decision, epoch, publication = acquired
    calls = _foreign_commit_during_second_versions(engine, settings, monkeypatch)
    try:
        assert engine._ranking_finish(current, epoch, publication, "automatic").state == "unavailable"
        assert len(calls) == 2
    finally:
        stack.close()


@pytest.mark.parametrize("change", ["profile", "terms", "live"])
def test_local_evaluation_refuses_ram_aba_without_a_ranking(owner, monkeypatch, change):
    engine, settings, _requests = owner
    other = db.connect(settings.db_path)
    try:
        _system(other, 9401, "Synthetic local", "Edmund Mahon", "Fortified")
        _res(other, 9401, "res_hazardous", "eddn", 3)
    finally:
        other.close()
    with engine._job_lock:
        engine._ensure_derived(engine._connection())
    assert repo.latest_candidate_run(engine._job_conn) is None
    original = engine_module.candidate_engine.evaluate_one_messages
    called = []

    def evaluate(*args, **kwargs):
        result = original(*args, **kwargs)
        called.append(True)
        _change_owner_aba(engine, change)
        return result

    monkeypatch.setattr(engine_module.candidate_engine, "evaluate_one_messages", evaluate)
    with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged, match="context"):
        engine.fresh_candidate(9401, "Synthetic local")
    assert called == [True]
    assert repo.latest_candidate_run(engine._job_conn) is None


def test_local_evaluation_refuses_commit_during_last_version_read(owner, monkeypatch):
    engine, settings, _requests = owner
    other = db.connect(settings.db_path)
    try:
        _system(other, 9401, "Synthetic local", "Edmund Mahon", "Fortified")
        _res(other, 9401, "res_hazardous", "eddn", 3)
    finally:
        other.close()
    with engine._job_lock:
        engine._ensure_derived(engine._connection())
    calls = _foreign_commit_during_second_versions(engine, settings, monkeypatch)
    with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged, match="context"):
        engine.fresh_candidate(9401, "Synthetic local")
    assert len(calls) == 2
    assert repo.latest_candidate_run(engine._job_conn) is None


@pytest.mark.parametrize("change", ["profile", "terms", "live"])
def test_candidate_publication_refuses_ram_aba_during_generation(owner, monkeypatch, change):
    engine, _settings, _requests = owner
    original = engine_module.candidate_engine.generate_messages
    called = []

    def generate(*args, **kwargs):
        result = original(*args, **kwargs)
        called.append(True)
        _change_owner_aba(engine, change)
        return result

    monkeypatch.setattr(engine_module.candidate_engine, "generate_messages", generate)
    with pytest.raises(ranking_admission.RankingAdmissionError, match="owners changed"):
        engine._job_candidates()
    assert called == [True]
    assert repo.latest_candidate_run(engine._job_conn) is None


@pytest.mark.parametrize("change", ["activities", "methods", "capacity", "roles", "profile", "reference", "market"])
def test_received_input_changes_revoke_late_qt_epoch(owner, monkeypatch, change):
    engine, _settings, _requests = owner
    engine._job_candidates()
    old_epoch = engine.ranking_epoch()
    if change == "activities":
        engine.set_activities(frozenset({"holoscreen_hacking"}))
        assert engine.flush_writes()
    elif change == "methods":
        method = next(iter(engine_module.METHODS))
        if engine.mining_methods == frozenset({method}):
            method = next(item for item in engine_module.METHODS if item != method)
        engine.set_mining_methods(frozenset({method}))
        assert engine.flush_writes()
    elif change == "capacity":
        engine.set_mining_capacity(17)
        assert engine.flush_writes()
    elif change == "roles":
        engine._role_inputs_changed("synthetic")
    elif change == "profile":
        engine._replace_configuration_settings(reference_system="Synthetic profile change", window_choice=True)
    elif change == "reference":
        monkeypatch.setattr(engine, "_checked_reference", lambda value: value)
        monkeypatch.setattr(engine, "set_ui_state", lambda *_args: None)
        monkeypatch.setattr(engine, "reference_info", lambda: {})
        engine.set_reference_system("Synthetic departure")
    else:
        engine.set_markets_excluded(12345, [123]).result(10)
    assert not engine.ranking_epoch_matches(old_epoch)
    assert type(engine.ranking_epoch()) is str


def test_failed_activity_write_refuses_ram_database_divergence(owner, monkeypatch):
    engine, settings, _requests = owner
    engine._job_candidates()
    old_epoch = engine.ranking_epoch()

    def fail_write(conn, value):
        repo.set_meta(conn, "synthetic:rollback", "yes")
        raise RuntimeError("synthetic rollback")

    monkeypatch.setattr(repo, "set_chosen_activities", fail_write)
    engine.set_activities(frozenset({"holoscreen_hacking"}))
    assert engine.flush_writes()
    assert not engine.ranking_epoch_matches(old_epoch)
    assert engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 20)["ranking_state"] != "current"
    other = db.connect(settings.db_path)
    try:
        assert repo.get_meta(other, "synthetic:rollback") is None
        assert repo.chosen_activities(other, engine_module.candidate_engine.DEFAULT_ACTIVITIES) != engine.activities
    finally:
        other.close()


def test_foreign_commit_during_capture_stores_one_dated_real_snapshot(owner, monkeypatch):
    engine, settings, _requests = owner
    original = engine_module.candidate_engine.generate_messages
    calls = []

    def generate(reader, *args, **kwargs):
        result = original(reader, *args, **kwargs)
        assert reader.in_transaction
        other = db.connect(settings.db_path)
        try:
            other.execute("BEGIN IMMEDIATE")
            repo.set_meta(other, "synthetic:ranking-during-capture", "changed")
            other.execute("COMMIT")
        finally:
            other.close()
        assert repo.get_meta(reader, "synthetic:ranking-during-capture") is None
        calls.append(True)
        return result

    monkeypatch.setattr(engine_module.candidate_engine, "generate_messages", generate)
    engine._job_candidates()
    assert calls == [True]
    publication = engine._ranking_publication
    assert publication is not None and publication.proof.freshness == "dated" and not publication.current
    assert engine._job_conn.execute("SELECT COUNT(*) FROM candidate_runs").fetchone()[0] == 1
    page = engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 20)
    assert page["ranking_state"] == "dated" and not engine.ranking_still_current(page["ranking_epoch"])


@pytest.mark.parametrize("explicit_roles", [False, True])
def test_unrelated_writes_during_final_fleet_reads_publish_a_dated_ranking(owner, monkeypatch, caplog, explicit_roles):
    engine, settings, _requests = owner
    if explicit_roles:
        _external_roles(settings, engine_module.ship_roles.convert_legacy())
    engine._job_role_context()
    engine._job_candidates()
    first = engine._ranking_publication.proof.run_id
    caplog.clear()
    load = engine_module.ship_role_reader.load
    store = engine_module.candidate_engine.store_received
    commits = 0
    storing = False

    with closing(db.connect(settings.db_path)) as other:

        def read_fleet(conn, *args, **kwargs):
            nonlocal commits
            result = load(conn, *args, **kwargs)
            if conn is engine._job_conn and not storing:
                commits += 1
                other.execute("BEGIN IMMEDIATE")
                repo.set_meta(other, "synthetic:unrelated", str(commits))
                other.commit()
            return result

        def publish(conn, *args, **kwargs):
            nonlocal storing
            assert not conn.in_transaction
            storing = True
            return store(conn, *args, **kwargs)

        monkeypatch.setattr(engine_module.ship_role_reader, "load", read_fleet)
        monkeypatch.setattr(engine_module.candidate_engine, "store_received", publish)
        monkeypatch.setattr(
            engine, "_role_read_reservation", lambda conn: pytest.fail("unrelated commit reserved the writer")
        )
        engine._job_candidates()

    assert commits >= 1
    stages = [
        record.getMessage().split("stage=")[1].split()[0]
        for record in caplog.records
        if record.getMessage().startswith("calculation_stage ")
    ]
    first_storage = stages.index("storage_prepared")
    assert stages[first_storage : first_storage + 5] == [
        "storage_prepared",
        "storage_writer_available",
        "storage_fleet_read",
        "storage_started",
        "transaction_acquired",
    ]
    publication = engine._ranking_publication
    assert publication.proof.run_id == first + 1
    assert publication.proof.freshness == "dated" and not publication.current
    assert repo.latest_candidate_run(engine._job_conn)["run_id"] == publication.proof.run_id


def test_storage_timeline_runs_after_releasing_the_writer_even_when_its_sink_fails(owner, monkeypatch):
    engine, _settings, _requests = owner
    observed = []
    info = engine_module.ranking_diagnostics.info

    def take_lock():
        acquired = engine._job_lock.acquire(timeout=0.5)
        if acquired:
            engine._job_lock.release()
        return acquired

    def broken_log(message, *args):
        if message.startswith("publication_storage "):
            with ThreadPoolExecutor(max_workers=1) as pool:
                observed.append((pool.submit(take_lock).result(), engine._job_conn.in_transaction, message % args))
            raise OSError("synthetic unavailable log")
        return info(message, *args)

    monkeypatch.setattr(engine_module.ranking_diagnostics, "info", broken_log)
    engine._job_candidates()
    assert len(observed) == 1
    available, in_transaction, line = observed[0]
    assert available and not in_transaction and "outcome=published" in line and "started_unix_ns=" in line
    assert engine._ranking_publication.proof.run_id == repo.latest_candidate_run(engine._job_conn)["run_id"]


@pytest.mark.parametrize("refusal", [sqlite3.SQLITE_DENY, sqlite3.SQLITE_IGNORE])
@pytest.mark.parametrize("recoverable", [True, False])
def test_a_failed_cache_restore_preserves_the_table_and_releases_its_writer_before_readers(
    owner, monkeypatch, recoverable, refusal
):
    engine, _settings, _requests = owner
    engine._job_role_context()
    writer = engine._connection()
    monkeypatch.setattr(engine_module.candidate_engine, "_RANKING_CACHE_MIN_BYTES", 0)
    attempts = 0

    def deny_restore(action, name, value, _db_name, _trigger):
        nonlocal attempts
        if action == sqlite3.SQLITE_PRAGMA and name == "cache_size" and value == "-2000":
            attempts += 1
            if not recoverable or attempts == 1:
                return refusal
        return sqlite3.SQLITE_OK

    writer.set_authorizer(deny_restore)
    engine._job_candidates()
    run_id = engine.last_candidates["run_id"]
    assert attempts == 2
    if recoverable:
        assert engine._job_conn is writer and engine._ranking_publication.proof.run_id == run_id
    else:
        assert engine._job_conn is None and engine._ranking_publication is None
        assert engine._ranking_head_presence()[0] == "present"
    available = engine._connection()
    assert (available is writer) is recoverable
    assert available.execute("PRAGMA main.cache_size").fetchone()[0] == -2000
    assert repo.latest_candidate_run(available)["run_id"] == run_id


def test_fleet_edit_after_final_read_keeps_the_previous_ranking(owner, monkeypatch):
    engine, settings, requests = owner
    engine._job_candidates()
    first = repo.latest_candidate_run(engine._job_conn)["run_id"]
    store = engine_module.candidate_engine.store_received

    def publish(conn, *args, **kwargs):
        assert not conn.in_transaction
        _external_roles(settings, _changed_document())
        return store(conn, *args, **kwargs)

    monkeypatch.setattr(engine_module.candidate_engine, "store_received", publish)
    engine._job_candidates()
    assert repo.latest_candidate_run(engine._job_conn)["run_id"] == first
    assert any(args[:2] == ("candidates", "vaisseaux modifiés") for args in requests)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (engine_module.RoleRetryPending("private"), "pending"),
        (engine_module.RoleReadBusy(), "role_reader_busy"),
        (engine_module.ship_role_reader.RoleReadFailure("role_source_unstable"), "role_source_unstable"),
        (engine_module.ship_role_reader.RoleReadFailure("role_source_changed"), "role_source_changed"),
        (engine_module.ship_role_reader.RoleReadFailure("private"), "other"),
        (engine_module.ship_role_reader.RoleReadFailure({}), "other"),
    ],
)
def test_ranking_fleet_retry_records_only_a_closed_reason(owner, monkeypatch, caplog, error, expected):
    engine, _settings, _requests = owner

    def refuse(_spool):
        raise error

    monkeypatch.setattr(engine, "_job_candidates_spooled", refuse)
    with pytest.raises(type(error)):
        engine._job_candidates()
    retries = [r.getMessage() for r in caplog.records if "reason=role_read" in r.getMessage()]
    assert len(retries) == 1
    assert retries[0].endswith("reason=role_read detail=" + expected)
    assert "private" not in retries[0]


def test_real_nonempty_ranking_retains_each_row_selection_and_role_provenance(owner, monkeypatch):
    engine, settings, _requests = owner
    monkeypatch.setattr(engine_module.candidate_engine, "RANKING_MAX_PAYLOAD_BYTES", 1024)
    monkeypatch.setattr(engine_module.candidate_engine, "RANKING_MAX_SPOOL_BYTES", 1024 * 1024)
    other = db.connect(settings.db_path)
    try:
        _system(other, 970, "Synthetic Lambda", "Edmund Mahon", "Fortified")
        _res(other, 970, "res_hazardous", "eddn", 3)
        _ring(
            other,
            970,
            "Synthetic Lambda",
            30,
            "Synthetic Lambda 4",
            [("Synthetic Lambda 4 B Ring", "eRingClass_Rocky")],
        )
        _site(other, 970, "Synthetic Lambda", "4 B Ring", "Hazardous")
        _station(other, 9701, 970, "Synthetic Lambda Enterprise", "L")
        _market(other, 9701, "gallite", 50000, 900000, 2)
    finally:
        other.close()
    engine._job_candidates()
    publication = engine._ranking_publication
    assert publication is not None and publication.proof.count > 0
    run = repo.latest_candidate_run(engine._job_conn)
    parameters = json.loads(run["parameters"])
    values = engine._job_conn.execute("SELECT evidence FROM candidates WHERE run_id=?", (run["run_id"],)).fetchall()
    assert len(values) == publication.proof.count
    assert sum(len(row[0].encode("utf-8")) for row in values) > 1024
    page = engine.historical_candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 20)
    assert page["ranking_state"] == "historical" and page["total"] == publication.proof.count
    for row in values:
        evidence = json.loads(row[0])
        assert evidence["market_selection"]["stamp"] == engine.last_candidates["market_selection_stamp"]
        if parameters.get("ship_role_fingerprint") is not None:
            assert evidence["role_fingerprint"] == parameters["ship_role_fingerprint"]
    first = engine.fresh_candidate(970, "Synthetic Lambda")
    assert engine.fresh_candidate(970, "Synthetic Lambda") is first
    assert first["evaluation_snapshot_at"] == engine_module.iso_utc(NOW)
    original = engine_module.candidate_engine.evaluate_one_messages

    def evaluate(*args, **kwargs):
        result = original(*args, **kwargs)
        other = db.connect(settings.db_path)
        try:
            other.execute("BEGIN IMMEDIATE")
            repo.set_meta(other, "synthetic:local-evaluation-source", "changed")
            other.execute("COMMIT")
        finally:
            other.close()
        return result

    monkeypatch.setattr(engine_module.candidate_engine, "evaluate_one_messages", evaluate)
    with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged, match="source"):
        engine.fresh_candidate(970, "Different synthetic label")
    monkeypatch.setattr(engine_module.candidate_engine, "evaluate_one_messages", original)
    assert engine.fresh_candidate(970, "Synthetic Lambda") is not first


def test_origin_is_invalidated_when_engine_writer_closes(owner):
    engine, _settings, _requests = owner
    engine._job_candidates()
    origin = engine._ranking_origin
    assert origin is not None and origin.active
    engine.stop()
    assert not origin.active and engine._ranking_origin is None and engine._ranking_publication is None


def test_later_head_wins_over_a_delayed_earlier_capture(owner, monkeypatch):
    engine, _settings, _requests = owner
    original = engine_module.candidate_engine.generate_messages
    outer = True
    winner = []

    def generate(reader, *args, **kwargs):
        nonlocal outer
        if outer:
            outer = False
            engine._job_candidates()
            winner.append(engine._ranking_publication)
        return original(reader, *args, **kwargs)

    monkeypatch.setattr(engine_module.candidate_engine, "generate_messages", generate)
    with pytest.raises(ranking_admission.RankingAdmissionError):
        engine._job_candidates()
    assert engine._job_conn.execute("SELECT COUNT(*) FROM candidate_runs").fetchone()[0] == 1
    assert len(winner) == 1 and engine._ranking_publication is winner[0]
    assert engine.last_candidates["run_id"] == engine._ranking_publication.proof.run_id


def test_changed_effective_settings_refuse_without_storing(owner, monkeypatch):
    engine, _settings, _requests = owner
    original = engine_module.candidate_engine.generate_messages

    def generate(reader, *args, **kwargs):
        result = original(reader, *args, **kwargs)
        engine.settings = replace(engine.settings, min_demand=engine.settings.min_demand + 1)
        return result

    monkeypatch.setattr(engine_module.candidate_engine, "generate_messages", generate)
    with pytest.raises(ranking_admission.RankingAdmissionError, match="context changed"):
        engine._job_candidates()
    assert repo.latest_candidate_run(engine._job_conn) is None


def test_changed_market_selection_refuses_without_storing(owner, monkeypatch):
    engine, settings, requests = owner
    original = engine_module.candidate_engine.generate_messages

    def generate(reader, *args, **kwargs):
        result = original(reader, *args, **kwargs)
        other = db.connect(settings.db_path)
        try:
            other.execute("BEGIN IMMEDIATE")
            repo.set_meta(other, market_selection.META_KEY, '{"1002":[777]}')
            repo.set_meta(other, market_selection.REVISION_KEY, "1")
            other.execute("COMMIT")
        finally:
            other.close()
        return result

    monkeypatch.setattr(engine_module.candidate_engine, "generate_messages", generate)
    outcome = engine._job_candidates()
    assert "Choix de marché modifié" in outcome
    assert repo.latest_candidate_run(engine._job_conn) is None
    assert any(args[0] == "candidates" for args in requests)


def test_journal_change_before_reader_capture_refuses_unready_derivation(owner, monkeypatch):
    engine, settings, _requests = owner
    original = engine._ensure_derived

    def ensure(conn):
        result = original(conn)
        other = db.connect(settings.db_path)
        try:
            _seed(other)
        finally:
            other.close()
        return result

    monkeypatch.setattr(engine, "_ensure_derived", ensure)
    with pytest.raises(ranking_admission.RankingAdmissionError, match="not derived"):
        engine._job_candidates()
    assert repo.latest_candidate_run(engine._job_conn) is None


def test_stopped_during_reader_never_publishes(owner, monkeypatch):
    engine, _settings, _requests = owner
    original = engine_module.candidate_engine.generate_messages

    def generate(reader, *args, **kwargs):
        result = original(reader, *args, **kwargs)
        engine.stop()
        return result

    monkeypatch.setattr(engine_module.candidate_engine, "generate_messages", generate)
    with pytest.raises(engine_module.JobDeferred):
        engine._job_candidates()
    assert engine._ranking_publication is None and engine.last_candidates is None


@pytest.mark.parametrize("fail", [False, True])
def test_activity_change_requests_recalculation_only_after_durable_commit(owner, monkeypatch, fail):
    engine, settings, requests = owner
    desired = frozenset({"holoscreen_hacking"})
    original = repo.set_chosen_activities

    def write(conn, value):
        original(conn, value)
        if fail:
            raise RuntimeError("synthetic rollback")

    monkeypatch.setattr(repo, "set_chosen_activities", write)
    requests.clear()
    engine.set_activities(desired)
    assert engine.flush_writes()
    other = db.connect(settings.db_path)
    try:
        stored = repo.chosen_activities(other, engine_module.candidate_engine.DEFAULT_ACTIVITIES)
    finally:
        other.close()
    assert (stored == desired) is not fail
    assert any(args[0] == "candidates" for args in requests) is not fail


def test_atomic_retention_keeps_publication_current_without_a_second_writer_commit(owner):
    engine, _settings, _requests = owner
    for _ in range(3):
        engine._job_candidates()
    assert engine._job_conn.execute("SELECT COUNT(*) FROM candidate_runs").fetchone()[0] == 2
    assert engine._ranking_publication.current
    assert engine._ranking_origin.check_writer(engine._job_conn) == engine._ranking_publication.timeline


@pytest.mark.parametrize(
    "mode", ["ordinary", "first_replacement", "oversized_history", "stop", "pace_bytes", "row_limit", "byte_limit"]
)
def test_retiring_ranking_can_be_read_while_collection_owns_the_writer(owner, monkeypatch, caplog, mode):
    engine, _settings, _requests = owner
    conn = engine._connection()
    ids = []
    for label in ("keep",) if mode == "first_replacement" else ("retiring", "keep"):
        count = 3 if label == "retiring" else 1
        run = repo.insert_candidate_run(
            conn,
            generated_at=NOW.isoformat(),
            power="Synthetic",
            mode="synthetic",
            reference_system=None,
            parameters={},
            candidate_count=count,
        )
        for rank in range(1, count + 1):
            value = "x" * 8192 if mode == "oversized_history" and rank == 3 else label
            repo.insert_candidate(
                conn, run, rank, {"system_name": label, "status": "synthetic", "evidence": {"port": value}}
            )
        ids.append(run)
    size = conn.execute(
        "SELECT SUM(length(CAST(evidence AS BLOB))) FROM candidates WHERE run_id=?", (ids[0],)
    ).fetchone()[0]
    if mode == "oversized_history":
        monkeypatch.setattr(engine_module.candidate_engine, "RANKING_MAX_ROW_BYTES", 4096)
    if mode == "row_limit":
        monkeypatch.setattr(engine_module.candidate_engine, "RANKING_MAX_ROWS", 2)
    if mode == "byte_limit":
        monkeypatch.setattr(engine_module.candidate_engine, "RANKING_MAX_SPOOL_BYTES", 1)
    if mode == "pace_bytes":
        monkeypatch.setattr(engine_module, "RETENTION_READ_PACE_BYTES", 1)

    collected = []

    def collect():
        with engine._job_lock:
            writer = engine._connection()
            writer.execute("BEGIN IMMEDIATE")
            repo.set_meta(writer, "synthetic:during-retention-read", "collected")
            writer.execute("COMMIT")
            collected.append(True)

    prefetch = engine._prefetch_retiring_ranking
    with ThreadPoolExecutor(max_workers=1) as worker:

        def read(settings, trace):
            def checkpoint():
                if mode == "stop":
                    engine.stop_event.set()
                    return
                worker.submit(collect).result(timeout=5)

            with monkeypatch.context() as patch:
                patch.setattr(engine, "_pace_ranking_preparation", checkpoint)
                prefetch(settings, trace)

        monkeypatch.setattr(engine, "_prefetch_retiring_ranking", read)
        if mode == "stop":
            with pytest.raises(engine_module.JobDeferred):
                engine._job_candidates()
            assert [r[0] for r in conn.execute("SELECT run_id FROM candidate_runs ORDER BY run_id")] == ids
            assert any("status=stopped rows=1 " in entry for entry in caplog.messages)
            return
        engine._job_candidates()

    publication = engine._ranking_publication
    assert publication is not None
    assert [r[0] for r in conn.execute("SELECT run_id FROM candidate_runs ORDER BY run_id")] == [
        ids[-1],
        publication.proof.run_id,
    ]
    reads = [entry for entry in caplog.messages if entry.startswith("retention_read ")]
    if mode == "first_replacement":
        assert len(reads) == 1 and "status=complete rows=0 bytes=0 " in reads[0]
        assert not collected and publication.current
    elif mode == "oversized_history":
        assert len(reads) == 1 and "status=unavailable" in reads[0]
    elif mode in ("row_limit", "byte_limit"):
        count = 2 if mode == "row_limit" else 1
        assert len(reads) == 1 and f"status=bounded rows={count} " in reads[0]
    else:
        assert len(reads) == 1 and f"status=complete rows=3 bytes={size} " in reads[0]
        assert len(collected) == (3 if mode == "pace_bytes" else 1)
        assert repo.get_meta(conn, "synthetic:during-retention-read") == "collected"
        assert publication.proof.freshness == "dated"


def test_maintenance_prune_rolls_back_as_one_candidate_owned_transaction(owner, monkeypatch):
    engine, _settings, _requests = owner
    for _ in range(2):
        engine._job_candidates()
    conn = engine._job_conn
    repo.insert_candidate_run(
        conn,
        generated_at=NOW.isoformat(),
        power="synthetic",
        mode="synthetic",
        reference_system="Synthetic",
        parameters={},
        candidate_count=0,
    )
    before = tuple(row[0] for row in conn.execute("SELECT run_id FROM candidate_runs ORDER BY run_id"))
    assert len(before) == 3

    def fail(*_args):
        raise RuntimeError("synthetic history failure")

    monkeypatch.setattr(repo, "prune_history", fail)
    with pytest.raises(RuntimeError, match="synthetic history failure"):
        engine._job_prune()
    assert tuple(row[0] for row in conn.execute("SELECT run_id FROM candidate_runs ORDER BY run_id")) == before


def test_late_event_carries_its_own_publication_not_the_new_head(owner, monkeypatch):
    engine, _settings, _requests = owner
    original = engine._emit
    received = []
    first = True

    def emit(kind, payload):
        nonlocal first
        if kind == "candidates" and first:
            first = False
            engine._job_candidates()
        if kind == "candidates":
            received.append(payload)
        return original(kind, payload)

    monkeypatch.setattr(engine, "_emit", emit)
    engine._job_candidates()
    assert len(received) == 2
    newest, late = received
    assert newest["ranking_epoch"] == engine._ranking_epoch
    assert late["ranking_epoch"] != newest["ranking_epoch"]
    assert type(newest["ranking_epoch"]) is str and type(late["ranking_epoch"]) is str
    assert engine.last_candidates["run_id"] == newest["run_id"] != late["run_id"]


def test_current_epoch_is_revalidated_after_foreign_commit_and_after_new_head(owner):
    engine, settings, _requests = owner
    engine._job_candidates()
    first = engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 20)
    assert first["ranking_state"] == "current" and engine.ranking_still_current(first["ranking_epoch"])
    other = db.connect(settings.db_path)
    try:
        other.execute("BEGIN IMMEDIATE")
        repo.set_meta(other, "synthetic:after-receipt", "changed")
        other.execute("COMMIT")
    finally:
        other.close()
    assert not engine.ranking_still_current(first["ranking_epoch"])
    dated = engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 20)
    assert dated["ranking_state"] == "dated" and dated["ranking_epoch"] == first["ranking_epoch"]
    engine._job_candidates()
    current = engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 20)
    assert current["ranking_state"] == "current" and current["ranking_epoch"] != first["ranking_epoch"]
    assert not engine.ranking_still_current(first["ranking_epoch"])


def test_derive_noop_requests_one_local_ranking_only_when_job_is_available(owner):
    engine, _settings, _requests = owner
    with engine._job_lock:
        engine._ensure_derived(engine._connection())
    engine.settings = replace(engine.settings, jobs_enabled=True)
    job = engine.scheduler.add(Job("candidates", "Synthetic", lambda: "done"))
    assert engine._job_derive() == "à jour" and job.requested == "classement non admis"
    due = job.due_at
    assert engine._job_derive() == "à jour" and job.due_at == due
    job.requested = None
    job.due_at = None
    job.enabled = False
    assert engine._job_derive() == "à jour" and job.requested is None


@pytest.mark.parametrize("interval_minutes", [30, 5])
def test_journal_reprobe_spaces_a_long_dated_ranking_from_publication(owner, monkeypatch, interval_minutes):
    engine, settings, _requests = owner
    moment = NOW
    engine.settings = replace(settings, jobs_enabled=True)
    engine.clock = engine.scheduler.clock = lambda: moment
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    interval = timedelta(minutes=interval_minutes)
    job = engine.scheduler.add(Job("candidates", "Synthetic", engine._job_candidates, interval=interval))
    generate = engine_module.candidate_engine.generate_messages

    def long_generation(*args, **kwargs):
        nonlocal moment
        moment += timedelta(minutes=16)
        other = db.connect(settings.db_path)
        try:
            repo.set_meta(other, "synthetic:during-generation", "yes")
        finally:
            other.close()
        return generate(*args, **kwargs)

    monkeypatch.setattr(engine_module.candidate_engine, "generate_messages", long_generation)
    assert engine.scheduler.run_job(job) == "ok"
    published = moment
    run = repo.latest_candidate_run(engine._job_conn)
    proof = ranking_admission.parse_proof(json.loads(run["parameters"]))
    assert proof.freshness == "dated" and proof.snapshot_at == engine_module.iso_utc(NOW)

    moment += timedelta(minutes=2)
    assert engine._job_derive() == "à jour"
    expected = published + min(interval, engine_module.CANDIDATES_SPACING)
    assert job.due_at == expected
    moment += timedelta(minutes=1)
    assert engine._job_derive() == "à jour" and job.due_at == expected
    engine._request_safely("candidates", "profil", timedelta(seconds=2))
    profile_due = moment + timedelta(seconds=2)
    assert job.due_at == profile_due
    monkeypatch.setattr(engine, "_ensure_derived", lambda conn: True)
    revision = job.inputs_revision
    assert engine._job_derive() == "reconstruites"
    assert job.inputs_revision == revision + 1 and job.requested == "profil" and job.due_at == profile_due


def test_legacy_head_never_reaches_page_choices_comparison_or_enrichment(owner, monkeypatch):
    engine, _settings, _requests = owner
    with engine._job_lock:
        conn = engine._connection()
        run_id = repo.insert_candidate_run(
            conn,
            generated_at=NOW.isoformat(),
            power="synthetic",
            mode="synthetic",
            reference_system="Synthetic",
            parameters={},
            candidate_count=1,
        )
        repo.insert_candidate(
            conn,
            run_id,
            1,
            {
                "system_address": 987654321,
                "system_name": "Synthetic",
                "status": "recommandable",
                "score": 999999,
                "evidence": {"needs_enrichment": True, "merits_per_hour_est": 999999},
            },
        )
    engine._job_role_context()

    def no_unadmitted_query(*_args, **_kwargs):
        raise AssertionError("unadmitted candidate rows were queried")

    monkeypatch.setattr(engine_module.views, "candidates_page", no_unadmitted_query)
    monkeypatch.setattr(engine_module.views, "candidate_choices", no_unadmitted_query)
    page = engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 20)
    assert page["ranking_state"] == "unavailable" and page["rows"] == []
    assert page["ranking_epoch"] is not None and engine.ranking_epoch_matches(page["ranking_epoch"])
    assert engine.candidate_choices()["lead"] == {} and engine.table_row(987654321) is None
    with engine._job_lock:
        assert engine._enrichment_targets(conn) == []


def test_empty_unavailable_page_has_an_opaque_epoch_even_when_stopped(owner):
    engine, _settings, _requests = owner
    old = engine.ranking_epoch()
    engine.stop()
    page = engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 20)
    assert page["ranking_state"] == "unavailable" and page["ranking_epoch"] is not None
    assert page["ranking_epoch"] != old and engine.ranking_epoch_matches(page["ranking_epoch"])


def test_local_evaluation_is_independent_of_ranking_and_disabled_jobs(owner, monkeypatch):
    engine, settings, _requests = owner
    other = db.connect(settings.db_path)
    try:
        _system(other, 970, "Synthetic Lambda", "Edmund Mahon", "Fortified")
    finally:
        other.close()
    with engine._job_lock:
        engine._ensure_derived(engine._connection())
    assert not engine.settings.jobs_enabled
    assert repo.read_candidate_head_revision(engine._job_conn) is None
    assert repo.latest_candidate_run(engine._job_conn) is None

    def no_ranking_read(*_args, **_kwargs):
        raise AssertionError("local evaluation read the ranking head")

    monkeypatch.setattr(repo, "candidate_head_token", no_ranking_read)
    result = engine.fresh_candidate(970, "Synthetic Lambda")
    assert result["system_address"] == 970
    assert repo.read_candidate_head_revision(engine._job_conn) is None
    assert repo.latest_candidate_run(engine._job_conn) is None


def test_strategy_receives_only_current_ranking_and_keeps_independent_cached_facts(owner, monkeypatch):
    engine, _settings, _requests = owner
    original = engine_module.strategy_engine.build
    received = []

    def build(conn, *args, **kwargs):
        received.append(kwargs.get("admitted_ranking_run"))
        return original(conn, *args, **kwargs)

    monkeypatch.setattr(engine_module.strategy_engine, "build", build)
    before = engine.strategy()
    assert before["ranking_state"] == "unavailable" and received == [None]
    engine._job_candidates()
    received.clear()
    view = engine.strategy()
    assert received == [None, engine._ranking_publication.proof.run_id]
    assert view["ranking_state"] == "current" and view["ranking_epoch"] == engine.ranking_epoch()
    assert view["ranking_snapshot_at"] == engine._ranking_publication.proof.snapshot_at
    assert engine._strategy_view["ranking_state"] == "unavailable"
    assert engine._strategy_view["ranking_snapshot_at"] is None
    assert view["independent"]["ranking_state"] == "unavailable"
    assert view["independent"]["ranking_snapshot_at"] is None
    assert view["independent"] is not engine._strategy_view
    for key in ("generated_at", "ranking_epoch", "market_selection_stamp"):
        assert view["independent"][key] == view[key]


def test_independent_strategy_copy_is_ram_only_and_selection_bound(owner, monkeypatch):
    engine, _settings, _requests = owner
    engine._job_candidates()
    visible = engine.strategy()
    stamp = visible["market_selection_stamp"]
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("RAM-only strategy projection read the database"))
    assert engine.independent_strategy_view(None) is None
    assert engine.independent_strategy_view("different") is None
    independent = engine.independent_strategy_view(stamp)
    assert independent is not None and independent["ranking_state"] == "unavailable"
    assert independent["ranking_snapshot_at"] is None
    independent["sections"].clear()
    assert engine._strategy_view["sections"] != []
    with engine._fresh_lock:
        assert engine.independent_strategy_view(stamp) is None
    engine._role_inputs_changed("synthetic")
    assert engine.independent_strategy_view(stamp) is None


def test_late_strategy_a_cannot_replace_independent_b_with_same_market_stamp(owner, monkeypatch):
    engine, _settings, _requests = owner
    engine._job_candidates()
    previous = engine.strategy()
    stamp = previous["market_selection_stamp"]
    original = engine_module.strategy_engine.build
    newer = None

    def build(*args, **kwargs):
        nonlocal newer
        result = original(*args, **kwargs)
        if newer is None:
            engine._role_inputs_changed("synthetic B")
            newer = {**previous["independent"], "ranking_epoch": engine.ranking_epoch()}
            engine._strategy_view = newer
        return result

    monkeypatch.setattr(engine_module.strategy_engine, "build", build)
    delayed = engine.strategy()
    assert delayed["ranking_epoch"] != engine.ranking_epoch()
    assert engine._strategy_view is newer
    received = engine.independent_strategy_view(stamp)
    assert received is not None and received["ranking_epoch"] == engine.ranking_epoch()


def test_strategy_ranking_capture_date_is_not_dashboard_date(owner):
    from datetime import timedelta

    engine, _settings, _requests = owner
    engine._job_candidates()
    captured_at = engine._ranking_publication.proof.snapshot_at
    engine.clock = lambda: NOW + timedelta(minutes=1)
    view = engine.strategy()
    assert view["ranking_state"] == "current"
    assert view["ranking_snapshot_at"] == captured_at
    assert view["generated_at"] == engine_module.iso_utc(NOW + timedelta(minutes=1))
    assert view["generated_at"] != view["ranking_snapshot_at"]


def test_local_evaluation_cache_keeps_its_original_capture_date(owner):
    from datetime import timedelta

    engine, settings, _requests = owner
    other = db.connect(settings.db_path)
    try:
        _system(other, 9401, "Synthetic local", "Edmund Mahon", "Fortified")
        _res(other, 9401, "res_hazardous", "eddn", 3)
    finally:
        other.close()
    with engine._job_lock:
        engine._ensure_derived(engine._connection())
    first = engine.fresh_candidate(9401, "Synthetic local")
    engine.clock = lambda: NOW + timedelta(seconds=30)
    second = engine.fresh_candidate(9401, "Synthetic local")
    assert second is first
    assert second["evaluation_snapshot_at"] == engine_module.iso_utc(NOW)


def _mock_enrichment_transport(monkeypatch, receive):
    """Dispatch the simulated transfer after its ordinary target check."""
    from emerit.sources import spansh

    def send(conn, client, settings, address, *, before_send, write_lock):
        before_send()
        return receive(conn, client, settings, address)

    monkeypatch.setattr(spansh, "enrich_system", send)


def test_enrichment_readmits_each_automatic_destination_and_keeps_explicit_requests(owner, monkeypatch):
    engine, _settings, requests = owner
    engine.settings = replace(engine.settings, enrich_per_run=3)
    engine._enrich_first = [(20, "Explicit synthetic")]
    candidates = [(21, "First synthetic"), (22, "Second synthetic")]
    sent = []
    admissions = []

    def admitted(_connection, *, limit=None, checked_at=None, address=None, locked=False):
        admissions.append(list(sent))
        return [row for row in candidates if address is None or row[0] == address][:limit] if 21 not in sent else []

    def enrich(_connection, _client, _settings, address):
        sent.append(address)
        return {"synthetic": 1}

    monkeypatch.setattr(engine, "_ensure_derived", lambda _conn: None)
    monkeypatch.setattr(engine, "_enrichment_targets", admitted)
    monkeypatch.setattr(engine, "_client", lambda _conn, **_kwargs: None)
    monkeypatch.setattr(
        engine_module.Scheduler, "request", lambda _self, *args, **kwargs: requests.append((args[0], kwargs))
    )
    monkeypatch.setattr(repo, "enriched_recently", lambda *_args: False)
    _mock_enrichment_transport(monkeypatch, enrich)
    requests.clear()
    engine._job_enrich()
    assert sent == [20, 21]
    assert admissions == [[], [20], [20, 21]]
    assert any(args[0] == "candidates" for args in requests)


@pytest.mark.parametrize(
    ("results", "expected_requests"),
    [([{}], 0), ([{}, {}, {}], 0), ([{}, {"upsert_body": 2}], 1), ([{"upsert_body": 1}, {}], 1)],
)
def test_only_enrichment_with_usable_data_queues_a_new_ranking(owner, monkeypatch, results, expected_requests):
    engine, _, _ = owner
    engine.settings = replace(engine.settings, enrich_per_run=len(results))
    engine._enrich_first = [(index, f"Synthetic {index}") for index in range(1, len(results) + 1)]
    seen = []
    requests = []

    def receive(_connection, _client, _settings, address):
        seen.append(address)
        return results[address - 1]

    monkeypatch.setattr(engine, "_ensure_derived", lambda _conn: None)
    monkeypatch.setattr(engine, "_client", lambda _conn, **_kwargs: None)
    monkeypatch.setattr(type(engine.scheduler), "request", lambda _scheduler, job, **kw: requests.append((job, kw)))
    _mock_enrichment_transport(monkeypatch, receive)
    summary = engine._job_enrich()
    assert seen == list(range(1, len(results) + 1))
    assert engine._enrich_done.issuperset(seen) and not engine._enrich_first
    assert all(f"Synthetic {index} ({sum(values.values())})" in summary for index, values in enumerate(results, 1))
    ranking = [parameters for job, parameters in requests if job == "candidates"]
    assert len(ranking) == expected_requests
    if ranking:
        assert ranking[0]["inputs_changed"]
        assert engine_module.ranking_diagnostics.trigger(ranking[0]["trigger"]) == "enrichment"


def test_empty_ranked_dump_rotates_to_the_next_system_and_expires(owner, monkeypatch):
    from emerit import net
    from emerit.app.jobs import NETWORK_FLOORS
    from emerit.sources import spansh
    from tests.test_net import FakeResponse

    engine, settings, _ = owner
    engine.settings = replace(settings, enrich_per_run=1, offline_mode=False, http_min_interval_seconds=0)
    current = [NOW]
    engine.clock = lambda: current[0]
    monkeypatch.setattr(spansh, "now_iso", lambda: engine_module.iso_utc(current[0]))
    monkeypatch.setattr(engine_module.candidate_engine, "now_iso", lambda: engine_module.iso_utc(current[0]))
    writer = engine._connection()
    with writer:
        writer.execute("BEGIN IMMEDIATE")
        for address in (9500, 9501, 9502):
            name = engine.reference_system if address == 9500 else f"Synthetic {address}"
            _system(writer, address, name, "Edmund Mahon", "Fortified", address - 9500)
            _res(writer, address, "res_hazardous", "eddn", 1)
    engine._job_role_context()
    engine._job_candidates()
    initial = engine._enrichment_targets(writer, limit=3, checked_at=current[0])
    first, second = initial[:2]
    sent = []

    def opener(request, _timeout):
        sent.append(int(request.full_url.rsplit("/", 1)[1]))
        return FakeResponse(200, b'{"system":null}')

    monkeypatch.setattr(net, "_default_opener", opener)
    monkeypatch.setattr(engine_module.Scheduler, "request", lambda *_args, **_kwargs: None)
    engine._job_enrich()
    current[0] += NETWORK_FLOORS["enrich"]
    engine._job_candidates()
    engine._job_enrich()
    assert sent == [first[0], second[0]]
    with closing(db.connect_readonly(settings.db_path)) as reopened:
        assert not repo.enriched_recently(reopened, first[0], current[0], spansh.ENRICH_VALID_DAYS)
        assert repo.empty_dump_recently(reopened, first[0], current[0], spansh.ENRICH_VALID_DAYS)
        later = NOW + timedelta(days=spansh.ENRICH_VALID_DAYS)
        assert not repo.empty_dump_recently(reopened, first[0], later, spansh.ENRICH_VALID_DAYS)
    current[0] += NETWORK_FLOORS["enrich"]
    assert engine.request_enrichment(*first)
    engine._job_enrich()
    assert sent == [first[0], second[0], first[0]]


def test_empty_market_and_failed_http_log_leave_the_next_rank_and_market_a_turn(owner, monkeypatch):
    import urllib.error
    from io import BytesIO

    from emerit import net
    from emerit.app.jobs import NETWORK_FLOORS
    from emerit.sources import spansh
    from tests.test_net import FakeResponse

    engine, initial, _ = owner
    engine.settings = replace(initial, enrich_per_run=1, http_min_interval_seconds=0, offline_mode=False)
    clock = [NOW]
    engine.clock = lambda: clock[0]
    monkeypatch.setattr(spansh, "now_iso", lambda: engine_module.iso_utc(clock[0]))
    writer = engine._connection()
    with writer:
        writer.execute("BEGIN IMMEDIATE")
        _system(writer, 9500, engine.reference_system, initial.power, "Stronghold")
        for address, price in ((9501, 350_000), (9502, 310_000)):
            _system(writer, address, f"Synthetic {address}", "Edmund Mahon", "Fortified", 5)
            _station(writer, address + 100, address, "Port", "M")
            _market(writer, address + 100, "platinum", price, 1000, 1)
    engine._job_role_context()
    ranked = (9510, "Synthetic ranked")
    monkeypatch.setattr(engine, "_enrichment_targets", lambda _, **kwargs: [ranked])
    monkeypatch.setattr(type(engine.scheduler), "request", lambda *_args, **_kwargs: None)

    def unavailable(*_args):
        raise OSError("Synthetic receipt failure")

    sent = []

    def opener(request, _timeout):
        address = int(request.full_url.rsplit("/", 1)[1])
        sent.append(address)
        if address == 9501:
            raise urllib.error.HTTPError(request.full_url, 404, "Synthetic absence", {}, BytesIO())
        return FakeResponse(200, b'{"system":null}')

    monkeypatch.setattr(repo, "record_source_request", unavailable)
    monkeypatch.setattr(net, "_default_opener", opener)
    with pytest.raises(net.HttpError) as missing:
        engine._job_enrich()
    assert missing.value.status == 404
    assert repo.collection_result(writer, "enrich").succeeded is None
    assert writer.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
    for _ in range(2):
        clock[0] += NETWORK_FLOORS["enrich"]
        engine._job_enrich()
    assert sent == [9501, ranked[0], 9502]


def test_market_prospects_share_the_existing_quota_and_are_rechecked_before_each_call(owner, monkeypatch):
    engine, _, _ = owner
    engine.settings = replace(engine.settings, enrich_per_run=3)
    engine._enrich_first = [(1, "Opened")]
    sent = []
    monkeypatch.setattr(engine_module.Scheduler, "request", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(engine, "_ensure_derived", lambda _: None)
    monkeypatch.setattr(engine, "_enrichment_targets", lambda _, **kwargs: [(2, "Ranked"), (3, "Next ranked")])

    def prospects(_, *, address=None, excluded_requests=(), quote_dates=None):
        if quote_dates is not None:
            quote_dates[4] = engine_module.iso_utc(NOW)
        return [(4, "Uncharted")] if address is None or not sent else []

    monkeypatch.setattr(engine, "_read_market_enrichment_targets", prospects)
    _mock_enrichment_transport(monkeypatch, lambda _db, _client, _settings, address: sent.append(address) or {})
    engine._job_enrich()
    assert sent == [1, 2]
    sent.clear()
    engine.settings = replace(engine.settings, enrich_per_run=1)
    engine._job_enrich()
    assert sent == [4]
    engine._job_enrich()
    assert sent == [4, 2]


def test_market_prospect_readmits_activity_and_market_choices(owner, monkeypatch):
    engine, settings, _ = owner
    conn = engine._connection()
    _system(conn, 9500, "Kamadhenu", settings.power, "Stronghold")
    _system(conn, 9501, "Uncharted", "Edmund Mahon", "Fortified", 5)
    _station(conn, 9502, 9501, "Uncharted port", "M")
    _market(conn, 9502, "platinum", 300_000, 1000, 1)
    engine._job_role_context()
    assert engine._market_enrichment_targets(conn, address=9501) == [(9501, "Uncharted")]
    selected = engine.activities
    read = engine_module.candidate_engine.laser_market_prospects

    def deselect(*args, **kwargs):
        result = read(*args, **kwargs)
        engine.activities = frozenset({"bounty_hunting"})
        return result

    monkeypatch.setattr(engine_module.candidate_engine, "laser_market_prospects", deselect)
    assert engine._market_enrichment_targets(conn, address=9501) == []
    engine.activities = selected
    monkeypatch.setattr(engine_module.candidate_engine, "laser_market_prospects", read)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, market_selection.META_KEY, "broken")
    conn.execute("COMMIT")
    assert engine._market_enrichment_targets(conn, address=9501) == []


@pytest.mark.parametrize(
    ("individual", "intervention"),
    [(False, "activity"), (False, "opened"), (False, "price"), (True, "activity"), (True, "price")],
)
def test_enrichment_discovery_and_individual_checks_leave_navigation_free_and_recheck_before_sending(
    owner, monkeypatch, individual, intervention
):
    engine, settings, _ = owner
    engine.settings = replace(settings, enrich_per_run=2, offline_mode=False)
    engine._enrich_first = [(42, "First opened")]
    conn = engine._connection()
    _system(conn, 9500, "Kamadhenu", settings.power, "Stronghold")
    _system(conn, 9501, "Uncharted", "Edmund Mahon", "Fortified", 5)
    _station(conn, 9502, 9501, "Uncharted port", "M")
    _market(conn, 9502, "platinum", 300_000, 1000, 1)
    engine._job_role_context()
    entered, release = Event(), Event()
    sends, readonly, withdrawn = [], [], []
    native = engine_module.candidate_engine.laser_market_prospects

    def discovery(reader, *args, **kwargs):
        rows = native(reader, *args, **kwargs)
        if (kwargs.get("address") is not None) == individual and not entered.is_set():
            readonly.append(reader.execute("PRAGMA query_only").fetchone()[0])
            entered.set()
            assert release.wait(10)
        elif not individual and intervention == "price" and not withdrawn:
            with closing(db.connect(settings.db_path)) as other:
                other.execute("BEGIN IMMEDIATE")
                withdrawn.append(
                    other.execute("UPDATE market_observations SET sell_price=0 WHERE market_id=9502").rowcount
                )
                other.commit()
        return rows

    monkeypatch.setattr(engine_module.Scheduler, "request", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(engine_module.candidate_engine, "laser_market_prospects", discovery)
    _mock_enrichment_transport(monkeypatch, lambda *_args: sends.append(_args[-1]) or {})
    with ThreadPoolExecutor(max_workers=1) as workers:
        job = workers.submit(engine._job_enrich)
        try:
            assert entered.wait(8)
            assert sends == [42]
            acquired = engine._job_lock.acquire(timeout=1)
            assert acquired, "the navigation reader should be able to reserve the writer during discovery"
            try:
                if intervention == "activity":
                    engine.activities = frozenset({"bounty_hunting"})
                if intervention == "opened":
                    assert engine.request_enrichment(43, "Opened during discovery")
                if individual and intervention == "price":
                    with closing(db.connect(settings.db_path)) as other, db.write_transaction(other):
                        withdrawn.append(other.execute("UPDATE market_observations SET sell_price=0").rowcount)
            finally:
                engine._job_lock.release()
        finally:
            release.set()
        job.result(timeout=10)
    assert readonly == [1] and sends == ([42, 43] if intervention == "opened" else [42])
    if intervention == "price":
        assert withdrawn == [1]


def test_a_sheet_opened_during_rank_selection_gets_the_last_enrichment_slot(owner, monkeypatch):
    engine, settings, _ = owner
    engine.settings = replace(settings, enrich_per_run=1, offline_mode=False)
    sent = []

    def rank(_conn, **_kwargs):
        assert engine.request_enrichment(42, "Just opened")
        return [(9501, "Automatic")]

    monkeypatch.setattr(engine_module.Scheduler, "request", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(engine, "_enrichment_targets", rank)
    _mock_enrichment_transport(monkeypatch, lambda *_args: sent.append(_args[-1]) or {})
    engine._job_enrich()
    assert sent == [42] and not engine._enrich_first


@pytest.mark.parametrize("has_prospect", [False, True])
def test_open_sheet_keeps_the_first_ranked_choice_and_market_rotation_in_remaining_slots(
    owner, monkeypatch, has_prospect
):
    engine, settings, _ = owner
    engine.settings = replace(settings, enrich_per_run=2 if has_prospect else 3, offline_mode=False)
    ranked = [(501, "First ranked"), (502, "Second ranked"), (503, "Third ranked")]
    discovered = Event()
    sent = []
    writer = engine._enrichment_writer

    def markets(_db, *, address=None, excluded_requests=(), quote_dates=None):
        if has_prospect and quote_dates is not None:
            quote_dates[9501] = engine_module.iso_utc(NOW)
        discovered.set()
        return [(9501, "Market")] if has_prospect else []

    @contextmanager
    def acquire(trace, stage):
        if stage == "dispatch" and discovered.is_set() and not sent:
            assert engine.request_enrichment(42, "Opened while reserving the writer")
        with writer(trace, stage):
            yield

    monkeypatch.setattr(engine_module.Scheduler, "request", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(engine, "_enrichment_targets", lambda _, **_kw: ranked.copy())
    monkeypatch.setattr(engine, "_read_market_enrichment_targets", markets)
    monkeypatch.setattr(engine, "_enrichment_writer", acquire)
    _mock_enrichment_transport(monkeypatch, lambda *_args: sent.append(_args[-1]) or {})
    engine._job_enrich()
    assert sent == ([42, 9501] if has_prospect else [42, 501, 502])


@pytest.mark.parametrize("first_has_data", [False, True])
def test_unattempted_open_sheets_stay_queued_after_an_enrichment_error(owner, monkeypatch, first_has_data):
    from emerit import net
    from emerit.app.jobs import NETWORK_FLOORS
    from emerit.sources import spansh
    from tests.test_net import FakeResponse

    engine, _, _ = owner
    engine.settings = replace(engine.settings, enrich_per_run=3, offline_mode=False, http_min_interval_seconds=0)
    engine._enrich_first = [(1, "First opened"), (2, "Second opened"), (3, "Third opened")]
    sent, requested = [], []
    current = [NOW]
    engine.clock = lambda: current[0]

    def opener(request, _timeout):
        address = int(request.full_url.rsplit("/", 1)[1])
        sent.append(address)
        return FakeResponse(200, json.dumps({"system": {"id64": address}}).encode())

    real_ops = spansh.dump_ops

    def fail_once(system, _settings):
        if system["id64"] == 2:
            raise OSError("Synthetic second response could not be applied")
        if first_has_data and system["id64"] == 1:
            return real_ops({**system, "name": "First opened"}, _settings)
        return []

    monkeypatch.setattr(net, "_default_opener", opener)
    monkeypatch.setattr(spansh, "dump_ops", fail_once)
    monkeypatch.setattr(engine_module.Scheduler, "request", lambda _self, name, **_: requested.append(name))
    with pytest.raises(OSError, match="Synthetic"):
        engine._job_enrich()
    assert engine._enrich_first == [(3, "Third opened")] and not engine._enrich_running
    assert ("candidates" in requested) is first_has_data
    assert "enrich" in requested
    current[0] += NETWORK_FLOORS["enrich"]
    engine._job_enrich()
    assert sent == [1, 2, 3] and not engine._enrich_first


@pytest.mark.parametrize(
    "change",
    [
        "price_before_send",
        "price_after_error",
        "age_after_error",
        "age_during_read",
        "withdrawn_during_final_check",
        "unrelated_after_error",
        "foreign_attempt_after_error",
        "retry",
    ],
)
def test_enrichment_rechecks_the_target_after_pacing_and_preserves_an_ordinary_retry(owner, monkeypatch, change):
    import urllib.error
    from io import BytesIO

    from emerit import net
    from emerit.records import MarketItem

    engine, initial, _ = owner
    engine.settings = replace(initial, enrich_per_run=2, offline_mode=False, http_min_interval_seconds=0)
    engine._register_jobs()
    conn = engine._connection()
    _system(conn, 9500, "Kamadhenu", initial.power, "Stronghold")
    _system(conn, 9501, "Uncharted", "Edmund Mahon", "Fortified", 5)
    _station(conn, 9502, 9501, "Uncharted port", "M")
    clock = [NOW]
    engine.clock = lambda: clock[0]
    quoted_at = NOW - timedelta(hours=initial.market_max_age_hours) if change.startswith("age_") else NOW
    observed_at = engine_module.iso_utc(quoted_at)
    repo.upsert_market(conn, 9502, "Uncharted", "Uncharted port", False, observed_at, "ardent")
    repo.record_public_market_observations(
        conn, 9502, observed_at, None, "ardent", [MarketItem("platinum", 300_000, 0, 0, 0)], None
    )
    engine._job_role_context()
    assert engine._market_enrichment_targets(conn, address=9501) == [(9501, "Uncharted")]
    seen = []
    if change == "age_during_read":
        find = engine_module.candidate_engine.laser_market_prospects

        def after_quote(*args, **kwargs):
            rows = find(*args, **kwargs)
            if kwargs.get("address") == 9501:
                clock[0] += timedelta(seconds=1)
            return rows

        monkeypatch.setattr(engine_module.candidate_engine, "laser_market_prospects", after_quote)
    if change == "withdrawn_during_final_check":
        recent = repo.enriched_recently

        def withdraw(reader, address, *args):
            result = recent(reader, address, *args)
            if address == 9501:
                with closing(db.connect(initial.db_path)) as other, db.write_transaction(other):
                    other.execute("UPDATE market_observations SET sell_price=0 WHERE market_id=9502")
            return result

        monkeypatch.setattr(repo, "enriched_recently", withdraw)

    class Response(BytesIO):
        status = 200

    def opener(request, _timeout):
        address = int(request.full_url.rsplit("/", 1)[1])
        seen.append(address)
        if seen == [42, 9501]:
            raise urllib.error.HTTPError(request.full_url, 503, "synthetic", {}, BytesIO())
        return Response(b"{}")

    def pace(_client):
        if not (
            seen == [42] and change == "price_before_send" or seen == [42, 9501] and change.endswith("_after_error")
        ):
            return
        if change == "age_after_error":
            clock[0] += timedelta(seconds=1)
            return
        with closing(db.connect(initial.db_path)) as other, db.write_transaction(other):
            if change.startswith("price"):
                other.execute("UPDATE market_observations SET sell_price=0 WHERE market_id=9502")
            elif change == "foreign_attempt_after_error":
                repo.record_source_request(other, observed_at, "GET", "spansh.co.uk", "/api/dump/9501", 503, 0, 1)
            else:
                repo.set_meta(other, "synthetic:unrelated", "yes")

    monkeypatch.setattr(net, "_default_opener", opener)
    monkeypatch.setattr(net, "now_iso", lambda: NOW.isoformat())
    monkeypatch.setattr(net.HttpClient, "_pace", pace)
    monkeypatch.setattr(net.HttpClient, "_wait", lambda *_: None)
    assert engine.request_enrichment(42, "Opened")
    if change in ("price_after_error", "age_after_error", "foreign_attempt_after_error"):
        from emerit.storage.collection_pass import CollectionUnavailable

        with pytest.raises(CollectionUnavailable):
            engine._job_enrich()
        assert repo.collection_result(conn, "enrich").succeeded is None
    else:
        engine._job_enrich()
    expected = {
        "price_before_send": [42],
        "age_during_read": [42],
        "withdrawn_during_final_check": [42],
        "price_after_error": [42, 9501],
        "age_after_error": [42, 9501],
        "foreign_attempt_after_error": [42, 9501],
    }
    assert seen == expected.get(change, [42, 9501, 9501])
    assert conn.execute("SELECT COUNT(*) FROM source_requests").fetchone()[0] == len(seen) + (
        change == "foreign_attempt_after_error"
    )
    assert (9501 in engine._enrich_done) == (change not in expected)


def test_open_sheet_deferred_during_pacing_remains_queued_for_the_same_profile(owner, monkeypatch):
    from io import BytesIO

    from emerit import net

    engine, initial, _ = owner
    settings = replace(initial, enrich_per_run=1, offline_mode=False)
    engine.settings = settings
    engine._register_jobs()
    sent = []

    class Response(BytesIO):
        status = 200

    def opener(request, _timeout):
        sent.append(request.full_url)
        return Response(b"{}")

    def pace(_client):
        if engine.settings is settings:
            engine.settings = replace(settings, enrich_per_run=2)

    monkeypatch.setattr(net, "_default_opener", opener)
    monkeypatch.setattr(net.HttpClient, "_pace", pace)
    assert engine.request_enrichment(42, "Opened")
    engine._job_enrich()
    assert not sent and engine._enrich_first == [(42, "Opened")] and 42 not in engine._enrich_done
    engine._job_enrich()
    assert len(sent) == 1 and sent[0].endswith("/dump/42") and 42 in engine._enrich_done


@pytest.mark.parametrize("transition", ["next_sheet", "other_profile", "shutdown"])
def test_sheets_can_read_while_enrichment_receives_the_original_profile_response(owner, monkeypatch, transition):
    from io import BytesIO

    from emerit import net
    from emerit.collector import prepare_database
    from emerit.sources import spansh

    engine, initial, _ = owner
    settings = replace(initial, enrich_per_run=2, offline_mode=False, http_min_interval_seconds=0)
    engine.settings = settings
    engine._register_jobs()
    other = replace(settings, data_dir=settings.data_dir.with_name("other"))
    if transition == "other_profile":
        prepare_database(other)
    waiting, release = Event(), Event()
    seen = []

    class Response(BytesIO):
        status = 200

    def opener(request, _timeout):
        address = int(request.full_url.rsplit("/", 1)[1])
        seen.append(address)
        if address == 42:
            waiting.set()
            assert release.wait(10)
        system = {"id64": address, "name": f"Opened {address}", "coords": {"x": 1, "y": 2, "z": 3}}
        return Response(json.dumps({"system": system}).encode())

    monkeypatch.setattr(net, "_default_opener", opener)
    monkeypatch.setattr(net, "now_iso", lambda: NOW.isoformat())
    monkeypatch.setattr(spansh, "now_iso", lambda: NOW.isoformat())
    assert engine.request_enrichment(42, "Opened 42")
    if transition == "other_profile":
        assert engine.request_enrichment(44, "Only in original profile")
    with ThreadPoolExecutor(2) as pool:
        work = pool.submit(engine._job_enrich)
        try:
            assert waiting.wait(5)
            assert pool.submit(engine.prepare_ranking_origin).result(3)
            if transition == "next_sheet":
                assert engine.request_enrichment(43, "Opened 43")
            elif transition == "other_profile":
                with engine._job_lock:
                    engine._close_job_writer()
                    engine.settings = other
                    engine._connection()
                assert engine.request_enrichment(42, "Opened 42")
            else:
                engine.stop()
        finally:
            release.set()
        work.result(10)

    assert seen == ([42, 43] if transition == "next_sheet" else [42])
    with closing(db.connect_readonly(settings.db_path)) as conn:
        assert [r[0] for r in conn.execute("SELECT path FROM source_requests ORDER BY rowid")] == [
            f"/api/dump/{address}" for address in seen
        ]
        for address in seen:
            assert repo.system_by_name(conn, f"Opened {address}")["enriched_at"]
    if transition == "other_profile":
        with closing(db.connect_readonly(other.db_path)) as conn:
            assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
            assert repo.system_by_name(conn, "Opened 42") is None
        assert 42 not in engine._enrich_done and engine._enrich_first == [(42, "Opened 42")]
        engine._job_enrich()
        with closing(db.connect_readonly(other.db_path)) as conn:
            assert [row[0] for row in conn.execute("SELECT path FROM source_requests")] == ["/api/dump/42"]
            assert repo.system_by_name(conn, "Opened 42")["enriched_at"]


def test_sheet_opened_during_its_own_automatic_request_uses_that_same_result(owner, monkeypatch):
    engine, settings, _ = owner
    engine.settings = replace(settings, enrich_per_run=2, offline_mode=False)
    ranked = [(501, "First ranked"), (502, "Second ranked")]
    sent = []

    def send(_db, _client, _settings, address):
        sent.append(address)
        if address == 501:
            assert engine.request_enrichment(address, "Opened while being fetched")
        return {}

    monkeypatch.setattr(engine_module.Scheduler, "request", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(engine, "_enrichment_targets", lambda _, **_kw: ranked)
    monkeypatch.setattr(engine, "_read_market_enrichment_targets", lambda _, **_kw: [])
    _mock_enrichment_transport(monkeypatch, send)
    engine._job_enrich()
    assert sent == [501, 502] and not engine._enrich_first


def test_enrichment_rechecks_native_ranking_after_a_foreign_commit(owner, monkeypatch):
    engine, settings, requests = owner
    other = db.connect(settings.db_path)
    try:
        _system(other, 9300, "Kamadhenu", settings.power, "Stronghold")
        _system(other, 9301, "Synthetic missing Alpha", "Edmund Mahon", "Fortified", 1.0)
        _system(other, 9302, "Synthetic missing Beta", "Edmund Mahon", "Fortified", 2.0)
        _res(other, 9301, "res_hazardous", "eddn", 3)
        _res(other, 9302, "res_hazardous", "eddn", 3)
        other.execute(
            "UPDATE systems SET pp_observed_at=?, cycle_id=? WHERE system_address IN (9300,9301,9302)",
            (NOW.isoformat(), cycle_id(NOW)),
        )
    finally:
        other.close()
    engine.settings = replace(engine.settings, enrich_per_run=2)
    engine._job_candidates()
    with engine._job_lock:
        admitted = engine._enrichment_targets(engine._job_conn)
    assert len(admitted) >= 2
    seen = []
    with monkeypatch.context() as fresh:
        fresh.setattr(
            repo, "enriched_recently", lambda _db, address, *_args: seen.append(address) or address == admitted[0][0]
        )
        with engine._job_lock:
            assert engine._enrichment_targets(engine._job_conn, limit=1, checked_at=NOW) == admitted[1:2]
            assert engine._enrichment_targets(engine._job_conn, address=admitted[-1][0]) == admitted[-1:]
    assert seen == [admitted[0][0], admitted[1][0]]
    sent = []

    def enrich(_connection, _client, _settings, address):
        sent.append(address)
        foreign = db.connect(settings.db_path)
        try:
            foreign.execute("BEGIN IMMEDIATE")
            repo.set_meta(foreign, "synthetic:changed-after-enrichment", "yes")
            foreign.execute("COMMIT")
        finally:
            foreign.close()
        return {"synthetic": 1}

    monkeypatch.setattr(engine, "_client", lambda _conn, **_kwargs: None)
    monkeypatch.setattr(repo, "enriched_recently", lambda *_args: False)
    monkeypatch.setattr(
        engine_module.Scheduler, "request", lambda _self, *args, **kwargs: requests.append((args[0], kwargs))
    )
    _mock_enrichment_transport(monkeypatch, enrich)
    engine._job_enrich()
    assert sent == [admitted[0][0]]


def test_strategy_drops_ranked_estimates_if_source_changes_during_build(owner, monkeypatch):
    engine, settings, _requests = owner
    engine._job_candidates()
    original = engine_module.strategy_engine.build

    def build(conn, *args, **kwargs):
        result = original(conn, *args, **kwargs)
        if kwargs.get("admitted_ranking_run") is not None:
            other = db.connect(settings.db_path)
            try:
                other.execute("BEGIN IMMEDIATE")
                repo.set_meta(other, "synthetic:strategy-during-build", "changed")
                other.execute("COMMIT")
            finally:
                other.close()
        return result

    monkeypatch.setattr(engine_module.strategy_engine, "build", build)
    assert engine.strategy()["ranking_state"] == "unavailable"


def test_strategy_double_build_is_measured_on_small_synthetic_source(owner, monkeypatch):
    engine, settings, _requests = owner
    other = db.connect(settings.db_path)
    try:
        _system(other, 8099, "Kamadhenu", settings.power, "Stronghold")
        for index in range(8):
            _system(other, 8100 + index, f"Synthetic Benchmark {index}", settings.power, "Exploited", index + 1.0)
            other.execute(
                "UPDATE systems SET control_progress=0.02, undermining=5800, pp_observed_at=?, cycle_id=?"
                " WHERE system_address=?",
                (NOW.isoformat(), cycle_id(NOW), 8100 + index),
            )
    finally:
        other.close()
    engine._job_candidates()
    original = engine_module.strategy_engine.build
    durations = []

    def build(conn, *args, **kwargs):
        started = time.perf_counter()
        result = original(conn, *args, **kwargs)
        durations.append(time.perf_counter() - started)
        return result

    monkeypatch.setattr(engine_module.strategy_engine, "build", build)
    started = time.perf_counter()
    view = engine.strategy()
    elapsed = time.perf_counter() - started
    assert view["ranking_state"] == "current" and len(durations) == 2
    cards = sum(len(section["cards"]) for section in view["sections"])
    print(
        f"D419 synthetic strategy 9 systems/{cards} cards: independent={durations[0]:.6f}s "
        f"ranked={durations[1]:.6f}s total={elapsed:.6f}s"
    )


def test_ranking_worker_revalidation_cost_is_measured_on_synthetic_events(owner, monkeypatch):
    engine, settings, _requests = owner
    other = db.connect(settings.db_path)
    try:
        _seed(other)
        other.execute("BEGIN IMMEDIATE")
        other.executemany(
            "INSERT INTO journal_events(file_id,line_no,byte_offset,timestamp,event,payload,ingested_at)"
            " VALUES(1,?,?,?,'SyntheticIgnored','{}',?)",
            ((i, i * 10, NOW.isoformat(), NOW.isoformat()) for i in range(4, 10004)),
        )
        other.execute("COMMIT")
    finally:
        other.close()
    engine._job_candidates()
    epoch = engine.ranking_epoch()
    original = trials.fingerprint
    fingerprints = []

    def timed_fingerprint(*args, **kwargs):
        start = time.perf_counter()
        value = original(*args, **kwargs)
        fingerprints.append(time.perf_counter() - start)
        return value

    monkeypatch.setattr(trials, "fingerprint", timed_fingerprint)
    elapsed = []
    for _ in range(7):
        start = time.perf_counter()
        assert engine.ranking_still_current(epoch)
        elapsed.append(time.perf_counter() - start)
    assert fingerprints
    print(
        "D419 synthetic ranking revalidation 10,003 events, 7 calls: "
        f"total median={statistics.median(elapsed):.6f}s range={min(elapsed):.6f}-{max(elapsed):.6f}s; "
        f"fingerprint median={statistics.median(fingerprints):.6f}s"
    )


@pytest.mark.parametrize("source", ["markets", "powerplay", "sites"])
@pytest.mark.parametrize("status", [200, 403])
def test_waiting_for_community_data_keeps_destinations_and_filters_current(owner, monkeypatch, source, status):
    from urllib.error import HTTPError

    from emerit import net
    from emerit.sources import ardent, community
    from tests.test_net import FakeResponse

    engine, settings, _requests = owner
    engine.settings = replace(settings, offline_mode=False, jobs_enabled=True, http_min_interval_seconds=0)
    ranking = Job("candidates", "Synthetic", engine._job_candidates)
    engine.scheduler.add(ranking)
    conn = engine._connection()
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        for offset in range(6):
            name = engine.reference_system if offset == 0 else f"Synthetic {offset}"
            _system(conn, 9500 + offset, name, "Edmund Mahon", "Fortified", float(offset))
            _res(conn, 9500 + offset, "res_hazardous", "eddn", 3)
    engine._job_role_context()
    engine._job_candidates()
    spec = present.CandidateFilter()
    before = engine.candidates_page(spec, present.DEFAULT_SORT, 50)
    choices = engine.candidate_choices()
    assert before["ranking_state"] == choices["_ranking_state"] == "current" and len(before["rows"]) == 5
    entered, release = Event(), Event()
    quote = {
        "systemAddress": 9501,
        "systemName": "Synthetic 1",
        "marketId": 77,
        "stationName": "Market Port",
        "commodityName": "platinum",
        "sellPrice": 330000,
        "demand": 120,
        "updatedAt": NOW.isoformat(),
    }

    payload = json.dumps([quote]).encode()
    if source == "powerplay":
        engine.set_powerplay_interest(9501)
        payload = json.dumps(
            {
                "record": {
                    "id64": 9501,
                    "name": "Synthetic 1",
                    "updated_at": NOW.isoformat(),
                    "controlling_power": "Edmund Mahon",
                    "power_state": "Stronghold",
                }
            }
        ).encode()
    elif source == "sites":
        monkeypatch.setattr(community, "SOURCES", community.SOURCES[:1])
        monkeypatch.setattr(community, "BINARY_SOURCES", ())
        monkeypatch.setattr(community, "now_iso", lambda: engine_module.iso_utc(NOW))
        payload = b"System,Body,Material,RES\nSynthetic 1,2 A Ring,Platinum,Hazardous\n"

    def waiting(request, timeout):
        entered.set()
        assert release.wait(10)
        if status == 403:
            raise HTTPError(request.full_url, status, "Synthetic refusal", {}, None)
        return FakeResponse(status, payload)

    monkeypatch.setattr(net, "_default_opener", waiting)
    monkeypatch.setattr(ardent, "market_commodities", lambda _methods: ("platinum",))
    with ThreadPoolExecutor(max_workers=1) as pool:
        attempt = pool.submit(getattr(engine, "_job_" + source))
        try:
            assert entered.wait(5)
            with engine_module.optional_ranking_read(timeout=0.3):
                during = engine.candidates_page(spec, present.DEFAULT_SORT, 50)
                assert during["ranking_state"] == "current" and during["rows"] == before["rows"]
                assert engine.candidate_choices() == choices
        finally:
            release.set()
        if status == 403:
            with pytest.raises(net.HttpError):
                attempt.result(5)
        else:
            assert attempt.result(5)
    assert [tuple(row) for row in conn.execute("SELECT method,status FROM source_requests")] == [("GET", status)]
    if source == "markets":
        rows = conn.execute("SELECT sell_price,observed_at,source FROM market_observations")
        expected = (330000, engine_module.iso_utc(NOW), "ardent")
    elif source == "powerplay":
        rows = conn.execute("SELECT system_address,observed_at,source FROM pp_observations WHERE source='spansh'")
        expected = (9501, engine_module.iso_utc(NOW), "spansh")
    else:
        rows = conn.execute("SELECT system_address,fetched_at,source FROM site_catalog")
        expected = (9501, engine_module.iso_utc(NOW), "elitemining_res")
        assert bool(repo.get_meta(conn, engine_module.SITES_META_KEY)) == (status == 200)
    assert [tuple(row) for row in rows] == ([expected] if status == 200 else [])
    assert ranking.inputs_revision == (1 if status == 200 else 0)
    assert engine.candidates_page(spec, present.DEFAULT_SORT, 50)["ranking_state"] != "current"


@pytest.mark.parametrize("source", ["powerplay", "sites"])
def test_planning_systems_and_parsing_sites_leave_the_destination_reader_available(owner, monkeypatch, source):
    from emerit import net
    from emerit.sources import community
    from tests.test_net import FakeResponse

    engine, settings, _requests = owner
    engine.settings = replace(settings, offline_mode=False, jobs_enabled=True)
    engine.scheduler.add(Job("candidates", "Synthetic", lambda: ""))
    entered, release = Event(), Event()

    def pause():
        entered.set()
        assert release.wait(10)

    if source == "powerplay":
        original_pass = engine._scheduled_collection

        @contextmanager
        def observe_plan(settings, name, worker):
            with original_pass(settings, name, worker) as (conn, client, attempt):
                conn.set_trace_callback(
                    lambda sql: pause() if "FROM signal_sightings WHERE signal_class LIKE 'res%'" in sql else None
                )
                yield conn, client, attempt

        monkeypatch.setattr(engine, "_scheduled_collection", observe_plan)
    else:
        label, url, parse = community.SOURCES[0]

        def parse_sites(text, rules):
            pause()
            return parse(text, rules)

        monkeypatch.setattr(community, "SOURCES", ((label, url, parse_sites),))
        monkeypatch.setattr(community, "BINARY_SOURCES", ())
        monkeypatch.setattr(net, "_default_opener", lambda *_args: FakeResponse(200, b"System,Body,Material,RES\n"))

    with ThreadPoolExecutor(max_workers=1) as pool:
        attempt = pool.submit(getattr(engine, "_job_" + source))
        try:
            assert entered.wait(5)
            assert engine._job_lock.acquire(timeout=0.5)
            engine._job_lock.release()
        finally:
            release.set()
        assert attempt.result(5)


@pytest.mark.parametrize("source", ["markets", "sites", "powerplay"])
def test_community_lookup_returning_during_publication_keeps_its_receipt_on_shutdown(owner, monkeypatch, source):
    from emerit import net
    from tests.test_net import FakeResponse

    engine, settings, _requests = owner
    engine.settings = replace(settings, offline_mode=False)
    conn = engine._connection()
    engine.settings = replace(engine.settings, jobs_enabled=True)
    if source == "powerplay":
        engine.set_powerplay_interest(9500)
    entered, release, receiving = Event(), Event(), Event()
    requests = []
    original_record = net.HttpClient._record

    def record(client, *args, **kwargs):
        receiving.set()
        return original_record(client, *args, **kwargs)

    def lookup(request, timeout):
        requests.append(request.full_url)
        entered.set()
        assert release.wait(10)
        if source == "sites":
            return FakeResponse(200, b"System,Body,Material,RES\nSynthetic,2 A Ring,Platinum,Hazardous\n")
        if source == "powerplay":
            return FakeResponse(200, json.dumps({"record": {"id64": 9500, "updated_at": NOW.isoformat()}}).encode())
        return FakeResponse(200, json.dumps({"systemAddress": 9500, "systemName": engine.reference_system}).encode())

    monkeypatch.setattr(net, "_default_opener", lookup)
    monkeypatch.setattr(net.HttpClient, "_record", record)
    with ThreadPoolExecutor(max_workers=1) as pool:
        attempt = pool.submit(getattr(engine, "_job_" + source))
        try:
            assert entered.wait(5)
            acquired = engine._job_lock.acquire(timeout=1)
            assert acquired
            try:
                with conn:
                    conn.execute("BEGIN IMMEDIATE")
                    release.set()
                    assert receiving.wait(5)
                    engine.stop_event.set()
            finally:
                engine._job_lock.release()
        finally:
            release.set()
        if source == "powerplay":
            assert attempt.result(5)
        else:
            with pytest.raises(net.Cancelled):
                attempt.result(5)
    assert len(requests) == 1
    assert not any(req[0] in ("candidates", "discord") for req in _requests)
    assert [tuple(row) for row in conn.execute("SELECT method,status FROM source_requests")] == [("GET", 200)]


def test_display_choices_during_ranking_and_after_publication_keep_it_available(owner, monkeypatch):
    engine, settings, requests = owner
    engine._replace_configuration_settings(jobs_enabled=True)
    writer = engine._connection()
    _system(writer, 1, "Synthetic", "Edmund Mahon", "Exploited", 1)
    _station(writer, 101, 1, "Synthetic Port", "L")
    original = engine_module.candidate_engine.generate_messages

    def sort_while_calculating(*args, **kwargs):
        engine.set_ui_state("candidates_sort", "score")
        assert engine.flush_writes(5)
        return original(*args, **kwargs)

    monkeypatch.setattr(engine_module.candidate_engine, "generate_messages", sort_while_calculating)
    job = _begin_candidate_attempt(engine)
    first = engine._ranking_publication
    assert first is not None and first.current
    engine.set_ui_state("candidates_columns", "system,score")
    assert engine.flush_writes(5)
    assert engine.ranking_still_current(engine.ranking_epoch())
    engine._record_job(job, "synthetic", NOW, NOW, "ok", "done")
    renewed = engine._ranking_publication
    assert renewed is not None and renewed is not first and renewed.current
    engine.set_ui_state("candidates_sort", "system")
    engine.set_ui_state("candidates_sort", "system")
    assert engine.flush_writes(5)
    engine._record_job(job, "synthetic", NOW, NOW, "ok", "done")
    assert engine.ranking_still_current(engine.ranking_epoch())
    assert writer.execute("SELECT COUNT(*) FROM job_runs WHERE job='candidates'").fetchone()[0] == 1
    assert not any(req[:2] == ("candidates", "interface") for req in requests)
    assert engine.ui_state("candidates_columns") == "system,score"
    with closing(db.connect(settings.db_path)) as other:
        _market(other, 101, "platinum", 350000, 10, 0)
        assert other.execute("SELECT sell_price FROM market_observations WHERE market_id=101").fetchone()[0] == 350000
    engine.set_ui_state("candidates_sort", "score")
    assert engine.flush_writes(5)
    assert not engine.ranking_still_current(engine.ranking_epoch())
    assert engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 20)["ranking_state"] == "dated"


def test_first_ranking_and_an_accepted_display_choice_can_start_together(owner, monkeypatch):
    engine, _, _ = owner
    assert engine._job_conn is None
    saving, release, opening = Event(), Event(), Event()
    order = []
    save, connect = engine._ranking_display_writer.save, engine._connection

    def paused_save(key, value):
        saving.set()
        assert release.wait(5)
        result = save(key, value)
        order.append("saved")
        return result

    def opening_writer():
        opening.set()
        result = connect()
        order.append("writer ready")
        return result

    monkeypatch.setattr(engine._ranking_display_writer, "save", paused_save)
    monkeypatch.setattr(engine, "_connection", opening_writer)
    with ThreadPoolExecutor(max_workers=1) as pool:
        engine.set_ui_state("candidates_sort", "score")
        assert saving.wait(5)
        future = pool.submit(engine._job_candidates)
        try:
            assert opening.wait(5)
        finally:
            release.set()
        future.result(10)
    assert "saved" in order and "writer ready" in order
    assert engine.ranking_still_current(engine.ranking_epoch())
