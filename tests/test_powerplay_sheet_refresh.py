# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Committed Powerplay readings replace visible cached details without a network action."""

from __future__ import annotations

import time
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from emerit.config import Settings
from emerit.observations import pp_observation_from_event
from emerit.powerplay import iso_utc
from emerit.storage import repo
from tests.test_sheet_loading import Held
from tests.test_tracking import HOME, LHS, LYR, NOW, _prefs, _prepare
from tests.test_tracking_view import _close


@pytest.fixture
def visible(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Any:
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication

    from emerit import collector, powerplay, trials
    from emerit.app import engine as engine_module
    from emerit.app import ground_qt, jobs, live, lock, markets_qt, present, qt, system_sheet, views
    from emerit.app.engine import AppEngine
    from emerit.journal import tailer

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)

    for module in (
        engine_module,
        ground_qt,
        jobs,
        live,
        lock,
        markets_qt,
        present,
        qt,
        system_sheet,
        views,
        tailer,
        collector,
        powerplay,
        trials,
    ):
        if hasattr(module, "datetime"):
            monkeypatch.setattr(module, "datetime", FrozenDateTime)
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.isoformat())
    seconds = [100.0]
    local_time = SimpleNamespace(monotonic=lambda: seconds[0], perf_counter=time.perf_counter)
    monkeypatch.setattr(qt, "time", local_time)
    monkeypatch.setattr(system_sheet, "time", local_time)
    _prepare(settings).close()
    app = QApplication.instance() or QApplication([])
    app.setFont(QFont("Segoe UI", 9))
    engine = AppEngine(
        replace(settings, jobs_enabled=False), clock=lambda: NOW, enable_journal=False, enable_eddn=False
    )
    monkeypatch.setattr(engine, "strategy_prefs", _prefs)
    engine._job_role_context()
    assert engine.role_snapshot() is not None
    window = qt.MainWindow(engine, engine.settings)
    window.timer.stop()
    window.open_system(LHS, None, facet="powerplay", allow_enrichment=False)
    try:
        yield app, engine, window, seconds
        conn = engine._read()
        try:
            assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
        finally:
            conn.close()
    finally:
        _close(app, engine, window)


@pytest.fixture
def remote_powerplay(visible, monkeypatch):
    _app, engine, window, seconds = visible
    moment = [NOW]
    monkeypatch.setattr(engine, "clock", lambda: moment[0])
    engine.live.feed_events(
        [{"event": "Location", "timestamp": iso_utc(NOW), "SystemAddress": HOME, "StarSystem": "Maison"}]
    )
    window.consulted.refresh_guide()
    assert window.consulted.guide_address == LHS
    calls = []
    original = engine.guide

    def guide(*args, **kwargs):
        calls.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(engine, "guide", guide)

    def advance(minutes=1):
        seconds[0] += 61 * minutes
        moment[0] += timedelta(minutes=minutes)
        window.refresh_periodic()

    return engine, window, advance, calls


@pytest.mark.parametrize("open_again", [False, True])
def test_remote_advice_keeps_its_date_until_mining_opens(remote_powerplay, open_again):
    _engine, window, advance, calls = remote_powerplay
    panel = window.consulted
    first = panel.evaluation_age.text()
    assert first
    for _ in range(10):
        advance()
    assert not calls and panel.evaluation_age.text() == first
    if open_again:
        window.open_system(LHS, None, facet="mining", allow_enrichment=False)
    else:
        panel.show_facet("mining")
    assert calls == [LHS]
    assert panel.evaluation_age.text() != first


def test_remote_advice_uses_new_market_evidence_even_at_the_same_timestamp(remote_powerplay):
    engine, window, advance, calls = remote_powerplay
    conn = engine._connection()
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO markets(market_id,system_name,first_seen_at,last_seen_at,last_source) VALUES(505,'Aster 42',?,?, 'eddn')",
            (iso_utc(NOW), iso_utc(NOW)),
        )
        conn.execute(
            "INSERT INTO market_observations(market_id,commodity,sell_price,observed_at,last_confirmed_at,source,change_kind) VALUES(505,'platinum',250000,?,?,'eddn','new')",
            (iso_utc(NOW), iso_utc(NOW)),
        )
    advance()
    assert calls == [LHS]
    advance()
    assert calls == [LHS]
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE market_observations SET sell_price=310000 WHERE market_id=505")
    advance()
    assert calls == [LHS, LHS] and window.consulted.guide_address == LHS


def test_remote_advice_rechecks_on_the_weekly_tick_and_keeps_the_clock_on_site(remote_powerplay):
    engine, window, advance, calls = remote_powerplay
    advance(7 * 24 * 60)
    assert calls == [LHS]
    advance()
    assert calls == [LHS]
    engine.live.feed_events(
        [{"event": "FSDJump", "timestamp": iso_utc(NOW), "SystemAddress": LHS, "StarSystem": "Aster 42"}]
    )
    window.consulted.refresh_guide()
    calls.clear()
    advance()
    assert calls == [LHS]


