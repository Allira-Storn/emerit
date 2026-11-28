# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Discriminate native goal gestures, post-commit outcomes and stale view replies."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QPushButton, QVBoxLayout, QWidget

from emerit import bgs_goals, i18n, terms
from emerit.app import engine as engine_module
from emerit.app.bgs_goals_qt import BgsGoalPanel, BgsGoalUi
from emerit.app.engine import AppEngine
from emerit.bgs_goals import Goal
from emerit.config import Settings
from emerit.journal import tailer
from emerit.storage import db, repo, schema

NOW = datetime(2026, 10, 12, 10, tzinfo=UTC)
STAMP = "2026-10-12T10:00:00Z"
ADDRESS = 7_000_000_001
OTHER_ADDRESS = 7_000_000_002
PRIMARY = "Synthetic controlling faction"
SECONDARY = "Synthetic secondary faction"
FUTURE_STATE = "SyntheticFutureState"


class _Main(QWidget):
    """Use real controls and the same latest-applier delivery hazard as the window."""

    def __init__(self, engine: AppEngine) -> None:
        super().__init__()
        self.engine = engine
        self.held = False
        self.waiting: list[tuple[str, Callable[[], Any]]] = []
        self.appliers: dict[str, Callable[[Any], None]] = {}
        self.requests = 0
        self.layout = QVBoxLayout(self)
        self.controller = BgsGoalUi(self)

    def _request_view(self, name: str, compute: Callable[[], Any], apply: Callable[[Any], None]) -> None:
        self.requests += 1
        self.appliers[name] = apply
        if self.held:
            self.waiting.append((name, compute))
        else:
            apply(compute())

    def add_panel(self) -> BgsGoalPanel:
        panel = BgsGoalPanel(self.controller)
        self.layout.addWidget(panel)
        panel.show_system(ADDRESS, "Synthetic Alpha", navigation_seq=1)
        return panel

    def take(self, index: int = 0) -> tuple[str, Any]:
        name, compute = self.waiting.pop(index)
        return name, compute()

    def deliver(self, result: tuple[str, Any]) -> None:
        name, value = result
        self.appliers[name](value)


@pytest.fixture
def native(tmp_path, monkeypatch):
    """Freeze clocks before settings, schema, engine and native widgets exist."""

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)

    monkeypatch.setattr(engine_module, "datetime", FrozenDateTime)
    monkeypatch.setattr(tailer, "datetime", FrozenDateTime)
    monkeypatch.setattr(repo, "now_iso", lambda: STAMP)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    assert app.platformName() == "offscreen"
    app.setFont(QFont("Segoe UI", 9))
    i18n.install("fr")
    terms.install("fr")
    journal = tmp_path / "invented-journals"
    journal.mkdir()
    settings = Settings(
        journal_dir=journal, data_dir=tmp_path / "data", jobs_enabled=False, offline_mode=True, eddn_enabled=False
    )
    settings.data_dir.mkdir()
    conn = db.connect(settings.db_path)
    schema.initialize(conn)
    conn.execute("BEGIN IMMEDIATE")
    for address, name in ((ADDRESS, "Synthetic Alpha"), (OTHER_ADDRESS, "Synthetic Beta")):
        repo.upsert_system(conn, address, name, 0.0, 0.0, 0.0, STAMP)
        repo.set_system_faction(conn, address, PRIMARY, "None", (), None, STAMP)
        repo.set_system_factions(
            conn,
            address,
            [
                {"name": PRIMARY, "influence": 0.6, "active": []},
                {"name": SECONDARY, "influence": 0.3, "active": ["Boom", FUTURE_STATE], "pending": ["Famine"]},
            ],
            STAMP,
            "synthetic",
        )
    conn.execute("COMMIT")
    conn.close()
    engine = AppEngine(settings, clock=lambda: NOW, enable_journal=False, enable_eddn=False)
    main = _Main(engine)
    panel = main.add_panel()
    main.resize(900, 650)
    main.show()
    app.processEvents()
    try:
        yield app, engine, main, panel
        connection = engine._read()
        try:
            assert connection.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
        finally:
            connection.close()
    finally:
        main.controller.timer.stop()
        main.close()
        engine.stop()
        app.processEvents()
        i18n.install("fr")
        terms.install("fr")


def _click(app: QApplication, button: QPushButton) -> None:
    assert button.isVisible() and button.isEnabled(), button.text()
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    app.processEvents()


