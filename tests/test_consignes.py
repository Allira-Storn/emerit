# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Les consignes et les chiffres des cartes dans la fiche : « Quoi faire » ouvre sur les consignes de Stratégie pour le système, lues aux cartes du dernier tableau de bord,
quel que soit son âge, qu'il dit ; sans carte, pourquoi ; « Powerplay et BGS » et `emerit strategy show` portent les
« Chiffres » de chaque carte. Le tableau de bord se demande une fois s'il manque, puis après une tâche Powerplay ou
d'historique, jamais à l'horloge."""

from __future__ import annotations

from copy import deepcopy
from datetime import timedelta
from typing import Any

import pytest

from emerit import i18n, sheet, strategy
from emerit.app import present, units
from emerit.config import Settings
from emerit.powerplay import iso_utc
from tests.test_candidates import RULES
from tests.test_here_screen import _follow, window  # noqa: F401
from tests.test_strategy import FRAGILE, HOME, _history, _prefs, _universe
from tests.test_strategy import NOW as STRATEGY_NOW


def _view_and_detail(settings: Settings, address: int) -> tuple[dict[str, Any], dict[str, Any]]:
    conn = _universe(settings)
    try:
        _history(conn)
        prefs = _prefs(conn)
        view = strategy.build(conn, RULES, prefs, STRATEGY_NOW)
        detail = strategy.detail(conn, RULES, prefs, address, STRATEGY_NOW, view=view)
    finally:
        conn.close()
    assert detail is not None
    return view, detail


def test_the_consignes_are_the_cards_of_the_last_dashboard(settings: Settings) -> None:
    view, _detail = _view_and_detail(settings, FRAGILE)
    cards = present.dashboard_cards(view, FRAGILE)
    assert cards and all(card["address"] == FRAGILE for card in cards)
    later = STRATEGY_NOW + timedelta(minutes=12)
    doc = present.consignes_document(view, FRAGILE, later)
    assert doc.kind == "cards" and [s.key for s in doc.sections] == [f"card:{card['key']}" for card in cards]
    first = doc.sections[0]
    assert first.title.endswith(" — " + strategy.SEVERITY_LABELS[cards[0]["severity"]].lower())
    # quel que soit son âge, le tableau de bord le dit
    assert ("note", "Consignes du tableau de bord de Stratégie, calculé il y a 12 min.") in doc.sections[-1].blocks
    # les mêmes sections que la fiche Stratégie, en français
    assert [s.title for s in doc.sections] == [
        s.title for s in strategy.card_sections(cards, units.control_units(i18n.lang("fr")))
    ]


def test_the_consignes_speak_the_interface_language(settings: Settings) -> None:
    view, _detail = _view_and_detail(settings, FRAGILE)
    french = present.consignes_document(view, FRAGILE, STRATEGY_NOW)
    i18n.install("en")
    try:
        english = present.consignes_document(view, FRAGILE, STRATEGY_NOW)
    finally:
        i18n.install("fr")
    assert [s.key for s in english.sections] == [s.key for s in french.sections]
    assert english.sections[0].title != french.sections[0].title  # la carte, comme à l'écran Stratégie
    assert ("strong", "What to do") in [b for s in english.sections for b in s.blocks] or not any(
        ("strong", "Que faire") in s.blocks for s in french.sections
    )


@pytest.mark.parametrize("code,unit", [("fr", "PC"), ("en", "CP")])
def test_instructions_label_control_points_without_changing_the_public_card(
    settings: Settings, code: str, unit: str
) -> None:
    view, _detail = _view_and_detail(settings, FRAGILE)
    cards = present.dashboard_cards(view, FRAGILE)
    lang = i18n.lang(code)
    public_before = strategy.card_sections(cards, lang, code)
    doc = present.consignes_document(view, FRAGILE, STRATEGY_NOW, lang=lang, terms_code=code)
    assert f" {unit}" in sheet.render_text(doc)
    assert strategy.card_sections(cards, lang, code) == public_before


@pytest.mark.parametrize("code,expected", [("fr", "en cours"), ("en", "under way")])
def test_conflict_status_uses_its_own_language_context(settings: Settings, code: str, expected: str) -> None:
    _view, detail = _view_and_detail(settings, HOME)
    detail["conflicts"] = [
        {
            "war_type": "war",
            "status": "active",
            "faction1": "Unit A",
            "faction2": "Unit B",
            "won_days1": 1,
            "won_days2": 2,
        }
    ]
    doc = strategy.detail_document(detail, RULES, STRATEGY_NOW, lang=i18n.lang(code), terms_code=code)
    section = next(section for section in doc.sections if section.key == "conflicts")
    assert expected in sheet.render_text(sheet.Document("", "", [], [section]))
    assert i18n.lang("en").tr("en cours") == "running"


def test_without_a_card_the_sheet_says_why(settings: Settings) -> None:
    view, _detail = _view_and_detail(settings, FRAGILE)
    doc = present.consignes_document({**view, "radius_ly": 120.0}, 999_999, STRATEGY_NOW)
    assert [s.key for s in doc.sections] == ["card:none"]
    text = sheet.plain(str(doc.sections[0].blocks[0][1]))
    assert text.startswith("Aucune consigne de Stratégie pour ce système : rien à y défendre ni à y attaquer")
    assert "hors du rayon de l'écran Stratégie (120 AL)" in text
    waiting = present.consignes_document(None, FRAGILE, STRATEGY_NOW)
    assert waiting.sections[0].blocks == [("note", present.NO_DASHBOARD_WORDS)]


def test_the_figures_of_each_card_go_to_powerplay_and_to_the_terminal(settings: Settings) -> None:
    view, detail = _view_and_detail(settings, HOME)
    doc = detail["document"]
    figures = [s for s in doc.sections if s.key.startswith("metrics:")]
    with_metrics = [card for card in detail.get("cards") or [] if card.get("metrics")]
    assert figures and len(figures) == len(with_metrics)
    assert all(sheet.facet_of(doc, s.key) == "powerplay" for s in figures)
    assert figures[0].title.startswith("Chiffres : ") and figures[0].blocks[0][1].columns == ("Chiffre", "Valeur")
    # `emerit strategy show` les écrit (le texte de la fiche)
    text = sheet.render_text(doc)
    assert "Chiffres : " in text
    facets = present.here_facets({"strategy": doc, "cards": present.consignes_document(view, HOME, STRATEGY_NOW)})
    assert [s.key for s in facets["powerplay"].sections][: len(figures)] == [s.key for s in figures]
    assert facets["todo"].sections[0].key.startswith("card:")
    # les sections de cartes de la fiche Stratégie ne viennent pas en double : « Quoi faire » lit le tableau de bord
    assert not any(s.key.startswith("card:") for s in facets["powerplay"].sections)
    summary = present.facet_summary(facets["powerplay"], "powerplay")
    assert summary and summary[0] == (figures[0].key, "Chiffres")


# --- la fenêtre, hors écran -----------------------------------------------------------------------------------------


def test_the_sheet_asks_for_a_missing_dashboard_once(window: Any, monkeypatch: Any) -> None:  # noqa: F811
    asked: list[bool] = []
    monkeypatch.setattr(
        window.strategy_page, "refresh", lambda *, force, dashboard_only: asked.append(force and dashboard_only)
    )
    window.tabs.setCurrentWidget(window.here)
    _follow(window, 1700, "Twin")
    assert asked == [True]  # aucun tableau de bord dans la session : une demande
    window.consulted.refresh_guide()
    assert asked == [True]  # jamais à l'horloge
    window.consulted.dashboard_stale()  # une tâche Powerplay a fini : une fois de plus
    assert asked == [True, True]
    todo = window.consulted.facet_text("todo")
    assert "Le tableau de bord de Stratégie se calcule" in todo


def test_a_new_dashboard_brings_its_consignes(window: Any, settings: Settings, monkeypatch: Any) -> None:  # noqa: F811
    window.tabs.setCurrentWidget(window.here)
    _follow(window, 1700, "Twin")
    card = {
        "key": "pp:1700",
        "address": 1700,
        "name": "Twin",
        "severity": "élevée",
        "headline": "Twin déstabilisé : à défendre avant le tick",
        "reasons": [],
        "actions": ["Renforce Twin avant jeudi"],
        "warnings": [],
        "metrics": [],
    }
    view = {"sections": [{"key": "defend_now", "cards": [card]}], "generated_at": iso_utc(STRATEGY_NOW)}
    from emerit.app import engine as engine_module

    def build(*_args: Any, selection: Any, **_kwargs: Any) -> dict[str, Any]:
        return {**deepcopy(view), "market_selection_stamp": selection.stamp}

    with monkeypatch.context() as patched:
        patched.setattr(engine_module.strategy_engine, "build", build)
        received = window.engine.strategy()
    stamp = received["market_selection_stamp"]
    assert window._receive_market_selection_stamp(stamp)
    independent = window.engine.independent_strategy_view(stamp)
    assert independent is not None and independent["sections"] == view["sections"]
    assert (
        independent["ranking_state"] == "unavailable" and independent["ranking_epoch"] == window.engine.ranking_epoch()
    )
    assert window.engine.independent_strategy_view("unmatched synthetic stamp") is None
    with monkeypatch.context() as revoked:
        revoked.setattr(window.engine, "_ranking_epoch", independent["ranking_epoch"] + "-revoked")
        assert window.engine.independent_strategy_view(stamp) is None
    window.strategy_page.view = received
    window.consulted.dashboard_changed()
    todo = window.consulted.facet_text("todo")
    assert todo.startswith("Consignes") and "Twin déstabilisé : à défendre avant le tick — élevée" in todo
    assert "Renforce Twin avant jeudi" in todo
