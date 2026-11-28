# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Rare advice must not turn absent or conflicting Powerplay facts into a route."""

from __future__ import annotations

from copy import deepcopy

import pytest

from emerit import (
    activity_scenario_present,
    activity_scenarios,
    local_activity_present,
    rare_circuit_present,
    rare_eligibility,
    ship_activity_estimates,
)
from emerit.rules import load_rules
from tests.test_rare_local import conditions, derive, route
from tests.test_rare_ship_plan import fixture, run

RULE = load_rules().activities["sell_rare_goods"]
OWN = "Arissa Lavigny-Duval"
OTHER = "Edmund Mahon"


@pytest.mark.parametrize(
    ("effect", "state", "present", "expected"),
    [
        ("reinforcement", "Fortified", None, "eligible"),
        ("undermining", "Exploited", None, "ineligible"),
        ("acquisition", "Unoccupied", True, "eligible"),
        ("acquisition", "Unoccupied", False, "ineligible"),
        ("acquisition", "Unoccupied", None, "unknown"),
        (None, None, None, "unknown"),
        (None, "Unoccupied", True, "unknown"),
    ],
)
def test_rule_matrix(effect, state, present, expected):
    assert rare_eligibility.decision(RULE, effect, OTHER, state=state, acquisition_power_present=present)[0] == expected


def test_absent_rule_and_power_observations_stay_unknown():
    assert rare_eligibility.decision(None, "reinforcement", OWN)[0] == "unknown"
    assert rare_eligibility.acquisition_presence("Unoccupied", OWN, None) is None
    assert rare_eligibility.acquisition_presence("Unoccupied", OWN, "[]") is None
    assert rare_eligibility.acquisition_presence("Unoccupied", OWN, '["Arissa Lavigny-Duval"]') is True
    assert rare_eligibility.acquisition_presence("Unoccupied", OWN, '["Edmund Mahon"]') is False
    assert rare_eligibility.acquisition_presence("Unoccupied", " ", '["Edmund Mahon"]') is None
    assert rare_eligibility.acquisition_presence("Fortified", OWN, '["Edmund Mahon"]') is None


@pytest.mark.parametrize(
    ("candidate", "status"),
    [
        ({"pp_activity": "reinforcement", "controlling_power": OWN}, "eligible"),
        ({"pp_activity": "undermining", "controlling_power": OTHER}, "ineligible"),
        ({"pp_activity": None}, "unknown"),
        ({"pp_activity": "acquisition", "powerplay_state": "Unoccupied"}, "unknown"),
        (
            {"pp_activity": "acquisition", "powerplay_state": "Unoccupied", "rare_acquisition_power_present": False},
            "ineligible",
        ),
        (
            {"pp_activity": "acquisition", "powerplay_state": "Unoccupied", "rare_acquisition_power_present": True},
            "eligible",
        ),
    ],
)
def test_market_plan_admits_only_positive_eligibility(conn, candidate, status):
    fixture(conn)
    result = run(conn, candidate=candidate)
    if status == "eligible":
        assert result["proposals"]
    else:
        assert result["status"] == status and result["proposals"] == []
        assert "buyers" not in result["coverage"] and "origins" not in result["coverage"]
        assert "Parcours des marchés non établi" in " ".join(rare_circuit_present.coverage_lines(result, returned=0))


def test_historical_rate_survives_unknown_and_incompatible_but_is_not_current():
    original = route()
    for effect in (None, "undermining"):
        data = derive(original, current=conditions(effect=effect))
        assert data["groups"][0]["observed_merits_per_hour"] == 960
        assert data["proposal"]["merits_per_hour"] is None
        row = local_activity_present._rare_row(data)
        assert row[1] == "Aucune proposition actuelle"
        assert "Repère historique" in row[3]
    assert derive(original, current=conditions())["proposal"]["merits_per_hour"] == 960


