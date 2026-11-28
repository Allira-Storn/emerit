# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Synthetic multi-key observations, without game files or a running engine."""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from emerit import rare_local
from emerit.app import local_activities
from emerit.rules import load_rules

NOW = datetime(2026, 10, 15, 18, tzinfo=UTC)
BASE = NOW - timedelta(hours=2)
POWER = "Arissa Lavigny-Duval"
ADDRESS = 202


def stamp(seconds):
    return (BASE + timedelta(seconds=seconds)).isoformat(timespec="microseconds").replace("+00:00", "Z")


def received(cycles=1):
    events, sales, rarity = [], [], {}
    address = None

    def event(seconds, kind, **payload):
        nonlocal address
        address = payload.get("SystemAddress", address)
        row = {
            "event_id": len(events) + 1,
            "timestamp": stamp(seconds),
            "event": kind,
            "system_address": address,
            "payload": {**payload, "event": kind, "timestamp": stamp(seconds)},
        }
        events.append(row)
        return row

    event(0, "LoadGame", ShipID=17, Ship="synthetic_ship")
    event(
        1,
        "Loadout",
        ShipID=17,
        Ship="synthetic_ship",
        CargoCapacity=100,
        MaxJumpRange=25.0,
        Modules=[{"Slot": "FrameShiftDrive", "Item": "int_hyperdrive_size5_class5"}],
    )
    event(2, "Powerplay", Power=POWER, Rank=5)
    event(3, "Cargo", Count=0, Inventory=[])
    for cycle in range(cycles):
        offset = 1000 * cycle
        event(offset + 100, "FSDJump", SystemAddress=101)
        event(
            offset + 101, "Docked", MarketID=11, StationType="Coriolis", StarSystem="Received A", StationName="Port A"
        )
        event(offset + 110, "MarketBuy", Type="rare_alpha", Count=10, MarketID=11, StolenGoods=False)
        event(offset + 120, "MarketBuy", Type="rare_beta", Count=20, MarketID=11, StolenGoods=False)
        event(offset + 130, "Undocked")
        event(offset + 200, "FSDJump", SystemAddress=ADDRESS)
        event(
            offset + 201, "Docked", MarketID=22, StationType="Coriolis", StarSystem="Received B", StationName="Port B"
        )
        for seconds, key, quantity in ((210, "rare_alpha", 4), (220, "rare_alpha", 6), (230, "rare_beta", 20)):
            row = event(
                offset + seconds,
                "MarketSell",
                Type=key,
                Count=quantity,
                MarketID=22,
                TotalSale=quantity * 1000,
                AvgPricePaid=100,
                SellPrice=1000,
            )
            payment = event(offset + seconds + 1, "PowerplayMerits", MeritsGained=10, Power=POWER)
            sales.append(
                {
                    "event_id": row["event_id"],
                    "sold_at": row["timestamp"],
                    "system_address": ADDRESS,
                    "market_id": 22,
                    "commodity": key,
                    "tons": quantity,
                    "total_sale": quantity * 1000,
                    "avg_price_paid": 100,
                    "merits": 10,
                    "merits_event_id": payment["event_id"],
                    "pp_activity": "reinforcement",
                    "controlling_power": POWER,
                    "powerplay_state": "Fortified",
                }
            )
            rarity[row["event_id"]] = {
                "value": True,
                "status": "explicit",
                "relation": "at_or_before",
                "observed_at": stamp(offset + 201),
                "snapshot_ids": [cycle + 1],
            }
        event(offset + 232, "Cargo", Count=0, Inventory=[])
    return events, sales, rarity


def derive(data, **kwargs):
    return rare_local.derive(
        *data, now=NOW, power=POWER, system_address=ADDRESS, rules=load_rules(), include_baskets=True, **kwargs
    )


def supplement(data, **kwargs):
    return derive(data, **kwargs)["basket_observations"]


def basket(data, **kwargs):
    return supplement(data, **kwargs)["baskets"][0]