def _choose(app: QApplication, combo: QComboBox, key: Any) -> None:
    """Move a real combo with keys; no slot stands in for a user gesture."""
    target = combo.findData(key)
    assert target >= 0, key
    combo.setFocus()
    QTest.keyClick(combo, Qt.Key.Key_Home)
    for _index in range(target):
        QTest.keyClick(combo, Qt.Key.Key_Down)
    app.processEvents()
    assert combo.currentData() == key


def _document(engine: AppEngine, address: int = ADDRESS):
    conn = engine._read()
    try:
        return repo.read_bgs_goal_document(conn, address)
    finally:
        conn.close()


def _edit(app: QApplication, panel: BgsGoalPanel, faction: str, mode: str, state: str | None = None) -> None:
    if not panel.editor.isVisible():
        _click(app, panel.edit_button)
    _choose(app, panel.faction, faction)
    _choose(app, panel.mode, mode)
    if state is not None:
        _choose(app, panel.state, state)


def _saved(engine: AppEngine, faction: str, mode: str = "observe_state", state: str | None = "Boom") -> Goal:
    goal = Goal(ADDRESS, faction, mode, state_key=state)
    handle = engine.set_bgs_goal(
        goal,
        expected_pair_revision=_document(engine).entry(faction).revision if _document(engine).entry(faction) else 0,
        request_id=f"setup:{faction}:{mode}",
    )
    assert handle.done.is_set() and handle.committed and handle.receipt is not None
    return goal


def test_reconfirming_the_same_local_advice_keeps_other_sheet_reads_current(native):
    app, engine, main, panel = native
    changed, loaded = [], []
    main.controller.advice_changed.connect(changed.append)
    main.controller.advice_loaded.connect(loaded.append)
    panel.refresh()
    assert changed == [] and loaded == []
    panel.show_system(OTHER_ADDRESS, "Synthetic Beta", navigation_seq=2)
    app.processEvents()
    panel.refresh()
    assert loaded == [OTHER_ADDRESS] and changed == []
    panel.show_system(ADDRESS, "Synthetic Alpha", navigation_seq=3)
    _saved(engine, SECONDARY)
    panel.refresh()
    assert changed == [ADDRESS] and panel._effective_faction() == SECONDARY
    panel.refresh()
    assert changed == [ADDRESS]


def test_native_mode_navigation_catalogue_and_escape_do_not_write(native):
    app, engine, _main, panel = native
    _click(app, panel.edit_button)
    assert panel.lower.text() == panel.upper.text() == ""
    for mode in bgs_goals.MODES:
        _choose(app, panel.mode, mode)
        assert panel.lower.isVisible() == (mode == "maintain_influence")
        assert panel.state.isVisible() == (mode in ("favor_state", "resolve_state", "observe_state"))
        assert panel.preferred.isVisible() == (mode == "prepare_conflict")
        assert panel.opponent.isVisible() == (mode in ("avoid_conflict", "prepare_conflict"))
    assert _document(engine).entries == ()
    panel.lower.setFocus()
    QTest.keyClicks(panel.lower, "15")
    QTest.keyClick(panel.lower, Qt.Key.Key_Tab)
    QTest.keyClicks(panel.upper, "35")
    QTest.keyClick(panel.upper, Qt.Key.Key_Escape)
    app.processEvents()
    assert not panel.editor.isVisible() and panel.edit_button.hasFocus()
    assert _document(engine).entries == ()
    _click(app, panel.catalogue_button)
    QTest.keyClicks(panel.search, FUTURE_STATE)
    app.processEvents()
    rows = [label.text() for label in panel.catalogue_rows.findChildren(type(panel.status)) if label.isVisible()]
    assert any(FUTURE_STATE in text and "Connaissances insuffisantes" in text for text in rows)
    assert len(panel._context.catalogue) == len(set(terms.keys("bgs_state")) | {FUTURE_STATE})
    assert _document(engine).entries == ()


def test_secondary_goal_is_confirmed_only_on_apply_and_survives_a_new_owner(native):
    app, engine, main, panel = native
    _edit(app, panel, SECONDARY, "observe_state", "Boom")
    assert panel._effective_faction() is None and _document(engine).entries == ()
    _click(app, panel.apply_button)
    saved = _document(engine)
    assert saved.selected_faction == SECONDARY
    assert saved.entry(SECONDARY).goal == Goal(ADDRESS, SECONDARY, "observe_state", state_key="Boom")
    assert panel.controller.context_for(ADDRESS).advice.entry.faction == SECONDARY
    other = _Main(engine)
    reloaded = other.add_panel()
    other.resize(900, 650)
    other.show()
    app.processEvents()
    try:
        assert reloaded._effective_faction() == SECONDARY
        assert reloaded._context.document == saved
        assert main.controller.confirmed[ADDRESS] == saved
    finally:
        other.controller.timer.stop()
        other.close()


