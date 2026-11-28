# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Captured Ship conservation is separate from purchase-lot attribution."""

import sys
from copy import deepcopy
from datetime import datetime

import pytest

from emerit import local_activity_present, rare_local
from emerit.journal.events import JournalContext, build_row
from tests.test_rare_observed_baskets import derive, inserted, received, stamp, typed
from tests.test_rare_observed_baskets_reader import NOW, persist_received, read
from tests.test_rare_observed_multi_origins import received_two_origins


class FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


@pytest.fixture(autouse=True)
def fixed_clocks(monkeypatch):
    for name, module in tuple(sys.modules.items()):
        if name.startswith("emerit.") and getattr(module, "datetime", None) is datetime:
            monkeypatch.setattr(module, "datetime", FrozenDateTime)


def repeated_without_movements():
    data = received()
    inserted(data, 119, "MarketBuy", Type="rare_alpha", Count=5, MarketID=11)
    for seconds, count in ((210, 12), (220, 3)):
        row = next(row for row in data[0] if row["timestamp"] == stamp(seconds))
        row["payload"].update(Count=count, TotalSale=count * 1000)
        next(sale for sale in data[1] if sale["event_id"] == row["event_id"]).update(
            tons=count, total_sale=count * 1000
        )
    return data


def received_stock_history():
    """Native three-phase history, including prefix, return and no-sale boundary."""
    data = received_two_origins(3, multi_cycles={0})
    events, sales, rarity = data
    removed = {
        row["event_id"]
        for row in events
        if stamp(1210) <= row["timestamp"] <= stamp(1231) and row["event"] in {"MarketSell", "PowerplayMerits"}
    }
    events[:] = [row for row in events if row["event_id"] not in removed]
    sales[:] = [sale for sale in sales if sale["event_id"] not in removed]
    for identity in list(rarity):
        if identity in removed:
            del rarity[identity]
    for seconds, count in ((210, 12), (220, 3)):
        native = next(row for row in events if row["timestamp"] == stamp(seconds))
        native["payload"].update(Count=count, TotalSale=count * 1000)
        sale = next(sale for sale in sales if sale["event_id"] == native["event_id"])
        sale.update(tons=count, total_sale=count * 1000)

    def carrier(seconds):
        inserted(data, seconds, "FSDJump", SystemAddress=505, StarSystem="Observed transfer system")
        inserted(
            data,
            seconds + 1,
            "Docked",
            SystemAddress=505,
            MarketID=55,
            StationType="FleetCarrier",
            StarSystem="Observed transfer system",
            StationName="Observed transfer carrier",
        )

    def transfer(seconds, *entries):
        inserted(
            data,
            seconds,
            "CargoTransfer",
            Transfers=[{"Type": key, "Count": count, "Direction": direction} for key, count, direction in entries],
        )

    def cargo(seconds, **counts):
        row = next((row for row in events if row["timestamp"] == stamp(seconds)), None)
        payload = {
            "Vessel": "Ship",
            "Count": sum(counts.values()),
            "Inventory": [{"Name": key, "Count": count, "Stolen": 0} for key, count in counts.items() if count],
        }
        if row is None:
            inserted(data, seconds, "Cargo", **payload)
        else:
            row["payload"].update(payload)

    cargo(3)
    carrier(9)
    transfer(12, ("rare_alpha", 4, "toship"))
    inserted(data, 13, "Undocked")
    inserted(data, 14, "CollectCargo", Type="water", Count=1, Stolen=False)
    inserted(data, 119, "MarketBuy", Type="rare_alpha", Count=5, MarketID=33, StolenGoods=False)
    carrier(140)
    transfer(142, ("rare_alpha", 4, "tocarrier"))
    cargo(143, rare_alpha=15, rare_beta=20, water=1)
    transfer(144, ("rare_alpha", 4, "toship"))
    cargo(145, rare_alpha=19, rare_beta=20, water=1)
    inserted(data, 146, "Undocked")
    cargo(232, rare_alpha=4, water=1)
    carrier(240)
    transfer(242, ("rare_alpha", 4, "tocarrier"))
    cargo(243, water=1)
    inserted(data, 244, "Undocked")
    carrier(1140)
    transfer(1142, ("rare_alpha", 10, "tocarrier"), ("rare_beta", 20, "tocarrier"))
    cargo(1143, water=1)
    inserted(data, 1144, "Undocked")
    cargo(1232, water=1)
    cargo(2232, water=1)
    events.sort(key=lambda row: (row["timestamp"], row["event_id"]))
    context = JournalContext()
    for index, row in enumerate(events, 1):
        context.update(row["payload"])
        native = build_row(row["payload"], index, 0, context)
        row.update(system_address=native.system_address, market_id=native.market_id)
    return data