def inserted(data, seconds, kind, **payload):
    row = {
        "event_id": max(item["event_id"] for item in data[0]) + 1,
        "timestamp": stamp(seconds),
        "event": kind,
        "system_address": 101 if seconds < 200 else ADDRESS,
        "payload": {**payload, "timestamp": stamp(seconds), "event": kind},
    }
    data[0].append(row)
    return row


def typed(value):
    if isinstance(value, dict):
        return (dict, [(key, typed(item)) for key, item in value.items()])
    if isinstance(value, list):
        return (list, [typed(item) for item in value])
    return (type(value), value)


def test_false_and_true_without_only_new_key_are_totally_legacy_exact():
    data = received(3)
    untouched = deepcopy(data)
    legacy = rare_local.derive(*data, now=NOW, power=POWER, system_address=ADDRESS, rules=load_rules())
    enabled = derive(data)
    assert enabled.pop("basket_observations")
    assert typed(legacy) == typed(enabled)
    assert typed(data) == typed(untouched)
    assert legacy["method_version"] == "rare_local_2"


@pytest.mark.parametrize("value", [None, 0, 1, "true", [], {}, object()])
def test_opt_in_rejects_other_types_before_consuming_anything(value):
    def forbidden():
        raise AssertionError("input consumed")
        yield

    with pytest.raises(TypeError, match="include_baskets"):
        rare_local.derive(
            forbidden(),
            forbidden(),
            now=NOW,
            power=POWER,
            system_address=ADDRESS,
            rules=load_rules(),
            include_baskets=value,
        )


def test_input_generators_are_consumed_once_with_the_same_sentinel():
    class Once:
        def __init__(self, values):
            self.values, self.used, self.count = values, False, 0

        def __iter__(self):
            assert not self.used
            self.used = True
            for value in self.values:
                self.count += 1
                yield value

    data = received(3)
    seen = []
    for flag in (False, True):
        events, sales = Once(data[0]), Once(data[1])
        result = rare_local.derive(
            events,
            sales,
            data[2],
            now=NOW,
            power=POWER,
            system_address=ADDRESS,
            rules=load_rules(),
            include_baskets=flag,
            budget=rare_local.ReadBudget(max_sales=2),
        )
        seen.append(
            (
                events.count,
                sales.count,
                typed({key: value for key, value in result.items() if key != "basket_observations"}),
            )
        )
    assert seen[0] == seen[1]
    assert seen[0][1] == 3


def test_fractional_sales_keep_initial_proof_quantities_and_corrected_payment_total_unknown():
    data = received()
    value = basket(data)
    assert value["quantity_status"] == "complete"
    assert (value["purchased_quantity"], value["sold_quantity"], value["remaining_quantity"]) == (30, 30, 0)
    assert [(line["commodity"], line["sold_quantity"], line["remaining_quantity"]) for line in value["lines"]] == [
        ("rare_alpha", 10, 0),
        ("rare_beta", 20, 0),
    ]
    assert [part["quantity"] for part in value["lines"][0]["sale_parts"]] == [4, 6]
    assert all(line["initial_inventory_event_id"] == 4 and line["initial_quantity"] == 0 for line in value["lines"])
    assert value["assigned_merits"] is None and value["payment_status"] == "incomplete"
    assert value["known_assigned_merits"] == 30


def test_first_fraction_emits_unsold_second_line_with_true_normal_primary():
    events, sales, rarity = received()
    events = [row for row in events if row["timestamp"] <= stamp(211)]
    value = basket((events, sales[:1], rarity))
    assert value["quantity_status"] == "partial"
    assert value["remaining_quantity"] == 26
    assert value["limitations"][0] == "basket_quantity_remaining"
    assert value["lines"][1]["sold_quantity"] == 0 and value["lines"][1]["sale_parts"] == []
    assert "coverage_incomplete" not in value["limitations"]


