# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Check the columns, order and tooltips of a generated destination table."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from emerit import i18n, terms
from emerit.app import destinations_view, present
from emerit.config import Settings
from emerit.i18n import tr
from emerit.rules import load_rules
from tests.test_candidates import NOW
from tests.test_cards_lang import _french_in
from tests.test_destinations import _close, _store_destinations, _window

RULES = load_rules()


@pytest.fixture
def _frozen_engine_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    from emerit.app import engine
    from emerit.storage import repo

    class Frozen(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)

    monkeypatch.setattr(engine, "datetime", Frozen)
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.astimezone(UTC).isoformat())


@pytest.fixture(autouse=True)
def _french_after() -> Any:
    yield
    i18n.install("fr")
    terms.install("fr")


def _names(window: Any) -> list[str]:
    return [row["system_name"] for row in window.visible_rows]


def _shown(window: Any) -> set[str]:
    table = window.candidates_table
    return {key for column, key in enumerate(present.COLUMN_KEYS) if not table.isColumnHidden(column)}


def _row(window: Any, name: str) -> int:
    return next(index for index, row in enumerate(window.visible_rows) if row["system_name"] == name)


# --- les colonnes -------------------------------------------------------------------------------------------------


def test_the_columns_have_five_groups_four_presets_and_a_memory() -> None:
    """Cinq groupes qui rangent chacune des 30 colonnes une fois ; le défaut d'une base neuve (12 colonnes), les
    préréglages ; la mémoire relue et écrite (une clé inconnue ignorée, une colonne nouvelle à son défaut, le système
    toujours là) ; une base qui a déjà une mémoire des Destinations garde ses 30 colonnes, et le dira."""
    keys = [key for _group, columns in destinations_view.COLUMN_GROUPS for key in columns]
    assert sorted(keys) == sorted(present.COLUMN_KEYS) and len(keys) == len(set(keys)) == 31
    assert len(destinations_view.DEFAULT_COLUMNS) == 13
    assert destinations_view.DEFAULT_COLUMNS == {
        *("score", "doing", "system", "copy", "ship", "distance", "status"),
        *("power", "state", "res", "commodity", "station", "pad"),
    }
    presets = {key: keys for key, _label, keys in destinations_view.PRESETS}
    assert presets["all"] == destinations_view.ALL_COLUMNS and len(presets["essential"]) == 7
    assert (
        presets["mining"] >= {"per_ton", "site", "commodity", "station", "price"} and "power" not in presets["mining"]
    )
    assert destinations_view.preset_of(presets["powerplay"]) == "powerplay"
    assert destinations_view.preset_of(destinations_view.DEFAULT_COLUMNS) is None
    # la mémoire : chaque colonne → montrée ; relue, une clé inconnue ne compte pas, une colonne absente prend son défaut
    stored = destinations_view.write_columns({"system", "rank", "notes"})
    assert json.loads(stored)["rank"] is True and json.loads(stored)["score"] is False
    assert destinations_view.read_columns(stored) == {"system", "rank", "notes"}
    read = destinations_view.read_columns(json.dumps({"score": False, "rank": True, "colonne_inconnue": True}))
    assert read == (destinations_view.DEFAULT_COLUMNS - {"score"}) | {"rank"}
    assert destinations_view.read_columns(json.dumps({"system": False})) >= {"system"}  # le système reste
    for unreadable in (None, "", "pas du json", '["score"]'):
        assert destinations_view.read_columns(unreadable) is None
    # sans mémoire de colonnes : une base existante (un tri, un filtre, des largeurs…) garde tout, une neuve le défaut
    assert destinations_view.first_columns({}) == (destinations_view.DEFAULT_COLUMNS, False)
    for key in destinations_view.EXISTING_KEYS:
        assert destinations_view.first_columns({key: "x"}) == (destinations_view.ALL_COLUMNS, True), key
    # le masquage du minage s'ajoute au choix
    hunting = destinations_view.shown_columns(destinations_view.ALL_COLUMNS, mining=False)
    assert not hunting & present.MINING_COLUMNS and {"res", "penalties", "power"} <= hunting
    best_rate = destinations_view.find_view("best_rate", [])
    assert (
        best_rate is not None and destinations_view.columns_words(best_rate.columns) == "Essentiel, Effet, Pénal., Taux"
    )


