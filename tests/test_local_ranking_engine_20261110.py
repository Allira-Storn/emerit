"""Synthetic native Engine witness for the isolated local coordinator."""

import json
import threading
from datetime import timedelta

import pytest

from emerit import candidates, trials
from emerit.app import local_ranking_engine, local_ranking_owner, local_ranking_store, views
from emerit.app.jobs import Job
from emerit.records import EventRow, MarketItem
from emerit.storage import db, repo
from tests.test_candidates import NOW, _ago, _res, _station, _system

pytest_plugins = ("tests.test_ship_roles_engine",)


def _observe(engine, coordinator, center, radius):
    receipt = coordinator.issue_scope_receipt(engine._local_scope_authority)
    return coordinator.observe(engine._local_scope_authority, receipt, center, radius)


def _ready(owner):
    engine, settings, _ = owner
    with engine._job_lock:
        writer = engine._connection()
        repo.upsert_system(writer, 9000, "Kamadhenu", 0.0, 0.0, 0.0, _ago(1))
        _system(writer, 1, "Synthetic 1", "Li Yong-Rui", "Exploited", x=1)
        _res(writer, 1, "res_high", "eddn", 1)
        _station(writer, 101, 1, "Synthetic Port", "L")
        engine._ensure_derived(writer)
    engine._job_role_context()
    coordinator = engine._local_ranking
    limits = local_ranking_store.Limits(100, 4_194_304, 8_388_608, 8_388_608, 0, 100, 419_430_400, 8_388_608)
    return engine, settings, coordinator, limits


def test_local_coordinator_uses_native_reader_and_does_not_publish_global(owner):
    engine, settings, coordinator, limits = _ready(owner)
    global_epoch = engine.ranking_epoch()
    try:
        request = coordinator.request(_observe(engine, coordinator, "Kamadhenu", 10))
        assert coordinator.compute(request, limits)
        with engine._job_lock:
            timeline = coordinator._origin.check_writer(engine._job_conn)
            assert repo.latest_candidate_run(engine._job_conn) is None
            assert engine.ranking_epoch() == global_epoch
        with coordinator._owner.acquire(request.generation, request.context, timeline) as lease:
            assert lease is not None and lease.source_state == "current"
            page = lease.value.page(views.CandidateFilter(hide_excluded=False), (("rank", False),), 10, now=NOW)
            assert page["run"]["mode"] == "local_partial"
            assert [row["system_address"] for row in page["rows"]] == [1]
        page = coordinator.page(request, views.CandidateFilter(hide_excluded=False), (("rank", False),), 10)
        assert page["local_source_state"] == "current"
        with engine._job_lock:
            assert repo.latest_candidate_run(engine._job_conn) is None
    finally:
        coordinator.shutdown()


def test_market_commit_during_page_makes_result_dated(owner, monkeypatch):
    engine, settings, coordinator, limits = _ready(owner)
    try:
        request = coordinator.request(_observe(engine, coordinator, "Kamadhenu", 10))
        assert coordinator.compute(request, limits)
        store = coordinator._admitted[2]
        original = store.page
        marker = repo.get_meta(engine._job_conn, trials.META_KEY)

        def change_market(*args, **kwargs):
            foreign = db.connect(settings.db_path)
            try:
                foreign.execute("BEGIN IMMEDIATE")
                repo.record_market_observations(
                    foreign, 101, _ago(0), None, "eddn", [MarketItem("bromellite", 40000, 0, 3000, 0)], None
                )
                foreign.execute("COMMIT")
            finally:
                foreign.close()
            return original(*args, **kwargs)

        monkeypatch.setattr(store, "page", change_market)
        page = coordinator.page(request, views.CandidateFilter(hide_excluded=False), (("rank", False),), 10)
        assert page["local_source_state"] == "dated"
        assert repo.get_meta(engine._job_conn, trials.META_KEY) == marker
        assert repo.latest_candidate_run(engine._job_conn) is None
    finally:
        coordinator.shutdown()


