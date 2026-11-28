"""Native BGS/acquisition coexistence and a strictly memory-only activity paint."""

from __future__ import annotations

import builtins
import json
import math
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from emerit import bgs_goals, guide, i18n, observed_activity, terms, trials
from emerit.app import present
from emerit.config import Settings
from emerit.journal.events import JournalContext
from emerit.records import MarketItem, PPObservation
from emerit.storage import db, repo, schema
from tests import test_acquisition_mining_source as acquisition_fixture
from tests.conftest import write_journal
from tests.test_mining_loops import AFTERNOON_PRICES, SUPPORT, TARGET, afternoon_events
from tests.test_observed_activity import rows

NOW = datetime(2026, 10, 3, 12, 42, tzinfo=UTC)
STAMP = "2026-10-03T12:42:00Z"
PRIMARY, SECONDARY = "Invented Amber Assembly", "Invented Blue Cooperative"
SIX_TABLES = ("system_visits", "mining_sessions", "sales", "handins", "bounties", "donations")


class Frozen(datetime):
    @classmethod
    def now(cls, tz: Any = None) -> datetime:
        return NOW if tz is not None else NOW.replace(tzinfo=None)


class Held:
    """Keep actual computed replies without constructing or editing an envelope."""

    def __init__(self, main: Any, keep: Callable[[str], bool]) -> None:
        self.real, self.keep = main._request_view, keep
        self.waiting: list[tuple[str, Any, Callable[[Any], None]]] = []

    def __call__(self, name: str, compute: Callable[[], Any], apply: Callable[[Any], None]) -> None:
        if self.keep(name):
            self.waiting.append((name, compute(), apply))
        else:
            self.real(name, compute, apply)

    def take(self, name: str, *, latest: bool = False) -> tuple[Any, Callable[[Any], None]]:
        indices = [index for index, item in enumerate(self.waiting) if item[0] == name]
        index = indices[-1] if latest else indices[0]
        _name, value, apply = self.waiting.pop(index)
        return value, apply


def test_strategy_summary_and_faction_names_can_arrive_while_dashboard_is_reading(native, monkeypatch):
    import threading

    from emerit.app.qt import ViewWorker
    from tests.test_d419_first_guide_origin_qt import _wait

    app, engine, window = native
    page = window.strategy_page
    page.last_request = float("-inf")
    page._names_loaded = False
    started, release = threading.Event(), threading.Event()
    applied = set()
    dashboard = engine.strategy
    original_activity, original_names = page._apply_activity, page._apply_names

    def hold_dashboard():
        started.set()
        assert release.wait(10)
        return dashboard()

    def apply_activity(value):
        original_activity(value)
        if isinstance(value, dict) and isinstance(value.get("activity"), dict):
            applied.add("recap")

    def apply_names(value):
        original_names(value)
        if isinstance(value, list):
            applied.add("factions")

    monkeypatch.setattr(engine, "strategy", hold_dashboard)
    monkeypatch.setattr(page, "_apply_activity", apply_activity)
    monkeypatch.setattr(page, "_apply_names", apply_names)
    window.views = ViewWorker(window._deliver_view)
    try:
        page.refresh(force=True, dashboard_only=True)
        assert started.wait(5)
        window.tabs.setCurrentWidget(page)
        assert _wait(app, lambda: applied == {"recap", "factions"})
    finally:
        release.set()
        window.stop_views()


def test_sheet_can_request_just_the_dashboard_and_periodic_poll_can_join_it(native, monkeypatch):
    _app, _engine, window = native
    page = window.strategy_page
    page._names_loaded = False
    requested = []
    monkeypatch.setattr(window, "_request_view", lambda name, *args: requested.append(name))
    page.refresh(force=True, dashboard_only=True)
    assert requested == ["strategy"]
    page.last_request = float("-inf")
    page.refresh_if_stale()
    assert requested == ["strategy", "strategy_activity", "strategy_factions"]
    page.refresh(force=True)
    assert requested.count("strategy") == 2


def test_strategy_recap_rejects_delayed_success_and_error_after_changing_period(native, monkeypatch):
    _app, engine, window = native
    page = window.strategy_page
    period = ["tick"]
    pending, visible = [], []
    monkeypatch.setattr(page, "_activity_period", lambda: period[0])
    monkeypatch.setattr(window, "_request_view", lambda _name, read, receive: pending.append((read, receive)))
    monkeypatch.setattr(page, "_apply_activity", visible.append)
    page.refresh_activity()
    old = pending[0][0]()
    with monkeypatch.context() as unavailable:

        def fail(*_args, **_kwargs):
            raise RuntimeError("Synthetic old read failed")

        unavailable.setattr(engine, "recap_for_ui", fail)
        old_error = pending[0][0]()
    period[0] = "previous"
    page.refresh_activity()
    current = pending[1][0]()
    pending[1][1](old)
    pending[0][1](old_error)
    assert not visible
    pending[1][1](current)
    assert len(visible) == 1 and visible[0]["period"] == "previous"
    monkeypatch.setattr(engine, "recap_generation", lambda: current[1]["identity"]["generation"] + 1)
    pending[1][1](current)
    assert len(visible) == 1


@pytest.mark.parametrize("screen", ["squad", "strategy"])
def test_calendar_rollover_retires_personal_figures_and_late_replies(native, monkeypatch, screen):
    from emerit import contribution
    from emerit.powerplay import iso_utc

    app, engine, window = native
    window.timer.stop()
    boundary = contribution.period_bounds("today", NOW)[0]
    moment = boundary - timedelta(seconds=1)
    monkeypatch.setattr(engine, "clock", lambda: moment)
    window.squad_page.set_period("today")
    page = window.squad_page if screen == "squad" else window.strategy_page
    window.tabs.setCurrentWidget(page)
    read_name = "squad" if screen == "squad" else "strategy_activity"
    held = Held(window, lambda name: name == read_name)
    monkeypatch.setattr(window, "_request_view", held)

    def data():
        return page.data if screen == "squad" else page._activity

    assert data()["start"] != iso_utc(boundary)
    if screen == "squad":
        page.refresh(force=True)
    else:
        page.refresh_activity()
    old, apply_old = held.take(read_name)
    moment = boundary
    apply_old(old)
    app.processEvents()
    page.refresh_if_stale()
    assert data() is None
    if screen == "squad":
        assert not page.personal_reports and page.table.rowCount() == 0
    else:
        assert page.summary_activity.value.text() == "…"
    assert len(held.waiting) == 1
    new, apply_new = held.take(read_name)
    apply_new(new)
    apply_old(old)
    assert data()["start"] == iso_utc(boundary)
    assert not held.waiting


def test_leaving_strategy_defers_the_invalidated_recap_until_the_return(native, monkeypatch):
    app, engine, window = native
    page = window.strategy_page
    window.tabs.setCurrentWidget(page)
    pending = []
    monkeypatch.setattr(window, "_request_view", lambda name, read, apply: pending.append((name, read, apply)))
    page.refresh_activity()
    name, read, apply = pending.pop()
    assert name == "strategy_activity"
    old = read()
    engine.forget_recap()
    apply(old)
    window.tabs.setCurrentWidget(window.settings_page)
    app.processEvents()
    assert not any(name == "strategy_activity" for name, _, _ in pending)
    pending.clear()
    window.tabs.setCurrentWidget(page)
    assert [name for name, _, _ in pending].count("strategy_activity") == 1
    _name, read, apply = next(item for item in pending if item[0] == "strategy_activity")
    apply(read())
    assert page._activity is not None


def test_visible_strategy_recap_recovers_a_changed_generation_while_the_general_reader_is_busy(native, monkeypatch):
    from threading import Event

    from emerit.app import navigation_trace
    from emerit.app.qt import ViewWorker
    from tests.test_d419_first_guide_origin_qt import _wait

    app, engine, window = native
    page = window.strategy_page
    window.tabs.setCurrentWidget(page)
    window.timer.stop()
    window.coalesce.stop()
    visit = navigation_trace.select(None, "strategy", "now")
    window._navigation_visit = visit
    page._activity_surface = None
    page.summary_activity.value.setText("…")
    read = engine.recap_for_ui
    display = page._apply_activity
    shown = []
    generations = []
    busy, release = Event(), Event()

    def hold_general():
        busy.set()
        assert release.wait(12)

    def change_before_first_delivery(*args, **kwargs):
        result = read(*args, **kwargs)
        generations.append(result["identity"]["generation"])
        if len(generations) == 1:
            engine.forget_recap()
        return result

    def receive(value):
        shown.append(value)
        display(value)

    monkeypatch.setattr(engine, "recap_for_ui", change_before_first_delivery)
    monkeypatch.setattr(page, "_apply_activity", receive)
    window.views = ViewWorker(window._deliver_view)
    window.here_recap_views = ViewWorker(window._deliver_view)
    try:
        window._request_view("unrelated_read", hold_general, lambda _: None)
        assert busy.wait(5)
        page.refresh_activity()
        assert _wait(app, lambda: bool(shown))
        assert len(shown) == 1 and shown[0]["period"] == page._activity_period()
        assert generations == [engine.recap_generation() - 1, shown[0]["identity"]["generation"]]
        assert generations[-1] == engine.recap_generation()
        page.now_board.ensureWidgetVisible(page.summary_activity.value)
        assert _wait(app, lambda: "strategy_activity" in visit.surface_paints)
        revision, state, request = visit.surfaces["strategy_activity"]
        assert revision == visit.surface_paints["strategy_activity"] and state == "received" and request > 0
    finally:
        release.set()


