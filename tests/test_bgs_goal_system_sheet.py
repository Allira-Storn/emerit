# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Native two-sheet counterexamples for private BGS guidance and stale replies."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from emerit import bgs_goals, i18n, terms
from emerit.app import engine as engine_module
from emerit.app import present
from emerit.config import Settings
from emerit.journal import tailer
from emerit.storage import db, repo, schema

NOW = datetime(2026, 10, 12, 12, tzinfo=UTC)
STAMP = "2026-10-12T12:00:00Z"
ADDRESS, ELSEWHERE = 910001, 910002
FACTION = "Invented Amber Assembly"
OTHER = "Invented Blue Cooperative"
NAME = "Invented Amber Reach"
SUPPORT = "SYNTHETIC DEFAULT BGS SUPPORT"
POWERPLAY = "SYNTHETIC POWERPLAY INSTRUCTION"
MINING = "SYNTHETIC MINING INSTRUCTION"


class Frozen(datetime):
    @classmethod
    def now(cls, tz: Any = None) -> datetime:
        return NOW if tz is not None else NOW.replace(tzinfo=None)


class Held:
    """Capture an actual worker result now and deliver it after later UI events."""

    def __init__(self, window: Any, keep: Callable[[str], bool]) -> None:
        self.real = window._request_view
        self.keep = keep
        self.waiting: list[tuple[str, Any, Callable[[Any], None]]] = []

    def __call__(self, name: str, compute: Callable[[], Any], apply: Callable[[Any], None]) -> None:
        if self.keep(name):
            self.waiting.append((name, compute(), apply))
        else:
            self.real(name, compute, apply)

    def take(self, name: str) -> tuple[Any, Callable[[Any], None]]:
        position = next(index for index, item in enumerate(self.waiting) if item[0] == name)
        _name, result, apply = self.waiting.pop(position)
        return result, apply


def _dashboard(faction: str = FACTION) -> dict[str, Any]:
    cards = [
        {"key": f"bgs:{ADDRESS}", "kind": "bgs", "headline": "Synthetic BGS facts", "actions": [SUPPORT]},
        {"key": f"pp:{ADDRESS}", "kind": "powerplay", "headline": "Synthetic PP facts", "actions": [POWERPLAY]},
        {"key": f"mining:{ADDRESS}", "kind": "acquisition", "headline": "Synthetic mining facts", "actions": [MINING]},
    ]
    return {
        "faction": faction,
        "generated_at": STAMP,
        "sections": [{"key": "verify", "cards": [{"address": ADDRESS, "severity": "watch", **card} for card in cards]}],
    }


def _receive_dashboard(engine: Any, window: Any, monkeypatch: pytest.MonkeyPatch, faction: str = FACTION) -> None:
    """Receive a synthetic independent projection through the real Engine owner and Main stamp receiver."""

    def build(*_args: Any, selection: Any, **_kwargs: Any) -> dict[str, Any]:
        return {**deepcopy(_dashboard(faction)), "market_selection_stamp": selection.stamp}

    with monkeypatch.context() as patched:
        patched.setattr(engine_module.strategy_engine, "build", build)
        received = engine.strategy()
    stamp = received["market_selection_stamp"]
    assert received["independent"]["ranking_state"] == "unavailable"
    assert received["independent"]["ranking_epoch"] == engine.ranking_epoch()
    assert window._receive_market_selection_stamp(stamp)
    independent = engine.independent_strategy_view(stamp)
    assert independent is not None and independent["sections"] == _dashboard(faction)["sections"]
    window.strategy_page.view = received


def _factions(influence: float = 0.48) -> list[dict[str, Any]]:
    return [
        {
            "name": FACTION,
            "influence": influence,
            "state": "Boom",
            "active": ["Boom"],
            "pending": [],
            "recovering": [],
            "government": "Corporate",
            "allegiance": "Independent",
        },
        {
            "name": OTHER,
            "influence": 1 - influence,
            "state": "None",
            "active": [],
            "pending": [],
            "recovering": [],
            "government": "Democracy",
            "allegiance": "Independent",
        },
    ]


