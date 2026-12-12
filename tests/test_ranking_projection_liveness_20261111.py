# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Native global ranking survives unrelated live rows without relaxing its input guards."""

import json
from datetime import timedelta

import pytest

from emerit import market_selection, ranking_admission
from emerit.app import engine as engine_module
from emerit.app import frame_view, present
from emerit.app.jobs import Job
from emerit.records import EventRow
from emerit.storage import db, repo
from tests.test_candidates import _market, _res, _ring, _site, _station, _system
from tests.test_ship_roles_engine import NOW

pytest_plugins = ("tests.test_ship_roles_engine",)


@pytest.fixture(autouse=True)
def frozen_candidate_clock(monkeypatch):
    # The owner fixture separately freezes collector/Engine/live before construction.
    monkeypatch.setattr(engine_module.candidate_engine, "now_iso", lambda: NOW.isoformat())


def _event(name, *, address=None, system=None):
    payload = {"timestamp": NOW.isoformat(), "event": name}
    if system is not None:
        payload.update(StarSystem=system, SystemAddress=address)
    return EventRow(1, 0, NOW.isoformat(), name, address, system, None, None, json.dumps(payload))


def _prepare(owner):
    engine, settings, _requests = owner
    # The isolated owner does not start its scheduler. Register the native
    # derive recipient so real live ingress may request it without running it.
    engine.scheduler.add(Job("derive", "Synthetic derivation", engine._job_derive))
    connection = db.connect(settings.db_path)
    try:
        _system(connection, 970, "Synthetic Lambda", "Edmund Mahon", "Fortified")
        _system(connection, 971, "Synthetic Alternate", None, None, x=12)
        _res(connection, 970, "res_hazardous", "eddn", 3)
        _ring(
            connection,
            970,
            "Synthetic Lambda",
            30,
            "Synthetic Lambda 4",
            [("Synthetic Lambda 4 B Ring", "eRingClass_Rocky")],
        )
        _site(connection, 970, "Synthetic Lambda", "4 B Ring", "Hazardous")
        _station(connection, 9701, 970, "Synthetic Lambda Enterprise", "L")
        _market(connection, 9701, "gallite", 50000, 900000, 2)
    finally:
        connection.close()
    engine._on_rows([_event("FSDJump", address=970, system="Synthetic Lambda")])
    engine._job_candidates()
    assert engine._ranking_publication.proof.count > 0
    return engine, settings


def _stored_head(engine):
    run = repo.latest_candidate_run(engine._job_conn)
    return tuple(run), tuple(tuple(row) for row in repo.latest_candidates(engine._job_conn, run["run_id"]))


def _after_native_generation(monkeypatch, injection):
    original = engine_module.candidate_engine.generate_messages
    calls = []

    def generate(reader, *args, **kwargs):
        result = original(reader, *args, **kwargs)
        assert reader.in_transaction
        calls.append(True)
        assert len(calls) == 1
        injection(reader)
        return result

    monkeypatch.setattr(engine_module.candidate_engine, "generate_messages", generate)
    return calls


def _foreign_metadata(settings, key, value):
    other = db.connect(settings.db_path)
    try:
        other.execute("BEGIN IMMEDIATE")
        repo.set_meta(other, key, value)
        other.execute("COMMIT")
    finally:
        other.close()


def test_a_committed_journal_derivation_preserves_the_snapshot_and_dates_the_new_publication(owner, monkeypatch):
    engine, settings = _prepare(owner)
    original = _stored_head(engine)
    engine.scheduler.add(Job("candidates", "Ranking", engine._job_candidates))

    def derive(_reader):
        row = _event("Fileheader")
        strict = engine.ranking_epoch()
        captured = engine._ranking_calculation_versions()
        other = db.connect(settings.db_path)
        try:
            other.execute("BEGIN IMMEDIATE")
            repo.insert_journal_rows(other, "Journal.synthetic.log", [row])
            other.commit()
        finally:
            other.close()
        engine._cache_rows_committed([row])
        engine._job_derive()
        assert engine.ranking_epoch() != strict
        assert engine._ranking_calculation_versions() == captured

    calls = _after_native_generation(monkeypatch, derive)
    engine._job_candidates()
    assert calls == [True] and _stored_head(engine) != original
    assert engine._ranking_publication.proof.freshness == "dated"
    page = engine.candidates_page(present.CandidateFilter(hide_excluded=False), present.DEFAULT_SORT, 20)
    assert page["ranking_state"] == "dated"