def test_selection_only_then_noop_preserves_pair_revision_and_choice_date(native):
    app, engine, main, panel = native
    _saved(engine, SECONDARY)
    _saved(engine, PRIMARY)
    panel.refresh()
    before = _document(engine)
    _edit(app, panel, SECONDARY, "observe_state", "Boom")
    assert panel._effective_faction() == PRIMARY
    _click(app, panel.apply_button)
    selected = _document(engine)
    assert selected.selected_faction == SECONDARY and selected.revision == before.revision + 1
    assert selected.entry(SECONDARY) == before.entry(SECONDARY)
    requests = main.requests
    _click(app, panel.apply_button)
    assert _document(engine) == selected and main.requests == requests


def test_two_panels_share_confirmation_and_keep_distinct_drafts(native):
    app, engine, main, first = native
    second = main.add_panel()
    app.processEvents()
    _edit(app, second, PRIMARY, "maintain_influence")
    second.lower.setFocus()
    QTest.keyClicks(second.lower, "20")
    second.upper.setFocus()
    QTest.keyClicks(second.upper, "40")
    _edit(app, first, SECONDARY, "observe_state", "Boom")
    _click(app, first.apply_button)
    assert first._effective_faction() == second._effective_faction() == SECONDARY
    assert first.controller.context_for(ADDRESS).document == _document(engine)
    assert second.faction.currentData() == PRIMARY and second.mode.currentData() == "maintain_influence"
    assert (second.lower.text(), second.upper.text()) == ("20", "40")
    assert _document(engine).entry(PRIMARY) is None


def test_rollback_keeps_confirmed_goal_and_attributed_draft_until_explicit_retry(native, monkeypatch):
    app, engine, _main, panel = native
    _saved(engine, SECONDARY)
    panel.refresh()
    before = _document(engine)
    real = repo.write_bgs_goal

    def rollback(conn, goal, **kwargs):
        real(conn, goal, **kwargs)
        raise sqlite3.OperationalError("synthetic rollback")

    monkeypatch.setattr(repo, "write_bgs_goal", rollback)
    _edit(app, panel, SECONDARY, "observe_state", "Famine")
    _click(app, panel.apply_button)
    assert _document(engine) == before
    assert "Objectif non enregistré" in panel.status.text()
    assert panel.state.currentData() == "Famine" and panel.editor.isVisible()
    assert panel._confirmed_goal() == before.entry(SECONDARY).goal
    monkeypatch.setattr(repo, "write_bgs_goal", real)
    _click(app, panel.retry_button)
    assert _document(engine).entry(SECONDARY).goal.state_key == "Famine"


def test_same_pair_competition_requires_review_then_a_new_explicit_apply(native):
    app, engine, first_main, first = native
    other_main = _Main(engine)
    second = other_main.add_panel()
    other_main.resize(900, 650)
    other_main.show()
    app.processEvents()
    try:
        _edit(app, first, SECONDARY, "observe_state", "Boom")
        _edit(app, second, SECONDARY, "observe_state", "Famine")
        _click(app, first.apply_button)
        _click(app, second.apply_button)
        assert second.controller.feedback[ADDRESS].phase == "conflict"
        assert "a changé entre-temps" in second.status.text()
        assert second.state.currentData() == "Famine" and not second.apply_button.isEnabled()
        assert _document(engine).entry(SECONDARY).goal.state_key == "Boom"
        _click(app, second.retry_button)
        assert second.apply_button.isEnabled() and second.state.currentData() == "Famine"
        _click(app, second.apply_button)
        assert _document(engine).entry(SECONDARY).goal.state_key == "Famine"
        assert _document(engine).entry(SECONDARY).revision == 2
        assert first_main.controller.confirmed[ADDRESS].entry(SECONDARY).revision == 1
    finally:
        other_main.controller.timer.stop()
        other_main.close()


