# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Selection changes stay coherent across local plans, command output and sheet refreshes."""

from __future__ import annotations

import copy
import datetime
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

from emerit import candidates, cli, i18n, market_selection, share, strategy, trials
from emerit.app import present
from emerit.app.engine import AppEngine
from emerit.app.system_sheet import SystemSheet
from emerit.msg import Msg
from emerit.records import MarketItem
from emerit.storage import db, repo
from tests.test_candidates import _res, _ring, _station, _system
from tests.test_ground_navigation import NAMES, OTHER, A, B, window  # noqa: F401
from tests.test_market_selection import NOW, RATED_RULES, _choose, market_world  # noqa: F401
from tests.test_market_selection_engine import engine  # noqa: F401
from tests.test_market_selection_privacy import RACE, _candidate, _race, private_views  # noqa: F401
from tests.test_strategy import RULES


def _card():
    return strategy.Card(
        key="integration",
        section="acquire_now",
        address=RACE,
        name="Public Race",
        severity="high",
        priority=1,
        headline=Msg("Public fact"),
        actions=[Msg("Public instruction")],
        need_merits=1000,
        effort_activity="acquisition",
    )


@pytest.mark.parametrize("code", ["fr", "en"])
def test_stale_candidate_plan_is_withheld_until_a_current_run_exists(conn, code):
    _candidate(conn, changed=False)
    first_id = repo.latest_candidate_run(conn)["run_id"]
    before = _card()
    strategy._add_effort_hours(conn, [before], RULES, admitted_ranking_run=first_id)
    assert before.private_actions and before.raw["effort"] > 0
    _choose(conn, RACE, {6001})
    after = _card()
    strategy._add_effort_hours(conn, [after], RULES, admitted_ranking_run=first_id)
    assert strategy.public_actions(before) == strategy.public_actions(after)
    lang = i18n.lang(code)
    assert share.card_message(before.as_dict(), now=NOW, lang=lang) == share.card_message(
        after.as_dict(), now=NOW, lang=lang
    )
    assert not after.private_actions
    assert "effort" not in after.raw
    assert all(metric.key != "effort" for metric in after.metrics)
    _candidate(conn, changed=True)
    current_id = repo.latest_candidate_run(conn)["run_id"]
    assert current_id != first_id
    current = _card()
    strategy._add_effort_hours(conn, [current], RULES, admitted_ranking_run=current_id)
    assert current.private_actions and current.raw["effort"] > 0
    assert current.private_actions != before.private_actions
    assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0


