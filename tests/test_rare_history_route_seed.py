# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Pure route provenance, independent of observed quantities and payments."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import FrozenInstanceError

import pytest

from emerit import rare_circuits, rare_local
from tests.test_rare_observed_baskets import derive, received


def admitted_packet():
    packet = derive(received())["basket_observations"]
    assert len(packet["baskets"]) == 1
    basket = packet["baskets"][0]
    assert basket["origin_key"] == [101, 11] and basket["sale_key"] == [202, 22]
    assert len(basket["purchase_event_ids"]) == 2 and len(basket["sale_event_ids"]) == 3
    return packet, basket


def test_real_ledger_projection_is_whitelisted_and_deeply_immutable():
    packet, basket = admitted_packet()
    baseline = deepcopy(packet)
    membership = rare_local.history_route_membership(packet, basket["basket_id"])
    assert membership.admitted and membership.reasons == ()
    admitted = rare_circuits.history_route_seed(basket, membership_admitted=membership.admitted)
    assert admitted.admitted and admitted.reasons == ()
    seed = admitted.seed
    assert seed.origin_key == (101, 11) and seed.sale_key == (202, 22)
    assert seed.commodity_keys == ("rare_alpha", "rare_beta")
    assert set(seed.packet()) == {
        "basket_id",
        "origin_key",
        "sale_key",
        "commodity_keys",
        "purchase_event_ids",
        "sale_event_ids",
        "last_sale_at",
    }
    with pytest.raises(FrozenInstanceError):
        seed.sale_key = (303, 33)
    basket["origin_key"][0] = 999
    basket["purchase_event_ids"].clear()
    assert seed.origin_key == (101, 11) and len(seed.purchase_event_ids) == 2
    assert baseline["baskets"][0]["origin_key"] == [101, 11]


def test_unknown_quantity_payment_and_historical_ship_do_not_block_proven_ports():
    packet, basket = admitted_packet()
    for field in (
        "purchased_quantity",
        "sold_quantity",
        "remaining_quantity",
        "known_assigned_merits",
        "assigned_merits",
    ):
        basket[field] = None
    basket["quantity_status"] = "partial"
    basket["payment_union"] = {"complete": False, "reasons": ["union_event_limit"]}
    basket["limitations"] += ["basket_inventory_mismatch", "payment_unmeasured", "payment_total_incomplete"]
    for line in basket["lines"]:
        line["sold_quantity"] = line["remaining_quantity"] = None
    before = deepcopy(packet)
    result = rare_local.history_route_membership(packet, basket["basket_id"])
    assert result.admitted
    seed = rare_circuits.history_route_seed(basket, membership_admitted=True).seed
    assert seed is not None and packet == before
    assert "source_context" not in seed.packet() and "payment_union" not in seed.packet()


@pytest.mark.parametrize("reason", ["event_limit", "payload_budget_exceeded", "provenance_limit", "history_clipped"])
def test_truncated_capture_cannot_be_relabelled_as_complete_membership(reason):
    packet, basket = admitted_packet()
    packet["coverage"].update(complete=False, reasons=[reason])
    assert not rare_local.history_route_membership(packet, basket["basket_id"]).admitted


@pytest.mark.parametrize("change", ["purchase", "sale", "line", "part", "duplicate_basket", "omitted"])
def test_missing_or_duplicated_members_refuse_the_whole_seed(change):
    packet, basket = admitted_packet()
    if change == "purchase":
        basket["purchase_event_ids"].pop()
    elif change == "sale":
        basket["sale_event_ids"].pop()
    elif change == "line":
        basket["lines"].pop()
    elif change == "part":
        basket["lines"][0]["sale_parts"].pop()
    elif change == "duplicate_basket":
        packet["baskets"].append(deepcopy(basket))
    else:
        packet["coverage"]["omitted_count"] = 1
    assert not rare_local.history_route_membership(packet, basket["basket_id"]).admitted


@pytest.mark.parametrize("field,value", [("origin_key", None), ("sale_key", [202, 11]), ("origin_key", [True, 11])])
def test_missing_or_conflicting_port_identity_is_not_inferred(field, value):
    packet, basket = admitted_packet()
    basket[field] = value
    assert not rare_local.history_route_membership(packet, basket["basket_id"]).admitted


def test_same_system_distinct_markets_are_two_received_stops():
    packet, basket = admitted_packet()
    basket["sale_key"][0] = 101
    basket["limitations"].append("origin_same_system")
    result = rare_local.history_route_membership(packet, basket["basket_id"])
    assert result.admitted
    seed = rare_circuits.history_route_seed(basket, membership_admitted=True).seed
    assert seed.origin_key == (101, 11) and seed.sale_key == (101, 22)


def test_membership_is_required_even_for_an_otherwise_plausible_basket():
    _, basket = admitted_packet()
    result = rare_circuits.history_route_seed(basket, membership_admitted=False)
    assert not result.admitted and result.seed is None


@pytest.mark.parametrize("count,accepted", [(16, True), (17, False)])
def test_commodity_budget_refuses_overflow_instead_of_truncating(count, accepted):
    _, basket = admitted_packet()
    basket["lines"] = [{**deepcopy(basket["lines"][0]), "commodity": f"rare_{index:02}"} for index in range(count)]
    result = rare_circuits.history_route_seed(basket, membership_admitted=True)
    assert result.admitted is accepted
    if accepted:
        assert len(result.seed.commodity_keys) == count
    else:
        assert result.reasons == ("commodity_limit",)


def test_malformed_commodity_is_refused_without_hashing_arbitrary_values():
    _, basket = admitted_packet()
    basket["lines"][0]["commodity"] = {"not": "a key"}
    assert not rare_circuits.history_route_seed(basket, membership_admitted=True).admitted
