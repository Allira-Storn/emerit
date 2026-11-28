"""Additional synthetic role-retry scope witnesses, prepared without execution."""

from threading import Barrier, Thread, current_thread

import pytest

from emerit import ship_role_reader
from tests.test_ship_roles_engine import owner as owner


def test_scope_restored_after_ranking_success_and_failure(owner, monkeypatch):
    engine, _settings, _requests = owner
    previous = object()
    engine._role_read_scope.ranking = previous
    seen = []

    def succeed(_scope):
        seen.append(engine._role_read_scope.ranking)
        return "synthetic success"

    monkeypatch.setattr(engine, "_job_candidates_spooled", succeed)
    assert engine._job_candidates() == "synthetic success"
    assert seen[0] is not previous and engine._role_read_scope.ranking is previous

    def fail(_scope):
        seen.append(engine._role_read_scope.ranking)
        raise ValueError("synthetic failure")

    monkeypatch.setattr(engine, "_job_candidates_spooled", fail)
    with pytest.raises(ValueError, match="synthetic failure"):
        engine._job_candidates()
    assert seen[1] is not previous and seen[1] is not seen[0]
    assert engine._role_read_scope.ranking is previous


def test_nested_ranking_restores_the_outer_scope(owner, monkeypatch):
    engine, _settings, _requests = owner
    previous = object()
    engine._role_read_scope.ranking = previous
    stack = []

    def nested(_scope):
        active = engine._role_read_scope.ranking
        stack.append(active)
        if len(stack) == 1:
            assert engine._job_candidates() == "inner"
            assert engine._role_read_scope.ranking is active
            return "outer"
        return "inner"

    monkeypatch.setattr(engine, "_job_candidates_spooled", nested)
    assert engine._job_candidates() == "outer"
    assert len(stack) == 2 and stack[0] is not stack[1]
    assert engine._role_read_scope.ranking is previous


