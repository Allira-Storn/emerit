# SPDX-License-Identifier: GPL-3.0-or-later
"""Two real purchase stops share one budget and two orders of one basket."""

import math
import struct
from dataclasses import FrozenInstanceError, replace

import pytest

from emerit import rare_circuits as core
from tests.test_rare_circuits import AT, BUY
from tests.test_rare_same_port_basket import context as parent_context
from tests.test_rare_same_port_basket import single


def context(*, future=True, capacity=200, reserves=20, reference=200):
    """Public synthetic context for the native tour tests as well."""
    result = parent_context(future=future, capacity=capacity, reserves=reserves, reference=reference)
    if future:
        fields = tuple(
            (name, replace(proof, value=40.0 if name == "empty_range" else 20.0) if name != "reference_load" else proof)
            for name, proof in result.future_budget.role_fields
        )
        result = replace(result, future_budget=replace(result.future_budget, role_fields=fields))
    return result


def row(key="rare_a", quantity=30, *, origin=2, ctx=None, **changes):
    buy = replace(
        BUY,
        system_address=origin,
        market_id=origin + 9,
        system_name=f"Origin {origin}",
        station_name=f"Purchase {origin}",
        coordinates=(120.0 if origin == 2 else 40.0, 0.0, 0.0),
    )
    return single(key, quantity, ctx=ctx or context(), buy=buy, **changes)


def tour(*, future=True, capacity=200, reserves=20, reference=200):
    """Return the real immutable core DTO, with two distinct positive keys."""
    ctx = context(future=future, capacity=capacity, reserves=reserves, reference=reference)
    result, issues = core.two_origin_basket(
        (row(ctx=ctx),), (row("rare_b", 40, origin=3, ctx=ctx),), demand_limits_sale=False
    )
    assert issues == ()
    return result


@pytest.mark.parametrize("future", [False, True])
def test_one_plus_one_has_one_gain_and_three_real_legs_in_both_orders(future):
    result = tour(future=future)
    assert result.quantity_total == 70 and result.budget_limit == 180
    assert result.commercial.profit_credits == 28000
    assert result.total_distance_ly == 240 and result.minimum_standard_jumps == 6
    assert [order.buy_port_keys for order in result.orders] == [((2, 11), (3, 12)), ((3, 12), (2, 11))]
    assert [[leg.arrival.market_id for leg in order.legs] for order in result.orders] == [[11, 12, 10], [12, 11, 10]]
    assert [[leg.distance_ly for leg in order.legs] for order in result.orders] == [[120, 80, 40], [40, 80, 120]]
    assert [[leg.cargo_load for leg in order.legs] for order in result.orders] == (
        [[None] * 3] * 2 if future else [[20, 50, 90], [20, 60, 90]]
    )
    assert result.closing_load == (None if future else 20)
    assert result.merits is result.merits_per_hour is result.duration_seconds is None
    assert all(leg.duration_seconds is None for order in result.orders for leg in order.legs)


def test_prefix_proofs_keep_all_quotes_and_declared_efforts_are_not_an_order_score():
    result = tour(reserves=0)
    assert [[leg.declared_geometry.estimated_jumps for leg in order.legs] for order in result.orders] == [
        [3, 4, 2],
        [1, 4, 6],
    ]
    for order in result.orders:
        for index, leg in enumerate(order.legs):
            proof = leg.declared_geometry.bounds_evidence
            assert proof.stops == result.stops
            assert proof.purchased_stop_keys == order.buy_port_keys[:index]
            assert proof.planned_quantity == (0, result.stops[order.buy_port_keys[0][0] - 2].quantity_total, 70)[index]
            assert leg.declared_geometry.cargo_lower == leg.declared_geometry.cargo_upper == proof.planned_quantity
    assert set(result.packet()["orders"][0]) == {"buy_port_keys", "legs"}


def test_partial_reference_only_refuses_the_affected_models():
    result = tour(reserves=0, reference=35)
    assert result.orders[0].legs[1].declared_geometry.estimated_jumps == 4
    assert result.orders[1].legs[1].declared_geometry.estimated_jumps is None
    assert all(order.legs[2].declared_geometry.reasons == ("declared_reference_too_small",) for order in result.orders)


def test_canonical_order_is_independent_of_argument_order_and_same_system_keeps_zero_leg():
    a, b = row(), row("rare_b", 40, origin=3)
    assert core.two_origin_basket((a,), (b,), demand_limits_sale=False) == core.two_origin_basket(
        (b,), (a,), demand_limits_sale=False
    )
    b = replace(b, buy_port=replace(a.buy_port, market_id=12))
    result, issues = core.two_origin_basket((a,), (b,), demand_limits_sale=False)
    assert issues == () and len(result.orders[0].legs) == 3
    assert result.orders[0].legs[1].distance_ly == 0
    assert result.orders[0].legs[1].arrival.market_id == 12


def test_unknown_middle_coordinates_never_remove_a_physical_leg():
    a = row()
    b = row("rare_b", 40, origin=3)
    b = replace(b, buy_port=replace(b.buy_port, coordinates=None))
    result, issues = core.two_origin_basket((a,), (b,), demand_limits_sale=False)
    assert issues == () and result.total_distance_ly is result.minimum_standard_jumps is None
    assert [leg.distance_ly for leg in result.orders[0].legs] == [120, None, None]


