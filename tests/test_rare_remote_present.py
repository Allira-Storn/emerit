# SPDX-License-Identifier: GPL-3.0-or-later
"""Prospective remote advice retains distinct current-system conditions."""

from copy import deepcopy

import pytest

from emerit import activity_scenario_present, i18n, rare_forecast, rare_remote_forecast
from emerit.rules import load_rules
from tests.test_rare_forecast import evidence
from tests.test_rare_remote_forecast import NOW, POWER, inputs


def remote_evaluation():
    discovery, selected = inputs()
    departure = {"system_address": 3, "system_name": "Start", "coordinates": (45, 0, 0), "outbound_load_matches": True}
    remote = rare_remote_forecast.estimate(
        discovery, selected, departure=departure, rules=load_rules(), power=POWER, now=NOW
    )
    remote["departure"] = departure
    return {
        "activity_key": "sell_rare_goods",
        "context": (3, POWER, ()),
        "conditions": {"status": "blocked", "rare_eligibility": "ineligible", "reason_codes": ["effect_ineligible"]},
        "automatic": {"ship_key": selected["selection_key"], "remote": remote},
    }


@pytest.mark.parametrize("language", ["fr", "en"])
def test_remote_advice_shows_first_trip_repeat_rate_and_local_diagnostic(language):
    evaluation = remote_evaluation()
    before = deepcopy(evaluation)
    lang = i18n.lang(language)
    figure, source, decision = activity_scenario_present.summary(evaluation, lang=lang)
    assert "300" in figure and "600" in figure
    assert "Start → Source → Target" in source and "14" in source
    assert ("boucle répétée" if language == "fr" else "repeat loop") in decision
    assert ("système consulté" if language == "fr" else "viewed system") in decision
    assert evaluation == before
    details = activity_scenario_present.details([evaluation], lang=lang)
    content = " ".join(str(value) for _, value in details[0].blocks)
    assert "Start → Source → Target" in content
    assert "Target → Source → Target" in content
    assert "trajet initial jusqu'à la base" not in content


@pytest.mark.parametrize("language", ["fr", "en"])
def test_future_role_owner_is_distinct_from_the_session_ship(language):
    evaluation = remote_evaluation()
    automatic = evaluation["automatic"]
    remote = automatic["remote"]
    identity = ("valid", "role-fingerprint", None, ())
    remote.update(source_kind="role", role_identity=identity, ship_key=None)
    automatic["role_identity"] = identity
    assert activity_scenario_present.admitted_remote(evaluation) is not None
    source = activity_scenario_present.summary(evaluation, lang=i18n.lang(language))[1]
    assert ("Configuration future" if language == "fr" else "Future configuration") in source
    automatic["role_identity"] = ("different",)
    assert activity_scenario_present.admitted_remote(evaluation) is None
    automatic.pop("role_identity")
    remote["role_identity"] = None
    assert activity_scenario_present.admitted_remote(evaluation) is None


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("reason", ["future_budget_unknown", "future_budget_invalid", "future_budget_zero"])
def test_future_budget_refusal_is_not_presented_as_a_missing_buyer(language, reason):
    evaluation = purchase_evaluation()
    automatic = evaluation["automatic"]
    remote = automatic["remote"]
    identity = ("valid", "role-fingerprint", None, ())
    remote.update(source_kind="role", role_identity=identity, ship_key=None, reasons=[reason])
    automatic["role_identity"] = identity
    assert activity_scenario_present.admitted_remote_purchase(evaluation) is None
    figure, source, decision = activity_scenario_present.summary(evaluation, lang=i18n.lang(language))
    assert figure == ("Données incomplètes" if language == "fr" else "Incomplete data")
    assert source == ("Configuration future" if language == "fr" else "Future configuration")
    expected = {
        "future_budget_unknown": (
            "Soute totale ou réserves inconnues : vérifie la configuration.",
            "Total capacity or reserved cargo is unknown; check the configuration.",
        ),
        "future_budget_invalid": (
            "Les réserves dépassent la capacité ; ce budget futur est refusé.",
            "Reserved cargo space exceeds capacity; this future budget cannot be used.",
        ),
        "future_budget_zero": (
            "Aucune place n'est prévue pour l'achat.",
            "No cargo space is planned for purchases.",
        ),
    }
    assert decision == expected[reason][language == "en"]