def test_only_committed_local_prices_and_their_expiry_wake_remote_mining(remote_powerplay):
    engine, _window, advance, calls = remote_powerplay
    conn = engine._connection()
    # A local quote is two minutes from the configured age limit.
    quote_time = iso_utc(NOW - timedelta(hours=engine.settings.market_max_age_hours) + timedelta(minutes=2))
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "INSERT INTO markets(market_id,system_name,first_seen_at,last_seen_at,last_source) VALUES(506,'Aster 42',?,?, 'eddn')",
            (quote_time, quote_time),
        )
        conn.execute(
            "INSERT INTO market_observations(market_id,commodity,sell_price,observed_at,last_confirmed_at,source,change_kind)"
            " VALUES(506,'platinum',250000,?,?,'eddn','new')",
            (quote_time, quote_time),
        )
        advance()
        assert not calls
        conn.execute("COMMIT")
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
    advance()
    assert calls == [LHS]
    advance()
    assert calls == [LHS, LHS]
    advance()
    assert calls == [LHS, LHS]


def test_a_check_received_after_leaving_does_not_request_another_mining_guide(remote_powerplay, monkeypatch):
    engine, window, advance, calls = remote_powerplay
    panel = window.consulted
    name = panel._view("here_powerplay")
    held = Held(window, lambda view: view == name)
    monkeypatch.setattr(window, "_request_view", held)
    with engine._connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE systems SET population=population+10 WHERE system_address=?", (LHS,))
    advance()
    assert not calls and held.names() == [name]
    _name, compute, receive = held.waiting.pop()
    result = compute()
    panel.show_facet("mining")
    assert calls == [LHS]
    receive(result)
    assert calls == [LHS]


def test_a_new_counter_at_the_same_time_only_updates_the_powerplay_reading(remote_powerplay):
    engine, window, advance, calls = remote_powerplay
    conn = engine._connection()
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        _observation(conn, age=1, counter=111_000)
    advance()
    assert calls == [LHS]
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        _observation(conn, age=1, counter=115_000)
    advance()
    assert window.consulted._powerplay_details[LHS]["reading"]["undermining"] == 115_000
    assert calls == [LHS]


def test_a_running_recalculation_for_changed_remote_inputs_is_not_replaced_by_the_timer(remote_powerplay, monkeypatch):
    engine, window, advance, calls = remote_powerplay
    panel = window.consulted
    name = panel._view("guide")
    held = Held(window, lambda view: view == name)
    monkeypatch.setattr(window, "_request_view", held)
    with engine._connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE systems SET population=coalesce(population,0)+1 WHERE system_address=?", (LHS,))
    advance()
    assert held.names() == [name] and not calls
    advance()
    advance()
    assert held.names() == [name]
    held.run(name)
    assert calls == [LHS] and panel.remote_mining_receipt() is not None


def test_mining_opens_on_its_dated_reading_while_the_new_estimate_is_pending(remote_powerplay, monkeypatch):
    _engine, window, advance, calls = remote_powerplay
    panel = window.consulted
    advance(5)
    previous = panel.evaluation_age.text()
    name = panel._view("guide")
    held = Held(window, lambda view: view == name)
    monkeypatch.setattr(window, "_request_view", held)
    panel.show_facet("mining")
    visit = window._navigation_visit
    assert held.names() == [name] and panel.evaluation_age.text() == previous
    assert visit.available is not None and visit.available[0] == "retained"
    assert not panel._cache_commands_current
    held.run(name)
    assert calls == [LHS] and panel.evaluation_age.text() != previous and panel._cache_commands_current


def test_return_to_complete_rules_reads_current_inputs_as_soon_as_they_are_opened(remote_powerplay):
    _engine, window, advance, calls = remote_powerplay
    panel = window.consulted
    panel.show_facet("rules")
    assert not panel._guide_without_history
    panel.show_facet("powerplay")
    calls.clear()
    advance(5)
    assert not calls
    panel.show_facet("rules")
    assert calls == [LHS] and not panel._guide_without_history


@pytest.mark.parametrize("history_facet", ["todo", "rules"])
def test_mining_refresh_keeps_the_dated_complete_guide_for_its_next_visit(remote_powerplay, monkeypatch, history_facet):
    engine, window, advance, _calls = remote_powerplay
    panel = window.consulted
    panel.show_facet(history_facet)
    if history_facet == "rules":
        panel.activity_selector.box.setCurrentIndex(0)
    original_date = panel.evaluation_age.text()
    original_rows = panel._local_activity_evaluations
    original = panel._visible_data_admission()
    assert original_rows and not panel._guide_without_history
    panel.show_facet("powerplay")
    advance()
    name = panel._view("guide")
    held = Held(window, lambda view: view == name)
    monkeypatch.setattr(window, "_request_view", held)
    history_requested = []
    read = engine.guide

    def read_guide(*args, **kwargs):
        history_requested.append(kwargs.get("include_activity_history", True))
        return read(*args, **kwargs)

    monkeypatch.setattr(engine, "guide", read_guide)
    panel.show_facet("mining")
    assert panel.evaluation_age.text() == original_date
    held.run(name)
    assert history_requested == [False] and panel.evaluation_age.text() != original_date
    assert panel._cache_commands_current
    panel.show_facet(history_facet)
    assert panel.evaluation_age.text() == original_date and panel._history_guide_preview.admission == original
    assert panel._history_facet_stacks[history_facet].currentIndex() == 1
    preview = panel._history_facet_views[history_facet]
    assert preview.toPlainText() and 'href="' not in preview.toHtml()
    if history_facet == "rules":
        panel._history_activity_selector.box.setCurrentIndex(1)
        chosen = panel._history_activity_selector.choice
    assert not panel.here_target.isEnabled() and panel.scenario_bar.isHidden()
    assert (
        window.sheet_cache.get(panel._cache_projection_key(), "guide").value["local_activity_evaluations"]
        == original_rows
    )
    assert not panel._cache_commands_current and panel._visible_data_admission() == (None, None)
    assert held.names() == [name]
    held.run(name)
    assert history_requested == [False, True]
    assert panel._cache_commands_current and panel.evaluation_age.text() != original_date
    if history_facet == "rules":
        assert panel.activity_selector.choice == chosen