def balances(data, **kwargs):
    return derive(data, **kwargs)["basket_observations"]


def test_received_history_keeps_real_prefix_and_raw_zero_boundaries_without_allocating_lots():
    data = received_stock_history()
    untouched = deepcopy(data)
    group = balances(data)
    first, last = group["baskets"]
    assert group["cycles"] == [] and group["coverage"]["complete"] is True
    assert len(first["purchase_event_ids"]) == 3 and len(last["purchase_event_ids"]) == 2
    assert first["quantity_status"] == "excluded"
    assert all(line["sold_quantity"] is None and line["remaining_quantity"] is None for line in first["lines"])
    stock = first["stock_balance"]
    assert stock["complete"] is True
    assert stock["endpoint"]["kind"] == "tracked_keys_zero"
    assert stock["endpoint"]["at"] == stamp(243)
    alpha, beta = stock["keys"]
    assert alpha["commodity"] == "rare_alpha" and beta["commodity"] == "rare_beta"
    assert (alpha["initial_quantity"], alpha["initial_inventory_event_id"]) == (0, 4)
    assert (alpha["prefix_ship_delta"], alpha["prefix_complete"]) == (4, True)
    assert (alpha["purchased_quantity"], alpha["sold_quantity"]) == (15, 15)
    assert (alpha["transfer_in_quantity"], alpha["transfer_out_quantity"]) == (4, 8)
    assert (alpha["expected_ship_quantity"], alpha["observed_ship_quantity"], alpha["balance_status"]) == (
        0,
        0,
        "balanced",
    )
    assert alpha["lot_allocation_status"] == "unallocated"
    assert [move["ship_delta"] for move in alpha["movements"]] == [4, -4, 4, -4]
    assert [move["phase"] for move in alpha["movements"]] == ["prefix", "basket", "basket", "basket"]
    assert alpha["movements"][2]["counterpart_kind"] == "unknown"
    assert "source_compartment_unknown" in alpha["movements"][2]["limitations"]
    assert (beta["purchased_quantity"], beta["sold_quantity"], beta["balance_status"]) == (20, 20, "balanced")
    assert all(value["balance_status"] == "balanced" for value in last["stock_balance"]["keys"])
    assert first["assigned_merits"] is None and last["assigned_merits"] is None
    assert data == untouched


def test_repeated_key_without_transfers_balances_without_assigning_the_fractions():
    value = balances(repeated_without_movements())["baskets"][0]
    alpha = value["stock_balance"]["keys"][0]
    assert alpha["balance_status"] == "balanced" and alpha["lot_allocation_status"] == "unallocated"
    assert alpha["purchased_quantity"] == alpha["sold_quantity"] == 15
    assert alpha["expected_ship_quantity"] == alpha["observed_ship_quantity"] == 0
    assert len(alpha["purchase_event_ids"]) == 2 and len(alpha["sale_event_ids"]) == 2
    assert all(line["sale_parts"] == [] for line in value["lines"] if line["commodity"] == "rare_alpha")
    assert value["remaining_quantity"] is None


def test_unchanged_mono_identity_legacy_and_payments_survive_the_additive_stock_packet():
    data = received(2)
    packet = derive(data)
    from emerit.rules import load_rules
    from tests.test_rare_observed_baskets import ADDRESS, POWER

    legacy = rare_local.derive(*data, now=NOW, power=POWER, system_address=ADDRESS, rules=load_rules())
    supplement = packet.pop("basket_observations")
    assert typed(packet) == typed(legacy)
    for basket in supplement["baskets"]:
        expected_id = rare_local._hash(
            [
                "rare_baskets_1",
                [[101, 11]],
                [202, 22],
                basket["purchase_event_ids"],
                basket["sale_event_ids"],
            ]
        )
        assert basket["basket_id"] == expected_id and basket["quantity_status"] == "complete"
        assert basket["assigned_merits"] is None and basket["known_assigned_merits"] == 30
    assert len(supplement["cycles"]) == 1 and supplement["cycles"][0]["seconds"] == 1000