@pytest.mark.parametrize(
    "case",
    [
        "stale",
        "scenario",
        "eligibility",
        "wrong_buyer",
        "wrong_origin",
        "wrong_ship",
        "wrong_power",
        "wrong_departure",
        "wrong_repeat",
        "wrong_quote",
        "wrong_native_price",
        "invalid_rate",
        "invalid_model",
    ],
)
def test_invalid_or_old_remote_proposal_does_not_bypass_local_conditions(case):
    evaluation = remote_evaluation()
    automatic = evaluation["automatic"]
    remote = automatic["remote"]
    best = remote["best"]
    if case == "stale":
        automatic["stale"] = True
    elif case == "scenario":
        evaluation["scenario"] = {"conditions": {"status": "blocked"}}
    elif case == "eligibility":
        best["offer"]["eligibility"] = "unknown"
    elif case == "wrong_buyer":
        best["offer"]["port"]["market_id"] = 999
    elif case == "wrong_origin":
        best["circuit"]["buy_port"]["system_address"] = 999
    elif case == "wrong_ship":
        remote["ship_key"] = ("different",)
    elif case == "wrong_power":
        remote["power"] = "Other"
    elif case == "wrong_departure":
        remote["departure"]["system_address"] = 4
    elif case == "wrong_repeat":
        best["trips"]["repeat"]["duration_seconds"] += 1
    elif case == "wrong_quote":
        best["offer"]["quote"]["market_id"] = 999
    elif case == "wrong_native_price":
        best["forecast"]["sale_quote"].update(source="native_personal_sale", market_id=999)
    elif case == "invalid_rate":
        best["forecast"]["merits_per_hour"] = float("inf")
    else:
        best["forecast"]["rule_projection"]["merits_per_hour"] = [200]
    assert activity_scenario_present.admitted_remote(evaluation) is None
    assert activity_scenario_present.summary(evaluation)[0] in {"Aucune proposition actuelle", "Acheteur à trouver"}


def test_dated_native_price_for_the_exact_buyer_remains_admissible():
    evaluation = remote_evaluation()
    sale = evaluation["automatic"]["remote"]["best"]["forecast"]["sale_quote"]
    sale.update(source="native_personal_sale", market_id=20, price=2500)
    assert activity_scenario_present.admitted_remote(evaluation) is not None


def test_missing_first_time_preserves_repeat_and_does_not_claim_first_duration():
    evaluation = remote_evaluation()
    evaluation["automatic"]["remote"]["best"]["trips"]["first_sale"] = {
        "status": "unavailable",
        "duration_seconds": None,
        "reasons": ["departure_coordinates_unknown"],
    }
    assert activity_scenario_present.admitted_remote(evaluation) is not None
    assert "durée inconnue" in activity_scenario_present.summary(evaluation)[1]


def test_known_zero_rate_is_not_replaced_by_unknown():
    evaluation = remote_evaluation()
    forecast = evaluation["automatic"]["remote"]["best"]["forecast"]
    forecast["merits_per_hour"] = 0
    assert "0 mérites/h" in activity_scenario_present.summary(evaluation)[0]


def purchase_evaluation():
    evaluation = remote_evaluation()
    remote = evaluation["automatic"]["remote"]
    remote.update(status="unavailable", best=None)
    return evaluation


@pytest.mark.parametrize("language", ["fr", "en"])
def test_purchase_without_buyer_remains_visible_and_dated(language):
    evaluation = purchase_evaluation()
    figure, source, decision = activity_scenario_present.summary(evaluation, lang=i18n.lang(language))
    assert ("Acheteur à trouver" if language == "fr" else "Buyer to be found") == figure
    assert "80" in source and "Source" in source and "08:00:00" in source
    assert ("données examinées" if language == "fr" else "data checked") in decision
    assert ("système consulté" if language == "fr" else "viewed system") in decision


