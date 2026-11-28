# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""A captured document language does not depend on the global UI language."""

from __future__ import annotations

import pytest

from emerit import activity_scenarios, i18n, local_activity_present, sheet, terms
from emerit.app import present
from emerit.rules import load_rules
from tests.test_rare_local import conditions, derive, route


def facts():
    rare = derive(route(), current=conditions())
    combat = {
        "activity_key": "powerplay_cz",
        "current_estimate": {"value": 0},
        "historical_reference": {"value": 200, "context": {"team_state": "unknown"}},
        "sample": {"complete_count": 2, "partial_count": 0, "last_at": "2026-10-08T12:00:00Z"},
    }
    native = [rare, combat]
    candidate = {"pp_activity": "undermining", "controlling_power": "Edmund Mahon", "powerplay_state": "Exploited"}
    evaluations = activity_scenarios.evaluation_packet(
        native, candidate=candidate, rules=load_rules(), at="2026-10-08T12:00:00Z", context=("synthetic",)
    )
    return native, evaluations


@pytest.mark.parametrize(
    ("global_code", "document_code", "expected_heading", "expected_column", "expected_veto", "expected_history"),
    [
        ("fr", "en", "Activities here, by merits/h", "Activity", "No current recommendation", "Historical reference"),
        ("en", "fr", "Activités ici, par mérites/h", "Activité", "Aucune proposition actuelle", "Repère historique"),
    ],
)
def test_explicit_document_language_transports_complete_local_rows(
    global_code, document_code, expected_heading, expected_column, expected_veto, expected_history
):
    previous_language, previous_terms = i18n.current(), terms.current()
    try:
        i18n.install(global_code)
        terms.install(global_code)
        native, evaluations = facts()
        section = present.activities_section({}, local=native, evaluations=evaluations, lang=i18n.lang(document_code))
        assert section.title == expected_heading
        table = next(item for kind, item in section.blocks if kind == "table")
        captured = i18n.lang(document_code)
        assert table.columns == tuple(
            captured.tr(text)
            for text in ("Activité", "Lecture (mérites/h)", "Nature et effort", "Conditions et origine du chiffre")
        )
        assert table.columns[0] == expected_column
        assert (
            "note",
            captured.tr("Les repères personnels restent locaux : ils ne changent pas le classement ni le bandeau."),
        ) in section.blocks
        assert (
            "strong",
            captured.tr("Évaluations locales et repères personnels — hors classement"),
        ) in section.blocks
        assert table.rows[0][1] == expected_veto
        assert expected_history in table.rows[0][3]
        assert (
            i18n.lang(document_code).tr(
                "La règle ne prévoit pas de mérites pour cette activité dans cet état Powerplay."
            )
            in table.rows[0][3]
        )
        assert i18n.current() == global_code and terms.current() == global_code
    finally:
        i18n.install(previous_language)
        terms.install(previous_terms)


@pytest.mark.parametrize("language", ["fr", "en"])
def test_default_rows_match_explicit_language_when_contexts_agree(language):
    previous_language, previous_terms = i18n.current(), terms.current()
    try:
        i18n.install(language)
        terms.install(language)
        native, evaluations = facts()
        assert local_activity_present.rows(native, evaluations=evaluations) == local_activity_present.rows(
            native, evaluations=evaluations, lang=i18n.lang(language), terms_code=language
        )
    finally:
        i18n.install(previous_language)
        terms.install(previous_terms)


def test_game_terms_language_can_differ_from_captured_interface_language():
    previous_language, previous_terms = i18n.current(), terms.current()
    try:
        i18n.install("fr")
        terms.install("fr")
        native, evaluations = facts()
        row = local_activity_present.rows(native, evaluations=evaluations, lang=i18n.lang("en"), terms_code="fr")[0]
        assert row[0] == sheet.marked_term("activity", "sell_rare_goods", "fr")
        assert row[1] == "No current recommendation"
        assert i18n.current() == "fr" and terms.current() == "fr"
    finally:
        i18n.install(previous_language)
        terms.install(previous_terms)
