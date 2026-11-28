# SPDX-License-Identifier: GPL-3.0-or-later
"""A same-port basket shares one budget, physical pair and complete line proofs."""

from dataclasses import FrozenInstanceError, replace

import pytest

from emerit import rare_circuits as core
from tests.test_rare_circuits import AT, BUY, CONTEXT, RARITY, SALE


def context(*, capacity=200, reserves=20, future=False, reference=200):
    result = replace(CONTEXT, nominal_capacity=capacity, usable_space=capacity - reserves, retained_cargo=reserves)
    if not future:
        return result

    def proof(value, unit):
        return core.BudgetEvidence(value, "user", unit, AT, "synthetic")

    budget = core.FutureCargoBudget(
        proof(capacity, "t"),
        proof(reserves, "t"),
        "long_range_cargo",
        "custom",
        "synthetic-role",
        tuple(
            (key, proof(value, unit))
            for key, value, unit in (
                ("empty_range", 60.0, "ly"),
                ("loaded_range", 30.0, "ly"),
                ("reference_load", reference, "t"),
            )
        ),
    )
    return replace(
        result,
        source_kind="role",
        scenario="future_configuration_budget",
        usable_space=None,
        retained_cargo=None,
        cargo_at=None,
        future_budget=budget,
    )


def single(key, quantity, *, ctx=None, ask=100, bid=500, demand=100, demand_limits_sale=False, buy=BUY):
    return core.plan_two_port(
        ctx or context(),
        buy,
        SALE,
        core.Quote(key, ask, quantity, AT, 1, "synthetic-buy"),
        core.Quote(key, bid, demand, "2026-09-14T19:00:00Z", 2, "synthetic-sale"),
        RARITY,
        demand_limits_sale=demand_limits_sale,
    )


def basket(*rows, demand_limits_sale=False):
    return core.same_port_basket(tuple(rows), demand_limits_sale=demand_limits_sale)


def test_all_positive_lots_share_one_budget_pair_and_retained_load():
    a, b = single("rare_a", 30), single("rare_b", 40)
    result, issues = basket(b, a, a)
    assert issues == () and result.quantity_total == 70 and result.budget_limit == 180
    assert [line.commodity for line in result.lines] == ["rare_a", "rare_b"]
    assert [line.quantity for line in result.lines] == [30, 40]
    assert [leg.cargo_load for leg in result.legs] == [20, 90]
    assert result.closing_load == 20 and result.total_distance_ly == 240
    assert result.minimum_standard_jumps == 6 and len(result.legs) == 2
    assert result.commercial == core.Commercial(7000, 35000, 28000)
    assert result.lines[0].evidence is a.evidence and result.lines[1].evidence is b.evidence
    assert result.duration_seconds is result.merits is result.merits_per_hour is None


def test_combined_lots_over_budget_refuse_without_scaling_or_subset():
    ctx = context(capacity=70, reserves=20)
    rows = (single("rare_a", 30, ctx=ctx), single("rare_b", 40, ctx=ctx))
    assert basket(*rows) == (None, ("basket_budget_exceeded",))
    assert [row.quantity for row in rows] == [30, 40]


def test_partial_omissions_are_pair_specific_and_do_not_pollute_known_total():
    result, issues = basket(single("rare_a", 30), single("rare_b", 40), single("rare_c", None), single("rare_d", 0))
    assert issues == () and result.quantity_total == 70
    assert result.omitted_unknown_keys == ("rare_c",) and result.omitted_zero_keys == ("rare_d",)
    assert "quantity_unknown" not in result.reasons and "purchase_limit_zero" not in result.reasons


@pytest.mark.parametrize("quantity", [0, None])
def test_conflicts_are_detected_before_omissions(quantity):
    altered = single("rare_c", quantity, ask=101)
    assert basket(single("rare_a", 30), single("rare_b", 40), single("rare_c", quantity), altered) == (
        None,
        ("basket_line_conflict",),
    )


@pytest.mark.parametrize("quantity", [True, 1.5, -1, 2**63])
def test_noncanonical_quantities_are_not_unknown_or_omitted(quantity):
    bad = replace(single("rare_c", 1), quantity=quantity)
    assert basket(single("rare_a", 30), single("rare_b", 40), bad) == (None, ("basket_quantity_invalid",))


@pytest.mark.parametrize("reason", ["future_unknown_cause", "port_incompatible", "quantity_unknown"])
def test_zero_marker_never_erases_another_or_unknown_cause(reason):
    zero = single("rare_c", 0)
    zero = replace(zero, reasons=(*zero.reasons, reason))
    assert basket(single("rare_a", 30), single("rare_b", 40), zero) == (None, ("basket_context_incoherent",))


def test_zero_requires_an_actual_active_limit_and_canonical_status():
    positive = single("rare_c", 10, demand=0)
    false_zero = replace(positive, quantity=0, status="impossible", reasons=(*positive.reasons, "purchase_limit_zero"))
    assert basket(single("rare_a", 30), single("rare_b", 40), false_zero) == (None, ("basket_context_incoherent",))
    actual, _ = basket(single("rare_a", 30), single("rare_b", 40), positive)
    assert actual.quantity_total == 80 and actual.omitted_zero_keys == ()