def test_commit_callback_and_advice_failure_remain_saved_and_retry_only_reads(native, monkeypatch):
    app, engine, _main, panel = native
    real_emit, real_read, real_set = engine._emit, engine.bgs_goal_context, engine.set_bgs_goal
    failing = [True]
    writes = []

    def emit(kind, payload):
        if kind == "bgs_goal":
            raise RuntimeError("synthetic callback failure")
        return real_emit(kind, payload)

    def read(*args, **kwargs):
        if failing[0]:
            raise RuntimeError("synthetic calculation failure")
        return real_read(*args, **kwargs)

    def write(goal, **kwargs):
        writes.append(goal)
        return real_set(goal, **kwargs)

    monkeypatch.setattr(engine, "_emit", emit)
    monkeypatch.setattr(engine, "bgs_goal_context", read)
    monkeypatch.setattr(engine, "set_bgs_goal", write)
    _edit(app, panel, SECONDARY, "observe_state", "Boom")
    _click(app, panel.apply_button)
    document = _document(engine)
    assert document.entry(SECONDARY).revision == 1 and len(writes) == 1
    assert "Objectif enregistré" in panel.status.text() and "n’ont pas pu être recalculés" in panel.status.text()
    assert panel.controller.feedback[ADDRESS].committed
    assert panel.controller.context_for(ADDRESS) is None and not panel.details.toPlainText()
    failing[0] = False
    _click(app, panel.retry_button)
    assert panel.controller.feedback[ADDRESS].phase == "saved"
    assert panel.controller.context_for(ADDRESS).advice.entry.faction == SECONDARY
    assert _document(engine) == document and len(writes) == 1


@pytest.mark.parametrize("late_error", [False, True])
def test_old_success_and_error_use_their_capture_despite_latest_applier(native, monkeypatch, late_error):
    app, engine, main, panel = native
    main.held = True
    real = engine.bgs_goal_context
    if late_error:

        def fail(*_args, **_kwargs):
            raise bgs_goals.GoalDataError("synthetic_old_corruption")

        monkeypatch.setattr(engine, "bgs_goal_context", fail)
    panel.refresh()
    old = main.take()
    monkeypatch.setattr(engine, "bgs_goal_context", real)
    panel.show_system(OTHER_ADDRESS, "Synthetic Beta", navigation_seq=2)
    current = main.take()
    main.deliver(current)
    app.processEvents()
    text = tuple(label.text() for label in panel.summary_labels)
    main.deliver(old)
    assert panel.address == OTHER_ADDRESS and panel._context.system_address == OTHER_ADDRESS
    assert tuple(label.text() for label in panel.summary_labels) == text
    assert "synthetic_old_corruption" not in "\n".join(text)
    assert main.controller.read_error_for(ADDRESS) is None
    assert main.controller.read_error_for(OTHER_ADDRESS) is None


@pytest.mark.parametrize("change", ["navigation", "facts", "language", "terms"])
def test_aba_fact_and_language_changes_refuse_previously_captured_replies(native, change):
    app, _engine, main, panel = native
    main.held = True
    panel.refresh()
    old = main.take()
    if change == "navigation":
        panel.show_system(OTHER_ADDRESS, "Synthetic Beta", navigation_seq=2)
        panel.show_system(ADDRESS, "Synthetic Alpha", navigation_seq=3)
    elif change == "facts":
        before = main.controller.generation_for(ADDRESS)
        main.controller.invalidate(ADDRESS)
        assert main.controller.generation_for(ADDRESS) > before
        assert main.controller.generation_for(OTHER_ADDRESS) == 0
    elif change == "language":
        i18n.install("en")
        panel.language_changed()
    else:
        terms.install("en")
        panel.language_changed()
    sentinel = panel._context
    main.deliver(old)
    assert panel._context is sentinel
    assert not main.controller.current(panel, old[1].capture)
    if main.waiting:
        main.deliver(main.take(-1))
    app.processEvents()