def test_ranked_and_independent_strategy_projections_share_one_observation_read(native, monkeypatch):
    from contextlib import nullcontext

    from emerit import strategy

    _app, engine, _window = native
    engine._job_candidates()
    with monkeypatch.context() as separate:
        separate.setattr(strategy, "shared_observations", lambda *_args: nullcontext())
        expected = engine.strategy()
    assert expected["ranking_state"] == "current" and expected["independent"]["ranking_state"] == "unavailable"
    calls = []
    original = strategy._context

    def observe(conn, *args):
        calls.append(conn.in_transaction)
        return original(conn, *args)

    monkeypatch.setattr(strategy, "_context", observe)
    assert engine.strategy() == expected
    assert calls == [True]


def test_independent_dashboard_skips_absent_personal_publication(native, monkeypatch, caplog):
    import logging

    from emerit.app import navigation_trace

    _app, engine, _window = native
    assert not engine.ranking_comparison_possible()
    admissions = []
    original = engine._ranking_acquire

    def acquire(*args, **kwargs):
        admissions.append(args)
        return original(*args, **kwargs)

    monkeypatch.setattr(engine, "_ranking_acquire", acquire)
    caplog.set_level(logging.INFO, logger="emerit.navigation")
    reply = navigation_trace.Read(navigation_trace.Visit("strategy", "now", 0), "strategy", engine.strategy)()
    assert reply["ranking_state"] == "unavailable" and reply["sections"] == reply["independent"]["sections"]
    assert not admissions
    assert any(
        "event=phase_end " in record.getMessage() and "component=strategy_observations " in record.getMessage()
        for record in caplog.records
    )


def test_strategy_boards_date_ready_data_then_the_paint_of_each_visible_visit(native, caplog):
    import logging

    app, _engine, main = native
    caplog.set_level(logging.INFO, logger="emerit.navigation")
    page = main.strategy_page
    page.view = None
    page._signature = None
    for board in page.boards.values():
        board.stale = True
    main.tabs.setCurrentWidget(page)
    page.show_subtab("now")
    page.refresh(force=True, dashboard_only=True)
    app.processEvents()
    first = main._navigation_visit
    assert first.facet == "now" and first.painted is not None
    assert first.painted[0] == "received"
    drawn = first.painted
    caplog.clear()
    page.refresh(dashboard_only=True)
    app.processEvents()
    assert first.available == first.painted == drawn
    assert any(
        "event=verified " in r.getMessage() and "state=already_displayed " in r.getMessage() for r in caplog.records
    )
    assert not any("event=paint " in r.getMessage() and "component=now " in r.getMessage() for r in caplog.records)
    date = page.view["generated_at"]
    page.open_section(page.now_board.sections[0]["key"])
    section = main._navigation_visit
    assert section is not first and section.facet == page.table_kind
    page.refresh(force=True, dashboard_only=True)
    page.back()
    app.processEvents()
    returned = main._navigation_visit
    assert returned is not first and returned is not section and returned.painted[0] == "cache"
    page.show_subtab("plan")
    app.processEvents()
    second = main._navigation_visit
    assert second is not first and second.facet == "plan" and second.painted == second.available
    assert second.painted is not None and second.painted[0] == "cache"
    page.show_subtab("now")
    app.processEvents()
    third = main._navigation_visit
    assert third is not first and third is not second and third.painted[0] == "cache"
    assert page.view["generated_at"] == date
    records = [
        dict(v.split("=", 1) for v in x.getMessage().split()) for x in caplog.records if x.name == "emerit.navigation"
    ]
    for visit in (returned, second, third):
        events = [r for r in records if r["visit"] == str(visit.number) and r["component"] == visit.facet]
        assert next(int(r["seq"]) for r in events if r["event"] == "ready") < next(
            int(r["seq"]) for r in events if r["event"] == "paint"
        )
    before = len([r for r in records if r["event"] == "paint"])
    main.tabs.setCurrentWidget(main.here)
    page.refresh(force=True, dashboard_only=True)
    app.processEvents()
    assert (
        len(
            [
                r
                for r in caplog.records
                if r.name == "emerit.navigation"
                and "screen=strategy " in r.getMessage()
                and "event=paint " in r.getMessage()
            ]
        )
        == before
    )


def test_navigation_durations_separate_reader_cpu_from_elapsed_time(monkeypatch, caplog):
    import logging
    from types import SimpleNamespace

    from emerit.app import navigation_trace as trace

    wall, cpu = [1_000_000_000], [100_000_000]
    clock = SimpleNamespace(monotonic_ns=lambda: wall[0], time_ns=lambda: wall[0], thread_time_ns=lambda: cpu[0])
    monkeypatch.setattr(trace, "time", clock)
    caplog.set_level(logging.INFO, logger="emerit.navigation")
    visit = trace.Visit("strategy", "now", 0, start=wall[0])

    def work():
        with trace.phase("strategy_observations"):
            wall[0] += 500_000_000
            cpu[0] += 20_000_000

    trace.Read(visit, "strategy", work, queued=wall[0])()
    rows = [
        dict(v.split("=", 1) for v in x.getMessage().split()) for x in caplog.records if x.name == "emerit.navigation"
    ]
    for event in ("phase_end", "finish"):
        record = next(r for r in rows if r["event"] == event)
        assert float(record["duration_ms"]) == 500 and float(record["thread_cpu_ms"]) == 20
    assert "thread_cpu_ms" not in next(r for r in rows if r["event"] == "start")


def _factions() -> list[dict[str, Any]]:
    return [
        {
            "name": name,
            "influence": influence,
            "state": "Boom",
            "active": ["Boom"],
            "pending": [],
            "recovering": [],
            "government": government,
            "allegiance": "Independent",
        }
        for name, influence, government in ((PRIMARY, 0.48, "Corporate"), (SECONDARY, 0.52, "Democracy"))
    ]


def _owned_afternoon(settings: Settings) -> Any:
    """Use native replay/rebuild and explicitly owned observation transactions."""
    from emerit.collector import run_backfill

    packet = afternoon_events()
    assert 0 < len(packet) <= 512
    assert all(len(json.dumps(event).encode("utf-8")) <= 64 * 1024 for event in packet)
    write_journal(settings.journal_dir, "Journal.invented-acquisition.log", packet)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_squadron_state(
        conn,
        {
            "name": "Invented",
            "faction": "Ivy Survey",
            "principal": "powerplay_merits",
            "faction_advantage": "mining",
            "joined_at": "2026-09-18T02:07:00Z",
        },
    )
    conn.commit()
    trials.rebuild(conn, settings, acquisition_fixture.RULES)
    conn.execute("BEGIN IMMEDIATE")
    for market, prices in AFTERNOON_PRICES.items():
        repo.record_market_observations(
            conn,
            market,
            "2026-10-03T09:57:00Z",
            None,
            "journal",
            [MarketItem(symbol, price, 0, 3, 0) for symbol, price in prices.items()],
            None,
        )
    return conn  # setup_world adds public observations in this same explicit transaction.


