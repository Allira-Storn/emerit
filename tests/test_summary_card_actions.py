# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Summary bodies activate their declared existing action once, without stealing child gestures."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget

from emerit import i18n
from emerit.app import sessions_qt, squad_qt, strategy_board, strategy_qt, theme
from emerit.rules import load_rules

NOW = datetime(2026, 9, 29, 12, tzinfo=UTC)
KEYS = (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter)


@pytest.fixture(params=("fr", "en"))
def language(request: pytest.FixtureRequest) -> Iterator[str]:
    previous = i18n.current()
    i18n.install(request.param)
    yield request.param
    i18n.install(previous)


@pytest.fixture
def widgets() -> Iterator[list[QWidget]]:
    made: list[QWidget] = []
    yield made
    for widget in reversed(made):
        widget.close()
        widget.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


def _focused(card: strategy_qt.SummaryCard) -> None:
    card.window().show()
    card.window().activateWindow()
    QApplication.processEvents()
    card.setFocus()
    QApplication.processEvents()
    assert card.hasFocus()


def _card(widgets: list[QWidget], *, actionable: bool = True) -> strategy_qt.SummaryCard:
    host = QWidget()
    card = strategy_qt.SummaryCard("<A & B> Étoile Ω", "power", "Existing full hint", actionable=actionable)
    QVBoxLayout(host).addWidget(card)
    card.show_values("<A & B> Étoile Ω", "1,234", ["<b>Existing rich fact</b>"])
    host.resize(400, 160)
    widgets.append(host)
    return card


@pytest.mark.parametrize("key", KEYS)
def test_actionable_body_emits_once_only_at_the_matching_release(
    language: str, key: Qt.Key, widgets: list[QWidget]
) -> None:
    card = _card(widgets)
    spy = QSignalSpy(card.clicked)
    _focused(card)
    QTest.keyRelease(card, key)
    assert spy.count() == 0
    QTest.keyPress(card, key)
    assert spy.count() == 0
    QTest.keyRelease(card, key)
    assert spy.count() == 1 and spy.at(0) == ["power"]
    QTest.keyRelease(card, key)
    assert spy.count() == 1


@pytest.mark.parametrize("key", KEYS)
def test_auto_repeat_does_not_duplicate_or_create_a_key_gesture(
    language: str, key: Qt.Key, widgets: list[QWidget]
) -> None:
    card = _card(widgets)
    spy = QSignalSpy(card.clicked)
    _focused(card)
    for event_type in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        QApplication.sendEvent(card, QKeyEvent(event_type, key, Qt.KeyboardModifier.NoModifier, "", True))
    QTest.keyRelease(card, key)
    assert spy.count() == 0
    QTest.keyPress(card, key)
    for event_type in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        QApplication.sendEvent(card, QKeyEvent(event_type, key, Qt.KeyboardModifier.NoModifier, "", True))
    QTest.keyRelease(card, key)
    assert spy.count() == 1


@pytest.mark.parametrize("cancel", ("escape", "focus", "hide", "disable", "role", "mismatch"))
def test_cancellation_cannot_activate_a_later_context(language: str, cancel: str, widgets: list[QWidget]) -> None:
    card = _card(widgets)
    spy = QSignalSpy(card.clicked)
    _focused(card)
    QTest.keyPress(card, Qt.Key.Key_Space)
    if cancel == "escape":
        QTest.keyClick(card, Qt.Key.Key_Escape)
    elif cancel == "focus":
        card.clearFocus()
    elif cancel == "hide":
        card.hide()
        card.show()
    elif cancel == "disable":
        card.setEnabled(False)
        card.setEnabled(True)
    elif cancel == "role":
        card.set_actionable(False)
        card.set_actionable(True)
    else:
        QTest.keyRelease(card, Qt.Key.Key_Return)
    _focused(card)
    QTest.keyRelease(card, Qt.Key.Key_Space)
    assert spy.count() == 0
    QTest.keyClick(card, Qt.Key.Key_Enter)
    assert spy.count() == 1


