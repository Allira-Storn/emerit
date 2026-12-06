# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Navigation between the main screens.

Une barre de navigation en deux groupes ; un seul chemin pour ouvrir un système (`MainWindow.open_system`) depuis
toute liste et tout bouton ; un historique de la fenêtre, dont le retour nomme l'origine et retrouve la ligne d'où la
fiche a été ouverte ; le même menu partout ; les raccourcis ; et les correctifs trouvés en route (l'écran Ici recalculé
sur évènement et non plus toutes les 5 s, l'infobulle du RES d'une ligne relue en base)."""

from __future__ import annotations

import ast
import dataclasses
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from emerit.app import navigation
from emerit.app.navigation import Location
from emerit.config import Settings
from tests.test_contribution import CIBLE, MAISON
from tests.test_frame import NUI, _shown, engine, window  # noqa: F401 - les fixtures de la fenêtre du cadre

APP = Path(__file__).resolve().parents[1] / "src" / "emerit" / "app"


def drag_tab(main: Any, button: Any, *, right: bool, cancel: bool = False) -> None:
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    workspace = main.tabs
    start = QPoint(button.width() // 3, button.height() // 2)
    x = workspace.width() * (3 if right else 1) // 4
    y = -120 if cancel else workspace.height() // 3
    target = workspace.mapToGlobal(QPoint(x, y))
    QTest.mousePress(button, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start)
    for position in (button.mapToGlobal(start + QPoint(16, 0)), target):
        move = QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(button.mapFromGlobal(position)),
            QPointF(position),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(button, move)
    assert workspace.preview.isVisible() == (not cancel)
    QTest.mouseRelease(button, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, button.mapFromGlobal(target))
    QApplication.processEvents()
    assert not workspace.preview.isVisible()


def choose_facet(page: Any, key: str) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from emerit.app import present

    bar = page.facet_bar
    center = bar.tabRect(present.SHEET_FACETS.index(key)).center()
    assert QApplication.widgetAt(bar.mapToGlobal(center)) is bar
    QTest.mouseClick(bar, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, center)


def test_dragging_pages_keeps_both_visible_at_half_screen(window: Any) -> None:  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    _shown(window, 944, 835)
    workspace = window.tabs
    recap, destinations = window.squad_page, window.candidates_page
    QTest.mouseClick(window.nav.buttons["squad"], Qt.MouseButton.LeftButton)
    drag_tab(window, window.nav.buttons["candidates"], right=True)
    assert window.width() == 944
    assert workspace.visible_pages() == (recap, destinations)
    assert all(page.isVisible() for page in workspace.visible_pages())
    left, right = workspace.panes
    assert [left.title.text(), right.title.text()] == ["Bilan", "Destinations"]
    assert "Bilan" in left.expand.accessibleName() and "Destinations" in right.expand.accessibleName()
    QTest.mouseClick(left.title, Qt.MouseButton.LeftButton)
    assert workspace.currentWidget() is recap
    drag_tab(window, window.nav.buttons["guide"], right=True, cancel=True)
    assert workspace.visible_pages() == (recap, destinations) and workspace.currentWidget() is recap
    drag_tab(window, window.nav.buttons["squad"], right=True)
    assert workspace.visible_pages() == (destinations, recap)
    left.expand.setFocus()
    QTest.keyClick(left.expand, Qt.Key.Key_Space)
    QApplication.processEvents()
    assert workspace.visible_pages() == (destinations,)
    assert destinations.isVisible() and not recap.isVisible()


def test_delayed_sheet_readings_stay_in_their_panes(window: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    _shown(window, 944, 835)
    workspace = window.tabs
    pins = window.pins
    assert pins.pin(MAISON, "Maison", "todo") and pins.pin(NUI, "Núi Hǎi", "todo")
    QApplication.processEvents()
    QTest.mouseClick(pins.strip.chip(MAISON), Qt.MouseButton.LeftButton)
    left = workspace.currentWidget()
    assert left.followed == (MAISON, "Maison")
    pending = []
    request = window._request_view

    def defer_guides(name, compute, apply):
        if name in ("consulted:guide", "side:guide"):
            pending.append((name, compute(), apply))
        else:
            request(name, compute, apply)

    monkeypatch.setattr(window, "_request_view", defer_guides)
    second_pin = pins.strip.chip(NUI)
    assert second_pin.isVisible()
    drag_tab(window, second_pin, right=True)
    right = workspace.currentWidget()
    assert workspace.visible_pages() == (left, right)
    assert (left.followed, right.followed) == ((MAISON, "Maison"), (NUI, "Núi Hǎi"))
    choose_facet(right, "powerplay")
    choose_facet(left, "mining")
    left.refresh_guide()
    QApplication.processEvents()
    assert workspace.currentWidget() is left
    assert (left.facet(), right.facet()) == ("mining", "powerplay")
    assert {name for name, _, _ in pending} == {"consulted:guide", "side:guide"}
    for _, payload, apply in reversed(tuple(pending)):
        apply(payload)
    QApplication.processEvents()
    assert (left.guide_address, right.guide_address) == (MAISON, NUI)
    assert (left.facet(), right.facet()) == ("mining", "powerplay")
    assert workspace.currentWidget() is left
    assert [pane.title.text() for pane in workspace.panes] == ["Maison", "Núi Hǎi"]
    assert [pin.address for pin in pins.model.pinned] == [MAISON, NUI]
    QTest.mouseClick(workspace.panes[1].expand, Qt.MouseButton.LeftButton)
    assert workspace.visible_pages() == (right,) and right.guide_address == NUI and right.facet() == "powerplay"


def test_two_system_tabs_keep_their_own_address_facet_and_history(
    window: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from PySide6.QtWidgets import QApplication

    _shown(window, 1520, 900)
    window.timer.stop()
    window.tabs.setCurrentWidget(window.squad_page)
    window.open_system(MAISON, "Maison", facet="powerplay")
    first = window.consulted
    saved = list(window.history)
    window.pins.pin(MAISON, "Maison", "powerplay")
    window.pins.pin(CIBLE, "Cible LYR", "markets")
    window._fill_split_menu()
    action = next(a for a in window.context_bar.split.menu().actions() if a.text() == "Cible LYR")
    action.trigger()
    QApplication.processEvents()
    first_page, second = window.tabs.visible_pages()
    assert first_page is first and first.followed[0] == MAISON and first.facet() == "powerplay"
    assert second.followed[0] == CIBLE and second.facet() == "markets"
    assert first._view("guide") != second._view("guide")
    second.show_facet("rules")
    assert first.facet() == "powerplay"
    second_history = window.history
    saved_second = list(second_history)
    monkeypatch.setattr(first, "consult", lambda *a, **k: pytest.fail("A visible tab was reopened"))
    window.pins.strip.chip(MAISON).click()
    assert window.tabs.currentWidget() is first and window.history == saved
    assert second_history == saved_second
    window.go_back()
    assert window.tabs.visible_pages() == (window.squad_page, second)
    first_history = window.history
    saved_first = list(first_history)
    window.open_system(CIBLE, "Cible LYR", facet="rules")
    assert window.tabs.currentWidget() is second and window.history[-1].screen == "squad"
    assert first_history == saved_first
    window.tabs.panes[1].expand.click()
    assert window.tabs.visible_pages() == (second,) and second.facet() == "rules"


pytest.importorskip("PySide6")


# --- les libellés du retour, sans Qt ------------------------------------------------------------------------------


def test_a_back_button_names_where_it_leads() -> None:
    assert navigation.back_text(Location("candidates"), "Destinations") == (
        "← Destinations",
        "Revient à l'écran Destinations, d'où tu as ouvert cette fiche",
    )
    assert navigation.back_text(Location("strategy", "table:tick"), "Stratégie") == (
        "← Stratégie › Au tick",
        "Revient à la page Au tick de l'écran Stratégie, d'où tu as ouvert cette fiche",
    )
    # une fiche d'un autre système se nomme par lui ; du même système, par son écran
    consulted = Location("guide", "consulted", address=5, name="HR 1919")
    assert navigation.back_text(consulted, "Ici", current=7) == (
        "← HR 1919",
        "Revient à la fiche de HR 1919, d'où tu as ouvert celle-ci",
    )
    assert navigation.back_text(consulted, "Ici", current=5)[0] == "← Ici"
    # sans endroit noté : le tableau de bord de Stratégie
    assert navigation.back_text(None, "Stratégie") == ("← Stratégie", "Revient au tableau de bord de l'écran Stratégie")


def test_the_history_keeps_the_last_places_once_each() -> None:
    history: list[Location] = []
    navigation.push(history, Location("candidates", address=1))
    navigation.push(history, Location("candidates", address=1))  # le même endroit de suite ne compte qu'une fois
    assert history == [Location("candidates", address=1)]
    for address in range(30):
        navigation.push(history, Location("squad", address=address))
    assert len(history) == navigation.HISTORY_LIMIT and history[-1].address == 29


def test_every_opening_goes_through_open_system() -> None:
    """Les anciens chemins (`open_in_guide`, `open_detail`) ne sont plus appelés que par `open_system` et le retour
    (`_restore`, `StrategyPage.restore`) : un quinzième point d'entrée ne peut pas contourner l'historique."""
    allowed = {"open_system", "_restore", "restore", "_load_detail"}
    callers: dict[str, set[str]] = {"open_in_guide": set(), "open_detail": set()}
    for path in APP.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in ast.walk(tree):
            if not isinstance(function, ast.FunctionDef):
                continue
            for node in ast.walk(function):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    if node.func.attr in callers:
                        callers[node.func.attr].add(f"{path.stem}.{function.name}")
    for name, found in callers.items():
        strays = {caller for caller in found if caller.split(".")[1] not in allowed}
        assert strays == set(), (name, strays)


# --- la fenêtre du cadre : Ici, Destinations, Bilan, recherche -----------------------------------------------------


def _label(button: Any) -> str:
    """Le libellé entier d'un bouton de retour : coupé par « … » (une police large), il ouvre son infobulle."""
    text = button.text()
    return button.toolTip().splitlines()[0] if text.endswith("…") else text