@pytest.fixture
def native(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: Any) -> Iterator[tuple[Any, Any, Any]]:
    from emerit import collector, powerplay
    from emerit.app import engine as engine_module
    from emerit.app import live as live_module
    from emerit.app import qt as qt_module
    from emerit.journal import tailer

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    for module in (engine_module, live_module, qt_module, collector, powerplay, trials, tailer):
        if hasattr(module, "datetime"):
            monkeypatch.setattr(module, "datetime", Frozen)
    monkeypatch.setattr(repo, "now_iso", lambda: STAMP)
    from PySide6.QtCore import QCoreApplication, QEvent, QTimer
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    app = engine = main = conn = None
    old_font = old_palette = None
    options = getattr(request, "param", {})
    try:
        # Ownership starts before any engine/window/application allocation, including partial setup failures.
        journals = tmp_path / "invented-journals"
        journals.mkdir()
        settings = Settings(
            journal_dir=journals,
            data_dir=tmp_path / "invented-data",
            eddn_enabled=False,
            offline_mode=True,
            jobs_enabled=False,
            update_check=False,
            power="Arissa Lavigny-Duval",
            reference_system="Origin",
        )
        if options.get("unlocated"):
            settings.data_dir.mkdir()
            conn = db.connect(settings.db_path)
            schema.initialize(conn)
            conn.execute("BEGIN IMMEDIATE")
            for address, name, x in ((TARGET, "Cible", 100.0), (SUPPORT, "Appui", 117.0), (999900, "Origin", 0.0)):
                repo.upsert_system(conn, address, name, x, 0.0, 0.0, STAMP)
        else:
            with monkeypatch.context() as setup_patch:
                setup_patch.setattr(acquisition_fixture, "_afternoon", _owned_afternoon)
                conn = acquisition_fixture.setup_world(settings)
        assert conn.in_transaction
        for address in (TARGET, SUPPORT):
            repo.set_system_faction(conn, address, PRIMARY, "Boom", ["Boom"], "Industrial", STAMP)
            repo.set_system_factions(conn, address, _factions(), STAMP, "eddn")
            repo.record_faction_history(conn, address, _factions(), PRIMARY, [], STAMP, "eddn", zone_checked=True)
        conn.commit()
        conn.close()
        conn = None
        app = QApplication.instance() or QApplication([])
        old_font, old_palette = app.font(), app.palette()
        app.setStyle("Fusion")
        app.setPalette(app.style().standardPalette())
        app.setFont(QFont("Segoe UI", 9))
        i18n.install(options.get("language", "fr"))
        terms.install("fr")
        engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
        engine.start()
        engine.set_strategy_faction(PRIMARY)
        assert engine.flush_writes(10)
        if options.get("unlocated"):
            _feed(engine, "LoadGame", 10, Ship="python", ShipID=7)
            _feed(engine, "Loadout", 9, Ship="python", ShipID=7, CargoCapacity=8, Modules=[])
            _feed(engine, "GameModeChange", 8, GameMode="Operation")
            _feed(engine, "FactionKillBond", 7, Reward=1000)
        else:
            offset = 180 if options.get("surface") else 0
            _feed(
                engine,
                "Location",
                10 + offset,
                StarSystem="Cible",
                SystemAddress=TARGET,
                StarPos=[100.0, 0.0, 0.0],
                Powers=["Arissa Lavigny-Duval"],
                PowerplayState="Unoccupied",
                Docked=False,
            )
            _feed(engine, "Loadout", 9 + offset, Ship="lakonminer", ShipID=23, CargoCapacity=214, Modules=[])
            _feed(engine, "Cargo", 8 + offset, Vessel="Ship", Count=0, Inventory=[])
            _feed(engine, "MarketBuy", 7 + offset, Type="platinum", Count=1, TotalCost=1200, MarketID=92022)
        if options.get("first_error"):

            def fail(*_args: Any, **_kwargs: Any) -> Any:
                raise RuntimeError("Synthetic first guide failure")

            monkeypatch.setattr(engine, "guide", fail)
        engine._job_role_context()
        assert engine.role_snapshot() is not None
        main = MainWindow(engine, settings)
        main.timer.stop()
        main.strategy_page.view = engine.strategy()  # Actual native calculation, not manufactured cards.
        if not options.get("first_error") and not options.get("unlocated"):
            main.refresh_candidates_table(force=True)
        if not options.get("unlocated"):
            main.open_system(TARGET, "Cible", facet="todo", allow_enrichment=False)
        else:
            main.tabs.setCurrentWidget(main.here)
        main.show()
        app.processEvents()
        current = main.here if options.get("unlocated") else main.consulted
        current.refresh_guide()
        app.processEvents()
        yield app, engine, main
    finally:
        errors = []

        def finish(call: Callable[[], Any]) -> None:
            try:
                call()
            except Exception as error:  # Cleanup one failure must not abandon another owned resource.
                errors.append(error)

        if conn is not None:
            finish(conn.close)
        if main is not None:
            for timer in main.findChildren(QTimer):
                finish(timer.stop)
            finish(main.stop_views)
            finish(lambda: engine.unsubscribe(main.listener))
            finish(main._detach_back_filter)
            for auxiliary in (main.guide.mini, main.guide.popup, main.guide.dialog):
                if auxiliary is not None:
                    for timer in auxiliary.findChildren(QTimer):
                        finish(timer.stop)
                    finish(auxiliary.close)
                    finish(auxiliary.deleteLater)
                    finish(lambda owned=auxiliary: QCoreApplication.sendPostedEvents(owned, QEvent.Type.DeferredDelete))
            main.quitting = True
            finish(main.close)
        if engine is not None:
            completed = []
            finish(lambda: completed.append(engine.flush_writes(10)))
            finish(engine.stop)
            if completed and not completed[0]:
                errors.append(AssertionError("owned window writes did not finish"))
        if app is not None:
            if main is not None:
                finish(app.processEvents)
                finish(main.deleteLater)
                finish(lambda: QCoreApplication.sendPostedEvents(main, QEvent.Type.DeferredDelete))
            finish(app.processEvents)
            finish(lambda: app.clipboard().setText("Finished synthetic activity test"))
            if old_font is not None:
                finish(lambda: app.setFont(old_font))
                finish(lambda: app.setPalette(old_palette))
        i18n.install("fr")
        terms.install("fr")
        if errors:
            raise ExceptionGroup("owned activity fixture cleanup failed", errors)


