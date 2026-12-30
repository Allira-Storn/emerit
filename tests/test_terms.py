# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Check game terminology and language selection."""

from __future__ import annotations

import ast
import json
import logging
import re
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from emerit import (
    activities,
    bgs,
    candidates,
    catalog,
    contribution,
    i18n,
    loops,
    powerplay,
    rules,
    score,
    share,
    sheet,
    strategy,
    terms,
    trials,
)
from emerit.app import present
from emerit.config import Settings
from emerit.rules import PENALTY_LEVELS, load_rules
from tests import discord_samples

SRC = Path(__file__).resolve().parents[1] / "src" / "emerit"
RULES = load_rules()

# --- 1. couverture --------------------------------------------------------------------------------------------------

ALLEGIANCES = {"Empire", "Federation", "Alliance", "Independent", "PilotsFederation", "Thargoid", "Guardian"}
GOVERNMENTS = {
    "Criminal",
    "Anarchy",
    "Carrier",
    "Communism",
    "Confederacy",
    "Cooperative",
    "Corporate",
    "Democracy",
    "Dictatorship",
    "Engineer",
    "Feudal",
    "Megaconstruction",
    "None",
    "Patronage",
    "Prison",
    "PrisonColony",
    "Theocracy",
}
ECONOMIES = {
    "Agri",
    "Carrier",
    "Colony",
    "Extraction",
    "HighTech",
    "Industrial",
    "Military",
    "None",
    "Prison",
    "Refinery",
    "Service",
    "Terraforming",
    "Tourism",
}
COMBAT_RANKS = {
    "Harmless",
    "Mostly Harmless",
    "Novice",
    "Competent",
    "Expert",
    "Master",
    "Dangerous",
    "Deadly",
    "Elite",
}


def _state_price_states() -> set[str]:
    """Les états BGS que le modèle de prix connaît (`state_prices.toml`) : des clés du code."""
    import tomllib

    data = tomllib.loads((SRC / "data" / "state_prices.toml").read_text(encoding="utf-8"))
    return {state for table in data["ratios"].values() for state in table}


def test_every_key_known_to_the_code_has_a_term_in_each_client_or_says_it_is_missing() -> None:
    assert set(terms.keys("pp_state")) == set(powerplay.POWERPLAY_STATES)
    states = set(terms.keys("bgs_state"))
    assert len(states) == 22 and "None" in states
    assert _state_price_states() <= states
    assert set(strategy.CONFLICT_STATES) | set(strategy.ATTACK_SIGNS) | {"Retreat", "Expansion"} <= states
    assert set(terms.keys("allegiance")) == ALLEGIANCES
    assert set(terms.keys("government")) == GOVERNMENTS
    assert set(terms.keys("economy")) == ECONOMIES
    assert set(terms.keys("station_economy")) == {"Damaged", "Repair", "Rescue"}  # rangées à part des 13
    assert set(terms.keys("security")) == {
        "low",
        "medium",
        "high",
        "anarchy",
        "uncontrolled",
        "unversioned",
        "criminal_low",
        "criminal_medium",
        "criminal_high",
    }
    assert terms.keys("penalty_level") == PENALTY_LEVELS
    assert set(terms.keys("penalty_name")) == {"ssp", "bfp"}
    assert set(terms.keys("combat_rank")) == COMBAT_RANKS
    assert set(RULES.power_kills.rank_weights) <= COMBAT_RANKS
    # le type d'un conflit (WarType du journal) : une famille à part, que l'état de faction qui le porte retrouve
    assert set(terms.keys("war_type")) == {"war", "civilwar", "election"}
    assert {terms.canonical("war_type", state) for state in strategy.CONFLICT_STATES} == set(terms.keys("war_type"))
    # les états BGS gardent l'anglais du jeu (question 1 de la spécification, réponse par défaut), conflits compris
    for state in strategy.CONFLICT_STATES:
        assert terms.status("bgs_state", state, "fr") == "missing"
    # une valeur brute est un symbole, pas le mot affiché : Guardian et Thargoid restent à confirmer
    assert terms.status("allegiance", "Guardian", "en") == terms.status("allegiance", "Thargoid", "en") == "emerit"
    for family in terms.families():
        for key in terms.keys(family):
            entry = terms.entry(family, key)
            assert entry is not None
            for lang in terms.LANGS:
                status = entry.statuses[lang]
                assert status in terms.STATUSES, (family, key, lang)
                assert (status == "missing") == (lang not in entry.words), (family, key, lang)
                if status in terms.PROVEN:  # Evidence reviewed through 7 October, including the ground-location term.
                    assert entry.source, (family, key)
                    assert date.fromisoformat(entry.read_on) <= date.fromisoformat(terms.lexicon().reference_date), (
                        family,
                        key,
                    )


def test_the_file_refuses_an_entry_without_status_or_an_ambiguous_spelling() -> None:
    with pytest.raises(ValueError, match="sans statut"):
        terms.parse('[pp_state.Exploited]\nfr = "Exploité"\nen = "Exploited"\nen_status = "client"\n')
    with pytest.raises(ValueError, match="désigne deux clés"):
        terms.parse(
            '[government.A]\nfr = "X"\nfr_status = "emerit"\nen_status = "missing"\n'
            '[government.B]\nfr = "X"\nfr_status = "emerit"\nen_status = "missing"\n'
        )
    with pytest.raises(ValueError, match="statut inconnu"):
        terms.parse('[pp_state.Exploited]\nfr = "Exploité"\nfr_status = "officiel"\nen_status = "missing"\n')


# --- 2. le français du client, mot pour mot ---------------------------------------------------------------------------

LOCALISED: list[tuple[str, str, str]] = [
    ("government", "$government_Anarchy;", "Anarchie"),
    ("government", "$government_Carrier;", "Propriétaire privé"),
    ("government", "$government_Communism;", "Communiste"),
    ("government", "$government_Confederacy;", "Confédération"),
    ("government", "$government_Cooperative;", "Coopérative"),
    ("government", "$government_Corporate;", "Corporation"),
    ("government", "$government_Democracy;", "Démocratie"),
    ("government", "$government_Dictatorship;", "Dictature"),
    ("government", "$government_Engineer;", "Atelier"),
    ("government", "$government_Feudal;", "Société féodale"),
    ("government", "$government_Megaconstruction;", "Mégaconstruction"),
    ("government", "$government_None;", "Aucune"),
    ("government", "$government_Patronage;", "Société clientéliste"),
    ("government", "$government_Prison;", "Centre de détention"),
    ("government", "$government_PrisonColony;", "Colonie pénitentiaire"),
    ("government", "$government_Theocracy;", "Théocratie"),
    ("economy", "$economy_Agri;", "Agriculture"),
    ("economy", "$economy_Carrier;", "Entreprise privée"),
    ("economy", "$economy_Colony;", "Colonie"),
    ("economy", "$economy_Extraction;", "Exploitation minière"),
    ("economy", "$economy_HighTech;", "Haute Technologie"),
    ("economy", "$economy_Industrial;", "Industrie"),
    ("economy", "$economy_Military;", "Militaire"),
    ("economy", "$economy_None;", "Aucune"),
    ("economy", "$economy_Prison;", "Pénitentiaire"),
    ("economy", "$economy_Refinery;", "Raffinage"),
    ("economy", "$economy_Service;", "Services"),
    ("economy", "$economy_Terraforming;", "Terraformation"),
    ("economy", "$economy_Tourism;", "Tourisme"),
    ("security", "$SYSTEM_SECURITY_low;", "Basse sécurité"),
    ("security", "$SYSTEM_SECURITY_medium;", "Haute sécurité"),
    ("security", "$SYSTEM_SECURITY_high;", "Très haute sécurité"),
    ("security", "$GAlAXY_MAP_INFO_state_anarchy;", "Anarchie"),
    ("security", "uncontrolled", "Non contrôlé"),
    ("bgs_state", "$FactionState_None;", "Aucun"),
]