def test_scope_aba_during_compute_rejects_old_worker(owner, monkeypatch):
    engine, settings, coordinator, limits = _ready(owner)
    try:
        request = coordinator.request(_observe(engine, coordinator, "Kamadhenu", 10))
        original = candidates.generate_messages

        def change_scope(*args, **kwargs):
            result = original(*args, **kwargs)
            _observe(engine, coordinator, "Kamadhenu", 5)
            _observe(engine, coordinator, "Kamadhenu", 10)
            return result

        monkeypatch.setattr(candidates, "generate_messages", change_scope)
        with pytest.raises(local_ranking_engine.LocalRankingRefused, match="cancelled"):
            coordinator.compute(request, limits)
        assert repo.latest_candidate_run(engine._job_conn) is None
        assert not coordinator._owner.is_current(request.generation)
    finally:
        coordinator.shutdown()


def test_obsolete_worker_stops_at_next_pace_point(owner, monkeypatch):
    engine, settings, coordinator, limits = _ready(owner)
    try:
        scope = _observe(engine, coordinator, "Kamadhenu", 10)
        request = coordinator.request(scope)

        def change_scope_and_pace(*args, **kwargs):
            _observe(engine, coordinator, "Kamadhenu", 5)
            kwargs["pace"]()
            pytest.fail("obsolete worker was not stopped")

        monkeypatch.setattr(candidates, "generate_messages", change_scope_and_pace)
        with pytest.raises(local_ranking_engine.LocalRankingRefused, match="cancelled"):
            coordinator.compute(request, limits)
        assert repo.latest_candidate_run(engine._job_conn) is None
        assert not list(settings.data_dir.glob("emerit-local-ranking-*"))
    finally:
        coordinator.shutdown()


def test_delayed_dispatch_cannot_restore_an_old_scope(owner):
    engine, settings, coordinator, limits = _ready(owner)
    try:
        scope_a = _observe(engine, coordinator, "Kamadhenu", 10)
        scope_b = _observe(engine, coordinator, "Kamadhenu", 5)
        with pytest.raises(local_ranking_engine.LocalRankingRefused, match="stale"):
            coordinator.observe(engine._local_scope_authority, 1, "Kamadhenu", 10)
        with pytest.raises(local_ranking_engine.LocalRankingRefused, match="reservation"):
            coordinator.request(scope_a)
        assert coordinator._scope is scope_b
        request_b = coordinator.request(scope_b)
        assert coordinator.compute(request_b, limits)
        with pytest.raises(local_ranking_engine.LocalRankingRefused, match="authorized"):
            coordinator.observe(object(), 999, "Kamadhenu", 10)
        assert coordinator._scope is scope_b
    finally:
        coordinator.shutdown()


def test_issued_newer_ui_receipt_prevents_older_observation_even_before_new_observe(owner):
    engine, settings, coordinator, limits = _ready(owner)
    try:
        first = coordinator.issue_scope_receipt(engine._local_scope_authority)
        second = coordinator.issue_scope_receipt(engine._local_scope_authority)
        with pytest.raises(local_ranking_engine.LocalRankingRefused, match="stale"):
            coordinator.observe(engine._local_scope_authority, first, "Kamadhenu", 10)
        scope = coordinator.observe(engine._local_scope_authority, second, "Kamadhenu", 5)
        assert coordinator._scope is scope
    finally:
        coordinator.shutdown()


def test_issuing_new_scope_receipt_immediately_revokes_old_pending_work(owner):
    engine, settings, coordinator, limits = _ready(owner)
    try:
        old_scope = _observe(engine, coordinator, "Kamadhenu", 10)
        old_request = coordinator.request(old_scope)
        coordinator.issue_scope_receipt(engine._local_scope_authority)
        assert not coordinator._owner.is_current(old_scope.generation)
        assert coordinator.abandon(old_request)
    finally:
        coordinator.shutdown()


