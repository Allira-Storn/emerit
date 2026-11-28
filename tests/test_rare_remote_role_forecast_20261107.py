# SPDX-License-Identifier: GPL-3.0-or-later
"""Future rare roles keep declared load bounds separate from observed fleet."""

from copy import deepcopy
from dataclasses import replace

import pytest

from emerit import rare_circuits, rare_forecast, rare_remote_forecast, rare_role_context
from emerit.rules import load_rules
from tests.test_rare_remote_forecast import NOW, POWER, inputs
from tests.test_rare_role_reader import context as received_role_context


def role(*, capacity=500, reserves=40, reference=500, empty=35.0, loaded=40.0):
    def evidence(value, unit):
        return rare_circuits.BudgetEvidence(value, "user", unit, "2026-11-06T08:00:00Z", "declared")

    budget = rare_circuits.FutureCargoBudget(
        evidence(capacity, "t"),
        evidence(reserves, "t"),
        "rare_goods",
        "custom",
        "synthetic-role-fingerprint",
        role_fields=(
            ("empty_range", evidence(empty, "ly")),
            ("loaded_range", evidence(loaded, "ly")),
            ("reference_load", evidence(reference, "t")),
        ),
    )
    context = rare_circuits.PlanningContext(
        source_kind="role",
        selection_key=None,
        loadout_ref=(),
        equipment_at=None,
        ship_name=None,
        ship_model="synthetic",
        scenario="future_configuration_budget",
        nominal_capacity=capacity,
        usable_space=None,
        retained_cargo=None,
        cargo_at=None,
        required_pad="M",
        reference_maximum_range=None,
        future_budget=budget,
    )
    owner = rare_role_context.RareRoleContext("received", (), context, ("valid", "synthetic-role-fingerprint"))
    selected = {
        "status": "received",
        "source_kind": "role",
        "role_identity": owner.semantic_key,
        "selection_key": None,
        "capacity": capacity,
        "required_pad": "M",
        "maximum_jump_range": None,
    }
    return owner, selected


def received():
    discovery, _ship = inputs()
    discovery["purchase"]["quote"].update(supply=480, obs_id=10, source="synthetic")
    discovery["purchase"]["rarity"] = {"status": "missing", "value": None, "observations": []}
    discovery["offers"][0]["quote"].update(demand=1000, obs_id=20, source="synthetic")
    return discovery


def estimate(discovery, owner, selected, *, departure=None, rules=None, facts_b=None):
    return rare_remote_forecast.estimate(
        discovery,
        selected,
        role_context=owner,
        departure=departure if departure is not None else {"system_address": 1},
        rules=rules or load_rules(),
        power=POWER,
        now=NOW,
        facts_b=facts_b,
    )


def test_future_budget_and_both_load_bounds_are_retained_without_fake_ship():
    owner, selected = role()
    discovery = received()
    before = deepcopy((owner, selected, discovery))
    result = estimate(discovery, owner, selected)
    assert result["source_kind"] == "role" and result["role_identity"] == owner.semantic_key
    assert result["ship_key"] is None and result["status"] == "conditional"
    best = result["best"]
    circuit = best["circuit"]
    assert circuit["quantity"] == best["forecast"]["quantity"] == 460
    assert circuit["limits"]["future_purchase_budget"] == 460
    outbound, loaded = (leg["declared_geometry"] for leg in circuit["legs"])
    assert (outbound["cargo_lower"], outbound["cargo_upper"], outbound["range_ly"]) == (0, 40, 35)
    assert (loaded["cargo_lower"], loaded["cargo_upper"], loaded["range_ly"]) == (460, 500, 40)
    assert "planned_empty_hold" not in circuit["planning_assumptions"]
    assert "planned_empty_hold" not in best["forecast"]["assumptions"]
    assert best["trips"]["first_sale"]["duration_seconds"] > 0
    assert (owner, selected, discovery) == before


def test_real_declared_role_without_loadout_is_admitted(conn, settings):
    owner = received_role_context(conn, settings, capacity=500, reserves=40)
    selected = {
        "status": "received",
        "source_kind": "role",
        "role_identity": owner.semantic_key,
        "selection_key": None,
        "capacity": owner.planning.nominal_capacity,
        "required_pad": owner.planning.required_pad,
        "maximum_jump_range": None,
    }
    result = estimate(received(), owner, selected)
    assert owner.planning.selection_key is None and owner.planning.loadout_ref == ()
    assert result["best"]["circuit"]["quantity"] == 460 and result["ship_key"] is None
    assert result["best"]["trips"]["repeat"]["duration_seconds"] is None


def test_reference_below_high_load_never_uses_optimistic_maximum():
    owner, selected = role(reference=499)
    result = estimate(received(), owner, selected)
    best = result["best"]
    assert best["circuit"]["quantity"] == 460
    assert best["circuit"]["legs"][1]["declared_geometry"]["status"] == "unavailable"
    assert best["trips"]["repeat"]["duration_seconds"] is None
    assert best["forecast"]["merits_per_hour"] is None
    selected_with_maximum = {**selected, "maximum_jump_range": 99}
    trips = rare_forecast.estimate_trip_times(
        {}, selected_with_maximum, best["circuit"], departure={"system_address": 1}
    )
    assert trips["repeat"]["duration_seconds"] is None