@pytest.mark.parametrize(
    "case", ["stale", "wrong_ship", "wrong_power", "wrong_departure", "future_quote", "wrong_market"]
)
def test_purchase_fallback_rejects_changed_or_invalid_owner(case):
    evaluation = purchase_evaluation()
    automatic, remote = evaluation["automatic"], evaluation["automatic"]["remote"]
    if case == "stale":
        automatic["stale"] = True
    elif case == "wrong_ship":
        remote["ship_key"] = ("different",)
    elif case == "wrong_power":
        remote["power"] = "Other"
    elif case == "wrong_departure":
        remote["departure"]["system_address"] = 4
    elif case == "future_quote":
        remote["purchase"]["quote"]["observed_at"] = "2026-11-07T08:00:00Z"
    else:
        remote["purchase"]["quote"]["market_id"] = 999
    assert activity_scenario_present.admitted_remote_purchase(evaluation) is None
    assert activity_scenario_present.summary(evaluation)[0] == "Aucune proposition actuelle"


@pytest.mark.parametrize("local_kind", ["forecast", "rate"])
def test_purchase_fallback_does_not_hide_a_usable_local_forecast(local_kind):
    evaluation = purchase_evaluation()
    evaluation["conditions"] = {"status": "verify", "rare_eligibility": "eligible", "reason_codes": []}
    automatic = evaluation["automatic"]
    if local_kind == "forecast":
        discovery, selected = inputs()
        automatic["forecast"] = rare_remote_forecast.estimate(
            discovery, selected, departure={"system_address": 1}, rules=load_rules(), power=POWER, now=NOW
        )["best"]["forecast"]
    else:
        automatic["merits_per_hour"] = 999
    assert activity_scenario_present.admitted_remote_purchase(evaluation) is None
    assert activity_scenario_present.summary(evaluation)[0] != "Acheteur à trouver"


def first_only_evaluation():
    evaluation = remote_evaluation()
    remote = evaluation["automatic"]["remote"]
    remote["departure"].update(system_address=1, system_name="Source")
    evaluation["context"] = (1, POWER, ())
    remote["best"]["forecast"] = {"status": "unavailable", "merits": None, "merits_per_hour": None}
    remote["best"]["trips"] = {
        "first_sale": {"status": "conditional", "duration_seconds": 780},
        "repeat": {"status": "unavailable", "duration_seconds": None},
    }
    return evaluation


@pytest.mark.parametrize("language", ["fr", "en"])
def test_first_sale_without_repeat_is_visible_but_never_claims_a_rate(language):
    evaluation = first_only_evaluation()
    before = deepcopy(evaluation)
    figure, source, decision = activity_scenario_present.summary(evaluation, lang=i18n.lang(language))
    assert figure == ("Première vente estimée" if language == "fr" else "Estimated first sale")
    assert "Source → Source → Target" in source and "13" in source
    assert (
        "Durée et rendement de la boucle répétée inconnus"
        if language == "fr"
        else "Repeat-loop duration and rate are unknown"
    ) in decision
    assert "mérites/h" not in figure and "merits/h" not in figure
    details = activity_scenario_present.details([evaluation], lang=i18n.lang(language))
    content = " ".join(str(value) for _, value in details[0].blocks)
    assert "Source → Source → Target" in content
    assert "Target → Source → Target" not in content
    assert evaluation == before


@pytest.mark.parametrize("case", ["buyer_unknown", "wrong_port", "negative_duration", "fake_rate", "stale"])
def test_invalid_first_sale_never_receives_first_sale_admission(case):
    evaluation = first_only_evaluation()
    remote = evaluation["automatic"]["remote"]
    if case == "buyer_unknown":
        remote["best"]["offer"]["eligibility"] = "unknown"
    elif case == "wrong_port":
        remote["best"]["offer"]["port"]["market_id"] = 999
    elif case == "negative_duration":
        remote["best"]["trips"]["first_sale"]["duration_seconds"] = -1
    elif case == "fake_rate":
        remote["best"]["forecast"]["merits_per_hour"] = 999
    else:
        evaluation["automatic"]["stale"] = True
    assert activity_scenario_present.admitted_remote_first(evaluation) is None
    figure = activity_scenario_present.summary(evaluation)[0]
    assert figure in {"Acheteur à trouver", "Aucune proposition actuelle"}


