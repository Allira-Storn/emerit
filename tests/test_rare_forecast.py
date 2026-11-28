# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Synthetic prospective estimates; no complete historical cycle is required."""

from copy import deepcopy

import pytest

from emerit import (
    activity_scenario_present,
    fleet,
    i18n,
    rare_forecast,
    rare_local,
    sheet,
    ship_activity_estimates,
    travel_estimates,
)
from tests.test_fleet import COLLECTION


def evidence():
    scope = fleet.scope_for(COLLECTION, "F_SYNTHETIC_FORECAST")
    current = {"effect": "reinforcement", "target_power": "Power", "state": "Fortified", "player_power": "Power"}
    facts = {
        "current": current,
        "eligibility": {"status": "applicable", "effect_eligibility": "eligible"},
        "forecast_payment_scopes": {50: scope},
        "groups": [
            {
                "group_id": "sale-one",
                "commodity": "soontillrelics",
                "source_market_id": 10,
                "sale_market_id": 20,
                "context": dict(current),
                "payment_status": "assigned_nonexclusive",
                "known_payment_count": 1,
                "observed_merits_per_ton": 5.0,
                "quantity": 80,
                "first_at": "2026-11-04T18:00:00Z",
                "last_at": "2026-11-04T18:00:00Z",
                "sale_event_ids": [50],
                "cycle_count": 0,
                "limitations": ["payment_branch_not_exclusive"],
            }
        ],
    }
    selected = {
        "status": "received",
        "selection_key": (COLLECTION, scope, 7, "synthetic-save"),
        "capacity": 100,
        "maximum_jump_range": 50.0,
        "loadout_ref": {"event_id": 7},
        "admissible_loadout_ids": [7],
    }
    plan = {
        "status": "conditional",
        "planning_offers": [
            {
                "commodity": "soontillrelics",
                "origin": {"system_address": 1, "market_id": 10, "system_name": "Source"},
                "destination": {"system_address": 2, "market_id": 20, "system_name": "Target"},
                "stock": 80,
                "ask": 1000,
                "bid": 2000,
                "distance_ly": 120.0,
                "purchase_price_at": "2026-11-06T08:00:00Z",
                "sale_price_at": "2026-11-06T08:00:00Z",
            }
        ],
    }
    return facts, selected, plan


def test_one_paired_sale_calibrates_selected_ship_without_a_complete_cycle():
    inputs = evidence()
    before = deepcopy(inputs)
    result = rare_forecast.estimate(*inputs)
    assert result["quantity"] == 80
    assert result["duration_seconds"] == 960
    assert result["merits"] == 400
    assert result["merits_per_hour"] == 1500
    assert result["confidence"] == "C"
    assert result["timing"]["jumps"] == [3, 3]
    assert result["reference"]["sale_event_ids"] == [50]
    assert "planned_empty_hold" in result["assumptions"]
    assert inputs == before


def test_ship_capacity_and_range_change_forecast_without_changing_payment_reference():
    facts, selected, plan = evidence()
    selected.update(capacity=40, maximum_jump_range=30)
    result = rare_forecast.estimate(facts, selected, plan)
    assert result["quantity"] == 40
    assert result["duration_seconds"] == 1080
    assert result["merits"] == 200
    assert result["merits_per_hour"] == pytest.approx(200 * 3600 / 1080)


@pytest.mark.parametrize(
    "reason", ["concurrent_payment_sources", "shared_payment_identity", "payment_identity_conflict"]
)
def test_ambiguous_payment_never_removes_useful_quantity_and_effort(reason):
    facts, selected, plan = evidence()
    facts["groups"][0]["limitations"].append(reason)
    result = rare_forecast.estimate(facts, selected, plan)
    assert result["quantity"] == 80 and result["duration_seconds"] == 960
    assert result["merits"] is result["merits_per_hour"] is None


