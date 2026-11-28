"""An actual UI preference commit requests a safe, local ranking refresh."""

from dataclasses import replace
from datetime import timedelta
from threading import Event, Thread

import pytest

from emerit.app import engine as engine_module
from emerit.app import present
from emerit.app.jobs import Job
from emerit.storage import db, repo
from tests.test_collection_jobs_view import install_global, language
from tests.test_ship_roles_engine import NOW

pytest_plugins = ("tests.test_ship_roles_engine",)


@pytest.fixture(autouse=True)
def fixed_candidate_clock(monkeypatch):
    monkeypatch.setattr(engine_module.candidate_engine, "now_iso", lambda: NOW.isoformat())


def _scheduled(owner, monkeypatch, fn=None):
    engine, _, _ = owner
    engine.settings = replace(engine.settings, jobs_enabled=True)
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    job = engine.scheduler.add(Job("candidates", "Synthetic local ranking", fn or engine._job_candidates))
    return engine, job


def test_new_and_changed_preference_request_one_local_pass_but_same_value_does_not(owner, monkeypatch):
    engine, job = _scheduled(owner, monkeypatch)
    engine._job_candidates()
    assert engine.strategy()["ranking_state"] == "current"
    engine.set_ui_state("strategy_tab", "now")
    assert engine.flush_writes(10)
    assert engine.ui_state("strategy_tab") == "now"
    assert job.requested == "interface"
    assert engine.strategy()["ranking_state"] == "unavailable"
    assert engine.scheduler.run_job(job) == "ok"
    assert engine.strategy()["ranking_state"] == "current"
    epoch = engine.ranking_epoch()
    engine.set_ui_state("strategy_tab", "now")
    assert engine.flush_writes(10)
    assert job.requested is None
    assert engine.ranking_still_current(epoch)
    engine.set_ui_state("strategy_tab", "plan")
    assert engine.flush_writes(10)
    assert engine.ui_state("strategy_tab") == "plan"
    assert job.requested == "interface"


def test_page_size_choice_preserves_existing_recovery(owner, monkeypatch):
    engine, job = _scheduled(owner, monkeypatch)
    engine.set_ui_state(present.PAGE_SIZE_KEY, "150")
    assert engine.flush_writes(10)
    assert engine.ui_state(present.PAGE_SIZE_KEY) == "150"
    assert job.requested == "interface"


@pytest.mark.parametrize(("code", "expected"), [("fr", "demandée (interface)"), ("en", "requested (interface)")])
def test_captured_job_status_language_and_opaque_values(owner, monkeypatch, code, expected):
    install_global(monkeypatch, "en" if code == "fr" else "fr")
    engine, job = _scheduled(owner, monkeypatch)
    engine.set_ui_state("strategy_tab", "plan")
    assert engine.flush_writes(10)
    assert job.requested == "interface"
    job.last_summary = "OPAQUE_SUMMARY_é"
    snapshot = job.describe(NOW)
    assert present.job_row(snapshot, NOW, lang=language(code))[1] == expected
    assert present.job_row(snapshot, NOW, lang=language(code))[4] == "OPAQUE_SUMMARY_é"
    snapshot["requested"] = "OPAQUE_TRIGGER_é"
    assert (
        present.job_row(snapshot, NOW, lang=language(code))[1]
        == {
            "fr": "demandée (OPAQUE_TRIGGER_é)",
            "en": "requested (OPAQUE_TRIGGER_é)",
        }[code]
    )
    assert job.requested == "interface"


def test_burst_during_running_job_remains_one_pending_request(owner, monkeypatch):
    started, release = Event(), Event()
    engine, job = _scheduled(owner, monkeypatch)
    engine._job_role_context()
    original = job.fn

    def paused_job():
        started.set()
        assert release.wait(10)
        return original()

    job.fn = paused_job
    result = []
    thread = Thread(target=lambda: result.append(engine.scheduler.run_job(job)))
    thread.start()
    try:
        assert started.wait(5)
        assert job.running
        for value in ("now", "plan", "targets"):
            engine.set_ui_state("strategy_tab", value)
        assert engine.flush_writes(10)
        assert job.requested == "interface" and job.due_at is not None
        due = job.due_at
        engine.set_ui_state("strategy_tab", "targets")
        assert engine.flush_writes(10)
        assert job.requested == "interface" and job.due_at == due
    finally:
        release.set()
        thread.join(20)
    assert not thread.is_alive() and result == ["ok"]
    assert job.requested == "interface" and job.due_at is not None
    job.fn = original
    assert engine.scheduler.run_job(job) == "ok"
    assert job.requested is None
    assert engine.ui_state("strategy_tab") == "targets"
    assert engine.strategy()["ranking_state"] == "current"