def test_done_and_committed_are_required_and_hidden_success_keeps_original_pair(native, monkeypatch):
    app, engine, main, panel = native
    real = engine.set_bgs_goal
    completion = threading.Event()
    held = []

    def delayed(goal, **kwargs):
        real_handle = real(goal, **kwargs)
        handle = SimpleNamespace(
            done=completion,
            committed=real_handle.committed,
            receipt=real_handle.receipt,
            callback_error=None,
            error=None,
        )
        held.append(handle)
        return handle

    monkeypatch.setattr(engine, "set_bgs_goal", delayed)
    _edit(app, panel, SECONDARY, "observe_state", "Boom")
    _click(app, panel.apply_button)
    assert main.controller.timer.isActive() and main.controller.pending
    assert panel._effective_faction() is None and main.controller.context_for(ADDRESS).document.entries == ()
    assert held[0].receipt is not None and held[0].committed
    panel.show_system(OTHER_ADDRESS, "Synthetic Beta", navigation_seq=2)
    completion.set()
    QTest.qWait(70)
    app.processEvents()
    assert not main.controller.timer.isActive() and not main.controller.pending
    assert main.controller.confirmed[ADDRESS].selected_faction == SECONDARY
    assert panel.address == OTHER_ADDRESS and panel._effective_faction() is None
    assert _document(engine, OTHER_ADDRESS).entries == ()


def test_removed_faction_goal_remains_findable_and_never_selects_the_controller(native):
    app, engine, _main, panel = native
    _saved(engine, SECONDARY)
    panel.refresh()
    conn = db.connect(engine.settings.db_path)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_system_factions(conn, ADDRESS, [{"name": PRIMARY, "influence": 0.7}], "2026-10-12T10:01:00Z", "synthetic")
    conn.execute("COMMIT")
    conn.close()
    panel.controller.invalidate(ADDRESS)
    assert panel._effective_faction() == SECONDARY
    assert panel._confirmed_goal().faction == SECONDARY
    assert SECONDARY in panel._faction_names()
    _click(app, panel.edit_button)
    assert panel.faction.currentData() == SECONDARY and "absente du dernier relevé" in panel.editor_notice.text()


def test_native_delete_targets_named_confirmed_pair_and_refuses_its_old_reply(native):
    app, engine, main, panel = native
    _saved(engine, SECONDARY)
    _saved(engine, PRIMARY)
    panel.refresh()
    before = _document(engine)
    main.held = True
    panel.refresh()
    old = main.take()
    main.held = False
    _edit(app, panel, SECONDARY, "observe_state", "Famine")
    assert panel._effective_faction() == PRIMARY and PRIMARY in panel.remove_button.text()
    _click(app, panel.remove_button)
    removed = _document(engine)
    assert removed.entry(PRIMARY).goal is None and removed.entry(PRIMARY).revision == 2
    assert removed.entry(SECONDARY) == before.entry(SECONDARY)
    assert panel._effective_faction() is None and "Objectif supprimé" in panel.status.text()
    main.deliver(old)
    assert panel._effective_faction() is None and panel.controller.confirmed[ADDRESS] == removed
    _choose(app, panel.faction, PRIMARY)
    _choose(app, panel.mode, "observe_state")
    _choose(app, panel.state, "Famine")
    _click(app, panel.apply_button)
    recreated = _document(engine)
    assert recreated.entry(PRIMARY).revision == 3 and recreated.selected_faction == PRIMARY
    main.deliver(old)
    assert panel.controller.confirmed[ADDRESS] == recreated


def test_corrupt_local_document_is_not_an_absent_goal_or_a_writeable_empty_form(native):
    app, engine, _main, panel = native
    conn = db.connect(engine.settings.db_path)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, f"bgs:goals:v1:{ADDRESS}", '{"version":400}')
    conn.execute("COMMIT")
    conn.close()
    panel.controller.invalidate(ADDRESS)
    assert "Impossible de lire l’objectif" in panel.summary_labels[0].text()
    assert not panel.edit_button.isEnabled() and panel.retry_button.isVisible()
    assert panel.controller.context_for(ADDRESS) is None
    conn = engine._read()
    try:
        assert repo.get_meta(conn, f"bgs:goals:v1:{ADDRESS}") == '{"version":400}'
    finally:
        conn.close()
    app.processEvents()


