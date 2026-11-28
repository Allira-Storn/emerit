# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Two native purchase members retain their order without carrying historical amounts."""

from copy import deepcopy
from dataclasses import FrozenInstanceError, replace

import pytest

from emerit import rare_circuits, rare_local
from tests.test_rare_observed_baskets import derive, stamp
from tests.test_rare_observed_multi_origins import received_two_origins


def world():
    data = received_two_origins()
    rename = {"rare_alpha": "rare_zeta", "rare_beta": "rare_alpha"}
    for row in data[0]:
        if row["payload"].get("Type") in rename:
            row["payload"]["Type"] = rename[row["payload"]["Type"]]
    for sale in data[1]:
        sale["commodity"] = rename[sale["commodity"]]
    return data


def owner(data=None):
    packet = derive(world() if data is None else data)["basket_observations"]
    (basket,) = packet["baskets"]
    return packet, basket


def typed(value):
    if type(value) is dict:
        return dict, tuple((key, typed(item)) for key, item in value.items())
    if type(value) in (list, tuple):
        return type(value), tuple(typed(item) for item in value)
    return type(value), value


def expected(basket_id, *, ids=(7, 8), at=(None, None), second_origin=(303, 33), last_sale_at=None):
    # Constants come from the native corpus, never from the target seed.
    return {
        "basket_id": basket_id,
        "purchases": (
            {
                "origin_key": (101, 11),
                "commodity": "rare_zeta",
                "purchase_event_id": ids[0],
                "purchase_at": at[0] or stamp(110),
            },
            {
                "origin_key": second_origin,
                "commodity": "rare_alpha",
                "purchase_event_id": ids[1],
                "purchase_at": at[1] or stamp(120),
            },
        ),
        "sale_key": (202, 22),
        "sale_event_ids": (12, 14, 16),
        "last_sale_at": last_sale_at or stamp(230),
    }


def seed(packet, basket):
    membership = rare_local.history_two_origin_route_membership(packet, basket["basket_id"])
    assert membership.admitted and membership.reasons == ()
    result = rare_circuits.history_two_origin_route_seed(
        basket,
        membership_admitted=membership.admitted,
        ordered_purchase_event_ids=membership.ordered_purchase_event_ids,
    )
    assert result.admitted and result.reasons == ()
    assert type(result.seed) is rare_circuits.HistoryTwoOriginRouteSeed
    return membership, result.seed


def test_real_owner_seed_matches_whole_independent_typed_oracle_and_preserves_ledger():
    data = world()
    raw_before = typed(deepcopy(data))
    packet, basket = owner(data)
    before = typed(deepcopy(packet))
    assert [line["commodity"] for line in basket["lines"]] == ["rare_alpha", "rare_zeta"]
    assert basket["origin_key"] is None
    assert not rare_local.history_route_membership(packet, basket["basket_id"]).admitted
    membership, received = seed(packet, basket)
    assert type(membership) is rare_local.HistoryTwoOriginRouteMembership
    assert membership.ordered_purchase_event_ids == (7, 8)
    assert typed(received.packet()) == typed(expected(basket["basket_id"]))
    assert received.commodity_keys == ("rare_zeta", "rare_alpha")
    assert received.purchase_event_ids == (7, 8)
    assert received.origin_keys == ((101, 11), (303, 33))
    assert all(type(item) is rare_circuits.HistoryRoutePurchase for item in received.purchases)
    assert typed(packet) == before and typed(data) == raw_before


def test_event_ids_do_not_replace_native_purchase_order():
    data = world()
    for row in data[0]:
        if row["event_id"] in (7, 8):
            row["event_id"] = 15 - row["event_id"]
    packet, basket = owner(data)
    membership, received = seed(packet, basket)
    assert membership.ordered_purchase_event_ids == (8, 7)
    assert typed(received.packet()) == typed(expected(basket["basket_id"], ids=(8, 7)))