def test_failed_write_and_stopped_engine_do_not_request_recovery(owner, monkeypatch):
    engine, job = _scheduled(owner, monkeypatch)
    original = repo.set_meta

    def fail_selected(conn, key, value):
        if key == "ui:strategy_tab":
            raise RuntimeError("synthetic preference write failure")
        return original(conn, key, value)

    monkeypatch.setattr(repo, "set_meta", fail_selected)
    engine.set_ui_state("strategy_tab", "now")
    assert engine.flush_writes(10)
    assert engine.ui_state("strategy_tab") is None
    assert job.requested is None
    monkeypatch.setattr(repo, "set_meta", original)
    engine.stop_event.set()
    engine.set_ui_state("strategy_tab", "plan")
    assert engine.flush_writes(10)
    assert engine.ui_state("strategy_tab") == "plan"
    assert job.requested is None


def test_disabled_automatic_jobs_leave_a_truthfully_dated_photo(owner):
    engine, _, _ = owner
    assert not engine.settings.jobs_enabled
    job = engine.scheduler.add(Job("candidates", "Synthetic local ranking", engine._job_candidates))
    engine._job_candidates()
    engine.set_ui_state("strategy_tab", "now")
    assert engine.flush_writes(10)
    assert job.requested is None
    assert engine.strategy()["ranking_state"] == "unavailable"


def test_individually_disabled_candidate_job_does_not_run(owner, monkeypatch):
    engine, job = _scheduled(owner, monkeypatch)
    job.enabled = False
    engine._job_candidates()
    engine.set_ui_state("strategy_tab", "now")
    assert engine.flush_writes(10)
    assert job.requested == "interface" and engine.scheduler.tick() == 0
    assert engine.strategy()["ranking_state"] == "unavailable"


def test_unknown_job_does_not_prevent_the_preference_commit(owner, monkeypatch):
    engine, _, _ = owner
    engine.settings = replace(engine.settings, jobs_enabled=True)
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    engine.set_ui_state("strategy_tab", "now")
    assert engine.flush_writes(10)
    assert engine.ui_state("strategy_tab") == "now" and not engine.scheduler.jobs


def test_real_business_commit_is_still_not_admitted(owner):
    engine, settings, _ = owner
    engine._job_candidates()
    assert engine.strategy()["ranking_state"] == "current"
    foreign = db.connect(settings.db_path)
    try:
        foreign.execute("BEGIN IMMEDIATE")
        repo.upsert_system(foreign, 987654321, "Invented witness system", 1, 2, 3, NOW.isoformat())
        foreign.execute("COMMIT")
    finally:
        foreign.close()
    assert engine.strategy()["ranking_state"] == "unavailable"


def test_settled_handle_requires_confirmed_changed_commit(owner, monkeypatch):
    engine, job = _scheduled(owner, monkeypatch)
    calls = []
    monkeypatch.setattr(engine, "_request_safely", lambda *args: calls.append(args))
    captured = {}

    def capture(_label, _write, _after=None, *, on_settled):
        captured["settled"] = on_settled
        return engine_module._WriteHandle()

    monkeypatch.setattr(engine, "_write", capture)
    engine.set_ui_state("strategy_tab", "plan")
    settle = captured["settled"]
    for committed, error, receipt in (
        (False, None, True),
        (False, RuntimeError("ambiguous"), True),
        (True, RuntimeError("failed"), True),
        (True, None, False),
        (True, None, None),
        (True, None, 1),
    ):
        handle = engine_module._WriteHandle()
        handle.committed, handle.error, handle.receipt = committed, error, receipt
        settle(handle)
    assert calls == [] and job.requested is None
    handle = engine_module._WriteHandle()
    handle.committed, handle.receipt = True, True
    settle(handle)
    assert len(calls) == 1 and calls[0][0] == "candidates"


def test_candidates_event_followed_by_identical_ui_persistence_does_not_loop(owner, monkeypatch):
    engine, job = _scheduled(owner, monkeypatch)
    engine._job_role_context()
    engine.set_ui_state("strategy_tab", "now")
    assert engine.flush_writes(10)
    assert job.requested is not None
    seen = []
    original_emit = engine._emit

    def emit(kind, payload):
        if kind == "candidates":
            seen.append(payload)
            engine.set_ui_state("strategy_tab", "now")
        return original_emit(kind, payload)

    monkeypatch.setattr(engine, "_emit", emit)
    assert engine.scheduler.run_job(job) == "ok"
    assert engine.flush_writes(10)
    assert len(seen) == 1 and job.requested is None
    assert engine.strategy()["ranking_state"] == "current"


def test_reference_change_and_preference_commit_share_one_pending_local_request(owner, monkeypatch):
    engine, job = _scheduled(owner, monkeypatch)
    engine._job_role_context()
    conn = engine._connection()
    conn.execute("BEGIN IMMEDIATE")
    try:
        repo.upsert_system(conn, 987654322, "Invented reference", 1, 2, 3, NOW.isoformat())
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    markets = engine.scheduler.add(Job("markets", "Synthetic network job", lambda: "", network=True))
    engine.set_reference_system("Invented reference")
    assert engine.flush_writes(10)
    assert engine.ui_state(engine_module.REFERENCE_UI_KEY) == "Invented reference"
    assert engine.reference_system == "Invented reference"
    assert job.requested is not None and job.due_at is not None
    assert markets.requested == "départ"  # Existing bounded network request, not dispatched.
    assert engine.scheduler.run_job(job) == "ok"
    assert job.requested is None
    assert engine.strategy()["ranking_state"] == "current"
    assert engine.reference_system == "Invented reference"


