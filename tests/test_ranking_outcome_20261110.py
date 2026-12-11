"""Typed local ranking outcomes preserve retry policy and actionable wording."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from emerit import candidates, i18n, rank_prose
from emerit.app import collection_jobs_view, frame_view, present
from emerit.app import engine as engine_module
from emerit.app.jobs import Job, JobInputsRejected, JobStorageFailure, Scheduler
from emerit.storage import repo
from tests.test_candidates import _res, _system

pytest_plugins = ("tests.test_ship_roles_engine",)
NOW = datetime(2026, 11, 10, 9, tzinfo=UTC)


@pytest.mark.parametrize("reason", ["capacity", "invalid_data"])
def test_refusal_blocks_same_input_and_clears_after_success(reason):
    now = [NOW]
    scheduler = Scheduler(clock=lambda: now[0])
    calls = []

    def rejected():
        calls.append(True)
        raise JobInputsRejected("synthetic", reason=reason)

    job = scheduler.add(Job("candidates", "ranking", rejected, interval=timedelta(minutes=30)), run_at_start=True)
    assert scheduler.tick() == 1
    state = scheduler.describe()[0]
    assert state["inputs_blocked"] and state["last_outcome"] == reason and state["due_in_seconds"] is None
    now[0] += timedelta(hours=2)
    scheduler.request("candidates")
    assert scheduler.tick() == 0 and calls == [True]
    job.fn = lambda: "done"
    scheduler.request("candidates", inputs_changed=True)
    assert scheduler.tick() == 1 and scheduler.describe()[0]["last_outcome"] is None


def test_new_revision_during_refusal_is_not_reported_as_blocked():
    scheduler = Scheduler(clock=lambda: NOW)

    def rejected():
        scheduler.request("candidates", trigger="changed", inputs_changed=True)
        raise JobInputsRejected("synthetic", reason="invalid_data")

    job = scheduler.add(Job("candidates", "ranking", rejected), run_at_start=True)
    assert scheduler.run_job(job) == "erreur"
    state = scheduler.describe()[0]
    assert state["last_outcome"] == "invalid_data"
    assert not state["inputs_blocked"] and state["requested"] == "changed" and state["due_in_seconds"] == 0
    text = frame_view.banners({"jobs": [state]})[0]["text"]
    assert "imminent" in text and "modification" not in text


def test_running_retry_keeps_the_last_completed_outcome_until_replaced():
    scheduler = Scheduler(clock=lambda: NOW)
    states = []

    def first():
        raise JobInputsRejected("synthetic", reason="invalid_data")

    job = scheduler.add(Job("candidates", "ranking", first), run_at_start=True)
    assert scheduler.tick() == 1

    def retry():
        states.append(scheduler.describe()[0])
        return "done"

    job.fn = retry
    scheduler.request("candidates", inputs_changed=True)
    assert scheduler.tick() == 1
    assert states[0]["running"] and states[0]["last_outcome"] == "invalid_data"
    assert scheduler.describe()[0]["last_outcome"] is None


def test_transient_storage_failure_uses_normal_retry():
    def failed():
        raise JobStorageFailure("synthetic")

    scheduler = Scheduler(clock=lambda: NOW)
    scheduler.add(Job("candidates", "ranking", failed, interval=timedelta(hours=1)), run_at_start=True)
    assert scheduler.tick() == 1
    state = scheduler.describe()[0]
    assert state["last_outcome"] == "storage" and not state["inputs_blocked"]
    assert state["due_in_seconds"] == 1800
    assert "30 min" in frame_view.banners({"jobs": [state]})[0]["text"]


@pytest.mark.parametrize(
    ("reason", "fr", "en"),
    [
        ("capacity", "Le classement dépasse la capacité locale", "The ranking exceeds local capacity"),
        (
            "invalid_data",
            "Certaines données du classement ne peuvent pas être traitées",
            "Some ranking data cannot be processed",
        ),
        ("storage", "Le classement n'a pas pu être préparé", "The ranking could not be prepared"),
    ],
)
@pytest.mark.parametrize("language", ["fr", "en"])
def test_same_safe_outcome_in_banner_freshness_and_collection(reason, fr, en, language):
    previous = i18n.current()
    i18n.install(language)
    try:
        job = {
            "name": "candidates",
            "label": "ranking",
            "last_status": "erreur",
            "last_outcome": reason,
            "last_summary": "RAW_SECRET_PATH",
            "last_finished_at": NOW.isoformat(),
            "due_in_seconds": None,
            "enabled": True,
            "running": False,
            "inputs_blocked": reason != "storage",
            "jobs_enabled": True,
            "available": True,
            "declared": True,
        }
        expected = fr if language == "fr" else en
        banner = frame_view.banners({"jobs": [job]})[0]["text"]
        freshness = present.ranking_freshness(
            None,
            NOW,
            power=None,
            activities=[],
            methods=[],
            pad=None,
            prose=rank_prose.canonical(language),
            job_state=job,
        )["tip"]
        detail = collection_jobs_view.job_detail(job, NOW, lang=i18n.lang(language))["summary"]
        for text in (banner, freshness, detail):
            assert expected in text and "RAW_SECRET_PATH" not in text
        assert "Nouvel essai en cours" not in banner and "Another automatic attempt is scheduled" not in banner
    finally:
        i18n.install(previous)


def test_real_engine_rejects_invalid_keys_without_replacing_previous_ranking(owner, monkeypatch):
    engine, _settings, _requests = owner
    with engine._job_lock:
        _system(engine._connection(), 3341, "Synthetic key", "Li Yong-Rui", "Exploited")
        _res(engine._connection(), 3341, "res_high", "eddn", 1)
        engine._ensure_derived(engine._connection())
    job = engine.scheduler.add(Job("candidates", "ranking", engine._job_candidates), run_at_start=True)
    assert engine.scheduler.tick() == 1 and job.last_status == "ok"
    before = dict(repo.latest_candidate_run(engine._job_conn))
    rows_before = list(repo.latest_candidates(engine._job_conn, before["run_id"]))
    monkeypatch.setattr(candidates, "_candidate_rank_key", lambda _candidate: (float("nan"),))
    _res(engine._job_conn, 3341, "res_haz", "eddn", 0)
    engine.scheduler.request("candidates", inputs_changed=True)
    assert engine.scheduler.tick() == 1
    assert job.last_outcome == "invalid_data" and job.blocked_inputs_revision is not None
    assert dict(repo.latest_candidate_run(engine._job_conn)) == before
    assert list(repo.latest_candidates(engine._job_conn, before["run_id"])) == rows_before


def test_streamed_ranking_summary_counts_the_published_rows(owner, monkeypatch):
    engine, _settings, _requests = owner
    events = []
    engine.subscribe(lambda kind, data: events.append((kind, data)))
    with engine._job_lock:
        for address in (3351, 3352, 3353):
            _system(engine._connection(), address, f"Synthetic {address}", "Li Yong-Rui", "Exploited")
            _res(engine._connection(), address, "res_high", "eddn", 1)
        engine._ensure_derived(engine._connection())
    real_evaluate = candidates.evaluate_system
    statuses = {3351: "recommandable", 3352: "à vérifier", 3353: "exclu"}

    def distinct_statuses(*args, **kwargs):
        result = real_evaluate(*args, **kwargs)
        result.status = statuses[result.system_address]
        return result

    monkeypatch.setattr(candidates, "evaluate_system", distinct_statuses)
    summary = engine._job_candidates()
    run = repo.latest_candidate_run(engine._job_conn)
    rows = list(repo.latest_candidates(engine._job_conn, run["run_id"]))
    expected = {key: sum(row["status"] == key for row in rows) for key in ("recommandable", "à vérifier", "exclu")}
    assert expected == {"recommandable": 1, "à vérifier": 1, "exclu": 1}
    assert len(rows) == run["candidate_count"] == engine.last_candidates["total"] == 3
    assert engine.last_candidates["counts"] == expected
    assert summary == engine_module._candidates_success_summary(3, expected, lang=i18n.interface())
    delivered = [data for kind, data in events if kind == "candidates"]
    assert len(delivered) == 1 and delivered[0]["total"] == 3 and delivered[0]["counts"] == expected


def test_invalid_encoded_candidate_blocks_retry_without_replacing_the_head(owner, monkeypatch):
    engine, _settings, _requests = owner
    with engine._job_lock:
        _system(engine._connection(), 3354, "Synthetic invalid", "Li Yong-Rui", "Exploited")
        _res(engine._connection(), 3354, "res_high", "eddn", 1)
        engine._ensure_derived(engine._connection())
    scheduler = engine.scheduler
    job = scheduler.add(Job("candidates", "ranking", engine._job_candidates), run_at_start=True)
    assert scheduler.tick() == 1 and job.last_status == "ok"
    before = dict(repo.latest_candidate_run(engine._job_conn))
    evaluate = candidates.evaluate_system

    def invalid_evidence(*args, **kwargs):
        result = evaluate(*args, **kwargs)
        result.evidence["state_prices"] = [{"commodity": "platinum", "seen_price": float("nan")}]
        return result

    monkeypatch.setattr(candidates, "evaluate_system", invalid_evidence)
    _res(engine._job_conn, 3354, "res_haz", "eddn", 0)
    scheduler.request("candidates", inputs_changed=True)
    assert scheduler.tick() == 1
    assert job.last_outcome == "invalid_data" and job.blocked_inputs_revision is not None
    assert dict(repo.latest_candidate_run(engine._job_conn)) == before
    for _ in range(3):
        scheduler.request("candidates")
        assert scheduler.tick() == 0


def test_real_engine_storage_failure_preserves_head_and_is_retryable(owner, monkeypatch):
    engine, _settings, _requests = owner
    with engine._job_lock:
        _system(engine._connection(), 3342, "Synthetic disk", "Li Yong-Rui", "Exploited")
        _res(engine._connection(), 3342, "res_high", "eddn", 1)
        engine._ensure_derived(engine._connection())
    job = engine.scheduler.add(
        Job("candidates", "ranking", engine._job_candidates, interval=timedelta(hours=1)), run_at_start=True
    )
    assert engine.scheduler.tick() == 1 and job.last_status == "ok"
    before = dict(repo.latest_candidate_run(engine._job_conn))

    def disk_failure(**_kwargs):
        raise OSError("synthetic storage failure")

    monkeypatch.setattr(candidates.tempfile, "TemporaryFile", disk_failure)
    engine.scheduler.request("candidates", inputs_changed=True)
    assert engine.scheduler.tick() == 1
    assert job.last_outcome == "storage" and job.blocked_inputs_revision is None and job.due_at is not None
    assert dict(repo.latest_candidate_run(engine._job_conn)) == before


@pytest.mark.parametrize(("jobs_enabled", "job_enabled"), [(False, True), (True, False)])
def test_disabled_scheduler_does_not_promise_a_storage_retry(jobs_enabled, job_enabled):
    job = {
        "name": "candidates",
        "last_status": "erreur",
        "last_outcome": "storage",
        "last_summary": "synthetic",
        "inputs_blocked": False,
        "running": False,
        "due_in_seconds": 60,
        "enabled": job_enabled,
    }
    text = frame_view.banners({"jobs": [job], "jobs_enabled": jobs_enabled})[0]["text"]
    assert "Nouvel essai dans" not in text and "Nouvel essai imminent" not in text
    assert "Aucun nouvel essai" in text


def test_incomparable_keys_refuse_and_cannot_finish(settings):
    settings.data_dir.mkdir()
    with candidates.incremental_ranking(rank_prose.canonical("fr"), settings=settings) as capture:
        capture._offsets = [((1,), 0, 1, b"a"), (("x",), 1, 1, b"b")]
        with pytest.raises(candidates.RankingKeyRejected, match="cannot be compared"):
            capture.prepare_order()
        with pytest.raises(candidates.RankingSpoolError, match="already complete"):
            capture.finish()