def _feed(engine: Any, name: str, seconds_ago: int, **fields: Any) -> None:
    timestamp = (NOW - timedelta(seconds=seconds_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    context = getattr(engine, "_test_journal_context", None)
    if context is None:
        context = engine._test_journal_context = JournalContext()
    engine._on_rows(rows([{"timestamp": timestamp, "event": name, **fields}], context=context))


def _panel(app: Any, main: Any) -> Any:
    main.tabs.setCurrentWidget(main.consulted)
    main.consulted.show_facet("powerplay")
    panel = main.consulted.powerplay_panel.bgs_goal_panel
    panel.refresh()
    app.processEvents()
    return panel


def _select(combo: Any, value: Any) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    index = combo.findData(value)
    assert index >= 0
    combo.setFocus()
    QTest.keyClick(combo, Qt.Key.Key_Home)
    for _ in range(index):
        QTest.keyClick(combo, Qt.Key.Key_Down)
    assert combo.currentData() == value


def _edit_observe(app: Any, panel: Any, faction: str) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    if not panel.editor.isVisible():
        panel.edit_button.setFocus()
        QTest.keyClick(panel.edit_button, Qt.Key.Key_Space)
    app.processEvents()
    _select(panel.faction, faction)
    _select(panel.mode, "observe_state")
    _select(panel.state, "Boom")
    assert panel.apply_button.isEnabled()


def _apply(app: Any, engine: Any, main: Any, panel: Any) -> Any:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    faction = panel.faction.currentData()
    panel.apply_button.setFocus()
    QTest.keyClick(panel.apply_button, Qt.Key.Key_Space)
    assert engine.flush_writes(10)
    main.bgs_goal_ui.poll()
    app.processEvents()
    confirmed = main.bgs_goal_ui.confirmed[TARGET]
    feedback = main.bgs_goal_ui.feedback_for(panel)
    assert feedback is not None and feedback.committed
    assert confirmed.selected_faction == faction and confirmed.entry(faction).goal is not None
    assert engine.bgs_goal_context(TARGET).document == confirmed
    return confirmed


def _state(engine: Any) -> Any:
    conn = engine._read()
    try:
        return {
            **{table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table}")] for table in SIX_TABLES},
            "goals": [tuple(row) for row in conn.execute("SELECT key,value FROM meta WHERE key LIKE 'bgs:goals:v1:%'")],
            "requests": [tuple(row) for row in conn.execute("SELECT * FROM source_requests")],
        }
    finally:
        conn.close()


def test_bp01_bp02_native_confirmation_pair_exploration_and_commit_do_not_change_action(native: Any) -> None:
    app, engine, main = native
    panel = _panel(app, main)
    action = engine.activity_snapshot()
    empty = engine.bgs_goal_context(TARGET).document
    _edit_observe(app, panel, SECONDARY)
    assert engine.bgs_goal_context(TARGET).document == empty
    confirmed = _apply(app, engine, main, panel)
    assert confirmed.entry(SECONDARY).goal.state_key == "Boom"
    secondary = confirmed.entry(SECONDARY)
    _select(panel.faction, PRIMARY)
    assert main.bgs_goal_ui.confirmed[TARGET] == confirmed
    assert engine.activity_snapshot() is action
    _edit_observe(app, panel, PRIMARY)
    both = _apply(app, engine, main, panel)
    assert both.entry(SECONDARY) == secondary and both.entry(PRIMARY).goal.faction == PRIMARY
    _select(panel.faction, SECONDARY)
    assert engine.bgs_goal_context(TARGET).document == both
    assert engine.activity_snapshot() is action


def test_bp03_real_concurrent_cas_refuses_retained_draft_and_requires_review(native: Any, monkeypatch: Any) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    app, engine, main = native
    panel = _panel(app, main)
    _edit_observe(app, panel, SECONDARY)
    confirmed = _apply(app, engine, main, panel)
    _select(panel.state, "Famine")
    assert panel.apply_button.isEnabled()
    revision = panel._drafts[TARGET, SECONDARY].revision
    assert revision == confirmed.entry(SECONDARY).revision
    action = engine.activity_snapshot()
    held = Held(main, lambda name: name.startswith("bgs-goal:") or "bgs_consignes" in name)
    with monkeypatch.context() as patch:
        patch.setattr(main, "_request_view", held)
        concurrent = bgs_goals.Goal(TARGET, SECONDARY, "maintain_influence", influence_bounds=(0.3, 0.7))
        handle = engine.set_bgs_goal(concurrent, expected_pair_revision=revision, request_id="invented-concurrent")
        assert engine.flush_writes(10) and handle.done.is_set() and handle.committed
        assert handle.receipt.pair_revision == revision + 1
        app.processEvents()
        assert panel._drafts[TARGET, SECONDARY].revision == revision and panel.apply_button.isEnabled()
        QTest.keyClick(panel.apply_button, Qt.Key.Key_Space)
        assert engine.flush_writes(10)
        main.bgs_goal_ui.poll()
        app.processEvents()
        feedback = main.bgs_goal_ui.feedback_for(panel)
        assert feedback.phase == "conflict" and not feedback.committed
        assert engine.bgs_goal_context(TARGET).document.entry(SECONDARY).goal == concurrent
        assert not panel.apply_button.isEnabled() and panel._editing_faction == SECONDARY
        assert engine.activity_snapshot() is action
    panel.retry_button.setFocus()
    QTest.keyClick(panel.retry_button, Qt.Key.Key_Space)
    app.processEvents()
    assert panel._drafts[TARGET, SECONDARY].revision == revision + 1
    assert panel.apply_button.isEnabled()


def test_bp04_native_corrupt_read_and_late_failure_do_not_erase_the_received_action(
    native: Any, monkeypatch: Any
) -> None:
    app, engine, main = native
    panel = _panel(app, main)
    _edit_observe(app, panel, SECONDARY)
    confirmed = _apply(app, engine, main, panel)
    key = f"bgs:goals:v1:{TARGET}"
    conn = db.connect(engine.settings.db_path)
    original = repo.get_meta(conn, key)
    action = engine.activity_snapshot()
    held = Held(main, lambda name: name == panel._view_name)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, key, '{"version":400}')
        conn.commit()
        with monkeypatch.context() as patch:
            patch.setattr(main, "_request_view", held)
            main.bgs_goal_ui.invalidate(TARGET)
            failure, deliver_failure = held.take(panel._view_name, latest=True)
            assert failure.error is not None
            deliver_failure(failure)
            assert main.bgs_goal_ui.read_error_for(TARGET) and not panel.apply_button.isEnabled()
            assert repo.get_meta(conn, key) == '{"version":400}'
            panel.refresh()
            late_failure, deliver_late = held.take(panel._view_name, latest=True)
            conn.execute("BEGIN IMMEDIATE")
            repo.set_meta(conn, key, original)
            conn.commit()
            panel.refresh()
            fresh, deliver_fresh = held.take(panel._view_name, latest=True)
            assert fresh.error is None and fresh.value.document == confirmed
            deliver_fresh(fresh)
            deliver_late(late_failure)
            assert main.bgs_goal_ui.read_error_for(TARGET) is None
        assert engine.activity_snapshot() is action and main.bgs_goal_ui.confirmed[TARGET] == confirmed
        assert repo.get_meta(conn, key) == original
    finally:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, key, original)
        conn.commit()
        conn.close()


def test_bp05_actual_acquisition_copy_is_from_target_and_has_no_side_effect(native: Any) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    app, engine, main = native
    sheet = main.consulted
    sheet.show_facet("todo")
    advice = sheet._acquisition_advice
    assert advice is not None and advice.copy_name == "Appui"
    assert advice.distance_ly == 17 and advice.distance_origin == "consulted_target"
    assert sheet.acquisition_advice_copy.isEnabled()
    before = (_state(engine), engine.reference_system, engine.activity_snapshot(), list(main.history), sheet.facet())
    for key in (Qt.Key.Key_Space, Qt.Key.Key_Return):
        app.clipboard().setText("Synthetic support sentinel")
        sheet.acquisition_advice_copy.setFocus()
        QTest.keyClick(sheet.acquisition_advice_copy, key)
        assert app.clipboard().text() == "Appui"
    app.clipboard().setText("Synthetic click sentinel")
    QTest.mouseClick(sheet.acquisition_advice_copy, Qt.MouseButton.LeftButton)
    assert app.clipboard().text() == "Appui"
    assert (
        _state(engine),
        engine.reference_system,
        engine.activity_snapshot(),
        list(main.history),
        sheet.facet(),
    ) == before
    assert before[0]["requests"] == []


def test_bp06_real_market_commit_refuses_old_copy_and_guide_reply(native: Any, monkeypatch: Any) -> None:
    app, engine, main = native
    sheet = main.consulted
    held = Held(main, lambda name: name == sheet._view("guide"))
    with monkeypatch.context() as patch:
        patch.setattr(main, "_request_view", held)
        sheet.refresh_guide()
        old, deliver_old = held.take(sheet._view("guide"))
        handle = engine.set_markets_excluded(TARGET, (acquisition_fixture.AMBER,))
        assert engine.flush_writes(10) and handle.done.is_set() and handle.committed
        app.processEvents()
        assert not sheet.acquisition_advice_copy.isEnabled()
        app.clipboard().setText("Synthetic pending sentinel")
        sheet.copy_acquisition_name()
        assert app.clipboard().text() == "Synthetic pending sentinel"
        fresh, deliver_fresh = held.take(sheet._view("guide"), latest=True)
        assert not fresh.get("error") and fresh["market_selection_stamp"] != old["market_selection_stamp"]
        deliver_fresh(fresh)
        admitted = sheet._guide_admitted_key, sheet._guide_admitted_seq
        advice = sheet._acquisition_advice
        assert advice is not None and advice.copy_name == "Appui" and sheet.acquisition_advice_copy.isEnabled()
        deliver_old(old)
        assert (sheet._guide_admitted_key, sheet._guide_admitted_seq) == admitted
        assert sheet._acquisition_advice is advice


def test_bp07_memory_only_tick_preserves_goal_acquisition_editor_and_native_controls(
    native: Any, monkeypatch: Any
) -> None:
    app, engine, main = native
    panel = _panel(app, main)
    _edit_observe(app, panel, SECONDARY)
    confirmed = _apply(app, engine, main, panel)
    sheet = main.consulted
    sheet.refresh_guide()
    app.processEvents()
    advice = sheet._acquisition_advice
    assert advice is not None and advice.copy_name == "Appui"
    _select(panel.mode, "maintain_influence")
    panel.lower.setText("11")
    panel.upper.setText("20")
    panel.lower.setFocus()
    panel.lower.setSelection(0, 1)
    scroll = panel.editor_scroll.verticalScrollBar()
    scroll.setValue(scroll.maximum())
    draft = (
        panel.lower.text(),
        panel.upper.text(),
        panel.lower.selectionStart(),
        panel.lower.selectedText(),
        scroll.value(),
        app.focusWidget(),
    )
    _feed(engine, "MarketSell", 1, Type="platinum", Count=1, TotalSale=57000, MarketID=92022)
    before = _state(engine)
    controls = (
        sheet.verdict_rigs.text(),
        sheet.verdict_rigs.isHidden(),
        sheet.rigs_recovered.isHidden(),
        sheet.verdict_warning.text(),
        sheet.acquisition_advice_copy.isEnabled(),
        sheet.facet(),
    )
    received = engine.activity_snapshot()

    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the new activity paint performed another owner's work")

    with monkeypatch.context() as patch:
        for owner, names in (
            (engine, ("_read", "guide", "bgs_goal_context")),
            (engine.live, ("snapshot", "_refresh_hold", "feed_rows")),
            (
                sheet,
                (
                    "_apply_banner",
                    "_show_rigs",
                    "_show_acquisition_advice",
                    "_acquisition_context",
                    "_refresh_local_consignes",
                ),
            ),
            (present, ("local_consignes_document",)),
            (db, ("connect", "connect_readonly")),
        ):
            for name in names:
                patch.setattr(owner, name, forbidden)
        patch.setattr(builtins, "open", forbidden)
        patch.setattr(Path, "read_text", forbidden)
        patch.setattr(Path, "read_bytes", forbidden)
        for _ in range(5):
            sheet.refresh_observed_banner()
        assert engine.activity_snapshot() is received
        assert sheet.verdict_word.text() == "Vente"
        assert "12:41:59 UTC" in sheet.verdict_phrase.text()
        assert "gain en mérites inconnu" in sheet.verdict_yield.text()
    assert _state(engine) == before and main.bgs_goal_ui.confirmed[TARGET] == confirmed
    assert sheet._acquisition_advice is advice
    assert (
        panel.lower.text(),
        panel.upper.text(),
        panel.lower.selectionStart(),
        panel.lower.selectedText(),
        scroll.value(),
        app.focusWidget(),
    ) == draft
    assert (
        sheet.verdict_rigs.text(),
        sheet.verdict_rigs.isHidden(),
        sheet.rigs_recovered.isHidden(),
        sheet.verdict_warning.text(),
        sheet.acquisition_advice_copy.isEnabled(),
        sheet.facet(),
    ) == controls


