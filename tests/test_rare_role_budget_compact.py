"""Future-role budget refusals keep historical facts in their existing detail."""

from copy import deepcopy

import pytest

from emerit import activity_scenario_present, i18n, local_activity_present
from tests.test_local_reference_context import received
from tests.test_rare_remote_present import purchase_evaluation, remote_evaluation


def evidence(reason):
    evaluation = purchase_evaluation()
    automatic = evaluation["automatic"]
    identity = ("valid", "role-fingerprint", None, ())
    automatic["remote"].update(source_kind="role", role_identity=identity, ship_key=None, reasons=[reason])
    automatic["role_identity"] = identity
    evaluation["conditions"].update(status="possible", rare_eligibility="eligible")
    data = received()
    data[0]["eligibility"] = {"status": "conditional", "effect_eligibility": "eligible", "reasons": ["market_closed"]}
    data[0]["groups"][0]["observed_merits_per_ton"] = 2.5
    return data, evaluation


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("reason", ["future_budget_unknown", "future_budget_invalid", "future_budget_zero"])
def test_compact_role_refusal_keeps_exact_historical_summary_in_detail(language, reason):
    data, evaluation = evidence(reason)
    lang = i18n.lang(language)
    original = local_activity_present._rare_row(data[0], lang=lang, terms_code="fr")[3]
    row = local_activity_present.rows(data, evaluations=[evaluation], lang=lang, terms_code="fr")[0]
    details = local_activity_present.details(data, evaluations=[evaluation], lang=lang, terms_code="fr")
    assert len(row[3]) < 110 and original not in row[3]
    assert [value for _, value in details[0].blocks].count(original) == 1
    assert "2,5" in original if language == "fr" else "2.5" in original
    assert "Opaque <origin & station>" in original
    assert "Marché fermé" in original if language == "fr" else "Market closed" in original


def test_absent_or_stale_role_does_not_hide_or_duplicate_previous_reading():
    data, evaluation = evidence("future_budget_unknown")
    evaluation["automatic"]["role_identity"] = ("different",)
    assert activity_scenario_present.admitted_role_budget_refusal(evaluation) is None
    original = local_activity_present._rare_row(data[0], lang=i18n.lang("fr"))[3]
    row = local_activity_present.rows(data, evaluations=[evaluation], lang=i18n.lang("fr"))[0]
    assert original in row[3]
    details = local_activity_present.details(data, evaluations=[evaluation], lang=i18n.lang("fr"))
    assert original not in [value for _, value in details[0].blocks]
    data[0]["groups"] = []
    evaluation["automatic"]["role_identity"] = evaluation["automatic"]["remote"]["role_identity"]
    empty = local_activity_present.details(data, evaluations=[evaluation], lang=i18n.lang("fr"))
    assert original not in [value for _, value in empty[0].blocks]


def test_role_refusal_does_not_override_an_admitted_local_measurement():
    _data, evaluation = evidence("future_budget_unknown")
    local = deepcopy(remote_evaluation()["automatic"]["remote"]["best"]["forecast"])
    local.update(
        status="conditional",
        duration_seconds=840,
        merits_per_hour=400,
        reference={"last_at": "2026-11-06T09:00:00Z"},
        destination={"system_address": evaluation["context"][0]},
    )
    evaluation["automatic"].update(forecast=local, merits_per_hour=400)
    assert activity_scenario_present.admitted_role_budget_refusal(evaluation) is None
    assert "400" in activity_scenario_present.summary(evaluation, lang=i18n.lang("fr"))[0]


@pytest.mark.parametrize("contradiction", ["positive_status", "positive_best"])
def test_contradictory_remote_packet_is_not_qualified_as_a_budget_refusal(contradiction):
    _data, evaluation = evidence("future_budget_unknown")
    remote = evaluation["automatic"]["remote"]
    if contradiction == "positive_status":
        remote["status"] = "conditional"
    else:
        remote["best"] = {"synthetic": True}
    assert activity_scenario_present.admitted_role_budget_refusal(evaluation) is None