@pytest.mark.parametrize("quantity", [True, -1, 0.5, 2**63])
@pytest.mark.parametrize("reverse", [False, True])
def test_global_conflict_precedes_invalid_quantity_in_either_argument_order(quantity, reverse):
    a, b = replace(row(), quantity=quantity), row("rare_b", 40, origin=3)
    cohorts = ((a,), (b, replace(b, commercial=replace(b.commercial, profit_credits=1))))
    if reverse:
        cohorts = cohorts[::-1]
    assert core.two_origin_basket(*cohorts, demand_limits_sale=False) == (None, ("tour_line_conflict",))


def test_numeric_phase_precedes_other_origin_unknown_cause():
    a, b = replace(row(), quantity=True), row("rare_b", 40, origin=3)
    b = replace(b, reasons=(*b.reasons, "unknown_cause"))
    assert core.two_origin_basket((a,), (b,), demand_limits_sale=False) == (None, ("tour_quantity_invalid",))


def test_unknown_budget_still_precedes_malformed_line_proofs_in_both_paths():
    ctx = context()
    ctx = replace(ctx, future_budget=replace(ctx.future_budget, capacity=core.BudgetEvidence()), nominal_capacity=None)
    a, b = row(ctx=ctx), row("rare_b", origin=3, ctx=ctx)
    a = replace(a, limits=replace(a.limits, observed_stock=True))
    assert core.two_origin_basket((a,), (b,), demand_limits_sale=False) == (None, ("tour_budget_unknown",))
    assert core.same_port_basket((a,), demand_limits_sale=False) == (None, ("basket_budget_unknown",))


@pytest.mark.parametrize(
    "field,value",
    [("price", 501), ("quantity", 99), ("observed_at", AT), ("observation_id", None), ("source", "other")],
)
def test_sale_quote_is_compared_before_an_unknown_local_key_is_omitted(field, value):
    a, omitted, b = row(), row("rare_b", None), row("rare_b", 40, origin=3)
    sale = replace(omitted.evidence.sale_quote, **{field: value})
    omitted = replace(
        omitted,
        evidence=replace(omitted.evidence, sale_quote=sale),
        limits=replace(omitted.limits, observed_demand=sale.quantity),
    )
    assert core.two_origin_basket((a, omitted), (b,), demand_limits_sale=False) == (None, ("tour_context_incoherent",))


def test_matching_sale_proof_allows_a_local_omission_and_disjoint_purchase_elsewhere():
    a, omitted, b = row(), row("rare_b", None), row("rare_b", 40, origin=3)
    result, issues = core.two_origin_basket((a, omitted), (b,), demand_limits_sale=False)
    assert issues == () and result.quantity_total == 70
    assert result.stops[0].omitted_unknown_keys == ("rare_b",)
    assert [line.commodity for line in result.stops[1].lines] == ["rare_b"]


@pytest.mark.parametrize("stock", [0, None])
def test_zero_and_unknown_do_not_swallow_an_unrecognised_cause(stock):
    a, omitted, b = row(), row("omitted", stock), row("rare_b", 40, origin=3)
    omitted = replace(omitted, reasons=(*omitted.reasons, "not_received"))
    assert core.two_origin_basket((a, omitted), (b,), demand_limits_sale=False) == (None, ("tour_context_incoherent",))


@pytest.mark.parametrize(
    "reason,first,second",
    [
        ("tour_insufficient_known_origins", (row(quantity=0),), (row("rare_b", origin=3),)),
        ("tour_commodity_overlap", (row(),), (row(origin=3),)),
        ("tour_budget_exceeded", (row(quantity=100),), (row("rare_b", 100, origin=3),)),
    ],
)
def test_no_subset_or_double_demand_is_hidden_by_assembly(reason, first, second):
    assert core.two_origin_basket(first, second, demand_limits_sale=False) == (None, (reason,))


def test_packet_is_detached_and_immutable_with_no_aggregate_quote_or_future_session_keys():
    result = tour(future=False)
    with pytest.raises(FrozenInstanceError):
        result.quantity_total = 1
    packet = result.packet()
    assert not {"commodity", "quantity", "evidence", "buy_port"} & packet.keys()
    assert "future_budget" not in packet["source_context"]
    assert "future_purchase_budget" not in packet["stops"][0]["lines"][0]["limits"]
    packet["stops"][0]["lines"][0]["evidence"]["purchase_quote"]["source"] = "changed"
    assert result.stops[0].lines[0].evidence.purchase_quote.source == "synthetic-buy"


def test_typed_fact_key_distinguishes_types_signed_zero_and_nan_payloads():
    keys = [core._typed_fact_key(value) for value in (None, False, 0, 0.0, -0.0, "0", [], ())]
    assert len(set(keys)) == len(keys)
    left = struct.unpack(">d", bytes.fromhex("7ff8000000000001"))[0]
    right = struct.unpack(">d", bytes.fromhex("7ff8000000000002"))[0]
    assert math.isnan(left) and core._typed_fact_key(left) == core._typed_fact_key(left)
    assert core._typed_fact_key(left) != core._typed_fact_key(right)
    assert core._typed_fact_key({"b": 2, "a": 1}) == core._typed_fact_key({"a": 1, "b": 2})
    for value in ({1: "bad"}, object(), {1, 2}):
        with pytest.raises(TypeError):
            core._typed_fact_key(value)
