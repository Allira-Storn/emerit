# SPDX-License-Identifier: GPL-3.0-or-later
"""Future allocation evidence never certifies the ship's present cargo."""

import hashlib
import json
from dataclasses import FrozenInstanceError, replace

import pytest

from emerit import rare_circuits as circuits
from tests.test_rare_circuits import ASK, BID, CONTEXT, plan


def budget(capacity=200, reserves=20):
    return circuits.FutureCargoBudget(
        circuits.BudgetEvidence(capacity, "user", "t", source="synthetic capacity"),
        circuits.BudgetEvidence(reserves, "user", "t", source="synthetic reserve"),
        "long_range_cargo",
        "custom",
        "synthetic-role",
    )


def future(capacity=200, reserves=20):
    return replace(
        CONTEXT,
        source_kind="role",
        selection_key=None,
        loadout_ref=(),
        equipment_at=None,
        ship_name=None,
        scenario="future_configuration_budget",
        nominal_capacity=capacity,
        usable_space=None,
        retained_cargo=None,
        cargo_at=None,
        reference_maximum_range=None,
        future_budget=budget(capacity, reserves),
    )


def test_future_quantity_and_profit_are_useful_without_fabricating_any_physical_load():
    result = plan(context=future())
    assert result.quantity == 30 and result.commercial.profit_credits == 12000
    assert result.limits.future_purchase_budget == 180 and result.limits.free_space is None
    assert [leg.cargo_load for leg in result.legs] == [None, None] and result.closing_load is None
    assert result.duration_seconds is result.merits_per_hour is result.commercial.net_profit_credits is None
    assert "future_budget_condition_required" in result.reasons
    assert result.source_context.future_budget.reserves.value == 20
    assert result.minimum_standard_jumps is None


@pytest.mark.parametrize(
    "capacity,reserves,quantity,status",
    [
        (200, None, None, "incomplete"),
        (None, 20, None, "incomplete"),
        (20, 0, 20, "conditional"),
        (20, 20, 0, "impossible"),
        (20, 21, None, "impossible"),
    ],
)
def test_unknown_zero_and_invalid_allocations_are_not_clamped(capacity, reserves, quantity, status):
    result = plan(context=future(capacity, reserves))
    assert result.quantity == quantity and result.status == status
    assert result.limits.free_space is None and result.closing_load is None
    if reserves == 21:
        assert "future_budget_invalid" in result.reasons


@pytest.mark.parametrize("capacity,reserves", [(True, 0), (20, False), (-1, 0), (20, 1.0)])
def test_budget_counts_are_strict_integers(capacity, reserves):
    with pytest.raises(TypeError):
        budget(capacity, reserves)


def test_budget_and_nested_provenance_are_deeply_immutable():
    received = budget()
    with pytest.raises(FrozenInstanceError):
        received.reserves.value = 7
    with pytest.raises(TypeError):
        replace(received, role_fields=(("model", {"value": "python"}),))
    from emerit.ship_roles import EvidenceValue

    with pytest.raises(TypeError):
        replace(received, role_fields=(("capacity", EvidenceValue(200)),))
    packet = plan(context=future()).packet()
    packet["source_context"]["future_budget"]["reserves"]["value"] = 199
    assert received.reserves.value == 20


def test_d301_session_packet_matches_received_positive_parent_without_new_keys():
    # Canonical JSON of the admitted parent packet864CCF5F; no private file needed.
    packet = plan().packet()
    digest = hashlib.sha256(json.dumps(packet, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert digest == "ee750e0bab951f0a44d0af25fbe402b8ff4865474cb7e6a3bed3184423d97349"
    assert "future_budget" not in packet["source_context"]
    assert "future_purchase_budget" not in packet["limits"]


def test_future_budget_obeys_stock_demand_and_actual_zero_or_loss_quotes():
    assert plan(context=future(), ask=replace(ASK, quantity=0)).quantity == 0
    assert plan(context=future(), ask=replace(ASK, quantity=None)).quantity is None
    assert plan(context=future(), bid=replace(BID, quantity=2), demand_limits_sale=True).quantity == 2
    result = plan(context=future(), ask=replace(ASK, price=0), bid=replace(BID, price=0))
    assert result.commercial.purchase_credits == result.commercial.profit_credits == 0
    assert plan(context=future(), bid=replace(BID, price=0)).commercial.profit_credits == -3000
