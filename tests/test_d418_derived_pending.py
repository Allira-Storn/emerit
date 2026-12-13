# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Pending derivation is observable and retried without touching real data."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import MethodType

import pytest

from emerit import i18n, trials
from emerit.app import frame_view
from emerit.app.engine import DERIVE_DELAY, AppEngine
from emerit.app.jobs import Job

NOW = datetime(2026, 9, 14, 20, 0, tzinfo=UTC)


def _engine(settings, conn, monkeypatch, *, enabled=True, stopped=False, native=False):
    current = [NOW]
    engine = AppEngine(
        replace(settings, jobs_enabled=enabled, enrich_per_run=1),
        enable_journal=False,
        enable_eddn=False,
        clock=lambda: current[0],
    )
    engine.started_at = NOW
    if stopped:
        engine.stop_event.set()
    if not native:
        monkeypatch.setattr(engine, "_connection", lambda: conn)
        engine.scheduler.record = None
        engine.scheduler.on_run = None
        engine.scheduler.on_start = None
    engine.scheduler.add(Job("derive", "Derive", engine._job_derive))
    return engine, current


def _collision(*args, **kwargs):
    raise trials.DerivationSnapshotChanged("synthetic collision")


@pytest.mark.parametrize("entry", ["derive", "candidates"])
def test_scheduled_snapshot_collision_defers_without_a_failed_job(settings, conn, monkeypatch, entry):
    engine, current = _engine(settings, conn, monkeypatch)
    if entry == "candidates":
        engine.scheduler.add(Job("candidates", "Candidates", engine._job_candidates))
    job = engine.scheduler.get(entry)
    monkeypatch.setattr(trials, "ensure_derived", _collision)
    assert engine.scheduler.run_job(job) == "deferred"
    assert not job.running and job.failures == 0 and job.last_status is None
    assert engine._derivation_pending and job.due_at == NOW + timedelta(seconds=30)
    monkeypatch.setattr(trials, "ensure_derived", lambda *args: False)
    current[0] += timedelta(seconds=30)
    assert engine.scheduler.run_job(engine.scheduler.get("derive")) == "ok"
    assert not engine._derivation_pending


@pytest.mark.parametrize("previous", [False, True])
def test_journal_commit_before_ranking_snapshot_preserves_history_and_retries(
    settings, conn, monkeypatch, request, previous
):
    from emerit.storage import repo
    from tests.test_d418_derived_consistency import _seed

    engine, current = _engine(settings, conn, monkeypatch, native=True)
    request.addfinalizer(engine.stop)
    engine._job_role_context()
    scheduler = engine.scheduler
    job = scheduler.add(Job("candidates", "Candidates", engine._job_candidates, interval=timedelta(minutes=30)))
    if previous:
        assert scheduler.run_job(job) == "ok"
    last = job.last_status, job.last_summary, job.last_ok_at, job.runs
    published = repo.latest_candidate_run(conn)
    ensure = engine._ensure_derived

    def journal_update(writer):
        result = ensure(writer)
        _seed(conn)  # Independent commit before the ranking opens its own snapshot.
        return result

    with monkeypatch.context() as patch:
        patch.setattr(engine, "_ensure_derived", journal_update)
        assert scheduler.run_job(job) == "deferred"

    assert not job.running and job.failures == 0
    assert (job.last_status, job.last_summary, job.last_ok_at, job.runs) == last
    assert repo.latest_candidate_run(conn) == published
    assert engine._derivation_pending
    assert job.due_at == scheduler.get("derive").due_at == NOW + timedelta(seconds=30)
    assert scheduler.tick() == 0
    current[0] += timedelta(seconds=30)
    assert scheduler.tick() == 2
    assert not engine._derivation_pending
    assert job.last_status == "ok" and job.requested is None
    assert repo.latest_candidate_run(conn) != published
    assert repo.get_meta(conn, trials.META_KEY) == trials.fingerprint(conn, engine.settings, engine.rules)
    history = conn.execute("SELECT status FROM job_runs WHERE job='candidates'").fetchall()
    assert [row[0] for row in history] == ["ok"] * (1 + previous)
    assert scheduler.tick() == 0


def test_incompatible_derivation_version_remains_a_ranking_error(settings, conn, monkeypatch, request):
    from emerit import ranking_admission

    engine, _ = _engine(settings, conn, monkeypatch, native=True)
    request.addfinalizer(engine.stop)
    engine._job_role_context()
    job = engine.scheduler.add(Job("candidates", "Candidates", engine._job_candidates))
    monkeypatch.setattr(ranking_admission, "DERIVE_VERSION", trials.DERIVE_VERSION + 1)
    assert engine.scheduler.run_job(job) == "erreur"
    assert job.failures == 1 and not engine._derivation_pending
    assert engine.scheduler.get("derive").requested is None