def test_remote_mining_remains_readable_across_49_quiet_minutes(remote_powerplay):
    engine, window, advance, calls = remote_powerplay
    panel = window.consulted
    panel.show_facet("mining")
    date = panel.evaluation_age.text()
    calls.clear()
    for _ in range(49):
        advance()
    assert calls == [] and panel.evaluation_age.text() == date
    assert panel._cache_commands_current
    with engine._connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE systems SET population=population+1 WHERE system_address=?", (LHS,))
    advance()
    assert calls == [LHS] and panel.evaluation_age.text() != date
    engine.live.feed_events([{"event": "FSDJump", "timestamp": iso_utc(engine.clock()), "SystemAddress": LHS}])
    panel.refresh_guide()
    calls.clear()
    advance()
    assert calls == [LHS]


def test_a_late_mining_read_never_erases_complete_history_or_revalidates_a_changed_source(
    remote_powerplay, monkeypatch
):
    _engine, window, advance, _calls = remote_powerplay
    panel = window.consulted
    panel.show_facet("rules")
    history = panel._local_activity_evaluations
    panel.show_facet("powerplay")
    name = panel._view("guide")
    held = Held(window, lambda view: view == name)
    monkeypatch.setattr(window, "_request_view", held)
    panel.show_facet("mining")
    panel.show_facet("todo")
    assert panel._local_activity_evaluations == history
    held.run(name)
    assert panel._local_activity_evaluations == history and not panel._guide_without_history
    assert panel._cache_guide_pending is None and panel._cache_commands_current

    panel.show_facet("powerplay")
    advance()
    panel.show_facet("mining")
    held.run(name)
    mining_date = panel.evaluation_age.text()
    panel.show_facet("todo")
    assert panel._history_facet_stacks["todo"].currentIndex() == 1 and not panel._cache_commands_current
    panel.show_facet("mining")
    assert panel.evaluation_age.text() == mining_date and panel._cache_commands_current
    key = panel._cache_projection_key()
    panel.invalidate_cache(LHS, sections=("guide",))
    assert window.sheet_cache.section_dirty(key, "guide") and window.sheet_cache.section_dirty(key, "guide:mining")
    held.run(name)
    assert not panel._cache_commands_current
    panel.show_facet("rules")
    assert not panel._cache_commands_current and held.names() == [name]
    held.run(name)
    assert panel._cache_commands_current and not panel._guide_without_history


def test_return_from_another_system_keeps_full_history_read_only_after_a_mining_receipt(remote_powerplay, monkeypatch):
    _engine, window, advance, _calls = remote_powerplay
    panel = window.consulted
    panel.show_facet("rules")
    original = panel._visible_data_admission()
    original_date = panel.evaluation_age.text()
    window.open_system(HOME, "Maison", facet="powerplay", allow_enrichment=False)
    window.open_system(LHS, None, facet="powerplay", allow_enrichment=False)
    advance()
    panel.show_facet("mining")
    assert panel._guide_without_history and panel._visible_data_admission() != original
    window.open_system(HOME, "Maison", facet="powerplay", allow_enrichment=False)
    held = Held(window, lambda name: name == panel._view("guide"))
    monkeypatch.setattr(window, "_request_view", held)
    window.open_system(LHS, None, facet="todo", allow_enrichment=False)
    assert panel._history_guide_preview.admission == original
    assert panel.here_name.text() == "Aster 42"
    assert panel.evaluation_age.text() == original_date and not panel.here_target.isEnabled()
    assert panel._physical_target()[0] == LHS and not panel._cache_commands_current
    assert held.names() == [panel._view("guide")]
    _name, compute, apply = held.waiting.pop()
    failure = {**compute(), "error": "Synthetic history failure"}
    apply(failure)
    assert panel._history_facet_stacks["todo"].currentIndex() == 1 and not panel.here_target.isEnabled()
    assert panel.here_name.text() == "Aster 42" and panel.evaluation_age.text() == original_date
    assert panel.here_line.text() in panel._history_facet_notices["todo"].text()
    panel.refresh_guide()
    held.run(panel._view("guide"))
    assert panel.guide_address == LHS and panel._local_activity_evaluations and panel._cache_commands_current


@pytest.mark.parametrize("new_observation", [False, True])
def test_a_rule_chosen_in_the_dated_guide_survives_a_facet_switch_and_refresh(
    remote_powerplay, monkeypatch, new_observation
):
    _engine, window, advance, _calls = remote_powerplay
    panel = window.consulted
    panel.show_facet("rules")
    original_date = panel.evaluation_age.text()
    window.open_system(HOME, "Maison", facet="powerplay", allow_enrichment=False)
    window.open_system(LHS, None, facet="powerplay", allow_enrichment=False)
    advance()
    panel.show_facet("mining")
    window.open_system(HOME, "Maison", facet="powerplay", allow_enrichment=False)
    name = panel._view("guide")
    held = Held(window, lambda view: view == name)
    monkeypatch.setattr(window, "_request_view", held)
    window.open_system(LHS, None, facet="rules", allow_enrichment=False)
    assert panel.here_name.text() == "Aster 42" and held.names() == [name]
    panel._history_activity_selector.box.setCurrentIndex(1)
    chosen = panel._history_activity_selector.choice
    if new_observation:
        panel.invalidate_cache(LHS, sections=("guide",))
        assert held.names() == [name, name]
        held.run(name)
    assert panel._history_facet_stacks["rules"].currentIndex() == 1
    assert panel.evaluation_age.text() == original_date and panel._history_activity_selector.choice == chosen
    assert panel._visible_data_admission() == (None, None) and not panel.here_target.isEnabled()
    panel.show_facet("todo")
    assert held.names() == [name]
    held.run(name)
    assert panel._cache_commands_current and panel.evaluation_age.text() != original_date
    panel.show_facet("rules")
    assert panel.activity_selector.choice == chosen


