"""Dated Powerplay effort keeps its actual ranking and private role provenance."""

from __future__ import annotations

import json
import time
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from emerit import candidates, i18n, share, ship_roles, strategy, terms
from emerit.app import engine as engine_module
from emerit.storage import db, repo
from tests.test_destinations import _publish_synthetic_ranking
from tests.test_ship_roles_engine import _store
from tests.test_strategy import NOW, RULES, _jurisdiction_universe


class Frozen(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


@pytest.fixture
def real_ranking(settings, monkeypatch, request):
    from emerit import collector, powerplay, trials
    from emerit.app import live, qt

    previous_language, previous_terms = i18n.current(), terms.current()
    code = getattr(request, "param", "fr")
    i18n.install(code)
    terms.install(code)
    for module in (engine_module, live, qt, collector, powerplay, trials):
        if hasattr(module, "datetime"):
            monkeypatch.setattr(module, "datetime", Frozen)
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.isoformat())
    monkeypatch.setattr(candidates, "now_iso", lambda: NOW.isoformat())
    settings = replace(settings, jobs_enabled=False, offline_mode=True, update_check=False)
    conn = _jurisdiction_universe(settings)
    legacy = repo.latest_candidate_run(conn)
    row = conn.execute("SELECT * FROM candidates WHERE run_id = ?", (legacy["run_id"],)).fetchone()
    evidence = json.loads(row["evidence"])
    conn.close()
    engine = engine_module.AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    try:
        engine.set_activities({"sell_mined_resources"})
        assert engine.flush_writes()
        _store(engine, ship_roles.convert_legacy())
        snapshot = engine.role_snapshot()
        context = snapshot.context("ring_mining")
        assert context is not None and not context.role.reasons
        scores = [
            {"key": "sell_mined_resources", "merits_per_hour": 1200, "role_context": candidates._role_metadata(context)}
        ]
        candidate = candidates.Candidate(
            system_address=row["system_address"],
            system_name=row["system_name"],
            status=row["status"],
            activity_scores=scores,
            chosen_activities=["sell_mined_resources"],
            best_activity="sell_mined_resources",
            merits_per_hour_est=1200,
            best_method="laser",
            best_commodity="iridium",
            best_station="SyntheticPrivateStation",
            evidence={"acquisition_source": {"name": "SyntheticPrivateSupport"}},
            pp_activity=evidence["pp_activity"],
        )
        _publish_synthetic_ranking(engine, monkeypatch, [candidate])
        yield engine, candidate, context
    finally:
        engine.stop()
        i18n.install(previous_language)
        terms.install(previous_terms)


def test_real_ranking_local_photo_separates_public_detail_and_uses_proven_role(real_ranking):
    engine, candidate, context = real_ranking
    receipt = engine.powerplay_local_snapshot(candidate.system_address, lang=i18n.lang("fr"), terms_code="fr")
    assert receipt["independent"] is not None
    assert receipt["personal_state"] == "ready"
    photo = receipt["personal"]
    assert photo["ranking_captured_at"] == photo["calculated_at"]
    assert photo["bindings"][0]["role_context"]["fingerprint"] == context.fingerprint
    assert photo["detail"] is not receipt["independent"]
    assert all(metric.key != "effort" for card in receipt["independent"]["cards"] for metric in card["metrics"])
    assert any(metric.key == "effort" for card in photo["detail"]["cards"] for metric in card["metrics"])
    assert all(
        metric.key != "effort"
        for card in engine.system_cards(candidate.system_address)["cards"]
        for metric in card["metrics"]
    )
    fingerprint = context.fingerprint
    public = engine.system_cards(candidate.system_address)
    assert "SyntheticPrivateStation" in repr(photo["detail"]["cards"])
    for marker in (fingerprint, "SyntheticPrivateStation", "SyntheticPrivateSupport"):
        assert marker not in repr(public)
    for code in ("fr", "en"):
        for card in public["cards"]:
            shared = repr(share.card_message(card, lang=i18n.lang(code)))
            for marker in (fingerprint, "SyntheticPrivateStation", "SyntheticPrivateSupport"):
                assert marker not in shared


def test_cancelled_ranked_sheet_releases_its_reader_for_the_next_visit(real_ranking, monkeypatch):
    import sqlite3
    import threading

    engine, candidate, _context = real_ranking
    cancel = threading.Event()

    def superseded(conn, *_args, **_kwargs):
        cancel.set()
        with pytest.raises(sqlite3.OperationalError) as interrupted:
            conn.execute(
                "WITH RECURSIVE steps(n) AS (VALUES(0) UNION ALL SELECT n+1 FROM steps WHERE n<100000)"
                " SELECT sum(n) FROM steps"
            ).fetchone()
        assert interrupted.value.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT
        raise interrupted.value

    with monkeypatch.context() as patch:
        patch.setattr(strategy, "local_card_view", superseded)
        result = engine.powerplay_local_snapshot(
            candidate.system_address, lang=i18n.lang("fr"), terms_code="fr", cancelled=cancel.is_set
        )
    assert cancel.is_set()
    assert result == dict(independent=None, independent_state="cancelled", personal=None, personal_state="unavailable")
    current = engine.powerplay_local_snapshot(candidate.system_address, lang=i18n.lang("fr"), terms_code="fr")
    assert current["independent_state"] == current["personal_state"] == "ready"