def test_scope_observation_never_waits_for_writer_or_live_locks(owner):
    engine, settings, coordinator, limits = _ready(owner)
    done, outcomes = threading.Event(), []
    receipt = coordinator.issue_scope_receipt(engine._local_scope_authority)

    def observe():
        try:
            outcomes.append(coordinator.observe(engine._local_scope_authority, receipt, "Kamadhenu", 10))
        except Exception as exc:
            outcomes.append(exc)
        finally:
            done.set()

    engine._job_lock.acquire()
    engine.live._lock.acquire()
    thread = threading.Thread(target=observe)
    thread.start()
    try:
        assert done.wait(2), "scope observation waited for writer or live lock"
    finally:
        engine.live._lock.release()
        engine._job_lock.release()
        thread.join(5)
        coordinator.shutdown()
    assert not thread.is_alive() and len(outcomes) == 1
    assert isinstance(outcomes[0], local_ranking_engine.ObservedScope)


def test_scope_b_supersedes_worker_a_between_context_read_and_reservation(owner, monkeypatch):
    engine, settings, coordinator, limits = _ready(owner)
    scope_a = _observe(engine, coordinator, "Kamadhenu", 10)
    original = coordinator._key_locked
    entered, release = threading.Event(), threading.Event()
    outcomes = []

    def blocked_key(*args, **kwargs):
        key = original(*args, **kwargs)
        if not entered.is_set():
            entered.set()
            assert release.wait(5)
        return key

    def worker():
        try:
            outcomes.append(coordinator.request(scope_a))
        except Exception as exc:
            outcomes.append(exc)

    monkeypatch.setattr(coordinator, "_key_locked", blocked_key)
    thread = threading.Thread(target=worker)
    thread.start()
    try:
        assert entered.wait(5)
        scope_b = _observe(engine, coordinator, "Kamadhenu", 5)
    finally:
        release.set()
        thread.join(5)
    try:
        assert not thread.is_alive() and len(outcomes) == 1
        assert isinstance(outcomes[0], local_ranking_engine.LocalRankingRefused)
        assert coordinator._reserved is None
        request_b = coordinator.request(scope_b)
        assert coordinator.compute(request_b, limits)
    finally:
        coordinator.shutdown()


def test_invalid_new_scope_revokes_old_before_refusal(owner):
    engine, settings, coordinator, limits = _ready(owner)
    try:
        old_scope = _observe(engine, coordinator, "Kamadhenu", 10)
        receipt = coordinator.issue_scope_receipt(engine._local_scope_authority)
        with pytest.raises(local_ranking_engine.LocalRankingRefused, match="unavailable"):
            coordinator.observe(engine._local_scope_authority, receipt, "", 10)
        with pytest.raises(local_ranking_engine.LocalRankingRefused, match="reservation"):
            coordinator.request(old_scope)
    finally:
        coordinator.shutdown()


def test_abandoned_dispatch_releases_exact_reservation_without_reviving_old_scope(owner):
    engine, settings, coordinator, limits = _ready(owner)
    try:
        scope_a = _observe(engine, coordinator, "Kamadhenu", 10)
        old_request = coordinator.request(scope_a)
        scope_b = _observe(engine, coordinator, "Kamadhenu", 5)
        assert coordinator.abandon(old_request)
        assert not coordinator.abandon(old_request)
        new_request = coordinator.request(scope_b)
        with pytest.raises(local_ranking_engine.LocalRankingRefused, match="not reserved"):
            coordinator.compute(old_request, limits)
        assert coordinator.compute(new_request, limits)
    finally:
        coordinator.shutdown()


def test_configuration_aba_cancels_at_pace_without_waiting_for_final_admission(owner, monkeypatch):
    engine, settings, coordinator, limits = _ready(owner)
    try:
        scope = _observe(engine, coordinator, "Kamadhenu", 10)
        request = coordinator.request(scope)

        def change_configuration_and_pace(*args, **kwargs):
            original = engine.settings.reference_system
            engine._replace_configuration_settings(reference_system="Synthetic transient")
            engine._replace_configuration_settings(reference_system=original)
            kwargs["pace"]()
            pytest.fail("obsolete worker was not stopped")

        monkeypatch.setattr(candidates, "generate_messages", change_configuration_and_pace)
        with pytest.raises(local_ranking_engine.LocalRankingRefused, match="cancelled"):
            coordinator.compute(request, limits)
        assert repo.latest_candidate_run(engine._job_conn) is None
    finally:
        coordinator.shutdown()