def test_first_sale_without_repeat_does_not_hide_local_rate():
    evaluation = first_only_evaluation()
    evaluation["conditions"] = {"status": "verify", "rare_eligibility": "eligible", "reason_codes": []}
    evaluation["automatic"]["merits_per_hour"] = 999
    assert activity_scenario_present.admitted_remote_first(evaluation) is None
    assert "999" in activity_scenario_present.summary(evaluation)[0]


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize(
    "code", ["remote_deadline", "remote_read_failed", "remote_ship_unavailable", "remote_unavailable"]
)
def test_bounded_remote_errors_are_readable_and_keep_local_diagnostic(language, code):
    evaluation = remote_evaluation()
    automatic = evaluation["automatic"]
    automatic.pop("remote")
    automatic["remote_error"] = code
    figure, _, decision = activity_scenario_present.summary(evaluation, lang=i18n.lang(language))
    assert figure == ("Recherche indisponible" if language == "fr" else "Search unavailable")
    assert ("Sélectionne Rechercher à nouveau" if language == "fr" else "Select Search again") in decision
    assert ("système consulté" if language == "fr" else "viewed system") in decision
    assert code not in decision


def test_valid_remote_and_purchase_take_precedence_over_error():
    evaluation = remote_evaluation()
    evaluation["automatic"]["remote_error"] = "remote_deadline"
    assert activity_scenario_present.summary(evaluation)[0] != "Recherche indisponible"
    evaluation = purchase_evaluation()
    evaluation["automatic"]["remote_error"] = "remote_read_failed"
    assert activity_scenario_present.summary(evaluation)[0] == "Acheteur à trouver"


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("kind", ["forecast", "first", "purchase", "unestimated"])
@pytest.mark.parametrize(
    "error", ["remote_deadline", "remote_read_failed", "remote_ship_unavailable", "remote_unavailable"]
)
def test_failed_refresh_preserves_the_complete_retained_row(language, kind, error):
    evaluation = {
        "forecast": remote_evaluation,
        "first": first_only_evaluation,
        "purchase": purchase_evaluation,
        "unestimated": unestimated_evaluation,
    }[kind]()
    lang = i18n.lang(language)
    original = activity_scenario_present.summary(evaluation, lang=lang)
    evaluation["automatic"]["remote_error"] = error
    after = activity_scenario_present.summary(evaluation, lang=lang)
    assert after == original
    notice = activity_scenario_present._remote_refresh_notice(evaluation["automatic"], lang=lang)
    assert ("Dernier résultat conservé" if language == "fr" else "Last result retained") in notice
    assert error not in notice


@pytest.mark.parametrize("kind", ["forecast", "first", "purchase"])
@pytest.mark.parametrize("error", ["remote_other_unapproved", [], None])
def test_unrecognised_refresh_error_does_not_change_retained_result(kind, error):
    evaluation = {"forecast": remote_evaluation, "first": first_only_evaluation, "purchase": purchase_evaluation}[
        kind
    ]()
    original = activity_scenario_present.summary(evaluation)
    evaluation["automatic"]["remote_error"] = error
    assert activity_scenario_present.summary(evaluation) == original


@pytest.mark.parametrize("case", ["local_rate", "personal_reference", "plan", "stale", "unknown_error"])
def test_remote_error_does_not_replace_retained_local_or_unsupported_information(case):
    evaluation = remote_evaluation()
    automatic = evaluation["automatic"]
    automatic.pop("remote")
    automatic["remote_error"] = "remote_read_failed"
    if case == "local_rate":
        evaluation["conditions"] = {"status": "verify", "rare_eligibility": "eligible", "reason_codes": []}
        automatic["merits_per_hour"] = 999
    elif case == "personal_reference":
        automatic["personal_reference"] = {"ship_name": "Synthetic"}
    elif case == "plan":
        automatic["plan"] = {"proposals": [{"profit_credits": 100}]}
    elif case == "stale":
        automatic["stale"] = True
    else:
        automatic["remote_error"] = "remote_other_unapproved"
    assert activity_scenario_present.summary(evaluation)[0] != "Recherche indisponible"


