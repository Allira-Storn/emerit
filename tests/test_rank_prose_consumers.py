# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Synthetic consumer admission and cache contracts, without new window hosts."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from emerit import (
    candidates,
    checks,
    cli,
    i18n,
    market_selection,
    rank_prose,
    sheet,
    ship_role_reader,
    ship_roles,
    terms,
    trials,
)
from emerit.app import destinations_view, present, views
from emerit.app.engine import AppEngine
from emerit.app.jobs import Job, Scheduler
from emerit.app.qt import MainWindow
from emerit.app.system_sheet import SystemSheet
from emerit.rules import load_rules
from emerit.storage import db

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)
MARKET_STAMP = market_selection.Snapshot({}).stamp
ABSENT_ROLES = ship_role_reader.Snapshot(ship_roles.RoleDocument(), (), (), "synthetic-admitted-absent")
LEGACY_ROLE_INPUTS = (frozenset({"laser"}), None, "M", ())
RECEIVED_ABSENT_ROLE_STAMP = (
    "received",
    0,
    "absent",
    tuple(sorted(AppEngine._role_fingerprints(ABSENT_ROLES, LEGACY_ROLE_INPUTS).items())),
    None,
)


@pytest.fixture(autouse=True)
def explicit_language():
    previous_language, previous_terms = i18n.current(), terms.current()
    i18n.install("fr")
    terms.install("fr")
    yield
    i18n.install(previous_language)
    terms.install(previous_terms)


def context(ui="fr", client="fr", version=1):
    return rank_prose.RankProseContext(i18n.lang(ui), client, version)


def metadata(prose):
    return {
        "prose_language": prose.lang.code,
        "prose_version": prose.version,
        "terms": prose.terms_code,
        checks.PARAMETER: checks.SIGNATURE,
        market_selection.PARAMETER: MARKET_STAMP,
    }


def test_fresh_cache_separates_contexts_and_preserves_native_foreign_hook(settings, monkeypatch):
    from emerit import collector
    from emerit.app import engine as engine_module
    from emerit.app import live as live_module
    from emerit.storage import repo

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

    for module in (collector, engine_module, live_module):
        if hasattr(module, "datetime"):
            monkeypatch.setattr(module, "datetime", Frozen)
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.isoformat())
    settings = replace(settings, jobs_enabled=False, offline_mode=True, update_check=False)
    collector.prepare_database(settings)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW, background_writes=True)
    calls = []

    def native(*args, **kwargs):
        calls.append((rank_prose.is_structured(), kwargs["selection"].stamp))
        return SimpleNamespace(as_row=lambda: {"system_address": 100, "opaque": "corps inconnu"})

    monkeypatch.setattr(candidates, "evaluate_one", native)
    try:
        engine._job_role_context()
        with engine._job_lock:
            connection = engine._connection()
            engine._ensure_derived(connection)
            stamp = market_selection.load(connection).stamp
        for ui, client in (("fr", "fr"), ("fr", "en"), ("en", "fr"), ("en", "en")):
            i18n.install(ui)
            terms.install(client)
            prose = context(ui, client)
            first = engine.fresh_candidate(100, prose=prose)
            assert engine.fresh_candidate(100, prose=prose) is first
            assert first["opaque"] == "corps inconnu"
        assert calls == [(True, stamp)] * 4
        assert len(engine._fresh) == 4
        assert len({key[3] for key in engine._fresh}) == 4
        with pytest.raises(candidates.CandidateSelectionChanged):
            engine.fresh_candidate(100, prose=context("en", "en", version=2))
        assert len(calls) == 4
    finally:
        engine.stop()


def table_owner():
    calls = []
    engine = SimpleNamespace(
        reference_system="Synthetic",
        stop_event=threading.Event(),
        role_context_stamp=lambda: RECEIVED_ABSENT_ROLE_STAMP,
        ranking_epoch=lambda: "current-epoch",
        ranking_epoch_matches=lambda value: value == "current-epoch",
        ranking_still_current=lambda value: value == "current-epoch",
    )
    spec = present.UI_DEFAULT_FILTER
    owner = SimpleNamespace(
        engine=engine,
        candidate_columns=frozenset({"system"}),
        sort_spec=present.DEFAULT_SORT,
        row_limit=50,
        pending=set(),
        coalesce=SimpleNamespace(isActive=lambda: False, start=lambda ms: calls.append(ms)),
        _mining=lambda: False,
        _current_filter=lambda: spec,
        _market_selection_stamp=MARKET_STAMP,
        _last_run={"run_id": 20},
        _table_force=True,
        _table_quick="old quick",
        _table_error="old error",
        refresh_candidates_table=lambda **kwargs: calls.append(kwargs),
        _show_freshness=lambda: calls.append("freshness"),
        _table_request_seq=9,
        _ranking_display_state="current",
        _local_stopping=False,
        _local_mode=False,
        _global_admission=None,
        quitting=False,
    )
    owner._periodic_candidates_received = MainWindow._periodic_candidates_received.__get__(owner)
    owner._receive_market_selection_stamp = MainWindow._receive_market_selection_stamp.__get__(owner)
    owner._local_action_ready = lambda: MainWindow._local_action_ready(owner)
    return owner, calls


