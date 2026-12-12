"""Native ranking receipt remains dated after an unrelated intervening commit."""

import json
import logging
from contextlib import closing
from datetime import timedelta

import pytest

from emerit import i18n, market_selection, ranking_admission
from emerit.app import engine as engine_module
from emerit.app import present
from emerit.app.jobs import Job
from emerit.storage import db, repo
from tests.test_candidates import RULES
from tests.test_d419_engine_ranking_producer import _change_owner_aba
from tests.test_ranking_projection_20261111 import corpus
from tests.test_ship_role_candidates import custom, stored
from tests.test_ship_roles_engine import NOW

pytest_plugins = ("tests.test_ship_roles_engine",)


@pytest.mark.parametrize("restore", [False, True])
def test_scheduled_profile_edit_releases_old_pass_and_publishes_once(published, monkeypatch, restore):
    engine, _, proof = published
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    job = engine.scheduler.add(Job("candidates", "Synthetic", engine._job_candidates, interval=timedelta(hours=1)))
    seen = []
    original_selection = engine.activities
    chosen = {"bounty_hunting"}
    order = (("score", True),)
    original = engine._pace_evaluated_system

    def change_after_first_row(count, seconds):
        seen.append(count)
        if len(seen) == 1:
            engine.set_profile(activities=chosen)["handle"].result(5)
            if restore:
                engine.set_profile(activities=original_selection)["handle"].result(5)
        return original(count, seconds)

    monkeypatch.setattr(engine, "_pace_evaluated_system", change_after_first_row)
    assert engine.scheduler.run_job(job) == "deferred"
    assert seen == [1] and job.requested == "profil"
    assert repo.latest_candidate_run(engine._job_conn)["run_id"] == proof.run_id
    if restore:
        assert engine.activities == original_selection
        assert engine.scheduler.run_job(job) == "ok" and job.requested is None
        return
    preview = engine.historical_candidates_page(present.CandidateFilter(), order, 50)
    assert preview["historical_context"]["activity_preview"]
    assert all(row["best_activity"] == "bounty_hunting" for row in preview["rows"])
    assert engine.scheduler.run_job(job) == "ok" and job.requested is None
    page = engine.candidates_page(present.CandidateFilter(hide_excluded=False), order, 50)
    assert page["ranking_state"] == "current" and page["run"]["run_id"] != proof.run_id
    assert page["run"]["parameters"]["activities"] == ["bounty_hunting"]
    assert len(page["rows"]) > len(preview["rows"])
    assert not any(row["best_activity"] == engine_module.candidate_engine.MINING_ACTIVITY for row in page["rows"])


@pytest.fixture
def published(owner, monkeypatch):
    engine, settings, _requests = owner
    monkeypatch.setattr(engine_module.candidate_engine, "now_iso", lambda: NOW.isoformat())
    with engine._job_lock:
        conn = engine._connection()
        corpus.__wrapped__(conn, settings)
        stored(
            conn,
            laser_mining=custom("laser_mining", 40, "M", methods=("laser",)),
            planetary_mining=custom(
                "planetary_mining", 100, "L", methods=("planetary",), vehicle=next(iter(RULES.rhino.vehicles))
            ),
        )
    engine._job_role_context()
    job = Job("candidates", "Synthetic local ranking", engine._job_candidates)
    assert engine.scheduler.run_job(job) == "ok"
    assert job.last_status == "ok"
    record = engine._job_conn.execute(
        "SELECT status, started_at, finished_at FROM job_runs WHERE job = 'candidates'"
    ).fetchall()
    expected_at = engine_module.iso_utc(NOW)
    assert len(record) == 1 and tuple(record[0]) == ("ok", expected_at, expected_at)
    assert repo.get_meta(engine._job_conn, "job:candidates:finished_at") == expected_at
    publication = engine._ranking_publication
    head = repo.latest_candidate_run(engine._job_conn)
    assert publication is not None and publication.current and 7 <= publication.proof.count <= 20
    assert head["run_id"] == publication.proof.run_id
    assert ranking_admission.parse_proof(json.loads(head["parameters"])) == publication.proof
    return engine, settings, publication.proof


def _foreign_commit(settings, key="synthetic:reader-receipt"):
    conn = db.connect(settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, key, "1")
        conn.execute("COMMIT")
    finally:
        conn.close()