@pytest.mark.parametrize("case", ["zero_sales", "one_key", "same_port", "unknown_destination"])
def test_candidate_boundary_has_no_fake_exclusion_or_omission(case):
    data = received()
    if case == "zero_sales":
        data = ([row for row in data[0] if row["timestamp"] < stamp(210)], [], {})
    elif case == "one_key":
        data = (
            [row for row in data[0] if row["payload"].get("Type") != "rare_beta"],
            [sale for sale in data[1] if sale["commodity"] != "rare_beta"],
            data[2],
        )
    elif case == "same_port":
        for row in data[0]:
            if row["system_address"] == 101:
                row["system_address"] = ADDRESS
            if row["payload"].get("SystemAddress") == 101:
                row["payload"]["SystemAddress"] = ADDRESS
            if row["payload"].get("MarketID") == 11:
                row["payload"]["MarketID"] = 22
    else:
        for row in data[0]:
            if row["event"] in {"MarketSell", "Docked"} and row["timestamp"] >= stamp(200):
                row["payload"].pop("MarketID", None)
    group = supplement(data)
    assert group["baskets"] == []
    assert group["coverage"]["omitted_count"] == 0
    assert group["coverage"]["excluded_basket_count"] == 0
    assert group["coverage"]["complete"] is (case != "unknown_destination")


def test_same_system_distinct_ports_are_quantitatively_valid_and_merit_reason_separate():
    data = received()
    for row in data[0]:
        if row["system_address"] == 101:
            row["system_address"] = ADDRESS
        if row["payload"].get("SystemAddress") == 101:
            row["payload"]["SystemAddress"] = ADDRESS
    value = basket(data)
    assert value["quantity_status"] == "complete"
    assert value["origin_key"] == [ADDRESS, 11] and value["sale_key"] == [ADDRESS, 22]
    assert "origin_same_system" in value["limitations"]
    assert "origin_unknown" not in value["limitations"]


@pytest.mark.parametrize("mode", ["false_rarity", "carrier", "illegal", "payment_missing"])
def test_nonquantitative_conditions_do_not_turn_closed_quantities_partial(mode):
    data = received()
    if mode == "false_rarity":
        for proof in data[2].values():
            proof["value"] = False
    elif mode == "carrier":
        next(row for row in data[0] if row["event"] == "Docked")["payload"]["StationType"] = "FleetCarrier"
    elif mode == "illegal":
        next(row for row in data[0] if row["event"] == "MarketBuy")["payload"]["StolenGoods"] = True
    else:
        for sale in data[1]:
            sale.update(merits=None, merits_event_id=None)
    value = basket(data)
    assert value["quantity_status"] == "complete" and value["remaining_quantity"] == 0
    if mode == "false_rarity":
        assert all(part["rarity"]["value"] is False for line in value["lines"] for part in line["sale_parts"])
        assert "rarity_unknown" not in value["limitations"]


@pytest.mark.parametrize("when", [215, 233])
def test_received_cargo_contradiction_before_or_after_final_sale_is_retained(when):
    data = received()
    inserted(data, when, "Cargo", Count=7, Inventory=[{"Name": "rare_alpha", "Count": 7}])
    value = basket(data)
    assert value["quantity_status"] == "partial"
    assert value["limitations"][0] == "basket_inventory_mismatch"
    assert value["remaining_quantity"] is None


def test_surplus_sale_is_not_clamped_and_has_priority_over_cargo_mismatch():
    data = received()
    row = next(row for row in data[0] if row["event"] == "MarketSell" and row["timestamp"] == stamp(220))
    row["payload"]["Count"] = 7
    data[1][1]["tons"] = 7
    value = basket(data)
    assert value["quantity_status"] == "partial" and value["remaining_quantity"] is None
    assert value["limitations"][0] == "basket_sale_exceeds_remainder"
    assert "basket_quantity_remaining" not in value["limitations"]


def test_initial_absence_is_not_repaired_by_post_sale_cargo():
    events, sales, rarity = received()
    value = basket(([row for row in events if row["event_id"] != 4], sales, rarity))
    assert value["quantity_status"] == "partial"
    assert value["limitations"][0] == "basket_initial_absence_unproven"
    assert all(line["initial_inventory_event_id"] is None for line in value["lines"])
    assert value["purchased_quantity"] is None and value["sold_quantity"] is None