def table_payload(owner, *, run_id=20, receipt=2, prose=None):
    import json

    return {
        "forced": False,
        "unchanged": True,
        "columns": destinations_view.shown_columns(owner.candidate_columns, mining=False),
        "prose_context": prose or context(),
        "request_receipt": receipt,
        "market_selection_stamp": MARKET_STAMP,
        "ship_role_context_stamp": owner.engine.role_context_stamp(),
        "ranking_epoch": "current-epoch",
        "page": {
            "market_selection_stamp": MARKET_STAMP,
            "run": {"run_id": run_id},
            "ranking_state": "current",
            "ranking_epoch": "current-epoch",
            "ranking_snapshot_at": NOW.isoformat(),
        },
        "encoded_filter": json.dumps(owner._current_filter().as_dict(), ensure_ascii=False, sort_keys=True),
        "sort": owner.sort_spec,
        "limit": owner.row_limit,
        "reference": owner.engine.reference_system,
    }


@pytest.mark.parametrize("rejection", ["columns", "stamp", "context"])
def test_table_rejects_before_force_error_or_run_mutation(rejection):
    owner, _calls = table_owner()
    payload = table_payload(owner)
    if rejection == "columns":
        payload["columns"] = frozenset()
    elif rejection == "stamp":
        payload["page"]["market_selection_stamp"] = "old stamp"
    else:
        payload["prose_context"] = context("en")
    MainWindow._apply_table(owner, payload)
    assert owner._table_force
    assert owner._table_error == "old error"
    assert owner._table_quick == "old quick"
    assert owner._last_run == {"run_id": 20}
    assert not hasattr(owner, "_table_admitted_order")
    if rejection == "stamp":
        newer = market_selection.Snapshot({100: frozenset({200})}, revision=1).stamp
        owner._market_selection_stamp = newer
        stale = table_payload(owner)
        stale["market_selection_stamp"] = newer
        stale["page"]["market_selection_stamp"] = MARKET_STAMP
        assert not market_selection.accepts_stamp(MARKET_STAMP, newer)
        MainWindow._apply_table(owner, stale)
        assert owner._table_force and owner._table_error == "old error" and owner._table_quick == "old quick"
        assert owner._last_run == {"run_id": 20} and not hasattr(owner, "_table_admitted_order")


@pytest.mark.parametrize("failed", [False, True])
def test_table_rejects_an_old_page_before_success_or_error_changes_the_current_page(failed):
    owner, calls = table_owner()
    owner.page_index = 1
    payload = table_payload(owner, receipt=3)
    payload["offset"] = 0
    if failed:
        payload.pop("page")
        payload["error"] = "Synthetic previous-page failure"
    MainWindow._apply_table(owner, payload)
    assert owner._table_force and owner._table_error == "old error"
    assert owner._table_quick == "old quick" and owner._last_run == {"run_id": 20}
    assert calls == [] and not hasattr(owner, "_table_admitted_destination")


def test_table_admits_useful_poll_then_refuses_older_run_and_failure():
    owner, calls = table_owner()
    MainWindow._apply_table(owner, table_payload(owner, receipt=2))
    assert owner._table_admitted_order == 2
    assert owner._table_normal_admissions == 1
    assert calls == ["freshness"]  # Request 9 is pending, but useful reply 2 is admitted.
    old = table_payload(owner, run_id=19, receipt=3)
    old["ranking_epoch"] = "old-epoch"
    MainWindow._apply_table(owner, old)
    failure = table_payload(owner, receipt=1)
    failure.pop("page")
    failure["error"] = "late failure"
    MainWindow._apply_table(owner, failure)
    assert owner._table_admitted_order == 2
    assert owner._table_error == "old error"
    assert owner._table_normal_admissions == 1
    assert calls == ["freshness", 400]