def test_benign_live_row_keeps_calculation_but_not_the_strict_continuity_token(owner, monkeypatch):
    engine, _settings = _prepare(owner)
    previous = repo.latest_candidate_run(engine._job_conn)["run_id"]

    def receive(_reader):
        strict = engine._ranking_job_versions()
        calculation = engine._ranking_calculation_versions()
        engine._on_rows([_event("Fileheader")])
        assert engine._ranking_job_versions() != strict
        assert engine._ranking_calculation_versions() == calculation

    calls = _after_native_generation(monkeypatch, receive)
    engine._job_candidates()
    assert calls == [True]
    assert repo.latest_candidate_run(engine._job_conn)["run_id"] != previous
    assert engine._ranking_publication.proof.count > 0
    assert engine._ranking_publication.current


def test_combat_ranking_survives_fighter_return_while_fleet_is_pending(owner, monkeypatch):
    engine, settings = _prepare(owner)
    previous = repo.latest_candidate_run(engine._job_conn)["run_id"]
    engine.activities = frozenset({"power_kills", "commit_crimes", "bounty_hunting", "scan_ships_wakes"})
    _foreign_metadata(settings, repo.ACTIVITIES_META_KEY, ",".join(sorted(engine.activities)))
    engine._reference_override = "Synthetic Lambda"

    def journal(_reader):
        before = engine._ranking_calculation_versions()
        rows = [_event("Loadout")]
        writer = db.connect(settings.db_path)
        try:
            with db.write_transaction(writer):
                repo.insert_journal_rows(writer, "Journal.synthetic.log", rows)
        finally:
            writer.close()
        engine._on_fleet_committed(rows)
        assert engine.role_snapshot() is None
        engine._on_rows([_event("FSDJump", address=971, system="Synthetic Alternate")])
        assert engine._ranking_calculation_versions() == before

    calls = _after_native_generation(monkeypatch, journal)
    monkeypatch.setattr(engine, "_read_role_inputs", lambda *_: pytest.fail("combat read the mining fleet"))
    engine._job_candidates()
    assert calls == [True]
    assert repo.latest_candidate_run(engine._job_conn)["run_id"] != previous
    assert engine._ranking_publication.proof.freshness == "dated"
    page = engine.candidates_page(present.CandidateFilter(hide_excluded=False), present.DEFAULT_SORT, 20)
    assert page["ranking_state"] == "dated" and page["rows"]


def test_mixed_ranking_can_finish_after_an_equivalent_journal_receipt(owner, monkeypatch):
    engine, settings = _prepare(owner)
    previous = repo.latest_candidate_run(engine._job_conn)["run_id"]

    def journal(_reader):
        stamp = engine.role_context_stamp()
        generation = engine.role_editor_generation()
        _foreign_metadata(settings, "synthetic:noise", "concurrent")
        engine._on_fleet_committed([_event("StoredShips")])
        assert engine.role_snapshot() is None
        engine._job_role_context()
        assert engine.role_editor_generation() != generation and engine.role_context_stamp() == stamp

    _after_native_generation(monkeypatch, journal)
    engine._job_candidates()
    assert repo.latest_candidate_run(engine._job_conn)["run_id"] != previous
    assert engine._ranking_publication.proof.freshness == "dated"


def test_benign_live_row_and_foreign_commit_publish_one_dated_native_snapshot(owner, monkeypatch):
    engine, settings = _prepare(owner)
    previous = repo.latest_candidate_run(engine._job_conn)["run_id"]
    key = "synthetic:projection-live-commit"

    def receive(reader):
        engine._on_rows([_event("Fileheader")])
        _foreign_metadata(settings, key, "after capture")
        assert repo.get_meta(reader, key) is None

    calls = _after_native_generation(monkeypatch, receive)
    engine._job_candidates()
    publication = engine._ranking_publication
    assert calls == [True]
    assert publication is not None and publication.proof.count > 0
    assert publication.proof.freshness == "dated" and not publication.current
    assert publication.proof.run_id != previous
    assert engine._job_conn.execute("SELECT COUNT(*) FROM candidate_runs").fetchone()[0] == 2
    page = engine.candidates_page(present.CandidateFilter(hide_excluded=False), present.DEFAULT_SORT, 20)
    assert page["ranking_state"] == "dated"
    assert not engine.ranking_still_current(page["ranking_epoch"])
    assert repo.get_meta(engine._job_conn, key) == "after capture"