def test_live_departure_aba_in_one_batch_revokes_scope_without_ui(owner):
    engine, settings, coordinator, limits = _ready(owner)
    engine.scheduler.add(Job("derive", "Synthetic", lambda: ""))

    def jump(address, name, seconds):
        at = (NOW - timedelta(seconds=seconds)).isoformat()
        return EventRow(
            address, address * 10, at, "FSDJump", address, name, None, None, json.dumps({"StarSystem": name})
        )

    try:
        engine._on_rows([jump(9000, "Kamadhenu", 4)])
        scope_a = _observe(engine, coordinator, "Kamadhenu", 10)
        before = engine.live.departure_revision()
        engine._on_rows([jump(9000, "Kamadhenu", 3)])
        assert engine.live.departure_revision() == before
        assert coordinator._scope is scope_a
        engine._on_rows([jump(9001, "Synthetic B", 2), jump(9000, "Kamadhenu", 1)])
        assert engine.reference_system == "Kamadhenu"
        assert engine.live.departure_revision() == before + 2
        # The live thread never waits for the Engine writer lock; the monotonic
        # departure revision makes the old scope fail the next admission.
        assert coordinator._scope is scope_a
        with pytest.raises(local_ranking_engine.LocalRankingRefused, match="reservation"):
            coordinator.request(scope_a)
    finally:
        coordinator.shutdown()


def test_live_departure_does_not_wait_for_engine_writer_lock(owner):
    engine, settings, coordinator, limits = _ready(owner)
    engine.scheduler.add(Job("derive", "Synthetic", lambda: ""))
    done, failures = threading.Event(), []
    event = EventRow(
        9,
        90,
        (NOW - timedelta(seconds=1)).isoformat(),
        "FSDJump",
        9001,
        "Synthetic B",
        None,
        None,
        json.dumps({"StarSystem": "Synthetic B"}),
    )

    def receive():
        try:
            engine._on_rows([event])
        except Exception as exc:
            failures.append(exc)
        finally:
            done.set()

    engine._job_lock.acquire()
    thread = threading.Thread(target=receive)
    thread.start()
    try:
        assert done.wait(2), "live feed waited for the Engine writer lock"
    finally:
        engine._job_lock.release()
        thread.join(5)
        coordinator.shutdown()
    assert not failures and not thread.is_alive()


def test_live_movement_does_not_revoke_an_explicit_departure(owner):
    engine, settings, coordinator, limits = _ready(owner)
    engine.scheduler.add(Job("derive", "Synthetic", lambda: ""))
    engine._reference_override = "Kamadhenu"
    try:
        scope = _observe(engine, coordinator, "Kamadhenu", 10)
        event = EventRow(
            9,
            90,
            (NOW - timedelta(seconds=1)).isoformat(),
            "FSDJump",
            9001,
            "Synthetic B",
            None,
            None,
            json.dumps({"StarSystem": "Synthetic B"}),
        )
        engine._on_rows([event])
        assert engine.reference_system == "Kamadhenu"
        assert coordinator._scope is scope
        request = coordinator.request(scope)
        assert coordinator.compute(request, limits)
    finally:
        coordinator.shutdown()