def _spy_open(window: Any, monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, str | None]]:  # noqa: F811
    opened: list[tuple[int, str | None]] = []
    original = window.open_system

    def spy(address: int, name: str | None, *, facet: str | None = None) -> None:
        opened.append((int(address), facet))
        original(address, name, facet=facet)

    monkeypatch.setattr(window, "open_system", spy)
    return opened


def _destinations(window: Any, rows: list[tuple[int, str]]) -> None:  # noqa: F811
    """Des lignes dans la table des Destinations, comme une page relue : `visible_rows` et les cellules."""
    from PySide6.QtWidgets import QTableWidgetItem

    window.visible_rows = [{"system_address": address, "system_name": name} for address, name in rows]
    table = window.candidates_table
    table.setRowCount(len(rows))
    for row, (_address, name) in enumerate(rows):
        table.setItem(row, 0, QTableWidgetItem(str(row + 1)))
        table.setItem(row, 4, QTableWidgetItem(name))


def test_each_list_and_button_opens_through_open_system_with_its_facet(
    window: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _shown(window)
    opened = _spy_open(window, monkeypatch)
    # Destinations : double-clic (et Entrée, « Ouvrir la fiche », qui passent par lui)
    _destinations(window, [(MAISON, "Maison")])
    window.on_candidate_double_clicked(0, 0)
    # la recherche du bandeau
    window.show_here_followed()
    window.open_searched_system("Maison")
    # « Voir {destination} » de « Mieux ailleurs »
    window.show_here_followed()
    window.here._banner = {"elsewhere": {"address": MAISON, "name": "Maison"}}
    window.here.open_elsewhere()
    # « Épingler » sur l'écran Ici (le système affiché : ta position, Cible LYR), puis sa pastille de la barre des
    # écrans, qui rouvre la fiche dans sa facette (D221)
    window.show_here_followed()
    window.here.refresh_guide()
    window.here.toggle_pin()
    assert window.tabs.currentWidget() is window.here  # épingler ne quitte pas Ici
    window.nav.pins.chip(CIBLE).click()
    # une ligne du Bilan
    window.tabs.setCurrentWidget(window.squad_page)
    window.squad_page.refresh(force=True)
    row = next(r for r in range(window.squad_page.table.rowCount()) if window.squad_page.row_address(r) == CIBLE)
    window.squad_page.on_table_clicked(row, 0)
    assert opened == [
        (MAISON, "mining"),
        (MAISON, "todo"),
        (MAISON, "mining"),
        (CIBLE, "todo"),
        (CIBLE, "powerplay"),
    ]


def test_the_back_of_a_sheet_returns_to_the_row_it_was_opened_from(window: Any) -> None:  # noqa: F811
    _shown(window)
    squad, sheet = window.squad_page, window.consulted
    # une ligne du Bilan : la fiche consultée, facette « Powerplay et BGS », et son retour revient au Bilan, sur cette
    # ligne
    window.tabs.setCurrentWidget(squad)
    squad.refresh(force=True)
    row = next(r for r in range(squad.table.rowCount()) if squad.row_address(r) == CIBLE)
    squad.table.selectRow(row)
    squad.on_table_clicked(row, 0)
    assert window.tabs.currentWidget() is sheet and sheet.facet() == "powerplay"
    assert _label(sheet.here_origin) == "← Bilan"
    assert sheet.here_origin.toolTip() == "Revient à l'écran Bilan, d'où tu as ouvert cette fiche"
    sheet.here_origin.click()
    assert window.tabs.currentWidget() is squad and squad.row_address(squad.table.currentRow()) == CIBLE
    assert window.history == []
    # une destination : la fiche consultée, dont le retour nomme les Destinations
    window.tabs.setCurrentWidget(window.candidates_page)
    _destinations(window, [(1, "Un"), (MAISON, "Maison"), (CIBLE, "Cible LYR")])
    window.visible_rows[1]["best_activity"] = "bounty_hunting"
    sheet.show_facet("mining", quiet=True)
    window.candidates_table.selectRow(1)
    window.on_candidate_double_clicked(1, 0)
    assert window.tabs.currentWidget() is sheet and sheet.followed == (MAISON, "Maison")
    assert sheet.facet() == "todo"
    assert not sheet.here_origin.isHidden() and _label(sheet.here_origin) == "← Destinations"
    # la table s'est rechargée entre-temps, dans un autre ordre : la ligne se retrouve par son adresse
    _destinations(window, [(CIBLE, "Cible LYR"), (1, "Un"), (MAISON, "Maison")])
    sheet.here_origin.click()
    assert window.tabs.currentWidget() is window.candidates_page and window.candidates_table.currentRow() == 2
    assert window.here.follow_current and sheet.here_origin.isHidden()  # Ici suit toujours ta position


def test_a_sheet_opened_from_a_sheet_comes_back_to_it(window: Any) -> None:  # noqa: F811
    _shown(window)
    sheet = window.consulted
    window.open_searched_system("Maison")  # depuis Ici, qui suit ta position (Cible LYR)
    # « Revenir à ma position » y suffit
    assert sheet.followed == (MAISON, "Maison") and sheet.here_origin.isHidden()
    sheet._banner = {"elsewhere": {"address": CIBLE, "name": "Cible LYR"}}
    sheet.open_elsewhere()  # de la fiche de Maison, celle de Cible LYR
    assert sheet.followed == (CIBLE, "Cible LYR") and _label(sheet.here_origin) == "← Maison"
    window.go_back()
    assert sheet.followed == (MAISON, "Maison") and sheet.here_origin.isHidden()
    assert sheet.facet() == "todo"  # la facette d'alors, retrouvée
    window.go_back()
    assert window.tabs.currentWidget() is window.here and window.history == []


def test_keys_and_the_mouse_go_back_and_jump_between_screens(window: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QKeySequence, QMouseEvent
    from PySide6.QtWidgets import QApplication

    _shown(window)
    # Ctrl+1 à Ctrl+7 : les écrans dans l'ordre de la barre, leur bouton coché, l'historique oublié
    window.open_searched_system("Maison")
    for index, shortcut in enumerate(window.screen_shortcuts):
        assert shortcut.key() == QKeySequence(f"Ctrl+{index + 1}")
        shortcut.activated.emit()
        assert window.tabs.currentIndex() == index and window.nav.group.checkedId() == index
        assert window.history == []
    # Échap dans une fiche, Alt+Gauche, le bouton « précédent » de la souris : le retour
    window.tabs.setCurrentWidget(window.candidates_page)
    _destinations(window, [(MAISON, "Maison")])
    window.on_candidate_double_clicked(0, 0)
    window.escape_shortcuts[0].activated.emit()
    assert window.tabs.currentWidget() is window.candidates_page
    window.on_candidate_double_clicked(0, 0)
    assert window.back_shortcut.key() == QKeySequence(QKeySequence.StandardKey.Back)
    window.back_shortcut.activated.emit()
    assert window.tabs.currentWidget() is window.candidates_page
    window.on_candidate_double_clicked(0, 0)
    press = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        QPointF(5, 5),
        QPointF(5, 5),
        Qt.MouseButton.BackButton,
        Qt.MouseButton.BackButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(window.here.here_name, press)
    assert window.tabs.currentWidget() is window.candidates_page
    # Échap hors d'une fiche ne fait rien
    window.show_here_followed()
    window.escape_shortcuts[0].activated.emit()
    assert window.tabs.currentWidget() is window.guide_page
    # F5 relit l'écran affiché, et ne lance jamais le classement des Destinations
    asked: list[str] = []
    monkeypatch.setattr(window.engine, "request", lambda name, *args, **kwargs: asked.append(name))
    for page in (window.guide_page, window.candidates_page, window.strategy_page, window.squad_page):
        window.tabs.setCurrentWidget(page)
        window.refresh_shortcut.activated.emit()
    assert "candidates" not in asked


def test_mouse_back_filter_follows_close_reopen_and_quit(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only live registrations observe mouse events; reopening keeps one owner."""
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from emerit.app import nav_qt
    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow
    from emerit.collector import prepare_database

    original = nav_qt.BackButtonFilter

    class ObservedFilter(original):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.mouse_presses = 0

        def eventFilter(self, watched: Any, event: Any) -> bool:  # noqa: N802 - API Qt
            if event.type() == QEvent.Type.MouseButtonPress:
                self.mouse_presses += 1
            return super().eventFilter(watched, event)

    monkeypatch.setattr(nav_qt, "BackButtonFilter", ObservedFilter)
    app = QApplication.instance() or QApplication([])
    moment = datetime(2026, 9, 25, 12, tzinfo=UTC)
    prepare_database(settings)
    owner = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: moment)
    windows, calls, notices = [], [], []

    def click(main: Any, button: Any) -> None:
        QTest.mouseClick(main, button)
        app.processEvents()

    try:
        for index in range(2):
            main = MainWindow(owner, settings)
            windows.append(main)
            main._back_filter.back = lambda index=index: calls.append(index)
            main.show()
        app.processEvents()
        first, second = windows
        first_filter = first._back_filter
        assert first._back_filter_installed and second._back_filter_installed
        click(first, Qt.MouseButton.BackButton)
        assert calls == [0]
        before = first_filter.mouse_presses
        click(second, Qt.MouseButton.LeftButton)
        assert calls == [0] and first_filter.mouse_presses > before

        first.quitting = True
        assert first.close()
        assert not first._back_filter_installed
        retired = first_filter.mouse_presses
        click(second, Qt.MouseButton.LeftButton)
        click(second, Qt.MouseButton.BackButton)
        assert calls == [0, 1] and first_filter.mouse_presses == retired

        first.show()
        app.processEvents()
        assert first._back_filter is first_filter and first._back_filter_installed
        click(first, Qt.MouseButton.BackButton)
        click(first, Qt.MouseButton.LeftButton)
        assert calls == [0, 1, 0]

        first.quitting = False
        first.tray = SimpleNamespace(showMessage=lambda *args: notices.append(args))
        assert not first.close()
        assert first.quitting and not first._back_filter_installed and not notices
        retired = first_filter.mouse_presses
        click(second, Qt.MouseButton.BackButton)
        assert calls == [0, 1, 0, 1] and first_filter.mouse_presses == retired
    finally:
        for main in windows:
            main.timer.stop()
            main.stop_views()
            owner.unsubscribe(main.listener)
            main.tray = None
            main.quitting = True
            main.close()
            main.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        owner.stop()
        app.processEvents()


def test_a_jump_forgets_where_the_sheet_came_from(window: Any) -> None:  # noqa: F811
    """Un changement d'écran qui n'est ni une ouverture ni un retour (le bandeau de contexte, une bannière, la barre)
    est un saut : l'historique de retour ne vaut plus, et Alt+Gauche hors d'une fiche ne ramène nulle part."""
    _shown(window)
    window.tabs.setCurrentWidget(window.candidates_page)
    _destinations(window, [(MAISON, "Maison")])
    window.on_candidate_double_clicked(0, 0)
    assert [location.screen for location in window.history] == ["candidates"]
    window.context_bar.merits.click()
    assert window.tabs.currentWidget() is window.squad_page and window.history == []
    window.back_shortcut.activated.emit()
    assert window.tabs.currentWidget() is window.squad_page


def test_the_navigation_bar_follows_the_shown_screen_in_two_groups(window: Any) -> None:  # noqa: F811
    from PySide6.QtCore import QPoint

    _shown(window, 1520, 793)
    nav = window.nav
    assert list(nav.buttons) == [
        "guide",
        "candidates",
        "strategy",
        "squad",
        "rules",
        "activity",
        "settings",
    ]
    assert [nav.buttons[key].text() for key in window.screen_keys] == [
        window.tabs.tabText(index) for index in range(len(window.screen_keys))
    ]
    # la fiche consultée est une page de la pile hors des boutons : sa pastille (la dernière fiche consultée, D221) est
    # surlignée comme le bouton d'un écran, un seul à la fois ; le retour recoche l'écran d'origine
    window.tabs.setCurrentWidget(window.candidates_page)
    window.open_system(MAISON, "Maison")
    chip = nav.pins.chip(MAISON)
    assert window.tabs.currentWidget() is window.consulted and chip is not None and chip.last and chip.current
    assert nav.group.checkedButton() is None
    window.go_back()
    assert nav.buttons["candidates"].isChecked() and not chip.current
    window.open_system(MAISON, "Maison")
    # les outils à droite, après le ressort
    squad = nav.buttons["squad"].mapTo(nav, QPoint(0, 0)).x()
    rules = nav.buttons["rules"].mapTo(nav, QPoint(0, 0)).x()
    settings_button = nav.buttons["settings"]
    assert rules > squad + nav.buttons["squad"].width() + 12  # le ressort entre les deux groupes
    assert settings_button.mapTo(nav, QPoint(settings_button.width(), 0)).x() > nav.width() - 12
    # le bouton suit l'écran affiché, quel que soit le chemin (le bandeau de contexte ici)
    window.context_bar.merits.click()
    assert window.tabs.currentWidget() is window.squad_page and nav.buttons["squad"].isChecked()
    assert "(Ctrl+4)" in nav.buttons["squad"].toolTip()
    # la barre passe à la ligne plutôt que d'imposer sa largeur à la fenêtre
    assert nav.minimumSizeHint().width() < 400


def test_here_is_recomputed_on_events_not_every_five_seconds(window: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from PySide6.QtWidgets import QApplication

    _shown(window)
    computed: list[float] = []
    compute = window.here._compute_guide
    monkeypatch.setattr(
        window.here, "_compute_guide", lambda key, *rest: (computed.append(time.monotonic()), compute(key, *rest))[1]
    )
    window.tabs.setCurrentWidget(window.guide_page)
    window.here.refresh_guide()
    assert len(computed) == 1
    # l'horloge, toutes les 5 s : rien avant une minute sans évènement
    for _ in range(5):
        window.refresh_periodic()
    assert len(computed) == 1
    window.here._guide_requested_at -= 61
    window.refresh_periodic()
    assert len(computed) == 2
    # A visible guide request still uses the current reader immediately.
    window.pending = {"guide"}
    window.flush_pending()
    assert len(computed) == 3
    key = window.here._cache_active_key
    address = window.here.guide_address
    cache = window.sheet_cache
    assert cache.get(key, "guide") is not None
    source = cache.source_revision(address, "guide")
    # A hidden request alone does not invalidate received sources: the return stays warm.
    window.tabs.setCurrentWidget(window.settings_page)
    window.pending = {"guide"}
    window.flush_pending()
    window.pending = {"guide"}
    window.flush_pending()
    assert len(computed) == 3 and window.here._guide_stale
    assert cache.source_revision(address, "guide") == source
    window.tabs.setCurrentWidget(window.guide_page)
    assert len(computed) == 3 and not window.here._guide_stale
    # Actual derive completions invalidate sources, coalescing hidden work into one calculation on return.
    window.tabs.setCurrentWidget(window.settings_page)
    for _ in range(2):
        window.engine._job_derive()
        QApplication.processEvents()
        window.coalesce.stop()
        window.flush_pending()
    assert len(computed) == 3 and window.here._guide_stale
    retained = cache.get(key, "guide", allow_dirty=True)
    assert retained is not None and retained.dirty
    assert cache.source_revision(address, "guide") != source
    window.tabs.setCurrentWidget(window.guide_page)
    assert len(computed) == 4 and not window.here._guide_stale
    assert cache.get(window.here._cache_active_key, "guide") is not None


def test_a_destination_opens_with_one_computation_of_its_sheet(window: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """Le double-clic décochait « Suivre » avant de poser le système : deux fiches calculées pour une ; la fiche
    consultée pose sa facette sans rien calculer, puis son système (lot B, tranche 4)."""
    _shown(window)
    computed: list[Any] = []
    compute = window.consulted._compute_guide
    monkeypatch.setattr(
        window.consulted,
        "_compute_guide",
        lambda key, *rest, **options: (computed.append(key[1]), compute(key, *rest, **options))[1],
    )
    window.tabs.setCurrentWidget(window.candidates_page)
    _destinations(window, [(MAISON, "Maison")])
    window.on_candidate_double_clicked(0, 0)
    assert computed == [(MAISON, "Maison")]


# --- l'univers de Stratégie : cartes, pages, menus, pastille -----------------------------------------------------------


@pytest.fixture
def strategy_window(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Any:
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow
    from tests.test_strategy import NOW, _universe

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _universe(settings).close()
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(  # noqa: F811 - le moteur de cet univers, pas la fixture du cadre
        dataclasses.replace(settings, reference_system="Maison"),
        enable_journal=False,
        enable_eddn=False,
        clock=lambda: NOW,
    )
    main = MainWindow(engine, engine.settings)
    main.tabs.setCurrentWidget(main.strategy_page)
    main.strategy_page.refresh(force=True)
    yield main
    main.timer.stop()
    engine.unsubscribe(main.listener)
    main.close()
    engine.stop()
    app.processEvents()


def test_cards_and_pages_of_strategy_open_and_come_back(strategy_window: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from emerit.app.strategy_qt import CardWidget

    main, page = strategy_window, strategy_window.strategy_page
    sheet = main.consulted
    opened = _spy_open(main, monkeypatch)
    card = page.findChildren(CardWidget)[0]
    card.activate()
    assert opened == [(card.address, "powerplay")] and main.tabs.currentWidget() is sheet
    assert sheet.facet() == "powerplay" and _label(sheet.here_origin) == "← Stratégie"
    sheet.here_origin.click()
    assert main.tabs.currentWidget() is page and page.current_key() == "now" and page.current_table() is None
    # un sous-onglet en tableau : son retour le nomme, et retrouve sa ligne
    page.open_table("power")
    assert page.current_key() == "power" and page.table.rowCount() > 1
    page.table.selectRow(1)
    address = page.current_table().row_system(1)[0]
    page.on_table_clicked(1, 0)
    assert main.tabs.currentWidget() is sheet and _label(sheet.here_origin) == "← Stratégie › Puissance"
    sheet.here_origin.click()
    assert main.tabs.currentWidget() is page and page.table_kind == "power"
    assert page.current_table().chosen()[0] == address
    # Plan : son retour le nomme aussi
    page.show_subtab("plan")
    plan_cards = page.plan_board.findChildren(CardWidget)
    if plan_cards:
        plan_cards[0].activate()
        assert _label(sheet.here_origin) == "← Stratégie › Plan"
        sheet.here_origin.click()
        assert page.current_key() == "plan" and page.current_table() is None
    # la page « Tout voir » d'une section : son retour dit la section ; le sien ramène à Maintenant
    key = next(s["key"] for s in page.view["sections"] if s["cards"] and s["horizon"] != "moyen terme")
    page.open_table(f"section:{key}")
    section = page.current_table()
    assert section.kind == f"section:{key}" and page.current_key() == "now"
    assert section.back_button.text() == "← Maintenant" and section.table.rowCount() == len(
        next(s["cards"] for s in page.view["sections"] if s["key"] == key)
    )
    section.table.selectRow(0)
    section.on_clicked(0, 0)
    title = section.title.text()
    assert main.tabs.currentWidget() is sheet and _label(sheet.here_origin) == f"← Stratégie › {title}"
    sheet.here_origin.click()
    assert page.current_table() is section and section.table.currentRow() == 0
    section.back_button.click()
    assert page.current_key() == "now" and page.current_table() is None


def test_the_menu_of_a_system_is_the_same_in_every_list(strategy_window: Any) -> None:
    from emerit import i18n
    from emerit.app.strategy_qt import CardWidget

    main, page = strategy_window, strategy_window.strategy_page

    def texts(menu: Any) -> list[str]:
        assert menu is not None
        return [action.text() for action in menu.actions() if not action.isSeparator()][:4]

    card = page.findChildren(CardWidget)[0]
    expected = ["Ouvrir la fiche\tEntrée", "Copier le nom du système\tCtrl+C", "★ Cible d'escadron", "☆ Cible perso"]
    assert texts(card.menu()) == expected
    page.open_table("power")
    assert texts(page.table_menu(0)) == expected
    _destinations(main, [(card.address, str(card.card["name"]))])
    assert texts(main.candidate_menu(0)) == expected
    # les cartes du système, connues sans calcul, se partagent du même menu
    shares = [a.text() for a in main.candidate_menu(0).actions() if a.text().startswith("Partager sur Discord")]
    assert len(shares) == len(page.cards_of(card.address)) >= 1
    i18n.install("en")
    try:
        assert texts(card.menu()) == ["Open the sheet\tEnter", "Copy the system name\tCtrl+C"] + [
            action for action in texts(card.menu())[2:]
        ]
        assert not any("Ouvrir" in text or "Copier" in text for text in texts(page.table_menu(0)))
    finally:
        i18n.install("fr")


def test_the_strategy_badge_counts_the_systems_to_defend_this_cycle(
    strategy_window: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import timedelta

    from tests.test_strategy import NOW

    main, page = strategy_window, strategy_window.strategy_page
    defend = next(s for s in page.view["sections"] if s["key"] == "defend_now")
    button = main.nav.buttons["strategy"]
    if defend["cards"]:
        assert main.nav.badge("strategy") == len(defend["cards"])
        assert button.text() == f"Stratégie •{len(defend['cards'])}"
        assert "à défendre avant le tick (tableau de bord de" in button.toolTip()
    else:
        assert main.nav.badge("strategy") is None and button.text() == "Stratégie"
    # le tick passé, le compte du cycle fini s'efface
    monkeypatch.setattr(main.engine, "clock", lambda: NOW + timedelta(days=8))
    main.refresh_frame()
    assert main.nav.badge("strategy") is None and button.text() == "Stratégie"


# --- l'infobulle du RES d'une ligne relue en base ----------------------------------------------------------------------


def test_the_res_tooltip_of_a_stored_row_says_its_source_and_date(settings: Settings) -> None:
    from emerit.app import present, views
    from emerit.candidates import Candidate, store
    from emerit.rules import load_rules
    from emerit.storage import db, schema

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(settings.db_path)
    schema.initialize(conn)
    try:
        candidate = Candidate(
            system_address=1,
            system_name="Res",
            status="à vérifier",
            res_level="haz",
            res_source="drop",
            res_seen_at="2026-09-20T10:00:00Z",
        )
        store(conn, settings, [candidate], {"trigger": "test"})
        (row,) = views.candidates_page(conn, present.CandidateFilter(hide_excluded=False), limit=10)["rows"]
    finally:
        conn.close()
    assert row["res_source"] == "drop" and row["res_seen_at"] == "2026-09-20T10:00:00Z"
    tip = present.candidate_tooltips(row, load_rules())[present.COLUMN_INDEX["res"]]
    assert "source drop, 2026-09-20" in tip and "source ?" not in tip


def test_timeline_follows_a_live_jump_only_on_the_here_screen(window: Any) -> None:  # noqa: F811
    window.tabs.setCurrentWidget(window.here)
    window.here.show_facet("mining")
    started = window._navigation_visit
    assert started.screen == "guide" and started.address == CIBLE
    window.on_engine_event("live", {"system_address": MAISON})
    arrived = window._navigation_visit
    assert arrived is not started and arrived.address == MAISON and arrived.facet == "mining"
    window.on_engine_event("live", {"system_address": MAISON})
    assert window._navigation_visit is arrived
    window.open_system(MAISON, "Maison", facet="powerplay", allow_enrichment=False)
    consulted = window._navigation_visit
    assert consulted.screen == "consulted"
    window.on_engine_event("live", {"system_address": CIBLE})
    assert window._navigation_visit is consulted


def test_timeline_preserves_the_owner_of_late_and_coalesced_worker_reads(caplog):
    import logging
    import threading

    from emerit.app import navigation_trace
    from emerit.app.qt import ViewWorker

    caplog.set_level(logging.INFO, logger="emerit.navigation")
    first = navigation_trace.select(None, "consulted", "powerplay", 100)
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    replies = []

    def compute():
        entered.set()
        assert release.wait(5)
        return object()

    def delivered(name, reply):
        replies.append(navigation_trace.for_bridge(reply))
        if name == "queued":
            finished.set()

    worker = ViewWorker(delivered)
    try:
        first_read = navigation_trace.Read(first, "here_powerplay", compute)
        worker.request("running", first_read)
        assert entered.wait(5)
        obsolete = navigation_trace.Read(first, "guide", lambda: None)
        worker.request("queued", obsolete)
        second = navigation_trace.select(first, "consulted", "todo", 200)
        replacement = navigation_trace.Read(second, "guide", lambda: 73)
        worker.request("queued", replacement)
        release.set()
        assert finished.wait(5)
        assert [reply.read for reply in replies] == [first_read, replacement]
        assert replies[1].value == 73
        assert any(
            f"request={obsolete.number} " in r.getMessage() and "state=coalesced" in r.getMessage()
            for r in caplog.records
        )
        assert all(read.finished >= read.queued for read in (first_read, replacement))
    finally:
        release.set()
        worker.stop()


@pytest.mark.parametrize("facet", ["markets", "rules"])
def test_timeline_dates_visible_system_documents_and_warm_returns(window, facet, caplog):  # noqa: F811
    import logging

    from PySide6.QtWidgets import QApplication

    caplog.set_level(logging.INFO, logger="emerit.navigation")
    window.resize(944, 800)
    window.show()
    window.open_system(MAISON, "Maison", facet=facet, allow_enrichment=False)
    panel = window.consulted

    def observe():
        visit = window._navigation_visit
        assert visit.facet == facet and visit.address == MAISON
        if facet == "rules":
            surface = panel.facet_texts["rules"].viewport()
        else:
            market = panel.markets_panel
            assert market.data is not None
            surface = market.table.viewport() if market.table.isVisible() else market.head_holder
        panel._guide_scroll.ensureWidgetVisible(surface)
        QApplication.processEvents()
        surface.repaint()
        assert visit.available is not None and visit.painted == visit.available
        return visit

    first = observe()
    before = [r.getMessage() for r in caplog.records if f"visit={first.number} " in r.getMessage()]
    assert any("event=ready " in line and f"component={facet} " in line for line in before)
    assert any("event=paint " in line and f"component={facet} " in line for line in before)
    component = "markets" if facet == "markets" else "guide"
    request = next(
        line.split("request=")[1].split()[0]
        for line in before
        if "event=paint " in line and f"component={facet} " in line
    )
    assert request != "0"
    assert any(f"event=admit request={request} component={component} " in line for line in before)
    if facet == "markets":
        assert any("event=queue " in line and "component=markets " in line for line in before)
        assert any("event=admit " in line and "component=markets_around " in line for line in before)
    window.open_system(CIBLE, "Cible", facet="mining", allow_enrichment=False)
    window.open_system(MAISON, "Maison", facet=facet, allow_enrichment=False)
    back = observe()
    assert first is not back
    assert back.available[0] in {"cache", "dated_cache", "retained"}


def test_markets_timeline_ignores_a_late_result_from_the_previous_system(window, monkeypatch):  # noqa: F811
    from PySide6.QtWidgets import QApplication

    held = []
    request = window._request_view

    def hold_local(name, compute, apply):
        if name == "consulted:markets":
            held.append((compute, apply))
        else:
            request(name, compute, apply)

    monkeypatch.setattr(window, "_request_view", hold_local)
    window.show()
    window.open_system(MAISON, "Maison", facet="markets", allow_enrichment=False)
    previous = window._navigation_visit
    assert held and previous.available is None
    compute, apply = held[-1]
    payload = compute()
    window.open_system(CIBLE, "Cible", facet="markets", allow_enrichment=False)
    current = window._navigation_visit
    assert current is not previous
    apply(payload)
    QApplication.processEvents()
    assert previous.available is None and current.available is None
    compute, apply = held[-1]
    apply(compute())
    assert current.available is not None