@pytest.mark.parametrize("entry", ["derive", "candidates", "enrich"])
def test_collision_in_each_job_sets_pending_and_coalesces_retry(settings, conn, monkeypatch, entry):
    engine, current = _engine(settings, conn, monkeypatch)
    engine._derivation_pending = False
    monkeypatch.setattr(trials, "ensure_derived", _collision)
    job = getattr(engine, f"_job_{entry}")
    for _ in range(2):
        with pytest.raises(trials.DerivationSnapshotChanged):
            job()
    queued = engine.scheduler.get("derive")
    assert engine._derivation_pending is True
    assert queued.requested is not None
    assert queued.due_at == NOW + timedelta(seconds=30)
    assert engine.scheduler.next_due() is None

    # One real scheduler request becomes one successful pass, without network or extra work.
    monkeypatch.setattr(trials, "ensure_derived", lambda *args: False)
    current[0] += timedelta(seconds=30)
    assert engine.scheduler.tick() == 1
    assert engine._derivation_pending is False
    assert queued.requested is None and queued.due_at is None
    assert engine.scheduler.tick() == 0


@pytest.mark.parametrize(("enabled", "stopped"), [(False, False), (True, True)])
def test_disabled_or_stopped_engine_does_not_schedule_retry(settings, conn, monkeypatch, enabled, stopped):
    engine, _ = _engine(settings, conn, monkeypatch, enabled=enabled, stopped=stopped)
    monkeypatch.setattr(trials, "ensure_derived", _collision)
    with pytest.raises(trials.DerivationSnapshotChanged):
        engine._job_derive()
    assert engine._derivation_pending is True
    queued = engine.scheduler.get("derive")
    assert queued.requested is None and queued.due_at is None


def test_health_carries_pending_from_engine_without_database_access(settings, conn, monkeypatch):
    engine, _ = _engine(settings, conn, monkeypatch)
    monkeypatch.setattr(engine, "_starter_data_health", lambda _path: {})

    def no_database(*args, **kwargs):
        raise AssertionError("health must not open a database")

    monkeypatch.setattr(engine, "_connection", no_database)
    monkeypatch.setattr(engine, "_read", no_database)
    engine._derivation_pending = True
    assert engine.health()["derivation_pending"] is True
    assert any(item["key"] == "derivation_pending" for item in frame_view.banners(engine.health()))
    engine._derivation_pending = False
    assert engine.health()["derivation_pending"] is False
    assert all(item["key"] != "derivation_pending" for item in frame_view.banners(engine.health()))


@pytest.mark.parametrize("language", ["fr", "en"])
def test_pending_banner_translated_once_and_unrelated_error_preserved(language):
    original = i18n.capture_interface()
    try:
        assert i18n.preview(language)
        health = {
            "started": True,
            "jobs_enabled": True,
            "derivation_pending": True,
            "jobs": [
                {
                    "name": "derive",
                    "label": "Derive",
                    "last_status": "erreur",
                    "last_summary": "DerivationSnapshotChanged: synthetic",
                },
                {
                    "name": "candidates",
                    "label": "Candidates",
                    "last_status": "erreur",
                    "last_summary": "DerivationSnapshotChanged: synthetic",
                },
                {
                    "name": "other",
                    "label": "Other",
                    "last_status": "erreur",
                    "last_summary": "ValueError: other failure",
                },
            ],
        }
        banners = frame_view.banners(health)
        pending = [item for item in banners if item["key"] == "derivation_pending"]
        assert len(pending) == 1
        assert {item["key"] for item in banners} == {"derivation_pending", "job:other"}
        assert "other failure" in next(item["text"] for item in banners if item["key"] == "job:other")
        text = pending[0]["text"]
        if language == "fr":
            assert "sessions, ventes et visites" in text
            assert "incomplètes" in text
        else:
            assert "session" in text.lower() and "sale" in text.lower() and "visit" in text.lower()
            assert "incomplete" in text.lower()
    finally:
        i18n.restore_interface(original)


def test_noncollision_error_remains_an_error_and_does_not_schedule_retry(settings, conn, monkeypatch):
    engine, _ = _engine(settings, conn, monkeypatch)
    engine._derivation_pending = False

    def fail(*args):
        raise ValueError("unrelated failure")

    monkeypatch.setattr(trials, "ensure_derived", fail)
    with pytest.raises(ValueError, match="unrelated failure"):
        engine._job_derive()
    assert engine._derivation_pending is True
    assert engine.scheduler.get("derive").requested is None

    monkeypatch.setattr(trials, "ensure_derived", lambda *args: False)
    assert engine._job_derive() == "à jour"
    assert engine._derivation_pending is False