def test_no_sale_stock_boundary_is_not_skipped_even_when_it_cannot_be_displayed():
    data = received(3)
    removed = {row["event_id"] for row in data[0] if stamp(1210) <= row["timestamp"] <= stamp(1231)}
    data[0][:] = [row for row in data[0] if row["event_id"] not in removed]
    data[1][:] = [row for row in data[1] if row["event_id"] not in removed]
    inserted(
        data,
        1205,
        "CargoTransfer",
        Transfers=[
            {"Type": "rare_alpha", "Count": 10, "Direction": "tocarrier"},
            {"Type": "rare_beta", "Count": 20, "Direction": "tocarrier"},
        ],
    )
    group = balances(data)
    assert len(group["baskets"]) == 2
    assert all(item["quantity_status"] == "complete" for item in group["baskets"])
    assert group["cycles"] == []


def test_an_old_inventory_does_not_certify_the_expected_stock_after_later_sales():
    data = received()
    data[0][:] = [row for row in data[0] if row["event"] != "Cargo" or row["timestamp"] == stamp(3)]
    inserted(
        data,
        125,
        "Cargo",
        Vessel="Ship",
        Count=30,
        Inventory=[
            {"Name": "rare_alpha", "Count": 10},
            {"Name": "rare_beta", "Count": 20},
        ],
    )
    stock = balances(data)["baskets"][0]["stock_balance"]
    alpha = stock["keys"][0]
    assert alpha["expected_ship_quantity"] == 0 and alpha["observed_ship_quantity"] == 10
    assert alpha["balance_status"] == "unknown" and alpha["observed_at"] == stamp(125)
    assert "stock_observation_stale" in alpha["limitations"]
    assert stock["endpoint"] is None


def test_contradictory_cargo_after_normal_sale_completion_is_still_received():
    data = received()
    final = data[0][-1]
    final["payload"].update(Vessel="Ship", Count=1, Inventory=[{"Name": "rare_alpha", "Count": 1}])
    stock = balances(data)["baskets"][0]["stock_balance"]
    alpha = stock["keys"][0]
    assert (alpha["expected_ship_quantity"], alpha["observed_ship_quantity"]) == (0, 1)
    assert alpha["balance_status"] == "contradiction" and alpha["inventory_event_id"] == final["event_id"]
    assert stock["endpoint"] is None


@pytest.mark.parametrize(
    "mutation", ["direction", "direction_list", "direction_dict", "count", "key", "simultaneous", "unsupported"]
)
def test_unqualified_movements_remain_unknown_despite_a_later_zero(mutation):
    data = repeated_without_movements()
    row = inserted(data, 140, "CargoTransfer", Transfers=[{"Type": "rare_alpha", "Count": 1, "Direction": "toship"}])
    if mutation == "direction":
        row["payload"]["Transfers"][0]["Direction"] = "unknown"
    elif mutation in {"direction_list", "direction_dict"}:
        row["payload"]["Transfers"][0]["Direction"] = [] if mutation == "direction_list" else {}
    elif mutation == "count":
        row["payload"]["Transfers"][0]["Count"] = True
    elif mutation == "key":
        row["payload"]["Transfers"][0].pop("Type")
    elif mutation == "simultaneous":
        row["timestamp"] = row["payload"]["timestamp"] = stamp(210)
    else:
        row.update(event="MiningRefined")
        row["payload"] = {"event": "MiningRefined", "timestamp": stamp(140), "Type": "rare_alpha"}
    alpha = balances(data)["baskets"][0]["stock_balance"]["keys"][0]
    assert alpha["balance_status"] == "unknown" and alpha["expected_ship_quantity"] is None
    assert alpha["observed_ship_quantity"] == 0


def test_srv_inventory_does_not_close_or_certify_ship_stock():
    data = repeated_without_movements()
    final = next(row for row in data[0] if row["timestamp"] == stamp(232))
    final["payload"]["Vessel"] = "SRV"
    stock = balances(data)["baskets"][0]["stock_balance"]
    assert stock["endpoint"] is None
    assert all(key["balance_status"] == "unknown" for key in stock["keys"])