def unestimated_evaluation():
    evaluation = first_only_evaluation()
    evaluation["automatic"]["remote"]["best"]["trips"]["first_sale"] = {
        "status": "unavailable",
        "duration_seconds": None,
    }
    return evaluation


@pytest.mark.parametrize("language", ["fr", "en"])
def test_known_buyer_with_unknown_travel_times_does_not_claim_no_buyer(language):
    evaluation = first_only_evaluation()
    evaluation["automatic"]["remote"]["best"]["trips"]["first_sale"] = {
        "status": "unavailable",
        "duration_seconds": None,
    }
    assert activity_scenario_present.admitted_remote_unestimated(evaluation) is not None
    figure, source, decision = activity_scenario_present.summary(evaluation, lang=i18n.lang(language))
    assert figure == ("Durées et mérites inconnus" if language == "fr" else "Journey times and merits unknown")
    assert "Source → Source → Target" in source
    assert ("données examinées" if language == "fr" else "data checked") not in decision
    details = activity_scenario_present.details([evaluation], lang=i18n.lang(language))
    content = " ".join(str(value) for _, value in details[0].blocks)
    assert "Source → Source → Target" in content and "Target → Source → Target" not in content


def test_unknown_travel_times_do_not_hide_better_local_advice():
    evaluation = first_only_evaluation()
    evaluation["automatic"]["remote"]["best"]["trips"]["first_sale"] = {
        "status": "unavailable",
        "duration_seconds": None,
    }
    evaluation["conditions"] = {"status": "verify", "rare_eligibility": "eligible", "reason_codes": []}
    evaluation["automatic"]["merits_per_hour"] = 999
    assert activity_scenario_present.admitted_remote_unestimated(evaluation) is None
    assert "999" in activity_scenario_present.summary(evaluation)[0]


@pytest.mark.parametrize("kind", ["forecast", "first", "purchase", "unestimated"])
def test_remote_reading_displays_snapshot_date_and_revalidation(kind):
    evaluation = {
        "forecast": remote_evaluation,
        "first": first_only_evaluation,
        "purchase": purchase_evaluation,
        "unestimated": first_only_evaluation,
    }[kind]()
    if kind == "unestimated":
        evaluation["automatic"]["remote"]["best"]["trips"]["first_sale"] = {
            "status": "unavailable",
            "duration_seconds": None,
        }
    decision = activity_scenario_present.summary(evaluation)[2]
    assert "09:00:00 UTC" in decision and "prix et état Powerplay à confirmer" in decision


def empty_evaluation():
    evaluation = purchase_evaluation()
    evaluation["automatic"]["remote"].update(status="empty", purchase=None)
    return evaluation


@pytest.mark.parametrize("language", ["fr", "en"])
def test_bounded_empty_reading_is_not_described_as_error(language):
    evaluation = empty_evaluation()
    assert activity_scenario_present.admitted_remote_empty(evaluation)
    figure, source, decision = activity_scenario_present.summary(evaluation, lang=i18n.lang(language))
    assert figure == (
        "Aucune boucle trouvée dans les données examinées."
        if language == "fr"
        else "No loop found in the data checked."
    )
    assert "09:00:00 UTC" in source
    assert ("système consulté" if language == "fr" else "viewed system") in decision
    assert "indisponible" not in figure and "unavailable" not in figure


@pytest.mark.parametrize(
    "case", ["stale", "wrong_ship", "wrong_power", "wrong_departure", "date_unknown", "local_rate"]
)
def test_empty_reading_requires_current_identity_and_cannot_hide_local_or_error(case):
    evaluation = empty_evaluation()
    automatic, remote = evaluation["automatic"], evaluation["automatic"]["remote"]
    if case == "stale":
        automatic["stale"] = True
    elif case == "wrong_ship":
        remote["ship_key"] = ("different",)
    elif case == "wrong_power":
        remote["power"] = "Other"
    elif case == "wrong_departure":
        remote["departure"]["system_address"] = 4
    elif case == "date_unknown":
        remote["source_at"] = "unknown"
    elif case == "local_rate":
        evaluation["conditions"] = {"status": "verify", "rare_eligibility": "eligible", "reason_codes": []}
        automatic["merits_per_hour"] = 999
    assert not activity_scenario_present.admitted_remote_empty(evaluation)