def test_forecast_requires_an_owner_receipt_for_every_sale_in_the_group():
    facts, selected, plan = evidence()
    facts["groups"][0].update(sale_event_ids=[50, 51], known_payment_count=2)
    result = rare_forecast.estimate(facts, selected, plan)
    assert result["quantity"] == 80 and result["duration_seconds"] == 960
    assert result["merits"] is result["reference"] is None


def test_changed_payment_context_refuses_reward_and_explicit_zero_is_not_missing():
    facts, selected, plan = evidence()
    facts["current"]["target_power"] = "Other"
    assert rare_forecast.estimate(facts, selected, plan)["merits"] is None
    facts["current"]["target_power"] = "Power"
    facts["groups"][0]["observed_merits_per_ton"] = 0
    assert rare_forecast.estimate(facts, selected, plan)["merits_per_hour"] == 0


def test_pp_exclusion_and_unknown_stock_do_not_become_usable_estimates():
    facts, selected, plan = evidence()
    facts["eligibility"]["status"] = "blocked"
    assert rare_forecast.estimate(facts, selected, plan)["duration_seconds"] is None
    facts["eligibility"]["status"] = "applicable"
    plan["planning_offers"][0]["stock"] = None
    assert rare_forecast.estimate(facts, selected, plan)["duration_seconds"] is None


def test_received_timing_is_configuration_scoped_and_overrides_only_its_component():
    facts, selected, plan = evidence()
    facts["travel_timing"] = {
        "configurations": [
            {"loadout_event_id": 7, "jump_seconds": 45, "jump_sample_count": 3},
            {"loadout_event_id": 9, "jump_seconds": 999, "jump_sample_count": 30},
        ],
        "acquisitions": [
            {
                "loadout_event_id": 7,
                "market_id": 10,
                "commodity": "soontillrelics",
                "seconds": 180,
                "source_refs": [21, 24],
            }
        ],
    }
    result = rare_forecast.estimate(facts, selected, plan)
    assert result["duration_seconds"] == 1050  # 6*45 + 2*300 + 180 received handling.
    assert result["timing"]["jump_basis"] == "received"
    assert result["timing"]["purchase_source_refs"] == [[21, 24]]


def test_native_purchase_timing_requires_real_dock_and_departure_boundaries():
    def row(index, event, minute, **payload):
        return {"event_id": index, "event": event, "timestamp": f"2026-11-06T08:{minute:02d}:00Z", "payload": payload}

    rows = [
        row(1, "Loadout", 0),
        row(2, "Docked", 1, MarketID=10),
        row(3, "MarketBuy", 2, MarketID=10, Type="soontillrelics", Count=80),
        row(4, "Undocked", 4),
        row(5, "FSDJump", 5),
        row(6, "FSDJump", 6),
    ]
    timing = rare_local._travel_timing(rows)
    assert timing["acquisitions"][0]["seconds"] == 180
    assert timing["acquisitions"][0]["quantity"] == 80
    assert timing["configurations"][0]["jump_seconds"] == 60
    assert rare_local._travel_timing(rows[:3])["acquisitions"] == []


def test_same_ship_old_equipment_does_not_calibrate_the_new_configuration():
    facts, selected, plan = evidence()
    selected.update(admissible_loadout_ids=[6, 7], travel_signature="new-configuration")
    facts["travel_timing"] = {
        "configurations": [
            {
                "loadout_event_id": 6,
                "travel_signature": "old-configuration",
                "jump_seconds": 999,
                "jump_sample_count": 5,
            },
        ],
        "acquisitions": [
            {
                "loadout_event_id": 6,
                "travel_signature": "old-configuration",
                "market_id": 10,
                "commodity": "soontillrelics",
                "seconds": 999,
                "source_refs": [1, 2],
            },
        ],
    }
    result = rare_forecast.estimate(facts, selected, plan)
    assert result["duration_seconds"] == 960
    assert result["timing"]["jump_basis"] == "planning_assumption"
    assert result["timing"]["purchase_source_refs"] == []
    for key in ("configurations", "acquisitions"):
        facts["travel_timing"][key][0]["travel_signature"] = "new-configuration"
    result = rare_forecast.estimate(facts, selected, plan)
    assert result["timing"]["jump_seconds"] == 999
    assert result["timing"]["purchase_handling_seconds"] == 999


