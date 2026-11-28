# SPDX-License-Identifier: GPL-3.0-or-later
"""Price-based rare scenarios remain separate from measured personal rewards."""

from copy import deepcopy
from datetime import UTC, datetime

import pytest

from emerit import activity_scenario_present, i18n, rare_forecast
from emerit.app import local_activities
from emerit.rules import load_rules
from tests.test_rare_forecast import evidence


def inputs():
    facts, selected, plan = evidence()
    facts.update(activity_key="sell_rare_goods", groups=[], at="2026-11-06T09:00:00Z")
    facts["current"].update(
        effect="acquisition", state="Unoccupied", target_power=None, player_power="Arissa Lavigny-Duval"
    )
    candidate = {
        "pp_activity": "acquisition",
        "powerplay_state": "Unoccupied",
        "controlling_power": None,
        "rare_acquisition_power_present": True,
        "evidence": {"squadron": {"merits": 0}},
    }
    return facts, selected, plan, candidate


def test_unoccupied_eligible_sale_gets_two_rule_models_without_history():
    facts, selected, plan, candidate = inputs()
    before = deepcopy((facts, selected, plan, candidate))
    forecast = rare_forecast.estimate(facts, selected, plan, rules=load_rules(), candidate=candidate)
    projection = forecast["rule_projection"]
    assert projection["merits"] == [80, 160]
    assert projection["merits_per_hour"] == [300, 600]
    assert forecast["duration_seconds"] == 960
    assert forecast["merits"] is forecast["merits_per_hour"] is forecast["reference"] is None
    assert "historical_projection" not in forecast
    assert projection["confidence"] == "C" and projection["squadron_bonus_known"] is True
    assert (facts, selected, plan, candidate) == before


@pytest.mark.parametrize(
    "quote,key,value,reason",
    [
        ("purchase", "ask", None, "rare_purchase_quote_missing"),
        ("sale", "bid", None, "rare_sale_quote_missing"),
        ("sale", "sale_price_at", None, "rare_sale_quote_missing"),
        ("sale", "sale_price_at", "bad date", "rare_sale_quote_missing"),
        ("sale", "sale_price_at", "2026-11-07T09:00:00Z", "rare_sale_quote_missing"),
    ],
)
def test_missing_quote_names_the_missing_fact_but_keeps_route(quote, key, value, reason):
    facts, selected, plan, candidate = inputs()
    plan["planning_offers"][0][key] = value
    result = rare_forecast.estimate(facts, selected, plan, rules=load_rules(), candidate=candidate)
    assert "rule_projection" not in result
    assert result["quantity"] == 80 and result["duration_seconds"] == 960
    assert reason in result["reasons"]


@pytest.mark.parametrize("field,value", [("state", "Fortified"), ("player_power", None), ("target_power", "Other")])
def test_incoherent_context_is_not_an_estimated_acquisition(field, value):
    facts, selected, plan, candidate = inputs()
    facts["current"][field] = value
    result = rare_forecast.estimate(facts, selected, plan, rules=load_rules(), candidate=candidate)
    assert "rule_projection" not in result
    assert "rare_rule_context_unknown" in result["reasons"]


def test_measured_reward_including_zero_precedes_the_rule_model():
    facts, selected, plan = evidence()
    for reward in (5, 0):
        facts["groups"][0]["observed_merits_per_ton"] = reward
        result = rare_forecast.estimate(facts, selected, plan, rules=load_rules())
        assert result["merits_per_hour"] == reward * 300
        assert "rule_projection" not in result


def test_priced_alternative_does_not_evict_the_measured_route():
    facts, selected, plan = evidence()
    plan["planning_offers"][0]["bid"] = None
    alternative = deepcopy(plan["planning_offers"][0])
    alternative["destination"]["market_id"] = 21
    alternative["bid"] = 10000
    plan["quoted_alternative"] = alternative
    result = rare_forecast.estimate(facts, selected, plan, rules=load_rules())
    assert result["destination"]["market_id"] == 20 and result["merits_per_hour"] == 1500


def test_priced_alternative_can_supply_missing_gain_without_changing_original_offers():
    facts, selected, plan, candidate = inputs()
    original = plan["planning_offers"][0]
    original["bid"] = None
    alternative = deepcopy(original)
    alternative["destination"]["market_id"] = 21
    alternative["bid"] = 2000
    plan["quoted_alternative"] = alternative
    before = deepcopy(plan)
    result = rare_forecast.estimate(facts, selected, plan, rules=load_rules(), candidate=candidate)
    assert result["destination"]["market_id"] == 21 and result["rule_projection"]["merits"] == [80, 160]
    assert plan == before


@pytest.mark.parametrize("language", ["fr", "en"])
def test_real_local_evaluation_passes_rules_and_quotes_to_the_summary(language):
    facts, selected, plan, candidate = inputs()
    packet = local_activities.evaluations(
        [facts],
        load_rules(),
        now=datetime(2026, 11, 6, 9, tzinfo=UTC),
        power="Arissa Lavigny-Duval",
        system_address=2,
        current={},
        candidate=candidate,
        fleet_snapshot={"selected": selected},
        ship_plans={"sell_rare_goods": {"catalogue_plan": plan}},
    )
    item = next(value for value in packet if value["activity_key"] == "sell_rare_goods")
    projection = item["automatic"]["forecast"]["rule_projection"]
    assert projection["merits_per_hour"] == [300, 600]
    assert item["automatic"]["merits_per_hour"] is None
    text = activity_scenario_present.summary(item, lang=i18n.lang(language))
    assert "300" in text[0] and "600" in text[0]
    assert "Source" in text[1] and "Target" in text[1]
    assert ("hypothèses" if language == "fr" else "assumptions") in text[2]


def test_actual_local_eligibility_refusal_withdraws_rule_projection():
    facts, selected, plan, candidate = inputs()
    candidate["rare_acquisition_power_present"] = False
    packet = local_activities.evaluations(
        [facts],
        load_rules(),
        now=datetime(2026, 11, 6, 9, tzinfo=UTC),
        power="Arissa Lavigny-Duval",
        system_address=2,
        current={},
        candidate=candidate,
        fleet_snapshot={"selected": selected},
        ship_plans={"sell_rare_goods": {"catalogue_plan": plan}},
    )
    item = next(value for value in packet if value["activity_key"] == "sell_rare_goods")
    assert item["automatic"]["forecast"]["status"] == "blocked"
    assert "rule_projection" not in item["automatic"]["forecast"]


@pytest.mark.parametrize("case", ["future", "other-port", "other-commodity", "conflicting-simultaneous"])
def test_native_price_refuses_incompatible_or_ambiguous_input(case):
    facts, selected, plan, candidate = inputs()
    native = {
        "source": "native_personal_sale",
        "market_id": 20,
        "commodity": "soontillrelics",
        "price": 3000,
        "observed_at": "2026-11-06T08:30:00Z",
        "sale_event_id": 60,
    }
    if case == "future":
        native["observed_at"] = "2026-11-07T08:30:00Z"
    elif case == "other-port":
        native["market_id"] = 21
    elif case == "other-commodity":
        native["commodity"] = "waterpurifiers"
    facts["lots"] = [{"native_sale_quote": native}]
    if case == "conflicting-simultaneous":
        facts["lots"].append({"native_sale_quote": {**native, "price": 4000, "sale_event_id": 61}})
    forecast = rare_forecast.estimate(facts, selected, plan, rules=load_rules(), candidate=candidate)
    assert forecast["sale_quote"]["price"] == 2000
    assert forecast["rule_projection"]["merits"] == [80, 160]