def test_late_dashboard_cannot_restore_an_old_private_plan(settings, conn, tmp_path, monkeypatch):
    from emerit import collector
    from emerit.app import engine as engine_module
    from emerit.app import live as live_module
    from tests.test_ship_role_candidates import custom, stored

    class FixedDateTime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

    for module in (collector, engine_module, live_module, repo):
        if hasattr(module, "datetime"):
            monkeypatch.setattr(module, "datetime", FixedDateTime)
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.isoformat())
    monkeypatch.setattr(candidates, "now_iso", lambda: NOW.isoformat())

    # Real native ranking and source/context admission, built on a temporary
    # public-rule variant with a bounded synthetic mining rate.
    source_rules = Path(candidates.__file__).parent / "data" / "game_rules.toml"
    text = source_rules.read_text(encoding="utf-8")
    assert text.count("[score.tons_per_hour]\n") == 1
    configured_rules = tmp_path / "synthetic_rules.toml"
    configured_rules.write_text(
        text.replace("[score.tons_per_hour]\n", "[score.tons_per_hour]\nasteroid = 45.0\n", 1), encoding="utf-8"
    )
    support = 503
    conn.execute("BEGIN IMMEDIATE")
    _system(conn, support, "Synthetic Support", "Arissa Lavigny-Duval", "Fortified")
    _system(conn, RACE, "Public Race", None, "Unoccupied", x=17.0)
    _res(conn, RACE, "res_high", "synthetic", 1)
    _ring(conn, support, "Synthetic Support", 3, "Support 3", [("Support 3 A Ring", "eRingClass_Icy")])
    repo.upsert_ring_signals(
        conn, support, "Synthetic Support", 3, "Support 3 A Ring", {"tritium": 1}, NOW.isoformat(), "synthetic"
    )
    _station(conn, 6001, RACE, "Personal Buyer A", "L")
    repo.record_market_observations(
        conn, 6001, NOW.isoformat(), None, "synthetic", [MarketItem("tritium", 100_000, 0, 9000, 0)], None
    )
    repo.set_chosen_activities(conn, {"sell_mined_resources"})
    conn.execute("COMMIT")
    stored(
        conn,
        laser_mining=custom("laser_mining", 128, "M", methods=("laser",), loaded=20, empty=30, reference=128),
    )
    calibrate = candidates.scoring.calibrate

    def with_synthetic_route_timings(*args, **kwargs):
        measured = calibrate(*args, **kwargs)
        timings = replace(measured.loops, jump_seconds=(45.0, 1), stop_seconds=(120.0, 1))
        return replace(measured, loops=timings)

    monkeypatch.setattr(candidates.scoring, "calibrate", with_synthetic_route_timings)
    configured = replace(settings, jobs_enabled=False, offline_mode=True, rules_file=configured_rules)
    app_engine = AppEngine(configured, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    try:
        app_engine.set_activities(frozenset({"sell_mined_resources"}))
        app_engine._job_role_context()
        app_engine._job_candidates()
        publication = app_engine._ranking_publication
        assert (
            publication is not None
            and publication.current
            and app_engine.ranking_still_current(app_engine.ranking_epoch())
        )
        run_id = publication.proof.run_id
        row = conn.execute(
            "SELECT json_extract(evidence, '$.pp_activity'), json_extract(evidence, '$.merits_per_hour_est'), "
            "json_extract(evidence, '$.acquisition_source.name'), "
            "json_extract(evidence, '$.mining_basket_receipt.state') FROM candidates WHERE run_id=? AND system_address=?",
            (run_id, RACE),
        ).fetchone()
        assert row is not None and row[0] == "acquisition" and row[1] > 0 and row[2] == "Synthetic Support"
        assert row[3] == "not_historical"
        entered, release = threading.Event(), threading.Event()
        builds = []

        def build(connection, actual_rules, _prefs, _now, **kwargs):
            displayed = _card()
            selection = kwargs.get("selection") or market_selection.load(connection)
            admitted = kwargs.get("admitted_ranking_run")
            strategy._add_effort_hours(
                connection, [displayed], actual_rules, selection=selection, admitted_ranking_run=admitted
            )
            bgs = {"key": "bgs", "kind": "bgs", "actions": [Msg("Independent BGS instruction")]}
            builds.append((admitted, bool(displayed.private_actions)))
            if admitted is not None:
                assert admitted == run_id and displayed.private_actions and displayed.raw["effort"] > 0
                entered.set()
                assert release.wait(5)
            else:
                assert not displayed.private_actions and "effort" not in displayed.raw
            return {
                "sections": [{"key": "acquire_now", "cards": [displayed.as_dict(), bgs]}],
                "market_selection_stamp": selection.stamp,
            }

        monkeypatch.setattr(strategy, "build", build)
        with ThreadPoolExecutor(max_workers=1) as pool:
            delayed = pool.submit(app_engine.strategy)
            try:
                assert entered.wait(5)
                app_engine.set_markets_excluded(RACE, {6001})
            finally:
                release.set()
            try:
                result = delayed.result(5)
            except candidates.CandidateSelectionChanged:
                result = None
        assert builds == [(None, False), (run_id, True)]
        if result is not None:
            assert result["ranking_state"] == "unavailable"
            cards = [card for section in result["sections"] for card in section["cards"]]
            assert not any(card.get("private_actions") for card in cards)
            assert all("effort" not in card.get("raw", {}) for card in cards)
            assert any(
                card.get("kind") == "bgs" and card["actions"][0].template == "Independent BGS instruction"
                for card in cards
            )
        cached = app_engine._strategy_view or {}
        assert not any(
            card.get("private_actions") for section in cached.get("sections", []) for card in section["cards"]
        )
        assert app_engine._strategy_at is None
        assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
    finally:
        app_engine.stop()


def test_cli_sheet_uses_one_snapshot_across_candidate_and_buyers(
    market_world,  # noqa: F811
    settings,
    monkeypatch,
    capsys,  # noqa: F811
):
    class FixedDateTime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW if tz is not None else NOW.replace(tzinfo=None)

    original = candidates.evaluate_one

    def evaluate_then_change(*args, **kwargs):
        result = original(*args, **kwargs)
        _choose(market_world, 100, {1001})
        return result

    monkeypatch.setattr(datetime, "datetime", FixedDateTime)
    monkeypatch.setattr(cli, "_open_database", lambda _settings: db.connect(settings.db_path))
    monkeypatch.setattr(cli, "_rules", lambda _settings: RATED_RULES)
    monkeypatch.setattr(cli, "_resolve_address", lambda *_args: 100)
    monkeypatch.setattr(trials, "ensure_derived", lambda *_args: None)
    monkeypatch.setattr(candidates, "evaluate_one", evaluate_then_change)
    captured = market_selection.load(market_world)
    assert cli.cmd_sheet(settings, "Alpha", True) == 0
    document = json.loads(capsys.readouterr().out)
    assert document["candidate"]["best_station"] == "Alpha Port"
    assert document["candidate"]["evidence"]["market_selection"]["stamp"] == captured.stamp
    assert document["market_selection"]["stamp"] == captured.stamp
    assert any(buyer["station"] == "Alpha Port" for buyer in document["buyers"])
    assert market_selection.load(market_world).stamp != captured.stamp
    assert market_world.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0


@pytest.mark.parametrize("code", ["fr", "en"])
@pytest.mark.parametrize("owner", ["price", "score", "station", "status", None])
@pytest.mark.parametrize("pending", [False, True])
def test_restriction_has_one_visible_column_owner_without_changing_sort_values(code, owner, pending):
    i18n.install(code)
    try:
        row = {
            "system_address": 100,
            "system_name": "Synthetic",
            "status": "à vérifier",
            "best_sell_price": 1234,
            "merits_per_hour_est": 5678,
            "best_station": "Kept Buyer",
            "evidence": {"market_selection": {"ids": [1001], "names": ["Private Buyer"], "unknown_count": 0}},
            "market_selection_pending": pending,
        }
        original = copy.deepcopy(row)
        ordered = ["price", "score", "station", "status"]
        columns = frozenset(ordered[ordered.index(owner) :]) if owner else frozenset({"system"})
        values = present.candidate_row(row, NOW, visible_columns=columns)
        marker = i18n.tr("avant choix") if pending else i18n.tr("sans {0} marché").format(1)
        decorated = [key for key in present.COLUMN_KEYS if marker in values[present.COLUMN_INDEX[key]]]
        assert decorated == ([owner] if owner else [])
        assert row == original
    finally:
        i18n.install("fr")


def test_market_waiting_keeps_direct_hold_range_danger_and_ground_access():
    held = {"text": "Synthetic hold", "capacity": 100, "used": 100, "full": True}
    rigs = {"text": "Synthetic range danger", "tone": "danger"}
    access = object()
    captured = []
    owner = SimpleNamespace(
        _banner={
            "hold": held,
            "rigs": rigs,
            "rigs_ground": access,
            "sale": {"text": "Old sale"},
            "yield_text": "Old score",
        },
        _apply_banner=captured.append,
    )
    SystemSheet._show_market_waiting(owner, "Synthetic selection pending")
    assert captured[0]["hold"] is held
    assert captured[0]["rigs"] is rigs
    assert captured[0]["rigs_ground"] is access
    assert not captured[0].get("sale") and not captured[0].get("yield_text")


@pytest.mark.parametrize("code", ["fr", "en"])
def test_waiting_strategy_withdraws_private_targets_without_changing_public_payload(
    private_views,  # noqa: F811
    code,
):
    before, current = private_views
    saved = copy.deepcopy(before)
    waiting = strategy.without_personal_estimates(before, current["market_selection_stamp"])
    assert before == saved
    card = _race(waiting)
    assert not card["private_actions"] and "effort" not in card["raw"]
    target = next(target for target in waiting["targets"] if target["address"] == RACE)
    assert target["action"] == strategy.public_actions(card)[0]
    assert [(section["key"], [card["address"] for card in section["cards"]]) for section in waiting["sections"]] == [
        (section["key"], [card["address"] for card in section["cards"]]) for section in before["sections"]
    ]
    lang = i18n.lang(code)
    assert share.digest(waiting, "powerplay", NOW, lang=lang) == share.digest(before, "powerplay", NOW, lang=lang)


@pytest.mark.parametrize("context", ["here", "consulted", "local", "pinned"])
def test_selection_recalculates_locally_then_restores_the_sheet_permission(window, monkeypatch, context):  # noqa: F811
    if context != "here":
        window.open_system(A, NAMES[A], allow_enrichment=context != "local")
    if context == "pinned":
        window.pins.pin(A, NAMES[A], "todo")
    owner = window.here if context == "here" else window.consulted
    if context == "local":
        owner.open_ground(A, NAMES[A], OTHER)
    previous_history = list(window.history)
    previous_route = window.engine.route()
    window.enrichment_calls.clear()
    window.engine.unsubscribe(window.listener)
    handle = window.engine.set_markets_excluded(A, {1001})
    assert handle.committed and handle.done.is_set()
    held = []
    original_request = window._request_view

    def request(name, compute, apply):
        if name == owner._view("guide"):
            held.append((compute, apply))
        else:
            original_request(name, compute, apply)

    monkeypatch.setattr(window, "_request_view", request)
    owner.market_selection_changed(handle.selection_receipt["selection"])
    assert len(held) == 1 and owner._market_refresh_local
    compute, apply = held.pop()
    local = compute()
    assert "error" not in local and local["key"][-1] is False
    assert local["market_selection_stamp"] == handle.selection_receipt["selection"]["stamp"]
    apply(local)
    assert not owner._market_refresh_local and not window.enrichment_calls
    assert owner.guide_allows_enrichment() is (context != "local")
    owner.refresh_guide()
    compute, apply = held.pop()
    following = compute()
    assert following["key"][-1] is (context != "local")
    apply(following)
    assert window.enrichment_calls == ([] if context == "local" else [A])
    assert window.engine.route() == previous_route and window.history == previous_history
    if context == "pinned":
        assert window.pins.model.is_pinned(A)
    connection = db.connect(window.engine.settings.db_path)
    try:
        assert connection.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
    finally:
        connection.close()


@pytest.mark.parametrize("new_rendered", [False, True])
@pytest.mark.parametrize("fails", [False, True])
def test_old_powerplay_reply_cannot_restore_a_document_after_selection_commit(
    window,  # noqa: F811
    monkeypatch,
    new_rendered,
    fails,
):
    owner = window.here
    held = []
    monkeypatch.setattr(window, "_request_view", lambda name, compute, apply: held.append((name, compute, apply)))

    def old_detail(_address, **_kwargs):
        if fails:
            raise RuntimeError("Synthetic old detail failure")
        return {"marker": "old personal plan", "market_selection_stamp": window.engine.market_selection_stamp()}

    monkeypatch.setattr(window.engine, "strategy_detail", old_detail)
    monkeypatch.setattr(owner, "_render_powerplay", lambda *_args: None)
    failures = []
    monkeypatch.setattr(owner.powerplay_panel, "show_waiting", failures.append)
    owner._powerplay_details.clear()
    owner._powerplay_pending = None
    owner._show_powerplay()
    _, compute, apply = next(item for item in held if item[0] == owner._view("here_powerplay"))
    try:
        old_reply = compute()
    except Exception as exc:  # noqa: BLE001 - mirror the worker's exception transport
        old_reply = exc
    window.engine.unsubscribe(window.listener)
    receipt = window.engine.set_markets_excluded(A, {1001}).selection_receipt
    window.on_engine_event("market_selection", receipt)
    if new_rendered:
        owner._powerplay_details[A] = {"marker": "current plan"}
        owner._powerplay_shown = A
        owner._powerplay_pending = None
    else:
        owner._powerplay_pending = A
    before = copy.deepcopy(owner._powerplay_details)
    pending = owner._powerplay_pending
    failures.clear()
    apply(old_reply)
    assert owner._powerplay_details == before
    assert owner._powerplay_pending == pending and not failures


def test_strategy_qt_withdraws_a_cached_plan_and_rejects_its_late_reply(
    private_views,  # noqa: F811
    window,  # noqa: F811
    monkeypatch,
):
    old, _current = private_views
    window._market_selection_stamp = old["market_selection_stamp"]
    page = window.strategy_page
    # This test exercises the Qt receipt and retained BGS/plan transition, not
    # the Engine's ranking admission. Its synthetic producer returns both the
    # ranked fixture and the independently constructed presentation fallback.
    independent = strategy.without_personal_estimates(old, old["market_selection_stamp"])
    independent["market_selection_pending"] = False
    epoch = window.engine.ranking_epoch()
    independent.update(ranking_state="unavailable", ranking_epoch=epoch)
    ranked = {
        **old,
        "ranking_state": "current",
        "ranking_epoch": epoch,
        "ranking_snapshot_at": NOW.isoformat(),
        "independent": independent,
    }
    held = []
    monkeypatch.setattr(window.engine, "strategy", lambda: ranked)
    monkeypatch.setattr(window, "_request_view", lambda name, compute, apply: held.append((name, compute, apply)))
    page.refresh(force=True)
    _, compute, apply = next(item for item in held if item[0] == "strategy")
    old_reply = compute()
    apply(old_reply)
    assert _race(page.view)["private_actions"]
    window.engine.unsubscribe(window.listener)
    receipt = window.engine.set_markets_excluded(A, {1001}).selection_receipt
    window.on_engine_event("market_selection", receipt)
    waiting = copy.deepcopy(page.view)
    assert waiting["market_selection_stamp"] == receipt["selection"]["stamp"]
    assert not _race(waiting)["private_actions"]
    assert all("Personal Buyer" not in str(target["action"]) for target in waiting["targets"])
    apply(old_reply)
    assert page.view == waiting


@pytest.mark.parametrize("second_address", [A, B])
def test_a_queued_old_receipt_cannot_lower_a_newer_main_thread_repair(
    window,  # noqa: F811
    monkeypatch,
    second_address,
):
    monkeypatch.setattr(window, "_request_view", lambda *_args: None)
    app = window.engine
    app.background_writes = True
    requests = []

    def request(*args, **_kwargs):
        requests.append(args)
        if len(requests) == 2:
            raise RuntimeError("Synthetic second post-commit callback failure")

    monkeypatch.setattr(app, "_request_safely", request)
    first = app.set_markets_excluded(A, {1001})
    assert first.done.wait(5) and first.committed and first.callback_error is None
    second = app.set_markets_excluded(second_address, {1002})
    assert second.done.wait(5) and second.committed and second.callback_error is not None
    assert first.error is second.error is None
    # The repair emits on the UI thread before previously queued background signals are delivered.
    app.request_market_selection_refresh(second_address)
    current = second.selection_receipt["selection"]["stamp"]
    assert window._market_selection_stamp == current
    QApplication.processEvents()
    assert window._market_selection_stamp == current
    assert all(owner._market_selection_stamp == current for owner in window.sheets)
    assert app.write_failure is None
    connection = db.connect(app.settings.db_path)
    try:
        selection = market_selection.load(connection)
        assert selection.stamp == current and selection.revision == 2
        assert selection.excluded(second_address) == frozenset({1002})
        if second_address != A:
            assert selection.excluded(A) == frozenset({1001})
        assert connection.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
    finally:
        connection.close()