def test_mining_receipt_tracks_a_second_support_and_the_reach_of_the_first(remote_powerplay):
    import json

    engine, _window, _advance, _calls = remote_powerplay
    stamp = iso_utc(engine.clock())
    conn = engine._connection()
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "UPDATE systems SET x=0,y=0,z=0,controlling_power=NULL,powerplay_state='Unoccupied',powers=?"
            " WHERE system_address=?",
            (json.dumps([engine.settings.power]), LHS),
        )
        for address, distance in ((910001, 12), (910002, 18), (910003, 90)):
            repo.upsert_system(conn, address, str(address), distance, 0, 0, stamp)
            conn.execute(
                "UPDATE systems SET controlling_power=?,powerplay_state='Stronghold' WHERE system_address=?",
                (engine.settings.power, address),
            )

    def read():
        return engine.remote_mining_inputs(LHS, lambda: False)

    original = read()
    assert original
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO ring_signals(system_address,body_id,body_name,signals,observed_at,source,coverage)"
            " VALUES(910002,2,'B Ring','{}',?,'eddn','complete')",
            (stamp,),
        )
    second = read()
    assert second and second != original
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE ring_signals SET signals=? WHERE system_address=910002", ('{"platinum":2}',))
    corrected = read()
    assert corrected and corrected != second
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE systems SET x=19 WHERE system_address=910003")
    assert read() != corrected


def test_remote_mining_refreshes_at_price_age_boundaries_and_keeps_the_bid_between_them(remote_powerplay):
    engine, _window, advance, _calls = remote_powerplay
    conn = engine._connection()
    age = engine.settings.market_fresh_hours
    before = iso_utc(NOW - timedelta(hours=age) + timedelta(seconds=30))
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO stations(market_id,system_address,station_name,station_type,first_seen_at,last_seen_at,last_source)"
            " VALUES(510,?,'Dock','Coriolis',?,?,'eddn')",
            (LHS, before, before),
        )
        conn.execute(
            "INSERT INTO market_observations(market_id,commodity,sell_price,demand,observed_at,last_confirmed_at,source,change_kind)"
            " VALUES(510,'platinum',350000,900,?,?,'eddn','new')",
            (before, before),
        )

    def read():
        return engine.remote_mining_inputs(LHS, lambda: False)

    fresh = read()
    advance(1)
    aging = read()
    assert fresh and aging and aging != fresh
    advance(12 * 60)
    assert read() == aging
    advance(int((engine.settings.market_max_age_hours - age - 12) * 60))
    stale = read()
    assert stale and stale != aging


def test_late_mining_check_cannot_invalidate_a_new_visit_to_the_same_system(remote_powerplay, monkeypatch):
    engine, window, advance, calls = remote_powerplay
    panel = window.consulted
    panel.show_facet("mining")
    name = panel._view("mining_inputs")
    held = Held(window, lambda view: view == name)
    monkeypatch.setattr(window, "_request_view", held)
    with engine._connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE systems SET population=population+1 WHERE system_address=?", (LHS,))
    advance()
    assert held.names() == [name]
    _name, compute, receive = held.waiting.pop()
    old = compute()
    window.open_system(HOME, None, facet="mining", allow_enrichment=False)
    window.open_system(LHS, None, facet="mining", allow_enrichment=False)
    current = panel._visible_data_admission(), panel.evaluation_age.text()
    calls.clear()
    receive(old)
    assert current == (panel._visible_data_admission(), panel.evaluation_age.text())
    assert calls == []