def _page(engine):
    return engine.candidates_page(present.CandidateFilter(hide_excluded=False), present.DEFAULT_SORT, 20)


def test_reopened_filter_values_keep_the_received_publications_date_and_ownership(published, monkeypatch):
    from emerit import ranking_filters
    from emerit.app import views

    engine, settings, proof = published
    with closing(db.connect_readonly(settings.db_path)) as reader, monkeypatch.context() as patch:
        patch.setattr(ranking_filters, "unpack", lambda *_: None)
        expected = views.candidate_choices(reader)
    monkeypatch.setattr(views, "_candidate_choice_rows", lambda *_: pytest.fail("The sealed menu read every row"))
    with closing(db.connect_readonly(settings.db_path)) as reopened:
        assert views.candidate_choices(reopened) == expected
    current = engine.candidate_choices()
    assert current["_ranking_state"] == "current" and current["_ranking_snapshot_at"] == proof.snapshot_at
    assert {key: current[key] for key in expected} == expected
    _foreign_commit(settings)
    dated = engine.candidate_choices()
    assert dated["_ranking_state"] == "dated" and dated["_ranking_snapshot_at"] == proof.snapshot_at
    assert engine.ranking_dated_owner_matches(dated["ranking_dated_owner"])
    assert {key: dated[key] for key in expected} == expected


def test_real_ranking_logs_correlated_stages_without_system_names(published, caplog):
    from emerit.app import ranking_diagnostics

    engine, _settings, _proof = published
    job = Job("candidates", "private label", engine._job_candidates)
    with caplog.at_level(logging.INFO, logger=ranking_diagnostics.log.name):
        assert engine.scheduler.run_job(job) == "ok"
    events = [record.getMessage() for record in caplog.records if record.name == ranking_diagnostics.log.name]
    starts = [line for line in events if line.startswith("calculation_start ")]
    assert len(starts) == 1
    trace = starts[0].split("trace=", 1)[1].split()[0]
    for stage in ("snapshot", "evaluated", "ordered", "sealed"):
        assert any(f"trace={trace}" in line and f"stage={stage}" in line for line in events)
    assert any(f"calculation_progress trace={trace} processed=1 " in line for line in events)
    assert f"calculation_refresh trace={trace} evaluated=0 reused={_proof.count}" in events
    assert any(f"trace={trace}" in line and "calculation_stored" in line for line in events)
    assert any(f"trace={trace}" in line and "returned_normally=True" in line for line in events)
    assert all("private label" not in line for line in events)
    names = [
        row[0]
        for row in engine._job_conn.execute("SELECT system_name FROM candidates WHERE run_id=?", (_proof.run_id,))
    ]
    assert all(name not in line for name in names if len(name) >= 5 for line in events)


def test_ranking_read_failure_logs_a_closed_category_without_exception_text(published, monkeypatch, caplog):
    import sqlite3

    from emerit.app import ranking_diagnostics

    engine, _settings, _proof = published

    def fail(_connection):
        raise sqlite3.OperationalError("private system or path")

    monkeypatch.setattr(engine, "_read_role_inputs", fail)
    with caplog.at_level(logging.INFO, logger=ranking_diagnostics.log.name):
        result = _page(engine)
    assert result["ranking_state"] == "unavailable"
    events = [record.getMessage() for record in caplog.records if record.name == ranking_diagnostics.log.name]
    assert any("read_acquire_failure category=OperationalError" in line for line in events)
    assert result["ranking_reason"] == "read_failed"
    assert any("read_refused stage=acquire reason=read_failed" in line for line in events)
    assert all("private" not in line for line in events)