def test_a_qualified_seed_before_the_capture_window_does_not_prove_the_prefix(conn, settings):
    persist_received(conn, settings, seed_mode="single")
    value = read(conn, budget=rare_local.ReadBudget(history_days=1))["basket_observations"]["baskets"][0]
    assert value["quantity_status"] == "complete"
    for key in value["stock_balance"]["keys"]:
        assert key["initial_quantity"] == 0 and key["initial_inventory_event_id"] == 4
        assert key["prefix_complete"] is False and key["prefix_ship_delta"] is None
        assert key["expected_ship_quantity"] is None and key["balance_status"] == "unknown"


def test_a_new_in_window_anchor_before_purchase_has_its_own_identity(conn, settings):
    persist_received(conn, settings, seed_mode="single", replacement="before")
    value = read(conn, budget=rare_local.ReadBudget(history_days=1))["basket_observations"]["baskets"][0]
    for key in value["stock_balance"]["keys"]:
        assert key["initial_inventory_event_id"] != 4 and key["prefix_complete"] is True
        assert key["balance_status"] == "balanced"


def test_new_stock_references_are_charged_and_cannot_be_emitted_for_free():
    data = received_stock_history()
    complete = balances(data)
    cost = complete["coverage"]["combined_provenance_links"]
    bounded = balances(data, budget=rare_local.ReadBudget(max_provenance_links=cost - 1))
    assert bounded["coverage"]["combined_provenance_links"] <= cost - 1
    assert bounded["coverage"]["omitted_count"] > 0
    assert "provenance_limit" in bounded["coverage"]["reasons"]


def test_partial_capture_does_not_certify_stock_or_replace_legacy_refusals():
    data = received_stock_history()
    group = balances(data, budget=rare_local.ReadBudget(max_events=50))
    assert group["coverage"]["complete"] is False
    assert all(
        key["balance_status"] != "balanced" for basket in group["baskets"] for key in basket["stock_balance"]["keys"]
    )


def test_summary_and_counted_proofs_separate_stock_from_allocation():
    rare = derive(received_stock_history())
    first = rare["basket_observations"]["baskets"][0]
    result = local_activity_present.basket_projection([rare], basket_id=first["basket_id"], basket_details=True)
    assert result["section"] is not None
    text = " ".join(str(block[1]) for block in result["section"].blocks)
    assert "Stock des marchandises suivies : équilibré." in text
    assert "Le solde du stock ne répartit pas les ventes entre les achats." in text
    assert "Variation avant le premier achat : 4 t." in text and "entrées 4 t · sorties 8 t" in text
    assert "Marchandises suivies à zéro" in text
    assert "La soute d'origine de cette entrée n'est pas identifiée." in text
    collapsed = local_activity_present.basket_projection([rare], basket_id=first["basket_id"])
    assert collapsed["proof_line_count"] == result["proof_line_count"] > 0
    assert collapsed["details_open"] is False


def test_a_prior_contradiction_is_dated_separately_from_the_latest_matching_control():
    data = received()
    bad = inserted(
        data,
        125,
        "Cargo",
        Vessel="Ship",
        Count=29,
        Inventory=[
            {"Name": "rare_alpha", "Count": 9},
            {"Name": "rare_beta", "Count": 20},
        ],
    )
    value = balances(data)["baskets"][0]
    alpha = value["stock_balance"]["keys"][0]
    assert alpha["balance_status"] == "balanced"
    assert alpha["expected_ship_quantity"] == alpha["observed_ship_quantity"] == 0
    assert alpha["observed_at"] == stamp(232)
    assert alpha["contradictions"] == [
        {
            "inventory_event_id": bad["event_id"],
            "at": stamp(125),
            "expected_ship_quantity": 10,
            "observed_ship_quantity": 9,
        }
    ]
    assert "stock_inventory_contradiction" in alpha["limitations"]


@pytest.mark.parametrize("cycle,expected", [(0, 1), (1, 0)])
def test_mutation_after_native_sale_completion_cannot_supply_either_cycle_endpoint(cycle, expected):
    data = received(3)
    inserted(
        data,
        cycle * 1000 + 231.5,
        "CargoTransfer",
        Transfers=[
            {"Type": "rare_alpha", "Count": 1, "Direction": "toship"},
        ],
    )
    group = balances(data)
    assert len(group["baskets"]) == 3 and len(group["cycles"]) == expected
    assert group["baskets"][cycle]["stock_balance"]["keys"][0]["balance_status"] == "contradiction"