@pytest.mark.parametrize("reverse_ids", [False, True])
def test_received_fractional_instants_remain_distinct(reverse_ids):
    data = world()
    # Synthetic native ordering within one second, not a physical travel duration.
    instants = {
        event_id: stamp(110).replace("000000Z", f"{fraction:06d}Z")
        for event_id, fraction in ((7, 1), (19, 2), (20, 3), (21, 4), (8, 5))
    }
    dates = (instants[7], instants[8])
    for row in data[0]:
        if row["event_id"] in instants:
            row["timestamp"] = row["payload"]["timestamp"] = instants[row["event_id"]]
        if reverse_ids and row["event_id"] in (7, 8):
            row["event_id"] = 15 - row["event_id"]
    packet, basket = owner(data)
    docks = {row["event_id"]: row for row in data[0] if row["event"] == "Docked"}
    lines = {line["commodity"]: line for line in basket["lines"]}
    for commodity, dock_id in (("rare_zeta", 6), ("rare_alpha", 21)):
        line, dock = lines[commodity], docks[dock_id]
        assert line["origin_port_observation"]["event_id"] == dock_id
        assert line["origin_port_observation"]["observed_at"] == dock["timestamp"] < line["purchase_at"]
        assert line["origin_key"][1] == dock["payload"]["MarketID"]
    membership, received = seed(packet, basket)
    ids = (8, 7) if reverse_ids else (7, 8)
    assert membership.ordered_purchase_event_ids == ids
    assert typed(received.packet()) == typed(expected(basket["basket_id"], ids=ids, at=dates))


def test_same_native_instant_refuses_even_with_reversed_event_ids():
    data = world()
    for row in data[0]:
        if row["event_id"] in (7, 8):
            row["timestamp"] = row["payload"]["timestamp"] = stamp(110)
            row["event_id"] = 15 - row["event_id"]
    packet, basket = owner(data)
    result = rare_local.history_two_origin_route_membership(packet, basket["basket_id"])
    assert result == rare_local.HistoryTwoOriginRouteMembership(False, ("chronological_order_ambiguous",), ())


def test_first_fraction_does_not_prove_the_unsold_second_member():
    events, sales, rarity = world()
    data = ([row for row in events if row["timestamp"] <= stamp(211)], sales[:1], rarity)
    packet, basket = owner(data)
    assert packet["coverage"]["complete"] and basket["quantity_status"] == "partial"
    assert next(line for line in basket["lines"] if line["commodity"] == "rare_alpha")["sale_parts"] == []
    result = rare_local.history_two_origin_route_membership(packet, basket["basket_id"])
    assert result == rare_local.HistoryTwoOriginRouteMembership(False, ("history_membership_unqualified",), ())
    forged = rare_circuits.history_two_origin_route_seed(
        basket, membership_admitted=True, ordered_purchase_event_ids=(7, 8)
    )
    assert not forged.admitted and forged.reasons == result.reasons


def test_native_fraction_for_each_member_does_not_require_a_zero_remainder():
    events, sales, rarity = world()
    for row in events:
        if row["event_id"] == 16:
            row["payload"].update(Count=5, TotalSale=5000)
    for sale in sales:
        if sale["event_id"] == 16:
            sale.update(tons=5, total_sale=5000)
    packet, basket = owner(([row for row in events if row["event_id"] != 18], sales, rarity))
    assert basket["quantity_status"] == "partial" and basket["remaining_quantity"] == 15
    _, received = seed(packet, basket)
    assert typed(received.packet()) == typed(expected(basket["basket_id"]))


def test_quantities_payments_and_historical_configuration_are_not_seed_inputs():
    packet, basket = owner()
    for key in (
        "purchased_quantity",
        "sold_quantity",
        "remaining_quantity",
        "assigned_merits",
        "known_assigned_merits",
    ):
        basket[key] = None
    basket["source_context"] = {"nominal_capacity": 0, "usable_space": None, "ship_name": "Old ship"}
    basket["payment_union"] = {"complete": False, "merits": None}
    basket["quantity_status"] = "partial"
    basket["limitations"] += ["basket_inventory_mismatch", "basket_quantity_remaining", "payment_unmeasured"]
    for line in basket["lines"]:
        line["initial_quantity"] = line["sold_quantity"] = line["remaining_quantity"] = None
    before = typed(deepcopy(packet))
    _, received = seed(packet, basket)
    assert typed(received.packet()) == typed(expected(basket["basket_id"]))
    assert typed(packet) == before