def test_old_mining_policy_keeps_facts_but_never_uses_the_old_rank(published, monkeypatch):
    engine, _settings, proof = published
    assert _page(engine)["ranking_state"] == "current"
    monkeypatch.setattr(ranking_admission, "MINING_POLICY_VERSION", ranking_admission.MINING_POLICY_VERSION + 1)
    acquired = engine._ranking_acquire("automatic")
    if acquired is not None:
        try:
            assert acquired[2].state == "unavailable"
        finally:
            acquired[0].close()
    spec = present.CandidateFilter(hide_excluded=False, doing="sell_mined_resources")
    pages = [
        engine.historical_candidates_page(spec, (("score", True),), 3, offset=offset)
        for offset in range(0, proof.count, 3)
    ]
    assert all(page["ranking_state"] == "historical" for page in pages)
    assert all(page["historical_context"]["mining_policy_legacy"] for page in pages)
    rows = [row for page in pages for row in page["rows"]]
    assert len(rows) == proof.count and len({row["system_address"] for row in rows}) == proof.count
    names = [row["system_name"] for row in rows]
    assert names == sorted(names, key=str.casefold)
    for row in rows:
        cells = present.historical_candidate_row(row)
        assert all(cells[present.COLUMN_INDEX[key]] == "-" for key in ("rank", "score", "doing"))
    message = present.historical_ranking_context(pages[0]["historical_context"])
    assert "ordre alphabétique" in message and "filtre d'activité" in message
    requests = []
    monkeypatch.setattr(engine, "_request_safely", lambda *args, **kwargs: requests.append((args, kwargs)))
    assert engine._rank_in_terms("fr") and requests


@pytest.mark.parametrize("policy", ["CARGO_POLICY_VERSION", "BGS_PRICE_POLICY_VERSION"])
def test_previous_rates_remain_historical_until_the_new_policy_is_calculated(published, monkeypatch, policy):
    engine, _settings, _proof = published
    assert _page(engine)["ranking_state"] == "current"
    monkeypatch.setattr(ranking_admission, policy, getattr(ranking_admission, policy) + 1)
    assert _page(engine)["ranking_state"] == "unavailable"
    page = engine.historical_candidates_page(present.CandidateFilter(), (("score", True),), 3)
    assert page["ranking_state"] == "historical" and not page["historical_context"]["mining_policy_legacy"]
    requests = []
    monkeypatch.setattr(engine, "_request_safely", lambda *args: requests.append(args))
    assert engine._rank_in_terms("fr") and len(requests) == 1


def test_real_page_survives_unrelated_commit_as_dated_without_live_distance(published, monkeypatch):
    engine, settings, proof = published
    first = _page(engine)
    assert first["ranking_state"] == "current" and first["rows"]
    assert first["run"]["run_id"] == proof.run_id and first["ranking_snapshot_at"] == proof.snapshot_at
    monkeypatch.setattr(engine, "clock", lambda: NOW + timedelta(minutes=23))
    advanced = _page(engine)
    assert advanced["ranking_state"] == "current" and advanced["run"]["run_id"] == proof.run_id
    monkeypatch.setattr(engine, "clock", lambda: NOW)

    original = engine_module.views.candidates_page
    references, commits = [], []

    def read_then_commit(*args, **kwargs):
        references.append(kwargs.get("reference"))
        result = original(*args, **kwargs)
        if not commits:
            _foreign_commit(settings)
            commits.append(True)
        return result

    monkeypatch.setattr(engine_module.views, "candidates_page", read_then_commit)
    dated = _page(engine)
    assert commits == [True]
    assert dated["ranking_state"] == "dated" and len(dated["rows"]) == len(first["rows"])
    assert dated["run"]["run_id"] == proof.run_id and dated["ranking_snapshot_at"] == proof.snapshot_at
    assert [row["system_address"] for row in dated["rows"]] == [row["system_address"] for row in first["rows"]]
    assert len(references) == 2 and references[0] is not None and references[1] is None
    assert not engine.ranking_still_current(dated["ranking_epoch"])
    for usage in ("automatic", "current_comparison", "activity_ranges"):
        acquired = engine._ranking_acquire(usage)
        assert acquired is not None
        try:
            assert acquired[2].state == "unavailable" and acquired[2].reason == "ranking_is_dated"
        finally:
            acquired[0].close()


def test_commit_inside_final_validation_is_refused_and_logged(published, monkeypatch, caplog):
    """Keep the collected identity; R2 now receives this unrelated commit as dated."""
    engine, settings, proof = published
    original_page = engine_module.views.candidates_page
    original_context = engine._ranking_context
    during_finish, commits = [], []

    def page(*args, **kwargs):
        result = original_page(*args, **kwargs)
        during_finish.append(True)
        return result

    def context(*args, **kwargs):
        result = original_context(*args, **kwargs)
        if during_finish and not commits:
            _foreign_commit(settings, "synthetic:inside-finish")
            commits.append(True)
        return result

    monkeypatch.setattr(engine_module.views, "candidates_page", page)
    monkeypatch.setattr(engine, "_ranking_context", context)
    with caplog.at_level(logging.DEBUG, logger=engine_module.__name__):
        result = _page(engine)
    assert commits == [True] and result["ranking_state"] == "dated" and result["rows"]
    assert result["run"]["run_id"] == proof.run_id and result["ranking_snapshot_at"] == proof.snapshot_at
    assert engine.ranking_dated_owner_matches(result["ranking_dated_owner"])
    assert "Ranking read refused" not in caplog.text