def test_line_quota_refuses_a_large_raw_group_before_calculating_stock(monkeypatch):
    data = received()
    for index in range(257):
        inserted(data, 126 + index / 1000, "MarketBuy", Type=f"synthetic_extra_{index}", Count=1, MarketID=11)

    def forbidden(*args):
        raise AssertionError("stock calculation before cheap line quota")

    monkeypatch.setattr(rare_local, "_basket_stock", forbidden)
    group = balances(data)
    assert group["baskets"] == [] and group["coverage"]["omitted_count"] == 1


def test_later_ambiguous_transfers_do_not_erase_the_received_prefix():
    data = received_stock_history()
    returning = next(row for row in data[0] if row["timestamp"] == stamp(144))
    returning["timestamp"] = returning["payload"]["timestamp"] = stamp(142)
    alpha = balances(data)["baskets"][0]["stock_balance"]["keys"][0]
    assert alpha["prefix_complete"] is True and alpha["prefix_ship_delta"] == 4
    assert alpha["balance_status"] == "unknown" and alpha["expected_ship_quantity"] is None
    assert "chronological_order_ambiguous" in alpha["limitations"]


@pytest.mark.parametrize("caller_transaction", [False, True])
def test_stock_failure_releases_only_the_reader_own_snapshot(conn, settings, monkeypatch, caller_transaction):
    persist_received(conn, settings)
    if caller_transaction:
        conn.execute("BEGIN IMMEDIATE")

    def fail(*args):
        raise ValueError("synthetic stock failure")

    monkeypatch.setattr(rare_local, "_basket_stock", fail)
    try:
        with pytest.raises(ValueError, match="synthetic stock failure"):
            read(conn)
        assert conn.in_transaction is caller_transaction
    finally:
        conn.rollback()


@pytest.mark.parametrize("ended", [False, True])
def test_post_sale_movement_extends_only_a_stock_observation_without_a_received_zero_boundary(ended):
    data = received(2)
    first_zero = next(row for row in data[0] if row["timestamp"] == stamp(232))
    if not ended:
        data[0].remove(first_zero)
    transfer = inserted(
        data,
        233,
        "CargoTransfer",
        Transfers=[
            {"Type": "rare_alpha", "Count": 2, "Direction": "toship"},
        ],
    )
    final = next(row for row in data[0] if row["timestamp"] == stamp(1232))
    final["payload"].update(Vessel="Ship", Count=2, Inventory=[{"Name": "rare_alpha", "Count": 2}])
    first, second = balances(data)["baskets"]
    alpha = first["stock_balance"]["keys"][0]
    if ended:
        assert first["stock_balance"]["endpoint"]["inventory_event_id"] == first_zero["event_id"]
        assert alpha["observed_at"] == stamp(232)
        assert alpha["expected_ship_quantity"] == alpha["observed_ship_quantity"] == 0
        assert alpha["balance_status"] == "balanced" and alpha["movements"] == []
    else:
        assert first["stock_balance"]["endpoint"] is None
        assert alpha["transfer_in_quantity"] == alpha["expected_ship_quantity"] == 2
        assert alpha["balance_status"] == "unknown" and alpha["observed_at"] == stamp(3)
        assert alpha["movements"][0]["event_id"] == transfer["event_id"]
    next_alpha = second["stock_balance"]["keys"][0]
    assert next_alpha["prefix_ship_delta"] == 2
    assert next_alpha["initial_quantity"] == 0
    if ended:
        assert next_alpha["initial_inventory_event_id"] == first_zero["event_id"]
    assert next_alpha["expected_ship_quantity"] == next_alpha["observed_ship_quantity"] == 2


def test_a_later_inventory_cannot_move_a_stock_boundary_already_received():
    data = received()
    first_zero = data[0][-1]
    inserted(data, 233, "CargoTransfer", Transfers=[{"Type": "rare_alpha", "Count": 2, "Direction": "toship"}])
    inserted(data, 234, "Cargo", Vessel="Ship", Count=2, Inventory=[{"Name": "rare_alpha", "Count": 2}])
    stock = balances(data)["baskets"][0]["stock_balance"]
    assert stock["endpoint"]["inventory_event_id"] == first_zero["event_id"]
    alpha = stock["keys"][0]
    assert alpha["inventory_event_id"] == first_zero["event_id"] and alpha["observed_at"] == stamp(232)
    assert alpha["expected_ship_quantity"] == alpha["observed_ship_quantity"] == 0
    assert alpha["balance_status"] == "balanced" and alpha["movements"] == []