def test_table_aba_receipts_are_effective_bounded_and_do_not_admit_old_runs():
    owner, calls = table_owner()
    MainWindow._apply_table(owner, table_payload(owner, receipt=5))
    owner.engine.reference_system = "Other"
    MainWindow._apply_table(owner, table_payload(owner, receipt=7))
    owner.engine.reference_system = "Synthetic"
    MainWindow._apply_table(owner, table_payload(owner, receipt=4))
    assert calls == ["freshness", "freshness"]
    assert owner._table_admitted_order == 7
    owner._table_request_seq = 100  # A newer pending poll alone is never a success receipt.
    MainWindow._apply_table(owner, table_payload(owner, receipt=6))
    assert calls == ["freshness"] * 3
    old_stamp = table_payload(owner, run_id=21, receipt=8)
    old_stamp["page"]["market_selection_stamp"] = "old stamp"
    MainWindow._apply_table(owner, old_stamp)
    assert owner._table_admitted_order == 6
    MainWindow._apply_table(owner, table_payload(owner, run_id=21, receipt=8))
    for number in range(33):
        owner.engine.reference_system = f"Destination {number}"
        MainWindow._apply_table(owner, table_payload(owner, run_id=21, receipt=number + 9))
    assert len(owner._table_admissions) == 32
    owner.engine.reference_system = "Synthetic"
    last_order, last_calls = owner._table_admitted_order, list(calls)
    stale = table_payload(owner, run_id=20, receipt=1000)
    stale["ranking_epoch"] = "old-epoch"
    MainWindow._apply_table(owner, stale)
    assert owner._table_admitted_order == last_order and calls == [*last_calls, 400]
    assert owner._table_force and owner._table_error == "old error" and owner._table_quick == "old quick"


def sheet_owner():
    calls = []
    advice_calls = []
    observed_calls = []
    physical_calls = []
    key = (True, None, None, (), (100, "Synthetic"), context().key, False)
    owner = SimpleNamespace(
        engine=SimpleNamespace(ranking_epoch_matches=lambda value: value == "current-epoch"),
        main=SimpleNamespace(bgs_goal_ui=None, _market_strict_verification_required=False),
        _guide_key=lambda: key,
        _document_navigation=0,
        _market_selection_stamp=MARKET_STAMP,
        _loading=None,
        _loading_seq=0,
        _guide_seq=9,
        _guide_admitted_key=(key, 0),
        _guide_admitted_seq=5,
        _market_refresh_local=False,
        _cache_active_key=None,
        _cache_activation=None,
        _cache_failed_presentation=None,
        _history_guide_preview=None,
        _physical_guide_failed=False,
        _cache_commands_current=False,
        _cache_guide_pending=None,
        _documents={},
        _retire_mining_quotes=Mock(),
        here_line=SimpleNamespace(setText=lambda _text: None),
        _position="kept",
        _end_loading=lambda: calls.append("end"),
        _show_facet=lambda facet, *_args: calls.append(facet),
        _apply_banner=lambda *args: calls.append("banner"),
        _show_acquisition_advice=advice_calls.append,
        advice_calls=advice_calls,
        refresh_observed_banner=lambda: observed_calls.append("paint"),
        observed_calls=observed_calls,
        _receive_failed_physical=physical_calls.append,
        physical_calls=physical_calls,
    )
    owner._visible_data_admission = SystemSheet._visible_data_admission.__get__(owner)
    return owner, calls, key


def test_sheet_admission_does_not_starve_and_keeps_loading_navigation_guard():
    owner, calls, key = sheet_owner()
    payload = {"key": key, "seq": 4, "reference_navigation": 0, "error": "synthetic", "ranking_epoch": "current-epoch"}
    SystemSheet._apply_guide(owner, payload)
    assert calls == [] and owner._position == "kept"
    owner._retire_mining_quotes.assert_not_called()
    assert owner.advice_calls == []
    assert owner.observed_calls == []
    assert owner.physical_calls == []
    payload["seq"] = 6
    owner._loading, owner._loading_seq = (100, "Synthetic"), 7
    SystemSheet._apply_guide(owner, payload)
    assert calls == [] and owner._guide_admitted_seq == 5
    assert owner.advice_calls == []
    assert owner.observed_calls == []
    assert owner.physical_calls == []
    owner._loading = None
    SystemSheet._apply_guide(owner, payload)
    assert calls == ["end", "todo", "mining", "rules", "banner"]
    owner._retire_mining_quotes.assert_called_once_with(expired=True)
    assert owner.advice_calls == [None]
    assert owner.observed_calls == ["paint"]
    assert owner._guide_admitted_seq == 6  # Native request 9 alone is no reason to discard this reply.
    assert len(owner.physical_calls) == 1 and owner.physical_calls[0] is payload


