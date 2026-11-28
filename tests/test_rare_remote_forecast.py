# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic composition of a received remote buyer and central forecast."""

from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from emerit import rare_remote_forecast, ship_role_reader, ship_roles
from emerit.rules import load_rules
from tests.test_rare_forecast import evidence

NOW = datetime(2026, 11, 6, 9, tzinfo=UTC)
POWER = "Arissa Lavigny-Duval"


def inputs():
    _, ship, _ = evidence()
    origin = {"system_address": 1, "market_id": 10, "system_name": "Source", "coordinates": (0, 0, 0)}
    target = {"system_address": 2, "market_id": 20, "system_name": "Target", "coordinates": (120, 0, 0)}
    buyer = {
        "port": target,
        "quote": {
            "market_id": 20,
            "commodity": "soontillrelics",
            "sell_price": 2000,
            "demand": 40,
            "observed_at": "2026-11-06T08:00:00Z",
        },
        "candidate": {
            "pp_activity": "acquisition",
            "powerplay_state": "Unoccupied",
            "controlling_power": None,
            "rare_acquisition_power_present": True,
        },
        "distance_ly": 120.0,
        "eligibility": "eligible",
    }
    received = {
        "status": "conditional",
        "at": "2026-11-06T09:00:00Z",
        "power": POWER,
        "purchase": {
            "port": origin,
            "quote": {
                "market_id": 10,
                "commodity": "soontillrelics",
                "buy_price": 1000,
                "supply": 80,
                "observed_at": "2026-11-06T08:00:00Z",
            },
            "rarity_source": "catalogue",
        },
        "offers": [buyer],
        "leads": [],
        "coverage": {"complete": False, "truncated": True},
        "reasons": [],
    }
    return received, ship


@pytest.mark.parametrize(
    ("departure", "first_seconds"),
    [
        ({"system_address": 3, "coordinates": (45, 0, 0), "outbound_load_matches": True}, 840),
        ({"system_address": 1}, 780),
        ({"system_address": 2, "outbound_load_matches": True}, 960),
    ],
)
def test_routes_and_rule_based_merits_keep_source_inputs(departure, first_seconds):
    received, ship = inputs()
    before = deepcopy((received, ship, departure))
    result = rare_remote_forecast.estimate(
        received, ship, departure=departure, rules=load_rules(), power=POWER, now=NOW
    )
    assert result["status"] == "conditional"
    best = result["best"]
    assert best["trips"]["first_sale"]["duration_seconds"] == first_seconds
    assert best["trips"]["repeat"]["duration_seconds"] == 960
    assert best["forecast"]["quantity"] == 80
    assert best["forecast"]["rule_projection"]["merits"] == [80, 160]
    assert best["forecast"]["reference"] is None
    assert "historical_projection" not in best["forecast"]
    assert result["coverage"]["truncated"] is True
    assert (received, ship, departure) == before


@pytest.mark.parametrize("case", ["unknown", "ineligible", "missing_presence", "contradictory", "only_leads"])
def test_unknown_or_ineligible_buyer_does_not_erase_purchase(case):
    received, ship = inputs()
    offer = received["offers"][0]
    if case in {"unknown", "ineligible"}:
        offer["eligibility"] = case
    elif case == "missing_presence":
        offer["candidate"]["rare_acquisition_power_present"] = None
    elif case == "contradictory":
        offer["candidate"]["rare_acquisition_power_present"] = False
    else:
        received["leads"] = received.pop("offers")
        received["offers"] = []
    result = rare_remote_forecast.estimate(
        received, ship, departure={"system_address": 1}, rules=load_rules(), power=POWER, now=NOW
    )
    assert result["best"] is None and result["purchase"] == received["purchase"]


def test_demand_limit_and_ship_capacity_are_applied_without_guessing():
    received, ship = inputs()
    ship["capacity"] = 55
    rules = load_rules()
    rules = replace(rules, state_prices=replace(rules.state_prices, demand_limits_sale=True))
    result = rare_remote_forecast.estimate(
        received, ship, departure={"system_address": 1}, rules=rules, power=POWER, now=NOW
    )
    assert result["best"]["forecast"]["quantity"] == 40
    assert result["best"]["forecast"]["rule_projection"]["merits"] == [40, 80]
    received["offers"][0]["quote"]["demand"] = None
    assert (
        rare_remote_forecast.estimate(
            received, ship, departure={"system_address": 1}, rules=rules, power=POWER, now=NOW
        )["best"]
        is None
    )