def test_one_known_origin_does_not_fill_another_lines_missing_origin():
    data = received()
    origin_dock = next(row for row in data[0] if row["event"] == "Docked")
    origin_dock["payload"].pop("MarketID")
    first_buy = next(row for row in data[0] if row["event"] == "MarketBuy")
    first_buy["payload"].pop("MarketID")
    value = basket(data)
    assert value["quantity_status"] == "partial"
    assert value["origin_key"] is None
    assert value["limitations"][0] == "origin_unknown"
    assert value["source_context"]["origin_port_observation"]["event_id"] is None


@pytest.mark.parametrize(
    "count,key,expected",
    [
        (1, "rare_alpha", "basket_cargo_provenance_interrupted"),
        (None, "rare_alpha", "coverage_incomplete"),
        (1, "other", None),
        (0, "rare_alpha", None),
    ],
)
def test_mutation_requires_a_real_effect_on_a_tracked_key(count, key, expected):
    data = received()
    inserted(data, 205, "EjectCargo", Type=key, Count=count)
    value = basket(data)
    assert value["quantity_status"] == ("partial" if expected else "complete")
    if expected:
        assert value["limitations"][0] == expected
    else:
        assert "basket_cargo_provenance_interrupted" not in value["limitations"]


def test_multiple_purchases_are_excluded_without_fifo_sale_parts():
    data = received()
    inserted(data, 125, "MarketBuy", Type="rare_alpha", Count=2, MarketID=11)
    value = basket(data)
    assert value["quantity_status"] == "excluded"
    assert value["limitations"][0] == "basket_multiple_purchases_same_commodity"
    assert all(not line["sale_parts"] for line in value["lines"] if line["commodity"] == "rare_alpha")
    assert len(value["sale_event_ids"]) == 3 and len(value["purchase_event_ids"]) == 3


def test_recharge_keeps_all_true_exclusions_in_deterministic_order():
    data = received()
    inserted(data, 215, "MarketBuy", Type="rare_alpha", Count=1, MarketID=22)
    value = basket(data)
    assert value["quantity_status"] == "excluded"
    assert value["limitations"][:3] == [
        "basket_multiple_origins",
        "basket_multiple_purchases_same_commodity",
        "basket_purchase_after_sales_started",
    ]


def test_same_instant_is_not_a_native_sequence_even_with_reversed_ids():
    data = received()
    buys = [row for row in data[0] if row["event"] == "MarketBuy"]
    buys[1]["timestamp"] = buys[0]["timestamp"]
    buys[1]["payload"]["timestamp"] = buys[0]["timestamp"]
    buys[0]["event_id"], buys[1]["event_id"] = buys[1]["event_id"], buys[0]["event_id"]
    value = basket(data)
    assert value["quantity_status"] == "partial"
    assert value["limitations"][0] == "chronological_order_ambiguous"
    assert value["remaining_quantity"] is None


def test_direct_seed_without_private_metadata_diagnostic_is_unqualified():
    data = received()
    data[0][3]["_context_seed"] = True
    before = deepcopy(data)
    value = basket(data)
    assert value["quantity_status"] == "partial"
    assert "initial_context_unqualified" in value["limitations"]
    assert data == before


def test_mono_key_intermediate_raw_completion_is_not_skipped_for_an_older_pair():
    data = received(3)
    middle_beta = {
        row["event_id"]
        for row in data[0]
        if stamp(1000) < row["timestamp"] < stamp(2000) and row["payload"].get("Type") == "rare_beta"
    }
    data = (
        [row for row in data[0] if row["event_id"] not in middle_beta],
        [sale for sale in data[1] if sale["event_id"] not in middle_beta],
        data[2],
    )
    group = supplement(data)
    assert len(group["baskets"]) == 2
    assert len(group["cycles"]) == 1
    cycle = group["cycles"][0]
    assert cycle["started_at"] == stamp(1220)
    assert cycle["complete"] is False
    assert "cycle_context_changed" in cycle["limitations"]