def test_sheet_rejects_evaluation_with_no_received_date_before_paint():
    owner, calls, key = sheet_owner()
    payload = {
        "key": key,
        "seq": 6,
        "reference_navigation": 0,
        "market_selection_stamp": MARKET_STAMP,
        "ranking_epoch": "current-epoch",
        "candidate": {"system_address": 100},
    }
    SystemSheet._apply_guide(owner, payload)
    assert calls == ["end", "todo", "mining", "rules", "banner"]
    assert owner.physical_calls[-1]["error"] == "Date de l'évaluation locale indisponible"


def test_sheet_aba_remembers_each_admitted_key_and_bounds_only_evicted_receipts():
    owner, calls, first_key = sheet_owner()
    current = list(first_key)
    owner._guide_key = lambda: tuple(current)

    def reply(seq):
        return {
            "key": tuple(current),
            "seq": seq,
            "reference_navigation": 0,
            "market_selection_stamp": MARKET_STAMP,
            "error": "Synthetic correlated failure",
            "ranking_epoch": "current-epoch",
        }

    first_old = reply(4)
    SystemSheet._apply_guide(owner, reply(5))
    assert owner.advice_calls == [None]
    assert len(owner.observed_calls) == 1
    assert [(item["key"], item["seq"]) for item in owner.physical_calls] == [(first_key, 5)]
    current[3] = ("other",)
    SystemSheet._apply_guide(owner, reply(7))
    assert owner.advice_calls == [None, None]
    assert len(owner.observed_calls) == 2
    assert len(owner.physical_calls) == 2 and owner.physical_calls[-1]["key"] == tuple(current)
    current[3] = ()
    before = list(calls)
    advice_before = list(owner.advice_calls)
    physical_before = list(owner.physical_calls)
    SystemSheet._apply_guide(owner, first_old)
    assert calls == before and owner._guide_admitted_seq == 7
    assert owner.advice_calls == advice_before
    assert len(owner.observed_calls) == len(advice_before)
    assert owner.physical_calls == physical_before
    owner._guide_seq = 100
    SystemSheet._apply_guide(owner, reply(6))
    assert calls[len(before) :] == ["end", "todo", "mining", "rules", "banner"] and owner._guide_admitted_seq == 6
    assert owner.advice_calls == advice_before + [None]
    assert len(owner.observed_calls) == len(owner.advice_calls)
    assert len(owner.physical_calls) == len(physical_before) + 1
    assert (owner.physical_calls[-1]["key"], owner.physical_calls[-1]["seq"]) == (tuple(current), 6)
    for number in range(33):
        current[3] = (f"Different {number}",)
        SystemSheet._apply_guide(owner, reply(number + 8))
    assert len(owner._guide_admissions) == 32
    assert owner._guide_evicted_seq >= 6
    assert len(owner.physical_calls) == 36
    current[3] = ()
    before = list(calls)
    advice_before = list(owner.advice_calls)
    physical_before = list(owner.physical_calls)
    SystemSheet._apply_guide(owner, first_old)
    assert calls == before and owner._guide_admitted_seq == 40
    assert owner.advice_calls == advice_before
    assert owner.physical_calls == physical_before
    SystemSheet._apply_guide(owner, reply(owner._guide_evicted_seq))
    assert calls == before and owner._guide_admitted_seq == 40
    assert owner.advice_calls == advice_before
    assert owner.physical_calls == physical_before
    SystemSheet._apply_guide(owner, reply(101))
    assert calls[len(before) :] == ["end", "todo", "mining", "rules", "banner"] and owner._guide_admitted_seq == 101
    assert owner.advice_calls == advice_before + [None]
    assert len(owner.observed_calls) == len(owner.advice_calls)
    assert len(owner.physical_calls) == len(physical_before) + 1
    assert (owner.physical_calls[-1]["key"], owner.physical_calls[-1]["seq"]) == (tuple(current), 101)