def test_two_ranking_threads_keep_failed_read_contexts_separate(owner, monkeypatch):
    engine, _settings, _requests = owner
    barrier = Barrier(2)
    observed = []
    errors = []
    scopes = []
    after = []

    def context():
        return (current_thread().name,)

    def failed_read(_connection, _read):
        barrier.wait(timeout=5)
        raise ship_role_reader.RoleReadFailure("role_source_changed")

    def calculate(_scope):
        scopes.append(engine._role_read_scope.ranking)
        return engine._read_role_inputs(object())

    def arm(_error, expected=None):
        observed.append((current_thread().name, expected))

    def worker():
        try:
            with pytest.raises(ship_role_reader.RoleReadFailure, match="role_source_changed"):
                engine._job_candidates()
            after.append(getattr(engine._role_read_scope, "ranking", None))
        except BaseException as exc:
            errors.append(exc)

    monkeypatch.setattr(engine, "_role_retry_context", context)
    monkeypatch.setattr(type(engine), "_coherent_role_read", staticmethod(failed_read))
    monkeypatch.setattr(engine, "_job_candidates_spooled", calculate)
    monkeypatch.setattr(engine, "_arm_role_retry", arm)
    threads = [Thread(target=worker, name=f"synthetic-{i}", daemon=True) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(6)
    assert not errors and all(not thread.is_alive() for thread in threads)
    assert len(scopes) == 2 and scopes[0] is not scopes[1]
    assert sorted(observed) == [(f"synthetic-{i}", (f"synthetic-{i}",)) for i in range(2)]
    assert after == [None, None]


def test_aba_input_during_read_cannot_admit_stale_receipt(owner, monkeypatch):
    from emerit.app import engine as engine_module
    from emerit.app.jobs import Job, Scheduler
    from emerit.storage import db, repo
    from tests.test_fleet_context_snapshot_20261112 import _seed
    from tests.test_ship_roles_engine import NOW

    engine, settings, _requests = owner
    _seed(engine, settings)
    original = engine._read_role_inputs
    previous = engine.role_snapshot()
    scheduler = Scheduler(clock=lambda: NOW)
    role_job = scheduler.add(Job("role_context", "synthetic roles", engine._job_role_context))
    engine.scheduler = scheduler
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    engine._role_inputs_changed("initial synthetic change")
    read_count = []

    def changed_then_restored(connection):
        result = original(connection)
        read_count.append(True)
        if len(read_count) == 1:
            writer = db.connect(settings.db_path)
            try:
                previous_value = repo.get_meta(writer, "ui:mining_capacity")
                writer.execute("BEGIN IMMEDIATE")
                repo.set_meta(writer, "ui:mining_capacity", "55")
                writer.execute("COMMIT")
                engine._role_inputs_changed("synthetic B")
                writer.execute("BEGIN IMMEDIATE")
                if previous_value is None:
                    writer.execute("DELETE FROM meta WHERE key = ?", ("ui:mining_capacity",))
                else:
                    repo.set_meta(writer, "ui:mining_capacity", previous_value)
                writer.execute("COMMIT")
                engine._role_inputs_changed("synthetic A again")
                assert repo.get_meta(writer, "ui:mining_capacity") == previous_value
            finally:
                writer.close()
        return result

    monkeypatch.setattr(engine, "_read_role_inputs", changed_then_restored)
    scheduler.run_job(role_job)
    assert len(read_count) == 1 and engine.role_snapshot() is None
    assert engine._role_snapshot is previous
    assert role_job.requested is not None and role_job.due_at is not None
    scheduler.run_job(role_job)
    assert len(read_count) == 2 and engine.role_snapshot() is not None
    assert engine.role_snapshot().fingerprint == previous.fingerprint


def test_invalidated_roles_do_not_publish_a_stale_ranking(owner, monkeypatch):
    from emerit.app import engine as engine_module
    from emerit.storage import repo
    from tests.test_fleet_context_snapshot_20261112 import _seed
    from tests.test_ship_roles_engine import NOW

    engine, settings, _requests = owner
    _seed(engine, settings)
    monkeypatch.setattr(engine_module.candidate_engine, "now_iso", lambda: NOW.isoformat())
    engine._job_candidates()
    with engine._job_lock:
        previous = repo.latest_candidate_run(engine._connection())

    def reject_stale(*_args):
        engine._role_inputs_changed("synthetic changed role")
        raise engine_module.RoleContextChanged("synthetic stale role")

    monkeypatch.setattr(engine, "_admit_worker_roles", reject_stale)
    with pytest.raises(engine_module.RoleContextChanged, match="synthetic stale role"):
        engine._job_candidates()
    with engine._job_lock:
        assert repo.latest_candidate_run(engine._connection()) == previous
    assert engine.role_snapshot() is None


def test_physical_database_replacement_during_role_read_is_not_admitted(owner, monkeypatch):
    import os
    from dataclasses import replace

    from emerit.app import engine as engine_module
    from emerit.app.jobs import Job, Scheduler
    from emerit.collector import prepare_database
    from tests.test_fleet_context_snapshot_20261112 import _seed
    from tests.test_ship_roles_engine import NOW

    engine, settings, _requests = owner
    _seed(engine, settings)
    previous = engine.role_snapshot()
    replacement_settings = replace(settings, data_dir=settings.data_dir.parent / "replacement_database")
    prepare_database(replacement_settings)
    assert replacement_settings.db_path.is_file()
    writer_thread = engine._writes._thread
    engine._writes.stop(5)
    assert writer_thread is None or not writer_thread.is_alive()
    assert engine._job_conn is None
    for database in (settings.db_path, replacement_settings.db_path):
        for suffix in ("-wal", "-shm"):
            assert not database.with_name(database.name + suffix).exists()
    original_read = engine._read
    swaps = []

    class ReplaceOnClose:
        def __init__(self, connection):
            self.connection = connection

        def __getattr__(self, name):
            return getattr(self.connection, name)

        def close(self):
            self.connection.close()
            if not swaps:
                os.replace(replacement_settings.db_path, settings.db_path)
                swaps.append(True)

    def read_and_replace():
        return ReplaceOnClose(original_read())

    scheduler = Scheduler(clock=lambda: NOW)
    role_job = scheduler.add(Job("role_context", "synthetic roles", engine._job_role_context))
    engine.scheduler = scheduler
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    monkeypatch.setattr(engine, "_read", read_and_replace)
    engine._role_inputs_changed("synthetic source change")
    scheduler.run_job(role_job)
    assert swaps == [True]
    assert engine.role_snapshot() is None and engine._role_snapshot is None
    assert previous is not None and role_job.requested is not None and role_job.due_at is not None
    scheduler.run_job(role_job)
    assert engine.role_snapshot() is not None and engine.role_snapshot() is not previous


def test_ranking_waits_for_a_role_read_that_became_stale(owner, monkeypatch):
    from emerit import mineral_search
    from emerit.app import engine as engine_module
    from emerit.app.jobs import Job, Scheduler
    from tests.test_fleet_context_snapshot_20261112 import _seed
    from tests.test_ship_roles_engine import NOW

    engine, settings, _requests = owner
    _seed(engine, settings)
    previous = engine.role_snapshot()
    original = engine._read_role_inputs
    scheduler = Scheduler(clock=lambda: NOW)
    role_job = scheduler.add(Job("role_context", "synthetic roles", engine._job_role_context))
    ranking = scheduler.add(Job("candidates", "synthetic ranking", engine._job_candidates))
    engine.scheduler = scheduler
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    engine._role_inputs_changed("initial synthetic input")
    reads = []

    def stale_once(connection):
        result = original(connection)
        reads.append(True)
        if len(reads) == 1:
            engine._role_inputs_changed("changed during synthetic read")
        return result

    monkeypatch.setattr(engine, "_read_role_inputs", stale_once)
    monkeypatch.setattr(engine, "_job_candidates_spooled", lambda _scope: engine._roles_for_worker())
    with pytest.raises(mineral_search.SearchFailure, match="roles_pending"):
        engine._job_candidates()
    assert engine.role_snapshot() is None and engine._role_snapshot is previous
    assert role_job.requested is not None and engine._role_retry_waiting_ranking is True
    assert ranking.requested is None
    scheduler.run_job(role_job)
    assert engine.role_snapshot() is not None and engine.role_snapshot().fingerprint == previous.fingerprint
    assert ranking.requested is not None
    ranking.fn = lambda: "synthetic ranking completed"
    assert scheduler.run_job(ranking) == "ok"
    assert ranking.requested is None and ranking.due_at is None
    assert scheduler.run_job(role_job) == "ok"
    assert ranking.requested is None and ranking.due_at is None