def test_a_real_guide_computed_before_a_new_action_cannot_restore_its_old_banner(native: Any, monkeypatch: Any) -> None:
    app, engine, main = native
    sheet = main.consulted
    held = Held(main, lambda name: name == sheet._view("guide"))
    with monkeypatch.context() as patch:
        patch.setattr(main, "_request_view", held)
        sheet.refresh_guide()
        old, deliver = held.take(sheet._view("guide"))
        _feed(engine, "MarketSell", 1, Type="platinum", Count=1, TotalSale=57000, MarketID=92022)
        # The native local-context guard may reject the old guide entirely. A new actual compute is then required.
        deliver(old)
        if sheet._loading is not None or sheet._guide_stale:
            sheet.refresh_guide()
            fresh, deliver_fresh = held.take(sheet._view("guide"), latest=True)
            deliver_fresh(fresh)
        sheet.refresh_observed_banner()
        assert sheet.verdict_word.text() == "Vente" and "12:41:59 UTC" in sheet.verdict_phrase.text()


def test_native_navigation_loading_and_old_reply_cannot_transplant_current_action(
    native: Any, monkeypatch: Any
) -> None:
    app, engine, main = native
    sheet = main.consulted
    held = Held(main, lambda name: name == sheet._view("guide"))
    with monkeypatch.context() as patch:
        patch.setattr(main, "_request_view", held)
        sheet.refresh_guide()
        old, deliver_old = held.take(sheet._view("guide"))
        main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
        app.processEvents()
        assert sheet._loading is not None
        loading = sheet.verdict_word.text(), sheet.verdict_phrase.text(), sheet._loading
        sheet.refresh_observed_banner()
        assert (sheet.verdict_word.text(), sheet.verdict_phrase.text(), sheet._loading) == loading
        fresh, deliver_fresh = held.take(sheet._view("guide"), latest=True)
        deliver_fresh(fresh)
        assert sheet.guide_address == SUPPORT and sheet._loading is None
        assert sheet.verdict_word.text() == "Aucune action identifiée" and sheet.hold_text.isHidden()
        admitted = sheet._guide_admitted_key, sheet._guide_admitted_seq
        deliver_old(old)
        assert sheet.guide_address == SUPPORT and (sheet._guide_admitted_key, sheet._guide_admitted_seq) == admitted
        assert sheet.verdict_word.text() == "Aucune action identifiée"


def test_native_action_received_during_composition_is_not_painted_from_the_old_snapshot(
    native: Any, monkeypatch: Any
) -> None:
    _app, engine, main = native
    sheet = main.consulted
    sheet.refresh_observed_banner()
    before = sheet.verdict_word.text(), sheet.verdict_phrase.text()
    real = present.observed_banner
    packet = [
        {
            "timestamp": "2026-10-03T12:41:59Z",
            "event": "MarketSell",
            "Type": "platinum",
            "Count": 1,
            "TotalSale": 57000,
            "MarketID": 92022,
        }
    ]

    def receive_during_compose(*args: Any, **kwargs: Any) -> Any:
        result = real(*args, **kwargs)
        engine.live.feed_rows(rows(packet, context=engine._test_journal_context))
        return result

    with monkeypatch.context() as patch:
        patch.setattr(present, "observed_banner", receive_during_compose)
        sheet.refresh_observed_banner()
    assert engine.activity_snapshot().actions[0].event == "MarketSell"
    assert (sheet.verdict_word.text(), sheet.verdict_phrase.text()) == before
    sheet.refresh_observed_banner()
    assert sheet.verdict_word.text() == "Vente" and "12:41:59 UTC" in sheet.verdict_phrase.text()


@pytest.mark.parametrize("native", [{"language": "fr"}, {"language": "en"}], indirect=True)
@pytest.mark.parametrize("simultaneous", [False, True])
def test_native_observed_age_follows_interface_language_without_a_new_read(native, monkeypatch, simultaneous):
    _app, engine, main = native
    sheet = main.consulted
    if simultaneous:
        _feed(engine, "MarketSell", 7, Type="platinum", Count=1, TotalSale=57000, MarketID=92022)
    snapshot = engine.activity_snapshot()
    assert len(observed_activity.matching_actions(snapshot, TARGET)) == (2 if simultaneous else 1)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("The activity repaint must not read data")

    with monkeypatch.context() as patch:
        patch.setattr(engine, "_read", forbidden)
        patch.setattr(db, "connect", forbidden)
        patch.setattr(db, "connect_readonly", forbidden)
        sheet.refresh_observed_banner()
        phrase = sheet.observed_phrase.text()
        assert ("03/10 12:41:53 UTC" if i18n.current() == "fr" else "3 Oct 12:41:53 UTC") in phrase
        assert ("à l'instant" if i18n.current() == "fr" else "just now") in phrase
        assert engine.activity_snapshot() is snapshot


@pytest.mark.parametrize("native", [{"first_error": True}], indirect=True)
def test_first_actual_guide_error_with_no_legacy_address_keeps_the_admitted_action(native: Any) -> None:
    _app, engine, main = native
    sheet = main.consulted
    assert sheet.guide_address is None and sheet._loading is None
    assert sheet._observed_admission[0][0][4][0] == TARGET
    assert sheet.verdict_word.text() == "Achat"
    assert sheet.observed_phrase.isVisible() and "12:41:53 UTC" in sheet.observed_phrase.text()
    assert "source : journaux" in sheet.verdict_yield.text()
    assert engine.activity_snapshot().actions[0].context.address == TARGET