@pytest.mark.parametrize("language", ["fr", "en"])
def test_failed_refresh_retains_empty_result_without_changing_row(language):
    evaluation = empty_evaluation()
    original = activity_scenario_present.summary(evaluation, lang=i18n.lang(language))
    evaluation["automatic"]["remote_error"] = "remote_deadline"
    after = activity_scenario_present.summary(evaluation, lang=i18n.lang(language))
    assert after == original
    notice = activity_scenario_present._remote_refresh_notice(evaluation["automatic"], lang=i18n.lang(language))
    assert ("Dernier résultat conservé" if language == "fr" else "Last result retained") in notice


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("kind", ["forecast", "first", "purchase", "unestimated", "empty"])
def test_changed_quote_withdraws_previous_reading_and_requests_fresh_search(language, kind):
    evaluation = {
        "forecast": remote_evaluation,
        "first": first_only_evaluation,
        "purchase": purchase_evaluation,
        "unestimated": unestimated_evaluation,
        "empty": empty_evaluation,
    }[kind]()
    evaluation["automatic"]["remote_error"] = "remote_quote_changed"
    assert activity_scenario_present.admitted_remote(evaluation) is None
    assert activity_scenario_present.admitted_remote_first(evaluation) is None
    assert activity_scenario_present.admitted_remote_unestimated(evaluation) is None
    assert activity_scenario_present.admitted_remote_purchase(evaluation) is None
    assert not activity_scenario_present.admitted_remote_empty(evaluation)
    figure, source, decision = activity_scenario_present.summary(evaluation, lang=i18n.lang(language))
    assert figure == ("Données de la proposition modifiées" if language == "fr" else "Proposal data changed")
    assert (
        "Les données de la proposition ont changé. Sélectionne Rechercher à nouveau."
        if language == "fr"
        else "The data behind this proposal has changed. Select Search again."
    ) in decision
    assert ("Rechercher à nouveau" if language == "fr" else "Search again") in decision
    assert "remote_quote_changed" not in figure + source + decision
    assert "Source" not in figure + source + decision


def test_changed_quote_does_not_remove_independent_local_advice():
    evaluation = remote_evaluation()
    evaluation["conditions"] = {"status": "verify", "rare_eligibility": "eligible", "reason_codes": []}
    evaluation["automatic"].update(remote_error="remote_quote_changed", merits_per_hour=999)
    assert "999" in activity_scenario_present.summary(evaluation)[0]


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("observed_rate", [5, 0])
def test_local_measured_forecast_precedes_remote_model(language, observed_rate):
    evaluation = remote_evaluation()
    facts, selected, plan = evidence()
    facts["groups"][0]["observed_merits_per_ton"] = observed_rate
    local = rare_forecast.estimate(facts, selected, plan)
    local["destination"].update(system_address=3, system_name="Local")
    evaluation["conditions"] = {"status": "verify", "rare_eligibility": "eligible", "reason_codes": []}
    evaluation["automatic"].update(forecast=local, merits_per_hour=local["merits_per_hour"])
    before = deepcopy(evaluation)
    assert activity_scenario_present.admitted_remote(evaluation) is None
    assert activity_scenario_present.admitted_remote_first(evaluation) is None
    assert activity_scenario_present.admitted_remote_purchase(evaluation) is None
    figure, source, _ = activity_scenario_present.summary(evaluation, lang=i18n.lang(language))
    assert str(observed_rate * 300) in figure.replace("\u202f", "").replace(",", "") and "Source → Local" in source
    assert evaluation == before