def test_active_zero_demand_is_a_proven_omission():
    rows = (
        single("rare_a", 30, demand_limits_sale=True),
        single("rare_b", 40, demand_limits_sale=True),
        single("rare_c", 10, demand=0, demand_limits_sale=True),
    )
    result, issues = basket(*rows, demand_limits_sale=True)
    assert issues == () and result.omitted_zero_keys == ("rare_c",)
    assert basket(*rows) == (None, ("basket_context_incoherent",))


@pytest.mark.parametrize("quantity", [None, 10])
def test_impossible_unknown_or_positive_is_not_a_silent_omission(quantity):
    row = single("rare_c", quantity)
    bad = replace(row, status="impossible")
    assert basket(single("rare_a", 30), single("rare_b", 40), bad) == (None, ("basket_context_incoherent",))


def test_shared_budget_unknown_is_distinct_from_too_few_known_lines():
    ctx = replace(context(), usable_space=None, retained_cargo=None, scenario="unknown_current_hold")
    assert basket(single("rare_a", 30, ctx=ctx), single("rare_b", 40, ctx=ctx)) == (None, ("basket_budget_unknown",))
    assert basket(single("rare_a", 30), single("rare_b", None)) == (None, ("basket_insufficient_known_lines",))


@pytest.mark.parametrize("field,value", [("ship_name", "Other"), ("reference_maximum_range", 50.0)])
def test_different_contexts_cannot_share_a_budget(field, value):
    assert basket(single("rare_a", 30), single("rare_b", 40, ctx=replace(context(), **{field: value}))) == (
        None,
        ("basket_context_incoherent",),
    )


def test_limits_must_match_shared_budget_and_quote_proofs():
    row = single("rare_b", 40)
    for limits in (
        replace(row.limits, free_space=179),
        replace(row.limits, observed_stock=39),
        replace(row.limits, observed_demand=False),
    ):
        assert basket(single("rare_a", 30), replace(row, limits=limits)) == (None, ("basket_context_incoherent",))


@pytest.mark.parametrize("bid,expected", [(0, -1000), (None, None), (50, 1000)])
def test_losses_zero_prices_and_unknown_commercial_totals_are_preserved(bid, expected):
    result, issues = basket(single("rare_a", 30, bid=200), single("rare_b", 40, bid=bid))
    assert issues == () and result.quantity_total == 70
    assert result.commercial.purchase_credits == 7000
    assert result.commercial.profit_credits == expected
    assert result.commercial.net_profit_credits is None


def test_future_shared_quantity_has_all_quote_proofs_and_one_declared_model_per_leg():
    ctx = context(future=True)
    result, issues = basket(single("rare_a", 30, ctx=ctx), single("rare_b", 40, ctx=ctx))
    assert issues == () and [leg.cargo_load for leg in result.legs] == [None, None]
    out, back = [leg.declared_geometry for leg in result.legs]
    assert [(leg.cargo_lower, leg.cargo_upper) for leg in (out, back)] == [(0, 20), (70, 90)]
    assert out.bounds_evidence.lines is result.lines and back.bounds_evidence is out.bounds_evidence
    assert out.bounds_evidence.planned_quantity == 70 and out.bounds_evidence.budget_limit == 180
    assert [line.commodity for line in back.bounds_evidence.lines] == ["rare_a", "rare_b"]
    assert [leg.estimated_jumps for leg in (out, back)] == [4, 4]


def test_reference_too_small_for_aggregate_only_refuses_return_model():
    ctx = context(future=True, reference=80)
    result, _ = basket(single("rare_a", 30, ctx=ctx), single("rare_b", 40, ctx=ctx))
    assert result.quantity_total == 70 and result.legs[0].declared_geometry.status == "conditional"
    assert result.legs[1].declared_geometry.reasons == ("declared_reference_too_small",)
    assert result.commercial.profit_credits == 28000


def test_rejected_typed_budget_evidence_refuses_basket_without_session_fallback():
    ctx = context(future=True)
    ctx = replace(
        ctx,
        future_budget=replace(ctx.future_budget, rejected_budget_evidence=(("capacity", core.BudgetEvidence(True)),)),
    )
    assert basket(single("rare_a", 30, ctx=ctx), single("rare_b", 40, ctx=ctx)) == (
        None,
        ("basket_context_incoherent",),
    )


def test_packet_is_typed_detached_and_session_omits_future_keys():
    result, _ = basket(single("rare_a", 30), single("rare_b", 40))
    packet = result.packet()
    assert "future_budget" not in packet["source_context"]
    assert all("future_purchase_budget" not in row["limits"] for row in packet["lines"])
    assert all("declared_geometry" not in leg for leg in packet["legs"])
    assert "commodity" not in packet and "evidence" not in packet
    packet["lines"][0]["evidence"]["purchase_quote"]["price"] = 999
    assert result.lines[0].evidence.purchase_quote.price == 100
    with pytest.raises(FrozenInstanceError):
        result.quantity_total = 1
    with pytest.raises(TypeError):
        replace(result, lines=[])