@pytest.mark.parametrize("case", ["future", "different_symbol", "same_system", "bad_distance", "missing_stock"])
def test_invalid_or_incompatible_received_evidence_is_not_projected(case):
    received, ship = inputs()
    if case == "future":
        received["offers"][0]["quote"]["observed_at"] = "2026-11-07T08:00:00Z"
    elif case == "different_symbol":
        received["offers"][0]["quote"]["commodity"] = "waterpurifiers"
    elif case == "same_system":
        received["offers"][0]["port"]["system_address"] = 1
    elif case == "bad_distance":
        received["offers"][0]["distance_ly"] = float("inf")
    else:
        received["purchase"]["quote"]["supply"] = None
    result = rare_remote_forecast.estimate(
        received, ship, departure={"system_address": 1}, rules=load_rules(), power=POWER, now=NOW
    )
    assert result["best"] is None


def test_rate_selects_buyer_from_examined_offers_and_missing_departure_stays_unknown():
    received, ship = inputs()
    second = deepcopy(received["offers"][0])
    second["port"].update(system_address=4, market_id=21)
    second["quote"].update(market_id=21, sell_price=4000)
    received["offers"].append(second)
    result = rare_remote_forecast.estimate(received, ship, departure=None, rules=load_rules(), power=POWER, now=NOW)
    assert result["best"]["offer"]["port"]["market_id"] == 21
    assert result["best"]["trips"]["first_sale"]["duration_seconds"] is None
    assert result["best"]["trips"]["repeat"]["duration_seconds"] == 960


def test_observed_rarity_is_not_mislabelled_as_catalogue():
    received, ship = inputs()
    received["purchase"]["rarity_source"] = "observed"
    result = rare_remote_forecast.estimate(
        received, ship, departure={"system_address": 1}, rules=load_rules(), power=POWER, now=NOW
    )
    assert result["best"]["forecast"]["rule_projection"]["merits"] == [80, 160]
    assert "catalogue_rarity" not in result["best"]["forecast"]["assumptions"]


def test_missing_range_keeps_route_and_unknown_durations():
    received, ship = inputs()
    ship.pop("maximum_jump_range")
    result = rare_remote_forecast.estimate(
        received, ship, departure={"system_address": 1}, rules=load_rules(), power=POWER, now=NOW
    )
    assert result["best"] is not None
    assert result["best"]["trips"]["repeat"]["duration_seconds"] is None
    assert result["best"]["trips"]["first_sale"]["duration_seconds"] is None


def buyer_facts():
    facts, _, _ = evidence()
    context = {
        "effect": "acquisition",
        "state": "Unoccupied",
        "target_power": None,
        "player_power": POWER,
        "rare_acquisition_power_present": True,
    }
    facts.update(system_address=2, power=POWER, at="2026-11-06T09:00:00Z", current=context)
    facts["groups"][0]["context"] = dict(context)
    return facts


def test_admitted_buyer_measurement_precedes_model_and_uses_compatible_timing():
    received, ship = inputs()
    facts = buyer_facts()
    facts["travel_timing"] = {
        "configurations": [{"loadout_event_id": 7, "jump_seconds": 90, "jump_sample_count": 2}],
        "acquisitions": [{"loadout_event_id": 7, "market_id": 10, "commodity": "soontillrelics", "seconds": 90}],
    }
    before = deepcopy(facts)
    result = rare_remote_forecast.estimate(
        received, ship, departure={"system_address": 1}, rules=load_rules(), power=POWER, now=NOW, facts_b=facts
    )
    forecast, trips = result["best"]["forecast"], result["best"]["trips"]
    assert forecast["merits"] == 400 and forecast["merits_per_hour"] == pytest.approx(400 * 3600 / 1230)
    assert forecast["reference"]["sale_event_ids"] == [50]
    assert "rule_projection" not in forecast
    assert trips["repeat"]["duration_seconds"] == 1230
    assert trips["first_sale"]["duration_seconds"] == 960
    assert facts == before