def _journal_events() -> list[dict[str, Any]]:
    """Les paires ci-dessus dans des événements du journal, comme le client français les écrit."""
    fields = {"government": "SystemGovernment", "economy": "SystemEconomy", "security": "SystemSecurity"}
    events: list[dict[str, Any]] = []
    for family, raw, localised in LOCALISED:
        if family == "bgs_state":
            events.append({"event": "FSSSignalDiscovered", "SpawningState": raw, "SpawningState_Localised": localised})
        else:
            events.append({"event": "FSDJump", fields[family]: raw, f"{fields[family]}_Localised": localised})
    return events


def _mismatches(lexicon: terms.Lexicon, events: list[dict[str, Any]]) -> list[str]:
    """Chaque champ *_Localised de la fixture comparé au terme français `client` de sa clé, mot pour mot."""
    families = {"SystemGovernment": "government", "SystemEconomy": "economy", "SystemSecurity": "security"}
    families["SpawningState"] = "bgs_state"
    out = []
    for event in events:
        for name, family in families.items():
            if name not in event:
                continue
            raw, localised = event[name], event[f"{name}_Localised"]
            key = next((k for k, e in lexicon.entries[family].items() if raw in (k, *e.aliases)), None)
            entry = lexicon.entries[family].get(key or "")
            if entry is None or entry.statuses["fr"] != "client" or entry.words.get("fr") != localised:
                out.append(f"{family} {raw}: {entry.words.get('fr') if entry else None!r} != {localised!r}")
    return out


def test_the_french_client_terms_are_the_journals_localised_words() -> None:
    assert _mismatches(terms.lexicon(), _journal_events()) == []
    # chaque terme français dit « client » d'une de ces familles est dans la fixture : aucun n'est donné sans preuve
    proven = {(family, localised) for family, _raw, localised in LOCALISED}
    for family in ("government", "economy", "security", "bgs_state"):
        for key in terms.keys(family):
            entry = terms.entry(family, key)
            if entry is not None and entry.statuses["fr"] == "client":
                assert (family, entry.words["fr"]) in proven, (family, key)
    # les mots d'Emerit qui contredisaient le client ne reviennent pas
    french = {terms.term(family, key, "fr") for family in terms.families() for key in terms.keys(family)}
    for wrong in ("Corporatiste", "Communisme", "Féodale", "Ingénieur", "extraction", "moyenne", "haute"):
        assert wrong not in french


def test_every_spelling_the_database_keeps_comes_back_to_its_key() -> None:
    """Les écritures que la collecte range (`observations.symbolic_name`, `economy_name`, la forme de Spansh), jamais
    une clé inconnue : la base garde l'anarchie sans son « ; » (« $GAlAXY_MAP_INFO_state_anarchy »)."""
    from emerit.observations import economy_name, symbolic_name

    journal_security = [
        "$SYSTEM_SECURITY_low;",
        "$SYSTEM_SECURITY_medium;",
        "$SYSTEM_SECURITY_high;",
        "$GAlAXY_MAP_INFO_state_anarchy;",
    ]
    stored = {
        "security": [symbolic_name(raw, "$SYSTEM_SECURITY_") for raw in journal_security]
        + ["Low", "Medium", "High", "Anarchy"],
        "government": [symbolic_name(f"$government_{key};", "$government_") for key in GOVERNMENTS]
        + ["Prison Colony", "Private Ownership", "Corporate"],
        "economy": [economy_name(f"$economy_{key};") for key in ECONOMIES] + ["High Tech", "Private Enterprise"],
        "station_economy": [economy_name(f"$economy_{key};") for key in ("Damaged", "Repair", "Rescue")],
        "bgs_state": ["Terrorism", "TerroristAttack", "Terrorist Attack", "CivilLiberty", "Civil Liberty", "None"],
        "allegiance": ["PilotsFederation", "Pilots Federation", "Guardian", "Thargoid"],
        "war_type": ["war", "civilwar", "election"],
        "penalty_level": ["Very High", "very_high", "VH", "Standard"],
    }
    assert "$GAlAXY_MAP_INFO_state_anarchy" in stored["security"]  # sans « ; », telle que la base la garde
    for family, spellings in stored.items():
        for spelling in spellings:
            assert terms.canonical(family, spelling) is not None, (family, spelling)
    assert terms.canonical("security", "$GAlAXY_MAP_INFO_state_anarchy") == "anarchy"
    assert sheet.security_text("$GAlAXY_MAP_INFO_state_anarchy", "fr") == "sécurité Anarchie"
    # une écriture symbolique inconnue : son dernier mot, espacé, jamais « $GAl AXY_MAP… »
    assert terms.term("security", "$GAlAXY_MAP_INFO_state_lawless") == "lawless"
    assert terms.spellings("bgs_state", "CivilLiberty") >= {"CivilLiberty", "Civil Liberty"}
    assert "Terrorism" in terms.spellings("bgs_state", "TerroristAttack")


def test_a_corporatiste_that_comes_back_is_caught() -> None:
    text = (SRC / terms.FILE).read_text(encoding="utf-8").replace('fr = "Corporation"', 'fr = "Corporatiste"')
    assert _mismatches(terms.parse(text), _journal_events()) == [
        "government $government_Corporate;: 'Corporatiste' != 'Corporation'"
    ]


# --- 3. term, other, tip --------------------------------------------------------------------------------------------