def test_previous_strict_policy_refuses_the_same_benign_completed_calculation(owner, monkeypatch):
    engine, _settings = _prepare(owner)
    previous = _stored_head(engine)
    monkeypatch.setattr(engine, "_ranking_calculation_versions", engine._ranking_job_versions)
    calls = _after_native_generation(monkeypatch, lambda _reader: engine._on_rows([_event("Fileheader")]))
    with pytest.raises(ranking_admission.RankingAdmissionError, match="owners changed"):
        engine._job_candidates()
    assert calls == [True]
    assert _stored_head(engine) == previous


@pytest.mark.parametrize("change", ["departure_aba", "manual_reference", "committed_role"])
def test_meaningful_inputs_still_refuse_and_preserve_the_previous_head(owner, monkeypatch, caplog, change):
    engine, settings = _prepare(owner)
    previous = _stored_head(engine)

    def receive(_reader):
        if change == "departure_aba":
            revision = engine.live.departure_revision()
            engine._on_rows(
                [
                    _event("FSDJump", address=971, system="Synthetic Alternate"),
                    _event("FSDJump", address=970, system="Synthetic Lambda"),
                ]
            )
            assert engine.reference_system == "Synthetic Lambda"
            assert engine.live.departure_revision() == revision + 2
        elif change == "manual_reference":
            engine.set_reference_system("Synthetic Alternate")
        else:
            _foreign_metadata(settings, repo.MINING_CAPACITY_META_KEY, "64")

    calls = _after_native_generation(monkeypatch, receive)
    with pytest.raises((ranking_admission.RankingAdmissionError, engine_module.RoleContextChanged)):
        engine._job_candidates()
    assert calls == [True]
    assert _stored_head(engine) == previous
    if change == "departure_aba":
        assert "departure" in caplog.text
        assert "Synthetic Lambda" not in caplog.text and "Synthetic Alternate" not in caplog.text


@pytest.mark.parametrize("before_commit", [False, True])
def test_changed_owner_diagnostic_never_logs_its_values(owner, monkeypatch, caplog, before_commit):
    engine, _settings, _requests = owner
    before = tuple("private-before" for _ in engine_module._RANKING_OWNER_NAMES)
    after = (*before[:7], "private-after", *before[8:])
    monkeypatch.setattr(engine, "_ranking_calculation_versions", lambda: after)
    with pytest.raises(ranking_admission.RankingAdmissionError, match="owners changed"):
        engine._ranking_require_calculation_versions(before, before_commit=before_commit)
    assert "departure" in caplog.text
    assert ("before commit" if before_commit else "after calculation") in caplog.text
    assert "private-before" not in caplog.text and "private-after" not in caplog.text


def test_failed_diagnostic_does_not_replace_the_ranking_refusal(owner, monkeypatch):
    engine, _settings, _requests = owner
    monkeypatch.setattr(engine, "_ranking_calculation_versions", lambda: ("changed",))

    def fail_log(*_args):
        raise RuntimeError("synthetic logger failure")

    monkeypatch.setattr(engine_module.log, "warning", fail_log)
    with pytest.raises(ranking_admission.RankingAdmissionError, match="owners changed"):
        engine._ranking_require_calculation_versions(("original",))


def test_owner_change_at_storage_precondition_preserves_previous_ranking(owner, monkeypatch, caplog):
    engine, _settings = _prepare(owner)
    previous = _stored_head(engine)
    original = engine._ranking_require_calculation_versions

    def change_before_commit(captured, *, before_commit=False):
        if before_commit:
            engine._advance_ranking_inputs()
        original(captured, before_commit=before_commit)

    monkeypatch.setattr(engine, "_ranking_require_calculation_versions", change_before_commit)
    with pytest.raises(ranking_admission.RankingAdmissionError, match="owners changed before commit"):
        engine._job_candidates()
    assert _stored_head(engine) == previous
    assert "before commit: ranking_state" in caplog.text
    assert "synthetic-private-epoch" not in caplog.text


def test_selected_market_change_still_preserves_the_previous_head(owner, monkeypatch):
    engine, settings = _prepare(owner)
    previous = _stored_head(engine)

    def receive(_reader):
        other = db.connect(settings.db_path)
        try:
            other.execute("BEGIN IMMEDIATE")
            repo.set_meta(other, market_selection.META_KEY, '{"970":[9701]}')
            repo.set_meta(other, market_selection.REVISION_KEY, "1")
            other.execute("COMMIT")
        finally:
            other.close()

    calls = _after_native_generation(monkeypatch, receive)
    engine._job_candidates()
    assert calls == [True]
    assert _stored_head(engine) == previous
    assert any(request[0] == "candidates" for request in owner[2])