def test_unknown_names_do_not_replace_or_invalidate_native_keys():
    data = world()
    for row in data[0]:
        if row["event"] == "Docked":
            row["payload"].pop("StationName")
            row["payload"].pop("StarSystem")
    packet, basket = owner(data)
    assert all(line["origin_port_observation"]["station_name"] is None for line in basket["lines"])
    _, received = seed(packet, basket)
    assert typed(received.packet()) == typed(expected(basket["basket_id"]))


def test_same_system_distinct_markets_remain_distinct_purchase_stops():
    data = world()
    for row in data[0]:
        if row["system_address"] == 303:
            row["system_address"] = 101
        if row["payload"].get("SystemAddress") == 303:
            row["payload"]["SystemAddress"] = 101
    packet, basket = owner(data)
    _, received = seed(packet, basket)
    assert typed(received.packet()) == typed(expected(basket["basket_id"], second_origin=(101, 33)))


@pytest.mark.parametrize(
    "change,reason",
    [
        ("coverage_false", "coverage_incomplete"),
        ("omitted", "coverage_incomplete"),
        ("boolean_omitted", "coverage_incomplete"),
        ("duplicate_basket", "history_membership_unqualified"),
        ("wrong_version", "history_membership_unqualified"),
        ("third_line", "history_membership_unqualified"),
        ("duplicate_commodity", "history_membership_unqualified"),
        ("unhashable_commodity", "history_membership_unqualified"),
        ("missing_purchase", "history_membership_unqualified"),
        ("duplicate_sale", "history_membership_unqualified"),
        ("missing_sale_part", "history_membership_unqualified"),
        ("reused_sale_part", "history_membership_unqualified"),
        ("boolean_purchase", "history_membership_unqualified"),
        ("boolean_sale", "history_membership_unqualified"),
        ("purchase_is_sale", "history_membership_unqualified"),
        ("invented_global_origin", "history_membership_unqualified"),
        ("boolean_origin", "history_port_identity_unknown"),
        ("repeated_market", "history_port_identity_unknown"),
        ("contradictory_market_address", "history_port_identity_unknown"),
        ("sale_is_origin", "history_port_identity_unknown"),
        ("native_metadata_refusal", "invalid_event_metadata"),
    ],
)
def test_incomplete_or_conflicting_members_refuse_whole_new_family(change, reason):
    packet, basket = owner()
    first, second = basket["lines"]
    if change == "coverage_false":
        packet["coverage"]["complete"] = False
    elif change == "omitted":
        packet["coverage"]["omitted_count"] = 1
    elif change == "boolean_omitted":
        packet["coverage"]["omitted_count"] = False
    elif change == "duplicate_basket":
        packet["baskets"].append(deepcopy(basket))
    elif change == "wrong_version":
        packet["method_version"] = "unreceived-version"
    elif change == "third_line":
        basket["lines"].append(deepcopy(first))
    elif change == "duplicate_commodity":
        first["commodity"] = second["commodity"]
    elif change == "unhashable_commodity":
        first["commodity"] = {"not": "a key"}
    elif change == "missing_purchase":
        basket["purchase_event_ids"].pop()
    elif change == "duplicate_sale":
        basket["sale_event_ids"].append(basket["sale_event_ids"][0])
    elif change == "missing_sale_part":
        second["sale_parts"].pop()
    elif change == "reused_sale_part":
        first["sale_parts"][0]["sale_event_id"] = second["sale_parts"][0]["sale_event_id"]
    elif change == "boolean_purchase":
        first["purchase_event_id"] = True
    elif change == "boolean_sale":
        first["sale_parts"][0]["sale_event_id"] = True
    elif change == "purchase_is_sale":
        basket["sale_event_ids"][0] = basket["purchase_event_ids"][0]
    elif change == "invented_global_origin":
        basket["origin_key"] = [101, 11]
    elif change == "boolean_origin":
        first["origin_key"][0] = True
    elif change == "repeated_market":
        first["origin_key"] = list(second["origin_key"])
    elif change == "contradictory_market_address":
        first["origin_key"] = [999, second["origin_key"][1]]
    elif change == "sale_is_origin":
        basket["sale_key"] = list(first["origin_key"])
    else:
        first["limitations"].append("invalid_event_metadata")
    before = typed(deepcopy(packet))
    result = rare_local.history_two_origin_route_membership(packet, basket["basket_id"])
    assert result == rare_local.HistoryTwoOriginRouteMembership(False, (reason,), ())
    assert typed(packet) == before