def _seed(settings: Settings) -> None:
    settings.data_dir.mkdir()
    conn = db.connect(settings.db_path)
    try:
        schema.initialize(conn)
        conn.execute("BEGIN IMMEDIATE")
        for address, name, x in ((ADDRESS, NAME, 0.0), (ELSEWHERE, "Invented Blue Reach", 12.0)):
            repo.upsert_system(conn, address, name, x, 0.0, 0.0, STAMP, 1_000_000)
            repo.set_system_faction(conn, address, FACTION, "Boom", ["Boom"], "Industrial", STAMP)
            repo.set_system_factions(conn, address, _factions(), STAMP, "eddn")
            repo.record_faction_history(conn, address, _factions(), FACTION, [], STAMP, "eddn", zone_checked=True)
        conn.commit()
    finally:
        conn.close()


@pytest.fixture
def native_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Iterator[tuple[Any, Any, Any]]:
    """Freeze clocks before synthetic settings, schema, engine and window exist."""
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(engine_module, "datetime", Frozen)
    monkeypatch.setattr(tailer, "datetime", Frozen)
    monkeypatch.setattr(repo, "now_iso", lambda: STAMP)
    journal_dir = tmp_path / "invented_journals"
    journal_dir.mkdir()
    settings = Settings(
        journal_dir=journal_dir,
        data_dir=tmp_path / "invented_data",
        eddn_enabled=False,
        offline_mode=True,
        power="Arissa Lavigny-Duval",
        reference_system=NAME,
    )
    _seed(settings)
    existing = QApplication.instance()
    app = existing or QApplication([])
    if app.style().objectName().lower() != "fusion":
        app.setStyle("Fusion")
    options = getattr(request, "param", {})
    if "palette" in options or existing is None:
        app.setPalette(options.get("palette", app.style().standardPalette()))
    app.setFont(QFont("Segoe UI", options.get("font", 9)))
    i18n.install(options.get("language", "fr"))
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    engine.set_strategy_faction(FACTION)
    engine.live.feed_events(
        [
            {
                "timestamp": STAMP,
                "event": "Location",
                "StarSystem": NAME,
                "SystemAddress": ADDRESS,
                "StarPos": [0.0, 0.0, 0.0],
                "Docked": False,
            }
        ]
    )
    engine._job_role_context()
    assert engine.role_snapshot() is not None
    window = MainWindow(engine, settings)
    window.timer.stop()
    window.show()
    app.processEvents()
    _receive_dashboard(engine, window, monkeypatch)
    window.tabs.setCurrentWidget(window.here)
    window.here.refresh_guide()
    window.here.show_facet("powerplay")
    app.processEvents()
    try:
        yield app, engine, window
    finally:
        window.timer.stop()
        window.bgs_goal_ui.timer.stop()
        engine.unsubscribe(window.listener)
        app.removeEventFilter(window._back_filter)
        window.quitting = True
        window.close()
        engine.stop()
        # Consume zero-delay layout callbacks while their native charts still exist.
        app.processEvents()
        app.processEvents()
        window.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        i18n.install("fr")
        terms.install("fr")


def _open_editor(app: Any, panel: Any) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    panel.edit_button.setFocus()
    QTest.keyClick(panel.edit_button, Qt.Key.Key_Space)
    app.processEvents()
    assert panel.editor.isVisible() and panel.faction.hasFocus()


def _apply_negative_goal(app: Any, window: Any) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    panel = window.here.powerplay_panel.bgs_goal_panel
    _open_editor(app, panel)
    panel.mode.setFocus()
    QTest.keyClick(panel.mode, Qt.Key.Key_Home)
    for _index in range(5):
        QTest.keyClick(panel.mode, Qt.Key.Key_Down)
    assert panel.mode.currentData() == "maintain_influence"
    for field, value in ((panel.lower, "10"), (panel.upper, "20")):
        field.setFocus()
        QTest.keyClicks(field, value)
    assert panel.apply_button.isEnabled()
    panel.apply_button.setFocus()
    QTest.keyClick(panel.apply_button, Qt.Key.Key_Space)
    window.bgs_goal_ui.poll()
    app.processEvents()
    confirmed = window.bgs_goal_ui.confirmed[ADDRESS]
    assert confirmed.selected_faction == FACTION
    assert confirmed.entry(FACTION).goal.influence_bounds == (0.1, 0.2)