@pytest.mark.parametrize(
    ("capacity", "reserves", "reason"),
    [
        (None, 40, "future_budget_unknown"),
        (500, None, "future_budget_unknown"),
        (500, 501, "future_budget_invalid"),
        (500, 500, "future_budget_zero"),
    ],
)
def test_unknown_invalid_and_zero_budgets_remain_distinct(capacity, reserves, reason):
    owner, selected = role(capacity=capacity, reserves=reserves)
    result = estimate(received(), owner, selected)
    assert result["best"] is None and result["reasons"] == [reason]


def test_zero_reserve_uses_empty_range_and_distinct_first_trip():
    owner, selected = role(reserves=0)
    discovery = received()
    result = estimate(discovery, owner, selected, departure={"system_address": 3, "coordinates": (45, 0, 0)})
    assert result["best"]["circuit"]["legs"][0]["declared_geometry"]["range_ly"] == 35
    assert result["best"]["trips"]["first_sale"]["duration_seconds"] is None
    assert result["best"]["trips"]["repeat"]["duration_seconds"] is not None


@pytest.mark.parametrize("change", ["not_catalogue", "conflict", "unverified", "missing_proof", "bad_identity"])
def test_catalogue_rarity_is_not_fabricated(change):
    owner, selected = role()
    discovery = received()
    if change == "not_catalogue":
        discovery["purchase"]["quote"]["commodity"] = "waterpurifiers"
    elif change == "conflict":
        discovery["purchase"]["rarity"] = {"status": "explicit", "value": False}
    elif change == "unverified":
        discovery["purchase"]["rarity"] = {"status": "budget_exhausted", "value": None}
    elif change == "missing_proof":
        discovery["purchase"].pop("rarity")
    else:
        selected["role_identity"] = ("different-role",)
    result = estimate(discovery, owner, selected)
    assert result["best"] is None and result["purchase"] is None


def test_no_session_or_foreign_measurements_are_borrowed():
    owner, selected = role()
    facts = {
        "groups": [{"observed_merits_per_ton": 999}],
        "travel_timing": {"configurations": [{"loadout_event_id": 99, "jump_seconds": 1}]},
    }
    result = estimate(received(), owner, selected, facts_b=facts)
    forecast = result["best"]["forecast"]
    assert forecast["reference"] is None and forecast["timing"]["jump_basis"] == "planning_assumption"
    assert result["ship_key"] is None


def test_sale_demand_guard_keeps_unknown_separate_from_zero():
    owner, selected = role()
    rules = load_rules()
    rules = replace(rules, state_prices=replace(rules.state_prices, demand_limits_sale=True))
    discovery = received()
    discovery["offers"][0]["quote"]["demand"] = 300
    assert estimate(discovery, owner, selected, rules=rules)["best"]["circuit"]["quantity"] == 300
    for value in (None, 0):
        discovery["offers"][0]["quote"]["demand"] = value
        assert estimate(discovery, owner, selected, rules=rules)["best"] is None


@pytest.mark.parametrize("reference", [499, 501, None])
def test_invalid_or_missing_reference_never_creates_loaded_duration(reference):
    owner, selected = role(reference=reference)
    result = estimate(received(), owner, selected)
    geometry = result["best"]["circuit"]["legs"][1]["declared_geometry"]
    assert geometry["status"] == "unavailable" and geometry["range_ly"] is None
    assert result["best"]["trips"]["repeat"]["duration_seconds"] is None


def test_catalogue_and_observed_rarity_remain_distinct_and_dated():
    owner, selected = role()
    discovery = received()
    discovery["purchase"]["rarity"] = {
        "status": "explicit",
        "value": True,
        "market_id": 10,
        "relation": "after",
        "observed_at": "2026-11-06T08:30:00Z",
        "observations": [],
    }
    assert estimate(discovery, owner, selected)["best"] is not None
    discovery["purchase"]["rarity_source"] = "observed"
    assert estimate(discovery, owner, selected)["purchase"] is None
    discovery["purchase"]["rarity"].update(relation="at_or_before", observed_at="2026-11-06T07:30:00Z")
    result = estimate(discovery, owner, selected)
    assert result["best"] is not None
    assert "catalogue_rarity" not in result["best"]["circuit"]["planning_assumptions"]


@pytest.mark.parametrize("case", ["upper_symbol", "wrong_market", "missing_quote_id", "missing_role"])
def test_future_owner_and_quotes_must_remain_exact(case):
    owner, selected = role()
    discovery = received()
    if case == "upper_symbol":
        discovery["purchase"]["quote"]["commodity"] = "SoontillRelics"
    elif case == "wrong_market":
        discovery["purchase"]["rarity"]["market_id"] = 999
    elif case == "missing_quote_id":
        discovery["purchase"]["quote"].pop("obs_id")
    else:
        owner = None
    result = estimate(discovery, owner, selected)
    assert result["best"] is None


def test_future_forecast_keeps_buyer_powerplay_guard():
    owner, selected = role()
    discovery = received()
    discovery["offers"][0]["candidate"]["rare_acquisition_power_present"] = False
    result = estimate(discovery, owner, selected)
    assert result["best"] is None and result["purchase"] is not None