@pytest.mark.parametrize(
    "value,reason",
    [
        (None, "history_order_unknown"),
        ("not-a-date", "history_order_unknown"),
        (True, "history_order_unknown"),
        (stamp(110).replace(".000000Z", "Z"), "chronological_order_ambiguous"),
        ("2026-10-15T18:01:50+02:00", "chronological_order_ambiguous"),
        (stamp(210), "chronological_order_ambiguous"),
        (stamp(212), "history_purchase_after_sale"),
    ],
)
def test_native_order_unknown_equal_and_after_sale_are_distinct(value, reason):
    packet, basket = owner()
    second_purchase = next(line for line in basket["lines"] if line["purchase_event_id"] == 8)
    second_purchase["purchase_at"] = value
    result = rare_local.history_two_origin_route_membership(packet, basket["basket_id"])
    assert result == rare_local.HistoryTwoOriginRouteMembership(False, (reason,), ())


def test_missing_sale_instant_cannot_be_replaced_by_aggregate_last_sale_date():
    packet, basket = owner()
    basket["lines"][0]["sale_parts"][0]["sold_at"] = None
    assert basket["last_sale_at"] == stamp(230)
    result = rare_local.history_two_origin_route_membership(packet, basket["basket_id"])
    assert result.reasons == ("history_order_unknown",) and not result.admitted


@pytest.mark.parametrize("reason", ["chronological_order_ambiguous", "basket_purchase_after_sales_started"])
def test_inherited_order_refusal_is_not_erased_by_plausible_projected_dates(reason):
    packet, basket = owner()
    basket["limitations"].append(reason)
    result = rare_local.history_two_origin_route_membership(packet, basket["basket_id"])
    assert result.reasons == (reason,) and not result.admitted


@pytest.mark.parametrize("ids", [(8, 7), (7, 999), (True, 8), [7, 8], (), None])
def test_true_admission_boolean_does_not_admit_forged_ordered_ids(ids):
    _, basket = owner()
    result = rare_circuits.history_two_origin_route_seed(
        basket, membership_admitted=True, ordered_purchase_event_ids=ids
    )
    assert not result.admitted and result.reasons == ("history_membership_unqualified",)


def test_seed_revalidates_after_an_earlier_membership_was_received():
    packet, basket = owner()
    membership = rare_local.history_two_origin_route_membership(packet, basket["basket_id"])
    assert membership.admitted
    basket["lines"][0]["purchase_at"] = stamp(212)
    result = rare_circuits.history_two_origin_route_seed(
        basket, membership_admitted=True, ordered_purchase_event_ids=membership.ordered_purchase_event_ids
    )
    assert not result.admitted and result.reasons == ("history_purchase_after_sale",)


def test_seed_is_deeply_immutable_detached_and_cannot_skip_membership():
    packet, basket = owner()
    _, received = seed(packet, basket)
    oracle = typed(expected(basket["basket_id"]))
    with pytest.raises(FrozenInstanceError):
        received.purchases[0].commodity = "changed"
    with pytest.raises(FrozenInstanceError):
        received.sale_key = (999, 99)
    with pytest.raises(TypeError):
        replace(received, purchases=list(received.purchases))
    with pytest.raises(TypeError):
        replace(received.purchases[0], origin_key=[101, 11])
    with pytest.raises(ValueError):
        replace(received, purchases=tuple(reversed(received.purchases)))
    basket["lines"][0]["origin_key"][0] = 999
    projected = received.packet()
    projected["purchases"][0]["commodity"] = "changed"
    assert typed(received.packet()) == oracle
    result = rare_circuits.history_two_origin_route_seed(
        basket, membership_admitted=False, ordered_purchase_event_ids=(7, 8)
    )
    assert not result.admitted and result.reasons == ("history_membership_unqualified",)