def test_scheduler_tick_runs_recovery_only_at_the_synthetic_deadline(owner, monkeypatch):
    engine, job = _scheduled(owner, monkeypatch)
    engine._job_role_context()
    now = [NOW]
    engine.scheduler.clock = lambda: now[0]
    assert engine.scheduler.run_job(job) == "ok"
    assert job.requested is None
    previous_runs = job.runs
    assert engine.strategy()["ranking_state"] == "current"
    engine.set_ui_state("strategy_tab", "plan")
    assert engine.flush_writes(10)
    assert job.due_at == NOW + timedelta(seconds=2)
    assert engine.scheduler.tick() == 0
    assert engine.strategy()["ranking_state"] == "unavailable"
    now[0] += timedelta(seconds=2)
    assert engine.scheduler.tick() == 1
    assert job.runs == previous_runs + 1 and job.requested is None
    assert engine.strategy()["ranking_state"] == "current"


def test_commit_during_candidate_capture_never_marks_old_snapshot_current(owner, monkeypatch):
    engine, job = _scheduled(owner, monkeypatch)
    engine._job_role_context()
    captured, release = Event(), Event()
    original = engine_module.candidate_engine.generate_messages

    def hold_after_capture(*args, **kwargs):
        result = original(*args, **kwargs)
        captured.set()
        assert release.wait(10)
        return result

    monkeypatch.setattr(engine_module.candidate_engine, "generate_messages", hold_after_capture)
    result = []
    thread = Thread(target=lambda: result.append(engine.scheduler.run_job(job)))
    thread.start()
    try:
        assert captured.wait(10)
        engine.set_ui_state("strategy_tab", "plan")
        assert engine.flush_writes(10)
        assert engine.ui_state("strategy_tab") == "plan"
        assert job.requested == "interface"
    finally:
        release.set()
        thread.join(20)
    assert not thread.is_alive() and result
    assert engine.strategy()["ranking_state"] == "unavailable"
    assert job.requested is not None and job.due_at is not None
    monkeypatch.setattr(engine_module.candidate_engine, "generate_messages", original)
    assert engine.scheduler.run_job(job) == "ok"
    assert engine.strategy()["ranking_state"] == "current" and job.requested is None


def test_rollback_after_update_does_not_persist_or_request(owner, monkeypatch):
    engine, job = _scheduled(owner, monkeypatch)
    original = repo.set_meta

    def write_then_fail(conn, key, value):
        original(conn, key, value)
        if key == "ui:strategy_tab":
            raise RuntimeError("synthetic failure after update before commit")

    monkeypatch.setattr(repo, "set_meta", write_then_fail)
    engine.set_ui_state("strategy_tab", "plan")
    assert engine.flush_writes(10)
    assert engine.ui_state("strategy_tab") is None
    assert job.requested is None


def test_exception_after_real_commit_does_not_retry_or_claim_current(owner, monkeypatch):
    engine, job = _scheduled(owner, monkeypatch)
    engine._job_role_context()
    assert engine.scheduler.run_job(job) == "ok"
    assert job.requested is None
    assert engine.strategy()["ranking_state"] == "current"
    original_connect = db.connect
    commits = []

    class AmbiguousConnection:
        def __init__(self, conn):
            self.conn = conn

        def execute(self, statement, *args):
            result = self.conn.execute(statement, *args)
            if statement == "COMMIT" and not commits:
                commits.append(True)
                raise RuntimeError("synthetic lost commit acknowledgement")
            return result

        def __getattr__(self, name):
            return getattr(self.conn, name)

    monkeypatch.setattr(db, "connect", lambda *args, **kwargs: AmbiguousConnection(original_connect(*args, **kwargs)))
    engine.set_ui_state("strategy_tab", "plan")
    assert engine.flush_writes(10)
    assert commits == [True] and engine.ui_state("strategy_tab") == "plan"
    assert job.requested is None
    assert engine.strategy()["ranking_state"] == "unavailable"


def test_missing_and_empty_values_are_distinct_and_survive_a_new_engine(owner, monkeypatch):
    engine, job = _scheduled(owner, monkeypatch)
    engine._job_role_context()
    assert engine.ui_state("strategy_tab") is None
    engine.set_ui_state("strategy_tab", "")
    assert engine.flush_writes(10)
    assert engine.ui_state("strategy_tab") == "" and job.requested is not None
    other = db.connect_readonly(engine.settings.db_path)
    try:
        row = other.execute("SELECT value FROM meta WHERE key = ?", ("ui:strategy_tab",)).fetchone()
        assert row is not None and row[0] == ""
    finally:
        other.close()
    reopened = engine_module.AppEngine(
        replace(engine.settings, jobs_enabled=False),
        enable_journal=False,
        enable_eddn=False,
        clock=lambda: NOW,
        background_writes=True,
    )
    try:
        assert reopened.ui_state("strategy_tab") == ""
    finally:
        reopened.stop()
    assert engine.scheduler.run_job(job) == "ok"
    engine.set_ui_state("strategy_tab", "")
    assert engine.flush_writes(10)
    assert job.requested is None