def test_initial_corruption_stays_attributed_until_an_admitted_successful_reread(native):
    app, engine, _main, _panel = native
    conn = db.connect(engine.settings.db_path)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, f"bgs:goals:v1:{ADDRESS}", '{"version":400}')
    conn.execute("COMMIT")
    conn.close()
    other = _Main(engine)
    panel = other.add_panel()
    other.resize(900, 650)
    other.show()
    app.processEvents()
    try:
        error = other.controller.accepted_read_errors[ADDRESS]
        assert isinstance(error, tuple) and isinstance(error[0], bgs_goals.RequestContext)
        assert isinstance(error[1], str) and error[1]
        assert other.controller.read_error_for(ADDRESS) == error[1]
        assert ADDRESS not in other.controller.confirmed
        assert other.controller.context_for(ADDRESS) is None
        other.held = True
        other.controller.invalidate(ADDRESS)
        assert other.controller.accepted_read_errors[ADDRESS] == error
        late_error = other.take()
        conn = db.connect(engine.settings.db_path)
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, f"bgs:goals:v1:{ADDRESS}", bgs_goals.dump_document(bgs_goals.GoalDocument(ADDRESS)))
        conn.execute("COMMIT")
        conn.close()
        panel.refresh()
        assert other.controller.accepted_read_errors[ADDRESS] == error
        other.deliver(other.take())
        assert other.controller.read_error_for(ADDRESS) is None
        assert other.controller.context_for(ADDRESS).document.entries == ()
        other.deliver(late_error)
        assert other.controller.read_error_for(ADDRESS) is None
        assert panel.edit_button.isEnabled()
    finally:
        other.controller.timer.stop()
        other.close()


@pytest.mark.parametrize("preserved", [False, True])
@pytest.mark.parametrize(
    "case,new_allowed",
    [
        ("recovering_principal", False),
        ("active_and_recovering", True),
        ("pending_and_recovering", True),
        ("malformed_states", False),
        ("missing_states", False),
        ("absent_evidence", False),
    ],
)
def test_native_resolve_requires_received_phase_and_state_evidence_but_preserves_saved_choice(
    native, monkeypatch, preserved, case, new_allowed
):
    app, engine, main, panel = native
    if preserved:
        _saved(engine, SECONDARY, "resolve_state", "Famine")
        _saved(engine, PRIMARY)
    before = _document(engine)
    active = '["Famine"]' if case == "active_and_recovering" else "[]"
    pending = '["Famine"]' if case == "pending_and_recovering" else "[]"
    recovering = '["Famine"]' if case.endswith("recovering") or case == "recovering_principal" else "[]"
    if case == "malformed_states":
        active = "not-json"
    elif case == "missing_states":
        active = None
    conn = db.connect(engine.settings.db_path)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "UPDATE system_factions SET state = ?, active_states = ?, pending_states = ?, recovering_states = ?"
        " WHERE system_address = ? AND faction = ?",
        ("Famine", active, pending, recovering, ADDRESS, SECONDARY),
    )
    conn.execute("COMMIT")
    conn.close()
    if case == "absent_evidence":
        read = engine.bgs_goal_context

        def no_state_evidence(*args, **kwargs):
            result = read(*args, **kwargs)
            facts = replace(
                result.facts,
                factions=tuple(
                    replace(faction, states_evidence=None) if faction.name == SECONDARY else faction
                    for faction in result.facts.factions
                ),
            )
            return replace(result, facts=facts)

        monkeypatch.setattr(engine, "bgs_goal_context", no_state_evidence)
    main.controller.invalidate(ADDRESS)
    _edit(app, panel, SECONDARY, "resolve_state", "Famine")
    assert panel.apply_button.isEnabled() == (preserved or new_allowed)
    assert _document(engine) == before
    if preserved:
        assert panel._effective_faction() == PRIMARY
        _click(app, panel.apply_button)
        after = _document(engine)
        assert after.selected_faction == SECONDARY
        assert after.entry(SECONDARY) == before.entry(SECONDARY)
    elif not new_allowed:
        assert "Ce choix n’est pas disponible" in panel.editor_notice.text()


def test_passive_refresh_preserves_native_draft_focus_selection_and_scroll(native):
    app, _engine, _main, panel = native
    _edit(app, panel, SECONDARY, "maintain_influence")
    panel.lower.setFocus()
    QTest.keyClicks(panel.lower, "12.5")
    panel.upper.setFocus()
    QTest.keyClicks(panel.upper, "34.5")
    QTest.keyClick(panel.upper, Qt.Key.Key_Home)
    QTest.keyClick(panel.upper, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
    before = panel.upper.selectedText(), panel.upper.cursorPosition(), panel.editor_scroll.verticalScrollBar().value()
    panel.controller.invalidate(ADDRESS)
    app.processEvents()
    assert panel.upper.hasFocus()
    assert (
        panel.upper.selectedText(),
        panel.upper.cursorPosition(),
        panel.editor_scroll.verticalScrollBar().value(),
    ) == before
    assert panel.upper.text() == "34.5" and panel.lower.text() == "12.5"
    assert len([label for label in panel.summary_labels if label.isVisible()]) <= 5
