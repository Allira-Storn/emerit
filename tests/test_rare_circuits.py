# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic two-port loops preserve cargo, evidence and missing effort."""

from dataclasses import FrozenInstanceError, replace

import pytest

from emerit import rare_circuits as circuits

AT = "2026-09-14T18:00:00Z"
CONTEXT = circuits.PlanningContext(
    "session",
    ("dataset", "scope", 1, "save"),
    (("sha256", "synthetic"),),
    AT,
    "Synthetic ship",
    "python",
    "received_cargo",
    20,
    3,
    17,
    AT,
    "M",
    40.0,
)
BUY = circuits.Port(2, 11, "Origin", "Origin port", (120.0, 0.0, 0.0), "L", 30.0, False, AT, "synthetic")
SALE = circuits.Port(1, 10, "Target", "Sale port", (0.0, 0.0, 0.0), "L", 800.0, False, AT, "synthetic")
ASK = circuits.Quote("syntheticrare", 100, 30, AT, 1, "synthetic")
BID = circuits.Quote("syntheticrare", 500, 100, AT, 2, "synthetic")
RARITY = circuits.RarityEvidence(AT, (3,), ("synthetic-sha",), "explicit", True, "at_or_before")


def plan(*, context=CONTEXT, buy=BUY, sale=SALE, ask=ASK, bid=BID, rarity=RARITY, demand_limits_sale=False):
    return circuits.plan_two_port(context, buy, sale, ask, bid, rarity, demand_limits_sale=demand_limits_sale)


def test_identification_at_another_port_must_belong_to_the_quoted_commodity():
    proof = circuits.CommodityIdentity(
        AT, (3,), ("synthetic-sha",), "explicit", True, "at_or_before", ASK.commodity, 99
    )
    assert plan(rarity=proof).status == "conditional"
    assert "rarity_not_admitted" in plan(rarity=replace(proof, commodity="anothergood")).reasons


def test_two_legs_keep_retained_cargo_and_close_at_the_sale_base():
    result = plan()
    assert result.base == SALE and result.buy_port == BUY
    assert [(leg.departure.market_id, leg.arrival.market_id, leg.cargo_load) for leg in result.legs] == [
        (10, 11, 17),
        (11, 10, 20),
    ]
    assert result.quantity == 3 and result.closing_load == 17
    assert result.total_distance_ly == 240 and result.minimum_standard_jumps == 6
    assert [leg.minimum_standard_jumps for leg in result.legs] == [3, 3]
    assert result.legs[0].arrival.approach_ls == 30 and result.legs[1].arrival.approach_ls == 800
    assert result.commercial.purchase_credits == 300 and result.commercial.sale_credits == 1500
    assert result.commercial.profit_credits == 1200 and result.commercial.net_profit_credits is None
    assert result.duration_seconds is result.merits is result.merits_per_hour is None
    assert all(leg.duration_seconds is None for leg in result.legs)
    assert result.limits.limiting_factors == ("free_space",)


def test_unknown_current_hold_does_not_become_an_empty_hold():
    result = plan(context=replace(CONTEXT, usable_space=None, retained_cargo=None, scenario="unknown_current_hold"))
    assert result.quantity is None and result.closing_load is None
    assert all(leg.cargo_load is None for leg in result.legs)
    assert result.status == "incomplete" and result.commercial.profit_credits is None


@pytest.mark.parametrize("space,retained", [(4, 17), (21, 0), (-1, 21), (True, 19)])
def test_inconsistent_or_invalid_cargo_never_produces_a_quantity(space, retained):
    result = plan(context=replace(CONTEXT, usable_space=space, retained_cargo=retained))
    assert result.quantity is None and all(leg.cargo_load is None for leg in result.legs)