def test_informative_role_keeps_facts_enabled_and_ignores_observers_and_activation(
    language: str, widgets: list[QWidget]
) -> None:
    card = _card(widgets, actionable=False)
    card.show_parts("Informative <A & B>", [("1,234", "raw-part")], ["<b>Fact</b>"])
    clicked, parts = QSignalSpy(card.clicked), QSignalSpy(card.part_clicked)
    card.window().show()
    QApplication.processEvents()
    assert card.isEnabled() and card.focusPolicy() == Qt.FocusPolicy.NoFocus
    assert card.cursor().shape() == Qt.CursorShape.ArrowCursor and ":hover" not in card.styleSheet()
    assert card.title.text() == "Informative <A & B>" and card.value_text() == "1,234"
    for key in KEYS:
        QTest.keyClick(card, key)
    QTest.mouseClick(card, Qt.MouseButton.LeftButton, pos=QPoint(2, 2))
    card.activate()
    card.activate_at(card.parts[0][0].geometry().center())
    assert clicked.count() == parts.count() == 0


def test_title_is_literal_and_accessibility_tracks_initial_and_both_update_paths(
    language: str, widgets: list[QWidget]
) -> None:
    card = _card(widgets)
    assert card.title.textFormat() == Qt.TextFormat.PlainText
    assert card.accessibleName() == "<A & B> Étoile Ω" and card.accessibleDescription() == card.hint
    assert card.lines.textFormat() == Qt.TextFormat.RichText and card.value.font().pointSize() == 14
    card.show_values("A&B <initial> Ω", "12", ["<b>rich</b>"])
    assert card.title.text() == card.accessibleName() == "A&B <initial> Ω"
    card.show_parts("<updated & title> É", [("2", "raw")], ["<i>rich</i>"])
    assert card.title.text() == card.accessibleName() == "<updated & title> É"
    assert card.accessibleDescription() == "Existing full hint" and card.lines.textFormat() == Qt.TextFormat.RichText


def test_focus_role_reuses_reserved_border_and_tab_skips_informative_cards(
    language: str, widgets: list[QWidget]
) -> None:
    root = QWidget()
    layout = QVBoxLayout(root)
    first = strategy_qt.SummaryCard("First", "first", "hint", actionable=True)
    fact = strategy_qt.SummaryCard("Fact", "fact", "hint")
    last = strategy_qt.SummaryCard("Last", "last", "hint", actionable=True)
    for card in (first, fact, last):
        card.show_values(card.title.text(), "123", ["fact"])
        layout.addWidget(card)
    widgets.append(root)
    root.show()
    _focused(first)
    assert "border: 1px solid" in first.styleSheet()
    assert f"QFrame#summary:focus {{ border-color: {theme.color('accent')}; }}" in first.styleSheet()
    before = first.sizeHint()
    QTest.keyClick(first, Qt.Key.Key_Tab)
    assert last.hasFocus() and not fact.hasFocus()
    QTest.keyClick(last, Qt.Key.Key_Backtab)
    assert first.hasFocus()
    first.set_actionable(False)
    assert first.sizeHint() == before and first.isEnabled()


def test_parts_mouse_and_interactive_children_keep_their_own_single_action(
    language: str, widgets: list[QWidget]
) -> None:
    card = _card(widgets)
    card.show_parts("Power", [("1 defend", "defend_now"), ("2 verify", "verify_now")], ["Fact"])
    button = QPushButton("Child action", card)
    card.layout().addWidget(button)
    clicked, parts, child = QSignalSpy(card.clicked), QSignalSpy(card.part_clicked), QSignalSpy(button.clicked)
    _focused(card)
    for label, key in card.parts:
        QTest.mouseClick(card, Qt.MouseButton.LeftButton, pos=label.geometry().center())
        assert parts.at(parts.count() - 1) == [key]
    assert parts.count() == 2 and clicked.count() == 0
    QTest.mouseClick(card.title, Qt.MouseButton.LeftButton)
    assert clicked.count() == 1 and parts.count() == 2
    button.setFocus()
    QTest.keyClick(button, Qt.Key.Key_Space)
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    assert child.count() == 2 and clicked.count() == 1
    card.setEnabled(False)
    card.activate_at(card.parts[0][0].geometry().center())
    card.activate()
    assert clicked.count() == 1 and parts.count() == 2


class _Strategy(strategy_qt.StrategyPage):
    """Build the real summary head; record only its existing page destinations."""

    def __init__(self, main: Any, destinations: list[str]) -> None:
        QWidget.__init__(self)
        self.main, self.destinations = main, destinations
        self.view = None
        self.now_board = strategy_board.Board(
            "now", make_card=lambda _data: QLabel("Card"), see_all=lambda _key: None, title=str
        )
        self.boards = {"now": self.now_board}
        self.now_board.stale = False
        QVBoxLayout(self).addWidget(self.now_board)
        self._build_now_head()

    def _build_targets_row(self) -> None:
        pass

    def show_subtab(self, kind: str) -> None:
        self.destinations.append(kind)


