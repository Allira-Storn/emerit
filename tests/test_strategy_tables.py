# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Check sizing, sorting and links in Strategy tables."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from emerit import i18n, strategy, terms
from emerit.app import tables_view
from emerit.config import Settings
from emerit.msg import Msg, say
from emerit.storage import db, repo
from tests.test_cards_lang import _french_in, _names
from tests.test_strategy import (
    ALD,
    FAR,
    FRAGILE,
    HOME,
    NOW,
    RULES,
    _at,
    _history,
    _jurisdiction_universe,
    _prefs,
    _universe,
)
from tests.test_strategy_tabs import _close, _window

ENGLISH = i18n.lang("en", strict=True)


@pytest.fixture(autouse=True)
def _french_after() -> Any:
    yield
    i18n.install("fr")
    terms.install("fr")


def _pages(conn: Any, view: dict[str, Any], prefs: strategy.Prefs) -> dict[str, dict[str, Any]]:
    """Chaque page de l'écran : les quatre sous-onglets en tableau et la page de chaque section qui a des cartes."""
    pages = {kind: strategy.table(conn, RULES, prefs, kind, NOW, view=view) for kind in strategy.TABLE_KINDS}
    for section in view["sections"]:
        if section["cards"]:
            pages[f"section:{section['key']}"] = strategy.section_table(view, str(section["key"]))
    return pages


def _settle(window: Any) -> None:
    from PySide6.QtWidgets import QApplication

    for _ in range(3):
        QApplication.processEvents()
    window.flush_pending()
    QApplication.processEvents()


# --- l'aide de chaque en-tête -------------------------------------------------------------------------------------


@pytest.mark.parametrize("universe", ["plain", "jurisdiction"])
def test_every_column_of_every_page_has_its_header_help_in_both_languages(settings: Settings, universe: str) -> None:
    """Une aide pour chaque colonne de chaque page (`column_help` de chaque genre) : en français, et en anglais sans un
    mot de français ni une traduction manquante ; celle de « AL » nomme le départ des distances."""
    conn = _universe(settings) if universe == "plain" else _jurisdiction_universe(settings)
    if universe == "plain":
        _history(conn)
    prefs = _prefs(conn, target_systems=frozenset({FAR, HOME}))
    view = strategy.build(conn, RULES, prefs, NOW)
    pages = _pages(conn, view, prefs)
    names = _names(conn)
    conn.close()
    sorts = {strategy.SECTION_SORTS[key.split(":", 1)[1]] for key in pages if key.startswith("section:")}
    assert {"powerplay", "acquisition", "bgs"} <= sorts  # chaque sorte de section a sa page
    found: list[str] = []
    for kind, page in pages.items():
        helps = page["column_help"]
        assert sorted(helps) == list(range(len(page["columns"]))), kind  # une aide par colonne, aucune de plus
        for index, column in enumerate(page["columns"]):
            french, english = say(helps[index]), say(helps[index], ENGLISH)
            assert isinstance(helps[index], Msg) and french and english and french != english, (kind, say(column))
            found += _french_in([english, say(column, ENGLISH)], names)
        distance = say(helps[[say(c) for c in page["columns"]].index("AL")])
        assert distance.startswith("La distance en années-lumière depuis Maison"), kind
    assert found == []