def test_cycle_uses_whole_basket_sale_to_sale_once_without_new_rate():
    value = supplement(received(3))
    assert len(value["baskets"]) == 3 and len(value["cycles"]) == 2
    first, second = value["cycles"]
    assert first["complete"] is True and second["complete"] is True
    assert (first["started_at"], first["ended_at"], first["seconds"]) == (stamp(230), stamp(1230), 1000)
    assert first["ended_at"] == second["started_at"]
    assert first["start_sale_event_id"] not in first["source_refs"]
    assert first["merits_per_hour"] is None and first["assigned_merits"] is None


def test_zero_remaining_cycle_quota_still_emits_baskets():
    value = supplement(received(3), budget=rare_local.ReadBudget(max_cycles=1))
    assert len(value["baskets"]) == 3 and value["cycles"] == []
    assert value["coverage"]["legacy_cycle_count"] == 1
    assert value["coverage"]["combined_cycle_count"] == 1
    assert "cycle_limit" in value["coverage"]["reasons"]


def test_purchase_line_quota_is_global_and_omits_whole_identifiable_candidates_once():
    value = supplement(received(3), budget=rare_local.ReadBudget(max_sales=2))
    assert len(value["baskets"]) == 1 and len(value["baskets"][0]["lines"]) == 2
    assert value["coverage"]["omitted_count"] == 2
    assert value["coverage"]["combined_provenance_links"] <= 100000


def test_exhausted_links_cannot_emit_free_or_truncated_proofs():
    value = supplement(received(), budget=rare_local.ReadBudget(max_provenance_links=1))
    assert value["baskets"] == [] and value["payments"] == []
    assert value["coverage"]["omitted_count"] == 1
    assert value["coverage"]["basket_provenance_links"] == 0


def test_every_repeated_native_reference_is_reserved_as_an_occurrence():
    value = supplement(received(2))
    # This independent walk names the actual native-reference fields in the
    # admitted records; it does not count snapshot or market identities.
    scalar = {
        "event_id",
        "purchase_event_id",
        "initial_inventory_event_id",
        "inventory_event_id",
        "sale_event_id",
        "merits_event_id",
        "loadout_event_id",
        "start_sale_event_id",
        "end_sale_event_id",
    }
    lists = {
        "purchase_event_ids",
        "sale_event_ids",
        "cargo_event_ids",
        "payment_event_ids",
        "source_refs",
        "prefix_event_ids",
    }

    def count(item):
        if isinstance(item, list):
            return sum(count(child) for child in item)
        if not isinstance(item, dict):
            return 0
        return sum(
            int(value is not None) if key in scalar else len(value) if key in lists else count(value)
            for key, value in item.items()
        )

    assert value["coverage"]["basket_provenance_links"] == count(value["payments"]) + count(value["baskets"]) + count(
        value["cycles"]
    )


def test_discarded_rarity_metadata_is_not_charged_as_an_emitted_reference():
    data = received()
    before = supplement(data)
    for proof in data[2].values():
        proof["event_id"] = 987654
    after = supplement(data)
    assert after == before


def shared_data():
    data = received()
    identity = data[1][0]["merits_event_id"]
    for sale in data[1]:
        sale.update(merits_event_id=identity, merits=10)
    next(row for row in data[0] if row["event_id"] == identity)["payload"]["MeritsGained"] = 510
    return data


def test_internal_union_keeps_corrected_amount_once_and_does_not_restore_quest_part():
    value = supplement(shared_data())
    assert len(value["payments"]) == 1
    assert value["payments"][0]["assigned_merits"] == 10
    assert value["payments"][0]["status"] == "shared"
    assert value["baskets"][0]["known_assigned_merits"] == 10
    assert value["baskets"][0]["assigned_merits"] is None
    assert "payment_identity_conflict" not in value["baskets"][0]["limitations"]