def test_by_default_the_terms_follow_the_interface_and_an_explicit_choice_wins() -> None:
    assert terms.resolve(None, "fr") == "fr" and terms.resolve(None, "en") == "en"
    assert terms.resolve("fr", "en") == "fr" and terms.resolve("en", "fr") == "en"
    assert terms.resolve("klingon", None) == "fr" and terms.parse_choice("klingon") is None
    terms.install(terms.resolve(None, "en"))
    assert terms.term("pp_state", "Stronghold") == "Stronghold" and terms.current() == "en"
    assert terms.term("pp_state", "Stronghold", "fr") == "Défendu"  # une langue donnée l'emporte sur l'affichage
    terms.install(terms.resolve(None, "fr"))
    assert terms.term("pp_state", "Stronghold") == "Défendu"
    assert terms.term("government", "$government_Corporate;") == "Corporation"
    assert terms.term("government", "Prison Colony", "en") == "Prison Colony"
    assert terms.term("bgs_state", "Terrorism") == terms.term("bgs_state", "Terrorist Attack") == "Terrorist Attack"
    assert terms.term("penalty_level", "Very High") == "très élevée" and terms.term("penalty_level", None) == "?"
    assert terms.term("penalty_level", "very_high", "en", short=True) == "VH"
    assert terms.term("allegiance", "Federation", short=True) == "Féd."
    assert terms.term("security", "Medium") == "Haute sécurité"  # une bizarrerie du client, reprise telle quelle


def test_the_tooltip_says_the_other_client_and_what_the_shown_word_is() -> None:
    # D219 : l'état relevé sur le panneau du client français (capture F10 du 5 octobre 2026), l'autre client en dessous
    assert terms.tip("pp_state", "Stronghold", "fr", str).splitlines() == [
        "terme du client français, relevé sur un panneau du jeu",
        "client anglais : Stronghold",
    ]
    assert terms.tip("pp_state", "Stronghold", "en", str).splitlines() == [
        "terme du client anglais",
        "client français : Défendu",
    ]
    assert terms.tip("combat_rank", "Harmless", "fr", str).splitlines() == [
        "libellé d'Emerit ; terme du client français à confirmer",
        "client anglais : Harmless",
    ]
    # le mot d'Emerit de l'autre langue n'est jamais donné pour celui de son client
    assert terms.tip("combat_rank", "Harmless", "en", str).splitlines() == [
        "terme du client anglais",
        "en français, Emerit dit Inoffensif (terme du client à confirmer)",
    ]
    assert terms.tip("government", "Corporate", "fr", str).splitlines() == [
        "terme du client français",
        "client anglais : Corporate",
    ]
    assert "relevé sur un panneau du jeu" in terms.tip("penalty_level", "very_high", "fr", str)
    assert terms.other("pp_state", "Stronghold", "fr") == "Stronghold"
    # un terme manquant prend celui de l'autre client, et l'infobulle le dit, dans un sens comme dans l'autre
    assert terms.term("bgs_state", "Bust", "fr") == "Bust" and terms.other("bgs_state", "Bust", "fr") is None
    assert (
        terms.tip("bgs_state", "Bust", "fr", str)
        == "terme du client français pas encore relevé : celui du client anglais"
    )
    assert terms.tip("bgs_state", "Bust", "en", str).splitlines() == [
        "terme du client anglais",
        "client français : pas encore relevé",
    ]
    # Boom, relevé sur une capture F10 (5 octobre 2026), n'est plus de ceux-là
    assert terms.term("bgs_state", "Boom", "fr") == "Essor économique" == terms.other("bgs_state", "Boom", "en")
    # deux termes identiques (à la casse près) et relevés : pas d'infobulle ; un libellé d'Emerit le dit toujours
    assert terms.tip("combat_rank", "Expert", "en", str) == "" and terms.other("allegiance", "Alliance") is None
    assert terms.tip("penalty_level", "standard", "fr", str) == ""
    assert terms.other("penalty_level", "standard", "fr") is None
    assert terms.tip("penalty_level", "standard", "en", str) == "libellé d'Emerit ; terme du client anglais à confirmer"
    assert terms.tip("allegiance", "Alliance", "fr", str) == "libellé d'Emerit ; terme du client français à confirmer"
    # l'infobulle dans la langue de l'interface
    try:
        i18n.install("en")
        assert terms.tip("pp_state", "Stronghold", "fr").splitlines() == [
            "French client term, read on a game panel",
            "English client: Stronghold",
        ]
        assert terms.tip("combat_rank", "Harmless", "fr").splitlines() == [
            "Emerit's label; French client term to be confirmed",
            "English client: Harmless",
        ]
    finally:
        i18n.install("fr")


def test_an_unknown_key_is_spaced_and_logged_once(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="emerit.terms")
    assert terms.term("bgs_state", "DamagedHuman") == "Damaged Human"
    assert terms.term("bgs_state", "DamagedHuman", "en") == "Damaged Human"
    assert terms.canonical("bgs_state", "DamagedHuman") is None and terms.tip("bgs_state", "DamagedHuman") == ""
    assert [r.getMessage() for r in caplog.records if "DamagedHuman" in r.getMessage()] == [
        "terme du jeu inconnu de game_terms.toml : bgs_state.DamagedHuman"
    ]
    # une marchandise inconnue, écrite comme le jeu l'écrit (« $unobtainium_name; ») : son symbole, jamais le suffixe
    # (le thé, l'exemple d'avant, a son terme depuis les marchés de D234)
    assert terms.term("commodity", "$unobtainium_name;") == terms.term("commodity", "unobtainium") == "Unobtainium"


def test_match_finds_a_key_by_either_client_an_alias_or_a_short_form() -> None:
    assert terms.match("government", "societe") == {"Feudal", "Patronage"}
    assert terms.match("government", "CORPORATE") == terms.match("government", "corporation") == {"Corporate"}
    assert terms.match("economy", "hightech") == {"HighTech"} and terms.match("bgs_state", "terrorism") == {
        "TerroristAttack"
    }
    assert terms.match("pp_state", "") == set()
    assert terms.fold("  Núi   Baltah’sine ") == "nui baltah'sine"


# --- 4. hors écran ---------------------------------------------------------------------------------------------------