@pytest.mark.parametrize("real_ranking,code", [("fr", "fr"), ("en", "en")], indirect=["real_ranking"])
def test_market_choice_committed_before_acquisition_refuses_old_personal_photo(real_ranking, code):
    engine, candidate, context = real_ranking
    lang = i18n.lang(code)
    before = engine.powerplay_local_snapshot(candidate.system_address, lang=lang, terms_code=code)
    assert before["personal_state"] == "ready" and before["personal"] is not None
    original = before["personal"]
    original_stamp = original["detail"]["market_selection_stamp"]
    assert "SyntheticPrivateStation" in repr(original["detail"]["cards"])

    handle = engine.set_markets_excluded(candidate.system_address, [6001])
    handle.result(10)
    assert handle.selection_receipt["changed"]
    assert handle.selection_receipt["selection"]["stamp"] != original_stamp

    after = engine.powerplay_local_snapshot(candidate.system_address, lang=lang, terms_code=code)
    assert after["independent_state"] == "ready" and after["independent"] is not None
    assert after["independent"]["market_selection_stamp"] == handle.selection_receipt["selection"]["stamp"]
    assert after["personal_state"] == "unavailable" and after["personal"] is None
    assert original["detail"]["market_selection_stamp"] == original_stamp
    assert "SyntheticPrivateStation" in repr(original["detail"]["cards"])

    public = engine.system_cards(candidate.system_address)
    for marker in (context.fingerprint, "SyntheticPrivateStation", "SyntheticPrivateSupport"):
        assert marker not in repr(after["independent"])
        assert marker not in repr(public)
        for card in public["cards"]:
            assert marker not in repr(share.card_message(card, now=NOW, lang=lang))


def test_tied_activity_keeps_the_first_exact_score_role():
    card = strategy.Card("pp:1", "attack_now", 1, "Synthetic", "warning", 0, strategy.Msg("Synthetic"))
    row = {
        "activity_scores": json.dumps(
            [
                {"key": "sell_mined_resources", "merits_per_hour": 10, "role_context": {"fingerprint": "first"}},
                {"key": "sell_mined_resources", "merits_per_hour": 10, "role_context": {"fingerprint": "second"}},
            ]
        ),
        "chosen_activities": json.dumps(["sell_mined_resources"]),
    }
    best, _clean = strategy._effort_rates(row, card, RULES)
    assert best.role_context == {"fingerprint": "first"}


def test_clean_alternative_keeps_its_own_exact_role(monkeypatch):
    card = strategy.Card("pp:1", "attack_now", 1, "Synthetic", "warning", 0, strategy.Msg("Synthetic"))
    row = {
        "activity_scores": json.dumps(
            [
                {"key": "crime", "merits_per_hour": 20, "role_context": {"fingerprint": "crime-role"}},
                {"key": "clean", "merits_per_hour": 10, "role_context": {"fingerprint": "clean-role"}},
            ]
        ),
        "chosen_activities": json.dumps(["crime", "clean"]),
    }
    monkeypatch.setattr(strategy, "_is_crime", lambda _rules, rate, _card: rate.key == "crime")
    best, clean = strategy._effort_rates(row, card, RULES)
    assert best.role_context == {"fingerprint": "crime-role"}
    assert clean.role_context == {"fingerprint": "clean-role"}


def test_wrong_selected_assignment_refuses_photo_but_keeps_public_facts(real_ranking, monkeypatch):
    engine, candidate, _context = real_ranking
    original = strategy._effort_rates

    def tampered(*args, **kwargs):
        best, clean = original(*args, **kwargs)
        if best is None:
            return best, clean
        changed = {**best.role_context, "assignment": "flood"}
        return replace(best, role_context=changed), clean

    monkeypatch.setattr(strategy, "_effort_rates", tampered)
    receipt = engine.powerplay_local_snapshot(candidate.system_address, lang=i18n.lang("fr"), terms_code="fr")
    assert receipt["independent"] is not None and receipt["personal"] is None
    assert receipt["personal_state"] == "unavailable"


def test_selected_score_without_provenance_does_not_invent_a_ship(real_ranking, monkeypatch):
    engine, candidate, _context = real_ranking
    original = strategy._effort_rates

    def without_provenance(*args, **kwargs):
        best, clean = original(*args, **kwargs)
        return (replace(best, role_context=None) if best is not None else None), clean

    monkeypatch.setattr(strategy, "_effort_rates", without_provenance)
    receipt = engine.powerplay_local_snapshot(candidate.system_address, lang=i18n.lang("fr"), terms_code="fr")
    assert receipt["independent"] is not None and receipt["personal"] is None