def _success_entry(engine, settings, monkeypatch, entry):
    """Make the rest of each job synthetic while preserving its real derivation entry."""
    if entry == "enrich":
        monkeypatch.setattr(engine, "_enrichment_targets", lambda _conn, **_kwargs: [])
        monkeypatch.setattr(engine, "_client", lambda _conn, **_kwargs: None)
        return engine._job_enrich()

    from emerit.app import engine as engine_module

    monkeypatch.setattr(engine_module.candidate_engine, "generate_messages", lambda *_args, **_kwargs: [])
    return engine._job_candidates()


@pytest.mark.parametrize("entry", ["candidates", "enrich"])
def test_other_job_success_keeps_warning_until_derived_event(settings, conn, monkeypatch, entry, request):
    engine, current = _engine(settings, conn, monkeypatch)
    request.addfinalizer(engine.stop)
    if entry == "candidates":
        # A native ranking uses the Engine's own writer, a committed derivation and received roles.
        monkeypatch.setattr(engine, "_connection", MethodType(AppEngine._connection, engine))
        trials.ensure_derived(conn, engine.settings, engine.rules)
        engine._job_role_context()
        assert engine.role_snapshot() is not None and engine._connection() is engine._job_conn
    monkeypatch.setattr(engine, "_starter_data_health", lambda _path: {})

    def fail(*_args):
        raise ValueError("synthetic unrelated error")

    monkeypatch.setattr(trials, "ensure_derived", fail)
    with pytest.raises(ValueError):
        engine._job_derive()
    queued = engine.scheduler.get("derive")
    assert queued.requested is None
    monkeypatch.setattr(trials, "ensure_derived", lambda *_args: False)

    published = []
    for _ in range(2):
        _success_entry(engine, settings, monkeypatch, entry)
        if entry == "candidates":
            assert engine.ranking_still_current(engine.ranking_epoch())
            published.append(engine.last_candidates["run_id"])
    if entry == "candidates":
        assert len(set(published)) == 2
        assert conn.execute("SELECT COUNT(*) FROM candidate_runs").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM source_requests").fetchone()[0] == 0
    assert engine.health()["derivation_pending"] is True
    assert any(b["key"] == "derivation_pending" for b in frame_view.banners(engine.health()))
    assert queued.requested is not None and queued.due_at == NOW + DERIVE_DELAY
    assert engine.scheduler.next_due() is None

    events = []

    def capture(kind, payload):
        if kind == "derived":
            events.append((engine.health()["derivation_pending"], payload))

    monkeypatch.setattr(engine, "_emit", capture)
    current[0] += DERIVE_DELAY
    assert engine.scheduler.tick() == 1
    assert len(events) == 1 and events[0][0] is True
    assert engine.health()["derivation_pending"] is False
    assert all(b["key"] != "derivation_pending" for b in frame_view.banners(engine.health()))
    assert queued.requested is None and queued.due_at is None
    assert engine.scheduler.tick() == 0


@pytest.mark.parametrize(("enabled", "stopped"), [(False, False), (True, True)])
def test_success_outside_derive_does_not_schedule_when_disabled_or_stopped(
    settings, conn, monkeypatch, enabled, stopped
):
    engine, _ = _engine(settings, conn, monkeypatch, enabled=enabled, stopped=stopped)
    engine._derivation_pending = True
    monkeypatch.setattr(trials, "ensure_derived", lambda *_args: False)
    _success_entry(engine, settings, monkeypatch, "enrich")
    assert engine._derivation_pending is True
    queued = engine.scheduler.get("derive")
    assert queued.requested is None and queued.due_at is None


def test_success_accelerates_one_collision_retry_already_scheduled(settings, conn, monkeypatch):
    engine, _ = _engine(settings, conn, monkeypatch)
    monkeypatch.setattr(trials, "ensure_derived", _collision)
    with pytest.raises(trials.DerivationSnapshotChanged):
        engine._job_enrich()
    queued = engine.scheduler.get("derive")
    assert queued.due_at == NOW + timedelta(seconds=30)
    monkeypatch.setattr(trials, "ensure_derived", lambda *_args: False)
    _success_entry(engine, settings, monkeypatch, "enrich")
    assert engine._derivation_pending is True
    assert queued.due_at == NOW + DERIVE_DELAY


def test_collision_during_derived_notification_is_not_erased(settings, conn, monkeypatch):
    engine, _ = _engine(settings, conn, monkeypatch)
    engine._derivation_pending = True
    monkeypatch.setattr(trials, "ensure_derived", lambda *_args: False)

    def capture(kind, payload):
        if kind == "derived":
            monkeypatch.setattr(trials, "ensure_derived", _collision)
            with engine._job_lock:
                with pytest.raises(trials.DerivationSnapshotChanged):
                    engine._ensure_derived(conn)

    monkeypatch.setattr(engine, "_emit", capture)
    assert engine._job_derive() == "à jour"
    assert engine._derivation_pending is True
    queued = engine.scheduler.get("derive")
    assert queued.requested is not None and queued.due_at == NOW + timedelta(seconds=30)