@pytest.mark.parametrize("stock", [None, 0, 1])
def test_unknown_stock_and_received_zero_are_distinct(stock):
    result = plan(ask=replace(ASK, quantity=stock))
    assert result.quantity == stock
    assert result.status == ("incomplete" if stock is None else "impossible" if stock == 0 else "conditional")
    assert result.limits.observed_stock == stock


@pytest.mark.parametrize("demand", [None, 0, 1])
def test_demand_caps_only_when_its_existing_rule_is_active(demand):
    bid = replace(BID, quantity=demand)
    assert plan(bid=bid).quantity == 3
    result = plan(bid=bid, demand_limits_sale=True)
    assert result.quantity == demand
    assert result.limits.demand_limits_sale is True


def test_received_zero_price_and_loss_are_preserved_without_a_net_label():
    result = plan(bid=replace(BID, price=0))
    assert result.commercial.sale_credits == 0 and result.commercial.profit_credits == -300
    assert result.commercial.net_profit_credits is None
    assert plan(ask=replace(ASK, price=0)).commercial.purchase_credits == 0
    assert plan(bid=replace(BID, price=None)).commercial.profit_credits is None


@pytest.mark.parametrize(
    "port,change",
    [("buy", {"max_pad": "S"}), ("sale", {"closed": True}), ("buy", {"access": False}), ("sale", {"legal": False})],
)
def test_known_incompatible_port_is_impossible_at_both_ends(port, change):
    result = plan(**{port: replace(BUY if port == "buy" else SALE, **change)})
    assert result.status == "impossible" and "port_incompatible" in result.reasons


def test_unknown_pad_and_access_are_not_compatible_certificates():
    result = plan(sale=replace(SALE, max_pad=None))
    assert result.status == "conditional"
    assert {"pad_fit_unknown", "port_access_unknown", "commodity_legality_unknown"} <= set(result.reasons)


@pytest.mark.parametrize("range_value", [None, 0, True, float("nan"), 1e-308])
def test_range_unknown_or_overflow_does_not_invent_route_effort(range_value):
    result = plan(context=replace(CONTEXT, reference_maximum_range=range_value))
    assert result.minimum_standard_jumps is None
    assert all(leg.minimum_standard_jumps is None for leg in result.legs)
    assert result.total_distance_ly == 240


def test_unknown_coordinates_and_approach_keep_both_legs_present():
    result = plan(buy=replace(BUY, coordinates=None, approach_ls=None))
    assert len(result.legs) == 2 and all(leg.distance_ly is None for leg in result.legs)
    assert result.total_distance_ly is None
    assert result.legs[0].arrival.approach_ls is None and result.legs[1].arrival.approach_ls == 800
    assert plan(buy=replace(BUY, coordinates=(0.0, 0.0, 0.0))).total_distance_ly == 0
    assert plan(buy=replace(BUY, coordinates=(120.0, 0.0))).total_distance_ly is None


def test_rarity_and_commodity_proofs_are_not_inferred_from_prices():
    assert plan(rarity=replace(RARITY, status="conflict")).status == "impossible"
    assert plan(bid=replace(BID, commodity="other")).status == "impossible"
    assert plan(buy=replace(BUY, system_address=1)).status == "impossible"


def test_nested_inputs_are_immutable_and_packet_changes_never_mutate_the_result():
    result = plan()
    with pytest.raises(FrozenInstanceError):
        result.base.station_name = "changed"
    with pytest.raises(TypeError):
        replace(CONTEXT, loadout_ref=(("mutable", {}),))
    with pytest.raises(TypeError):
        replace(BUY, coordinates=[120, 0, 0])
    packet = result.packet()
    packet["source_context"]["loadout_ref"] = []
    packet["legs"][0]["arrival"]["station_name"] = "changed"
    assert result.source_context.loadout_ref == CONTEXT.loadout_ref
    assert result.legs[0].arrival.station_name == "Origin port"
    assert result.evidence.purchase_quote.observed_at == AT and result.evidence.rarity.sha256s == ("synthetic-sha",)
