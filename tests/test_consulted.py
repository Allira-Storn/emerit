# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""La fiche unique, étape 3 : Ici suit toujours ta
position, la fiche consultée montre le système qu'on ouvre, les deux sont la même classe aux mêmes commandes ; la
facette ouverte dépend de l'origine ; la bande dit où tu es et, à ton arrivée, que tu y es, sans changer d'écran ;
« Épingler » sur les deux fiches (D221) ; l'écran Stratégie n'a plus de fiche."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from emerit.app import nav_qt
from emerit.app.system_sheet import SystemSheet
from emerit.config import Settings
from tests.test_here_screen import window  # noqa: F401


def _consult(window: Any, address: int, name: str, facet: str = "todo") -> None:  # noqa: F811
    window.tabs.setCurrentWidget(window.candidates_page)
    window.open_system(address, name, facet=facet)


def test_here_and_the_consulted_sheet_are_one_class(window: Any) -> None:  # noqa: F811
    assert type(window.here) is SystemSheet and type(window.consulted) is SystemSheet
    for attr in ("here_name", "here_copy", "here_status", "here_target", "here_share", "facet_bar"):
        assert hasattr(window.here, attr) and hasattr(window.consulted, attr), attr
    # la case « Suivre », « Fiche Stratégie » et « Garder cette fiche » ont disparu ; « Épingler » est sur les deux
    # fiches (D221)
    assert not hasattr(window.here, "follow_box") and not hasattr(window.here, "here_strategy")
    assert not hasattr(window.here, "here_keep") and not hasattr(window.consulted, "here_keep")
    assert not window.here.here_pin.isHidden() and not window.consulted.here_pin.isHidden()
    assert window.here.here_pin.text() == window.consulted.here_pin.text() == "Épingler"
    # la fiche consultée est une page de la pile hors de la barre de navigation
    assert window.tabs.indexOf(window.consulted) >= len(window.screen_keys)


def test_the_facet_follows_the_origin(window: Any) -> None:  # noqa: F811
    _consult(window, 1700, "Twin", "mining")
    assert window.tabs.currentWidget() is window.consulted and window.consulted.facet() == "mining"
    assert window.here.facet() == "todo"  # Ici garde la sienne
    window.go_back()
    assert window.tabs.currentWidget() is window.candidates_page
    _consult(window, 1700, "Twin", "measures")
    assert window.consulted.facet() == "measures"
    # la facette choisie dans la fiche consultée vaut pour elle, sans toucher à celle d'Ici
    window.consulted.show_facet("powerplay")
    assert window.engine.ui_state("here_facet") in (None, "", "todo")


def test_the_band_says_where_you_are_and_the_sheet_stays_on_arrival(window: Any) -> None:  # noqa: F811
    _consult(window, 1700, "Twin")
    sheet = window.consulted
    assert sheet.guide_address == 1700 and not sheet.here_consulted.isHidden()
    assert sheet.here_consulted.text().startswith("Tu consultes Twin")
    # tu arrives dans le système consulté : rien ne change d'écran, la bande le dit
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    event = {"timestamp": stamp, "event": "Location", "StarSystem": "Twin", "SystemAddress": 1700, "Docked": False}
    window.engine.live.feed_events([event])
    window._context = {**(window._context or {}), "system": {"name": "Twin", "address": 1700}}
    sheet._show_consulted()
    sheet.refresh_guide()
    assert window.tabs.currentWidget() is sheet and sheet.here_consulted.text() == "Tu es dans ce système"
    # « Revenir à ma position » : Ici
    sheet.here_back.click()
    assert window.tabs.currentWidget() is window.here


def test_pinning_here_stays_on_here_and_its_chip_opens_the_consulted_sheet(window: Any) -> None:  # noqa: F811
    """« Épingler » sur Ici (D221, à la place de « Garder cette fiche ») : la fiche du système où tu es rejoint la
    barre des écrans sans quitter Ici ; sa pastille ouvre la fiche consultée dans la facette où tu l'as épinglée."""
    window.tabs.setCurrentWidget(window.here)
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    event = {"timestamp": stamp, "event": "Location", "StarSystem": "Twin", "SystemAddress": 1700, "Docked": False}
    window.engine.live.feed_events([event])
    window.here.refresh_guide()
    assert window.here.guide_address == 1700 and window.here.here_pin.isEnabled()
    window.here.show_facet("mining")
    window.here.here_pin.click()
    assert window.tabs.currentWidget() is window.here and window.here.follow_current  # Ici reste Ici
    assert window.here.here_pin.isChecked() and window.here.here_pin.text() == "Épinglée"
    chip = window.nav.pins.chip(1700)
    assert chip is not None and not chip.last and chip.name == "Twin"
    chip.click()
    assert window.tabs.currentWidget() is window.consulted
    assert window.consulted.guide_address == 1700 and window.consulted.facet() == "mining"
    # son retour ramène à Ici, et Ici suit toujours ta position
    window.go_back()
    assert window.tabs.currentWidget() is window.here and window.here.follow_current


def test_the_strategy_screen_has_no_sheet_left(window: Any) -> None:  # noqa: F811
    page = window.strategy_page
    # Maintenant, Plan et les quatre pages en tableau des sous-onglets ; une page « Tout voir » s'ajoute à son ouverture
    assert page.stack.count() == 6
    for gone in ("detail_page", "open_detail", "apply_detail", "panel"):
        assert not hasattr(page, gone), gone
    # une carte ouvre la fiche consultée, facette « Powerplay et BGS », et son retour nomme Stratégie
    window.tabs.setCurrentWidget(page)
    window.open_system(1700, "Twin", facet="powerplay")
    assert window.tabs.currentWidget() is window.consulted and window.consulted.facet() == "powerplay"
    assert window.consulted.here_origin.text() == "← Stratégie"
    window.go_back()
    assert window.tabs.currentWidget() is page


# La police des essais n'a aucune fonte (12 px par caractère) : la barre des six facettes y fait 948 px en français et
# 1 092 en anglais, 528 et 620 px avec Segoe UI 9 et les fontes de Windows (mesuré hors écran le 06/10/2026, D234,
# `_atelier/tabs_probe.py`), soit 0,56 et 0,57 fois. La barre tient sur une ligne à 944 px si sa largeur dans la police
# des essais, ramenée par ce rapport (arrondi au-dessus), tient dans la zone des facettes.
TEST_FONT_RATIO = 0.6


def test_the_facet_bar_holds_on_one_line(window: Any, settings: Settings) -> None:  # noqa: F811
    from PySide6.QtWidgets import QApplication

    from emerit import i18n
    from emerit.app import present

    _consult(window, 1700, "Twin")
    window.show()
    try:
        for language in ("fr", "en"):
            i18n.install(language)
            bar = window.consulted.facet_bar
            for index, key in enumerate(present.SHEET_FACETS):
                bar.setTabText(index, i18n.tr(present.FACET_LABELS[key]))
            window.resize(944, 1009)
            QApplication.processEvents()
            width = bar.sizeHint().width() * TEST_FONT_RATIO
            assert width <= window.consulted.facet_stack.width() + 2, (language, bar.sizeHint().width())
    finally:
        i18n.install("fr")
        window.hide()
    assert nav_qt.BACK_TEXT_WIDTH > 0
