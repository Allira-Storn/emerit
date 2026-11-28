# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Native-shaped cargo notifications and independently received rare loops."""

from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta

import pytest

from emerit import rare_local
from emerit.rules import load_rules

POWER = "Arissa Lavigny-Duval"
BASE = datetime(2026, 9, 23, 12, tzinfo=UTC)
NOW = datetime(2026, 9, 25, 15, tzinfo=UTC)
ADDRESS = 404


def _stamp(seconds):
    return (BASE + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def _route(*, gains=(80, 120, 160), ranks=False):
    events, sales, rarity = [], [], {}

    def event(seconds, kind, **payload):
        identity = len(events) + 1
        events.append({"event_id": identity, "timestamp": _stamp(seconds), "event": kind, "payload": payload})
        return identity

    event(0, "LoadGame", ShipID=71, Ship="synthetic_cargo_ship")
    event(
        1,
        "Loadout",
        ShipID=71,
        Ship="synthetic_cargo_ship",
        CargoCapacity=24,
        MaxJumpRange=32.0,
        Modules=[{"Slot": "FrameShiftDrive", "Item": "int_hyperdrive_size4_class5"}],
    )
    event(2, "Powerplay", Power=POWER, Rank=3)
    event(3, "Cargo", Vessel="Ship", Count=0, Inventory=[])
    for index, (seconds, gain) in enumerate(zip((300, 900, 1800), gains, strict=False)):
        event(seconds - 180, "FSDJump", SystemAddress=303)
        event(seconds - 170, "Docked", MarketID=31, StationType="Coriolis", StationName="Synthetic Origin")
        event(seconds - 160, "MarketBuy", MarketID=31, Type="rare_beta", Count=12)
        event(seconds - 159, "Cargo", Vessel="Ship", Count=12)
        if ranks:
            event(seconds - 158, "PowerplayRank", Rank=index + 4)
        event(seconds - 60, "FSDJump", SystemAddress=ADDRESS)
        event(seconds - 50, "Docked", MarketID=42, StationType="Coriolis", StationName="Synthetic Sale")
        identity = event(seconds, "MarketSell", MarketID=42, Type="rare_beta", Count=12)
        payment = event(seconds + 1, "PowerplayMerits", MeritsGained=gain)
        event(seconds + 2, "Cargo", Vessel="Ship", Count=0)
        sales.append(
            {
                "event_id": identity,
                "sold_at": _stamp(seconds),
                "market_id": 42,
                "system_address": ADDRESS,
                "commodity": "rare_beta",
                "tons": 12,
                "total_sale": 36000,
                "avg_price_paid": 200,
                "merits": gain,
                "merits_event_id": payment,
                "pp_activity": "reinforcement",
                "controlling_power": POWER,
                "powerplay_state": "Fortified",
            }
        )
        rarity[identity] = {
            "value": True,
            "status": "explicit",
            "relation": "at_or_before",
            "observed_at": _stamp(seconds - 1),
            "snapshot_ids": [index + 1],
        }
    return events, sales, rarity


def _derive(data, **current):
    return rare_local.derive(
        *data,
        now=NOW,
        power=POWER,
        system_address=ADDRESS,
        rules=load_rules(),
        current={
            "effect": "reinforcement",
            "target_power": POWER,
            "state": "Fortified",
            "market_open": True,
            "pad_fits": True,
            "legality": True,
            **current,
        },
    )


def test_native_notifications_preserve_origin_and_full_cycle_cadence():
    result = _derive(_route())
    assert all(lot["source_market_id"] == 31 for lot in result["lots"])
    assert all(cycle["complete"] for cycle in result["cycles"])
    group = result["groups"][0]
    assert group["cycle_count"] == 2 and group["complete_seconds"] == 1500
    assert group["complete_cycle_merits"] == 280
    assert group["observed_merits_per_hour"] == 672
    assert result["proposal"]["merits_per_hour"] == 672


@pytest.mark.parametrize(
    "payload",
    [
        {"Vessel": "Ship", "Count": 13},
        {"Vessel": "Ship", "Count": True},
        {"Vessel": "Ship", "Count": -1},
        {"Vessel": "Ship", "Count": "12"},
        {"Vessel": "Unknown", "Count": 12},
        {"Vessel": [], "Count": 12},
        {"Count": 12},
        {"Vessel": "Ship", "Count": 12, "Inventory": None},
        {"Vessel": "Ship", "Count": 12, "Inventory": [{"Name": "other_ship_cargo", "Count": 12}]},
        {"Vessel": "Ship", "Count": 12, "Inventory": [{"Name": "rare_beta", "Count": True}]},
        {"Vessel": "Ship", "Count": True, "Inventory": [{"Name": "rare_beta", "Count": 12}]},
    ],
)
def test_invalid_or_divergent_notification_does_not_establish_origin(payload):
    data = _route(gains=(80,))
    notification = next(row for row in data[0] if row["event"] == "Cargo" and row["payload"].get("Count") == 12)
    notification["payload"] = payload
    lot = _derive(data)["lots"][0]
    assert lot["source_market_id"] is None
    assert "origin_unknown" in lot["limitations"]


def test_unknown_ship_hold_cannot_be_reconstructed_from_count_alone():
    data = _route(gains=(80,))
    data[0][3]["payload"] = {"Vessel": "Ship", "Count": 7}
    lot = _derive(data)["lots"][0]
    assert lot["source_market_id"] is None


@pytest.mark.parametrize("inventory", [None, [{"Name": "other_srv_cargo", "Count": 2}]])
def test_srv_inventory_and_notifications_do_not_replace_ship_cargo(inventory):
    data = _route()
    payload = {"Vessel": "SRV", "Count": 2}
    if inventory is not None:
        payload["Inventory"] = inventory
    data[0].append({"event_id": 1001, "timestamp": _stamp(145), "event": "Cargo", "payload": payload})
    result = _derive(data)
    assert result["lots"][0]["source_market_id"] == 31
    assert result["proposal"]["merits_per_hour"] == 672


def test_complete_matching_inventory_preserves_purchase_provenance():
    data = _route()
    for row in data[0]:
        if row["event"] == "Cargo" and row["payload"].get("Count") == 12:
            row["payload"]["Inventory"] = [{"Name": "rare_beta", "Count": 12}]
    assert _derive(data)["proposal"]["merits_per_hour"] == 672


def test_multiple_purchases_remain_ambiguous_despite_concordant_total_notifications():
    data = _route(gains=(80,))
    buy = next(row for row in data[0] if row["event"] == "MarketBuy")
    buy["payload"]["Count"] = 6
    notification = next(row for row in data[0] if row["event"] == "Cargo" and row["payload"].get("Count") == 12)
    notification["payload"]["Count"] = 6
    data[0].extend(
        [
            {"event_id": 1001, "timestamp": _stamp(142), "event": "MarketBuy", "payload": {**buy["payload"]}},
            {"event_id": 1002, "timestamp": _stamp(143), "event": "Cargo", "payload": {"Vessel": "Ship", "Count": 12}},
        ]
    )
    assert _derive(data)["lots"][0]["source_market_id"] is None


def test_partial_sale_does_not_invent_unique_purchase_attribution():
    data = _route(gains=(80,))
    for row in data[0]:
        if row["event"] == "MarketBuy" or (row["event"] == "Cargo" and row["payload"].get("Count") == 12):
            row["payload"]["Count"] = 24
    assert _derive(data)["lots"][0]["source_market_id"] is None


def test_transfer_still_breaks_provenance_after_a_valid_notification():
    data = _route()
    data[0].append({"event_id": 1001, "timestamp": _stamp(745), "event": "CargoTransfer", "payload": {}})
    result = _derive(data)
    assert result["lots"][1]["source_market_id"] is None
    assert result["cycles"][0]["complete"] is False
    assert "cycle_interrupted" in result["cycles"][0]["limitations"]


def test_changing_numerical_rank_keeps_received_cycles_without_changing_amounts():
    result = _derive(_route(ranks=True), rank=99)
    assert [lot["context"]["rank"] for lot in result["lots"]] == [4, 5, 6]
    assert len(result["groups"]) == 1
    assert result["proposal"]["merits_per_hour"] == 672
    assert "payment_context_changed" not in result["proposal"]["reasons"]
    assert result["groups"][0]["recorded_merits"] == 360


@pytest.mark.parametrize(
    "field,value", [("effect", "undermining"), ("state", "Exploited"), ("target_power", "Zachary Hudson")]
)
def test_actual_payment_context_difference_does_not_reuse_current_estimate(field, value):
    result = _derive(_route(ranks=True), **{field: value})
    assert result["proposal"]["merits_per_hour"] is None
    assert result["groups"][0]["observed_merits_per_hour"] == 672


def test_after_and_before_rarity_proofs_qualify_the_same_documented_cycles():
    data = _route()
    data[2][data[1][0]["event_id"]]["relation"] = "after"
    data[0].append(
        {"event_id": 1001, "timestamp": _stamp(300), "event": "MissionCompleted", "payload": {"Reward": 900}}
    )
    result = _derive(data)
    assert len(result["groups"]) == 1
    assert result["proposal"]["merits_per_hour"] == 672
    assert "rarity_observed_after" in result["groups"][0]["limitations"]
    assert "concurrent_payment_sources" in result["groups"][0]["limitations"]


def test_conflicting_rarity_remains_separate_and_visible():
    data = _route()
    data[2][data[1][-1]["event_id"]].update(value=None, status="conflict", relation="unavailable")
    result = _derive(data)
    conflicting = next(group for group in result["groups"] if group["rarity_status"]["status"] == "conflict")
    assert "rarity_conflict" in conflicting["limitations"]
    assert "rarity_unknown" in conflicting["limitations"]
    assert len(result["groups"]) == 2
    assert result["proposal"]["group_id"] != conflicting["group_id"]


def test_unpaid_first_anchor_does_not_erase_paid_completed_cycles():
    result = _derive(_route(gains=(None, 120, 160)))
    assert result["lots"][0]["merits"] is None
    assert result["proposal"]["merits_per_hour"] == 672
    group = next(group for group in result["groups"] if group["group_id"] == result["proposal"]["group_id"])
    assert group["cycle_count"] == 2
    assert group["complete_cycle_merits"] == 280


@pytest.mark.parametrize("blocked", [False, True])
def test_latest_incomplete_variant_does_not_hide_incompatible_historical_reference(blocked):
    data = _route()
    extra = copy.deepcopy(data[1][-1])
    extra.update(event_id=1001, sold_at=_stamp(2400), merits=None, merits_event_id=None)
    data[1].append(extra)
    result = _derive(data, state="Exploited", market_open=not blocked)
    assert result["proposal"]["merits_per_hour"] is None
    selected = next(group for group in result["groups"] if group["group_id"] == result["proposal"]["group_id"])
    assert selected["observed_merits_per_hour"] == 672
    assert result["groups"][0]["observed_merits_per_hour"] is None
    if blocked:
        assert result["proposal"]["status"] == "blocked"


def test_zero_payment_is_an_observed_zero_cadence():
    result = _derive(_route(gains=(0, 0, 0)))
    assert result["proposal"]["merits_per_hour"] == 0
    assert result["groups"][0]["complete_cycle_merits"] == 0


def _cargo_event(data, seconds, kind, **payload):
    data[0].append(
        {
            "event_id": max(row["event_id"] for row in data[0]) + 1,
            "timestamp": _stamp(seconds),
            "event": kind,
            "payload": payload,
        }
    )


def test_named_power_goods_share_the_hold_without_erasing_the_purchase_or_earning_sale_merits():
    data = _route(gains=(80,))
    _cargo_event(data, 150, "PowerplayCollect", Type="power_supplies", Count=6)
    _cargo_event(data, 152, "Cargo", Vessel="Ship", Count=18)
    _cargo_event(data, 155, "PowerplayDeliver", Type="power_supplies", Count=4)
    _cargo_event(data, 156, "Cargo", Vessel="Ship", Count=14)
    _cargo_event(data, 299, "PowerplayDeliver", Type="power_supplies", Count=2)
    result = _derive(data)
    lot = result["lots"][0]
    assert lot["source_market_id"] == 31 and lot["source_station"] == "Synthetic Origin"
    assert lot["purchase_event_id"] == next(row["event_id"] for row in data[0] if row["event"] == "MarketBuy")
    assert "concurrent_payment_sources" in lot["limitations"]
    assert result["proposal"]["merits_per_hour"] is None


@pytest.mark.parametrize(
    ("seconds", "kind", "key", "count"),
    [
        (150, "PowerplayCollect", "rare_beta", 1),
        (150, "PowerplayDeliver", "rare_beta", 3),
        (300, "PowerplayCollect", "rare_beta", 1),
        (150, "PowerplayCollect", "", 1),
        (150, "PowerplayCollect", "power_supplies", True),
        (150, "PowerplayDeliver", "power_supplies", 1),
    ],
)
def test_mixed_or_unaccounted_stock_cannot_be_allocated_to_a_purchase(seconds, kind, key, count):
    data = _route(gains=(80,))
    _cargo_event(data, seconds, kind, Type=key, Count=count)
    assert _derive(data)["lots"][0]["purchase_event_id"] is None


@pytest.mark.parametrize("mixed_ends", [(900,), (900, 1800)])
def test_competing_delivery_keeps_the_recorded_payments_and_uses_only_uncontested_cycles(mixed_ends):
    data = _route()
    for end in mixed_ends:
        _cargo_event(data, end - 150, "PowerplayCollect", Type="power_supplies", Count=2)
        _cargo_event(data, end - 1, "PowerplayDeliver", Type="power_supplies", Count=2)
    result = _derive(data)
    group = result["groups"][0]
    assert group["recorded_merits"] == 360
    assert group["observed_merits_per_lot"] is None
    assert group["cycle_count"] == 2 - len(mixed_ends)
    assert result["proposal"]["merits_per_hour"] == (640 if len(mixed_ends) == 1 else None)
    assert [cycle["seconds"] for cycle in result["cycles"]] == [600, 900]


def test_power_cargo_cannot_validate_or_restore_a_load_above_the_known_ship_capacity():
    data = _route(gains=(80,))
    _cargo_event(data, 150, "PowerplayCollect", Type="power_supplies", Count=22)
    _cargo_event(data, 151, "Cargo", Vessel="Ship", Count=34)
    _cargo_event(data, 152, "PowerplayDeliver", Type="power_supplies", Count=22)
    assert _derive(data)["lots"][0]["source_market_id"] is None


@pytest.mark.parametrize("total", [12, 14])
@pytest.mark.parametrize("cargo_first", [False, True])
def test_native_total_orders_a_simultaneous_notification_and_typed_power_movement(total, cargo_first):
    data = _route(gains=(80,))
    events = [
        ("PowerplayCollect", {"Type": "power_supplies", "Count": 2}),
        ("Cargo", {"Vessel": "Ship", "Count": total}),
    ]
    for kind, payload in reversed(events) if cargo_first else events:
        _cargo_event(data, 150, kind, **payload)
    _cargo_event(data, 151, "Cargo", Vessel="Ship", Count=14)
    assert _derive(data)["lots"][0]["source_market_id"] == 31


@pytest.mark.parametrize("delivery_first", [False, True])
def test_impossible_delivery_tied_to_sale_cannot_validate_the_next_cycle(delivery_first):
    data = _route()
    sale = next(row for row in data[0] if row["event"] == "MarketSell" and row["timestamp"] == _stamp(900))
    _cargo_event(data, 900, "PowerplayDeliver", Type="missing_supplies", Count=1)
    delivery = data[0][-1]
    if delivery_first:
        source = next(item for item in data[1] if item["event_id"] == sale["event_id"])
        first, second = sale["event_id"], delivery["event_id"]
        sale["event_id"], delivery["event_id"] = second, first
        source["event_id"] = second
        data[2][second] = data[2].pop(first)
    result = _derive(data)
    assert result["lots"][1]["source_market_id"] is None
    assert result["proposal"]["merits_per_hour"] is None