@pytest.mark.parametrize("case", ["local_model", "wrong_system", "blocked", "unknown_eligibility"])
def test_unqualified_local_projection_does_not_hide_valid_remote(case):
    evaluation = remote_evaluation()
    facts, selected, plan = evidence()
    local = rare_forecast.estimate(facts, selected, plan)
    local["destination"].update(system_address=3, system_name="Local")
    evaluation["conditions"] = {"status": "verify", "rare_eligibility": "eligible", "reason_codes": []}
    if case == "local_model":
        local["reference"] = None
    elif case == "wrong_system":
        local["destination"]["system_address"] = 2
    elif case == "blocked":
        evaluation["conditions"]["status"] = "blocked"
    else:
        evaluation["conditions"]["rare_eligibility"] = "unknown"
    evaluation["automatic"].update(forecast=local, merits_per_hour=local["merits_per_hour"])
    assert activity_scenario_present.admitted_remote(evaluation) is not None
    assert "Start → Source → Target" in activity_scenario_present.summary(evaluation)[1]


def test_stale_context_never_turns_old_local_or_remote_into_current_advice():
    evaluation = remote_evaluation()
    facts, selected, plan = evidence()
    local = rare_forecast.estimate(facts, selected, plan)
    local["destination"]["system_address"] = 3
    evaluation["conditions"] = {"status": "blocked", "rare_eligibility": "unknown", "reason_codes": []}
    evaluation["automatic"].update(forecast=local, merits_per_hour=local["merits_per_hour"], stale=True)
    assert activity_scenario_present.admitted_remote(evaluation) is None
    assert activity_scenario_present.summary(evaluation)[0] == "Aucune proposition actuelle"


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("kind", ["forecast", "first", "unestimated", "purchase", "empty", "error"])
def test_remote_summary_keeps_local_reason_details_out_of_the_row(language, kind):
    evaluation = {
        "forecast": remote_evaluation,
        "first": first_only_evaluation,
        "unestimated": unestimated_evaluation,
        "purchase": purchase_evaluation,
        "empty": empty_evaluation,
        "error": remote_evaluation,
    }[kind]()
    if kind == "error":
        evaluation["automatic"].pop("remote")
        evaluation["automatic"]["remote_error"] = "remote_read_failed"
    codes = [
        "selected_ship_unavailable",
        "free_cargo_unknown",
        "agents_no_population",
        "confirm_eligible_target",
        "confirm_search_and_crime",
        "local_conditions_incompatible",
    ]
    evaluation["conditions"]["reason_codes"] = codes
    lang = i18n.lang(language)
    decision = activity_scenario_present.summary(evaluation, lang=lang)[2]
    assert ("Conditions incompatibles" if language == "fr" else "Incompatible conditions") in decision
    individual = [activity_scenario_present.reason_text([code], lang=lang) for code in codes]
    assert all(reason not in decision for reason in individual)
    detail = activity_scenario_present.details([evaluation], lang=lang)
    content = " ".join(str(value) for _, value in detail[0].blocks)
    assert all(reason in content for reason in individual)


def test_nonremote_local_summary_keeps_existing_reason_text():
    evaluation = remote_evaluation()
    evaluation["automatic"].pop("remote")
    evaluation["conditions"]["reason_codes"] = ["selected_ship_unavailable"]
    reason = activity_scenario_present.reason_text(["selected_ship_unavailable"])
    assert reason in activity_scenario_present.summary(evaluation)[2]


@pytest.mark.parametrize("language", ["fr", "en"])
def test_measurement_detail_shows_both_dates_and_model_comparison(language):
    evaluation = remote_evaluation()
    forecast = evaluation["automatic"]["remote"]["best"]["forecast"]
    forecast["reference"] = {
        "first_at": "2026-09-14T18:00:10+00:00",
        "last_at": "2026-09-15T18:00:10+00:00",
        "merits_per_ton": 5,
    }
    forecast["comparison_rule_projection"] = forecast.pop("rule_projection")
    forecast["merits_per_hour"] = 300
    lang = i18n.lang(language)
    sections = activity_scenario_present.details([evaluation], lang=lang)
    text = " ".join(str(value) for _, value in sections[0].blocks)
    for field in ("first_at", "last_at"):
        assert activity_scenario_present._stamp(forecast["reference"][field], lang=lang) in text
    assert ("ventes avec mérites appariés du" if language == "fr" else "Sales with matched merit payments from") in text
    assert ("bénéfice / montant vendu" if language == "fr" else "profit / sale-proceeds assumptions") in text