@pytest.mark.parametrize("old_fact", ["stamp", "navigation"])
def test_sheet_rejects_correlated_old_error_before_loading_or_error_changes(old_fact):
    owner, calls, key = sheet_owner()
    payload = {
        "key": key,
        "seq": 6,
        "reference_navigation": 0,
        "market_selection_stamp": MARKET_STAMP,
        "error": "synthetic old failure",
        "ranking_epoch": "current-epoch",
    }
    payload["market_selection_stamp" if old_fact == "stamp" else "reference_navigation"] = (
        "old stamp" if old_fact == "stamp" else -1
    )
    SystemSheet._apply_guide(owner, payload)
    assert calls == [] and owner._position == "kept" and owner._guide_admitted_seq == 5
    assert owner.advice_calls == []
    assert owner.physical_calls == []
    if old_fact == "stamp":
        owner._market_selection_stamp = market_selection.Snapshot({100: frozenset({200})}, revision=1).stamp
        payload["market_selection_stamp"] = MARKET_STAMP
        SystemSheet._apply_guide(owner, payload)
        assert calls == [] and owner._position == "kept" and owner._guide_admitted_seq == 5
        assert owner.advice_calls == [] and owner.physical_calls == []


def test_freshness_keeps_selection_context_and_two_error_causes_distinct():
    prose = context()
    params = metadata(prose)
    params[market_selection.PARAMETER] = "old stamp"
    params["prose_language"] = "en"
    run = {"parameters": params, "generated_at": NOW.isoformat(), "candidate_count": 4}
    result = present.ranking_freshness(
        run,
        NOW,
        power=None,
        activities=(),
        methods=(),
        pad=None,
        prose=prose,
        selection_stamp=MARKET_STAMP,
        error="synthetic read",
        job_state={
            "available": True,
            "requested": "terms",
            "running": False,
            "last_status": "erreur",
            "last_finished_at": NOW.isoformat(),
            "last_summary": "synthetic calculation",
        },
    )
    assert "choix de marché" in result["text"]
    assert "libellés" in result["text"]
    assert "Le prochain recalcul du classement global appliquera ce choix." in result["tip"]
    assert "calcul et lecture en erreur" in result["text"]
    assert "recalcul demandé" in result["text"] and "en cours" not in result["text"]
    assert "synthetic read" in result["tip"] and "synthetic calculation" in result["tip"]


def test_freshness_keeps_the_existing_configuration_off_explanation():
    result = present.ranking_freshness(
        None,
        NOW,
        power=None,
        activities=(),
        methods=(),
        pad=None,
        prose=context(),
        job_state={"jobs_enabled": False, "available": False},
    )
    assert "recalcul indisponible" in result["text"]
    assert result["tip"].endswith(present.JOBS_OFF_TEXT)
    assert "en cours" not in result["text"]


def test_initial_freshness_does_not_infer_disabled_from_an_undeclared_job():
    result = present.ranking_freshness(
        None,
        NOW,
        power=None,
        activities=(),
        methods=(),
        pad=None,
        prose=context(),
        job_state={"jobs_enabled": True, "available": False, "declared": False},
    )
    assert result["text"] == "aucun classement calculé"
    declared = present.ranking_freshness(
        None,
        NOW,
        power=None,
        activities=(),
        methods=(),
        pad=None,
        prose=context(),
        job_state={"jobs_enabled": True, "available": False, "declared": True},
    )
    assert "recalcul indisponible" in declared["text"]


def test_click_reports_native_request_before_start_and_preserves_a_request_during_the_job():
    from unittest.mock import patch

    # No Engine/MainWindow constructor is used; the real local scheduler owns
    # requested/running/finished facts, with a fixed clock before its creation.
    engine = AppEngine.__new__(AppEngine)
    engine.settings = SimpleNamespace(jobs_enabled=True)
    engine.scheduler = Scheduler(clock=lambda: NOW)
    readings = []

    def show():
        state = engine.ranking_job_state()
        freshness = present.ranking_freshness(
            None,
            NOW,
            power=None,
            activities=(),
            methods=(),
            pad=None,
            prose=context(),
            job_state=state,
        )
        readings.append((state, freshness))

    def compute():
        show()
        engine.request("candidates", trigger="during")
        return "Synthetic success"

    job = engine.scheduler.add(Job("candidates", "Synthetic", compute))
    owner = SimpleNamespace(engine=engine, _show_freshness=show, _show_empty=lambda: None)
    MainWindow.recompute_destinations(owner)
    assert readings[-1][0]["requested"] == "manuel" and not readings[-1][0]["running"]
    with patch.object(engine, "request", side_effect=AssertionError("Duplicate ranking request")):
        MainWindow.recompute_destinations(owner)
    assert "recalcul demandé" in readings[-1][1]["text"] and "en cours" not in readings[-1][1]["text"]
    assert engine.scheduler.run_job(job) == "ok"
    assert readings[-1][0]["running"] and "recalcul en cours" in readings[-1][1]["text"]
    show()
    assert readings[-1][0]["requested"] == "during" and not readings[-1][0]["running"]
    assert "recalcul demandé" in readings[-1][1]["text"]