def test_conflicting_candidate_suppresses_current_rate_plan_and_scenario():
    native = derive(route(), current=conditions())
    candidate = {"pp_activity": "undermining", "controlling_power": OTHER, "powerplay_state": "Exploited"}
    packet = activity_scenarios.evaluation_packet(
        [native], candidate=candidate, rules=load_rules(), at="2026-10-08T12:00:00Z", context=("synthetic",)
    )
    item = packet[0]
    assert item["conditions"]["rare_eligibility"] == "ineligible"
    assert item["conditions"]["status"] == "blocked"
    old = deepcopy(native)
    old["proposal"]["merits_per_hour"] = 999
    automatic = ship_activity_estimates.automatic_evaluations(
        [item],
        [old],
        {"selected": {"status": "received"}},
        plans={"sell_rare_goods": {"proposals": [{"profit_credits": 1}]}},
    )[0]
    assert automatic["automatic"]["merits_per_hour"] is None
    assert automatic["automatic"]["plan"] is None
    scenario = activity_scenarios.calculate(
        "sell_rare_goods", quantity=10, assumed_gain=90, total_seconds=900, evaluation=item, entered_at="synthetic"
    )
    assert scenario["arithmetic_merits_per_hour"] == 360
    assert scenario["proposed_merits_per_hour"] is None
    automatic["scenario"] = scenario
    assert activity_scenario_present.summary(automatic)[0] == "Aucune proposition actuelle"

    from emerit import i18n

    previous_language = i18n.current()
    try:
        for language in ("fr", "en"):
            i18n.install(language)
            row = local_activity_present.rows([old, {"activity_key": "powerplay_cz"}], evaluations=[automatic])[0]
            assert row[1] == i18n.tr("Aucune proposition actuelle")
            assert i18n.tr("La règle ne prévoit pas de mérites pour cette activité dans cet état Powerplay.") in row[3]
            assert i18n.tr("Repère historique") in row[3]
            assert i18n.tr("Estimation conditionnelle") not in row[3]
            assert i18n.tr("Confirme un lot rare acheté hors de ce système et hors carrier.") not in row[3]
            assert i18n.tr("Disponibilité à l'achat à confirmer ; le stock n'est pas garanti.") not in row[3]
            assert "960" not in row[1] and "999" not in row[1]
    finally:
        i18n.install(previous_language)


def test_unknown_candidate_and_local_context_do_not_promote_a_stale_rate():
    native = derive(route(), current=conditions())
    item = activity_scenarios.evaluation_packet(
        [native], candidate={}, rules=load_rules(), at="2026-10-08T12:00:00Z", context=("synthetic",)
    )[0]
    assert item["conditions"]["rare_eligibility"] == "unknown"
    scenario = activity_scenarios.calculate(
        "sell_rare_goods", quantity=10, assumed_gain=90, total_seconds=900, evaluation=item, entered_at="synthetic"
    )
    assert scenario["arithmetic_merits_per_hour"] == 360
    assert scenario["proposed_merits_per_hour"] is None
    assert activity_scenario_present.summary({**item, "scenario": scenario})[0] == "Aucune proposition actuelle"


def test_english_unknown_is_not_presented_as_zero_offers():
    from emerit import i18n, sheet

    previous = i18n.current()
    try:
        i18n.install("en")
        plan = {"status": "unknown", "reasons": ["rare_activity_eligibility_unknown"], "proposals": []}
        summary = rare_circuit_present.empty_summary(plan)
        assert "eligibility" in summary.casefold() and "unknown" in summary.casefold()
        section = sheet.Section("Synthetic")
        activity_scenario_present._plan_details("sell_rare_goods", plan, section)
        text = sheet.render_text(sheet.Document("Synthetic", "", [], sections=[section]))
        assert summary in text
        assert "no rare offers" not in text.casefold()
    finally:
        i18n.install(previous)


@pytest.mark.parametrize("language", ["fr", "en"])
def test_eligible_without_reference_never_invents_a_historical_source(language):
    from emerit import i18n

    previous = i18n.current()
    try:
        i18n.install(language)
        item = {
            "activity_key": "sell_rare_goods",
            "rare_plan_owner": "native_circuit",
            "conditions": {"status": "verify", "rare_eligibility": "eligible"},
            "automatic": {},
        }
        figure, source, _decision = activity_scenario_present.summary(item)
        assert figure == i18n.tr("Cadence inconnue")
        assert source == i18n.tr("Évaluation des conditions")
    finally:
        i18n.install(previous)