@pytest.mark.parametrize(
    "change", ("departure_aba", "terms_aba", "live_change", "roles", "methods", "market", "head", "origin", "language")
)
def test_relevant_change_during_page_remains_unavailable(published, monkeypatch, change):
    engine, settings, _proof = published
    original = engine_module.views.candidates_page
    original_context = engine._ranking_context
    invoked = []
    terms_changed = []
    old_language = i18n.current()

    def changed_after_page(*args, **kwargs):
        result = original(*args, **kwargs)
        if invoked:
            return result
        invoked.append(True)
        if change == "terms_aba":
            return result
        if change in ("departure_aba", "live_change"):
            _change_owner_aba(engine, {"departure_aba": "profile", "live_change": "live"}[change])
        elif change == "roles":
            engine._role_inputs_changed("synthetic relevant role change")
        elif change == "methods":
            methods = frozenset({"core"}) if "core" not in engine.mining_methods else frozenset({"laser"})
            engine.set_mining_methods(methods)
            assert engine.flush_writes(10)
        elif change == "market":
            writer = db.connect(settings.db_path)
            try:
                writer.execute("BEGIN IMMEDIATE")
                repo.set_meta(writer, market_selection.META_KEY, market_selection.dump_excluded({100: {1001}}))
                writer.execute("COMMIT")
            finally:
                writer.close()
        elif change == "head":
            engine._job_candidates()
        elif change == "origin":
            engine._ranking_origin.invalidate()
        else:
            i18n.install("en" if old_language != "en" else "fr")
        return result

    def context_with_terms_aba(*args, **kwargs):
        result = original_context(*args, **kwargs)
        if invoked and not terms_changed:
            _change_owner_aba(engine, "terms")
            terms_changed.append(True)
        return result

    monkeypatch.setattr(engine_module.views, "candidates_page", changed_after_page)
    if change == "terms_aba":
        monkeypatch.setattr(engine, "_ranking_context", context_with_terms_aba)
    try:
        result = _page(engine)
        assert invoked == [True] and result["ranking_state"] == "unavailable" and not result["rows"]
        assert change != "terms_aba" or terms_changed == [True]
    finally:
        i18n.install(old_language)


def test_closed_diagnostics_do_not_log_arbitrary_private_strings(caplog):
    secret = "synthetic-private-marker-that-must-not-appear"
    with caplog.at_level(logging.DEBUG, logger=engine_module.__name__):
        engine_module._log_ranking_read_refusal(secret, secret)
        engine_module._log_ranking_read_refusal("finish", secret)
    assert secret not in caplog.text
    assert "Ranking read refused (unknown): unclassified" in caplog.text
    assert "Ranking read refused (finish): unclassified" in caplog.text


def test_a_saved_median_only_market_ranking_schedules_new_prices_and_retains_its_receipt(owner, monkeypatch):
    with monkeypatch.context() as old:
        old.setattr(ranking_admission, "BGS_PRICE_POLICY_VERSION", 2)
        engine, _, earlier = published.__wrapped__(owner, old)
    calls = []
    monkeypatch.setattr(engine, "_request_safely", lambda *args: calls.append(args))
    assert engine._rank_in_terms("fr") and [call[0] for call in calls] == ["candidates"]
    assert _page(engine)["ranking_state"] == "unavailable"
    old_head = repo.latest_candidate_run(engine._job_conn)
    engine._job_candidates()
    head = repo.latest_candidate_run(engine._job_conn)
    assert _page(engine)["ranking_state"] == "current"
    assert head["run_id"] > earlier.run_id
    assert (
        json.loads(head["parameters"])[ranking_admission.BGS_PRICE_POLICY_PARAMETER]
        == ranking_admission.BGS_PRICE_POLICY_VERSION
    )
    original = engine._job_conn.execute(
        "SELECT parameters FROM candidate_runs WHERE run_id=?", (earlier.run_id,)
    ).fetchone()
    assert original[0] == old_head["parameters"]
