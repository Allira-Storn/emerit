# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""The captured scenario detail owns its language, terms and retained evidence."""

from __future__ import annotations

from copy import deepcopy

import pytest

from emerit import activity_scenario_present, i18n, rare_circuit_present, sheet, terms
from emerit.app import present
from emerit.rules import load_rules

AT = "2026-10-08T12:34:00Z"


def evaluations():
    rare = {
        "activity_key": "sell_rare_goods",
        "computed_at": AT,
        "conditions": {"status": "blocked", "rare_eligibility": "ineligible", "reason_codes": ["effect_ineligible"]},
        "automatic": {
            "merits_per_hour": 999,
            "personal_reference": {
                "ship": "python",
                "ship_id": 17,
                "first_at": AT,
                "last_at": AT,
                "quantity": 42,
            },
            "plan": {"proposals": [{"origin_system": "STALE-ORIGIN", "profit_credits": 999}]},
        },
    }
    combat = {
        "activity_key": "powerplay_cz",
        "computed_at": AT,
        "conditions": {"status": "verify", "reason_codes": [], "equipment_at": AT},
        "automatic": {
            "merits_per_hour": None,
            "equipment_at": AT,
            "reward_reference": {
                "reward_events_per_hour": 12.5,
                "reward_event_count": 2,
                "reward_event_ids": [45, 46],
                "observed_at": AT,
                "loadout_ref": {"event_id": 44},
                "duration": {"seconds": 600, "complete_count": 2, "zero_reward_count": 0, "intervals": []},
                "coverage": {"complete": True},
            },
            "effort_reference": {
                "elapsed_seconds": 1200,
                "in_zone_seconds": 600,
                "observed_at": AT,
                "start_event_id": 40,
                "end_event_id": 50,
                "started_at": AT,
                "ended_at": AT,
            },
        },
    }
    agent = {
        "activity_key": "power_kills",
        "computed_at": AT,
        "conditions": {"status": "verify", "reason_codes": [], "equipment_at": AT},
        "automatic": {
            "plan": {
                "unit_at": AT,
                "coverage": {"samples": 1},
                "ranks": [{"rank": "Elite", "merits": 50, "measured_rank": True}],
                "unit_sources": [{"event_id": 5, "at": AT, "rank": "Elite", "merits": 50}],
            }
        },
        "scenario": {
            "conditions": {"status": "verify", "reason_codes": []},
            "quantity": 3,
            "assumed_gain": 10,
            "total_seconds": 600,
            "assumed_lot_merits": 30,
            "arithmetic_merits_per_hour": 180,
            "gain_basis": "action",
        },
    }
    return [rare, combat, agent]


@pytest.mark.parametrize(("global_ui", "captured_ui"), [("fr", "en"), ("en", "fr")])
def test_all_scenario_details_and_html_use_captured_context(global_ui, captured_ui):
    old_language, old_terms = i18n.current(), terms.current()
    try:
        data = evaluations()
        before = deepcopy(data)
        game_terms = "fr" if captured_ui == "en" else "en"
        i18n.install(captured_ui)
        terms.install(game_terms)
        control = activity_scenario_present.details(data)
        i18n.install(global_ui)
        terms.install("en" if game_terms == "fr" else "fr")
        language = i18n.lang(captured_ui)
        actual = activity_scenario_present.details(data, lang=language, terms_code=game_terms)
        assert actual == control
        document = sheet.Document("Synthetic", "", [], actual)
        assert sheet.render_html_doc(document, lang=language) == sheet.render_html_doc(
            sheet.Document("Synthetic", "", [], control), lang=language
        )
        text = sheet.render_text(document)
        assert "STALE-ORIGIN" not in text
        assert ("historical reference" if captured_ui == "en" else "repère historique") in text.casefold()
        assert "notifications" in text.lower()
        assert "45" in text and "46" in text
        assert data == before and i18n.current() == global_ui
        assert terms.current() != game_terms

        shown = present.synthesis(
            {"local_activity_evaluations": data}, None, load_rules(), lang=language, terms_code=game_terms
        )
        assert sheet.section_by_key(shown, activity_scenario_present.DETAIL_KEY) == control[0]
    finally:
        i18n.install(old_language)
        terms.install(old_terms)


@pytest.mark.parametrize("status", ["ineligible", "unknown", "eligible"])
def test_stale_rare_plan_is_hidden_until_current_eligibility_is_positive(status):
    item = deepcopy(evaluations()[0])
    item["conditions"] = {
        "status": "blocked" if status == "ineligible" else "verify",
        "rare_eligibility": status,
        "reason_codes": [],
    }
    sections = activity_scenario_present.details([item])
    text = sheet.render_text(sheet.Document("Synthetic", "", [], sections))
    assert ("STALE-ORIGIN" in text) is (status == "eligible")
    if status != "eligible":
        assert "Python" in text
    assert item["automatic"]["personal_reference"]["ship"] == "python"


@pytest.mark.parametrize(("global_ui", "captured_ui"), [("fr", "en"), ("en", "fr")])
def test_empty_plan_summary_uses_explicit_language_without_global_mutation(global_ui, captured_ui):
    old_language = i18n.current()
    try:
        i18n.install(global_ui)
        plan = {"reasons": ["rare_activity_eligibility_unknown"], "status": "unknown"}
        message = rare_circuit_present.empty_summary(plan, lang=i18n.lang(captured_ui))
        assert message == i18n.lang(captured_ui).tr("L'éligibilité de cette activité reste inconnue.")
        assert i18n.current() == global_ui
    finally:
        i18n.install(old_language)