def _window(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Any:
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow
    from tests.test_app_qt import _store_candidates
    from tests.test_candidates import NOW
    from tests.test_destinations import _publish_synthetic_ranking

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    rows = _store_candidates(settings)
    QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    _publish_synthetic_ranking(engine, monkeypatch, rows)
    window = MainWindow(engine, settings)
    window._synthetic_test_rows = rows
    return window


def test_the_setting_relabels_the_filters_without_touching_their_data(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("PySide6")
    from PySide6.QtCore import Qt

    from emerit.storage import db, repo
    from tests.test_destinations import _publish_synthetic_ranking

    window = _window(settings, monkeypatch)
    try:
        window.refresh_candidates()
        assert window.language_box.toolTip() == (
            "Langue de l'interface, appliquée au redémarrage. Chaque salon Discord a la sienne (Réglages ›"
            " Discord) ; les termes du jeu se règlent à côté."
        )
        box = window.terms_box
        assert [box.itemText(i) for i in range(box.count())] == [
            "comme l'interface (français)",
            "client français",
            "client anglais",
        ]
        assert (
            box.currentIndex() == 0 and "Ne change ni la langue de l'interface ni les messages Discord" in box.toolTip()
        )

        def items(combo: Any) -> list[tuple[str, Any, Any]]:
            return [
                (combo.itemText(i), combo.itemData(i), combo.itemData(i, Qt.ItemDataRole.ToolTipRole))
                for i in range(1, combo.count())
            ]

        states = {data: (text, tip) for text, data, tip in items(window.state_filter)}
        assert {data: text for data, (text, _tip) in states.items()} == {
            "Exploited": "Exploité",
            "Fortified": "Consolidé",
            "Stronghold": "Défendu",
        }
        assert "client anglais : Stronghold" in states["Stronghold"][1]
        assert [window.ssp_filter.itemText(i) for i in range(1, 5)] == ["standard", "modérée", "élevée", "très élevée"]
        state = present.COLUMN_INDEX["state"]
        first = window.visible_rows[0]["powerplay_state"]
        cell = window.candidates_table.item(0, state)
        assert cell.text() == terms.term("pp_state", first, "fr")
        # la cellule porte l'autre client en infobulle
        assert f"client anglais : {first}" in str(cell.data(Qt.ItemDataRole.ToolTipRole))
        # « client anglais » : appliqué tout de suite, la méta écrite, les données des listes inchangées
        window.state_filter.setCurrentIndex(window.state_filter.findData("Stronghold"))
        box.setCurrentIndex(box.findData("en"))
        window.flush_pending()
        window.engine.flush_writes()
        assert terms.current() == "en"
        relabelled = dict((data, text) for text, data, _tip in items(window.state_filter))
        assert relabelled["Stronghold"] == "Stronghold" and window.state_filter.currentData() == "Stronghold"
        assert "client français : Défendu" in str(
            window.state_filter.itemData(window.state_filter.findData("Stronghold"), Qt.ItemDataRole.ToolTipRole)
        )
        assert [window.ssp_filter.itemText(i) for i in range(1, 5)] == ["Standard", "Moderate", "High", "Very High"]
        assert window.here.ssp_label.text() == "SSP, System Strength Penalty"
        # les infobulles qui nomment des termes suivent : bouton « Enregistrer », filtres, en-têtes de colonnes
        assert "SSP : System Strength Penalty" in window.here.save_penalties_button.toolTip()
        assert "Very High" in window.ssp_filter.toolTip() and "hors Stronghold" in window.carrier_filter.toolTip()
        header = window.candidates_table.horizontalHeaderItem(state).toolTip()
        assert "Exploited, Fortified, Stronghold" in header and "Unoccupied" in header
        old_page = window.engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 10)
        assert old_page["ranking_state"] != "current"
        _publish_synthetic_ranking(window.engine, monkeypatch, window._synthetic_test_rows)
        window.refresh_candidates()
        assert window.state_filter.currentData() == "Stronghold"
        window.refresh_candidates_table(force=True)
        assert window.candidates_table.item(0, state).text() == first
        # les largeurs se refont : « Fortified » et « Stronghold » ne tiennent pas dans la colonne de « Consolidé »
        window._fit_candidate_columns()
        table = window.candidates_table
        assert table.columnWidth(state) >= table.sizeHintForColumn(state) or table.columnWidth(state) >= 60
        conn = db.connect_readonly(settings.db_path)
        assert repo.get_meta(conn, "ui:game_terms") == "en"
        conn.close()
        # revenir à « comme l'interface » efface la méta
        box.setCurrentIndex(0)
        window.engine.flush_writes()
        assert terms.current() == "fr" and window.state_filter.itemText(window.state_filter.findData("Stronghold")) == (
            "Défendu"
        )
        conn = db.connect_readonly(settings.db_path)
        assert repo.get_meta(conn, "ui:game_terms") is None
        conn.close()
    finally:
        window.timer.stop()
        window.close()


def test_a_document_marks_its_terms_where_it_composes_them() -> None:
    """Un terme porte son infobulle là où la fiche le compose (`sheet.marked_term`), jamais un homonyme de la prose :
    « Aucune station connue », « RES Low », « une demande élevée » ne sont pas des termes."""
    terms.install("en")
    try:
        doc = sheet.Document(
            name="HIP 104026",
            status="",
            facts=[
                sheet.Fact(
                    "system",
                    "Système",
                    f"économie {sheet.marked_term('economy', 'None')} ; {sheet.security_text('low', mark=True)}",
                ),
                sheet.Fact("note", "Note", "Aucune station connue ; RES Low sur 2 A Ring ; une demande élevée ; None"),
            ],
            sections=[],
        )
        html_text = sheet.render_html_doc(doc, header=False)
        assert html_text.count("<span title=") == 2  # l'économie et la sécurité, rien d'autre
        assert "client français : Basse sécurité" in html_text and "client français : Aucune" in html_text
        assert "RES Low sur" in html_text and "; None</td>" in html_text  # la prose reste nue
        text = sheet.render_text(doc)
        assert "économie None ; sécurité Low" in text and not re.search("[\x00-\x08\x0e-\x1f]", text)
        # le marquage ne vaut que pour une clé connue ; une couche de message passe sa langue
        assert sheet.marked_term("security", "nowhere") == "nowhere"
        assert sheet.plain(sheet.marked_term("pp_state", "Stronghold", "fr")) == "Défendu"
        assert sheet.plain(sheet.marked_states(["Boom", "CivilLiberty"], "fr")) == "Essor économique, Civil Liberty"
        assert sheet.marked_state("None", "fr") == "aucun état"  # une phrase d'Emerit, pas un terme
    finally:
        terms.install("fr")


def test_a_document_fragment_carries_its_tooltip(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QEvent, QPoint
    from PySide6.QtGui import QHelpEvent, QTextCursor
    from PySide6.QtWidgets import QApplication, QTextBrowser

    from emerit.app import fit

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    stronghold = sheet.marked_term("pp_state", "Stronghold")
    doc = sheet.Document(
        name="Lumen Vale",
        status="",
        facts=[
            sheet.Fact("powerplay", "Powerplay", f"Arissa Lavigny-Duval / {stronghold}, il y a 1 h"),
            sheet.Fact("note", "Note", "les Défendus voisins"),
        ],
        sections=[sheet.Section("Voisins", [("p", "Une courte ligne."), ("p", f"{stronghold} voisin")])],
    )
    html_text = sheet.render_html_doc(doc, header=False)
    assert html_text.count("<span title=") == 2  # les deux termes composés, jamais « Défendus »
    assert "Défendus" in html_text and '">Défendus' not in html_text
    assert "<span title" not in sheet.render_text(doc)  # le terminal n'en porte rien
    browser = QTextBrowser()
    browser.resize(600, 300)
    tips = fit.install_text_tips(browser)
    browser.setHtml(html_text)
    browser.show()
    app.processEvents()
    found = browser.document().find("Défendu")
    assert not found.isNull()
    cursor = QTextCursor(browser.document())
    cursor.setPosition(found.selectionStart() + 2)
    point = browser.cursorRect(cursor).center()
    expected = terms.tip("pp_state", "Stronghold")
    assert tips.tip_at(point) == expected and "client anglais : Stronghold" in expected
    assert tips.tip_at(QPoint(590, 290)) == ""  # hors d'un terme : rien
    # le blanc au bout d'une ligne courte, au-dessus d'un terme en tête du paragraphe suivant : rien
    short = browser.document().find("Une courte ligne.")
    cursor.setPosition(short.selectionEnd())
    end = browser.cursorRect(cursor).center()
    assert tips.tip_at(QPoint(560, end.y())) == ""
    shown: list[str] = []

    class Tip:
        @staticmethod
        def showText(_pos: Any, text: str, *_args: Any) -> None:  # noqa: N802 - API Qt
            shown.append(text)

    monkeypatch.setattr(fit, "QToolTip", Tip)
    event = QHelpEvent(QEvent.Type.ToolTip, point, browser.viewport().mapToGlobal(point))
    assert tips.eventFilter(browser.viewport(), event) and shown == [expected]
    # hors d'un terme, l'infobulle du document lui-même passe (le filtre ne la mange pas)
    away = QHelpEvent(QEvent.Type.ToolTip, QPoint(590, 290), browser.viewport().mapToGlobal(QPoint(590, 290)))
    assert not tips.eventFilter(browser.viewport(), away) and shown == [expected]
    browser.hide()


def test_the_bgs_list_has_one_entry_per_state_and_filters_every_stored_spelling(settings: Settings) -> None:
    """La base garde plusieurs écritures d'un état (« Civil Liberty » et « CivilLiberty », « Terrorism ») : la liste
    n'en montre qu'une entrée, sa clé pour donnée, et le filtre les trouve toutes, en SQL comme en Python ; un filtre
    mémorisé sous une écriture brute revient à sa clé."""
    from emerit.app import views
    from emerit.candidates import Candidate, store
    from emerit.storage import db, schema

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(settings.data_dir / "emerit.sqlite3")
    schema.initialize(conn)
    spellings = ["Civil Liberty", "CivilLiberty", "Terrorism", "TerroristAttack", "Boom", "None"]
    rows = [
        Candidate(
            system_address=index,
            system_name=f"S{index}",
            status="à vérifier",
            faction_state=state,
            faction_states=[] if state == "None" else [state],
        )
        for index, state in enumerate(spellings, start=1)
    ]
    store(conn, settings, rows, {"trigger": "test"})
    try:
        assert views.candidate_choices(conn)["bgs"] == ["Boom", "CivilLiberty", "None", "TerroristAttack"]
        everything = views.candidates_page(conn, present.CandidateFilter(), limit=50)["rows"]
        for raw, expected in (
            ("CivilLiberty", {"S1", "S2"}),
            ("Civil Liberty", {"S1", "S2"}),
            ("Terrorism", {"S3", "S4"}),
        ):
            spec = present.CandidateFilter.from_dict({"bgs_state": raw})
            assert spec.bgs_state == terms.canonical("bgs_state", raw)
            found = views.candidates_page(conn, spec, limit=50)["rows"]
            assert {row["system_name"] for row in found} == expected
            assert {row["system_name"] for row in present.filter_candidates(everything, spec=spec)} == expected
    finally:
        conn.close()
    pytest.importorskip("PySide6")
    from emerit.app.qt import bgs_choices, pp_state_choices

    # dans l'ordre du libellé affiché (Boom s'y dit « Essor économique »), « aucun état » en dernier ; les états
    # Powerplay dans l'ordre du jeu
    assert [key for _label, key in bgs_choices(["TerroristAttack", "None", "Boom", "CivilLiberty"])] == [
        "CivilLiberty",
        "Boom",
        "TerroristAttack",
        "None",
    ]
    assert [key for _label, key in pp_state_choices(["Stronghold", "Unoccupied", "Exploited", "Fortified"])] == [
        "Unoccupied",
        "Exploited",
        "Fortified",
        "Stronghold",
    ]


def test_the_no_state_entry_is_emerit_s_phrase_without_a_term_tooltip(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("PySide6")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QComboBox

    from emerit.app.fit import term_tips as _term_tips

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    QApplication.instance() or QApplication([])
    combo = QComboBox()
    combo.addItem("tous", None)
    combo.addItem("None", "None")
    combo.addItem("Bust", "Bust")
    _term_tips(combo, "bgs_state")
    assert combo.itemText(1) == "aucun état" and combo.itemData(1, Qt.ItemDataRole.ToolTipRole) is None
    assert "pas encore relevé" in str(combo.itemData(2, Qt.ItemDataRole.ToolTipRole))


def test_the_texts_composed_for_display_follow_the_terms() -> None:
    """Ce que l'affichage compose suit les termes d'affichage : le contexte d'une ligne (infobulles d'Ici et des
    Destinations), le taux de référence, la note des pénalités, les infobulles des colonnes ; la fiche de Stratégie,
    elle, garde ceux de ses cartes, avec l'élision du nom de la puissance."""
    row = {
        "pp_activity": "undermining",
        "controlling_power": "Zemina Torval",
        "frontline_distance_ly": 35.0,
        "frontline_system": "Desyne",
        "frontline_state": "Stronghold",
        "faction_state": "Boom",
        "faction_states": ["Boom", "PublicHoliday"],
        "station_state": "CivilLiberty",
        "economy": "HighTech",
        "ssp": "moderate",
        "bfp": "very_high",
        "system_factor_max": 1.5,
        "system_factor_max_label": "Zemina Torval en SSP et BFP Standard",
    }
    context = candidates_context(row)
    assert "(Desyne, Défendu)" in context and "économie Haute Technologie" in context
    assert "Boom, PublicHoliday" not in context and "Public Holiday" in context and "station Civil Liberty" in context
    assert "état BGS Essor économique" in context  # relevé sur une capture F10 (5 octobre 2026)
    assert "SSP modérée / BFP très élevée" in context
    assert candidates_reference(row).endswith("Zemina Torval en SSP et BFP standard")
    note = present.penalty_note()
    # D219 : les quatre niveaux sont lus sur le panneau (« modérée » et « élevée » : captures F10 du 5 octobre 2026)
    assert "Niveaux affichés par le panneau Powerplay du jeu : standard, modérée, élevée, très élevée." in note
    assert "à confirmer en jeu" not in note
    help_texts = present.candidate_column_help(RULES)
    assert "SSP et BFP standard" in help_texts[present.COLUMN_INDEX["rate"]]
    assert "Very High" not in help_texts[present.COLUMN_INDEX["rate"]]
    assert "Exploité, Consolidé, Défendu" in help_texts[present.COLUMN_INDEX["state"]]
    assert "Exploité :" in present.ssp_definition(RULES)
    terms.install("en")
    try:
        context = candidates_context(row)
        assert "(Desyne, Stronghold)" in context and "économie High Tech" in context
        assert "SSP Moderate / BFP Very High" in context
        assert "(libellés d'Emerit, à confirmer en jeu)" in present.penalty_note()
        assert "Exploited, Fortified, Stronghold" in present.candidate_column_help(RULES)[present.COLUMN_INDEX["state"]]
        # la fiche de Stratégie compose dans les termes de ses cartes, quel que soit le réglage
        document = strategy.detail_document(
            {"name": "Lumen Vale", "power": "Arissa Lavigny-Duval", "state": "Stronghold"}, RULES, discord_samples_now()
        )
        assert sheet.render_text(document).splitlines()[1] == "Powerplay : Défendu d'Arissa Lavigny-Duval"
    finally:
        terms.install("fr")


def candidates_context(row: dict[str, Any]) -> str:
    from emerit.candidates import context_text

    return context_text(row)


def candidates_reference(row: dict[str, Any]) -> str:
    from emerit.candidates import rate_reference_text

    return str(rate_reference_text(row))


def discord_samples_now() -> Any:
    from datetime import UTC, datetime

    return datetime(2026, 10, 1, 12, tzinfo=UTC)


# --- 5. les couches de message passent leur langue ------------------------------------------------------------------

MESSAGE_LAYERS = ("share.py", "alerts.py", "strategy.py", "tracking.py", "contribution.py")
# fonction -> nombre d'arguments positionnels qui comprend la langue (ou le mot-clé `lang`)
LANG_ARGUMENTS = {
    "term": 3,
    "other": 3,
    "tip": 3,
    "carrier_text": 3,
    "carrier_pays_text": 3,
    "kind_word": 2,
    "state_label": 2,
    "states_label": 2,
    "systems_text": 4,
    "where_text": 3,
    "marked_term": 3,
    "marked_state": 2,
    "marked_states": 2,
}
# ce qu'une couche de message peut prendre à la fiche : sa structure, et le marquage des termes, qui prend sa langue
SHEET_ALLOWED = {"Document", "Fact", "Section", "Table", "marked_term", "marked_state", "marked_states"}


def _is_none(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _calls_without_lang(path: Path) -> list[str]:
    """Les appels de terme d'une couche de message sans langue, ou avec une langue vide (`None` suit le réglage
    personnel : il fuirait dans Discord), et ce qu'elle importe de la fenêtre ou de la fiche."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module.startswith("emerit.app"):
                out.append(f"{path.name}:{node.lineno} import {node.module}")
            elif node.module == "emerit.sheet":
                out.extend(
                    f"{path.name}:{node.lineno} import sheet.{a.name}"
                    for a in node.names
                    if a.name not in SHEET_ALLOWED
                )
        if isinstance(node, ast.ImportFrom) and node.module == "emerit" and any(a.name == "app" for a in node.names):
            out.append(f"{path.name}:{node.lineno} import emerit.app")
        if not isinstance(node, ast.Call):
            continue
        name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
        if isinstance(node.func, ast.Attribute) and name in ("term", "other", "tip"):
            if not (isinstance(node.func.value, ast.Name) and node.func.value.id == "terms"):
                continue  # une autre méthode du même nom
        needed = LANG_ARGUMENTS.get(name or "")
        if needed is None:
            continue
        keyword = next((k for k in node.keywords if k.arg == "lang"), None)
        given = node.args[needed - 1] if len(node.args) >= needed else (keyword.value if keyword else None)
        if given is None:
            out.append(f"{path.name}:{node.lineno} {name}")
        elif _is_none(given):
            out.append(f"{path.name}:{node.lineno} {name} lang=None")
    return out


def test_the_layers_that_compose_a_message_always_pass_their_language(tmp_path: Path) -> None:
    calls = 0
    for name in MESSAGE_LAYERS:
        path = SRC / name
        assert _calls_without_lang(path) == []
        calls += sum(
            1
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(node, ast.Call)
            and (node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", ""))
            in (*LANG_ARGUMENTS, "Term")
        )
    assert calls >= 30  # le test voit bien les appels (strategy et share en font l'essentiel)
    # le contrôle attrape un oubli, une langue vide et une fonction d'affichage importée
    probe = tmp_path / "probe_terms.py"
    try:
        probe.write_text(
            "from emerit import terms\nfrom emerit.app.present import penalty_level\nfrom emerit.sheet import"
            ' economy_term, marked_term\nterms.term("pp_state", "Stronghold")\nterms.tip("pp_state", "Stronghold",'
            ' None)\nmarked_term("pp_state", "Stronghold", lang=None)\nmarked_term("pp_state", "Stronghold", "fr")\n',
            encoding="utf-8",
        )
        assert _calls_without_lang(probe) == [
            "probe_terms.py:2 import emerit.app.present",
            "probe_terms.py:3 import sheet.economy_term",
            "probe_terms.py:4 term",
            "probe_terms.py:5 tip lang=None",
            "probe_terms.py:6 marked_term lang=None",
        ]
    finally:
        probe.unlink()


def test_the_personal_setting_never_reaches_discord(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Termes d'affichage anglais : les messages Discord gardent ceux du client français, octet pour octet."""
    french = discord_samples.dump(discord_samples.samples(tmp_path / "fr", monkeypatch))
    terms.install("en")
    english_display = discord_samples.dump(discord_samples.samples(tmp_path / "en", monkeypatch))
    assert english_display == french
    try:
        i18n.install("en")
        terms.install("fr")
        interface = discord_samples.dump(discord_samples.samples(tmp_path / "ui_fr", monkeypatch))
        terms.install("en")
        assert discord_samples.dump(discord_samples.samples(tmp_path / "ui_en", monkeypatch)) == interface
    finally:
        i18n.install("fr")
        terms.install("fr")


CORRECTED = (
    # gouvernements : le terme du client français (journaux), au lieu du mot d'Emerit
    ("(Empire, Patronage)", "(Empire, Société clientéliste)"),
    (", Corporatiste", ", Corporation"),
    (" (? de inoccupé)", ""),
    # C2 : le nom de ta puissance s'élide dans les cartes (`msg.Of`)
    ("éthos de Arissa", "éthos d'Arissa"),
    ("Progression de Arissa", "Progression d'Arissa"),
    ("acquisition de Arissa", "acquisition d'Arissa"),
    # C2 : jamais d'article devant un terme du jeu (avec les termes du client anglais, « une war »)
    ("un conflit serait une ", "conflit possible : "),
    (
        "Aucun Consolidé à 20 al ni Défendu à 30 al connu : sans soutien, il redevient inoccupé au tick.",
        "Aucun soutien connu, ni Consolidé à 20 al ni Défendu à 30 al : il redevient inoccupé au tick.",
    ),
)
# Ce que l'univers d'essai ne montre pas et que la même liste fermée couvre, vérifié terme par terme ci-dessous
CORRECTED_ELSEWHERE = {
    ("government", "Communism"): ("Communisme", "Communiste"),
    ("government", "Feudal"): ("Féodale", "Société féodale"),
    ("government", "Engineer"): ("Ingénieur", "Atelier"),
    ("government", "Prison"): ("Prison", "Centre de détention"),
    ("government", "Carrier"): ("Carrier", "Propriétaire privé"),
    ("government", "Megaconstruction"): ("Megaconstruction", "Mégaconstruction"),
    ("government", "None"): ("?", "Aucune"),
}
# Le conflit d'une ligne BGS « (score inconnu) », connu par l'état de la faction seulement : il s'écrivait avec l'état
# anglais mis en minuscules (« civil war »), il prend le mot d'Emerit du type de conflit, celui de toutes les autres
# phrases (« guerre civile contre … »)
CORRECTED_CONFLICTS = {
    "War": ("war", "guerre"),
    "CivilWar": ("civil war", "guerre civile"),
    "Election": ("election", "élection"),
}


def test_discord_changes_only_by_the_corrected_words(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # sur une ligne par message, clés triées : les paires de la liste se lisent telles quelles
    golden = json.dumps(
        json.loads(discord_samples.GOLDEN.read_text(encoding="utf-8")), ensure_ascii=False, sort_keys=True
    )
    for old, new in CORRECTED:
        assert old in golden, old  # chaque correction se voit dans l'image de référence
        golden = golden.replace(old, new)
    golden = json.dumps(discord_samples.with_influence_units(json.loads(golden)), ensure_ascii=False, sort_keys=True)
    now = json.dumps(discord_samples.samples(tmp_path, monkeypatch), ensure_ascii=False, sort_keys=True)
    assert now == golden
    for (family, key), (before, after) in CORRECTED_ELSEWHERE.items():
        assert terms.term(family, key, "fr") == after and before != after
    for state, (before, after) in CORRECTED_CONFLICTS.items():
        assert strategy._war_type(state) == after and before != after
    # les états BGS d'une liste restent dans l'anglais du jeu : « États : War » ne change pas
    assert '"name": "États", "value": "War"' in golden and terms.term("bgs_state", "War", "fr") == "War"
    # The historical message used a single government rule even for unrelated rivalries.
    alerts = [
        {
            "address": 1,
            "name": "Maison",
            "faction": "VALE",
            "rival": rival,
            "rival_label": rival,
            "gap": 0.02,
            "gap_before": 0.08,
            "days": 2.0,
            "level": 2,
            "controlling": True,
            "influence": 0.4,
            "rival_influence": 0.38,
            "conflict": "guerre",
        }
        for rival in ("Rivale", "Tierce")
    ]
    text = json.dumps(share.approach_alert(alerts, lang=share.FRENCH), ensure_ascii=False)
    assert text.count("À égalité, conflit possible pour le contrôle : guerre.") == 1
    assert "Corporation" not in text and "Corporatiste" not in text


@pytest.mark.parametrize("code", ["fr", "en"])
def test_grouped_forecasts_stay_with_their_own_rival(code):
    lang = i18n.lang(code, strict=True)
    base = dict(
        address=1,
        name="Maison",
        faction="VALE",
        gap=0.02,
        gap_before=0.08,
        days=2.0,
        level=2,
        controlling=True,
        influence=0.4,
        rival_influence=0.38,
    )
    pairs = [("Alpha", "war"), ("Beta", "election"), ("Gamma", "either"), ("Delta", None)]
    alerts = [dict(base, rival=name, rival_label=name, conflict=kind) for name, kind in pairs]
    (embed,) = share.approach_alert(alerts, lang=lang)["embeds"]
    lines = embed["description"].splitlines()
    war, election = (terms.term("war_type", kind, code) for kind in ("war", "election"))
    for name, kind in pairs:
        (line,) = [line for line in lines if line.startswith(f"• {name} ")]
        assert (war in line) == (kind in ("war", "either"))
        assert (election in line) == (kind in ("election", "either"))
    assert not any(war in line or election in line for line in lines if not line.startswith("•"))


# --- 6. contrôle statique -------------------------------------------------------------------------------------------

REMOVED = (
    (powerplay, "STATE_LABELS"),
    (present, "PP_STATE_WORDS"),
    (present, "pp_state_word"),
    (strategy, "state_name"),
    (strategy, "WAR_LABELS"),
    (strategy, "STATE_LABELS"),
    (bgs, "ALLEGIANCE_LABELS"),
    (bgs, "GOVERNMENT_LABELS"),
    (bgs, "allegiance_label"),
    (bgs, "government_label"),
    (share, "ALLEGIANCE_SHORT"),
    (sheet, "ECONOMY_NAMES"),
    (sheet, "SECURITY_NAMES"),
    (rules, "PENALTY_LABELS"),
    (catalog, "COMBAT_RANK_LABELS"),
    (activities, "COMBAT_RANK_LABELS"),
    (catalog, "DISPLAY_NAMES"),
    (catalog, "LONG_NAMES"),
    (catalog, "display_name"),
    (catalog, "long_name"),
    (catalog, "french_name"),
    (candidates, "RING_LABELS"),
    (candidates, "RING_CLASS_NAMES"),
    (candidates, "BODY_LABELS"),
    (candidates, "SITE_LABELS"),
    (candidates, "RES_LABELS"),
    (candidates, "ACTIVITY_WORDS"),
    (candidates, "SHORT_ACTIVITIES"),
    (sheet, "RING_CLASS_NAMES"),
    (sheet, "RESERVE_NAMES"),
    (sheet, "RES_NAMES"),
    (trials, "RES_LABELS"),
    (rules, "BODY_CLASS_LABELS"),
    (loops, "EFFECT_WORDS"),
    (score, "ACTIVITY_LABELS"),
    (present, "EFFECT_WORDS"),
    (present, "SHORT_ACTIVITIES"),
    (present, "RES_NOTE_ITEMS"),
    (present, "_ring_class_name"),
    # relecture de B2 : la table des noms affichés des sources, doublon des alias des termes
    (catalog, "DISPLAY_NAME_SYMBOLS"),
)
# les seules tables d'une clé du jeu de ces familles vers autre chose qu'un mot affiché : les codes des colonnes (S, M,
# H, VH) ; les méthodes de minage, vocabulaire d'Emerit hors réglage, dont trois clés croisent celles des outils
# (laser, abrasion, sous-surface) ; des clés vers d'autres clés du code (genres de remise, familles de débit) ; les
# genres de remise de l'écran Règles, mots d'Emerit
ALLOWED_TABLES = {
    "PENALTY_SHORT",
    "METHOD_LABELS",
    "FAMILY_OF_METHOD",
    "HANDIN_OF_ACTIVITY",
    "ACTION_ACTIVITIES",
    "HANDIN_LABELS",
}


def test_the_removed_tables_are_gone() -> None:
    from emerit.app import track_view

    for module, name in REMOVED:
        assert not hasattr(module, name), f"{module.__name__}.{name}"
    assert not hasattr(track_view, "state_label") and not hasattr(track_view, "SIDE_WORDS")
    assert not hasattr(contribution, "PP_LABELS") or set(contribution.PP_LABELS) == {
        "salvage",
        "assignment",
        "operation",
        "other",
    }


def _tables(tree: ast.AST) -> list[tuple[str | None, ast.Dict]]:
    """Les dictionnaires littéraux d'un module, avec le nom auquel chacun est affecté (None sinon)."""
    named: dict[int, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign | ast.AnnAssign) and isinstance(node.value, ast.Dict):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    named[id(node.value)] = target.id
    return [(named.get(id(node)), node) for node in ast.walk(tree) if isinstance(node, ast.Dict)]


def test_no_new_table_from_a_game_key_to_a_word_outside_the_terms_file() -> None:
    families = {family: set(terms.keys(family)) for family in terms.families() if family != "penalty_name"}
    found = []
    for path in sorted(SRC.rglob("*.py")):
        for name, node in _tables(ast.parse(path.read_text(encoding="utf-8"))):
            if name in ALLOWED_TABLES:
                continue
            keys = [k.value for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)]
            words = [v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str)]
            for family, known in families.items():
                hits = [k for k in keys if k in known]
                # une table de clés vers des clés (`LOWER_STATE`) n'est pas une table de mots, ni une table dont
                # quelques clés ressemblent par hasard à celles d'une famille (« low », « high »)
                mostly = len(hits) >= 0.6 * len(keys)
                if len(hits) >= 2 and mostly and len([w for w in words if w not in known]) >= 2:
                    found.append(f"{path.relative_to(SRC).as_posix()}:{node.lineno} {name} {family} {hits[:3]}")
    assert found == []
    # le contrôle attrape une table remise
    probe = ast.parse('STATE_WORDS = {"Exploited": "Exploité", "Fortified": "Fortifié"}')
    assert [name for name, _node in _tables(probe)] == ["STATE_WORDS"]


def test_the_message_layers_keep_the_french_client_terms() -> None:
    """Keep canonical message terms explicit while allowing the separate UI-language opt-in."""
    from inspect import Parameter, signature
    from typing import get_type_hints

    assert strategy.TERMS == share.TERMS == "fr"
    for owner in (bgs._no_state, bgs.state_label, bgs.states_label):
        parameters, hints = signature(owner).parameters, get_type_hints(owner)
        assert parameters["lang"].kind is Parameter.POSITIONAL_OR_KEYWORD
        assert parameters["lang"].default is Parameter.empty
        assert hints["lang"] == str | None and hints["return"] is str
        assert parameters["ui_lang"].kind is Parameter.KEYWORD_ONLY
        assert parameters["ui_lang"].default is None
        assert hints["ui_lang"] == i18n.Lang | None
    old_ui, old_terms = i18n.current(), terms.current()
    try:
        i18n.install("en")
        terms.install("en")
        assert bgs.state_label("Boom", strategy.TERMS) == terms.term("bgs_state", "Boom", "fr")
        assert bgs.state_label("None", share.TERMS) == "aucun état"
    finally:
        i18n.install(old_ui)
        terms.install(old_terms)


def test_the_command_line_reads_the_stored_choice_and_speaks_french_otherwise(settings: Settings) -> None:
    from emerit.cli import install_terms
    from emerit.collector import prepare_database
    from emerit.storage import db, repo

    assert install_terms(settings) == "fr"  # aucune base : le français de la ligne de commande
    prepare_database(settings)
    assert install_terms(settings) == "fr"
    conn = db.connect(settings.db_path)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, f"ui:{terms.SETTING_KEY}", "en")
    conn.execute("COMMIT")
    conn.close()
    assert install_terms(settings) == "en" and terms.term("penalty_level", "very_high") == "Very High"


def test_the_engine_refuses_an_unknown_choice_and_forgets_on_none(settings: Settings) -> None:
    from emerit.app.engine import AppEngine
    from emerit.collector import prepare_database

    prepare_database(settings)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    events: list[tuple[str, dict[str, Any]]] = []
    engine.subscribe(lambda kind, payload: events.append((kind, payload)))
    with pytest.raises(ValueError):
        engine.set_game_terms("klingon")
    assert engine.set_game_terms("en") == "en" and engine.game_terms() == "en"
    assert events[-1] == ("terms", {"choice": "en", "terms": "en"})
    assert engine.set_game_terms(None) == "fr" and engine.game_terms() is None  # l'interface est française
    assert engine.apply_game_terms() == "fr"


def test_the_rules_screen_shows_the_game_terms_on_hover(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """Lot C : les termes du jeu de l'écran Règles disent, au survol, le mot de l'autre client (décision 3, promise et
    pas posée : le document les marquait, l'écran ne les montrait pas)."""
    pytest.importorskip("PySide6")
    from PySide6.QtGui import QTextCursor
    from PySide6.QtWidgets import QApplication

    from emerit.app import fit

    window = _window(settings, monkeypatch)
    try:
        window.show()
        window.tabs.setCurrentWidget(window.rules_page)
        QApplication.processEvents()
        assert window._rules_received is not None
        view = window.rules_view
        assert view.property("text_tips") is True and view.findChild(fit.TextTips) is not None
        document = view.document()
        cursor = QTextCursor(document)
        marked: list[str] = []
        for position in range(document.characterCount() - 1):
            cursor.setPosition(position)
            cursor.movePosition(QTextCursor.MoveOperation.NextCharacter, QTextCursor.MoveMode.KeepAnchor)
            tip = cursor.charFormat().toolTip()
            if tip and (not marked or marked[-1] != tip):
                marked.append(tip)
        assert marked, "aucun terme du jeu marqué dans l'écran Règles"
        assert all("client" in tip for tip in marked)  # « client anglais : … » : l'infobulle d'un terme du jeu
    finally:
        window.timer.stop()
        window.close()