@pytest.mark.parametrize(
    "case",
    [
        "departure_address",
        "different_power",
        "different_time",
        "different_state",
        "presence_unknown",
        "missing_context",
    ],
)
def test_wrong_or_unqualified_buyer_facts_never_supply_payments_or_timings(case):
    received, ship = inputs()
    facts = buyer_facts()
    if case == "departure_address":
        facts["system_address"] = 3
    elif case == "different_power":
        facts["power"] = "Other Power"
    elif case == "different_time":
        facts["at"] = "2026-11-06T08:59:00Z"
    elif case == "different_state":
        facts["current"]["state"] = "Fortified"
    elif case == "presence_unknown":
        facts["current"]["rare_acquisition_power_present"] = None
    else:
        facts["current"].pop("target_power")
    facts["travel_timing"] = {"configurations": [{"loadout_event_id": 7, "jump_seconds": 90}]}
    result = rare_remote_forecast.estimate(
        received, ship, departure={"system_address": 1}, rules=load_rules(), power=POWER, now=NOW, facts_b=facts
    )
    forecast = result["best"]["forecast"]
    assert forecast["reference"] is None and forecast["merits"] is None
    assert forecast["rule_projection"]["merits"] == [80, 160]
    assert forecast["timing"]["jump_basis"] == "planning_assumption"


def test_unmatched_payment_scope_cannot_calibrate_buyer():
    received, ship = inputs()
    facts = buyer_facts()
    facts["forecast_payment_scopes"][50] = "0" * 64
    result = rare_remote_forecast.estimate(
        received, ship, departure={"system_address": 1}, rules=load_rules(), power=POWER, now=NOW, facts_b=facts
    )
    assert result["best"]["forecast"]["reference"] is None
    assert result["best"]["forecast"]["rule_projection"]["merits"] == [80, 160]


def test_changed_power_refuses_all_remote_offers():
    received, ship = inputs()
    received["power"] = "Other Power"
    result = rare_remote_forecast.estimate(
        received, ship, departure={"system_address": 1}, rules=load_rules(), power=POWER, now=NOW
    )
    assert result["best"] is None
    assert result["purchase"] == received["purchase"]


def test_declared_ranges_require_the_same_native_configuration():
    received, ship = inputs()
    reference = ship_roles.LoadoutReference(7, "synthetic.log", 3, "2026-11-06T08:00:00Z", "a" * 64)
    ship["loadout_ref"] = {
        "event_id": 7,
        "file_name": reference.file_name,
        "line_no": reference.line_no,
        "timestamp": reference.timestamp,
        "sha256": reference.sha256,
    }
    ship.pop("maximum_jump_range")
    role = ship_roles.ResolvedRole(
        "long_range_cargo",
        "pinned",
        ship["selection_key"],
        reference,
        (
            ("empty_range", ship_roles.EvidenceValue(60.0, "user", "ly")),
            ("loaded_range", ship_roles.EvidenceValue(30.0, "user", "ly")),
            ("reference_load", ship_roles.EvidenceValue(80, "user", "t")),
        ),
        (),
        "synthetic",
    )
    role_context = ship_roles.RoleEvaluationContext(role, "rare_goods", "synthetic")
    snapshot = ship_role_reader.Snapshot(ship_roles.RoleDocument(status="valid"), (role,), (role_context,), "synthetic")
    result = rare_remote_forecast.estimate(
        received,
        ship,
        departure={"system_address": 2, "outbound_load_matches": True},
        rules=load_rules(),
        power=POWER,
        now=NOW,
        role_snapshot=snapshot,
    )
    assert result["best"]["trips"]["repeat"]["timing"]["ranges_ly"] == [60, 30]
    assert result["best"]["trips"]["repeat"]["timing"]["jumps"] == [2, 4]
    ship["loadout_ref"]["line_no"] = 4
    changed = rare_remote_forecast.estimate(
        received,
        ship,
        departure={"system_address": 2, "outbound_load_matches": True},
        rules=load_rules(),
        power=POWER,
        now=NOW,
        role_snapshot=snapshot,
    )
    assert changed["best"]["trips"]["repeat"]["duration_seconds"] is None