def test_scope_change_during_private_read_refuses_old_page(owner, monkeypatch):
    engine, settings, coordinator, limits = _ready(owner)
    try:
        request = coordinator.request(_observe(engine, coordinator, "Kamadhenu", 10))
        assert coordinator.compute(request, limits)
        store = coordinator._admitted[2]
        original = store.page

        def change_scope(*args, **kwargs):
            _observe(engine, coordinator, "Kamadhenu", 5)
            return original(*args, **kwargs)

        monkeypatch.setattr(store, "page", change_scope)
        with pytest.raises(local_ranking_engine.LocalRankingRefused, match="changed"):
            coordinator.page(request, views.CandidateFilter(), (("rank", False),), 10)
        assert repo.latest_candidate_run(engine._job_conn) is None
    finally:
        coordinator.shutdown()


def test_new_result_in_same_scope_retires_old_request_identity(owner):
    engine, settings, coordinator, limits = _ready(owner)
    try:
        scope = _observe(engine, coordinator, "Kamadhenu", 10)
        first = coordinator.request(scope)
        assert coordinator.compute(first, limits)
        assert coordinator.is_request_current(first)
        second = coordinator.request(scope)
        assert coordinator.compute(second, limits)
        assert not coordinator.is_request_current(first)
        assert coordinator.is_request_current(second)
        with pytest.raises(local_ranking_engine.LocalRankingRefused, match="no longer"):
            coordinator.page(first, views.CandidateFilter(), (("rank", False),), 10)
    finally:
        coordinator.shutdown()


def test_read_identity_and_same_scope_publication_are_atomic(owner, monkeypatch):
    engine, settings, coordinator, limits = _ready(owner)
    scope = _observe(engine, coordinator, "Kamadhenu", 10)
    first = coordinator.request(scope)
    assert coordinator.compute(first, limits)
    second = coordinator.request(scope)
    read_entered, release_read, built, worker_done = (threading.Event() for _ in range(4))
    reader_result, worker_result = [], []
    original_current = coordinator._owner.is_current
    original_build = local_ranking_store.build

    def hold_ui_check(generation):
        if threading.current_thread().name == "synthetic-local-ui-check":
            read_entered.set()
            assert release_read.wait(5)
        return original_current(generation)

    def report_build(*args, **kwargs):
        result = original_build(*args, **kwargs)
        built.set()
        return result

    def read_identity():
        try:
            reader_result.append(coordinator.is_request_current(first))
        except Exception as exc:
            reader_result.append(exc)

    def publish_new():
        try:
            worker_result.append(coordinator.compute(second, limits))
        except Exception as exc:
            worker_result.append(exc)
        finally:
            worker_done.set()

    monkeypatch.setattr(coordinator._owner, "is_current", hold_ui_check)
    monkeypatch.setattr(local_ranking_store, "build", report_build)
    reader = threading.Thread(target=read_identity, name="synthetic-local-ui-check")
    worker = threading.Thread(target=publish_new, name="synthetic-local-worker")
    reader.start()
    try:
        assert read_entered.wait(5)
        worker.start()
        assert built.wait(5)
        assert not worker_done.wait(0.1), "publication crossed an active identity check"
    finally:
        release_read.set()
        reader.join(5)
        worker.join(5)
    try:
        assert not reader.is_alive() and not worker.is_alive()
        assert reader_result == [True] and worker_result == [True]
        assert not coordinator.is_request_current(first)
        assert coordinator.is_request_current(second)
    finally:
        coordinator.shutdown()


def test_market_commit_during_compute_publishes_only_a_dated_local_result(owner, monkeypatch):
    engine, settings, coordinator, limits = _ready(owner)
    try:
        request = coordinator.request(_observe(engine, coordinator, "Kamadhenu", 10))
        original = candidates.generate_messages

        def change_market(*args, **kwargs):
            result = original(*args, **kwargs)
            foreign = db.connect(settings.db_path)
            try:
                foreign.execute("BEGIN IMMEDIATE")
                repo.record_market_observations(
                    foreign, 101, _ago(0), None, "eddn", [MarketItem("bromellite", 40000, 0, 3000, 0)], None
                )
                foreign.execute("COMMIT")
            finally:
                foreign.close()
            return result

        monkeypatch.setattr(candidates, "generate_messages", change_market)
        assert coordinator.compute(request, limits)
        page = coordinator.page(request, views.CandidateFilter(hide_excluded=False), (("rank", False),), 10)
        assert page["local_source_state"] == "dated"
        assert repo.latest_candidate_run(engine._job_conn) is None
    finally:
        coordinator.shutdown()