def test_rate_reference_uses_facts_without_parsing_stored_label():
    candidate = {
        "system_factor_max": 1.5,
        "system_factor_max_label": "opaque custom",
        "evidence": {"rate_reference": {"targets": ["Synthetic Power"], "ssp": "standard", "bfp": "standard"}},
    }
    assert "Synthetic Power" in present.rate_reference_line(candidate)
    assert "opaque custom" not in present.rate_reference_line(candidate)


def test_guide_uses_one_native_evaluation_then_two_projections_outside_the_marker(conn, settings, monkeypatch):
    rules = load_rules()
    prose = context("en", "fr")
    seen = []

    def evaluate(*args, **kwargs):
        seen.append(("evaluate", rank_prose.is_structured()))
        return candidates.Candidate(
            100,
            "Opaque Name",
            reasons=[rank_prose.text("corps inconnu")],
            evidence={"site_display": {"kind": "missing", "body_class": None}},
        )

    original_build = sheet.build

    def build(connection, candidate, *args, **kwargs):
        seen.append(("build", rank_prose.is_structured()))
        assert candidate.status == "à vérifier"
        assert candidate.reasons == ["corps inconnu"]
        assert "site_display" not in candidate.evidence
        return original_build(connection, candidate, *args, **kwargs)

    monkeypatch.setattr(candidates, "evaluate_one", evaluate)
    monkeypatch.setattr(sheet, "build", build)
    guide = views.guide_view(conn, settings, rules, 100, "Opaque Name", NOW, prose=prose)
    assert seen == [("evaluate", True), ("build", False)]
    assert "FICHE D'ESSAI" in guide["text"]
    assert guide["candidate"]["status"] == "à vérifier"
    assert guide["candidate"]["reasons"] == [prose.lang.tr("corps inconnu")]
    assert guide["candidate"]["evidence"]["site_display"]["kind"] == "missing"
    assert not rank_prose.is_structured()
    assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0


def test_guide_keeps_captured_terms_through_the_native_document_and_restores_caller(conn, settings, monkeypatch):
    rules = load_rules()
    received = []
    original_build = sheet.build

    def evaluate(*args, **kwargs):
        received.append(("evaluate", terms.current(), rank_prose.is_structured()))
        return candidates.Candidate(100, "Synthetic", powerplay_state="Fortified")

    def build(*args, **kwargs):
        received.append(("build", terms.current(), rank_prose.is_structured()))
        return original_build(*args, **kwargs)

    monkeypatch.setattr(candidates, "evaluate_one", evaluate)
    monkeypatch.setattr(sheet, "build", build)
    terms.install("en")
    result = views.guide_view(conn, settings, rules, 100, "Synthetic", NOW, prose=context("fr", "fr"))
    assert received == [("evaluate", "fr", True), ("build", "fr", False)]
    assert result["candidate"]["powerplay_state"] == "Fortified"
    assert terms.current() == "en" and not rank_prose.is_structured()


def pending_table_owner():
    owner, calls = table_owner()
    row = {"system_address": 100, "system_name": "Synthetic", "powerplay_state": "Fortified", "status": "recommandable"}
    owner.engine.market_selection_stamp = lambda: MARKET_STAMP
    owner.engine.latest_run = lambda: (20, NOW.isoformat())
    owner.engine.candidates_page = lambda *args, **kwargs: {
        "market_selection_stamp": MARKET_STAMP,
        "run": {"run_id": 20},
        "rows": [row],
        "ranking_state": "current",
        "ranking_epoch": "current-epoch",
        "ranking_snapshot_at": NOW.isoformat(),
    }
    owner.engine.clock = lambda: NOW
    owner.engine.reference_info = lambda: {}
    owner.engine.known_systems = lambda: 1
    owner.rules = load_rules()
    owner._table_cells, owner._table_tips = "old cells", "old tips"
    return owner, calls, row


