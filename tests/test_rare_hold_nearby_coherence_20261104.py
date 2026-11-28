# SPDX-License-Identifier: GPL-3.0-or-later
"""The inherited and nearby proposals share the canonical synthetic hold."""

from dataclasses import replace

import pytest

from emerit import rare_ship_plan
from emerit.rare_plan_hint import OriginHint
from tests.test_rare_circuits import ASK, BID, CONTEXT, plan
from tests.test_rare_nearby_plan_domain_20261104 import _hint, _hint_only_origin, _mask_with_recent_captures
from tests.test_rare_role_reader import context as role_context
from tests.test_rare_ship_plan import CANDIDATE, NOW, RULES, fixture, selected


def _read(conn, ship, hint=None):
    return rare_ship_plan.load(
        conn, RULES, now=NOW, system_address=1, selected=ship, candidate=CANDIDATE, nearby_hint=hint
    )


@pytest.mark.parametrize(
    ("changes", "expected_quantity", "scenario", "inconsistent"),
    [
        ({"is_current": False}, 20, "empty_hold_plan", False),
        ({"is_current": True, "cargo_qualified": False}, None, "unknown_current_hold", False),
        (
            {"is_current": True, "cargo_qualified": True, "free_capacity": 3, "cargo_count": 17},
            3,
            "received_free_hold",
            False,
        ),
        ({"is_current": True, "cargo_qualified": True, "free_capacity": 3}, 3, "received_free_hold", False),
        (
            {"is_current": True, "cargo_qualified": True, "free_capacity": 17, "cargo_count": 10},
            None,
            "inconsistent_current_hold",
            True,
        ),
        (
            {"is_current": True, "cargo_qualified": True, "free_capacity": 21, "cargo_count": None},
            None,
            "inconsistent_current_hold",
            True,
        ),
        (
            {"is_current": True, "cargo_qualified": True, "free_capacity": 3, "cargo_count": -1},
            None,
            "unknown_current_hold",
            False,
        ),
        (
            {"is_current": True, "cargo_qualified": True, "free_capacity": 3, "cargo_count": False},
            None,
            "unknown_current_hold",
            False,
        ),
        (
            {"is_current": True, "cargo_qualified": True, "free_capacity": 3, "cargo_count": "17"},
            None,
            "unknown_current_hold",
            False,
        ),
        (
            {"is_current": True, "cargo_qualified": True, "free_capacity": 0, "cargo_count": 20},
            0,
            "received_free_hold",
            False,
        ),
    ],
)
def test_both_simple_paths_use_same_canonical_hold(conn, changes, expected_quantity, scenario, inconsistent):
    fixture(conn)
    _hint_only_origin(conn)
    _mask_with_recent_captures(conn)
    ship = selected(**changes)
    baseline = _read(conn, ship)
    extended = _read(conn, ship, _hint(OriginHint(12, "hintrare", 3)))
    assert baseline["scenario"] == extended["scenario"] == scenario
    assert extended["nearby_extension"]["status"] == "added"
    assert extended["proposals"][:-1] == baseline["proposals"]
    assert len(extended["proposals"]) == 2
    for proposal in extended["proposals"]:
        circuit = proposal["circuit"]
        assert proposal["quantity"] == circuit["quantity"] == expected_quantity
        assert proposal["status"] == circuit["status"]
        for field in ("purchase_credits", "sale_credits", "profit_credits"):
            assert proposal[field] == circuit["commercial"][field]
        assert ("cargo_load_inconsistent" in circuit["reasons"]) is inconsistent
        if expected_quantity is None:
            assert "cargo_load_unknown" in circuit["reasons"]
            assert "cargo_load_unknown" in proposal["reasons"]
            assert proposal["profit_credits"] is None
        elif expected_quantity == 0:
            assert circuit["status"] == "impossible" and "purchase_limit_zero" in circuit["reasons"]


@pytest.mark.parametrize("limit", ["stock", "demand"])
def test_proven_zero_in_canonical_circuit_precedes_unknown_hold(limit):
    context = replace(CONTEXT, usable_space=None, retained_cargo=None, scenario="inconsistent_current_hold")
    values = (
        {"ask": replace(ASK, quantity=0)}
        if limit == "stock"
        else {"bid": replace(BID, quantity=0), "demand_limits_sale": True}
    )
    circuit = plan(context=context, **values)
    assert circuit.quantity == 0 and circuit.status == "impossible"
    assert {"cargo_load_unknown", "cargo_load_inconsistent", "purchase_limit_zero"} <= set(circuit.reasons)


@pytest.mark.parametrize("reserves,expected", [(None, None), (0, 30), (200, 0)])
def test_future_budget_keeps_same_values_in_both_paths(conn, settings, reserves, expected):
    fixture(conn)
    _hint_only_origin(conn)
    _mask_with_recent_captures(conn)
    role = role_context(conn, settings, reserves=reserves)

    def read(hint=None):
        return rare_ship_plan.load(
            conn,
            RULES,
            now=NOW,
            system_address=1,
            candidate=CANDIDATE,
            planning_context=role.planning,
            source_dataset_id=role.source_dataset_id,
            nearby_hint=hint,
        )

    baseline = read()
    extended = read(_hint(OriginHint(12, "hintrare", 3)))
    assert extended["proposals"][:-1] == baseline["proposals"]
    assert extended["nearby_extension"]["status"] == "added"
    for proposal in extended["proposals"]:
        circuit = proposal["circuit"]
        assert proposal["quantity"] == circuit["quantity"] == expected
        assert "cargo_load_inconsistent" not in circuit["reasons"]
        assert proposal["status"] == circuit["status"]
        for field in ("purchase_credits", "sale_credits", "profit_credits"):
            assert proposal[field] == circuit["commercial"][field]