def test_visible_external_relation_before_rarity_filter_is_not_copied_into_subtotal():
    data = shared_data()
    external = {**data[1][0], "event_id": 999, "system_address": 909, "commodity": "outside"}
    data[1].append(external)
    data[2][999] = {"value": False}
    value = supplement(data)
    assert 999 in value["payments"][0]["sale_event_ids"]
    assert value["baskets"][0]["known_assigned_merits"] == 0
    assert value["baskets"][0]["assigned_merits"] is None


def test_real_amount_conflict_is_distinct_from_nearby_concurrent_cause():
    data = shared_data()
    inserted(data, 209, "MissionCompleted", Donated=500)
    clean = basket(data)
    assert "concurrent_payment_sources" in clean["limitations"]
    assert clean["payment_status"] == "incomplete" and clean["known_assigned_merits"] == 10
    data[1][1]["merits"] = 11
    conflict = basket(data)
    assert conflict["payment_status"] == "conflict" and conflict["known_assigned_merits"] == 0
    assert "payment_identity_conflict" in conflict["limitations"]
    assert conflict["quantity_status"] == "complete"


@pytest.mark.parametrize("amount,expected", [(0, 0), (None, 0), (True, 0), (1.0, 0), (float("nan"), 0)])
def test_zero_invalid_and_unknown_corrected_amounts_are_not_invented_totals(amount, expected):
    data = shared_data()
    for sale in data[1]:
        sale["merits"] = amount
    value = supplement(data)
    assert value["baskets"][0]["known_assigned_merits"] == expected
    assert value["baskets"][0]["assigned_merits"] is None
    json.dumps(value, allow_nan=False)


def test_ports_and_payment_dates_use_only_the_received_native_events():
    data = received()
    for sale in data[1]:
        sale["station_name"] = "Never borrow this fallback"
    value = supplement(data)
    context = value["baskets"][0]["source_context"]
    assert context["origin_port_observation"] == {
        "system_name": "Received A",
        "station_name": "Port A",
        "observed_at": stamp(101),
        "event_id": 6,
    }
    assert context["sale_port_observation"]["observed_at"] == stamp(201)
    assert value["payments"][0]["payment_at"] == stamp(211)
    assert "payment_at" not in value["baskets"][0]["lines"][0]["sale_parts"][0]


def test_missing_dock_does_not_invent_names_or_change_closed_quantities():
    events, sales, rarity = received(2)
    value = supplement(([row for row in events if row["event"] != "Docked"], sales, rarity))
    assert all(item["quantity_status"] == "complete" for item in value["baskets"])
    assert value["baskets"][0]["source_context"]["origin_port_observation"] == {
        "system_name": None,
        "station_name": None,
        "observed_at": None,
        "event_id": None,
    }
    assert value["cycles"][0]["complete"] is False
    assert "cycle_docking_missing" in value["cycles"][0]["limitations"]


def test_projection_and_historical_retention_copy_observed_context_without_rebinding():
    data = derive(received())
    original = deepcopy(data["basket_observations"])
    selected = {"status": "received", "payload": {"Ship": "other", "ShipID": 99}, "at": stamp(500)}
    projected = rare_local.project_for_ship(data, selected)
    assert projected["basket_observations"] == original
    assert projected["basket_observations"] is not data["basket_observations"]
    data["power"] = POWER
    historical = local_activities.historical_references([data], reason="reader_failed")[0]
    assert historical["basket_observations"] == original
    retained = local_activities.retain_references(
        [
            {
                "activity_key": "sell_rare_goods",
                "system_address": ADDRESS,
                "power": POWER,
                "reason_codes": ["reader_failed"],
            }
        ],
        [data],
    )[0]
    assert retained["basket_observations"] == original


def received_loadout(data, seconds, *, changed=False):
    payload = deepcopy(data[0][1]["payload"])
    payload.pop("event")
    payload.pop("timestamp")
    if changed:
        payload["Modules"][0]["Item"] = "int_hyperdrive_size4_class3"
    row = inserted(data, seconds, "Loadout", **payload)
    row["system_address"] = None
    return row


