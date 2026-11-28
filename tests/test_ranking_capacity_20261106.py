"""Capacity refusals keep exact details and await a real source/settings request."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from emerit import candidates, rank_prose
from emerit.app import engine as engine_module
from emerit.app import frame_view, present
from emerit.app.jobs import Job, JobInputsRejected, Scheduler
from emerit.storage import repo
from tests.test_ship_roles_engine import NOW
from tests.test_ship_roles_engine import owner as owner


def ranking(size):
    return [candidates.Candidate(1, "Synthetic", evidence={"detail": "x" * size})]


def encoded_size(rows):
    return sum(len(repo.encoded_candidate_bytes(row)) for row in rows)


def test_four_mebibyte_row_boundary_preserves_all_details():
    projection = rank_prose.canonical("fr")
    overhead = encoded_size(candidates.encode_ranking(ranking(0), projection)) - 8
    allowed = candidates.RANKING_MAX_ROW_BYTES - overhead
    exact = candidates.encode_ranking(ranking(allowed), projection)
    assert encoded_size(exact) - 8 == 4 * 1024 * 1024
    assert json.loads(exact[0][-1])["detail"] == "x" * allowed
    with pytest.raises(candidates.RankingCapacityExceeded) as refused:
        candidates.encode_ranking(ranking(allowed + 1), projection)
    assert refused.value.dimension == "row bytes"
    assert not isinstance(refused.value, candidates.CandidateSelectionChanged)
    assert candidates.RANKING_MAX_PAYLOAD_BYTES == 1024 * 1024 * 1024
    assert candidates.RANKING_MAX_ROWS == 100_000


def test_total_limit_is_independent_of_row_limit(monkeypatch):
    projection = rank_prose.canonical("fr")
    data = ranking(1000) * 2
    size = encoded_size(candidates.encode_ranking(data, projection))
    monkeypatch.setattr(candidates, "RANKING_MAX_PAYLOAD_BYTES", size)
    assert len(candidates.encode_ranking(data, projection)) == 2
    monkeypatch.setattr(candidates, "RANKING_MAX_PAYLOAD_BYTES", size - 1)
    with pytest.raises(candidates.RankingCapacityExceeded) as refused:
        candidates.encode_ranking(data, projection)
    assert refused.value.dimension == "total bytes"


def test_row_count_refuses_before_materializing(monkeypatch):
    monkeypatch.setattr(candidates, "RANKING_MAX_ROWS", 1)
    with pytest.raises(candidates.RankingCapacityExceeded) as refused:
        candidates.encode_ranking(ranking(0) * 2, rank_prose.canonical("fr"))
    assert refused.value.dimension == "rows"


def test_capacity_refusal_waits_without_repeated_jobs_then_resumes():
    now = [datetime(2026, 11, 6, tzinfo=UTC)]
    attempts = []

    def calculate():
        attempts.append(1)
        raise JobInputsRejected("synthetic capacity")

    scheduler = Scheduler(clock=lambda: now[0])
    job = scheduler.add(Job("candidates", "classement", calculate, interval=timedelta(hours=1)), run_at_start=True)
    assert scheduler.tick() == 1
    assert job.last_status == "erreur" and job.last_ok_at is None
    assert job.blocked_inputs_revision is not None and job.due_at is None
    for _ in range(100):
        now[0] += timedelta(hours=1)
        scheduler.request("candidates", trigger="classement non admis")
        assert scheduler.tick() == 0
    assert len(attempts) == 1
    job.fn = lambda: "synthetic updated ranking"
    scheduler.request("candidates", trigger="marchés", inputs_changed=True)
    assert scheduler.tick() == 1
    assert job.last_status == "ok" and job.blocked_inputs_revision is None


def test_source_change_during_refused_job_is_not_lost():
    scheduler = Scheduler(clock=lambda: datetime(2026, 11, 6, tzinfo=UTC))

    def calculate():
        scheduler.request("candidates", trigger="marchés", inputs_changed=True)
        raise JobInputsRejected("synthetic old input")

    job = scheduler.add(Job("candidates", "classement", calculate), run_at_start=True)
    assert scheduler.run_job(job) == "erreur"
    assert job.blocked_inputs_revision is None and scheduler.next_due() is job


def test_banner_distinguishes_capacity_from_an_ongoing_retry():
    messages = frame_view.banners(
        {
            "jobs": [
                {
                    "name": "candidates",
                    "last_status": "erreur",
                    "last_summary": "JobInputsRejected: synthetic capacity",
                    "inputs_blocked": True,
                }
            ]
        }
    )
    assert len(messages) == 1
    assert "synthetic capacity" not in messages[0]["text"]
    assert "modification" in messages[0]["text"]


def test_engine_capacity_failure_preserves_previous_head_and_blocks_noop_probe(owner, monkeypatch):
    engine, _settings, _requests = owner
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    monkeypatch.setattr(candidates, "now_iso", lambda: NOW.isoformat())
    job = engine.scheduler.add(Job("candidates", "Synthetic", engine._job_candidates), run_at_start=True)
    assert engine.scheduler.tick() == 1 and job.last_status == "ok"
    previous = dict(repo.latest_candidate_run(engine._job_conn))
    previous_rows = list(repo.latest_candidates(engine._job_conn, previous["run_id"]))
    generate = candidates.generate_messages
    calls = []

    def too_large(*args, **kwargs):
        calls.append(True)
        # The native job stores its list projection. Exercise the unchanged
        # capacity refusal with required list prose, not discarded sheet data.
        return [candidates.Candidate(1, "Synthetic", reasons=["x" * (4 * 1024 * 1024)])]

    monkeypatch.setattr(candidates, "generate_messages", too_large)
    engine._request_safely("candidates", "marchés")
    assert engine.scheduler.tick() == 0 and job.due_at == NOW + engine_module.CANDIDATES_SPACING
    engine.scheduler.clock = lambda: NOW + engine_module.CANDIDATES_SPACING
    assert engine.scheduler.tick() == 1 and job.last_status == "erreur"
    assert job.blocked_inputs_revision is not None
    assert dict(repo.latest_candidate_run(engine._job_conn)) == previous
    assert list(repo.latest_candidates(engine._job_conn, previous["run_id"])) == previous_rows
    assert engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 20)["ranking_state"] == "dated"
    for _ in range(100):
        engine._request_safely("candidates", engine_module.CANDIDATE_REPROBE_TRIGGER)
        engine._request_safely("candidates", "interface")
        assert engine.scheduler.tick() == 0
    assert calls == [True]
    monkeypatch.setattr(candidates, "generate_messages", generate)
    engine._request_safely("candidates", "market selection")
    assert engine.scheduler.tick() == 1 and job.last_status == "ok"
    assert repo.latest_candidate_run(engine._job_conn)["run_id"] != previous["run_id"]