def test_fresh_real_error_uses_its_new_target_and_refuses_the_old_error(native: Any, monkeypatch: Any) -> None:
    app, engine, main = native
    sheet = main.consulted
    held = Held(main, lambda name: name == sheet._view("guide"))

    def fail(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("Synthetic owner guide read failure")

    with monkeypatch.context() as patch:
        patch.setattr(engine, "guide", fail)
        patch.setattr(main, "_request_view", held)
        sheet.refresh_guide()
        old, deliver_old = held.take(sheet._view("guide"), latest=True)
        assert old.get("error") and old["key"][4][0] == TARGET
        _feed(engine, "FSDJump", 6, StarSystem="Appui", SystemAddress=SUPPORT, StarPos=[117.0, 0.0, 0.0])
        _feed(engine, "MarketSell", 5, Type="platinum", Count=1, TotalSale=57000)
        main.open_system(SUPPORT, "Appui", facet="todo", allow_enrichment=False)
        fresh, deliver_fresh = held.take(sheet._view("guide"), latest=True)
        assert fresh.get("error") and fresh["key"][4][0] == SUPPORT
        deliver_fresh(fresh)
        assert sheet._loading is None and sheet.guide_address != SUPPORT
        assert sheet.verdict_word.text() == "Vente" and "12:41:55 UTC" in sheet.observed_phrase.text()
        admitted = sheet._guide_admitted_key, sheet._guide_admitted_seq, sheet._observed_admission
        deliver_old(old)
        assert (sheet._guide_admitted_key, sheet._guide_admitted_seq, sheet._observed_admission) == admitted
        assert sheet.verdict_word.text() == "Vente" and "12:41:55 UTC" in sheet.observed_phrase.text()


@pytest.mark.parametrize("native", [{"unlocated": True}], indirect=True)
def test_actual_operation_without_a_galactic_address_has_an_explicit_limit(native: Any) -> None:
    _app, engine, main = native
    sheet = main.here
    assert engine.live.snapshot(NOW).get("system_address") is None
    assert sheet._observed_admission[0][0][4] is None and sheet.guide_address is None
    sheet.refresh_observed_banner()
    assert sheet.verdict_word.text() == "Récompense de combat"
    assert "12:41:53 UTC" in sheet.observed_phrase.text()
    assert "aucun système indiqué" in sheet.verdict_yield.text()
    assert "source : journaux" in sheet.verdict_yield.text() and sheet.observed_hold.isHidden()


@pytest.mark.parametrize("native", [{"unlocated": True}], indirect=True)
def test_empty_unlocated_receipt_removes_the_previous_action_without_reading_owners(
    native: Any, monkeypatch: Any
) -> None:
    _app, engine, main = native
    owner = main.here
    assert owner.verdict_word.text() == "Récompense de combat" and owner._banner is None
    empty = replace(engine.activity_snapshot(), actions=(), cargo=observed_activity.Cargo())

    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("An empty action paint must not read or replay another owner")

    monkeypatch.setattr(engine, "activity_snapshot", lambda: empty)
    for name in ("guide", "rig_range", "surface_status", "bgs_goal_context"):
        monkeypatch.setattr(engine, name, forbidden)
    monkeypatch.setattr(engine.live, "snapshot", forbidden)
    for name in ("_apply_banner", "_show_rigs", "_show_acquisition_advice", "refresh_guide"):
        monkeypatch.setattr(owner, name, forbidden)
    owner.refresh_observed_banner()
    assert owner.here_banner_frame.isHidden() and owner._observed_banner is None
    assert owner.observed_phrase.isHidden() and owner.observed_phrase.text() == ""
    assert owner.observed_hold.isHidden() and owner.observed_hold.text() == ""
    assert owner.hold_gauge.isHidden() and owner.verdict_word.text() == ""


def test_bp06_native_mining_profile_commit_cannot_reuse_the_old_support_copy(native: Any, monkeypatch: Any) -> None:
    app, engine, main = native
    sheet = main.consulted
    held = Held(main, lambda name: name == sheet._view("guide"))
    action = engine.activity_snapshot()
    original = engine.mining_methods
    try:
        with monkeypatch.context() as patch:
            patch.setattr(main, "_request_view", held)
            sheet.refresh_guide()
            old, deliver_old = held.take(sheet._view("guide"), latest=True)
            engine.set_mining_methods({"planetary"})
            assert engine.flush_writes(10)
            app.processEvents()
            sheet.refresh_guide()
            assert not sheet.acquisition_advice_copy.isEnabled()
            app.clipboard().setText("Synthetic profile sentinel")
            sheet.copy_acquisition_name()
            assert app.clipboard().text() == "Synthetic profile sentinel"
            fresh, deliver_fresh = held.take(sheet._view("guide"), latest=True)
            assert not fresh.get("error") and fresh["acquisition_context"] != old["acquisition_context"]
            deliver_fresh(fresh)
            admitted = sheet._guide_admitted_key, sheet._guide_admitted_seq
            deliver_old(old)
            assert (sheet._guide_admitted_key, sheet._guide_admitted_seq) == admitted
            assert not sheet.acquisition_advice_copy.isEnabled()
            assert engine.activity_snapshot() is action
    finally:
        engine.set_mining_methods(original)
        assert engine.flush_writes(10)


def test_bp06_native_game_terms_commit_refuses_an_old_language_reply(native: Any, monkeypatch: Any) -> None:
    app, engine, main = native
    sheet = main.consulted
    held = Held(main, lambda name: name == sheet._view("guide"))
    original = engine.game_terms()
    try:
        with monkeypatch.context() as patch:
            patch.setattr(main, "_request_view", held)
            sheet.refresh_guide()
            old, deliver_old = held.take(sheet._view("guide"), latest=True)
            engine.set_game_terms("en")
            assert engine.flush_writes(10)
            app.processEvents()
            assert terms.current() == "en"
            sheet.refresh_guide()
            app.clipboard().setText("Synthetic language sentinel")
            sheet.copy_acquisition_name()
            assert app.clipboard().text() == "Synthetic language sentinel"
            fresh, deliver_fresh = held.take(sheet._view("guide"), latest=True)
            assert not fresh.get("error") and fresh["key"] != old["key"]
            deliver_fresh(fresh)
            admitted = sheet._guide_admitted_key, sheet._guide_admitted_seq
            advice = sheet._acquisition_advice
            assert advice is not None and advice.copy_name == "Appui"
            deliver_old(old)
            assert (sheet._guide_admitted_key, sheet._guide_admitted_seq) == admitted
            assert sheet._acquisition_advice is advice
    finally:
        engine.set_game_terms(original)
        assert engine.flush_writes(10)
        app.processEvents()


def test_bp06_different_native_support_observations_replace_only_the_fresh_copy(native: Any, monkeypatch: Any) -> None:
    app, engine, main = native
    sheet = main.consulted
    held = Held(main, lambda name: name == sheet._view("guide"))
    with monkeypatch.context() as patch:
        patch.setattr(main, "_request_view", held)
        sheet.refresh_guide()
        old, deliver_old = held.take(sheet._view("guide"), latest=True)
        conn = db.connect(engine.settings.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            power = engine.power
            repo.record_pp_observation(
                conn, PPObservation(SUPPORT, "Appui", STAMP, None, "eddn", "FSDJump", power, "Exploited", [power])
            )
            repo.upsert_system(conn, 999900, "Origin", 118.0, 0.0, 0.0, STAMP)
            repo.record_pp_observation(
                conn, PPObservation(999900, "Origin", STAMP, None, "eddn", "FSDJump", power, "Fortified", [power])
            )
            acquisition_fixture._ring(conn, 999900, "Origin", 3, "Origin 3", [("Origin 3 A Ring", "eRingClass_Icy")])
            repo.upsert_ring_signals(conn, 999900, "Origin", 3, "Origin 3 A Ring", {"bromellite": 2}, STAMP, "journal")
            conn.commit()
        finally:
            conn.close()
        sheet.refresh_guide()
        fresh, deliver_fresh = held.take(sheet._view("guide"), latest=True)
        assert not fresh.get("error")
        deliver_fresh(fresh)
        advice = sheet._acquisition_advice
        assert advice is not None and advice.source_address == 999900 and advice.copy_name == "Origin"
        assert advice.distance_ly == 18 and advice.distance_origin == "consulted_target"
        admitted = sheet._guide_admitted_key, sheet._guide_admitted_seq
        deliver_old(old)
        assert (sheet._guide_admitted_key, sheet._guide_admitted_seq) == admitted
        assert sheet._acquisition_advice is advice
        app.clipboard().setText("Synthetic changed support sentinel")
        sheet.copy_acquisition_name()
        assert app.clipboard().text() == "Origin"


@pytest.mark.parametrize("native", [{"surface": True}], indirect=True)
def test_native_applicable_alarm_recovery_route_stop_and_escape_survive_activity_paint(native: Any) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from emerit.app import guide_qt
    from emerit.journal.status import FLAG_HAS_LAT_LONG, FLAG_IN_SRV

    app, engine, main = native
    body, radius = "Cible 1", 1_200_000.0
    conn = db.connect(engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.upsert_body(conn, TARGET, "Cible", 1, body, "Rocky body", "rocky", True, 1200.0, 0.12, STAMP, "journal")
        for ago in (140, 80, 20):
            timestamp = (NOW - timedelta(seconds=ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
            repo.insert_ground_sample(
                conn, timestamp, "harvest", TARGET, body, 0.0, 0.0, 0.0, 90.0, radius, "srv", "iridium", 11
            )
        conn.commit()
    finally:
        conn.close()
    status_path = engine.settings.journal_dir / "Status.json"
    status_path.write_text(
        json.dumps(
            {
                "event": "Status",
                "timestamp": STAMP,
                "Flags": FLAG_HAS_LAT_LONG | FLAG_IN_SRV,
                "Flags2": 0,
                "BodyName": body,
                "Latitude": 0.0,
                "Longitude": math.degrees(4400 / radius),
                "Altitude": 0.0,
                "Heading": 90.0,
                "PlanetRadius": radius,
            }
        ),
        encoding="utf-8",
    )
    _feed(engine, "ApproachBody", 181, Body=body, BodyType="Planet", BodyID=1)
    vehicle = next(iter(engine.rules.rhino.vehicles))
    _feed(engine, "LaunchSRV", 180, SRVType=vehicle, Loadout="default", ID=1, PlayerControlled=True)
    for ago in range(19, 8, -1):
        _feed(engine, "MiningRefined", ago, Type="iridium")
    assert engine.live.sortie()["vehicle"] == vehicle
    rigs = engine.rig_range()
    assert rigs is not None and rigs.farthest_m > engine.rules.rhino.rig_alert_m
    sheet = main.consulted
    sheet.refresh_guide()
    app.processEvents()
    assert sheet.verdict_rigs_row.isVisible() and sheet.rigs_recovered.isVisible()
    assert sheet.rigs_ground_link.isVisible()
    alarm = sheet.verdict_rigs.text(), sheet.verdict_rigs.styleSheet(), sheet.rigs_recovered.text()
    target = guide.Step(body, 0.0, 0.0, system_address=TARGET, system="Cible", radius=radius)
    main.guide.go_to(target)
    assert engine.flush_writes(10)
    app.processEvents()
    assert engine.route().current is not None and main.guide.bar.stop_button.isVisible()
    route = engine.route()
    _feed(engine, "ShipTargeted", 1, ScanStage=3, Ship="sidewinder", TargetLocked=True, PilotRank="Expert")
    sheet.refresh_observed_banner()
    assert sheet.verdict_word.text() == "Scan complet"
    assert (sheet.verdict_rigs.text(), sheet.verdict_rigs.styleSheet(), sheet.rigs_recovered.text()) == alarm
    assert engine.route() == route
    main.guide.bar.stop_button.setFocus()
    QTest.keyClick(main.guide.bar.stop_button, Qt.Key.Key_Space)
    assert engine.flush_writes(10)
    app.processEvents()
    assert engine.route().current is None and engine.route().steps == route.steps
    engine.start_route()
    assert engine.flush_writes(10)
    app.processEvents()
    assert engine.route().current is not None
    main.activateWindow()
    app.processEvents()
    main.guide.bar.stop_button.setFocus()
    app.processEvents()
    assert main.isActiveWindow() and main.guide.bar.stop_button.hasFocus()
    QTest.keyClick(main.guide.bar.stop_button, Qt.Key.Key_Escape)
    assert engine.flush_writes(10)
    app.processEvents()
    assert engine.route().current is None and engine.route().steps == route.steps
    sheet.rigs_recovered.setFocus()
    QTest.keyClick(sheet.rigs_recovered, Qt.Key.Key_Space)
    assert engine.flush_writes(10)
    app.processEvents()
    sheet._refresh_rigs()  # Native alarm/recovery owner, measured separately from B paint.
    assert engine.rigs_recovered() and engine.rig_range() is None
    assert sheet.rigs_recovered.text() == i18n.interface().pgettext("défaire", "Annuler")
    sheet.refresh_observed_banner()
    assert sheet.rigs_recovered.text() == i18n.interface().pgettext("défaire", "Annuler")
    QTest.keyClick(sheet.rigs_recovered, Qt.Key.Key_Space)
    assert engine.flush_writes(10)
    app.processEvents()
    sheet._refresh_rigs()
    assert not engine.rigs_recovered() and engine.rig_range() is not None
    assert sheet.rigs_recovered.text() == i18n.tr(guide_qt.RIGS_RECOVERED_WORDS)


def test_observed_dates_limits_and_five_primary_groups_wrap_and_keep_secondary_advice_native(native: Any) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    app, engine, main = native
    sheet = main.consulted
    main.resize(944, 800)
    app.processEvents()
    sheet.refresh_observed_banner()
    assert sheet.observed_phrase.isVisible() and sheet.observed_phrase.wordWrap()
    assert sheet.verdict_yield.isVisible() and sheet.verdict_yield.wordWrap()
    assert sheet.observed_hold.isVisible() and sheet.observed_hold.wordWrap()
    assert "12:41:53 UTC" in sheet.observed_phrase.text()
    assert "source : journaux" in sheet.verdict_yield.text()
    assert not sheet.banner_details_toggle.isChecked() and not sheet.banner_details.isVisible()
    assert sheet.banner_details_toggle.text().endswith(")") and "(" in sheet.banner_details_toggle.text()
    groups = (
        sheet.observed_phrase.isVisible(),
        sheet.verdict_yield.isVisible(),
        sheet.observed_hold.isVisible(),
        sheet.verdict_rigs_row.isVisible(),
        sheet.acquisition_advice_row.isVisible(),
    )
    assert sum(groups) <= 5 and sheet.acquisition_advice_copy.isVisible()
    before = engine.activity_snapshot(), _state(engine)
    sheet.banner_details_toggle.setFocus()
    QTest.keyClick(sheet.banner_details_toggle, Qt.Key.Key_Space)
    assert sheet.banner_details.isVisible() and sheet.banner_details_toggle.isChecked()
    sheet.refresh_observed_banner()
    assert sheet.banner_details.isVisible() and sheet.banner_details_toggle.hasFocus()
    QTest.keyClick(sheet.banner_details_toggle, Qt.Key.Key_Space)
    assert not sheet.banner_details.isVisible()
    assert (engine.activity_snapshot(), _state(engine)) == before


def test_ranking_pauses_only_while_the_open_sheet_is_waiting_for_its_first_content(native, monkeypatch, caplog):
    import logging

    from emerit.app import engine as engine_module
    from emerit.app.qt import MainWindow

    app, engine, main = native
    queued = []

    class Queue:
        def request(self, name, compute):
            queued.append((name, compute))

        def hurry(self, name):
            pass

    queue = Queue()
    real_worker = MainWindow._view_worker
    monkeypatch.setattr(
        MainWindow,
        "_view_worker",
        lambda window, name: (
            queue if name in ("consulted:guide", "consulted:here_powerplay") else real_worker(window, name)
        ),
    )
    monkeypatch.setattr(engine_module, "VISIBLE_READ_PACE_SECONDS", 0)
    caplog.set_level(logging.INFO, logger="emerit.navigation")
    main.open_system(SUPPORT, "Appui", facet="powerplay", allow_enrichment=False)
    visit = main._navigation_visit
    assert visit.address == SUPPORT and visit.available is None
    assert queued and not visit.yield_to_priority_read(0)

    def counted_yields():
        engine._pace()
        return sum("event=ranking_yield" in record.getMessage() for record in caplog.records)

    def read():
        assert counted_yields() == 1
        main.hide()
        assert counted_yields() == 1
        main.show()
        app.processEvents()
        assert counted_yields() == 2
        visit.content("received", 1, 0, painted=False)
        assert counted_yields() == 2
        return "complete"

    main._request_view("consulted:guide", read, lambda result: None)
    assert queued[-1][1]() == "complete"
    assert counted_yields() == 2


def test_visible_strategy_work_borrows_ranking_time_only_inside_its_own_board(native, monkeypatch, caplog):
    import logging

    from emerit import strategy
    from emerit.app import engine as engine_module
    from emerit.app import navigation_trace
    from emerit.app.qt import MainWindow

    app, engine, main = native
    page = main.strategy_page
    main.tabs.setCurrentWidget(page)
    page.show_subtab("now")
    app.processEvents()
    visit = main._navigation_visit
    assert visit.painted and not visit.waiting_for_content
    queued, observations = [], []

    class Queue:
        def request(self, name, compute):
            queued.append(compute)

    real_worker = MainWindow._view_worker
    monkeypatch.setattr(MainWindow, "_view_worker", lambda w, n: Queue() if n == "strategy" else real_worker(w, n))
    monkeypatch.setattr(engine_module, "VISIBLE_READ_PACE_SECONDS", 0)
    caplog.set_level(logging.INFO, logger="emerit.navigation")
    original_context, original_build, prefs_from = strategy._context, strategy.build, engine._strategy_prefs_from

    def prefs(conn):
        observations.append(("prefs", visit.yield_to_priority_read(0)))
        return prefs_from(conn)

    def context(*args, **kwargs):
        observations.append(("observations", visit.yield_to_priority_read(0)))
        return original_context(*args, **kwargs)

    def cards(*args, **kwargs):
        observations.append(("cards", visit.yield_to_priority_read(0)))
        return original_build(*args, **kwargs)

    monkeypatch.setattr(engine, "_strategy_prefs_from", prefs)
    monkeypatch.setattr(strategy, "_context", context)
    monkeypatch.setattr(strategy, "build", cards)
    page.refresh(dashboard_only=True)
    read = queued.pop()
    assert not visit.yield_to_priority_read(0) and engine._priority_visit is visit
    main.hide()
    assert isinstance(read().value, navigation_trace.ReadCancelled)
    assert not observations and not visit.yield_to_priority_read(0)
    main.show()
    app.processEvents()
    assert len(queued) == 1
    observations.clear()
    read = queued.pop()
    assert isinstance(read().value, dict)
    assert (
        ("prefs", False) in observations and ("observations", True) in observations and ("cards", True) in observations
    )
    assert not visit.yield_to_priority_read(0)
    assert any(f"event=ranking_yield request={read.number} " in r.getMessage() for r in caplog.records)

    def replace_request(*args, **kwargs):
        if superseded:
            assert not visit.yield_to_priority_read(0)
            return original_build(*args, **kwargs)
        assert visit.yield_to_priority_read(0)
        page.refresh(dashboard_only=True)
        assert visit.yield_to_priority_read(0)
        stale_same_context = queued.pop()
        page.mark_stale()
        assert not visit.yield_to_priority_read(0)
        page.refresh(force=True, dashboard_only=True)
        superseded.append(stale_same_context)
        return original_build(*args, **kwargs)

    superseded = []
    page.refresh(dashboard_only=True)
    monkeypatch.setattr(strategy, "build", replace_request)
    retired = queued.pop()()
    assert isinstance(retired.value, navigation_trace.ReadCancelled) and retired.value.reason == "source_revision"
    previous = page.view
    page.apply_view(retired)
    assert page.view is previous
    monkeypatch.setattr(strategy, "build", cards)
    assert superseded
    observations.clear()
    assert isinstance(superseded[0]().value, navigation_trace.ReadCancelled)
    assert observations == []
    observations.clear()
    assert isinstance(queued.pop()().value, dict)
    assert ("cards", True) in observations
    page.refresh(dashboard_only=True)
    stale = queued.pop()
    page.show_subtab("plan")
    assert main._navigation_visit.facet == "plan" and main._navigation_visit is not visit
    observations.clear()
    assert isinstance(stale().value, dict)
    assert observations and not any(active for _, active in observations)
    observations.clear()
    engine.strategy()
    assert observations and not any(active for _, active in observations)


def test_replacing_board_inputs_interrupts_running_sql_and_releases_the_reader(caplog):
    import logging
    import sqlite3
    from contextlib import closing

    from emerit.app import navigation_trace

    visit = navigation_trace.select(None, "strategy", "now")
    query = "WITH RECURSIVE n(v) AS (VALUES(0) UNION ALL SELECT v+1 FROM n WHERE v<20000) SELECT MAX(v) FROM n"
    caplog.set_level(logging.INFO, logger="emerit.navigation")
    with closing(sqlite3.connect(":memory:")) as reader:

        def calculate():
            with navigation_trace.dashboard_work(reader), navigation_trace.phase("strategy_observations"):
                return reader.execute(query).fetchone()[0]

        reader.set_trace_callback(lambda sql: visit.supersede_board_reads() if sql == query else None)
        with pytest.raises(navigation_trace.ReadCancelled, match="source_revision"):
            navigation_trace.Read(visit, "strategy", calculate)()
        reader.set_trace_callback(None)
        assert reader.execute(query).fetchone()[0] == 20000
        assert navigation_trace.Read(visit, "strategy", calculate)() == 20000
    assert any("component=strategy_observations state=source_revision" in r.getMessage() for r in caplog.records)


def test_ending_a_board_request_wakes_the_ranking_even_when_another_request_is_active(monkeypatch):
    import threading
    from contextlib import ExitStack

    from emerit.app import navigation_trace

    visit = navigation_trace.select(None, "strategy", "plan")
    visit.window_visible(True)
    sleeping, finished = threading.Event(), threading.Event()
    wait = visit._condition.wait

    def waiting(timeout):
        sleeping.set()
        return wait(timeout)

    def pace():
        visit.yield_to_priority_read(30)
        finished.set()

    monkeypatch.setattr(visit._condition, "wait", waiting)
    with ExitStack() as first:
        first.enter_context(visit.board_work(1))
        worker = threading.Thread(target=pace)
        worker.start()
        try:
            assert sleeping.wait(5)
            with visit.board_work(2):
                with pytest.raises(ValueError, match="synthetic"):
                    with visit.board_work(3):
                        raise ValueError("synthetic")
                assert not finished.is_set()
                first.close()
                assert finished.wait(5) and visit.yield_to_priority_read(0)
        finally:
            visit.window_visible(False)
            worker.join(10)
    assert finished.is_set() and not worker.is_alive()


def test_leaving_a_cold_sheet_and_a_failed_reader_both_release_ranking():
    from emerit.app import navigation_trace

    first = navigation_trace.select(None, "consulted", "todo", SUPPORT)
    first.window_visible(True)

    def fail():
        assert first.yield_to_priority_read(0)
        raise ValueError("synthetic read failure")

    with pytest.raises(ValueError, match="synthetic read failure"):
        first.first_read(fail)
    assert not first.yield_to_priority_read(0)

    def switch():
        second = navigation_trace.select(first, "consulted", "powerplay", TARGET)
        assert not first.yield_to_priority_read(0)
        assert not second.yield_to_priority_read(0)

    first.first_read(switch)


def test_only_running_retained_requests_borrow_time_from_the_visible_tab():
    from emerit.app import navigation_trace

    origin = navigation_trace.select(None, "consulted", "powerplay", SUPPORT)
    tab = navigation_trace.select(origin, "consulted", "mining", SUPPORT)
    tab.window_visible(True)
    previous = navigation_trace.RetainedGuideRead()
    current = navigation_trace.RetainedGuideRead()
    assert previous.follow(tab) and not tab.yield_to_priority_read(0)
    with previous.working():
        assert tab.yield_to_priority_read(0)
        tab.window_visible(False)
        assert not tab.yield_to_priority_read(0)
        tab.window_visible(True)
        assert current.follow(tab)
        with current.working():
            previous.close()
            assert tab.yield_to_priority_read(0)
            tab.content("received", 1, 0, painted=True)
            assert not tab.yield_to_priority_read(0)
    assert not previous.follow(tab) and not current.follow(tab)


def test_navigation_timeline_records_visible_content_for_each_visit(native, caplog):
    import logging

    app, _engine, main = native
    caplog.set_level(logging.INFO, logger="emerit.navigation")
    for address, label, facet in (
        (SUPPORT, "Private display text", "powerplay"),
        (TARGET, "Cible", "mining"),
        (SUPPORT, "Private display text", "powerplay"),
        (SUPPORT, "Private display text", "todo"),
    ):
        main.open_system(address, label, facet=facet, allow_enrichment=False)
        panel = main.consulted
        view = panel.powerplay_panel.detail_text if facet == "powerplay" else panel.facet_texts[facet]
        app.processEvents()
        view.viewport().repaint()
        app.processEvents()
    records = [r.getMessage() for r in caplog.records if r.name == "emerit.navigation"]
    assert all("Private display text" not in message for message in records)
    rows = [dict(field.split("=", 1) for field in message.split()) for message in records]
    visits = [r for r in rows if r["event"] == "open"]
    assert [(r["system_id"], r["facet"]) for r in visits[-4:]] == [
        (str(SUPPORT), "powerplay"),
        (str(TARGET), "mining"),
        (str(SUPPORT), "powerplay"),
        (str(SUPPORT), "todo"),
    ]
    assert len({r["visit"] for r in visits[-4:]}) == 4
    for visit in visits[-4:]:
        ready = [r for r in rows if r["visit"] == visit["visit"] and r["event"] == "ready"]
        paints = [r for r in rows if r["visit"] == visit["visit"] and r["event"] == "paint"]
        assert ready and paints and int(ready[0]["seq"]) < int(paints[0]["seq"])
        assert all(float(r["visit_ms"]) >= 0 for r in paints)
    assert any(r["event"] == "cache" for r in rows)
    assert all(r["request"] != "0" for r in rows if r["event"] in ("queue", "start", "finish", "receive"))


def test_todo_retains_a_guide_requested_by_the_rules_visit(native, monkeypatch):
    from emerit.app import navigation_trace

    app, _engine, main = native
    sheet = main.consulted
    sheet.show_facet("rules")
    origin = main._navigation_visit
    held = []
    request = main._request_view

    def defer(name, compute, apply):
        if name != "consulted:guide":
            return request(name, compute, apply)
        read = navigation_trace.Read(main._navigation_visit, "guide", compute)
        held.append((read, read(), apply))

    monkeypatch.setattr(main, "_request_view", defer)
    sheet.refresh_guide()
    read, value, apply = held.pop()
    sheet.show_facet("todo")
    visit = main._navigation_visit
    assert origin is read.visit and visit is not origin
    navigation_trace.apply(read, apply, value)
    sheet.verdict_word.repaint()
    app.processEvents()
    revision, state, receipt = visit.surfaces["todo_verdict"]
    assert (state, receipt) == ("retained", 0)
    assert visit.surface_paints["todo_verdict"] == revision
