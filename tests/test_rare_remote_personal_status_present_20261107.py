# SPDX-License-Identifier: GPL-3.0-or-later
"""Received personal-read coverage stays distinct in the rare proposal."""

from copy import deepcopy

import pytest

from emerit import activity_scenario_present, i18n
from tests.test_rare_remote_present import remote_evaluation


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize(
    ("coverage", "french", "english"),
    [
        (
            {"complete": False, "examined": 0, "reasons": ["personal_read_failed"]},
            "Mesures personnelles indisponibles pour cette recherche.",
            "Personal measurements are unavailable for this search.",
        ),
        (
            {"complete": False, "examined": 0, "reasons": ["personal_derivation_pending"]},
            "Mesures personnelles en attente de mise à jour.",
            "Personal measurements are awaiting an update.",
        ),
        (
            {"complete": False, "examined": 0, "reasons": ["personal_deadline"]},
            "Lecture des mesures personnelles limitée par le délai.",
            "Personal measurement reading was limited by the time budget.",
        ),
        (
            {"complete": False, "examined": 1, "reasons": ["event_limit"]},
            "Couverture des mesures personnelles incomplète.",
            "Personal measurement coverage is incomplete.",
        ),
        (
            {"complete": True, "examined": 1, "reasons": []},
            "Aucun repère personnel compatible reçu pour cette proposition.",
            "No compatible personal reference was received for this proposal.",
        ),
    ],
)
def test_personal_coverage_is_distinct_without_changing_the_rule_forecast(language, coverage, french, english):
    evaluation = remote_evaluation()
    remote = evaluation["automatic"]["remote"]
    remote["coverage"] = {"measurements": coverage}
    before = deepcopy(evaluation)
    figure, source, decision = activity_scenario_present.summary(evaluation, lang=i18n.lang(language))
    assert (french if language == "fr" else english) in decision
    assert ("selon les règles" if language == "fr" else "based on game rules") in decision
    assert ("Comparaison limitée" if language == "fr" else "Comparison limited") in decision
    assert "300" in figure and "600" in figure and "Start → Source → Target" in source
    assert evaluation == before


@pytest.mark.parametrize("language", ["fr", "en"])
def test_complete_coverage_does_not_claim_absence_when_reference_exists(language):
    evaluation = remote_evaluation()
    remote = evaluation["automatic"]["remote"]
    remote["coverage"] = {"measurements": {"complete": True, "examined": 1, "reasons": []}}
    forecast = remote["best"]["forecast"]
    forecast["reference"] = {"merits_per_ton": 5}
    forecast["comparison_rule_projection"] = forecast.pop("rule_projection")
    forecast["merits_per_hour"] = 300
    decision = activity_scenario_present.summary(evaluation, lang=i18n.lang(language))[2]
    assert ("basée sur tes ventes" if language == "fr" else "based on your sales") in decision
    assert "Aucun repère" not in decision and "No compatible personal reference" not in decision


@pytest.mark.parametrize("language", ["fr", "en"])
def test_unknown_or_role_coverage_does_not_fabricate_personal_absence(language):
    evaluation = remote_evaluation()
    remote = evaluation["automatic"]["remote"]
    remote["coverage"] = {"measurements": {"complete": True, "examined": 0, "reasons": []}}
    decision = activity_scenario_present.summary(evaluation, lang=i18n.lang(language))[2]
    assert "Aucun repère" not in decision and "No compatible personal reference" not in decision
    identity = ("valid", "synthetic-role-fingerprint", None, ())
    remote.update(source_kind="role", role_identity=identity, ship_key=None)
    remote["coverage"]["measurements"] = {"complete": False, "examined": 0, "reasons": ["personal_read_failed"]}
    evaluation["automatic"]["role_identity"] = identity
    decision = activity_scenario_present.summary(evaluation, lang=i18n.lang(language))[2]
    assert "Mesures personnelles indisponibles" not in decision
    assert "Personal measurements are unavailable" not in decision


@pytest.mark.parametrize("language", ["fr", "en"])
def test_local_condition_reasons_are_labelled_as_viewed_system_in_detail(language):
    evaluation = remote_evaluation()
    sections = activity_scenario_present.details([evaluation], lang=i18n.lang(language))
    content = " ".join(str(value) for _, value in sections[0].blocks)
    assert ("Conditions du système consulté :" if language == "fr" else "Conditions in the viewed system:") in content
    assert ("La règle ne prévoit pas" if language == "fr" else "The rule provides no merits") in content