def test_table_opt_in_defers_native_global_projection_to_current_ui_admission(monkeypatch):
    owner, calls, row = pending_table_owner()
    captured = context()
    expected_cells = present.candidate_row(row, NOW, visible_columns=owner.candidate_columns)
    seen = []
    original_cell, original_tip = present.candidate_row, present.candidate_tooltips
    receiver_thread = threading.get_ident()

    def cells(*args, **kwargs):
        seen.append(("cells", threading.get_ident(), i18n.current(), terms.current()))
        return original_cell(*args, **kwargs)

    def tips(*args, **kwargs):
        seen.append(("tips", threading.get_ident(), i18n.current(), terms.current()))
        return original_tip(*args, **kwargs)

    monkeypatch.setattr(present, "candidate_row", cells)
    monkeypatch.setattr(present, "candidate_tooltips", tips)
    i18n.install("en")
    terms.install("en")
    with ThreadPoolExecutor(max_workers=1) as worker:
        payload = worker.submit(
            MainWindow._compute_table,
            owner,
            owner._current_filter(),
            owner.sort_spec,
            50,
            False,
            owner.candidate_columns,
            prose=captured,
            receipt=2,
        ).result(5)
    assert payload["projection_pending"] and payload["moment"] == NOW
    assert "cells" not in payload and "tooltips" not in payload and seen == []
    i18n.install("fr")
    terms.install("fr")
    owner.table_signature = (
        (20, None),
        payload["encoded_filter"],
        present.encode_sort(owner.sort_spec),
        50,
        0,
        None,
        "Synthetic",
        MARKET_STAMP,
        owner.candidate_columns,
        captured.key,
        owner.engine.role_context_stamp(),
        "current-epoch",
        "current",
        NOW.isoformat(),
        None,
        None,
    )
    MainWindow._apply_table(owner, payload)
    assert seen == [("cells", receiver_thread, "fr", "fr"), ("tips", receiver_thread, "fr", "fr")]
    assert original_cell(row, NOW, visible_columns=owner.candidate_columns) == expected_cells
    assert owner._table_admitted_order == 2 and calls == ["freshness"]


def test_table_legacy_projection_keeps_native_eager_payload_and_helper_order(monkeypatch):
    owner, _calls, row = pending_table_owner()
    seen = []
    original_cell = present.candidate_row

    def cells(*args, **kwargs):
        seen.append("cells")
        return original_cell(*args, **kwargs)

    monkeypatch.setattr(present, "candidate_row", cells)
    monkeypatch.setattr(present, "candidate_tooltips", lambda *args, **kwargs: seen.append("tips") or [])
    owner.engine.reference_info = lambda: seen.append("reference") or {}
    payload = MainWindow._compute_table(
        owner,
        owner._current_filter(),
        owner.sort_spec,
        50,
        False,
        owner.candidate_columns,
    )
    assert "projection_pending" not in payload and "moment" not in payload
    assert payload["cells"] == [original_cell(row, NOW, visible_columns=owner.candidate_columns)]
    assert payload["tooltips"] == [[]] and seen == ["cells", "tips", "reference"]


def test_table_does_not_show_a_photo_without_its_capture_date():
    owner, _calls, row = pending_table_owner()
    owner.engine.candidates_page = lambda *args, **kwargs: {
        "market_selection_stamp": MARKET_STAMP,
        "ranking_state": "dated",
        "ranking_epoch": "current-epoch",
        "rows": [row],
        "run": {"run_id": 20},
    }
    payload = MainWindow._compute_table(
        owner, owner._current_filter(), owner.sort_spec, 50, False, owner.candidate_columns, receipt=2
    )
    assert payload["page"]["ranking_state"] == "unavailable"
    assert payload["rows"] == [] and payload["page"]["run"] is None


def test_same_received_table_clears_a_previous_read_error():
    owner, calls, _row = pending_table_owner()
    payload = MainWindow._compute_table(
        owner, owner._current_filter(), owner.sort_spec, 50, False, owner.candidate_columns, prose=context(), receipt=2
    )
    owner._ranking_display_state = "dated"
    owner._table_error = "Synthetic read error"
    owner.table_signature = (
        (20, None),
        payload["encoded_filter"],
        present.encode_sort(owner.sort_spec),
        50,
        0,
        None,
        "Synthetic",
        MARKET_STAMP,
        owner.candidate_columns,
        context().key,
        owner.engine.role_context_stamp(),
        "current-epoch",
        "current",
        NOW.isoformat(),
        None,
        None,
    )
    MainWindow._apply_table(owner, payload)
    assert owner._table_error is None and owner._ranking_display_state == "current"
    assert owner._ranking_snapshot_at == NOW.isoformat() and calls == ["freshness"]