def _side_effects(engine: Any) -> dict[str, list[tuple[Any, ...]]]:
    conn = engine._read()
    try:
        return {
            table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table}")]
            for table in ("source_requests", "job_runs", "strategy_targets", "candidate_runs", "candidates")
        }
    finally:
        conn.close()


def _change_facts(engine: Any, window: Any) -> None:
    conn = db.connect(engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_system_factions(conn, ADDRESS, _factions(0.15), STAMP, "eddn")
        conn.commit()
    finally:
        conn.close()
    window.bgs_goal_ui.invalidate(ADDRESS)


def test_keyboard_goal_converges_on_both_sheets_and_both_todo_compositions(
    native_window: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, engine, window = native_window
    before = _side_effects(engine)
    public_before = present.consignes_document(window.strategy_page.view, ADDRESS, NOW)
    _apply_negative_goal(app, window)
    assert _side_effects(engine) == before
    assert present.consignes_document(window.strategy_page.view, ADDRESS, NOW) == public_before
    window.open_system(ADDRESS, NAME, facet="powerplay", allow_enrichment=False)
    app.processEvents()
    for sheet in window.sheets:
        window.tabs.setCurrentWidget(sheet)
        sheet.show_facet("powerplay")
        sheet.powerplay_panel.bgs_goal_panel.refresh()
        sheet.refresh_guide()
        app.processEvents()
        panel = sheet.powerplay_panel.bgs_goal_panel
        assert panel._context.document == window.bgs_goal_ui.confirmed[ADDRESS]
        assert FACTION in panel.summary_labels[0].text()
        sheet.show_facet("todo")
        text = sheet.facet_text("todo")
        assert SUPPORT not in text and POWERPLAY in text and MINING in text
        assert "Objectif BGS" in text
        sheet.dashboard_changed()
        assert SUPPORT not in sheet.facet_text("todo")
        assert POWERPLAY in sheet.facet_text("todo") and MINING in sheet.facet_text("todo")
        _receive_dashboard(engine, window, monkeypatch, OTHER)
        sheet.dashboard_changed()
        assert SUPPORT in sheet.facet_text("todo") and OTHER in sheet.facet_text("todo")
        _receive_dashboard(engine, window, monkeypatch)
    assert _side_effects(engine) == before


def test_keyboard_cancel_returns_to_its_opener_without_a_goal_write(native_window: Any) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    app, engine, window = native_window
    panel = window.here.powerplay_panel.bgs_goal_panel
    before = engine.bgs_goal_context(ADDRESS).document
    _open_editor(app, panel)
    panel.mode.setFocus()
    QTest.keyClick(panel.mode, Qt.Key.Key_Down)
    QTest.keyClick(panel.mode, Qt.Key.Key_Escape)
    app.processEvents()
    assert not panel.editor.isVisible() and panel.edit_button.hasFocus()
    assert engine.bgs_goal_context(ADDRESS).document == before


def test_strategy_updates_show_the_stored_goal_before_its_panel_has_been_opened(
    native_window: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import closing

    app, engine, window = native_window
    goal = bgs_goals.Goal(ELSEWHERE, FACTION, "avoid_conflict")
    with closing(db.connect(engine.settings.db_path)) as writer:
        with db.write_transaction(writer):
            receipt = repo.write_bgs_goal(
                writer, goal, expected_pair_revision=0, chosen_at=STAMP, request_id="initial-goal"
            )
        window.open_system(ELSEWHERE, "Invented Blue Reach", facet="todo", allow_enrichment=False)
        app.processEvents()
        panel = window.consulted
        assert ELSEWHERE not in window.bgs_goal_ui.confirmed
        panel.dashboard_changed()
        app.processEvents()
        assert "Éviter un conflit" in panel.facet_text("todo")
        visit = window._navigation_visit
        initial_text = visit.surfaces["todo_text"][0]
        guide_name = panel._view("guide")
        held = Held(window, lambda name: name == guide_name)
        monkeypatch.setattr(window, "_request_view", held)
        with db.write_transaction(writer):
            repo.remove_bgs_goal(
                writer,
                ELSEWHERE,
                FACTION,
                expected_pair_revision=receipt.pair_revision,
                chosen_at=STAMP,
                request_id="confirmed-removal",
            )
        window.bgs_goal_ui.invalidate(ELSEWHERE)
        panel.dashboard_changed()
        app.processEvents()
        assert "Éviter un conflit" not in panel.facet_text("todo")
        panel._guide_scroll.ensureWidgetVisible(panel.facet_texts["todo"], 0, 0)
        app.processEvents()
        updated, state, _request = visit.surfaces["todo_text"]
        assert state == "updated" and updated != initial_text
        assert visit.surface_paints["todo_text"] == updated
        value, deliver = held.take(guide_name)
        deliver(value)
        app.processEvents()
        assert "Éviter un conflit" not in panel.facet_text("todo")
        assert visit.surfaces["todo_text"][0][0] != updated[0]


def test_unreadable_goal_before_first_panel_visit_preserves_other_strategy_cards(
    native_window: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, engine, window = native_window
    window.open_system(ELSEWHERE, "Invented Blue Reach", facet="todo", allow_enrichment=False)
    app.processEvents()
    owner = window.consulted
    assert ELSEWHERE not in window.bgs_goal_ui.confirmed

    def unreadable(address):
        raise bgs_goals.GoalDataError("local_goal_unreadable")

    monkeypatch.setattr(engine, "bgs_goal_context", unreadable)
    view = deepcopy(owner._independent_strategy_view())
    assert view is not None
    for section in view["sections"]:
        for card in section["cards"]:
            card["address"] = ELSEWHERE
    owner._refresh_local_consignes(view)
    app.processEvents()
    text = owner.facet_text("todo")
    assert "illisibles" in text and POWERPLAY in text and MINING in text
    assert SUPPORT not in text


def test_a_passive_fact_update_keeps_the_native_editor_focus_scroll_and_draft(native_window: Any) -> None:
    from PySide6.QtTest import QTest

    app, engine, window = native_window
    _apply_negative_goal(app, window)
    panel = window.here.powerplay_panel.bgs_goal_panel
    panel.lower.setFocus()
    panel.lower.selectAll()
    QTest.keyClicks(panel.lower, "11")
    scroll = panel.editor_scroll.verticalScrollBar()
    scroll.setValue(scroll.maximum())
    position, focus, document = scroll.value(), app.focusWidget(), engine.bgs_goal_context(ADDRESS).document
    _change_facts(engine, window)
    app.processEvents()
    assert app.focusWidget() is focus and scroll.value() == position
    assert panel.lower.text() == "11"
    assert engine.bgs_goal_context(ADDRESS).document == document


@pytest.mark.parametrize("sheet_key", ["here", "consulted"])
def test_cached_guide_cannot_restore_old_advice_after_facts_change(
    native_window: Any, monkeypatch: pytest.MonkeyPatch, sheet_key: str
) -> None:
    app, engine, window = native_window
    _apply_negative_goal(app, window)
    if sheet_key == "consulted":
        window.open_system(ADDRESS, NAME, facet="todo", allow_enrichment=False)
    sheet = getattr(window, sheet_key)
    window.tabs.setCurrentWidget(sheet)
    sheet.show_facet("todo")
    held = Held(window, lambda name: name == sheet._view("guide"))
    monkeypatch.setattr(window, "_request_view", held)
    sheet.refresh_guide()
    old, deliver = held.take(sheet._view("guide"))
    document = engine.bgs_goal_context(ADDRESS).document
    old_advice = old["bgs_goal_context"].advice
    _change_facts(engine, window)
    assert engine.bgs_goal_context(ADDRESS).document == document
    assert engine.bgs_goal_context(ADDRESS).advice != old_advice
    deliver(old)
    assert SUPPORT not in sheet.facet_text("todo")
    assert sheet._documents["cards"] != old["documents"]["cards"]


@pytest.mark.parametrize("reply_kind", ["guide", "guide_outer", "cards"])
def test_cached_errors_have_the_same_facts_generation_guard_as_success(
    native_window: Any, monkeypatch: pytest.MonkeyPatch, reply_kind: str
) -> None:
    _app, engine, window = native_window
    sheet = window.here
    sheet.show_facet("todo")
    name = sheet._view("guide" if reply_kind.startswith("guide") else "bgs_consignes")
    held = Held(window, lambda request: request == name)
    monkeypatch.setattr(window, "_request_view", held)

    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("SYNTHETIC OLD PROJECTION ERROR")

    if reply_kind.startswith("guide"):
        with monkeypatch.context() as error_patch:
            error_patch.setattr(
                engine if reply_kind == "guide" else sheet,
                "guide" if reply_kind == "guide" else "_compute_guide",
                broken,
            )
            sheet.refresh_guide()
    else:
        with monkeypatch.context() as error_patch:
            error_patch.setattr(present, "local_consignes_document", broken)
            sheet.dashboard_changed()
    old, deliver = held.take(name)
    assert old.get("error") if isinstance(old, dict) else old.error
    document = engine.bgs_goal_context(ADDRESS).document
    _change_facts(engine, window)
    assert engine.bgs_goal_context(ADDRESS).document == document
    before = sheet.facet_text("todo")
    deliver(old)
    assert sheet.facet_text("todo") == before


@pytest.mark.parametrize("previous", ["first_open", "another_system"])
@pytest.mark.parametrize("error_owner", ["guide", "outer"])
def test_loading_a_new_system_rejects_its_own_old_error_after_its_facts_change(
    native_window: Any, monkeypatch: pytest.MonkeyPatch, previous: str, error_owner: str
) -> None:
    _app, engine, window = native_window
    sheet = window.consulted
    if previous == "another_system":
        window.open_system(ADDRESS, NAME, facet="todo", allow_enrichment=False)
    else:
        assert sheet.guide_address is None
    held = Held(window, lambda name: name == sheet._view("guide"))
    monkeypatch.setattr(window, "_request_view", held)

    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("SYNTHETIC OLD ERROR FOR NEW SYSTEM")

    with monkeypatch.context() as error_patch:
        error_patch.setattr(
            engine if error_owner == "guide" else sheet, "guide" if error_owner == "guide" else "_compute_guide", broken
        )
        window.open_system(ELSEWHERE, "Invented Blue Reach", facet="todo", allow_enrichment=False)
    old, deliver = held.take(sheet._view("guide"))
    assert old["key"][4][0] == ELSEWHERE and old["error"]
    window.bgs_goal_ui.invalidate(ELSEWHERE)
    before = sheet.facet_text("todo")
    deliver(old)
    assert sheet.facet_text("todo") == before
    assert sheet._loading is not None and not sheet.here_busy.isHidden()


def test_a_current_new_system_error_is_not_rejected_by_the_previous_systems_generation(
    native_window: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, engine, window = native_window
    sheet = window.consulted
    window.open_system(ADDRESS, NAME, facet="todo", allow_enrichment=False)
    held = Held(window, lambda name: name == sheet._view("guide"))
    monkeypatch.setattr(window, "_request_view", held)

    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("SYNTHETIC CURRENT ERROR FOR NEW SYSTEM")

    with monkeypatch.context() as error_patch:
        error_patch.setattr(engine, "guide", broken)
        window.open_system(ELSEWHERE, "Invented Blue Reach", facet="todo", allow_enrichment=False)
    current, deliver = held.take(sheet._view("guide"))
    window.bgs_goal_ui.invalidate(ADDRESS)
    deliver(current)
    assert "SYNTHETIC CURRENT ERROR FOR NEW SYSTEM" in sheet.facet_text("todo")
    assert sheet._loading is None and sheet.here_busy.isHidden()


def test_read_failure_stays_a_failure_and_cleared_error_is_not_readmitted(
    native_window: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, engine, window = native_window
    panel = window.here.powerplay_panel.bgs_goal_panel
    document = engine.bgs_goal_context(ADDRESS).document
    with monkeypatch.context() as error_patch:

        def broken(*_args: Any, **_kwargs: Any) -> Any:
            raise bgs_goals.GoalDataError("unsupported_version")

        error_patch.setattr(engine, "bgs_goal_context", broken)
        panel.refresh()
        assert "Impossible de lire" in panel.summary_labels[0].text()
        assert not panel.edit_button.isEnabled()
        window.here.refresh_guide()
        assert "illisibles" in window.here.facet_text("todo")
        assert SUPPORT not in window.here.facet_text("todo")
    held = Held(window, lambda name: name == window.here._view("guide"))
    monkeypatch.setattr(window, "_request_view", held)
    window.here.refresh_guide()
    old, deliver = held.take(window.here._view("guide"))
    assert old["bgs_read_error"] == "unsupported_version"
    panel.refresh()
    app.processEvents()
    assert engine.bgs_goal_context(ADDRESS).document == document
    assert window.bgs_goal_ui.read_error_for(ADDRESS) is None
    deliver(old)
    assert "illisibles" not in window.here.facet_text("todo")
    assert SUPPORT in window.here.facet_text("todo")


def test_first_read_of_a_new_sheet_cannot_be_reported_as_an_absent_goal(
    native_window: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, engine, window = native_window
    assert ELSEWHERE not in window.bgs_goal_ui.confirmed

    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise bgs_goals.GoalDataError("unsupported_version")

    monkeypatch.setattr(engine, "bgs_goal_context", broken)
    window.open_system(ELSEWHERE, "Invented Blue Reach", facet="powerplay", allow_enrichment=False)
    app.processEvents()
    panel = window.consulted.powerplay_panel.bgs_goal_panel
    assert ELSEWHERE not in window.bgs_goal_ui.confirmed
    assert "Impossible de lire" in panel.summary_labels[0].text()
    assert not panel.edit_button.isEnabled() and panel.retry_button.isVisible()
    window.consulted.show_facet("todo")
    assert "illisibles" in window.consulted.facet_text("todo")


@pytest.mark.parametrize("owner", ["panel", "cards", "guide"])
@pytest.mark.parametrize("changed", ["navigation", "language", "terms"])
def test_delayed_replies_cannot_cross_navigation_or_display_context(
    native_window: Any, monkeypatch: pytest.MonkeyPatch, owner: str, changed: str
) -> None:
    app, engine, window = native_window
    sheet = window.here
    panel = sheet.powerplay_panel.bgs_goal_panel
    name = panel._view_name if owner == "panel" else sheet._view("bgs_consignes" if owner == "cards" else "guide")
    held = Held(window, lambda request: request == name)
    monkeypatch.setattr(window, "_request_view", held)
    if owner == "panel":
        panel.refresh()
    elif owner == "cards":
        sheet.dashboard_changed()
    else:
        sheet.refresh_guide()
    old, deliver = held.take(name)
    if changed == "navigation":
        engine.live.feed_events(
            [
                {
                    "timestamp": STAMP,
                    "event": "FSDJump",
                    "StarSystem": "Invented Blue Reach",
                    "SystemAddress": ELSEWHERE,
                    "StarPos": [12.0, 0.0, 0.0],
                }
            ]
        )
        sheet.refresh_guide()
    elif changed == "language":
        i18n.install("en")
    else:
        terms.install("en")
    before = (tuple(label.text() for label in panel.summary_labels), sheet.facet_text("todo"), sheet.here_line.text())
    deliver(old)
    app.processEvents()
    assert (
        tuple(label.text() for label in panel.summary_labels),
        sheet.facet_text("todo"),
        sheet.here_line.text(),
    ) == before