class _Squad(squad_qt.SquadPage):
    """Use the real recap constructor/filter while leaving background work absent."""

    def __init__(self, main: Any) -> None:
        QWidget.__init__(self)
        self.main, self.engine = main, main.engine
        self.faction_filter = False
        self._manual = {}
        self._fitting = self._split_fitted = False
        self._building_report = True
        self._build_merits(self)
        self._building_report = False
        self.data = {"faction": "<A & B>"}
        self.bgs_data = None
        self._show_invitations(self.data["faction"], has_targets=True)
        self.table.setRowCount(2)
        for row, worked in enumerate((True, False)):
            item = QTableWidgetItem("Raw system " + str(row))
            item.setData(Qt.ItemDataRole.UserRole + 1, worked)
            self.table.setItem(row, 0, item)


def _main() -> SimpleNamespace:
    return SimpleNamespace(
        engine=SimpleNamespace(clock=lambda: NOW, power="Arissa Lavigny-Duval", squadron=lambda: {}),
        rules=load_rules(),
        _ui_state=lambda _key: None,
        _persist=lambda *_args: None,
        show_squadron_settings=lambda: None,
        show_targeting=lambda: None,
    )


@pytest.mark.parametrize("key", KEYS)
def test_six_real_summary_callers_reach_the_existing_table_filter_and_targets(
    language: str, key: Qt.Key, widgets: list[QWidget]
) -> None:
    destinations: list[str] = []
    main = _main()
    main.show_recap = lambda: destinations.append("recap")
    main.tabs = QTabWidget()
    strategy = _Strategy(main, destinations)
    main.strategy_page = strategy
    recap = _Squad(main)
    main.tabs.addTab(strategy, "strategy")
    main.tabs.addTab(recap, "recap")
    widgets.append(main.tabs)
    main.tabs.resize(1000, 650)
    for card, expected in (
        (strategy.summary_power, "power"),
        (strategy.summary_faction, "faction"),
        (strategy.summary_activity, "recap"),
    ):
        main.tabs.setCurrentWidget(strategy)
        _focused(card)
        QTest.keyClick(card, key)
        assert destinations[-1] == expected
    assert destinations == ["power", "faction", "recap"]
    main.tabs.setCurrentWidget(recap)
    recap.faction_filter = True
    recap._apply_filter()
    _focused(recap.card_merits)
    QTest.keyClick(recap.card_merits, key)
    assert not recap.faction_filter and not recap.table.isRowHidden(1)
    _focused(recap.card_faction)
    QTest.keyClick(recap.card_faction, key)
    assert recap.faction_filter and not recap.table.isRowHidden(0) and recap.table.isRowHidden(1)
    _focused(recap.card_targets)
    QTest.keyClick(recap.card_targets, key)
    assert destinations == ["power", "faction", "recap", "targets"]
    assert main.tabs.currentWidget() is strategy
    assert [recap.table.item(row, 0).text() for row in range(2)] == ["Raw system 0", "Raw system 1"]
    recap.data = {"faction": None}
    recap.faction_filter = False
    recap.set_filter(True)
    assert recap.faction_filter is False


def test_actual_sessions_callers_remain_four_informative_facts_with_observers(
    language: str, widgets: list[QWidget]
) -> None:
    page = sessions_qt.SessionsPage(_main())
    widgets.append(page)
    page.resize(1000, 600)
    for index, card in enumerate(page.cards):
        card.show_values(f"Fact <{index} & Ω>", str(index + 1), ["Existing fact"])
        card.show()
    page.show()
    QApplication.processEvents()
    assert len(page.cards) == 4
    for card in page.cards:
        spy = QSignalSpy(card.clicked)
        assert card.isEnabled() and card.focusPolicy() == Qt.FocusPolicy.NoFocus
        assert card.cursor().shape() == Qt.CursorShape.ArrowCursor and ":hover" not in card.styleSheet()
        QTest.mouseClick(card, Qt.MouseButton.LeftButton)
        for key in KEYS:
            QTest.keyClick(card, key)
        assert spy.count() == 0