def test_future_ranking_date_refuses_photo_without_erasing_independent(real_ranking):
    engine, candidate, _context = real_ranking
    engine.clock = lambda: NOW - timedelta(minutes=1)
    receipt = engine.powerplay_local_snapshot(candidate.system_address, lang=i18n.lang("fr"), terms_code="fr")
    assert receipt["independent"] is not None and receipt["personal"] is None


def test_private_failure_does_not_export_exception_or_destroy_independent(real_ranking, monkeypatch, caplog):
    engine, candidate, _context = real_ranking
    marker = "synthetic private detail failure marker"

    class SecretError(Exception):
        def __str__(self):
            raise RuntimeError(marker)

    def detail(*args, **kwargs):
        raise SecretError()

    monkeypatch.setattr(strategy, "_local_detail_with_rates", detail)
    receipt = engine.powerplay_local_snapshot(candidate.system_address, lang=i18n.lang("fr"), terms_code="fr")
    assert receipt["independent"] is not None and receipt["personal"] is None
    assert receipt["personal_state"] == "error" and marker not in caplog.text


def test_public_detail_signature_exposes_no_private_receipt_parameter():
    import inspect

    parameters = inspect.signature(strategy.detail).parameters
    assert "private_rate_receipts" not in parameters


@pytest.mark.parametrize("bad_date", ("2026-09-14T21:00:00", "not-a-date", "2099-01-01T00:00:00Z"))
def test_bad_ranking_source_date_cannot_make_a_photo(real_ranking, monkeypatch, bad_date):
    engine, candidate, _context = real_ranking
    original = engine._ranking_acquire

    def acquire(*args, **kwargs):
        stack, current, decision, epoch, publication = original(*args, **kwargs)
        proof = replace(current.head_proof, snapshot_at=bad_date)
        return stack, replace(current, head_proof=proof), replace(decision, snapshot_at=bad_date), epoch, publication

    monkeypatch.setattr(engine, "_ranking_acquire", acquire)
    receipt = engine.powerplay_local_snapshot(candidate.system_address, lang=i18n.lang("fr"), terms_code="fr")
    assert receipt["independent"] is not None and receipt["personal"] is None


def test_backward_business_clock_cannot_make_a_photo(real_ranking, monkeypatch):
    engine, candidate, _context = real_ranking
    original = engine._ranking_finish

    def finish(*args, **kwargs):
        result = original(*args, **kwargs)
        engine.clock = lambda: NOW - timedelta(seconds=1)
        return result

    monkeypatch.setattr(engine, "_ranking_finish", finish)
    receipt = engine.powerplay_local_snapshot(candidate.system_address, lang=i18n.lang("fr"), terms_code="fr")
    assert receipt["independent"] is not None and receipt["personal"] is None


def test_real_foreign_commit_before_finish_refuses_only_personal_photo(real_ranking, monkeypatch):
    engine, candidate, _context = real_ranking
    original = engine._ranking_finish

    def commit_then_finish(*args, **kwargs):
        foreign = db.connect(engine.settings.db_path)
        try:
            foreign.execute("BEGIN IMMEDIATE")
            repo.set_meta(foreign, "synthetic:private-photo-foreign", "changed")
            foreign.execute("COMMIT")
        finally:
            foreign.close()
        return original(*args, **kwargs)

    monkeypatch.setattr(engine, "_ranking_finish", commit_then_finish)
    receipt = engine.powerplay_local_snapshot(candidate.system_address, lang=i18n.lang("fr"), terms_code="fr")
    assert receipt["independent"] is not None and receipt["personal"] is None
    assert receipt["personal_state"] == "unavailable"


def test_actual_local_composition_cost_is_counted_for_ready_and_refused(real_ranking, monkeypatch):
    engine, candidate, _context = real_ranking
    original_context = strategy._context
    original_finish = engine._ranking_finish
    calls = []

    def counted(*args, **kwargs):
        calls.append(True)
        return original_context(*args, **kwargs)

    monkeypatch.setattr(strategy, "_context", counted)
    start = time.perf_counter()
    ready = engine.powerplay_local_snapshot(candidate.system_address, lang=i18n.lang("fr"), terms_code="fr")
    first = time.perf_counter() - start
    ready_count = len(calls)
    assert ready["personal"] is not None and ready_count == 1
    calls.clear()

    def refuse(*args, **kwargs):
        value = original_finish(*args, **kwargs)
        return replace(value, state="unavailable", reason="synthetic_refusal")

    monkeypatch.setattr(engine, "_ranking_finish", refuse)
    start = time.perf_counter()
    rejected = engine.powerplay_local_snapshot(candidate.system_address, lang=i18n.lang("fr"), terms_code="fr")
    second = time.perf_counter() - start
    assert rejected["independent"] is not None and rejected["personal"] is None and len(calls) == 1
    print(f"SYNTHETIC_CONTEXT_COST ready={ready_count}/{first:.3f}s refused={len(calls)}/{second:.3f}s")