def test_the_window_renders_each_header_help_in_its_own_language(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fini le `str()` de l'aide d'un en-tête : la fenêtre anglaise la dit en anglais, sur chaque page (sous-onglets et
    page « Tout voir »), la française en français."""
    i18n.install("en")
    terms.install("en")
    app, engine, window = _window(settings, monkeypatch)
    try:
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        page.refresh(force=True)
        key = next(str(s["key"]) for s in page.view["sections"] if s["cards"])
        page.open_table(f"section:{key}")
        for kind in strategy.TABLE_KINDS:
            page.show_subtab(kind)
        conn = db.connect_readonly(engine.settings.db_path)
        names = _names(conn)
        conn.close()
        found: list[str] = []
        for kind, table in page.tables.items():
            grid = table.table
            tips = [grid.horizontalHeaderItem(c).toolTip() for c in range(grid.columnCount())]
            assert grid.columnCount() > 0 and all(tips), kind
            found += _french_in(tips, names)
            assert tips == grid.helps, kind
        assert found == []
        assert page.tables["tick"].table.horizontalHeaderItem(3).toolTip().startswith("What would change on Thursday")
        # et la fenêtre française, en français : la page affichée (Cibles) se recalcule, une autre se rend à son retour
        i18n.install("fr")
        terms.install("fr")
        page.refresh(force=True)
        grid = page.tables["targets"].table
        assert grid.horizontalHeaderItem(8).toolTip() == (
            "L'influence de la faction suivie dans le système, d'après sa carte BGS au tableau de bord ; sans carte BGS,"
            " rien."
        )
        page.show_subtab("faction")
        grid = page.tables["faction"].table
        assert (
            grid.horizontalHeaderItem(1).toolTip()
            == "L'influence de la faction suivie dans le système, au dernier relevé."
        )
    finally:
        _close(app, engine, window)


# --- les colonnes : vides masquées, réaffichées, gardées ----------------------------------------------------------


def test_the_column_choices_follow_the_rules_of_the_common_table() -> None:
    rows = [["Maison", "-", "", "3"], ["Fragile", "?", "", "-"]]
    assert tables_view.empty_columns(rows, 4) == {1, 2}
    assert tables_view.empty_columns([], 4) == set()  # un tableau vide ne juge pas ses colonnes
    computing = [["Maison", "…", "?"], ["Fragile", "…", "?"]]
    assert tables_view.empty_columns(computing, 3) == {2}
    # un choix qui revient à ce que la colonne ferait d'elle-même s'oublie : la mémoire ne garde que les écarts
    choices = tables_view.choose({}, "En attente", True, empty=True)
    assert choices == {"En attente": True}
    assert tables_view.choose(choices, "En attente", False, empty=True) == {}
    assert tables_view.choose({}, "Rang", False, empty=False) == {"Rang": False}
    assert tables_view.visible(0, "Système", True, {"Système": False})  # la première colonne reste
    assert not tables_view.visible(2, "Rang", False, {"Rang": False})
    assert tables_view.visible(2, "En attente", True, {"En attente": True})
    assert tables_view.read_choices(tables_view.write_choices({"Rang": False})) == {"Rang": False}
    assert tables_view.read_choices("pas du json") == tables_view.read_choices('["Rang"]') == {}
    # la clé d'une colonne : le gabarit français de son en-tête, la même quelle que soit la fenêtre de mesure
    assert tables_view.column_key(Msg(strategy.WINDOW_UNDERMINING_WORDS, 6)) == "Déstabilisation {0} h"


@pytest.mark.parametrize("language,label", [("fr", "Écart (pt infl.)"), ("en", "Gap (inf. pts)")])
def test_faction_gap_label_keeps_the_saved_column_choice(settings: Settings, language: str, label: str) -> None:
    from copy import deepcopy

    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from emerit.app.strategy_tables import StrategyTable

    class Owner:
        def __init__(self) -> None:
            self.state = {"table_columns:faction": json.dumps({"Écart (pts)": False, "Rang": False})}

        def _ui_state(self, key: str) -> str | None:
            return self.state.get(key)

        def _persist(self, key: str, value: str) -> None:
            self.state[key] = value

    app = QApplication.instance() or QApplication([])
    conn = _universe(settings)
    _history(conn)
    pages = []
    try:
        i18n.install(language)
        lang = i18n.lang(language)
        data = strategy.table(conn, RULES, _prefs(conn), "faction", NOW)
        empty = strategy.table(conn, RULES, _prefs(conn, faction=None), "faction", NOW)
        assert say(data["columns"][3], lang) == label
        assert say(empty["columns"][3], lang) == label and not empty["rows"]
        assert str(data["columns"][3]) == "Écart (pt infl.)"
        assert "Écart (pt infl.)" in json.dumps(data, default=str, ensure_ascii=False)
        assert tables_view.column_key(data["columns"][3]) == "Écart (pts)"
        owner = Owner()

        def open_page():
            page = StrategyTable(owner, "faction", say=lambda value: say(value, lang), cards_of=lambda _: [])
            pages.append(page)
            page.apply(data)
            return page

        page = open_page()
        table = page.table
        assert table.keys[3] == "Écart (pts)" and table.labels[3] == label
        assert table.isColumnHidden(3) and table.isColumnHidden(2)
        menu = table.columns_menu()
        assert menu.actions()[3].text() == label
        menu.actions()[3].trigger()
        assert not table.isColumnHidden(3)
        assert json.loads(owner.state["table_columns:faction"]) == {"Rang": False}
        table.sortItems(3, Qt.SortOrder.AscendingOrder)
        numbers = [
            table.item(row, 3).key for row in range(table.rowCount()) if isinstance(table.item(row, 3).key, int | float)
        ]
        assert len(numbers) >= 2 and numbers == sorted(numbers)
        table.set_column_shown(3, False)
        assert json.loads(owner.state["table_columns:faction"]) == {"Écart (pts)": False, "Rang": False}
        reopened = open_page()
        assert reopened.table.isColumnHidden(3) and reopened.table.labels[3] == label
        reopened.table.reset_columns()
        assert json.loads(owner.state["table_columns:faction"]) == {}

        blank = deepcopy(data)
        for row in blank["rows"]:
            row["cells"][3] = ("-", None)
        owner.state["table_columns:faction"] = json.dumps({"Écart (pts)": True})
        shown_empty = StrategyTable(owner, "faction", say=lambda value: say(value, lang), cards_of=lambda _: [])
        pages.append(shown_empty)
        shown_empty.apply(blank)
        assert 3 in shown_empty.table.empty and not shown_empty.table.isColumnHidden(3)
        shown_empty.table.reset_columns()
        assert shown_empty.table.isColumnHidden(3)
    finally:
        for page in pages:
            page.close()
            page.deleteLater()
        app.processEvents()
        conn.close()


@pytest.mark.parametrize("language,unit", [("fr", "PC"), ("en", "CP")])
def test_power_units_keep_saved_column_choices_and_numeric_sort(settings: Settings, language: str, unit: str) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from emerit.app import units
    from emerit.app.strategy_tables import StrategyTable

    class Owner:
        def __init__(self) -> None:
            self.state = {"table_columns:power": json.dumps({"Marge (pts)": False, "Au tick (pts)": False})}

        def _ui_state(self, key: str) -> str | None:
            return self.state.get(key)

        def _persist(self, key: str, value: str) -> None:
            self.state[key] = value

    app = QApplication.instance() or QApplication([])
    conn = _universe(settings)
    _history(conn)
    page = None
    try:
        lang = units.control_units(i18n.lang(language))
        data = strategy.table(conn, RULES, _prefs(conn), "power", NOW)
        owner = Owner()
        page = StrategyTable(owner, "power", say=lambda value: say(value, lang), cards_of=lambda _: [])
        page.apply(data)
        table = page.table
        for key in ("Marge (pts)", "Au tick (pts)"):
            index = table.keys.index(key)
            assert unit in table.labels[index] and table.isColumnHidden(index)
            table.set_column_shown(index, True)
            table.sortItems(index, Qt.SortOrder.AscendingOrder)
            numbers = [table.item(row, index).key for row in range(table.rowCount())]
            assert numbers == sorted(numbers)
        assert json.loads(owner.state["table_columns:power"]) == {}
    finally:
        if page is not None:
            page.close()
            page.deleteLater()
        app.processEvents()
        conn.close()


def test_an_empty_column_hides_shows_again_and_is_remembered_for_its_page(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La page Faction de l'univers d'essai n'a aucun état en attente : sa colonne se masque d'elle-même ; « Colonnes ▾ »
    la dit vide et la réaffiche ; le choix est gardé pour cette page seule (`ui:table_columns:faction`), d'un lancement à
    l'autre ; « Colonnes par défaut » l'oublie. Une colonne qui a des données se masque aussi, et le système jamais."""
    from PySide6.QtCore import Qt

    app, engine, window = _window(settings, monkeypatch)
    try:
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        window.resize(1520, 793)
        window.show()
        page.refresh(force=True)
        page.show_subtab("faction")
        table = page.tables["faction"]
        grid = table.table
        pending = grid.keys.index("En attente")
        rank = grid.keys.index("Rang")
        assert grid.rowCount() > 0 and grid.isColumnHidden(pending) and pending in grid.empty
        menu = table.tools.open_columns()
        actions = [action for action in menu.actions() if not action.isSeparator()]
        labels = [action.text() for action in actions]
        assert labels[pending] == "En attente (vide)" and not actions[pending].isChecked()
        assert not actions[0].isEnabled() and actions[0].isChecked()  # le système reste
        # le même menu au clic droit sur un en-tête
        assert grid.horizontalHeader().contextMenuPolicy() == Qt.ContextMenuPolicy.CustomContextMenu
        assert labels[-1] == "Colonnes par défaut" and not actions[-1].isEnabled()
        actions[pending].trigger()  # réaffichée
        menu.hide()
        assert not grid.isColumnHidden(pending)
        assert json.loads(engine.ui_state("table_columns:faction")) == {"En attente": True}
        grid.set_column_shown(rank, False)  # une colonne qui a des données, masquée à la main
        assert grid.isColumnHidden(rank)
        assert json.loads(engine.ui_state("table_columns:faction")) == {"En attente": True, "Rang": False}
        assert engine.ui_state("table_columns:power") is None  # une page, sa mémoire
        # la largeur d'une colonne masquée ne compte pas dans l'ajustement
        assert grid._natural[rank] == 0
        # un nouveau calcul de la page, puis un autre écran : les choix tiennent
        page.refresh(force=True)
        assert not grid.isColumnHidden(pending) and grid.isColumnHidden(rank)
        again = type(page)(window)
        again._apply_table("faction", engine.strategy_table("faction"))
        assert not again.tables["faction"].table.isColumnHidden(pending)
        assert again.tables["faction"].table.isColumnHidden(rank)
        again.deleteLater()
        # « Colonnes par défaut » : la colonne vide se masque de nouveau, la mémoire s'efface
        menu = table.tools.open_columns()
        reset = [action for action in menu.actions() if not action.isSeparator()][-1]
        assert reset.isEnabled()
        reset.trigger()
        menu.hide()
        assert grid.isColumnHidden(pending) and not grid.isColumnHidden(rank)
        assert json.loads(engine.ui_state("table_columns:faction")) == {}
        assert grid._natural[rank] > 0 and grid._natural[pending] == 0
        window.hide()
    finally:
        _close(app, engine, window)


# --- « Filtrer » ----------------------------------------------------------------------------------------------------


def test_the_filter_keeps_the_names_folding_accents_and_case(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """« Filtrer » ne garde que les lignes dont le nom contient le texte saisi, sans égard aux accents ni à la casse
    (`setRowHidden`) ; le compte des lignes gardées se dit ; le filtre tient au recalcul de la page et au tri ; Entrée
    dans le champ choisit la première ligne gardée, Entrée l'ouvre ; Échap efface. Une ligne masquée ne s'ouvre pas."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    assert tables_view.matches("Núi Hǎi", tables_view.fold("NUI hai")) and tables_view.matches("Fragile", "")
    assert not tables_view.matches("Maison", tables_view.fold("Fragile"))
    assert tables_view.bare_name("★ Lointain") == "Lointain" == tables_view.bare_name("☆ Lointain")
    app, engine, window = _window(settings, monkeypatch)
    opened: list[tuple[int, str | None]] = []
    monkeypatch.setattr(window, "open_system", lambda address, name, *, facet=None: opened.append((address, facet)))
    try:
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        window.resize(1520, 793)
        window.show()
        page.refresh(force=True)
        page.show_subtab("power")
        table = page.tables["power"]
        grid, tools = table.table, table.tools

        def kept() -> list[str]:
            return [grid.item(row, 0).text() for row in range(grid.rowCount()) if not grid.isRowHidden(row)]

        everything = kept()
        assert "Sous-Plancher" in everything and len(everything) >= 3
        tools.filter_edit.setText("sOUs-pLANCHÉR")
        assert kept() == ["Sous-Plancher"]
        assert tools.count_label.text() == f"1 sur {grid.rowCount()}" and not tools.count_label.isHidden()
        page.refresh(force=True)  # la page recalculée garde le filtre
        assert kept() == ["Sous-Plancher"]
        grid.sortItems(0, Qt.SortOrder.DescendingOrder)  # le tri aussi
        assert kept() == ["Sous-Plancher"]
        QTest.keyClick(tools.filter_edit, Qt.Key.Key_Return)  # la première ligne gardée choisie
        assert grid.currentRow() >= 0 and grid.item(grid.currentRow(), 0).text() == "Sous-Plancher"
        grid.list_keys[0].activated.emit()  # Entrée dans le tableau : sa fiche
        assert opened == [(grid.row_system(grid.currentRow())[0], "powerplay")]
        tools.filter_edit.setText("aucun système de ce nom")
        assert kept() == [] and grid.currentRow() == -1  # la ligne choisie, masquée, ne s'ouvre plus
        grid.list_keys[0].activated.emit()
        assert len(opened) == 1
        tools.clear_shortcut.activated.emit()  # Échap dans le champ
        assert tools.filter_edit.text() == "" and sorted(kept()) == sorted(everything) and tools.count_label.isHidden()
        tools.filter_edit.setText("FRAG")
        tools.down_shortcut.activated.emit()  # la flèche vers le bas : la première ligne gardée
        assert grid.item(grid.currentRow(), 0).text() == "Fragile"
        window.hide()
    finally:
        _close(app, engine, window)


# --- le « Changement » en couleur ---------------------------------------------------------------------------------


def test_the_change_takes_its_colour_from_the_codes_of_each_row() -> None:
    """Tes pertes et tes baisses en danger, tes montées en réussite, les chutes adverses en réussite, les montées
    adverses en avertissement ; une acquisition en réussite pour ta puissance, en avertissement pour une autre. Lu des
    codes (`change_key`, `order`), jamais du texte."""
    codes = [
        ({"change_key": "lost", "order": 0}, "danger"),
        ({"change_key": "down", "order": 0, "to_state": "Exploited"}, "danger"),
        ({"change_key": "up", "order": 1, "to_state": "Stronghold"}, "success"),
        ({"change_key": "lost", "order": 2}, "success"),
        ({"change_key": "down", "order": 2, "to_state": "Exploited"}, "success"),
        ({"change_key": "up", "order": 3, "to_state": "Fortified"}, "warn"),
        ({"change_key": "acquired", "order": 4, "leader": ALD}, "success"),
        ({"change_key": "acquired", "order": 5, "leader": "Aisling Duval"}, "warn"),
        ({"change": "descend en Exploité", "order": 9}, None),  # une ligne d'avant les codes : pas de couleur
    ]
    for row, tone in codes:
        assert tables_view.change_tone(row) == tone, row
    page = {
        "rows": [
            {**row, "address": index, "cells": [["S", "s"], ["P", "p"], ["E", "e"], [strategy.change_msg(row), 0]]}
            for index, (row, _tone) in enumerate(codes)
        ]
    }
    colored = tables_view.with_change_tones(page)
    assert [(row["cells"][3] + [None] * 4)[3] for row in colored["rows"]] == [tone for _row, tone in codes]
    assert all(len(row["cells"][3]) == 2 for row in page["rows"])  # la page d'origine n'est pas touchée


def test_the_tick_page_paints_each_change_and_the_engine_does_not_change(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dans la fenêtre : « descend en Exploité » (Sous-Plancher, à toi) et « redevient inoccupé » (Fragile, à toi) en
    couleur de danger, « acquis par Arissa Lavigny-Duval » (Course) en couleur de réussite ; la page du moteur, que le
    rapport Powerplay lit, reste sans couleur."""
    from emerit.app import theme

    app, engine, window = _window(settings, monkeypatch)
    try:
        engine_page = engine.strategy_table("tick")
        assert engine_page["rows"] and all(len(cell) == 2 for row in engine_page["rows"] for cell in row["cells"])
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        page.refresh(force=True)
        page.show_subtab("tick")
        grid = page.tables["tick"].table
        colors = {
            grid.item(row, 0).text(): grid.item(row, 3).foreground().color().name() for row in range(grid.rowCount())
        }
        assert colors == {
            "Sous-Plancher": theme.color("danger"),
            "Fragile": theme.color("danger"),
            "Course": theme.color("ok"),
        }
        # les autres colonnes gardent la couleur du texte
        assert grid.item(0, 0).foreground().style() == grid.item(0, 1).foreground().style()
    finally:
        _close(app, engine, window)


# --- la page Cibles --------------------------------------------------------------------------------------------------


def test_the_targets_page_has_its_columns_priority_colour_and_your_part(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Système, Sorte (★ ou ☆), Priorité (← « Gravité », en couleur, triée dans l'ordre des gravités), État et
    puissance, Faction, Constat, Reste à faire, Toi (la période du bilan, la source de la tuile Bilan), Influence de la
    faction (sa carte BGS), Tick BGS, AL, Âge PP, Ciblé le (à ton heure) ; « tous » quand aucun adversaire n'est coché."""
    from emerit.app import present, theme

    (tmp_path / "pages" / "journal").mkdir(parents=True)
    pages = replace(settings, journal_dir=tmp_path / "pages" / "journal", data_dir=tmp_path / "pages" / "data")
    conn = _universe(pages)
    _history(conn)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_strategy_target(conn, "squad", str(FRAGILE), "Fragile", _at(5), system_address=FRAGILE)
    repo.set_strategy_target(conn, "perso", str(HOME), "Maison", _at(50), system_address=HOME)
    conn.execute("COMMIT")
    prefs = _prefs(conn)
    view = strategy.build(conn, RULES, prefs, NOW)
    data = strategy.table(conn, RULES, prefs, "targets", NOW, view=view)
    conn.close()
    assert [say(column) for column in data["columns"]] == [
        "Système",
        "Sorte",
        "Priorité",
        "État et puissance",
        "Faction",
        "Constat",
        "Reste à faire",
        "Toi",
        "Influence",
        "Tick BGS",
        "AL",
        "Âge PP",
        "Ciblé le",
    ]
    rows = {row["name"]: row for row in data["rows"]}
    assert [row["name"] for row in data["rows"]] == ["Fragile", "Maison"]  # ★ d'abord
    fragile, maison = ([say(cell[0]) for cell in rows[name]["cells"]] for name in ("Fragile", "Maison"))
    assert fragile[:4] == ["Fragile", "★ d'escadron", "Critique", f"Exploité · {ALD}"]
    assert maison[:3] == ["Maison", "☆ perso", "Élevée"]
    # la priorité dans la couleur de sa carte, triée dans l'ordre des gravités
    assert rows["Fragile"]["cells"][2][1:] == [0, None, "danger"] and rows["Maison"]["cells"][2][3] == "warn"
    # le reste à faire de la carte la plus grave qui le chiffre ; l'influence et le tick de la carte BGS
    assert fragile[6] == "1 800 pts ≈ 4 680 mérites" and rows["Fragile"]["cells"][6][1] == pytest.approx(1800.0)
    assert maison[8] == "40,0 %, contrôleur" and fragile[8] == "33,0 %, 2e"
    assert fragile[10] == "10" and fragile[11] == "1 h"
    added = datetime.fromisoformat(_at(5).replace("Z", "+00:00")).astimezone()
    assert fragile[12] == f"{added:%d/%m/%Y}" and say(rows["Fragile"]["cells"][12][0], ENGLISH).endswith(
        str(added.year)
    )
    assert "adversaires suivis : tous." in say(data["subtitle"])
    assert data["you_column"] == 7 and fragile[7] == "…"  # la fenêtre la remplit
    # dans la fenêtre : « Toi » du bilan de la tuile Bilan, la phrase entière en infobulle
    app, engine, window = _window(settings, monkeypatch)
    try:
        merits, cp = {"undermining": 0, "reinforcement": 1200}, {"reinforcement": 300.0}
        activity = {
            "period_label": "depuis le tick",
            "groups": [
                {"key": "squad", "systems": [{"address": FRAGILE, "merits": merits, "cp": cp, "total_merits": 1200}]}
            ],
        }
        # le bilan de la tuile Bilan, celui de l'essai à chaque calcul (un rafraîchissement que l'écran fait de lui-même
        # ne le remplace pas) ; sa tuile n'est pas ce que ce test lit
        monkeypatch.setattr(
            engine,
            "recap_for_ui",
            lambda period, **_kw: {
                "period": period,
                "identity": {"generation": engine.recap_generation()},
                "activity": activity,
            },
        )
        monkeypatch.setattr(present, "activity_card", lambda _data, _danger=None: ("Bilan", "1 200", []))
        engine.target_system("Fragile", "squad", FRAGILE)
        engine.target_system("Maison", "perso", HOME)
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        page.refresh(force=True)
        page.show_subtab("targets")
        _settle(window)
        grid = page.tables["targets"].table
        names = [grid.item(row, 0).text() for row in range(grid.rowCount())]
        you = grid.keys.index("Toi")
        cell = grid.item(names.index("Fragile"), you)
        assert cell.text() == present.merits_text(merits, cp, control_units=True) and not grid.isColumnHidden(you)
        assert cell.toolTip() == f"toi, depuis le tick : {present.merits_text(merits, cp, control_units=True)}"
        assert grid.item(names.index("Maison"), you).text() == "-"
        assert grid.item(names.index("Fragile"), 2).foreground().color().name() == theme.color("danger")
        # trié sur la priorité : dans l'ordre des gravités, pas des lettres
        grid.sortItems(2)
        assert [grid.item(row, 2).text() for row in range(grid.rowCount())] == ["Critique", "Élevée"]
        # en anglais, « Toi » écrit ses nombres comme les cellules qui l'entourent, ses termes ceux du client choisi
        i18n.install("en")
        terms.install("en")
        page.tables["targets"].apply(page._with_your_part(page._targets_page))
        row = next(r for r in range(grid.rowCount()) if grid.item(r, 0).text() == "Fragile")
        english = [grid.item(row, c).text() for c in range(grid.columnCount())] + [grid.item(row, you).toolTip()]
        assert grid.item(row, you).text() == "Reinforcement 1,200 (≈ 300 CP)"
        conn = db.connect_readonly(engine.settings.db_path)
        names = _names(conn)
        conn.close()
        assert _french_in(english, names) == [], english
    finally:
        _close(app, engine, window)


def test_the_targets_buttons_follow_the_selection_and_write_what_the_banner_shows(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """« + Cible… » ouvre le dialogue ; « Retirer » et « Passer en ★ / ☆ » grisés sans ligne choisie, actifs avec
    elle ; « Passer en ★ » et « Passer en ☆ » écrivent la sorte en base, « Retirer » retire la cible, et le bandeau de
    contexte, qui te sait dans ce système, suit (★, ☆, rien)."""
    from PySide6.QtWidgets import QApplication

    app, engine, window = _window(settings, monkeypatch)
    try:
        page = window.strategy_page
        engine.target_system("Fragile", "perso", FRAGILE)
        engine.live.feed_events(
            [
                {
                    "timestamp": "2026-09-29T11:59:00Z",
                    "event": "Location",
                    "StarSystem": "Fragile",
                    "SystemAddress": FRAGILE,
                }
            ]
        )
        window.refresh_context()
        window.tabs.setCurrentWidget(page)
        page.refresh(force=True)
        page.show_subtab("targets")
        _settle(window)
        bar = window.context_bar
        assert bar.system_marks.text() == "☆"
        table = page.tables["targets"]
        assert not table.remove_button.isEnabled() and not table.switch_button.isEnabled()
        assert table.switch_button.text() == "Passer en ★ / ☆" and table.add_button.isEnabled()

        def base() -> dict[int, str]:
            conn = db.connect_readonly(engine.settings.db_path)
            try:
                return repo.target_systems(conn)
            finally:
                conn.close()

        def choose(name: str) -> None:
            grid = table.table
            row = next(r for r in range(grid.rowCount()) if grid.item(r, 0).text() == name)
            grid.selectRow(row)
            QApplication.processEvents()

        choose("Fragile")
        assert table.remove_button.isEnabled() and table.switch_button.text() == "Passer en ★"
        table.switch_button.click()  # « Passer en ★ »
        _settle(window)
        assert base() == {FRAGILE: "squad"} and bar.system_marks.text() == "★"
        choose("Fragile")
        assert table.switch_button.text() == "Passer en ☆"
        table.switch_button.click()  # et retour en ☆
        _settle(window)
        assert base() == {FRAGILE: "perso"} and bar.system_marks.text() == "☆"
        choose("Fragile")
        table.remove_button.click()
        _settle(window)
        assert base() == {} and bar.system_marks.isHidden()
        assert table.table.rowCount() == 0 and not table.remove_button.isEnabled()
        table.add_button.click()  # « + Cible… » : le dialogue de la barre
        assert page.target_dialog is not None and page.target_dialog.isVisible()
        page.target_dialog.reject()
    finally:
        _close(app, engine, window)


# --- un tri par page ------------------------------------------------------------------------------------------------


def test_each_page_keeps_its_own_sort_through_a_new_calculation(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Chaque page son tableau, donc son tri : celui de Puissance ne passe ni à Faction ni à une page de section, et
    chacun tient quand sa page se recalcule (le tableau de bord, la page)."""
    from PySide6.QtCore import Qt

    app, engine, window = _window(settings, monkeypatch)
    try:
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        page.refresh(force=True)
        page.show_subtab("power")
        power = page.tables["power"].table
        power.sortItems(2, Qt.SortOrder.DescendingOrder)
        page.show_subtab("faction")
        faction = page.tables["faction"].table
        faction.sortItems(1, Qt.SortOrder.AscendingOrder)
        key = next(str(s["key"]) for s in page.view["sections"] if len(s["cards"]) > 1)
        page.open_table(f"section:{key}")
        section = page.current_table().table
        assert section.horizontalHeader().sortIndicatorSection() == -1  # l'ordre des cartes au départ
        section.sortItems(0, Qt.SortOrder.DescendingOrder)
        names = [section.item(row, 0).text() for row in range(section.rowCount())]
        assert names == sorted(names, key=lambda name: tables_view.bare_name(name).casefold(), reverse=True)
        page.refresh(force=True)  # le tableau de bord refait la page de section affichée
        assert section.horizontalHeader().sortIndicatorSection() == 0
        assert [section.item(row, 0).text() for row in range(section.rowCount())] == names
        page.show_subtab("power")
        page.refresh(force=True)
        header = power.horizontalHeader()
        assert (header.sortIndicatorSection(), header.sortIndicatorOrder()) == (2, Qt.SortOrder.DescendingOrder)
        margins = [power.item(row, 2).key for row in range(power.rowCount())]
        assert margins == sorted(margins, reverse=True)
        header = faction.horizontalHeader()
        assert (header.sortIndicatorSection(), header.sortIndicatorOrder()) == (1, Qt.SortOrder.AscendingOrder)
    finally:
        _close(app, engine, window)


def test_the_spare_width_goes_to_the_cut_texts_then_to_the_last_text_column() -> None:
    share = tables_view.share_room
    # rien de coupé : tout le reste à la dernière colonne de texte (la 3, pas la 4, de chiffres ; ni la 2, masquée)
    assert share([100, 50, 0, 80, 40], [100, 50, 0, 80, 40], 500, numeric={4}) == [100, 50, 0, 310, 40]
    # deux textes coupés à leur plafond : la place leur revient au prorata de ce qui leur manque (300 et 100)
    assert share([380, 380, 60], [680, 480, 60], 900, numeric={2}) == [380 + 60, 380 + 20, 60]
    # assez de place pour tout montrer : chaque texte entier, puis le reste à la dernière colonne de texte
    assert share([380, 380, 60], [680, 480, 60], 1500, numeric={2}) == [680, 480 + 280, 60]
    # une colonne réglée à la main garde ta largeur, même coupée ; la dernière colonne de texte est alors la précédente
    assert share([100, 200], [300, 400], 600, fixed={1}) == [400, 200]
    assert share([300, 200], [300, 200], 400) == [300, 200]  # trop large : le tableau défile
    assert sum(share([7, 5, 3], [20, 9, 3], 30, numeric={2})) == 30  # l'arrondi : chaque pixel placé


def test_a_number_sorts_before_a_dash_in_both_directions_of_text() -> None:
    """Une colonne de chiffres où manque une valeur (« - ») : le chiffre d'abord, le tiret comme une cellule sans valeur
    (un nombre comparé à un texte se comparait sur leurs textes)."""
    pytest.importorskip("PySide6")
    from emerit.app.tables_qt import SortItem

    number, dash, other = SortItem("12", 12.0), SortItem("-", "-"), SortItem("3", 3.0)
    assert number < dash and not dash < number and other < number
    assert SortItem("a", "a") < SortItem("b", "b")


def test_a_date_with_its_year_in_both_languages() -> None:
    from emerit.msg import Date

    moment = datetime(2026, 9, 24, 12, 0, tzinfo=UTC)
    local = moment.astimezone()
    assert say(Date(moment)) == f"{local:%d/%m/%Y}"
    assert say(Date(moment), ENGLISH) == f"{local.day} {i18n.MONTHS[local.month - 1]} {local.year}"
    assert say(Date(None)) == "?"