def test_remote_mining_holds_its_quote_dialog_until_an_input_changes(remote_powerplay, monkeypatch):
    from emerit import i18n, sheet, terms

    engine, window, advance, calls = remote_powerplay
    panel = window.consulted
    original = engine.guide

    def with_details(*args, **kwargs):
        result = original(*args, **kwargs)
        section = sheet.section_by_key(result["document"], "mining")
        section.blocks.append(
            (
                "mining_quote_detail",
                sheet.MiningQuoteDetail(
                    ("Synthetic quote",), "Synthetic detail", iso_utc(engine.clock()), i18n.current(), terms.current()
                ),
            )
        )
        return result

    monkeypatch.setattr(engine, "guide", with_details)
    window.show()
    panel.show_facet("mining")
    browser = panel.facet_texts["mining"]
    panel._open_mining_quotes(browser)
    dialog = panel._mining_quote_dialog
    assert dialog is not None and dialog.isVisible()
    scroll = panel._guide_scroll.verticalScrollBar()
    scroll.setValue(scroll.maximum() // 2)
    position = scroll.value()
    before = panel._mining_quote_context
    calls.clear()
    advance(4)
    assert not calls and dialog is panel._mining_quote_dialog and dialog.isVisible()
    assert panel._mining_quote_context is before and scroll.value() == position
    with engine._connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE systems SET population=population+1 WHERE system_address=?", (LHS,))
    advance()
    assert calls == [LHS] and panel._mining_quote_dialog is None and panel._mining_quote_context is not before


def test_a_delayed_mining_check_is_coalesced_and_an_unavailable_result_reloads_once(remote_powerplay, monkeypatch):
    engine, window, advance, calls = remote_powerplay
    owner = window.consulted
    owner.show_facet("mining")
    calls.clear()
    name = owner._view("mining_inputs")
    held = Held(window, lambda view: view == name)
    monkeypatch.setattr(window, "_request_view", held)
    monkeypatch.setattr(engine, "remote_mining_inputs", lambda *_args: None)
    advance()
    advance()
    advance()
    assert held.names() == [name] and calls == []
    held.run(name)
    assert calls == [LHS] and owner._mining_check is None
    window.refresh_periodic()
    assert held.names() == []
    advance()
    assert held.names() == [name] and calls == [LHS]


def _observation(conn: Any, *, age: int = 1, counter: int = 115_000) -> str:
    observation = pp_observation_from_event(
        {
            "timestamp": iso_utc(NOW - timedelta(minutes=age)),
            "event": "FSDJump",
            "SystemAddress": LHS,
            "StarSystem": "Aster 42",
            "ControllingPower": LYR,
            "Powers": [LYR],
            "PowerplayState": "Exploited",
            "PowerplayStateControlProgress": -0.0427,
            "PowerplayStateReinforcement": 60_587,
            "PowerplayStateUndermining": counter,
        },
        source="eddn",
        gateway_at=None,
    )
    assert observation is not None
    return repo.record_pp_observation(conn, observation)


def test_visible_poll_discovers_eddn_without_an_invalidation(visible: Any) -> None:
    _app, engine, window, seconds = visible
    panel = window.consulted
    before = panel._powerplay_details[LHS]
    conn = engine._connection()
    conn.execute("BEGIN IMMEDIATE")
    _observation(conn)
    conn.execute("COMMIT")
    assert engine.here_gauge(LHS)["reading"]["undermining"] == 115_000
    seconds[0] += 61
    window.refresh_periodic()
    assert panel._powerplay_details[LHS]["observed_at"] != before["observed_at"]
    assert panel._powerplay_details[LHS]["reading"]["undermining"] == 115_000
    assert panel.powerplay_panel.charts_scroll.isVisibleTo(panel.powerplay_panel)


def test_verified_powerplay_keeps_its_paint_and_only_dates_the_visible_surface(visible, caplog, monkeypatch):
    import logging

    app, _engine, window, seconds = visible
    caplog.set_level(logging.INFO, logger="emerit.navigation")
    window.resize(944, 850)
    window.show()
    owner = window.consulted
    panel = owner.powerplay_panel
    owner._guide_scroll.ensureWidgetVisible(panel.track_box)
    app.processEvents()
    seconds[0] += 61
    owner._show_powerplay(poll=True)
    panel.track_box.repaint()
    visit = window._navigation_visit
    drawn = visit.painted
    assert drawn is not None and visit.available == drawn
    caplog.clear()
    seconds[0] += 61
    owner._show_powerplay(poll=True)
    panel.track_box.repaint()
    events = [r.getMessage() for r in caplog.records if r.name == "emerit.navigation"]
    receipt = next(
        e.split("request=")[1].split()[0] for e in events if "event=admit " in e and "component=powerplay " in e
    )
    assert receipt != "0"
    assert any(f"event=verified request={receipt} component=powerplay state=already_displayed " in e for e in events)
    assert visit.painted == drawn and not any("event=paint " in e for e in events)

    panel.detail_text.hide()
    caplog.clear()
    monkeypatch.setattr(owner, "_powerplay_html", lambda *_a, **_kw: "<p>Updated local guide</p>")
    owner._render_powerplay(LHS, owner._powerplay_details[LHS])
    panel.track_box.repaint()
    app.processEvents()
    assert visit.available != drawn and visit.painted == drawn
    assert any(
        "event=surface_ready request=0 component=powerplay_text state=updated " in r.getMessage()
        for r in caplog.records
    )
    panel.detail_text.show()
    owner._guide_scroll.ensureWidgetVisible(panel.detail_text.viewport())
    app.processEvents()
    panel.detail_text.viewport().repaint()
    assert visit.available == visit.painted and visit.painted[0] == "updated"
    assert any(
        "event=surface_paint request=0 component=powerplay_text state=updated " in r.getMessage()
        for r in caplog.records
    )


def test_a_slow_powerplay_reply_leaves_a_full_poll_interval_before_the_next_read(visible, monkeypatch):
    _app, _engine, window, seconds = visible
    owner = window.consulted
    name = owner._view("here_powerplay")
    held = Held(window, lambda pending: pending == name)
    monkeypatch.setattr(window, "_request_view", held)
    seconds[0] += 61
    owner._show_powerplay(poll=True)
    assert held.names() == [name]
    original_request = seconds[0]
    seconds[0] += 80
    held.run(name)
    assert owner._powerplay_details[LHS]["reading"]
    assert window.sheet_cache.get(owner._powerplay_cache_key(), "powerplay").received_at == original_request
    owner._show_powerplay(poll=True)
    assert not held.names()
    seconds[0] += 59
    owner._show_powerplay()
    assert not held.names()
    seconds[0] += 1
    owner._show_powerplay(poll=True)
    assert held.names() == [name]


@pytest.mark.parametrize("leave_sheet", [True, False])
def test_leaving_a_displayed_detail_interrupts_its_sql_and_preserves_the_cache(visible, monkeypatch, leave_sheet):
    import sqlite3
    import threading

    from emerit import strategy
    from emerit.app import qt

    app, _engine, window, seconds = visible
    owner = window.consulted
    window.show()
    app.processEvents()
    initial = owner._powerplay_details[LHS]
    entered, proceed, interrupted = threading.Event(), threading.Event(), threading.Event()

    def local_card(conn, *_args, **_kwargs):
        entered.set()
        assert proceed.wait(8)
        try:
            conn.execute(
                "WITH RECURSIVE steps(n) AS (VALUES(0) UNION ALL SELECT n+1 FROM steps WHERE n<100000)"
                " SELECT sum(n) FROM steps"
            ).fetchone()
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT:
                interrupted.set()
            raise
        raise AssertionError("Superseded SQL should have stopped")

    monkeypatch.setattr(strategy, "local_card_view", local_card)
    window.views = qt.ViewWorker(window._deliver_view)
    seconds[0] += 61
    try:
        owner._show_powerplay(poll=True)
        assert entered.wait(4)
        if leave_sheet:
            window.tabs.setCurrentWidget(window.candidates_page)
        else:
            owner.show_facet("mining")
        proceed.set()
        assert interrupted.wait(4)
        app.processEvents()
        assert owner._powerplay_details[LHS] is initial
        assert owner._powerplay_pending is None
    finally:
        proceed.set()


def test_poll_also_reads_a_corrected_counter_at_the_same_timestamp(visible: Any, caplog) -> None:
    import logging

    app, engine, window, seconds = visible
    caplog.set_level(logging.INFO, logger="emerit.navigation")
    window.resize(944, 850)
    window.show()
    conn = engine._connection()
    conn.execute("BEGIN IMMEDIATE")
    _observation(conn)
    conn.execute("COMMIT")
    seconds[0] += 61
    window.refresh_periodic()
    stamp = window.consulted._powerplay_details[LHS]["observed_at"]
    app.processEvents()
    caplog.clear()
    conn.execute("BEGIN IMMEDIATE")
    assert _observation(conn, counter=123_456) == "confirmed"
    conn.execute("COMMIT")
    seconds[0] += 61
    window.refresh_periodic()
    latest = window.consulted._powerplay_details[LHS]
    assert latest["observed_at"] == stamp
    assert latest["reading"]["undermining"] == 123_456
    owner = window.consulted
    panel = owner.powerplay_panel
    chart = panel.counter_chart
    app.processEvents()
    owner._guide_scroll.ensureWidgetVisible(panel.charts_scroll)
    panel.charts_scroll.ensureWidgetVisible(chart)
    center = chart.mapTo(owner._guide_scroll.widget(), chart.rect().center())
    owner._guide_scroll.ensureVisible(center.x(), center.y(), 12, 12)
    app.processEvents()
    assert not chart.visibleRegion().isEmpty()
    chart.repaint()
    records = [r.getMessage() for r in caplog.records if r.name == "emerit.navigation"]
    receipt = window._navigation_visit.surfaces["powerplay_counter"][2]
    assert receipt and any(f"event=admit request={receipt} component=powerplay " in e for e in records)
    assert any(
        f"event=surface_paint request={receipt} component=powerplay_counter state=received " in e for e in records
    )


def test_observation_changed_before_the_first_detail_arrives_keeps_the_new_counter(settings, monkeypatch):
    from tests.test_tracking_view import _window

    app, engine, window = _window(settings, monkeypatch)
    try:
        window.open_system(HOME, "Maison", facet="powerplay", allow_enrichment=False)
        sheet = window.consulted
        guide, detail = "consulted:guide", "consulted:here_powerplay"
        held = Held(window, lambda name: name in (guide, detail))
        monkeypatch.setattr(window, "_request_view", held)
        window.open_system(LHS, "Aster 42", facet="powerplay", allow_enrichment=False)
        _, compute, apply = held.waiting.pop(held.names().index(detail))
        original = compute()
        assert original["local"]["independent"]["reading"]["undermining"] == 105_000
        conn = engine._connection()
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            _observation(conn, counter=123_456)
        window.sheet_cache.invalidate(LHS, sections=("powerplay",))
        apply(original)
        assert LHS not in sheet._powerplay_details and sheet._powerplay_shown != LHS
        held.run(guide)
        app.processEvents()
        held.run(detail)
        assert sheet._powerplay_shown == LHS and sheet._powerplay_details[LHS]["reading"]["undermining"] == 123_456
    finally:
        _close(app, engine, window)


def test_precommit_read_does_not_prevent_the_next_poll(visible: Any) -> None:
    _app, engine, window, seconds = visible
    engine.background_writes = True
    conn = engine._connection()
    conn.execute("BEGIN IMMEDIATE")
    try:
        _observation(conn)
        window.on_engine_event("journal", {"rows": 1, "batches": 1})
        seconds[0] += 61
        window.refresh_periodic()
        assert window.consulted._powerplay_details[LHS]["reading"]["undermining"] == 105_000
    finally:
        conn.execute("COMMIT")
    assert engine.flush_writes()
    seconds[0] += 61
    window.refresh_periodic()
    assert window.consulted._powerplay_details[LHS]["reading"]["undermining"] == 115_000


def test_f5_reads_local_details_and_gauge_immediately(visible: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _app, engine, window, _seconds = visible
    conn = engine._connection()
    conn.execute("BEGIN IMMEDIATE")
    _observation(conn)
    conn.execute("COMMIT")
    requested: list[Any] = []
    monkeypatch.setattr(type(engine.scheduler), "request", lambda *a, **k: requested.append((a, k)))
    window.refresh_current()
    assert window.consulted._powerplay_details[LHS]["reading"]["undermining"] == 115_000
    assert "115" in window.consulted.here_pp_line.text()
    assert requested == []


def test_a_pending_refresh_is_not_cancelled_by_the_clock(visible: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _app, _engine, window, seconds = visible
    held = Held(window, lambda name: name.endswith("here_powerplay"))
    monkeypatch.setattr(window, "_request_view", held)
    seconds[0] += 61
    window.refresh_periodic()
    sequence = window.consulted._powerplay_seq
    for _ in range(3):
        seconds[0] += 61
        window.refresh_periodic()
    assert held.names() == ["consulted:here_powerplay"]
    assert window.consulted._powerplay_seq == sequence
    held.run("consulted:here_powerplay")
    assert window.consulted._powerplay_pending is None


@pytest.mark.parametrize("forced", [False, True])
def test_refresh_error_keeps_curves_explains_failure_and_retries(
    visible: Any, monkeypatch: pytest.MonkeyPatch, forced: bool
) -> None:
    _app, engine, window, seconds = visible
    sheet = window.consulted
    before = sheet.powerplay_panel.track_box.plain_text()
    before_text = sheet.powerplay_panel.detail_text.toPlainText()
    real = engine.strategy_detail
    monkeypatch.setattr(
        engine, "strategy_detail", lambda _address, **_kwargs: (_ for _ in ()).throw(RuntimeError("synthetic"))
    )
    if forced:
        window.refresh_current()
    else:
        seconds[0] += 61
        window.refresh_periodic()
    assert sheet.powerplay_panel.track_box.plain_text() == before
    assert sheet.powerplay_panel.charts_scroll.isVisibleTo(sheet.powerplay_panel)
    assert (
        "fiche Powerplay impossible : fiche Powerplay indisponible" in sheet.powerplay_panel.detail_text.toPlainText()
    )
    assert "synthetic" not in sheet.powerplay_panel.detail_text.toPlainText()
    assert sheet.powerplay_panel.detail_text.toPlainText().endswith(before_text)
    monkeypatch.setattr(engine, "strategy_detail", real)
    seconds[0] += 61
    window.refresh_periodic()
    assert "synthetic" not in sheet.powerplay_panel.detail_text.toPlainText()
    assert sheet._powerplay_pending is None


@pytest.mark.parametrize("minimize", [False, True])
def test_window_absence_postpones_sheet_reads_and_restores_the_new_counter(visible, monkeypatch, minimize):
    app, engine, window, seconds = visible
    window.show()
    app.processEvents()
    window.coalesce.stop()
    window.pending.clear()
    sheet = window.consulted
    previous = sheet._powerplay_details[LHS]["reading"]["undermining"]
    reads = []
    request = window._request_view

    def record(name, compute, apply):
        if name.startswith("consulted:"):
            reads.append(name)
        return request(name, compute, apply)

    monkeypatch.setattr(window, "_request_view", record)
    (window.showMinimized if minimize else window.hide)()
    app.processEvents()
    conn = engine._connection()
    conn.execute("BEGIN IMMEDIATE")
    _observation(conn)
    conn.commit()
    for _ in range(2):
        seconds[0] += 65
        window.on_engine_event("focus", {"system_address": LHS})
        window.on_engine_event("job", {"name": "powerplay", "running": False, "status": "ok"})
        window.flush_pending()
        window.refresh_periodic()
        app.processEvents()
    assert not reads
    if minimize:
        window.tabs.setCurrentWidget(window.settings_page)
    (window.showNormal if minimize else window.show)()
    app.processEvents()
    if minimize:
        assert not reads
        window.tabs.setCurrentWidget(sheet)
    app.processEvents()
    assert sheet._powerplay_details[LHS]["reading"]["undermining"] == 115_000 != previous
    assert reads.count("consulted:here_powerplay") == 1
    assert reads.count("consulted:guide") == 1
    counts = list(reads)
    window._resume_window_sheet()
    assert reads == counts


def test_hidden_sheet_reopens_the_new_system_after_a_previous_guide_finishes(visible, monkeypatch):
    app, _engine, window, seconds = visible
    window.show()
    app.processEvents()
    window.coalesce.stop()
    window.pending.clear()
    panel = window.consulted
    held = Held(window, lambda name: name == "consulted:guide")
    monkeypatch.setattr(window, "_request_view", held)
    panel.refresh_guide()
    _name, compute, apply = held.waiting.pop()
    previous = compute()
    window.hide()
    app.processEvents()
    seconds[0] += 70
    window.open_system(HOME, "Maison", facet="todo", allow_enrichment=False)
    apply(previous)
    window.refresh_periodic()
    app.processEvents()
    assert not held.waiting
    window.show()
    app.processEvents()
    assert held.names() == ["consulted:guide"]
    held.run("consulted:guide")
    app.processEvents()
    assert panel.guide_address == HOME
    assert panel.facet() == "todo"
    assert not held.waiting


def test_market_table_received_while_hidden_reads_nearby_prices_on_return(visible, monkeypatch):
    app, _engine, window, _seconds = visible
    window.show()
    app.processEvents()
    window.coalesce.stop()
    window.pending.clear()
    sheet = window.consulted
    local, around = sheet._view("markets"), sheet._view("markets_around")
    held = Held(window, lambda name: name in (local, around))
    monkeypatch.setattr(window, "_request_view", held)
    sheet.show_facet("markets")
    assert held.names() == [local]
    window.hide()
    app.processEvents()
    held.run(local)
    assert sheet.markets_panel.data["address"] == LHS
    assert not held.waiting
    window.show()
    app.processEvents()
    assert held.names() == [around]
    held.run(around)
    assert sheet.markets_panel.around.address == LHS


def test_returned_todo_keeps_one_read_during_a_second_clock_poll(visible, monkeypatch):
    app, engine, window, seconds = visible
    moment = [NOW]
    monkeypatch.setattr(engine, "clock", lambda: moment[0])
    window.show()
    app.processEvents()
    panel = window.consulted
    panel.show_facet("todo")
    app.processEvents()
    window.coalesce.stop()
    window.pending.clear()
    name = panel._view("guide")
    held = Held(window, lambda candidate: candidate == name)
    monkeypatch.setattr(window, "_request_view", held)
    window.hide()
    app.processEvents()
    seconds[0] += 61
    moment[0] += timedelta(minutes=1)
    window.refresh_periodic()
    assert not held.waiting
    window.show()
    app.processEvents()
    assert held.names() == [name]
    seconds[0] += 61
    moment[0] += timedelta(minutes=1)
    window.refresh_periodic()
    assert held.names() == [name]
    seconds[0] += 7 * 86400
    moment[0] += timedelta(days=7)
    window.refresh_periodic()
    assert held.names() == [name, name]
    held.run(name)
    held.run(name)
    assert panel.guide_address == LHS


def test_remote_mining_advice_keeps_its_date_across_a_window_absence(remote_powerplay):
    _engine, window, advance, calls = remote_powerplay
    from PySide6.QtWidgets import QApplication

    window.show()
    QApplication.processEvents()
    advance()
    assert window.consulted.remote_mining_receipt() is not None
    calls.clear()
    previous = window.consulted.evaluation_age.text()
    window.showMinimized()
    QApplication.processEvents()
    advance(5)
    assert not calls
    window.showNormal()
    QApplication.processEvents()
    assert not calls and window.consulted.evaluation_age.text() == previous


def test_hidden_sheet_waits_for_reopening(visible: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _app, engine, window, seconds = visible
    asked: list[int] = []
    real = engine.strategy_detail
    monkeypatch.setattr(
        engine, "strategy_detail", lambda address, **kwargs: (asked.append(address), real(address, **kwargs))[1]
    )
    window.tabs.setCurrentWidget(window.candidates_page)
    conn = engine._connection()
    conn.execute("BEGIN IMMEDIATE")
    _observation(conn)
    conn.execute("COMMIT")
    seconds[0] += 3601
    window.refresh_periodic()
    assert asked == []
    window.tabs.setCurrentWidget(window.consulted)
    assert asked == [LHS]
    assert window.consulted._powerplay_details[LHS]["reading"]["undermining"] == 115_000


def test_a_guide_reply_received_after_hiding_does_not_request_powerplay(
    visible: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, engine, window, seconds = visible
    held = Held(window, lambda name: name == "consulted:guide")
    monkeypatch.setattr(window, "_request_view", held)
    asked: list[int] = []
    real = engine.strategy_detail
    monkeypatch.setattr(
        engine, "strategy_detail", lambda address, **kwargs: (asked.append(address), real(address, **kwargs))[1]
    )
    seconds[0] += 61
    window.consulted.refresh_guide()
    window.tabs.setCurrentWidget(window.candidates_page)
    held.run("consulted:guide")
    assert asked == []
    window.tabs.setCurrentWidget(window.consulted)
    assert asked == [LHS]


def test_an_old_reply_cannot_overwrite_a_new_navigation(visible: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _app, _engine, window, seconds = visible
    held = Held(window, lambda name: name.endswith("here_powerplay"))
    monkeypatch.setattr(window, "_request_view", held)
    seconds[0] += 61
    window.refresh_periodic()
    _name, compute, apply = held.waiting.pop()
    old = compute()
    window.open_system(HOME, "Maison", facet="powerplay", allow_enrichment=False)
    window.open_system(LHS, None, facet="powerplay", allow_enrichment=False)
    sequence = window.consulted._powerplay_seq
    apply(old)
    assert window.consulted._powerplay_seq == sequence
    assert window.consulted._powerplay_pending == LHS


def test_equal_timestamp_correction_and_hourly_history_are_current(conn: Any) -> None:
    conn.execute("BEGIN IMMEDIATE")
    _observation(conn)
    count = conn.execute("SELECT count(*) FROM pp_observations").fetchone()[0]
    assert _observation(conn, counter=123_456) == "confirmed"
    assert conn.execute("SELECT count(*) FROM pp_observations").fetchone()[0] == count
    assert conn.execute("SELECT undermining FROM systems WHERE system_address = ?", (LHS,)).fetchone()[0] == 123_456
    assert _observation(conn, age=2, counter=999_999) == "late"
    assert conn.execute("SELECT undermining FROM systems WHERE system_address = ?", (LHS,)).fetchone()[0] == 123_456
    conn.execute("COMMIT")