def test_derivation_during_compute_keeps_coherent_result_dated(owner, monkeypatch):
    engine, settings, coordinator, limits = _ready(owner)
    try:
        request = coordinator.request(_observe(engine, coordinator, "Kamadhenu", 10))
        original = candidates.generate_messages

        def derive_after_snapshot(*args, **kwargs):
            result = original(*args, **kwargs)
            foreign = db.connect(settings.db_path)
            try:
                foreign.execute("BEGIN IMMEDIATE")
                repo.record_market_observations(
                    foreign, 101, _ago(0), None, "eddn", [MarketItem("bromellite", 41000, 0, 3000, 0)], None
                )
                foreign.execute("COMMIT")
            finally:
                foreign.close()
            previous_epoch = engine.ranking_epoch()
            with engine._cache_committed_lock:
                engine._cache_committed_known = True
            engine._job_derive()
            assert engine.ranking_epoch() != previous_epoch
            return result

        monkeypatch.setattr(candidates, "generate_messages", derive_after_snapshot)
        assert coordinator.compute(request, limits)
        page = coordinator.page(request, views.CandidateFilter(hide_excluded=False), (("rank", False),), 10)
        assert page["local_source_state"] == "dated"
        assert repo.latest_candidate_run(engine._job_conn) is None
    finally:
        coordinator.shutdown()


def test_activity_aba_revokes_local_work_even_when_values_return(owner, monkeypatch):
    engine, _settings, coordinator, limits = _ready(owner)
    try:
        request = coordinator.request(_observe(engine, coordinator, "Kamadhenu", 10))

        def change_activities(*args, **kwargs):
            before = engine.activities
            one = frozenset({next(iter(before))})
            if one == before:
                one = frozenset(candidates.SCOREABLE_ACTIVITIES)
            assert one != before
            engine.set_activities(one)
            engine.set_activities(before)
            kwargs["pace"]()
            pytest.fail("old work survived an activity A/B/A transition")

        monkeypatch.setattr(candidates, "generate_messages", change_activities)
        with pytest.raises(local_ranking_engine.LocalRankingRefused, match="cancelled"):
            coordinator.compute(request, limits)
    finally:
        coordinator.shutdown()


def test_unready_derived_source_is_refused_without_global_write(owner):
    engine, settings, coordinator, limits = _ready(owner)
    try:
        with engine._job_lock:
            engine._job_conn.execute("BEGIN IMMEDIATE")
            repo.set_meta(engine._job_conn, trials.META_KEY, "synthetic invalid marker")
            engine._job_conn.execute("COMMIT")
        request = coordinator.request(_observe(engine, coordinator, "Kamadhenu", 10))
        with pytest.raises(local_ranking_engine.LocalRankingRefused, match="not ready"):
            coordinator.compute(request, limits)
        assert repo.latest_candidate_run(engine._job_conn) is None
        assert not list(settings.data_dir.glob("emerit-local-ranking-*"))
    finally:
        coordinator.shutdown()


def test_failed_build_cleanup_keeps_engine_slot_until_retry(owner, monkeypatch):
    engine, settings, _unused, limits = _ready(owner)
    coordinator = local_ranking_engine.Coordinator(engine, max_slots=1, scope_authority=engine._local_scope_authority)

    class FlakyHandle:
        def __init__(self):
            self.failures = 2
            self.closed = False

        def close(self):
            if self.failures:
                self.failures -= 1
                raise OSError("synthetic cleanup failure")
            self.closed = True

    handle = FlakyHandle()

    def failed_build(*args, **kwargs):
        raise local_ranking_store.LocalCleanupPending(handle)

    monkeypatch.setattr(local_ranking_store, "build", failed_build)
    try:
        scope = _observe(engine, coordinator, "Kamadhenu", 10)
        request = coordinator.request(scope)
        with pytest.raises(local_ranking_store.LocalCleanupPending):
            coordinator.compute(request, limits)
        assert not handle.closed
        with pytest.raises(local_ranking_owner.LocalOwnerRefused, match="budget"):
            coordinator.request(scope)
        assert coordinator._owner.cleanup() == 0 and handle.closed
        next_request = coordinator.request(scope)
        assert next_request.ticket is coordinator._reserved
    finally:
        coordinator.shutdown()