@pytest.mark.parametrize("bad", [0, -1, float("inf"), float("nan"), True])
def test_invalid_assumptions_are_rejected(bad):
    with pytest.raises(ValueError):
        travel_estimates.TravelAssumptions(jump_seconds=bad)


def test_custom_planning_assumptions_change_duration_without_a_game_rule():
    result = rare_forecast.estimate(*evidence(), assumptions=travel_estimates.TravelAssumptions(40, 120))
    assert result["duration_seconds"] == 480


def test_catalogue_can_use_paired_sale_with_unknown_origin_but_never_explicit_carrier():
    facts, selected, plan = evidence()
    group = facts["groups"][0]
    group["source_market_id"] = None
    group["limitations"].extend(["origin_unknown", "carrier_origin_unknown", "rarity_unknown"])
    result = rare_forecast.estimate(facts, selected, plan)
    assert result["merits"] == 400
    assert result["reference"]["origin_unknown"] is True
    group["limitations"].append("from_carrier")
    assert rare_forecast.estimate(facts, selected, plan)["merits"] is None


@pytest.mark.parametrize("symbol,expected", [("soontillrelics", 400), ("newrare", None)])
def test_later_native_identity_cannot_change_which_personal_payment_qualifies(symbol, expected):
    facts, selected, plan = evidence()
    group = facts["groups"][0]
    group.update(commodity=symbol)
    group["limitations"].append("rarity_observed_after")
    offer = plan["planning_offers"][0]
    offer["commodity"] = symbol
    circuit = next(rare_forecast._planning_circuits(plan, selected))
    circuit["planning_assumptions"].remove("catalogue_rarity")
    circuit["evidence"]["rarity"] = {
        "status": "explicit",
        "commodity": symbol,
        "value": True,
        "market_id": 999,
        "observed_at": "2026-11-06T08:30:00Z",
    }
    result = rare_forecast.estimate(facts, selected, {"proposals": [{"circuit": circuit}]})
    assert result["merits"] == expected


def acquisition_evidence():
    facts, selected, plan = evidence()
    current = {"effect": "acquisition", "target_power": None, "state": "Unoccupied", "player_power": "Power"}
    facts["current"] = dict(current)
    group = facts["groups"][0]
    group.update(context=dict(current), source_market_id=None)
    group["limitations"].extend(["origin_unknown", "carrier_origin_unknown", "rarity_unknown"])
    return facts, selected, plan


def test_observed_absence_of_controller_calibrates_an_unoccupied_acquisition():
    inputs = acquisition_evidence()
    before = deepcopy(inputs)
    result = rare_forecast.estimate(*inputs)
    assert result["merits"] == 400 and result["merits_per_hour"] == 1500
    assert result["reference"]["origin_unknown"] is True
    assert result["reference"]["context_assumptions"] == []
    assert inputs == before


@pytest.mark.parametrize("side", ["historical", "current"])
@pytest.mark.parametrize(
    "field,value", [("state", None), ("player_power", None), ("effect", None), ("target_power", "Power")]
)
def test_unoccupied_absence_does_not_admit_missing_or_contradictory_context(side, field, value):
    facts, selected, plan = acquisition_evidence()
    context = facts["current"] if side == "current" else facts["groups"][0]["context"]
    context[field] = value
    result = rare_forecast.estimate(facts, selected, plan)
    assert result["quantity"] == 80 and result["duration_seconds"] == 960
    assert result["merits"] is result["merits_per_hour"] is None