@pytest.mark.parametrize("stage", ["generation", "owners", "storage"])
def test_committed_market_choice_defers_one_ranking_without_an_error_banner(owner, monkeypatch, stage):
    engine, _ = _prepare(owner)
    previous = _stored_head(engine)
    scheduler = engine.scheduler
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    last_success = NOW - timedelta(hours=1)
    job = scheduler.add(Job("candidates", "Synthetic", engine._job_candidates), last_finished_at=last_success)

    def change_markets(_reader):
        engine.set_markets_excluded(970, [9701]).result(10)
        if stage == "storage":
            engine.set_markets_excluded(970, []).result(10)
        # A second registered reason already qualifies for the next pass.
        scheduler.request(job.name, trigger="markets")

    with monkeypatch.context() as patch:
        if stage == "generation":
            _after_native_generation(patch, change_markets)
        elif stage == "owners":
            require_versions = engine._ranking_require_calculation_versions

            def change_before_owner_check(captured):
                change_markets(None)
                require_versions(captured)

            patch.setattr(engine, "_ranking_require_calculation_versions", change_before_owner_check)
        else:
            store = engine_module.candidate_engine.store_received

            def late_change(*args, **kwargs):
                change_markets(None)
                return store(*args, **kwargs)

            patch.setattr(engine_module.candidate_engine, "store_received", late_change)
        assert scheduler.run_job(job) == "deferred"
    assert _stored_head(engine) == previous
    assert job.failures == job.runs == 0
    assert job.last_ok_at == job.last_finished_at == last_success
    assert (job.requested, job.due_at) == ("markets", NOW)
    assert not frame_view.banners({"jobs": [job.describe(NOW)]})
    assert scheduler.next_due() is job
    assert scheduler.run_job(job) == "ok"
    assert job.runs == 1 and job.failures == 0 and job.requested is None
    assert _stored_head(engine) != previous and scheduler.next_due() is None


@pytest.mark.parametrize(
    ("initial_revision", "key", "value", "before_capture"),
    [
        (None, market_selection.META_KEY, "{broken", True),
        (None, market_selection.META_KEY, "{broken", False),
        (3, market_selection.META_KEY, '{"970":[9701]}', False),
        (3, market_selection.REVISION_KEY, "2", False),
    ],
    ids=["already-invalid", "malformed", "same-revision", "older-revision"],
)
def test_invalid_market_choice_preserves_last_ranking(owner, monkeypatch, initial_revision, key, value, before_capture):
    engine, settings = _prepare(owner)
    previous = _stored_head(engine)
    if initial_revision is not None:
        _foreign_metadata(settings, market_selection.META_KEY, "{}")
        _foreign_metadata(settings, market_selection.REVISION_KEY, str(initial_revision))
    if before_capture:
        _foreign_metadata(settings, key, value)
    else:
        _after_native_generation(monkeypatch, lambda _: _foreign_metadata(settings, key, value))
    job = engine.scheduler.add(Job("candidates", "Synthetic", engine._job_candidates))
    assert engine.scheduler.run_job(job) == "erreur"
    assert job.last_outcome == "invalid_data" and job.failures == 1 and job.requested is None
    assert _stored_head(engine) == previous


def test_sealed_row_with_another_market_choice_remains_an_input_error(owner, monkeypatch):
    engine, _ = _prepare(owner)
    previous = _stored_head(engine)
    store = engine_module.candidate_engine.store_received

    def mismatched_receipt(*args, **kwargs):
        kwargs["expected_selection_stamp"] = market_selection.Snapshot({970: frozenset({9701})}, 1).stamp
        return store(*args, **kwargs)

    monkeypatch.setattr(engine_module.candidate_engine, "store_received", mismatched_receipt)
    job = engine.scheduler.add(Job("candidates", "Synthetic", engine._job_candidates))
    assert engine.scheduler.run_job(job) == "erreur"
    assert job.last_outcome == "invalid_data" and job.failures == 1 and job.requested is None
    assert _stored_head(engine) == previous


@pytest.mark.parametrize("revision", [None, True, -1])
def test_missing_departure_generation_is_never_replaced_by_zero(owner, monkeypatch, revision):
    engine, _settings = _prepare(owner)
    previous = _stored_head(engine)
    monkeypatch.setattr(engine.live, "departure_revision", lambda: revision)
    with pytest.raises(ranking_admission.RankingAdmissionError, match="departure generation"):
        engine._job_candidates()
    assert _stored_head(engine) == previous