@pytest.mark.parametrize("phase", ["purchase", "fraction"])
def test_transaction_under_other_configuration_keeps_its_qualification_after_return(phase):
    data = received()
    if phase == "purchase":
        received_loadout(data, 115, changed=True)
        received_loadout(data, 125)
    else:
        received_loadout(data, 215, changed=True)
        received_loadout(data, 225)
    value = basket(data)
    assert value["quantity_status"] == "partial"
    assert value["limitations"][0] == "cycle_context_changed"
    assert value["remaining_quantity"] is None


def test_intermediate_configuration_return_only_qualifies_the_cycle_without_poisoning_quantities():
    data = received(2)
    received_loadout(data, 1132, changed=True)
    received_loadout(data, 1134)
    result = supplement(data)
    assert all(value["quantity_status"] == "complete" for value in result["baskets"])
    assert all("cycle_context_changed" not in value["limitations"] for value in result["baskets"])
    assert len(result["cycles"]) == 1
    assert result["cycles"][0]["complete"] is False
    assert "cycle_context_changed" in result["cycles"][0]["limitations"]


def test_renewed_identical_loadout_is_compatible_at_purchases_fractions_and_in_cycle():
    data = received(2)
    received_loadout(data, 115)
    received_loadout(data, 215)
    result = supplement(data)
    assert all(value["quantity_status"] == "complete" for value in result["baskets"])
    assert result["cycles"][0]["complete"] is True
    assert "cycle_context_changed" not in result["cycles"][0]["limitations"]


@pytest.mark.parametrize("kind", ["EjectCargo", "CollectCargo", "CargoTransfer", "MiningRefined"])
@pytest.mark.parametrize("local_id_order", ["before", "after"])
def test_final_sale_and_relevant_mutation_are_qualified_before_closure_for_both_id_orders(kind, local_id_order):
    data = received()
    baseline = supplement(deepcopy(data))["coverage"]["basket_provenance_links"]
    payload = (
        {"Transfers": [{"Type": "rare_beta", "Count": 1}]}
        if kind == "CargoTransfer"
        else {
            "Type": "rare_beta",
            "Count": 1,
        }
    )
    mutation = inserted(data, 230, kind, **payload)
    if local_id_order == "before":
        mutation["event_id"] = 0
    result = supplement(data)
    value = result["baskets"][0]
    assert value["quantity_status"] == "partial"
    assert value["limitations"][0] == "chronological_order_ambiguous"
    assert value["remaining_quantity"] is None
    assert mutation["event_id"] in value["cargo_event_ids"]
    assert "basket_sale_exceeds_remainder" not in value["limitations"]
    assert "basket_cargo_provenance_interrupted" not in value["limitations"]
    # The mutation is emitted in cargo references and in the affected key's
    # stock sources. A transfer also emits its indexed movement reference.
    assert result["coverage"]["basket_provenance_links"] == baseline + 2 + int(kind == "CargoTransfer")


def test_native_refining_without_count_at_final_sale_is_possible_not_a_certain_interruption():
    data = received()
    mutation = inserted(data, 230, "MiningRefined", Type="rare_beta")
    value = basket(data)
    assert value["quantity_status"] == "partial"
    assert value["limitations"][0] == "chronological_order_ambiguous"
    assert mutation["event_id"] in value["cargo_event_ids"]
    assert "basket_cargo_provenance_interrupted" not in value["limitations"]


@pytest.mark.parametrize("key,count", [("other", 1), ("rare_beta", 0)])
@pytest.mark.parametrize("local_id_order", ["before", "after"])
def test_final_bucket_foreign_or_zero_mutation_does_not_invent_quantitative_ambiguity(key, count, local_id_order):
    data = received()
    mutation = inserted(data, 230, "EjectCargo", Type=key, Count=count)
    if local_id_order == "before":
        mutation["event_id"] = 0
    value = basket(data)
    assert value["quantity_status"] == "complete"
    assert value["remaining_quantity"] == 0
    assert "chronological_order_ambiguous" not in value["limitations"]
    assert "basket_cargo_provenance_interrupted" not in value["limitations"]