@pytest.mark.parametrize("refusal", ["from_carrier", "shared_payment_identity", "concurrent_payment_sources"])
def test_observed_absence_preserves_payment_and_origin_refusals(refusal):
    facts, selected, plan = acquisition_evidence()
    facts["groups"][0]["limitations"].append(refusal)
    assert rare_forecast.estimate(facts, selected, plan)["merits"] is None


def historical_evidence():
    facts, selected, plan = evidence()
    facts["coverage"] = {"start": "2026-11-01T00:00:00Z", "end": "2026-11-06T12:00:00Z"}
    facts["current"].update(effect="acquisition", state="Unoccupied", target_power=None)
    group = facts["groups"][0]
    group.update(lot_count=1, recorded_merits=400, source_market_id=None)
    group["limitations"].extend(["origin_unknown", "carrier_origin_unknown", "rarity_unknown"])
    return facts, selected, plan


def test_changed_state_attaches_a_dated_what_if_without_changing_current_rate():
    inputs = historical_evidence()
    before = deepcopy(inputs)
    result = rare_forecast.estimate(*inputs)
    assert result["merits"] is result["merits_per_hour"] is result["reference"] is None
    projection = result["historical_projection"]
    assert projection["merits"] == 400 and projection["merits_per_hour"] == 1500
    assert projection["quantity"] == 80 and projection["duration_seconds"] == 960
    assert projection["reference"]["historical_state"] == "Fortified"
    assert projection["reference"]["current_state"] == "Unoccupied"
    assert projection["reference"]["last_at"] == "2026-11-04T18:00:00Z"
    assert inputs == before


@pytest.mark.parametrize(
    "case",
    [
        "quantity",
        "port",
        "scope",
        "shared",
        "concurrent",
        "carrier",
        "date",
        "future",
        "actor",
        "state",
        "count",
        "eligibility",
    ],
)
def test_historical_projection_preserves_quantity_payment_scope_and_context_bounds(case):
    facts, selected, plan = historical_evidence()
    group = facts["groups"][0]
    if case == "quantity":
        selected["capacity"] = 40
    elif case == "port":
        group["sale_market_id"] = 21
    elif case == "scope":
        facts["forecast_payment_scopes"] = {}
    elif case in {"shared", "concurrent", "carrier"}:
        group["limitations"].append(
            {
                "shared": "shared_payment_identity",
                "concurrent": "concurrent_payment_sources",
                "carrier": "from_carrier",
            }[case]
        )
    elif case in {"date", "future"}:
        group["first_at"] = group["last_at"] = "not-a-date" if case == "date" else "2026-11-07T12:00:00Z"
    elif case == "actor":
        group["context"]["player_power"] = "Other"
    elif case == "state":
        group["context"]["state"] = None
    elif case == "count":
        group["lot_count"] = 2
    else:
        facts["eligibility"]["effect_eligibility"] = "unknown"
    result = rare_forecast.estimate(facts, selected, plan)
    assert result["merits_per_hour"] is None
    assert "historical_projection" not in result


def test_historical_projection_does_not_choose_a_route_for_its_past_reward():
    facts, selected, plan = historical_evidence()
    first = deepcopy(plan["planning_offers"][0])
    first["destination"]["market_id"] = 99
    plan["planning_offers"].insert(0, first)
    result = rare_forecast.estimate(facts, selected, plan)
    assert result["destination"]["market_id"] == 99
    assert result["merits_per_hour"] is None and "historical_projection" not in result


def test_current_compatible_gain_has_priority_over_historical_what_if():
    facts, selected, plan = historical_evidence()
    current = deepcopy(facts["groups"][0])
    current["context"] = dict(facts["current"])
    facts["groups"].append(current)
    result = rare_forecast.estimate(facts, selected, plan)
    assert result["merits_per_hour"] == 1500 and "historical_projection" not in result


