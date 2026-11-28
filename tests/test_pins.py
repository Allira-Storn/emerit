# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Les fiches épinglées : « Épingler » sur toute
fiche, Ici restant Ici ; les pastilles de la barre des écrans (un clic : la fiche dans sa dernière facette, le retour
ramène d'où tu viens ; surlignée quand elle est affichée, un point « tu y es », ✕ au survol, clic droit, glisser pour
réordonner) ; la dernière fiche consultée, une seule, en italique ; huit épinglées au plus, « +n ▾ » à 944 px ; gardées
au relancement (méta `ui:pinned_systems`), la dernière consultée non."""

from __future__ import annotations

import json
from typing import Any

import pytest

from emerit.app import navigation, pins
from emerit.app.pins import Pin, Pins
from tests.test_contribution import CIBLE, MAISON
from tests.test_frame import NUI, _go_to, _shown, engine, window  # noqa: F401 - les fixtures de la fenêtre du cadre

pytest.importorskip("PySide6")


# --- le modèle, sans Qt ---------------------------------------------------------------------------------------------


def test_the_model_keeps_order_facet_and_limit() -> None:
    model = Pins()
    assert model.pin(1, "Un", "mining") and model.pin(2, "Deux", None) and not model.pin(1, "Un", "todo")
    assert [(p.address, p.facet) for p in model.pinned] == [(1, "mining"), (2, "todo")]  # une facette inconnue : todo
    for address in range(3, 9):
        assert model.pin(address, f"S{address}", "todo")
    assert model.full and not model.pin(9, "Neuf", "todo") and len(model.pinned) == pins.PIN_LIMIT == 8
    # lâchée à une place comptée dans la barre d'avant le déplacement ; « Monter », « Descendre » ; rien aux bouts
    assert model.move(1, 3) and [p.address for p in model.pinned][:4] == [2, 3, 1, 4]
    assert not model.move(1, 2) and not model.move(1, 3)  # juste avant ou juste après elle-même : rien ne bouge
    assert model.shift(1, -1) and [p.address for p in model.pinned][:3] == [2, 1, 3]
    assert not model.shift(2, -1) and not model.shift(8, 1)
    # la méta : adresse, nom, facette, ordre ; relue dans le même ordre
    text = pins.encode(model.pinned)
    assert json.loads(text)[0] == {"address": 2, "facet": "todo", "name": "Deux", "order": 0}
    assert pins.decode(text) == model.pinned
    # une méta abîmée ne casse rien : illisible, sans adresse, en double, facette inconnue, au-delà de huit
    assert pins.decode("{pas du json") == [] and pins.decode('{"address": 1}') == [] and pins.decode(None) == []
    rows = [
        {"address": 7, "name": "Sept", "facet": "inconnue", "order": 1},
        {"name": "sans adresse"},
        {"address": "5", "name": "", "order": 0},
        {"address": 7, "name": "Sept bis", "order": 2},
        *({"address": 100 + n, "name": f"N{n}", "order": 3 + n} for n in range(10)),
    ]
    decoded = pins.decode(json.dumps(rows))
    assert decoded[:2] == [Pin(5, "5", "todo"), Pin(7, "Sept", "todo")] and len(decoded) == pins.PIN_LIMIT


def test_the_last_consulted_sheet_is_one_and_follows_pins() -> None:
    model = Pins([Pin(1, "Un", "mining")])
    # un système épinglé consulté : sa facette suit, il ne devient pas la dernière fiche consultée
    assert model.consulted(1, "Un", "powerplay") and model.pinned[0].facet == "powerplay" and model.last is None
    assert not model.consulted(2, "Deux", "todo") and model.last == Pin(2, "Deux", "todo")
    model.consulted(3, None, "measures")  # la suivante la remplace ; un nom inconnu attend la fiche
    assert model.last == Pin(3, "3", "measures") and model.entry(2) is None
    assert model.name_known(3, "Trois") and model.last == Pin(3, "Trois", "measures")
    assert not model.name_known(3, "Autre nom")  # un nom connu reste
    assert model.set_facet(3, "ground") and model.last.facet == "ground"
    assert not model.set_facet(3, "todo", last=False) and model.last.facet == "ground"  # Ici ne la touche pas
    # épinglée, elle quitte la place de la dernière fiche consultée ; désépinglée pendant qu'elle est affichée, elle
    # la retrouve ; désépinglée ailleurs, elle s'en va
    assert model.pin(3, "Trois", "ground") and model.last is None
    assert model.unpin(3, shown=3) == Pin(3, "Trois", "ground") and model.last == Pin(3, "Trois", "ground")
    assert model.unpin(1, shown=3) == Pin(1, "Un", "powerplay") and model.last.address == 3 and model.pinned == []


# --- la fenêtre, hors écran --------------------------------------------------------------------------------------------


def _stored(window: Any) -> list[dict[str, Any]]:  # noqa: F811
    return json.loads(window.engine.ui_state(pins.PINNED_KEY) or "[]")


def _here(window: Any) -> None:  # noqa: F811
    window.show_here_followed()
    window.here.refresh_guide()


def _menu_action(menu: Any, text: str) -> Any:
    """Find one named command without relying on its menu position."""
    found = [action for action in menu.actions() if action.text() == text]
    assert len(found) == 1, (text, [action.text() for action in menu.actions()])
    return found[0]


def _common_prefix(host: Any, address: int, name: str, facet: str) -> list[str]:
    """The pin menu must retain every command of the existing common menu."""
    from emerit.app import system_menu

    menu = system_menu.system_menu(
        host, address, name, facet=facet, cards=host.strategy_page.cards_of(address), parent=host.nav.pins
    )
    return [action.text() for action in menu.actions()]


def test_pin_and_unpin_from_here_and_from_the_consulted_sheet(window: Any) -> None:  # noqa: F811
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    _shown(window)
    _here(window)  # tu es à Cible LYR
    button, strip = window.here.here_pin, window.nav.pins
    assert strip.isHidden() and button.isEnabled() and button.text() == "Épingler" and not button.isChecked()
    assert button.toolTip() == (
        "Garde la fiche de Cible LYR dans la barre des écrans : un clic y ramène, d'où que tu sois\n"
        "Ici continue de suivre ta position : la fiche épinglée s'ouvre à part"
    )
    button.click()
    # Ici reste Ici ; la pastille de Cible LYR, avec le point « tu y es »
    assert window.tabs.currentWidget() is window.here and window.here.follow_current
    assert button.isChecked() and button.text() == "Épinglée" and button.toolTip().startswith("La fiche de Cible LYR")
    chip = strip.chip(CIBLE)
    assert not strip.isHidden() and chip is not None and not chip.last and chip.here and not chip.current
    assert chip.toolTip().startswith("Cible LYR · tu y es\nFiche épinglée : un clic l'ouvre dans sa dernière facette")
    assert window.statusBar().currentMessage() == "Fiche de Cible LYR épinglée dans la barre des écrans"
    assert _stored(window) == [{"address": CIBLE, "name": "Cible LYR", "facet": "todo", "order": 0}]
    # la fiche consultée de Maison : « Fiche : Maison », en italique, surlignée ; son « Épingler » la fait passer dans
    # les épinglées, sans quitter la fiche
    window.open_searched_system("Maison")
    sheet = window.consulted
    last = strip.chip(MAISON, last=True)
    assert last is not None and last.label == "Fiche : Maison" and last.font().italic() and last.current
    assert sheet.here_pin.isEnabled() and sheet.here_pin.text() == "Épingler" and not chip.current
    sheet.here_pin.click()
    assert window.tabs.currentWidget() is sheet and strip.chip(MAISON, last=True) is None
    pinned = strip.chip(MAISON, last=False)
    assert pinned is not None and pinned.current and [c.address for c in strip.chips] == [CIBLE, MAISON]
    assert sheet.here_pin.text() == "Épinglée" and [row["address"] for row in _stored(window)] == [CIBLE, MAISON]
    # désépinglée pendant qu'elle est affichée : elle redevient la dernière fiche consultée
    sheet.here_pin.click()
    assert sheet.here_pin.text() == "Épingler" and strip.chip(MAISON, last=True).current
    assert window.statusBar().currentMessage() == "Fiche de Maison désépinglée"
    assert [row["address"] for row in _stored(window)] == [CIBLE]
    # ✕ au survol : la pastille de Cible LYR s'en va, et l'« Épingler » d'Ici le dit
    QApplication.processEvents()
    chip = strip.chip(CIBLE)
    zone = QPoint(chip.width() - 4 - 8, chip.height() // 2)
    QTest.mouseClick(chip, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, zone)
    assert strip.chip(CIBLE) is None and _stored(window) == [] and window.tabs.currentWidget() is sheet
    assert window.here.here_pin.text() == "Épingler" and not window.here.here_pin.isChecked()


def test_here_never_pins_the_previous_system_after_a_guide_failure(window: Any) -> None:  # noqa: F811
    _shown(window)
    _here(window)
    sheet = window.here
    old_address = sheet.guide_address
    assert old_address is not None
    before = tuple(window.pins.model.pinned)
    sheet._show_loading(MAISON, "Maison")
    sheet._end_loading()
    sheet._physical_guide_failed = True
    window.pins.refresh()
    assert sheet.pin_target() is None and not sheet.here_pin.isEnabled()
    sheet.toggle_pin()
    sheet.show_facet("mining")
    assert tuple(window.pins.model.pinned) == before


def test_a_chip_opens_its_system_in_its_last_facet_and_the_back_returns(window: Any) -> None:  # noqa: F811
    _shown(window)
    strip, sheet = window.nav.pins, window.consulted
    window.tabs.setCurrentWidget(window.candidates_page)
    window.open_system(MAISON, "Maison", facet="mining")
    sheet.here_pin.click()
    sheet.show_facet("measures")  # la facette choisie suit la fiche épinglée
    assert _stored(window)[0]["facet"] == "measures"
    # d'un autre écran (un saut : l'historique s'oublie), la pastille rouvre Maison dans « Mes mesures »
    window.nav.buttons["squad"].click()
    assert window.tabs.currentWidget() is window.squad_page and window.history == []
    assert window.nav.buttons["squad"].isChecked() and not strip.chip(MAISON).current
    strip.chip(MAISON).click()
    assert window.tabs.currentWidget() is sheet and sheet.followed == (MAISON, "Maison")
    assert sheet.facet() == "measures" and strip.chip(MAISON).current
    assert window.nav.group.checkedButton() is None  # un seul surligné : la pastille
    assert [location.screen for location in window.history] == ["squad"] and sheet.here_origin.text() == "← Bilan"
    # la pastille de la fiche affichée : rien ne s'empile
    strip.chip(MAISON).click()
    assert len(window.history) == 1
    # le retour ramène au Bilan, qui reprend son bouton
    window.go_back()
    assert window.tabs.currentWidget() is window.squad_page and window.nav.buttons["squad"].isChecked()
    assert not strip.chip(MAISON).current
    # une fiche ouverte d'une autre : son retour nomme la fiche, la pastille surlignée suit la fiche affichée
    window.open_system(NUI, "Núi Hǎi")
    strip.chip(MAISON).click()
    assert sheet.here_origin.text() == "← Núi Hǎi" and strip.chip(MAISON).current
    assert not strip.chip(NUI, last=True).current
    window.go_back()
    assert sheet.followed == (NUI, "Núi Hǎi") and strip.chip(NUI, last=True).current


def test_the_last_consulted_chip_is_replaced_and_does_not_survive_a_restart(window: Any, engine: Any) -> None:  # noqa: F811
    from emerit.app.qt import MainWindow

    _shown(window)
    strip = window.nav.pins
    window.open_searched_system("Maison")
    window.open_system(NUI, "Núi Hǎi", facet="powerplay")
    assert [(c.address, c.last) for c in strip.chips] == [(NUI, True)]  # une seule : la suivante remplace
    assert strip.chip(NUI).label == "Fiche : Núi Hǎi" and strip.chip(NUI).toolTip().startswith(
        "Núi Hǎi\nLa dernière fiche consultée : un clic y revient, dans sa dernière facette, « Powerplay et BGS »"
    )
    # quitter la fiche pour un autre écran ne la perd plus
    window.nav.buttons["candidates"].click()
    assert strip.chip(NUI) is not None and not strip.chip(NUI).current
    strip.chip(NUI).click()
    assert window.tabs.currentWidget() is window.consulted and window.consulted.facet() == "powerplay"
    # son menu : l'épingler la fait passer dans les épinglées
    texts = [action.text() for action in window.pins.menu_for(NUI).actions()]
    assert texts == [*_common_prefix(window, NUI, "Núi Hǎi", "powerplay"), "", "Épingler"]
    _menu_action(window.pins.menu_for(NUI), "Épingler").trigger()
    assert [(c.address, c.last) for c in strip.chips] == [(NUI, False)]
    window.pins.unpin(NUI)  # affichée : elle redevient la dernière fiche consultée
    assert [(c.address, c.last) for c in strip.chips] == [(NUI, True)]
    # au relancement : rien d'épinglé, et la dernière fiche consultée n'est pas revenue
    window.close()
    again = MainWindow(engine, engine.settings)
    try:
        assert again.nav.pins.chips == [] and again.nav.pins.isHidden() and again.pins.model.last is None
    finally:
        again.timer.stop()
        engine.unsubscribe(again.listener)
        again.close()


def test_pins_come_back_in_their_order_and_facet_in_a_new_window(window: Any, engine: Any) -> None:  # noqa: F811
    from emerit.app.qt import MainWindow

    window.pins.pin(MAISON, "Maison", "mining")
    window.pins.pin(4242, "Inconnu Lointain", "ground")  # un système dont la base ne sait rien garde son nom
    window.pins.pin(CIBLE, "Cible LYR", "powerplay")
    window.pins.move(CIBLE, 0)
    assert [c.address for c in window.nav.pins.chips] == [CIBLE, MAISON, 4242]
    window.close()
    again = MainWindow(engine, engine.settings)
    try:
        again.refresh_context()
        strip = again.nav.pins
        assert [(c.address, c.name) for c in strip.chips] == [
            (CIBLE, "Cible LYR"),
            (MAISON, "Maison"),
            (4242, "Inconnu Lointain"),
        ]
        assert [p.facet for p in again.pins.model.pinned] == ["powerplay", "mining", "ground"]
        assert strip.chip(CIBLE).here  # tu es à Cible LYR : son point revient avec le bandeau
        strip.chip(4242).click()
        assert again.consulted.followed == (4242, "Inconnu Lointain") and again.consulted.facet() == "ground"
    finally:
        again.timer.stop()
        engine.unsubscribe(again.listener)
        again.close()


def test_eight_pins_at_most_and_the_order_by_menu_and_by_drag(window: Any) -> None:  # noqa: F811
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    _shown(window, 1920, 1009)
    controller, strip = window.pins, window.nav.pins
    for number in range(1, 9):
        assert controller.pin(9000 + number, f"S{number}", "todo")
    # une neuvième : refusée, la barre d'état dit pourquoi ; le bouton de la fiche aussi
    assert not controller.pin(9009, "Neuvième", "todo")
    assert window.statusBar().currentMessage() == (
        "8 fiches épinglées au plus : désépingles-en une pour garder celle de Neuvième"
    )
    window.open_system(MAISON, "Maison")
    button = window.consulted.here_pin
    assert button.toolTip().startswith("8 fiches épinglées au plus") and not button.isEnabled()
    button.click()
    assert not button.isChecked() and button.text() == "Épingler" and len(controller.model.pinned) == 8
    assert _menu_action(controller.menu_for(MAISON), "Épingler — déjà 8 fiches épinglées").isEnabled() is False
    # Horizontal commands remain disabled at their respective ends.
    menu = controller.menu_for(9001)
    assert [a.text() for a in menu.actions()] == [
        *_common_prefix(window, 9001, "S1", "todo"),
        "",
        "Désépingler",
        "",
        "Vers la gauche",
        "Vers la droite",
    ]
    assert not _menu_action(menu, "Vers la gauche").isEnabled() and _menu_action(menu, "Vers la droite").isEnabled()
    assert not _menu_action(controller.menu_for(9008), "Vers la droite").isEnabled()
    _menu_action(controller.menu_for(9003), "Vers la gauche").trigger()
    assert [p.address - 9000 for p in controller.model.pinned][:3] == [1, 3, 2]
    assert [row["address"] - 9000 for row in _stored(window)][:3] == [1, 3, 2]
    # tirer la première pastille au-delà de la troisième : elle s'y pose, sans ouvrir sa fiche
    QApplication.processEvents()
    first, third = strip.chip(9001), strip.chip(9002)
    assert not first.isHidden() and not third.isHidden()
    start = QPoint(first.width() // 2, first.height() // 2)
    QTest.mousePress(first, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start)
    target = third.mapToGlobal(QPoint(third.width() - 3, third.height() // 2))
    for point in (first.mapToGlobal(start + QPoint(12, 0)), target):
        local = QPointF(first.mapFromGlobal(point))
        move = QMouseEvent(
            QEvent.Type.MouseMove,
            local,
            QPointF(point),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(first, move)
    assert strip._marker is not None  # le repère de la place visée
    QTest.mouseRelease(first, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, first.mapFromGlobal(target))
    assert [p.address - 9000 for p in controller.model.pinned][:3] == [3, 2, 1]
    assert window.consulted.followed == (MAISON, "Maison") and strip._marker is None  # rien ne s'est ouvert


def test_the_chip_menu_copies_and_opens_a_target_in_strategy(window: Any) -> None:  # noqa: F811
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QContextMenuEvent
    from PySide6.QtWidgets import QApplication, QMenu

    _shown(window)
    window.engine.target_system("Cible LYR", "squad", CIBLE)
    window.tabs.setCurrentWidget(window.strategy_page)
    window.strategy_page.refresh(force=True)
    window.pins.pin(CIBLE, "Cible LYR", "todo")
    window.pins.pin(MAISON, "Maison", "todo")
    assert "Ouvrir dans Stratégie" not in [a.text() for a in window.pins.menu_for(MAISON).actions()]
    menu = window.pins.menu_for(CIBLE)
    texts = [a.text() for a in menu.actions()]
    assert texts == [
        *_common_prefix(window, CIBLE, "Cible LYR", "todo"),
        "",
        "Désépingler",
        "Ouvrir dans Stratégie",
        "",
        "Vers la gauche",
        "Vers la droite",
    ]
    _menu_action(menu, "Copier le nom du système\tCtrl+C").trigger()
    assert QApplication.clipboard().text() == "Cible LYR"
    window.open_system(CIBLE, "Cible LYR")
    _menu_action(menu, "Ouvrir dans Stratégie").trigger()  # un saut : Stratégie › Cibles, sur sa ligne
    page = window.strategy_page
    assert window.tabs.currentWidget() is page and page.current_key() == "targets" and window.history == []
    assert window.nav.buttons["strategy"].isChecked()
    # le clic droit sur la pastille : ce menu, ouvert sans boucle imbriquée ; « Désépingler » y efface la pastille qui
    # l'a demandé, et le menu s'oublie une fois fermé
    QApplication.processEvents()
    chip = window.nav.pins.chip(CIBLE)
    centre = QPoint(chip.width() // 2, chip.height() // 2)
    QApplication.sendEvent(chip, QContextMenuEvent(QContextMenuEvent.Reason.Mouse, centre, chip.mapToGlobal(centre)))
    opened = [m for m in window.nav.pins.findChildren(QMenu) if m.isVisible()]
    assert len(opened) == 1 and _menu_action(opened[0], "Désépingler").isEnabled()
    _menu_action(opened[0], "Désépingler").trigger()
    opened[0].hide()
    QApplication.processEvents()
    assert window.nav.pins.chip(CIBLE) is None and [p.address for p in window.pins.model.pinned] == [MAISON]
    assert not [m for m in window.nav.pins.findChildren(QMenu) if m.isVisible()]


def test_the_position_dot_follows_you(window: Any) -> None:  # noqa: F811
    window.pins.pin(MAISON, "Maison", "todo")
    chip = window.nav.pins.chip(MAISON)
    assert not chip.here and chip.toolTip().startswith("Maison\n")
    _go_to(window, MAISON, "Maison")
    assert chip.here and chip.toolTip().startswith("Maison · tu y es\n")
    _go_to(window, CIBLE, "Cible LYR")
    assert not chip.here


# À 944 px, la police de l'application (Segoe UI 9, mesurée hors écran avec les fontes de Windows) laisse aux
# pastilles 413 px en français, 397 en anglais : huit épinglées et la dernière consultée y font trois pastilles et
# « +6 ▾ », sur une ligne. La police des essais n'a aucune fonte (12 px par caractère) : ses boutons d'écran passent
# déjà 944 px. La place de la bande se compte donc à partir de ses boutons, la même qu'à 944 px.
STRIP_ROOM_944 = {"fr": 413, "en": 397}


def _check_the_bar(language: str) -> None:
    """La barre des écrans seule, dans une langue : à la place de 944 px, au plus serré, un pixel de moins, au large."""
    from PySide6.QtWidgets import QApplication, QTabWidget, QVBoxLayout, QWidget

    from emerit import i18n
    from emerit.app import nav_qt, present
    from emerit.app.pins_qt import ChipEntry

    app = QApplication.instance() or QApplication([])
    i18n.install(language)
    keys = [key for key, _title, _tip in present.SCREENS]
    long_names = [f"Col 999 Sector QQ-Q a0-{number} Prolongé Jusqu'au Bout" for number in range(8)]
    short_names = ["Cedar Reach", "Aster 42", "HR 1919", "Lumen Vale", "Iris Vale", "Kamadhenu", "Sol", "Maia"]

    def entries(names: list[str]) -> list[ChipEntry]:
        made = [ChipEntry(9000 + n, name, name, "", here=n == 1) for n, name in enumerate(names)]
        return [*made, ChipEntry(9100, "HR 1919", i18n.tr("Fiche : {0}").format("HR 1919"), "", last=True)]

    holder = QWidget()
    column = QVBoxLayout(holder)
    column.setContentsMargins(0, 0, 0, 0)
    tabs = QTabWidget()
    for key in keys:
        tabs.addTab(QWidget(), present.screen(key)[0])
    bar = nav_qt.NavBar(tabs, keys)
    column.addWidget(bar)
    column.addWidget(tabs, 1)
    strip = bar.pins
    # la rangée : ses marges (6 + 6), neuf éléments et huit écarts de 2 px (le ressort compte), les boutons
    buttons = 12 + 16 + sum(button.sizeHint().width() for button in bar.buttons.values())

    def show(width: int, names: list[str]) -> list[Any]:
        strip.set_chips(entries(names))
        holder.resize(width, 400)
        holder.show()
        app.processEvents()
        return strip.visible_chips()

    def lines() -> int:
        return len({button.y() for button in bar.buttons.values()} | {strip.y()})

    # la place de 944 px : les noms se raccourcissent (entiers en infobulle), ce qui ne tient pas passe dans « +n ▾ »,
    # et la barre reste sur une ligne
    shown = show(buttons + STRIP_ROOM_944[language], long_names)
    assert lines() == 1 and strip.width() == STRIP_ROOM_944[language], language
    assert strip.geometry().right() < bar.buttons["rules"].x()
    assert bar.buttons["settings"].geometry().right() <= bar.width()
    assert shown and strip.hidden and not strip.more.isHidden(), language
    assert strip.more.text() == f"+{len(strip.hidden)} ▾" and len(shown) + len(strip.hidden) == 9
    assert all(chip.is_elided() and chip.toolTip().startswith(chip.name) for chip in shown)
    assert strip.hidden[-1].last  # la dernière fiche consultée passe la première dans « +n ▾ »
    assert all(chip.name in strip.more.toolTip() for chip in strip.hidden)
    assert all(chip.geometry().right() < strip.more.x() for chip in shown)
    assert strip.more.geometry().right() <= strip.width()
    strip._fill_more()
    assert [a.text() for a in strip.more_menu.actions()] == [c.label for c in strip.hidden]
    # la fiche affichée dans « +n ▾ » : le bouton est souligné, elle y est cochée
    strip.set_current(strip.hidden[0].address)
    assert "border-bottom: 2px solid" in strip.more.styleSheet()
    strip._fill_more()
    assert strip.more_menu.actions()[0].isChecked()
    strip.set_current(None)
    assert "border-bottom" not in strip.more.styleSheet()
    # au plus serré, tout dans « +9 ▾ », toujours sur une ligne ; un pixel de moins : la rangée passe à la ligne (le
    # dernier outil dessous), la barre garde son repli
    least = strip.minimumSizeHint().width()
    assert show(buttons + least, long_names) == [] and strip.more.text() == "+9 ▾" and lines() == 1
    show(buttons + least - 1, long_names)
    assert lines() == 2 and bar.buttons["settings"].y() > bar.buttons["guide"].y()
    # la place qu'il faut (1 536 et 1 920 px avec la police de l'application) : tout, en entier
    shown = show(buttons + strip.sizeHint().width() + 40, short_names)
    assert len(shown) == 9 and not strip.hidden and strip.more.isHidden() and lines() == 1, language
    assert not any(chip.is_elided() for chip in shown), language
    assert shown[-1].last and shown[-1].label == i18n.tr("Fiche : {0}").format("HR 1919")
    assert all(chip.geometry().right() < strip.width() for chip in shown)
    holder.close()
    # vide, la bande ne prend aucune place
    strip.set_chips([])
    assert strip.isHidden() and strip.sizeHint().width() == 0


def test_at_944_px_names_shorten_and_the_rest_goes_into_more() -> None:
    from emerit import i18n
    from emerit.app.pins_qt import pin_mark

    try:
        for language in ("fr", "en"):
            _check_the_bar(language)
    finally:
        i18n.install("fr")
    # l'épingle dessinée : creuse ou pleine, à la couleur demandée
    hollow, full = pin_mark(14, "#3b78c2").toImage(), pin_mark(14, "#3b78c2", filled=True).toImage()
    inked = [sum(image.pixelColor(x, y).alpha() > 0 for x in range(14) for y in range(14)) for image in (hollow, full)]
    assert 0 < inked[0] < inked[1]


def test_the_history_location_of_a_chip_opening_is_the_screen_you_left(window: Any) -> None:  # noqa: F811
    _shown(window)
    window.pins.pin(MAISON, "Maison", "mining")
    window.tabs.setCurrentWidget(window.candidates_page)
    window.nav.pins.chip(MAISON).click()
    assert window.history == [navigation.Location("candidates", scroll=0)]
    assert window.consulted.facet() == "mining" and window.consulted.here_origin.text() == "← Destinations"