@pytest.mark.usefixtures("_frozen_engine_clock")
def test_the_selector_hides_shows_fills_and_remembers_the_columns(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Une base neuve : les 12 colonnes du défaut, gardées avec le premier filtre ; seules les colonnes montrées se
    remplissent (une colonne masquée n'a pas de cellule), afficher une colonne remplit la page affichée ; « Colonnes ▾ »
    masque, montre, prend un préréglage ou le défaut, le système toujours coché ; le même sélecteur au clic droit d'un
    en-tête, avec « Largeurs de colonnes automatiques » (le menu d'actions de l'en-tête reste) ; sans minage, les
    colonnes du minage se masquent et leurs cases se grisent, ton choix gardé ; un lancement suivant relit tout."""
    from PySide6.QtCore import Qt

    rows = _store_destinations(settings)
    app, engine, window = _window(settings, monkeypatch, rows=rows)
    try:
        assert engine.ui_state(destinations_view.COLUMNS_KEY) is None  # rien d'écrit avant la première table
        window.refresh_candidates()
        assert _names(window) == ["Alpha", "Beta", "Gamma", "Zeta"]
        assert _shown(window) == destinations_view.DEFAULT_COLUMNS
        assert engine.flush_writes(10)
        assert engine.ui_state(destinations_view.COLUMNS_KEY) is None
        table = window.candidates_table
        penalties = present.COLUMN_INDEX["penalties"]
        assert table.isColumnHidden(penalties) and table.item(0, penalties) is None  # masquée : rien de rempli
        assert table.item(0, present.COLUMN_INDEX["system"]).text() == "Alpha"
        assert table.item(0, present.COPY_COLUMN).text() == "⧉" and table.cellWidget(0, present.COPY_COLUMN) is None
        # « Colonnes ▾ » : une case montre la colonne et la remplit de la page affichée
        window.open_columns_menu()
        picker = window.columns_menu.picker
        assert window.columns_menu.isVisible() and picker.boxes["system"].isChecked()
        assert not picker.boxes["system"].isEnabled() and not picker.default_button.isEnabled()
        assert "Ce qu'il reste à confirmer" in picker.boxes["notes"].toolTip()  # l'aide de son en-tête
        picker.boxes["penalties"].setChecked(True)
        assert not table.isColumnHidden(penalties) and table.item(0, penalties).text() == "H/S"
        assert "SSP" in (table.item(0, penalties).toolTip() or "")
        assert json.loads(engine.ui_state(destinations_view.COLUMNS_KEY))["penalties"] is True
        assert picker.default_button.isEnabled()
        picker.boxes["station"].setChecked(False)
        assert table.isColumnHidden(present.COLUMN_INDEX["station"])
        # les préréglages
        picker.preset_buttons["all"].click()
        assert _shown(window) == destinations_view.ALL_COLUMNS and picker.preset_buttons["all"].isChecked()
        assert table.item(0, present.COLUMN_INDEX["notes"]) is not None
        picker.preset_buttons["essential"].click()
        assert _shown(window) == destinations_view.columns_of("essential")
        assert all(picker.boxes[key].isChecked() == (key in _shown(window)) for key in present.COLUMN_KEYS)
        picker.default_button.click()
        assert _shown(window) == destinations_view.DEFAULT_COLUMNS
        window.columns_menu.hide()
        # le même sélecteur au clic droit d'un en-tête, à côté des largeurs automatiques
        header = table.horizontalHeader()
        assert header.contextMenuPolicy() == Qt.ContextMenuPolicy.ActionsContextMenu
        assert [action.text() for action in header.actions()] == ["Colonnes", "Largeurs de colonnes automatiques"]
        assert header.actions()[0].menu() is window.columns_menu
        # sans minage : ses colonnes se masquent, ses cases se grisent, ton choix reste
        picker.preset_buttons["mining"].click()
        engine.activities = frozenset({"bounty_hunting"})
        window._sync_activity_widgets()
        assert not _shown(window) & present.MINING_COLUMNS and "res" in _shown(window)
        window._load_columns_picker()
        assert picker.boxes["price"].isChecked() and not picker.boxes["price"].isEnabled()
        assert not picker.note.isHidden() and "minage" in picker.note.text()
        engine.activities = frozenset({"bounty_hunting", "sell_mined_resources"})
        window._sync_activity_widgets()
        assert _shown(window) == destinations_view.columns_of("essential", "mining", "sale")
        assert table.item(0, present.COLUMN_INDEX["price"]).text() == "300"
        # Save an unknown key while the first window still owns its writer.
        engine.set_ui_state(
            destinations_view.COLUMNS_KEY,
            json.dumps({**json.loads(engine.ui_state(destinations_view.COLUMNS_KEY)), "colonne_inconnue": True}),
        )
    finally:
        _close(app, engine, window)
    app, engine, window = _window(settings, monkeypatch, rows=rows)
    try:
        assert window.candidate_columns == destinations_view.columns_of("essential", "mining", "sale")
        window.refresh_candidates()
        assert _shown(window) == destinations_view.columns_of("essential", "mining", "sale")
    finally:
        _close(app, engine, window)


@pytest.mark.usefixtures("_frozen_engine_clock")
def test_an_existing_base_keeps_its_thirty_columns_and_says_so_once(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Une base qui a déjà une mémoire des Destinations (ici un tri) et pas encore de mémoire de colonnes : rien ne change
    au premier lancement, les 30 colonnes restent ; la barre d'état le dit au premier affichage de l'écran, une fois ;
    le lancement suivant ne le redit pas."""
    rows = _store_destinations(settings)
    app, engine, window = _window(settings, monkeypatch, rows=rows)
    try:
        engine.set_ui_state("candidates_sort", "score:desc")
    finally:
        _close(app, engine, window)
    app, engine, window = _window(settings, monkeypatch, rows=rows)
    try:
        window.refresh_candidates()
        assert _shown(window) == destinations_view.ALL_COLUMNS
        assert window.candidates_table.item(0, present.COLUMN_INDEX["notes"]) is not None
        assert engine.ui_state(destinations_view.COLUMNS_KEY) is None  # pas encore dit : rien de gardé
        window.tabs.setCurrentWidget(window.candidates_page)
        assert window.statusBar().currentMessage() == tr(destinations_view.COLUMNS_NEWS)
        assert destinations_view.read_columns(engine.ui_state(destinations_view.COLUMNS_KEY)) == (
            destinations_view.ALL_COLUMNS
        )
        window.statusBar().clearMessage()
        window.tabs.setCurrentWidget(window.guide_page)
        window.tabs.setCurrentWidget(window.candidates_page)
        assert window.statusBar().currentMessage() == ""  # une fois
    finally:
        _close(app, engine, window)
    app, engine, window = _window(settings, monkeypatch, rows=rows)
    try:
        window.tabs.setCurrentWidget(window.candidates_page)
        assert window.candidate_columns == destinations_view.ALL_COLUMNS
        assert window.statusBar().currentMessage() != tr(destinations_view.COLUMNS_NEWS)
    finally:
        _close(app, engine, window)


@pytest.mark.usefixtures("_frozen_engine_clock")
def test_the_default_columns_fit_and_the_last_text_column_takes_the_rest(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le défaut d'une base neuve tient sans défilement ; la place qui reste va à la dernière colonne de texte montrée
    (les notes masquées : « Statut »), jamais à une colonne de chiffres ; toutes montrées, aux notes. Hors écran, les
    polices de secours sont deux fois plus larges que Segoe UI : la mesure à 944, 1 536 et 1 920 px, polices de
    Windows, où les 30 colonnes défilent, est celle de la livraison (section 4). Le classement conseillé ne teinte pas
    ses colonnes, ton tri si."""
    from PySide6.QtCore import Qt

    rows = _store_destinations(settings)
    app, engine, window = _window(settings, monkeypatch, rows=rows)
    try:
        window.resize(3300, 900)
        window.tabs.setCurrentWidget(window.candidates_page)
        window.show()
        window.refresh_candidates()
        app.processEvents()
        table = window.candidates_table
        window._fit_candidate_columns(window._fit_cells)
        shown = [c for c in range(table.columnCount()) if not table.isColumnHidden(c)]
        assert len(shown) == 13 and table.horizontalScrollBar().maximum() == 0
        assert sum(table.columnWidth(c) for c in shown) == table.viewport().width()
        status = present.COLUMN_INDEX["status"]
        widest = max(shown, key=table.columnWidth)
        assert widest == status  # la dernière colonne de texte prend le reste
        assert window._filler_column([table.isColumnHidden(c) for c in range(table.columnCount())]) == status
        # le classement conseillé ne teinte pas ses colonnes (son en-tête garde sa couleur) : « Statut », qui prend la
        # place qui reste, n'est pas une bande de couleur ; ton tri, lui, se teinte
        assert table.item(0, status).background().style() == Qt.BrushStyle.NoBrush
        assert table.horizontalHeaderItem(status).background().style() != Qt.BrushStyle.NoBrush
        window.on_header_clicked(present.COLUMN_INDEX["score"], Qt.KeyboardModifier.NoModifier)
        assert table.item(0, present.COLUMN_INDEX["score"]).background().color().alpha() == 60
        window.set_columns(present.COLUMN_KEYS)
        app.processEvents()
        window._fit_candidate_columns(window._fit_cells)
        assert window._filler_column([False] * table.columnCount()) == present.COLUMN_INDEX["notes"]
        window.hide()
    finally:
        _close(app, engine, window)


# --- le panneau de détail ------------------------------------------------------------------------------------------


def test_the_detail_shows_every_tooltip_of_the_row_once_without_a_terminal_command() -> None:
    """Le détail d'une ligne : chaque infobulle non vide de ses cellules y est, chaque paragraphe une fois (les
    commandes de terminal retirées), dans son groupe ; le système par sa distance et sa sécurité, sans les gestes de la
    table ; sans minage pratiqué, ni les cellules ni les infobulles du minage."""
    from emerit.candidates import Candidate

    row = Candidate(
        system_address=7,
        system_name="Col 999 Sector QQ-Q a0-01",
        status="à vérifier",
        controlling_power="Zemina Torval",
        powerplay_state="Fortified",
        res_level="res_hazardous",
        res_source="drop",
        best_commodity="platinum",
        best_sell_price=240_000,
        best_demand=500,
        best_station="Alder Prospect",
        best_station_pad="L",
        best_price_observed_at="2026-09-24T10:00:00Z",
        distance_ly=238.0,
        security="$GAlAXY_MAP_INFO_state_low;",
        carrier_status="absent",
        ring_classes=["metallic"],
        best_share=0.2,
        merits_per_hour_est=79_359.0,
        score_confidence="A",
        best_method="laser",
        pp_activity="undermining",
        ssp="high",
        bfp="standard",
        frontline_distance_ly=12.0,
        frontline_system="Lumen Vale",
        frontline_state="Stronghold",
        population=4_000_000,
        faction_state="Boom",
        best_activity="sell_mined_resources",
        activity_scores=[
            {"key": "sell_mined_resources", "label": "minage", "merits_per_hour": 79_359.0, "detail": "chaîne"},
            {"key": "bounty_hunting", "label": "primes", "merits_per_hour": 1_200.0, "detail": "RES"},
        ],
        checklist=["stations et pads (`emerit enrich`)", "corps posables du système (scan FSS sur place)"],
        reasons=["prix relevé il y a 30 h"],
    ).as_row()
    tips = present.candidate_tooltips(row, RULES)
    detail = destinations_view.candidate_detail(row, RULES)
    said = detail.paragraphs()
    assert len(said) == len(set(said))  # chaque paragraphe une fois
    assert not any("`" in text for text in said)  # aucune commande de terminal
    skip = {present.COPY_COLUMN, present.COLUMN_INDEX["system"], present.COLUMN_INDEX["notes"]}
    for index, tip in enumerate(tips):
        if index in skip or not tip:
            continue
        for part in destinations_view.paragraphs(tip):
            assert part in said, (present.COLUMN_KEYS[index], part)
    # le système : sa distance et sa sécurité, sans les gestes de la table (le panneau a ses boutons)
    assert detail.facts == ("238 AL de la référence", "Basse sécurité")
    assert not any("double-clic" in text for text in said)
    # le reste à faire et les notes, sans la commande de terminal du point qui en citait une
    notes = next(group for group in detail.groups if group.key == "notes")
    assert notes.checks == ("stations et pads", "corps posables du système (scan FSS sur place)")
    assert notes.notes == ("prix relevé il y a 30 h",)
    assert [group.key for group in detail.groups] == ["basis", "yield", "site", "sale", "powerplay", "checks", "notes"]
    sale = next(group for group in detail.groups if group.key == "sale")
    assert next(line.value for line in sale.lines if line.label == "Station et pad") == "Alder Prospect · pad L"
    # la définition de la BFP, dite sous « Front », ne revient pas sous « Pénalités »
    bfp = present.bfp_definition(RULES)
    assert said.count(bfp) == 1
    # sans minage : ni ses cellules ni leurs infobulles
    hunting = destinations_view.candidate_detail(row, RULES, mining=False)
    assert [group.key for group in hunting.groups] == ["basis", "yield", "site", "powerplay", "checks", "notes"]
    assert not any(line.label in ("Marchandise", "Prix") for group in hunting.groups for line in group.lines)
    html = destinations_view.detail_html(detail)
    assert '<a name="powerplay"></a>' in html and 'href="#notes"' in html and "Col 285" not in html


@pytest.mark.usefixtures("_frozen_engine_clock")
def test_the_detail_follows_the_selection_from_memory_and_comes_back_after_a_reload(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un clic choisit la ligne et remplit le détail, de la ligne en mémoire : jamais `engine.guide()`, aucune demande
    d'enrichissement ; les flèches font suivre le détail ; la ligne se retrouve par son adresse après un rechargement
    qui l'a déplacée ; « Ouvrir la fiche » ouvre « Mérites et minage » ; ⧉ de la cellule et celui du détail copient le
    nom, un double-clic sur ⧉ n'ouvre rien ; le détail replié ne garde que sa ligne de tête, et la mémoire le garde
    replié ; un écran vide cache le détail avec la table."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    rows = _store_destinations(settings)
    app, engine, window = _window(settings, monkeypatch, rows=rows)
    asked: list[Any] = []
    opened: list[tuple[int, str | None]] = []
    monkeypatch.setattr(engine, "guide", lambda *args, **kwargs: asked.append(("guide", args)))
    monkeypatch.setattr(engine, "request_enrichment", lambda *args, **kwargs: asked.append(("enrich", args)))
    monkeypatch.setattr(window, "open_system", lambda address, name, *, facet=None: opened.append((address, facet)))
    try:
        window.tabs.setCurrentWidget(window.candidates_page)
        window.show()
        window.refresh_candidates()
        app.processEvents()
        panel = window.detail_panel
        assert not panel.open_button.isEnabled() and "Choisis une ligne" in panel.browser.toPlainText()
        table = window.candidates_table
        beta = _row(window, "Beta")
        table.selectRow(beta)
        assert panel.name_label.text() == "Beta" and panel.open_button.isEnabled()
        text = panel.browser.toPlainText()
        assert "Rendement" in text and "Station et pad" in text and "Beta Port · pad M" in text
        # les flèches : le détail suit
        table.setFocus()
        QTest.keyClick(table, Qt.Key.Key_Down)
        assert panel.name_label.text() == window.visible_rows[beta + 1]["system_name"]
        QTest.keyClick(table, Qt.Key.Key_Up)
        assert panel.name_label.text() == "Beta"
        # un rechargement qui déplace la ligne : retrouvée par son adresse, le détail la garde
        window.on_header_clicked(present.COLUMN_INDEX["system"], Qt.KeyboardModifier.NoModifier)
        assert _names(window) == ["Alpha", "Beta", "Gamma", "Zeta"]
        window.on_header_clicked(present.COLUMN_INDEX["system"], Qt.KeyboardModifier.NoModifier)  # Z → A
        assert _names(window) == ["Zeta", "Gamma", "Beta", "Alpha"]
        assert window._selected_candidate()["system_name"] == "Beta" and panel.name_label.text() == "Beta"
        # « Ouvrir la fiche », la cellule ⧉, Ctrl+C
        panel.open_button.click()
        assert opened == [(1, "mining")]
        QApplication.clipboard().clear()
        window.on_candidate_clicked(_row(window, "Gamma"), present.COPY_COLUMN)
        assert QApplication.clipboard().text() == "Gamma"
        window.on_candidate_double_clicked(_row(window, "Gamma"), present.COPY_COLUMN)
        assert opened == [(1, "mining")]  # un double-clic sur ⧉ ne fait que copier
        table.selectRow(_row(window, "Zeta"))
        panel.open_button.setFocus()
        QTest.keyClick(panel.open_button, Qt.Key.Key_Space)
        window.on_candidate_double_clicked(_row(window, "Zeta"), present.COLUMN_INDEX["system"])
        window.candidate_menu(_row(window, "Zeta")).actions()[0].trigger()
        assert opened == [(1, "mining"), (6, "todo"), (6, "todo"), (6, "todo")]
        table.selectRow(_row(window, "Beta"))
        panel.copy_button.click()
        assert QApplication.clipboard().text() == "Beta"
        assert asked == []  # ni fiche calculée, ni enrichissement demandé
        # replié : la ligne de tête seule, gardé d'un lancement à l'autre ; déplié, le détail revient
        panel.fold_button.click()
        assert panel.folded and panel.browser.isHidden() and engine.ui_state("candidates_detail_open") == "0"
        assert panel.name_label.text() == "Beta"
        panel.fold_button.click()
        assert not panel.folded and "Beta Port" in panel.browser.toPlainText()
        assert engine.ui_state("candidates_detail_open") == "1"
        # un écran vide : la table, son pied et le détail se cachent
        window.search_filter.setText("zzz")
        assert window.candidates_table.isHidden() and panel.isHidden() and window.detail_split.isHidden()
        window.search_filter.setText("")
        assert not panel.isHidden()
        window.hide()
    finally:
        _close(app, engine, window)


# --- les vues -----------------------------------------------------------------------------------------------------


def test_the_provided_views_say_what_they_do() -> None:
    """Les cinq vues fournies (décision 18), chacune son filtre, son tri et ses colonnes, et ce qu'elle fait en mots ;
    tes vues relues (une entrée illisible ignorée), enregistrées, remplacées sous le même nom, supprimées ; un nom
    vide ou celui d'une vue fournie refusé."""
    views = {view.key: view for view in destinations_view.PROVIDED_VIEWS}
    assert [view.title() for view in destinations_view.PROVIDED_VIEWS] == [
        "Minage près de moi",
        "Meilleur multiplicateur",
        "Prix frais",
        "À confirmer près de moi",
        "Chasse aux primes",
    ]
    near = views["near_mining"].spec()
    assert near.doing == "sell_mined_resources" and near.max_distance == 200.0 and near.hide_excluded
    assert views["best_rate"].sort_spec() == (("rate", True), ("score", True))
    assert views["fresh_prices"].spec().max_age_hours == 24.0
    check = views["check_near"].spec()
    assert check.status == "à vérifier" and check.max_distance == 100.0 and views["check_near"].sort == "distance:asc"
    assert views["bounties"].columns >= destinations_view.columns_of("essential", "powerplay") | {"res"}
    summary = destinations_view.view_summary(views["near_mining"])
    assert summary.splitlines() == [
        "≤ 200 AL · activité en tête : minage",
        "tri : Mérites/h ▼",
        "colonnes : Essentiel, Minage, Vente",
    ]
    assert "statut : à confirmer sur place" in destinations_view.view_summary(views["check_near"])
    # tes vues
    spec = replace(present.UI_DEFAULT_FILTER, commodity="platine", search="HR")
    mine = destinations_view.saved([], "Platine", spec, (("price", True),), {"system", "price"})
    assert [view.key for view in mine] == ["mine:Platine"] and mine[0].filter["commodity"] == "platine"
    assert "search" not in mine[0].filter  # la recherche par nom n'est pas une vue
    mine = destinations_view.saved(mine, "Platine", present.UI_DEFAULT_FILTER, present.DEFAULT_SORT, {"system"})
    assert len(mine) == 1 and mine[0].filter["commodity"] == ""  # le même nom remplace
    stored = destinations_view.write_views([*destinations_view.PROVIDED_VIEWS, *mine])
    assert [entry["name"] for entry in json.loads(stored)] == ["Platine"]  # les vues fournies ne s'écrivent pas
    again = destinations_view.read_views(json.dumps([*json.loads(stored), {"name": ""}, "illisible", {"x": 1}]))
    assert again == mine
    assert destinations_view.read_views("pas du json") == []
    assert destinations_view.removed(mine, "mine:Platine") == []
    assert destinations_view.name_problem("") and destinations_view.name_problem("prix FRAIS")
    assert destinations_view.name_problem("Mon minage") is None
    assert destinations_view.clean_name("  Mon   minage  ") == "Mon minage"
    assert destinations_view.view_label(None, modified=False) == "Vue : aucune"
    assert destinations_view.view_label(views["fresh_prices"], modified=True) == "Vue : Prix frais (modifiée)"


@pytest.mark.usefixtures("_frozen_engine_clock")
def test_a_view_applies_says_modified_is_saved_deleted_and_moves_better_elsewhere(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Appliquer une vue : son filtre (la recherche vidée), son tri et ses colonnes, gardés comme un réglage à la main ;
    elle n'est pas « (modifiée) » tant que rien n'a bougé ; retouchée (un filtre, le tri, une colonne), elle l'est, et la
    choisir de nouveau défait les retouches ; « Enregistrer la vue… » garde l'écran sous un nom, « Supprimer la vue »
    l'oublie, « Aucune vue » laisse l'écran tel qu'il est ; la vue courante relue au lancement suivant ; « Mieux
    ailleurs » d'Ici suit le filtre et le tri, donc la vue."""
    rows = _store_destinations(settings)
    app, engine, window = _window(settings, monkeypatch, rows=rows)
    try:
        window.refresh_candidates()
        assert window.views_button.text() == "Vue : aucune ▾"
        before = window.here._guide_key()
        # chaque vue fournie, appliquée, n'est pas retouchée
        for view in destinations_view.PROVIDED_VIEWS:
            window.apply_view(view.key)
            assert window.views_button.text() == f"Vue : {view.title()} ▾", view.key
            assert window.sort_spec == view.sort_spec() and window.candidate_columns == view.columns
        window.search_filter.setText("alp")
        window.apply_view("check_near")
        assert window.search_filter.text() == ""  # la recherche par nom n'est pas une vue
        assert _names(window) == ["Beta", "Gamma", "Zeta"]  # à confirmer sur place, à 100 AL
        assert window.status_filter.currentData() == "à vérifier" and window.distance_filter.value() == 100
        assert window.sort_spec == (("distance", False),) and engine.ui_state("candidates_sort") == "distance:asc"
        assert _shown(window) == destinations_view.columns_of("essential", "checks")
        assert engine.ui_state(destinations_view.VIEW_KEY) == "check_near"
        assert window.here._guide_key() != before  # « Mieux ailleurs » suit le filtre et le tri des Destinations
        assert "Mieux ailleurs" in window.views_button.toolTip()
        assert "statut : à confirmer sur place" in window.views_button.toolTip()
        # retouchée : « (modifiée) », par le filtre, le tri ou les colonnes ; la choisir de nouveau la rend telle quelle
        window.distance_filter.setValue(300)
        assert window.views_button.text() == "Vue : À confirmer près de moi (modifiée) ▾"
        window.apply_view("check_near")
        assert window.views_button.text() == "Vue : À confirmer près de moi ▾"
        window.set_columns(destinations_view.ALL_COLUMNS)
        assert window.views_button.text().endswith("(modifiée) ▾")
        window.apply_view("check_near")
        window.on_header_clicked(present.COLUMN_INDEX["score"])
        assert window.views_button.text().endswith("(modifiée) ▾")
        # enregistrer : la vue de l'écran sous son nom, courante ; un nom refusé le dit
        assert window.save_view("Prix frais") is not None and "vue fournie" in window.statusBar().currentMessage()
        assert window.save_view("  Mes   alentours ") is None
        assert window.views_button.text() == "Vue : Mes alentours ▾"
        stored = json.loads(engine.ui_state(destinations_view.VIEWS_KEY))
        assert [entry["name"] for entry in stored] == ["Mes alentours"]
        assert stored[0]["sort"] == "score:desc" and stored[0]["filter"]["status"] == "à vérifier"
        assert engine.ui_state(destinations_view.VIEW_KEY) == "mine:Mes alentours"
        # le menu : les vues fournies, la tienne cochée, « Supprimer la vue « Mes alentours » »
        from emerit.app import destinations_qt

        menu = destinations_qt.views_menu(
            window,
            mine=window.user_views,
            current=window.current_view,
            activities=engine.activities,
            choose=window.apply_view,
            save=window.ask_view_name,
            delete=window.delete_view,
        )
        texts = [action.text() for action in menu.actions() if not action.isSeparator()]
        assert texts[:5] == [view.title() for view in destinations_view.PROVIDED_VIEWS]
        assert texts[5:] == ["Mes alentours", "Enregistrer la vue…", "Supprimer la vue « Mes alentours »", "Aucune vue"]
        assert [action.isChecked() for action in menu.actions() if action.text() == "Mes alentours"] == [True]
        menu.deleteLater()
        # « Aucune vue » laisse l'écran tel qu'il est
        window.apply_view(None)
        assert window.views_button.text() == "Vue : aucune ▾" and window.sort_spec == (("score", True),)
        window.apply_view("mine:Mes alentours")
        assert window.views_button.text() == "Vue : Mes alentours ▾"
    finally:
        _close(app, engine, window)
    # au lancement suivant : ta vue relue, toujours telle quelle ; puis supprimée
    app, engine, window = _window(settings, monkeypatch, rows=rows)
    try:
        window.refresh_candidates()
        assert window.current_view == "mine:Mes alentours" and window.views_button.text() == "Vue : Mes alentours ▾"
        window.delete_view()
        assert window.current_view is None and window.user_views == []
        assert json.loads(engine.ui_state(destinations_view.VIEWS_KEY)) == []
        assert window.sort_spec == (("score", True),)  # l'écran reste tel qu'il était
    finally:
        _close(app, engine, window)


def test_a_view_of_an_activity_you_do_not_practise_says_so_without_hiding() -> None:
    """Décision 15 : rien n'est masqué d'office. Sans le minage, « Minage près de moi » et « Meilleur multiplicateur »
    restent dans le menu, et disent pourquoi elles ne trouveraient rien."""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QWidget

    from emerit.app import destinations_qt

    QApplication.instance() or QApplication([])
    parent = QWidget()
    menu = destinations_qt.views_menu(
        parent,
        mine=[],
        current=None,
        activities=frozenset({"bounty_hunting"}),
        choose=lambda _key: None,
        save=lambda: None,
        delete=lambda: None,
    )
    actions = [action for action in menu.actions() if not action.isSeparator()]
    assert actions[0].text() == "Minage près de moi · hors de tes activités" and actions[0].isEnabled()
    assert "Coche « Minage »" in actions[0].toolTip() and actions[4].text() == "Chasse aux primes"
    assert not actions[-2].isEnabled() and not actions[-1].isEnabled()  # rien à supprimer, aucune vue en cours
    parent.deleteLater()


# --- l'anglais ----------------------------------------------------------------------------------------------------


@pytest.mark.usefixtures("_frozen_engine_clock")
def test_the_columns_views_and_detail_speak_english(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """Anglais : les groupes, les préréglages, les vues, le bouton des vues, les libellés et les titres du détail, sans
    un mot de français ; la prose des infobulles reprise dans le détail reste française (lot C)."""
    i18n.install("en")
    terms.install("en")
    rows = _store_destinations(settings)
    app, engine, window = _window(settings, monkeypatch, rows=rows)
    try:
        window.refresh_candidates()
        window._load_columns_picker()
        picker = window.columns_menu.picker
        words = [title.text() for title in picker.titles.values()]
        words += [button.text() for button in picker.preset_buttons.values()]
        words += [picker.default_button.text(), picker.boxes["copy"].text(), picker.boxes["rank"].text()]
        assert words[:5] == ["Essentials", "Powerplay", "Mining", "Sale", "Checks"]
        words += [view.title() for view in destinations_view.PROVIDED_VIEWS]
        words += [destinations_view.view_summary(view) for view in destinations_view.PROVIDED_VIEWS]
        window.apply_view("near_mining")
        words.append(window.views_button.text())
        window.candidates_table.selectRow(0)
        detail = destinations_view.candidate_detail(window.visible_rows[0], window.rules)
        words += [group.title for group in detail.groups] + [line.label for g in detail.groups for line in g.lines]
        words += [window.detail_panel.fold_button.text(), window.detail_panel.open_button.text()]
        words += [window.columns_button.text(), window.table_hint.text()]
        assert window.views_button.text() == "View: Mining near me ▾"
        assert _french_in(words, set()) == [], words
    finally:
        _close(app, engine, window)


def test_the_common_table_gives_the_spare_width_to_cut_texts_then_to_the_last_text_column() -> None:
    """Quand tout tient, la place qui reste va d'abord à la colonne coupée, jusqu'à son texte entier, puis à la dernière
    colonne de texte ; les colonnes de chiffres gardent la largeur de leur contenu ; une colonne de « … » reste
    montrée, une colonne de « ? » se masque."""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from emerit.app.tables_qt import TEXT_CAP, DataTable

    app = QApplication.instance() or QApplication([])

    class Window:  # ce que le tableau lit de la fenêtre : sa mémoire de colonnes
        def _ui_state(self, _key: str) -> None:
            return None

    table = DataTable(Window(), facet="powerplay", columns_key="table_columns:essai")
    table.resize(2600, 300)
    table.show()
    app.processEvents()
    # un constat plus large que le plafond d'une colonne de texte, quelle que soit la police de la machine
    words = math.ceil(1.5 * TEXT_CAP / table.fontMetrics().horizontalAdvance("mot "))
    rows = [
        {
            "address": n,
            "name": name,
            "cells": [[name, name], ["mot " * words, "m"], ["12", 12], ["court", "c"], ["…"], ["?"]],
        }
        for n, name in ((1, "Alpha"), (2, "Beta"))
    ]
    table.fill(["Système", "Constat", "Marge", "État", "Toi", "Âge"], rows, numeric={2})
    app.processEvents()
    table.fit_columns()
    widths = [table.columnWidth(c) for c in range(table.columnCount())]
    natural = table._natural
    assert natural[1] > TEXT_CAP and table.horizontalScrollBar().maximum() == 0
    assert widths[1] == natural[1]  # le texte coupé à son plafond retrouve son texte entier
    assert widths[2] == natural[2]  # le chiffre garde la largeur de son contenu
    assert not table.isColumnHidden(4) and table.isColumnHidden(5)  # « … » reste, « ? » se masque
    assert widths[4] > natural[4] and widths[3] == natural[3]  # le reste à la dernière colonne de texte montrée
    assert sum(widths[c] for c in range(table.columnCount()) if not table.isColumnHidden(c)) == table.viewport().width()
    table.hide()
    table.deleteLater()


def test_every_header_of_the_mining_sessions_tables_has_its_help_in_both_languages(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un tableau, une règle : chaque en-tête des quatre tableaux des sessions de minage a son aide, comme ceux de
    Stratégie, dans la langue de la fenêtre ; l'anglaise sans un mot de français."""
    from emerit.app import sessions_view

    for key, columns in sessions_view.COLUMNS.items():
        assert len(sessions_view.HELP[key]) == len(columns), key
    english = i18n.lang("en", strict=True)
    found = []
    for helps in sessions_view.HELP.values():
        for text in helps:
            assert english.tr(text) != text, text  # traduite
            found += _french_in([english.tr(text)], set())
    assert found == []
    app, engine, window = _window(settings, monkeypatch)
    try:
        page = window.squad_page.sessions
        view = {"sessions": [], "sales": [], "loops": [], "ledger": [], "systems": [[1, "Alpha"]]}
        page.apply((page._ticket, view))
        for key, table in page.tables.items():
            tips = [table.horizontalHeaderItem(c).toolTip() for c in range(table.columnCount())]
            assert all(tips) and tips == [tr(text) for text in sessions_view.HELP[key]], key
        assert page.tables["sales"].horizontalHeaderItem(6).toolTip().startswith("Les mérites lus dans le")
    finally:
        _close(app, engine, window)