def test_zero_historical_gain_is_a_known_zero_at_the_pure_model_boundary():
    facts, selected, plan = historical_evidence()
    facts["groups"][0].update(recorded_merits=0, observed_merits_per_ton=0)
    result = rare_forecast.estimate(facts, selected, plan)
    assert result["merits_per_hour"] is None
    assert result["historical_projection"]["merits_per_hour"] == 0


@pytest.mark.parametrize("code", ["fr", "en"])
def test_historical_what_if_is_explicit_in_the_row_and_dated_detail(code):
    facts, selected, plan = historical_evidence()
    facts["activity_key"] = "sell_rare_goods"
    packet = [
        {
            "activity_key": "sell_rare_goods",
            "rare_plan_owner": "native_circuit",
            "conditions": {"rare_eligibility": "eligible", "reason_codes": [], "blockers": []},
        }
    ]
    item = ship_activity_estimates.automatic_evaluations(
        packet, [facts], {"selected": selected}, plans={"sell_rare_goods": plan}
    )[0]
    before = deepcopy(item)
    language = i18n.lang(code)
    figure, source, _ = activity_scenario_present.summary(item, lang=language, terms_code="en")
    assert ("Si ce gain historique" if code == "fr" else "If this historical merit gain") in figure
    assert "Source → Target" in source
    sections = activity_scenario_present.details([item], lang=language, terms_code="en")
    text = sheet.render_text(sheet.Document("Synthetic", "", [], sections))
    assert (
        "Le rendement actuel n'est pas estimé" if code == "fr" else "The current merit rate is not estimated"
    ) in text
    assert "400" in text and "80" in text
    assert "2026" in text
    assert item == before
    assert item["automatic"]["merits_per_hour"] is item["automatic"]["merits"] is None
    item["automatic"]["stale"] = True
    stale = activity_scenario_present.summary(item, lang=language, terms_code="en")[0]
    assert ("Si ce gain historique" if code == "fr" else "If this historical merit gain") not in stale


def test_missing_destination_price_does_not_discard_a_qualified_reward_reference():
    facts, selected, plan = evidence()
    offer = plan["planning_offers"][0]
    offer.update(bid=None, sale_price_at=None)
    result = rare_forecast.estimate(facts, selected, plan)
    assert result["merits_per_hour"] == 1500
    assert result["sale_quote"]["price"] is None
    assert result["sale_quote"]["observed_at"] is None


def test_owner_admitted_role_ranges_replace_native_maximum_per_leg():
    facts, selected, plan = evidence()
    plan["planning_offers"][0].update(range_empty_ly=60, range_laden_ly=30)
    result = rare_forecast.estimate(facts, selected, plan)
    assert result["timing"]["jumps"] == [2, 4]
    assert result["timing"]["range_bases"] == ["declared", "declared"]
    assert "optimistic_native_range" not in result["assumptions"]


def test_what_to_do_native_row_uses_prospective_estimate_and_keeps_pp_guard():
    facts, selected, plan = evidence()
    facts["activity_key"] = "sell_rare_goods"
    packet = [
        {
            "activity_key": "sell_rare_goods",
            "rare_plan_owner": "native_circuit",
            "conditions": {"rare_eligibility": "eligible", "reason_codes": [], "blockers": []},
        }
    ]
    evaluated = ship_activity_estimates.automatic_evaluations(
        packet, [facts], {"selected": selected}, plans={"sell_rare_goods": plan}
    )[0]
    figure, source, decision = activity_scenario_present.summary(evaluated)
    assert "1\u202f500" in figure or "1\xa0500" in figure or "1,500" in figure or "1500" in figure
    assert "80" in source and "Source" in source
    assert "60" in decision and "300" in decision
    packet[0]["conditions"]["rare_eligibility"] = "ineligible"
    refused = ship_activity_estimates.automatic_evaluations(
        packet, [facts], {"selected": selected}, plans={"sell_rare_goods": plan}
    )[0]
    assert refused["automatic"]["merits_per_hour"] is None
    assert refused["automatic"]["forecast"]["status"] == "blocked"