def test_shutdown_during_compute_revokes_worker_and_cleans_local_files(owner, monkeypatch):
    engine, settings, coordinator, limits = _ready(owner)
    request = coordinator.request(_observe(engine, coordinator, "Kamadhenu", 10))
    original = candidates.generate_messages
    entered, release = threading.Event(), threading.Event()
    failures = []

    def wait_in_worker(*args, **kwargs):
        result = original(*args, **kwargs)
        entered.set()
        assert release.wait(5)
        return result

    def worker():
        try:
            coordinator.compute(request, limits)
        except Exception as exc:
            failures.append(exc)

    monkeypatch.setattr(candidates, "generate_messages", wait_in_worker)
    thread = threading.Thread(target=worker)
    thread.start()
    try:
        assert entered.wait(5)
        assert coordinator.shutdown() == 1
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    assert failures
    assert not list(settings.data_dir.glob("emerit-local-ranking-*"))
    assert repo.latest_candidate_run(engine._job_conn) is None


def test_only_one_local_compute_can_reserve_temporary_space(owner, monkeypatch):
    engine, settings, coordinator, limits = _ready(owner)
    scope = _observe(engine, coordinator, "Kamadhenu", 10)
    request = coordinator.request(scope)
    original = candidates.generate_messages
    entered, release = threading.Event(), threading.Event()
    outcomes = []

    def wait_in_worker(*args, **kwargs):
        result = original(*args, **kwargs)
        entered.set()
        assert release.wait(5)
        return result

    def worker():
        try:
            outcomes.append(coordinator.compute(request, limits))
        except Exception as exc:
            outcomes.append(exc)

    monkeypatch.setattr(candidates, "generate_messages", wait_in_worker)
    thread = threading.Thread(target=worker)
    thread.start()
    try:
        assert entered.wait(5)
        with pytest.raises(local_ranking_engine.LocalRankingRefused, match="already pending"):
            coordinator.request(scope)
    finally:
        release.set()
        thread.join(5)
        coordinator.shutdown()
    assert not thread.is_alive() and outcomes == [True]
    assert not list(settings.data_dir.glob("emerit-local-ranking-*"))


def test_display_choice_while_reading_local_page_preserves_the_same_ranking(owner, monkeypatch):
    engine, _, coordinator, limits = _ready(owner)
    request = coordinator.request(_observe(engine, coordinator, "Kamadhenu", 10))
    context = engine._ranking_context
    sorted_during_publication = []

    def change_sort_at_publication(conn, *args):
        if conn is engine._job_conn:
            engine.set_ui_state("candidates_sort", "score")
            assert engine.flush_writes(5)
            sorted_during_publication.append(True)
        return context(conn, *args)

    monkeypatch.setattr(engine, "_ranking_context", change_sort_at_publication)
    assert coordinator.compute(request, limits) and sorted_during_publication
    original = coordinator._admitted[2].page

    def change_columns(*args, **kwargs):
        engine.set_ui_state("candidates_columns", "rank,score")
        assert engine.flush_writes(5)
        return original(*args, **kwargs)

    monkeypatch.setattr(coordinator._admitted[2], "page", change_columns)
    page = coordinator.page(request, views.CandidateFilter(hide_excluded=False), (("rank", False),), 10)
    assert page["local_source_state"] == "current" and [row["system_address"] for row in page["rows"]] == [1]
    assert coordinator.requalify(request) == "current"