@pytest.mark.parametrize("failure", ["stale_context", "projection_error", "tooltip_error"])
def test_table_pending_projection_does_not_mutate_force_admission_or_old_cells_on_refusal(monkeypatch, failure):
    owner, calls, _row = pending_table_owner()
    payload = MainWindow._compute_table(
        owner,
        owner._current_filter(),
        owner.sort_spec,
        50,
        True,
        owner.candidate_columns,
        prose=context(),
        receipt=2,
    )
    seen = []

    def rejected(*args, **kwargs):
        seen.append("projection")
        raise RuntimeError("Synthetic projection failure")

    if failure == "tooltip_error":
        monkeypatch.setattr(present, "candidate_tooltips", rejected)
    else:
        monkeypatch.setattr(present, "candidate_row", rejected)
    if failure == "stale_context":
        i18n.install("en")
    MainWindow._apply_table(owner, payload)
    assert owner._table_force and owner._table_cells == "old cells" and owner._table_tips == "old tips"
    assert owner._table_quick == "old quick" and owner._last_run == {"run_id": 20}
    assert not hasattr(owner, "_table_admissions") and not hasattr(owner, "_table_admitted_order")
    assert "cells" not in payload and "tooltips" not in payload and payload["projection_pending"]
    if failure == "stale_context":
        assert not seen and owner._table_error == "old error"
    else:
        assert seen == ["projection"] and owner._table_error == "Synthetic projection failure"
        assert calls == ["freshness"]


@pytest.mark.parametrize("command", ["candidates", "sheet"])
@pytest.mark.parametrize("source", ["bundled", "custom", "replaced"])
def test_cli_observes_actual_rules_hook_once_and_keeps_output_canonical(
    command,
    source,
    conn,
    settings,
    tmp_path,
    monkeypatch,
    capsys,
):
    import datetime as datetime_module

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW if tz is not None else NOW.replace(tzinfo=None)

    if source == "custom":
        rules_path = tmp_path / "synthetic_rules.toml"
        public_rules = Path(__file__).resolve().parents[1] / "src/emerit/data/game_rules.toml"
        rules_path.write_bytes(public_rules.read_bytes())
        settings = replace(settings, rules_file=rules_path)
    settings = replace(settings, offline_mode=True)
    seen = []
    original_rules = cli._rules

    def actual_rules(configured):
        seen.append("load")
        loaded = original_rules(configured)
        return replace(loaded) if source == "replaced" else loaded

    def evaluated(connection, *args, **kwargs):
        rules = args[3] if command == "sheet" else args[1]
        receipt = rank_prose.rules_source_for(rules)
        seen.append(("evaluate", rank_prose.is_structured(), None if receipt is None else receipt.bundled))
        candidate = candidates.Candidate(
            100,
            "Opaque Name",
            reasons=[rank_prose.text("corps inconnu")],
            evidence={"site_display": {"kind": "missing", "body_class": None}} if rank_prose.is_structured() else {},
        )
        if command == "candidates":
            candidate.evidence["market_selection"] = {"stamp": kwargs["selection"].stamp}
            role = candidates.ranking_role_fingerprint(kwargs["role_snapshot"])
            if role is not None:
                candidate.evidence["role_fingerprint"] = role
        return candidate if command == "sheet" else [candidate]

    monkeypatch.setattr(datetime_module, "datetime", FixedDateTime)
    monkeypatch.setattr(candidates, "now_iso", lambda: NOW.isoformat())
    monkeypatch.setattr(cli, "_rules", actual_rules)
    if command == "sheet":
        monkeypatch.setattr(trials, "ensure_derived", lambda *args: None)
    monkeypatch.setattr(cli, "_open_database", lambda config: db.connect(config.db_path))
    monkeypatch.setattr(cli, "_resolve_address", lambda *args: 100)
    monkeypatch.setattr(candidates, "evaluate_one" if command == "sheet" else "generate", evaluated)
    i18n.install("en")
    if command == "sheet":
        code = cli.cmd_sheet(settings, "Opaque Name", True)
    else:
        code = cli.cmd_candidates(settings, 1, True, True)
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    row = payload["candidate"] if command == "sheet" else payload[0]
    assert row["status"] == "à vérifier" and "site_display" not in row["evidence"]
    assert row["reasons"] == ["corps inconnu"]
    assert seen == ["load", ("evaluate", False, None)]
    assert not rank_prose.is_structured()
    assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
    if command == "candidates":
        parameters = json.loads(conn.execute("SELECT parameters FROM candidate_runs").fetchone()[0])
        assert parameters["prose_language"] == "fr" and parameters["prose_version"] == 1
