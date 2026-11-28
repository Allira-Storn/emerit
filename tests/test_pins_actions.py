# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Pin gestures use their own captured entry, without a full application window."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent, QPoint, Qt  # noqa: E402
from PySide6.QtGui import QContextMenuEvent, QKeySequence  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QLineEdit,
    QMenu,
    QStatusBar,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from emerit import i18n  # noqa: E402
from emerit.app import navigation, pins, pins_qt, system_menu  # noqa: E402

ADDRESS = 18_014_398_509_481_987
NAME = "<A & B> Núi Hǎi's very long literal system name"


class Sheet(QWidget):
    def __init__(self, key: str) -> None:
        super().__init__()
        self.key = key
        self.followed: tuple[int, str] | None = None
        self.guide_address: int | None = None
        self._loading: object | None = None
        self._facet = "todo"
        self.here_pin = pins_qt.PinButton(self)

    def pin_target(self) -> tuple[int, str] | None:
        return self.followed

    def facet(self) -> str:
        return self._facet


class Strategy(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.key = "strategy"
        self.targets: dict[int, str] = {}
        self.cards: list[dict[str, Any]] = []
        self.card_reads: list[int] = []
        self.chosen: list[tuple[int, str, str | None]] = []
        self.published: list[dict[str, Any]] = []
        self.restored: list[navigation.Location] = []

    def target_kind(self, address: int) -> str | None:
        return self.targets.get(address)

    def target_address(self, address: int, name: str, kind: str | None) -> None:
        self.chosen.append((address, name, kind))

    def cards_of(self, address: int) -> list[dict[str, Any]]:
        self.card_reads.append(address)
        return [card for card in self.cards if card["address"] == address]

    def share_card(self, card: dict[str, Any]) -> None:
        self.published.append(card)

    def restore(self, location: navigation.Location) -> None:
        self.restored.append(location)


class Main(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.opens: list[tuple[int, str, str | None]] = []
        self.copies: list[str] = []
        self.writes: list[tuple[str, str]] = []
        self.engine = SimpleNamespace(squadron=lambda: {"name": "Synthetic squadron"})
        self.here = Sheet("here")
        self.consulted = Sheet("consulted")
        self.sheets = (self.here, self.consulted)
        self.strategy_page = Strategy()
        self.tabs = QTabWidget(self)
        for page in (*self.sheets, self.strategy_page):
            self.tabs.addTab(page, page.key)
        self.strip = pins_qt.PinStrip(self)
        self.fallback = QToolButton(self)
        self.fallback.setText("Here")
        self.outside = QLineEdit(self)
        self.nav = SimpleNamespace(
            pins=self.strip,
            buttons={"here": self.fallback},
            show_sheet=self.strip.set_current,
        )
        self.status = QStatusBar(self)
        layout = QVBoxLayout(self)
        layout.addWidget(self.fallback)
        layout.addWidget(self.strip)
        layout.addWidget(self.outside)
        layout.addWidget(self.tabs)
        self.controller = pins_qt.PinnedSheets(self)

    def _ui_state(self, _key: str) -> None:
        return None

    def _persist(self, key: str, value: str) -> None:
        self.writes.append((key, value))

    def statusBar(self) -> QStatusBar:  # noqa: N802 - Qt interface
        return self.status

    def _copy_name(self, name: str) -> None:
        self.copies.append(name)
        QApplication.clipboard().setText(name)

    def open_system(self, address: int, name: str, *, facet: str | None) -> None:
        self.opens.append((address, name, facet))
        self.consulted.followed = (address, name)
        self.consulted._facet = facet or "todo"
        self.tabs.setCurrentWidget(self.consulted)
        self.controller.consulted(self.consulted)


@pytest.fixture(params=("fr", "en"))
def main(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[Main]:
    i18n.install(request.param)
    app = QApplication.instance() or QApplication([])

    class Menu(QMenu):
        made: list[Menu] = []

        def popup(self, pos: QPoint, *_args: Any) -> None:
            self.position = pos
            self.made.append(self)
            # The inherited offscreen popup keeps Qt's focus return, without exec().
            super().popup(pos)

    monkeypatch.setattr(pins_qt, "QMenu", Menu)
    monkeypatch.setattr(system_menu, "QMenu", Menu)
    widget = Main()
    widget.resize(1500, 280)
    widget.show()
    app.processEvents()
    try:
        yield widget
    finally:
        widget.close()
        widget.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        i18n.install("fr")


def command(menu: QMenu, source: str) -> Any:
    found = [action for action in menu.actions() if action.text().split("\t")[0] == i18n.tr(source)]
    assert len(found) == 1, [action.text() for action in menu.actions()]
    return found[0]


def pin(main: Main, address: int = ADDRESS, name: str = NAME, facet: str = "markets") -> pins_qt.PinChip:
    assert main.controller.pin(address, name, facet)
    QApplication.processEvents()
    chip = main.strip.chip(address, last=False)
    assert chip is not None
    return chip


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space])
def test_keyboard_open_once_and_current_sheet_does_not_open_again(main: Main, key: Qt.Key) -> None:
    chip = pin(main)
    chip.setFocus()
    QTest.keyClick(chip, key)
    assert main.opens == [(ADDRESS, NAME, "markets")]
    QTest.keyClick(chip, key)
    assert main.opens == [(ADDRESS, NAME, "markets")]
    assert chip.current and i18n.tr(pins_qt.DISPLAYED_WORDS) in chip.accessibleDescription()


def test_copy_uses_focused_literal_name_and_does_not_open(main: Main) -> None:
    chip = pin(main)
    chip.setFocus()
    QTest.keyClick(chip, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert main.copies == [NAME] and QApplication.clipboard().text() == NAME and main.opens == []
    main.outside.setText("outside selection")
    main.outside.selectAll()
    main.outside.setFocus()
    QTest.keyClick(main.outside, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert QApplication.clipboard().text() == "outside selection" and main.copies == [NAME]


@pytest.mark.parametrize(
    "key,modifiers",
    [(Qt.Key.Key_Menu, Qt.KeyboardModifier.NoModifier), (Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier)],
)
def test_menu_keys_and_escape_keep_entry_and_focus(main: Main, key: Qt.Key, modifiers: Qt.KeyboardModifier) -> None:
    chip = pin(main)
    chip.setFocus()
    QTest.keyClick(chip, key, modifiers)
    made = system_menu.QMenu.made
    assert len(made) == 1 and main.opens == []
    menu = made[0]
    assert menu.position == chip.mapToGlobal(chip.rect().center())
    assert command(menu, "Ouvrir la fiche") and command(menu, "Désépingler")
    QTest.keyClick(menu, Qt.Key.Key_Escape)
    QApplication.processEvents()
    assert main.focusWidget() is chip
    # Offscreen has no OS activation return; the product has already restored the target.
    main.activateWindow()
    QTest.qWait(1)
    assert chip.hasFocus()
    assert main.controller.model.is_pinned(ADDRESS) and main.opens == []


def test_mouse_context_event_uses_the_same_common_menu(main: Main) -> None:
    chip = pin(main)
    centre = chip.rect().center()
    QApplication.sendEvent(chip, QContextMenuEvent(QContextMenuEvent.Reason.Mouse, centre, chip.mapToGlobal(centre)))
    assert len(system_menu.QMenu.made) == 1 and main.opens == []
    assert [action.text().split("\t")[0] for action in system_menu.QMenu.made[0].actions()][:5] == [
        i18n.tr(system_menu.OPEN_WORDS),
        i18n.tr(system_menu.COPY_WORDS),
        "",
        f"★ {i18n.tr("Cible d'escadron")}",
        f"☆ {i18n.tr('Cible perso')}",
    ]


def test_pin_menu_opens_current_facet_and_common_default_is_unchanged(main: Main) -> None:
    pin(main)
    menu = main.controller.menu_for(ADDRESS)
    assert menu is not None
    assert main.controller.model.set_facet(ADDRESS, "ground")
    main.controller.refresh()
    main.controller.show_position(42)
    main.tabs.setCurrentWidget(main.strategy_page)
    command(menu, "Ouvrir la fiche").trigger()
    assert main.opens == [(ADDRESS, NAME, "ground")]
    command(menu, "Ouvrir la fiche").trigger()
    assert len(main.opens) == 1
    default = system_menu.system_menu(main, 42, "Other", facet="mining")
    command(default, "Ouvrir la fiche").trigger()
    assert main.opens[-1] == (42, "Other", "mining")


@pytest.mark.parametrize("transition", ["removed", "repinned", "last_replaced", "last_aba", "last_pinned"])
def test_stale_commands_are_revoked_while_captured_copy_remains_valid(main: Main, transition: str) -> None:
    if transition.startswith("last"):
        main.controller.model.consulted(ADDRESS, NAME, "markets")
        main.controller.refresh()
    else:
        pin(main)
    menu = main.controller.menu_for(ADDRESS)
    assert menu is not None
    if transition in ("removed", "repinned"):
        main.controller.unpin(ADDRESS)
        if transition == "repinned":
            main.controller.pin(ADDRESS, NAME, "ground")
    elif transition == "last_pinned":
        main.controller.pin(ADDRESS, NAME, "ground")
    else:
        main.controller.model.consulted(42, "B", "todo")
        main.controller.refresh()
        if transition == "last_aba":
            main.controller.model.consulted(ADDRESS, NAME, "ground")
            main.controller.refresh()
    before = (pins.encode(main.controller.model.pinned), main.controller.model.last, list(main.writes))
    command(menu, "Ouvrir la fiche").trigger()
    if transition.startswith("last"):
        command(menu, "Épingler").trigger()
    else:
        command(menu, "Désépingler").trigger()
        command(menu, "Vers la droite").trigger()
    command(menu, "Copier le nom du système").trigger()
    assert main.opens == [] and main.copies == [NAME]
    assert before == (pins.encode(main.controller.model.pinned), main.controller.model.last, main.writes)


def test_common_targets_and_known_shares_keep_the_captured_system(main: Main) -> None:
    pin(main)
    card = {"address": ADDRESS, "key": "synthetic", "kind": "defend", "headline": "Synthetic"}
    main.strategy_page.cards = [card]
    menu = main.controller.menu_for(ADDRESS)
    assert menu is not None
    main.controller.unpin(ADDRESS)
    main.controller.model.consulted(42, "B", "todo")
    main.controller.refresh()
    targets = [action for action in menu.actions() if action.isCheckable()]
    assert len(targets) == 2
    targets[1].trigger()
    shares = [
        action
        for action in menu.actions()
        if action.text().startswith(i18n.tr("Partager sur Discord ({0})…").split("{")[0])
    ]
    assert len(shares) == 1
    shares[0].trigger()
    assert main.strategy_page.chosen == [(ADDRESS, NAME, "perso")]
    assert main.strategy_page.published == [card] and main.strategy_page.card_reads == [ADDRESS]
    assert main.opens == []


def test_full_reason_is_reachable_without_last_or_overflow_and_clears(main: Main) -> None:
    for number in range(pins.PIN_LIMIT):
        pin(main, 100 + number, f"S{number}", "todo")
    assert main.controller.model.last is None and not main.strip.hidden and main.strip.more.isHidden()
    generic = i18n.ntr(*pins_qt.PIN_FULL_NOTE, pins.PIN_LIMIT).format(pins.PIN_LIMIT)
    for chip in main.strip.visible_chips():
        assert generic in chip.accessibleDescription() and chip.name in chip.accessibleDescription()
        assert i18n.tr(pins_qt.PIN_FULL_WORDS).format(chip.name, pins.PIN_LIMIT) not in chip.accessibleDescription()
        chip.setFocus()
        assert chip.hasFocus()
    main.here.followed = (42, "Candidate")
    main.controller.sync_button(main.here)
    button = main.here.here_pin
    assert not button.isEnabled() and not button.isChecked()
    assert i18n.tr(pins_qt.PIN_FULL_WORDS).format("Candidate", pins.PIN_LIMIT) in button.accessibleDescription()
    writes = list(main.writes)
    button.click()
    assert len(main.controller.model.pinned) == pins.PIN_LIMIT and main.writes == writes
    main.controller.unpin(100)
    assert button.isEnabled() and all(generic not in chip.accessibleDescription() for chip in main.strip.chips)


def test_full_last_action_is_named_but_unpin_remains_enabled(main: Main) -> None:
    for number in range(pins.PIN_LIMIT):
        pin(main, 100 + number, f"S{number}", "todo")
    main.controller.model.consulted(ADDRESS, NAME, "markets")
    main.controller.refresh()
    menu = main.controller.menu_for(ADDRESS)
    label = i18n.ntr(*pins_qt.PIN_FULL_ACTION, pins.PIN_LIMIT).format(pins.PIN_LIMIT)
    full = [action for action in menu.actions() if action.text() == label]
    assert len(full) == 1 and not full[0].isEnabled()
    assert command(main.controller.menu_for(100), "Désépingler").isEnabled()
    main.here.followed = (100, "S0")
    main.controller.sync_button(main.here)
    assert main.here.here_pin.isEnabled() and main.here.here_pin.isChecked()
    main.here._loading = object()
    main.controller.sync_button(main.here)
    assert not main.here.here_pin.isEnabled()
    main.here._loading = None
    main.here.followed = None
    main.controller.sync_button(main.here)
    assert not main.here.here_pin.isEnabled()


def test_overflow_names_are_literal_and_old_open_is_not_retargeted(main: Main) -> None:
    for number in range(pins.PIN_LIMIT):
        pin(main, ADDRESS + number, NAME + str(number), "markets")
    main.resize(280, 280)
    QApplication.processEvents()
    assert main.strip.hidden and main.strip.more.isVisible()
    generic = i18n.ntr(*pins_qt.PIN_FULL_NOTE, pins.PIN_LIMIT).format(pins.PIN_LIMIT)
    assert generic in main.strip.more.accessibleDescription()
    main.strip._fill_more()
    actions = main.strip.more_menu.actions()
    old = main.strip.hidden[0].context()
    assert all(QKeySequence.mnemonic(action.text()).isEmpty() for action in actions)
    assert [action.text().replace("&&", "&") for action in actions] == [chip.label for chip in main.strip.hidden]
    main.controller.unpin(old.address)
    assert generic not in main.strip.more.accessibleDescription()
    main.controller.pin(old.address, old.name, "ground")
    assert generic in main.strip.more.accessibleDescription()
    actions[0].trigger()
    assert main.opens == []


def test_tab_and_backtab_follow_the_visible_order_after_reordering(main: Main) -> None:
    a = pin(main)
    b = pin(main, 42, "B", "todo")
    c = pin(main, 43, "C", "todo")
    a.setFocus()
    QTest.keyClick(a, Qt.Key.Key_Tab)
    assert b.hasFocus()
    QTest.keyClick(b, Qt.Key.Key_Backtab)
    assert a.hasFocus()
    main.controller.move(43, 0)
    c.setFocus()
    QTest.keyClick(c, Qt.Key.Key_Tab)
    assert a.hasFocus()


def test_last_sheet_enter_uses_its_facet_and_delete_remains_unavailable(main: Main) -> None:
    main.controller.model.consulted(ADDRESS, NAME, "ground")
    main.controller.refresh()
    chip = main.strip.chip(ADDRESS, last=True)
    chip.setFocus()
    assert i18n.tr(pins_qt.CHIP_DELETE_TIP) not in chip.accessibleDescription()
    QTest.keyClick(chip, Qt.Key.Key_Return)
    assert main.opens == [(ADDRESS, NAME, "ground")]
    assert main.writes == [] and main.controller.model.last == pins.Pin(ADDRESS, NAME, "ground")


def test_unpin_from_popup_returns_focus_to_a_surviving_neighbor(main: Main) -> None:
    a = pin(main)
    b = pin(main, 42, "B", "todo")
    a.setFocus()
    QTest.keyClick(a, Qt.Key.Key_Menu)
    menu = system_menu.QMenu.made[-1]
    command(menu, "Désépingler").trigger()
    menu.hide()
    QApplication.processEvents()
    assert main.strip.chip(ADDRESS) is None and main.focusWidget() is b
    main.activateWindow()
    QTest.qWait(1)
    assert b.hasFocus()
    assert main.opens == [] and main.controller.model.pinned == [pins.Pin(42, "B", "todo")]


def test_delete_only_pinned_entries_and_focus_survives_removal(main: Main) -> None:
    first = pin(main)
    second = pin(main, 42, "B", "todo")
    first.setFocus()
    QTest.keyClick(first, Qt.Key.Key_Delete)
    QApplication.processEvents()
    assert not main.controller.model.is_pinned(ADDRESS) and second.hasFocus() and main.opens == []
    main.controller.model.consulted(43, "Last", "todo")
    main.controller.refresh()
    last = main.strip.chip(43, last=True)
    last.setFocus()
    writes = list(main.writes)
    QTest.keyClick(last, Qt.Key.Key_Delete)
    assert main.controller.model.last == pins.Pin(43, "Last", "todo") and main.writes == writes
    main.controller.model.last = None
    main.controller.refresh()
    second.setFocus()
    QTest.keyClick(second, Qt.Key.Key_Delete)
    QApplication.processEvents()
    assert main.strip.isHidden() and main.fallback.hasFocus() and main.opens == []


def test_position_and_displayed_sheet_have_independent_accessible_states(main: Main) -> None:
    a = pin(main)
    b = pin(main, 42, "B", "todo")
    widths = (a.full_width(), a.least_width(), a._zone().width())
    main.controller.show_position(ADDRESS)
    main.strip.set_current(42)
    assert a.here and not a.current and b.current and not b.here
    assert i18n.tr(pins_qt.HERE_WORDS) in a.accessibleDescription()
    assert i18n.tr(pins_qt.DISPLAYED_WORDS) not in a.accessibleDescription()
    assert i18n.tr(pins_qt.DISPLAYED_WORDS) in b.accessibleDescription()
    main.strip.set_current(ADDRESS)
    assert a.current and a.here and not b.current
    main.controller.show_position(None)
    assert not a.here and i18n.tr(pins_qt.HERE_WORDS) not in a.accessibleDescription()
    assert widths == (a.full_width(), a.least_width(), a._zone().width()) and widths[-1] == 16