def test_strictly_later_mutation_does_not_rewrite_the_previous_dated_completion():
    data = received()
    inserted(data, 233, "CollectCargo", Type="rare_beta", Count=1)
    value = basket(data)
    assert value["quantity_status"] == "complete" and value["last_sale_at"] == stamp(230)
    assert value["remaining_quantity"] == 0


def test_multidestination_middle_basket_is_predecessor_at_its_real_final_port():
    data = received(3)
    dock = next(row for row in data[0] if row["event"] == "Docked" and row["timestamp"] == stamp(1201))
    dock["payload"]["MarketID"] = 73
    for source in data[1]:
        if stamp(1210) <= source["sold_at"] <= stamp(1220):
            source["market_id"] = 73
            next(row for row in data[0] if row["event_id"] == source["event_id"])["payload"]["MarketID"] = 73
    inserted(data, 1229, "Docked", MarketID=22, StationName="Port B", StarSystem="Received B", StationType="Coriolis")
    result = supplement(data)
    assert len(result["baskets"]) == 3
    middle, final = result["baskets"][1:]
    assert middle["sale_key"] == [ADDRESS, 73]
    assert middle["quantity_status"] == "partial"
    cycle = next(value for value in result["cycles"] if value["end_basket_id"] == final["basket_id"])
    assert cycle["start_basket_id"] == middle["basket_id"]
    assert cycle["started_at"] == stamp(1230)
    assert cycle["seconds"] == 1000
    assert cycle["complete"] is False


def test_typed_power_movements_leave_the_other_basket_lines_and_stock_intact():
    data = received()
    inserted(data, 115, "PowerplayCollect", Type="power_supplies", Count=7)
    inserted(data, 117, "Cargo", Vessel="Ship", Count=17)
    inserted(data, 124, "PowerplayDeliver", Type="power_supplies", Count=7)
    inserted(data, 126, "Cargo", Vessel="Ship", Count=30)
    group = basket(data)
    control = basket(received())
    assert group["quantity_status"] == control["quantity_status"] == "complete"
    assert group["limitations"] == control["limitations"]
    assert "basket_initial_absence_unproven" not in group["limitations"]


def test_delivery_exceeding_known_ship_stock_leaves_the_basket_partial():
    data = received()
    inserted(data, 125, "PowerplayDeliver", Type="power_supplies", Count=7)
    group = basket(data)
    assert group["quantity_status"] == "partial"
    assert "coverage_incomplete" in group["limitations"]


def test_stock_balance_explains_named_power_goods_without_assigning_them_to_a_purchase():
    data = received()
    movement = inserted(data, 125, "PowerplayCollect", Type="rare_alpha", Count=7)
    final = next(row for row in data[0] if row["timestamp"] == stamp(232))
    final["payload"].update(Count=7, Inventory=[{"Name": "rare_alpha", "Count": 7}])
    packet = supplement(data)
    group = packet["baskets"][0]
    key = next(key for key in group["stock_balance"]["keys"] if key["commodity"] == "rare_alpha")
    assert key["balance_status"] == "balanced"
    assert key["purchased_quantity"] == key["sold_quantity"] == 10
    assert key["observed_ship_quantity"] == key["expected_ship_quantity"] == 7
    assert key["lot_allocation_status"] == "unallocated"
    assert [(m["kind"], m["event_id"], m["ship_delta"]) for m in key["movements"]] == [
        ("PowerplayCollect", movement["event_id"], 7)
    ]

    from emerit import i18n, local_activity_present

    original = i18n.interface().code
    try:
        for code, shown in (("fr", "Collecte Powerplay"), ("en", "Powerplay collection")):
            i18n.install(code)
            proof = next(value for _, value in local_activity_present._basket_proofs(packet, group) if shown in value)
            assert str(movement["event_id"]) in proof and "7 t" in proof
    finally:
        i18n.install(original)
