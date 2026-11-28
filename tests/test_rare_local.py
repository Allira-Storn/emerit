# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Synthetic local lots and bounded sale-to-sale cycles; no live game data."""

from __future__ import annotations

import copy
import hashlib
import json
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from emerit import rare_local, trials
from emerit.config import Settings
from emerit.rules import load_rules

POWER = "Arissa Lavigny-Duval"
NOW = datetime(2026, 10, 10, 14, tzinfo=UTC)
BASE = datetime(2026, 10, 8, 12, tzinfo=UTC)
ADDRESS = 202


def stamp(value):
    return value.isoformat().replace("+00:00", "Z")


def route(*, gains=(100, 150, 250), base=BASE, carrier=False):
    events, sales, rarity = [], [], {}

    def event(seconds, name, **data):
        row = {
            "event_id": len(events) + 1,
            "timestamp": stamp(base + timedelta(seconds=seconds)),
            "event": name,
            "payload": data,
        }
        events.append(row)
        return row["event_id"]

    event(0, "LoadGame", ShipID=17, Ship="synthetic_ship")
    event(
        1,
        "Loadout",
        ShipID=17,
        Ship="synthetic_ship",
        CargoCapacity=40,
        MaxJumpRange=25.0,
        Modules=[{"Slot": "FrameShiftDrive", "Item": "int_hyperdrive_size5_class5"}],
    )
    event(2, "Powerplay", Power=POWER, Rank=5)
    event(3, "Cargo", Count=0, Inventory=[])
    for index, (seconds, gain) in enumerate(zip((300, 900, 1800), gains, strict=False)):
        event(seconds - 180, "FSDJump", SystemAddress=101)
        event(seconds - 170, "Docked", MarketID=11, StationType="FleetCarrier" if carrier else "Coriolis")
        event(seconds - 160, "MarketBuy", MarketID=11, Type="rare_alpha", Count=20, StolenGoods=False)
        event(seconds - 60, "FSDJump", SystemAddress=ADDRESS)
        event(seconds - 50, "Docked", MarketID=22, StationType="Coriolis")
        sale_id = event(seconds, "MarketSell", MarketID=22, Type="rare_alpha", Count=20)
        payment_id = event(seconds + 1, "PowerplayMerits", MeritsGained=gain)
        event(seconds + 2, "Cargo", Count=0, Inventory=[])
        sales.append(
            {
                "event_id": sale_id,
                "sold_at": events[-3]["timestamp"],
                "market_id": 22,
                "system_address": ADDRESS,
                "star_system": "Synthetic Destination",
                "commodity": "rare_alpha",
                "tons": 20,
                "total_sale": 20000,
                "avg_price_paid": 100,
                "merits": gain,
                "merits_event_id": payment_id,
                "pp_activity": "reinforcement",
                "controlling_power": POWER,
                "powerplay_state": "Fortified",
            }
        )
        rarity[sale_id] = {
            "value": True,
            "status": "explicit",
            "relation": "at_or_before",
            "observed_at": stamp(base),
            "snapshot_ids": [index + 1],
        }
    return events, sales, rarity


def derive(data, **kwargs):
    return rare_local.derive(*data, now=NOW, power=POWER, system_address=ADDRESS, rules=load_rules(), **kwargs)


def conditions(**kwargs):
    return {
        "effect": "reinforcement",
        "target_power": POWER,
        "state": "Fortified",
        "market_open": True,
        "pad_fits": True,
        "legality": True,
        **kwargs,
    }


def test_cycles_use_sum_of_gains_over_sum_of_durations():
    result = derive(route(), current=conditions())
    group = result["groups"][0]
    assert group["lot_count"] == 3 and group["cycle_count"] == 2
    assert group["recorded_merits"] == 500
    assert group["complete_cycle_merits"] == 400
    assert group["complete_seconds"] == 1500
    assert group["observed_merits_per_hour"] == 960
    assert group["observed_merits_per_lot"] == pytest.approx(500 / 3)
    assert group["observed_hour_range"] == [900, 1000]
    proposal = result["proposal"]
    assert proposal["status"] == "conditional"
    assert proposal["quantity"] == 20 and proposal["duration_s"] == 750
    assert proposal["merits"] == 200 and proposal["merits_per_hour"] == 960
    assert result["coverage"]["complete"] is True


def test_first_lot_has_useful_observation_without_invented_duration():
    result = derive(route(gains=(100,)))
    group = result["groups"][0]
    assert group["observed_merits_per_lot"] == 100
    assert group["observed_merits_per_ton"] == 5
    assert group["observed_merits_per_hour"] is None
    assert group["cycle_count"] == 0
    assert result["proposal"]["merits_per_hour"] is None


@pytest.mark.parametrize("gain, expected", [(None, None), (True, None), (-1, None), (0, 0)])
def test_missing_invalid_and_zero_payment_are_distinct(gain, expected):
    result = derive(route(gains=(gain,)))
    assert result["lots"][0]["merits"] == expected
    assert result["groups"][0]["observed_merits_per_lot"] == expected


def test_missing_payment_identity_does_not_become_a_known_amount():
    data = route()
    data[1][0]["merits_event_id"] = None
    result = derive(data)
    assert result["lots"][0]["merits"] is None
    assert "payment_unmeasured" in result["lots"][0]["limitations"]


def test_rarity_is_native_not_a_margin_or_reward_classifier():
    events, sales, rarity = route(gains=(100,))
    rare = derive((events, sales, rarity))["groups"][0]
    assert rare["rarity_status"]["value"] is True
    assert derive((events, sales, {sales[0]["event_id"]: {"value": False}}))["lots"] == []
    unknown = derive((events, sales, {}))["groups"][0]
    assert unknown["observed_merits_per_lot"] == 100
    assert "rarity_unknown" in unknown["limitations"]


def test_after_sale_rarity_and_concurrent_mission_keep_qualified_reference():
    events, sales, rarity = route()
    for proof in rarity.values():
        proof["relation"] = "after"
    events.append(
        {"event_id": 999, "event": "MissionCompleted", "timestamp": sales[0]["sold_at"], "payload": {"Reward": 4800}}
    )
    result = derive((events, sales, rarity), current=conditions())
    assert sum(lot["merits"] for lot in result["lots"]) == 500
    assert "rarity_observed_after" in result["groups"][0]["limitations"]
    assert "concurrent_payment_sources" in result["lots"][0]["limitations"]
    assert all(lot["merits"] != 4800 for lot in result["lots"])


def test_shared_payment_is_not_counted_twice_in_a_known_total():
    events, sales, rarity = route()
    sales[1]["merits_event_id"] = sales[0]["merits_event_id"]
    result = derive((events, sales, rarity))
    assert all("shared_payment_identity" in result["lots"][index]["limitations"] for index in (0, 1))
    assert all(
        group["observed_merits_per_lot"] is None
        for group in result["groups"]
        if group["payment_status"] == "incomplete"
    )


@pytest.mark.parametrize("interruption", ["LoadGame", "Shutdown", "CargoTransfer", "Synthesis"])
def test_interrupted_cycle_is_not_an_hourly_measure(interruption):
    events, sales, rarity = route(gains=(100, 150))
    events.append(
        {
            "event_id": 998,
            "event": interruption,
            "timestamp": stamp(BASE + timedelta(seconds=400)),
            "payload": {"ShipID": 17},
        }
    )
    result = derive((events, sales, rarity))
    assert result["cycles"][0]["complete"] is False
    assert all(group["observed_merits_per_hour"] is None for group in result["groups"])


def test_unknown_hold_and_multiple_purchases_do_not_prove_origin():
    events, sales, rarity = route(gains=(100,))
    events[3]["payload"] = {}
    result = derive((events, sales, rarity))
    assert result["lots"][0]["source_market_id"] is None
    assert "origin_unknown" in result["lots"][0]["limitations"]


def test_carrier_lots_preserve_history_but_block_repeat_proposal():
    result = derive(route(carrier=True), current=conditions())
    assert result["groups"][0]["observed_merits_per_hour"] == 960
    assert result["proposal"]["status"] == "blocked"
    assert "from_carrier" in result["proposal"]["reasons"]


def test_current_capacity_is_not_scaled_and_old_profile_is_not_reused():
    events, sales, rarity = route()
    events.append(
        {
            "event_id": 996,
            "event": "ShipyardSwap",
            "timestamp": stamp(BASE + timedelta(seconds=2000)),
            "payload": {"ShipID": 18},
        }
    )
    result = derive((events, sales, rarity), current=conditions(cargo_capacity=200, ship_id=17))
    assert result["current"]["ship_id"] == 18
    assert result["current"]["travel_signature"] is None if "travel_signature" in result["current"] else True
    assert result["proposal"]["merits_per_hour"] is None
    assert result["groups"][0]["observed_merits_per_hour"] == 960


def test_live_unknown_hold_does_not_erase_native_inventory():
    events, sales, rarity = route()
    events.append(
        {
            "event_id": 996,
            "event": "Cargo",
            "timestamp": stamp(BASE + timedelta(seconds=2000)),
            "payload": {"Count": 3, "Inventory": [{"Name": "other", "Count": 3}]},
        }
    )
    result = derive(
        (events, sales, rarity), current=conditions(hold={}, hold_known=False, ship="synthetic_ship", address=999)
    )
    assert result["current"]["hold"] == {"other": 3}
    assert result["current"]["system_address"] == ADDRESS


def test_native_shipyard_new_invalidates_the_old_loadout():
    events, sales, rarity = route()
    events.append(
        {
            "event_id": 1001,
            "timestamp": stamp(NOW),
            "event": "ShipyardNew",
            "payload": {"ShipID": 18, "Ship": "synthetic_ship"},
        }
    )
    result = derive((events, sales, rarity), current=conditions())
    assert result["current"]["ship_id"] == 18
    assert result["current"].get("travel_signature") is None
    assert result["proposal"]["merits_per_hour"] is None
    assert result["groups"][0]["observed_merits_per_hour"] == 960


def test_source_names_are_native_and_not_part_of_numeric_identity():
    events, sales, rarity = route()
    for row in events:
        if row["event"] == "Docked":
            row["payload"]["StationName"] = (
                "Synthetic Origin" if row["payload"]["MarketID"] == 11 else "Synthetic Destination"
            )
    result = derive((events, sales, rarity))
    assert result["groups"][0]["source_station"] == "Synthetic Origin"
    assert result["groups"][0]["sale_station"] == "Synthetic Destination"
    assert result["groups"][0]["observed_merits_per_hour"] == 960


def test_discrepant_cargo_snapshot_invalidates_unique_purchase_origin():
    events, sales, rarity = route()
    buy = next(row for row in events if row["event"] == "MarketBuy")
    events.append(
        {
            "event_id": 1002,
            "timestamp": stamp(BASE + timedelta(seconds=145)),
            "event": "Cargo",
            "payload": {"Count": 40, "Inventory": [{"Name": "rare_alpha", "Count": 40}]},
        }
    )
    assert buy["timestamp"] < events[-1]["timestamp"] < sales[0]["sold_at"]
    result = derive((events, sales, rarity), current=conditions())
    first = next(lot for lot in result["lots"] if lot["sale_event_id"] == sales[0]["event_id"])
    assert first["source_market_id"] is None
    assert "origin_unknown" in first["limitations"]


def test_shared_payment_subtotal_counts_each_identity_once():
    events, sales, rarity = route(gains=(100, 100))
    sales[1]["merits_event_id"] = sales[0]["merits_event_id"]
    result = derive((events, sales, rarity), current=conditions())
    assert result["groups"][0]["recorded_merits"] == 100
    assert result["groups"][0]["known_payment_count"] == 1
    assert result["groups"][0]["observed_merits_per_hour"] is None


def test_dense_pre_window_context_is_qualified_without_an_old_profile(conn):
    persist(conn, route())
    conn.execute("BEGIN IMMEDIATE")
    for index in range(130):
        at = stamp(NOW - timedelta(days=40, seconds=index))
        conn.execute(
            "INSERT INTO journal_events(file_id,line_no,byte_offset,timestamp,event,payload,ingested_at)"
            " VALUES(1,?,0,?,'Loadout',?,?)",
            (2000 + index, at, json.dumps({"ShipID": 17, "Ship": "synthetic_ship", "CargoCapacity": 1}), at),
        )
    conn.commit()
    result = rare_local.load(conn, load_rules(), now=NOW, power=POWER, system_address=ADDRESS)
    assert "context_seed_limit" in result["coverage"]["reasons"]
    assert result["groups"][0]["observed_merits_per_hour"] == 960
    assert result["proposal"]["merits_per_hour"] is None


def test_conflicting_amounts_for_same_payment_remain_incomplete():
    events, sales, rarity = route(gains=(100, 150))
    sales[1]["merits_event_id"] = sales[0]["merits_event_id"]
    result = derive((events, sales, rarity), current=conditions())
    group = result["groups"][0]
    assert group["known_payment_count"] == 0
    assert "payment_identity_conflict" in group["limitations"]
    assert group["observed_merits_per_hour"] is None


def test_small_confirmed_ship_keeps_lot_reference_without_scaling():
    events, sales, rarity = route()
    events[1]["payload"]["CargoCapacity"] = 10
    result = derive((events, sales, rarity), current=conditions())
    assert result["proposal"]["status"] == "blocked"
    assert "lot_exceeds_capacity" in result["proposal"]["reasons"]
    assert result["proposal"]["quantity"] == 20
    assert result["groups"][0]["observed_merits_per_lot"] == pytest.approx(500 / 3)


def test_purchase_in_destination_is_an_explicit_incompatibility():
    events, sales, rarity = route()
    for row in events:
        if row["event"] == "FSDJump":
            row["payload"]["SystemAddress"] = ADDRESS
    result = derive((events, sales, rarity), current=conditions())
    assert result["proposal"]["status"] == "blocked"
    assert "origin_same_system" in result["proposal"]["reasons"]
    assert result["groups"][0]["observed_merits_per_hour"] == 960


def test_known_power_change_does_not_reuse_old_payment_context():
    result = rare_local.derive(
        *route(), now=NOW, power="Zachary Hudson", system_address=ADDRESS, rules=load_rules(), current=conditions()
    )
    assert "payment_context_changed" in result["proposal"]["reasons"]
    assert result["proposal"]["merits_per_hour"] is None


def test_donation_before_sale_is_qualified_by_existing_rule_window():
    events, sales, rarity = route(gains=(100,))
    events.append(
        {
            "event_id": 999,
            "event": "MissionCompleted",
            "timestamp": stamp(BASE + timedelta(seconds=298)),
            "payload": {"Donated": 1000000},
        }
    )
    result = derive((events, sales, rarity))
    assert "concurrent_payment_sources" in result["lots"][0]["limitations"]
    assert result["lots"][0]["merits"] == 100


def test_duplicates_and_future_events_do_not_confirm_a_current_profile():
    events, sales, rarity = route()
    events.append(
        {
            "event_id": 990,
            "event": "Loadout",
            "timestamp": "2026-10-10T14:00:00.000001Z",
            "payload": {"ShipID": 17, "CargoCapacity": 999},
        }
    )
    events.append(copy.deepcopy(events[0]))
    result = derive((events, sales, rarity))
    assert result["current"]["cargo_capacity"] == 40
    assert "duplicate_event_identity" in result["coverage"]["reasons"]


def test_duplicate_json_members_leave_payment_unknown():
    events, sales, rarity = route(gains=(100,))
    payment = next(row for row in events if row["event"] == "PowerplayMerits")
    payment["payload"] = '{"MeritsGained": 100, "MeritsGained": 0}'
    result = derive((events, sales, rarity))
    assert result["lots"][0]["merits"] is None
    assert "invalid_payload" in result["coverage"]["reasons"]


def test_latest_incomplete_variant_does_not_hide_compatible_reference():
    events, sales, rarity = route()
    extra = copy.deepcopy(sales[-1])
    extra.update(event_id=999, sold_at=stamp(BASE + timedelta(seconds=2400)), merits=None, merits_event_id=None)
    result = derive((events, [*sales, extra], rarity), current=conditions())
    assert result["groups"][0]["payment_status"] == "incomplete"
    assert result["proposal"]["status"] == "conditional"
    assert result["proposal"]["group_id"] != result["groups"][0]["group_id"]


@pytest.mark.parametrize("field", ["market_open", "pad_fits", "legality"])
def test_current_known_incompatibility_blocks_but_history_remains(field):
    result = derive(route(), current=conditions(**{field: False}))
    assert result["eligibility"]["status"] == "blocked"
    assert result["proposal"]["merits_per_hour"] is None
    assert result["groups"][0]["observed_merits_per_hour"] == 960


def test_absent_conditions_allow_only_explicit_conditional_reference():
    result = derive(route())
    assert result["proposal"]["status"] == "incomplete"
    assert result["proposal"]["merits_per_hour"] is None
    assert result["groups"][0]["observed_merits_per_hour"] == 960
    assert "market_open_unknown" in result["proposal"]["reasons"]
    assert "rare_activity_eligibility_unknown" in result["proposal"]["reasons"]
    assert "same_effect" in result["proposal"]["assumptions"]


@pytest.mark.parametrize(
    "budget",
    [
        rare_local.ReadBudget(max_events=8),
        rare_local.ReadBudget(max_sales=2),
        rare_local.ReadBudget(max_cycles=1),
        rare_local.ReadBudget(max_provenance_links=3),
        rare_local.ReadBudget(max_payload_bytes=20),
        rare_local.ReadBudget(max_total_payload_bytes=200),
    ],
)
def test_every_budget_is_visible_and_suppresses_current_projection(budget):
    result = derive(route(), current=conditions(), budget=budget)
    assert result["coverage"]["complete"] is False
    assert result["coverage"]["reasons"]
    assert result["proposal"]["merits_per_hour"] is None
    json.dumps(result, allow_nan=False)


def test_numeric_extremes_are_finite_json_and_never_a_tariff():
    events, sales, rarity = route(gains=(10**308, 10**308, 10**308))
    result = derive((events, sales, rarity), current=conditions())
    json.dumps(result, allow_nan=False)
    assert result["groups"][0]["observed_merits_per_hour"] is None
    assert "numeric_result_unrepresentable" in result["groups"][0]["limitations"]


def test_nonfinite_payload_and_invalid_symbols_are_qualified():
    events, sales, rarity = route()
    events[1]["payload"]["Modules"][0]["Engineering"] = {"bad": float("inf")}
    events[6]["payload"]["Type"] = None
    result = derive((events, sales, rarity))
    assert "invalid_payload" in result["coverage"]["reasons"]
    json.dumps(result, allow_nan=False)


def persist(conn, data):
    events, sales, _ = data
    native_sales = {sale["event_id"]: sale for sale in sales}
    total_merits = 0
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "INSERT INTO journal_files(file_id,file_name,first_seen_at) VALUES(1,'synthetic.log',?)", (stamp(BASE),)
    )
    for row in events:
        payload = copy.deepcopy(row["payload"])
        at = row["timestamp"]
        address, star_system = None, None
        if row["event"] == "MarketSell":
            sale = native_sales[row["event_id"]]
            at = sale["sold_at"]
            payload.update(
                SellPrice=sale["total_sale"] // sale["tons"],
                TotalSale=sale["total_sale"],
                AvgPricePaid=sale["avg_price_paid"],
            )
        if row["event"] == "FSDJump":
            address = payload["SystemAddress"]
            star_system = "Synthetic Destination" if address == ADDRESS else "Synthetic Origin"
            payload.update(
                StarSystem=star_system,
                ControllingPower=POWER if address == ADDRESS else "Li Yong-Rui",
                PowerplayState="Fortified",
                Powers=[POWER] if address == ADDRESS else ["Li Yong-Rui"],
            )
        if row["event"] == "Docked":
            payload.setdefault(
                "StationName", "Synthetic Destination" if payload["MarketID"] == 22 else "Synthetic Origin"
            )
        if row["event"] == "PowerplayMerits":
            total_merits += payload["MeritsGained"]
            payload.update(Power=POWER, TotalMerits=total_merits)
        payload.update(timestamp=at, event=row["event"])
        conn.execute(
            "INSERT INTO journal_events(event_id,file_id,line_no,byte_offset,timestamp,event,system_address,star_system,payload,ingested_at) VALUES(?,1,?,0,?,?,?,?,?,?)",
            (row["event_id"], row["event_id"], at, row["event"], address, star_system, json.dumps(payload), stamp(NOW)),
        )
    conn.execute(
        "INSERT INTO systems(system_address,name,first_seen_at,last_seen_at,controlling_power,powerplay_state) VALUES(?,?,?, ?,?,'Fortified')",
        (ADDRESS, "Synthetic Destination", stamp(BASE), stamp(NOW), POWER),
    )
    raw = json.dumps(
        {"timestamp": stamp(BASE), "MarketID": 22, "Items": [{"Name": "rare_alpha", "Rare": True}]}
    ).encode()
    conn.execute(
        "INSERT INTO market_snapshots(market_id,captured_at,sha256,item_count,payload_zlib,trigger,ingested_at) VALUES(22,?,?,1,?,'synthetic',?)",
        (stamp(BASE), hashlib.sha256(raw).hexdigest(), zlib.compress(raw), stamp(NOW)),
    )
    conn.commit()
    synthetic_settings = Settings(
        journal_dir=Path("synthetic_unused_journals"),
        data_dir=Path("synthetic_unused_data"),
        power=POWER,
        eddn_enabled=False,
    )
    trials.rebuild(conn, synthetic_settings, load_rules())


def test_load_is_read_only_and_keeps_derived_pair_owner(conn):
    persist(conn, route())
    before = conn.total_changes
    result = rare_local.load(conn, load_rules(), now=NOW, power=POWER, system_address=ADDRESS, current=conditions())
    assert conn.total_changes == before
    assert conn.in_transaction is False
    assert result["groups"][0]["observed_merits_per_hour"] == 960
    assert result["groups"][0]["rarity_status"]["value"] is True
    assert result["coverage"]["rarity_usage"]["blob_opens"] == 1
    assert result["eligibility"]["status"] == "applicable"


def test_load_seed_orders_real_instants_and_does_not_spend_event_quota(conn):
    data = route(base=datetime(2026, 10, 9, 15, tzinfo=UTC))
    for row in data[0]:
        if row["event"] in {"LoadGame", "Loadout", "Powerplay", "Cargo"} and row["event_id"] <= 4:
            row["timestamp"] = "2026-10-08T11:43:20Z"
    data[0].append(
        {
            "event_id": 1000,
            "event": "Loadout",
            "timestamp": "2026-10-08T11:43:20.250000Z",
            "payload": {
                "ShipID": 17,
                "Ship": "synthetic_ship",
                "CargoCapacity": 90,
                "Modules": [{"Slot": "FrameShiftDrive", "Item": "int_hyperdrive_size5_class5"}],
            },
        }
    )
    persist(conn, data)
    result = rare_local.load(
        conn,
        load_rules(),
        now=NOW,
        power=POWER,
        system_address=ADDRESS,
        budget=rare_local.ReadBudget(history_days=1, max_events=24),
    )
    assert result["current"]["cargo_capacity"] == 90
    assert "event_limit" not in result["coverage"]["reasons"]
    assert result["coverage"]["event_count"] == 28


def test_bounded_rare_history_charges_payloads_in_utc_order_at_a_tie(conn):
    file_id = 1
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "INSERT INTO journal_files(file_id,file_name,first_seen_at) VALUES(?,'test.log',?)", (file_id, stamp(BASE))
    )
    events = [
        (1, "2026-10-10T15:59:59+02:00"),
        (2, "2026-10-10T15:00:00+01:00"),
        (3, "2026-10-10T13:00:00-01:00"),
        (4, "2026-10-10T14:00:00.000001Z"),
    ]
    payload = '{"MeritsGained":5}'
    conn.executemany(
        "INSERT INTO journal_events(event_id,file_id,line_no,byte_offset,timestamp,event,payload,ingested_at)"
        " VALUES(?,?,?,0,?,'PowerplayMerits',?,?)",
        ((eid, file_id, eid, at, payload, stamp(NOW)) for eid, at in events),
    )
    conn.commit()
    budget = rare_local.ReadBudget(max_events=2, max_total_payload_bytes=len(payload))
    rows, used, coverage, *_ = rare_local._capture_common(conn, now=NOW, budget=budget, include_baskets=True)
    assert [(row["event_id"], row["payload"]) for row in rows] == [(3, payload), (2, "{}")]
    assert used == len(payload)
    assert set(coverage["reasons"]) == {"event_limit", "payload_budget_exceeded"}


def test_load_exact_fractional_boundary_and_foreign_sales(conn):
    data = route(gains=(100,))
    data[1][0]["sold_at"] = "2026-10-10T14:00:00.000001Z"
    persist(conn, data)
    result = rare_local.load(conn, load_rules(), now=NOW, power=POWER, system_address=ADDRESS)
    assert result["lots"] == []
    assert rare_local.load(conn, load_rules(), now=NOW, power=POWER, system_address=999)["groups"] == []


def test_load_native_market_name_lookup_is_bounded_and_read_only(conn):
    data = route()
    for row in data[0]:
        if row["event"] == "Docked":
            row["payload"]["StationName"] = None
    persist(conn, data)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "INSERT INTO markets(market_id,station_name,first_seen_at,last_seen_at,last_source) VALUES(11,'Synthetic Origin',?,?,'synthetic')",
        (stamp(BASE), stamp(NOW)),
    )
    conn.execute(
        "INSERT INTO stations(market_id,station_name,first_seen_at,last_seen_at,last_source) VALUES(22,'Synthetic Destination',?,?,'synthetic')",
        (stamp(BASE), stamp(NOW)),
    )
    conn.commit()
    before = conn.total_changes
    result = rare_local.load(conn, load_rules(), now=NOW, power=POWER, system_address=ADDRESS)
    assert result["groups"][0]["source_station"] == "Synthetic Origin"
    assert result["groups"][0]["sale_station"] == "Synthetic Destination"
    assert conn.total_changes == before


def test_load_preserves_outer_snapshot_and_rarity_provenance(conn):
    persist(conn, route())
    before = conn.total_changes
    conn.execute("SAVEPOINT synthetic_outer_snapshot")
    result = rare_local.load(conn, load_rules(), now=NOW, power=POWER, system_address=ADDRESS)
    assert conn.in_transaction is True
    assert conn.total_changes == before
    assert len(result["groups"][0]["rarity_status"]["sha256s"]) == 1
    assert result["groups"][0]["rarity_status"]["observations"][0]["value"] is True
    conn.execute("RELEASE SAVEPOINT synthetic_outer_snapshot")
    assert conn.in_transaction is False


def test_seed_payload_budget_is_visible_even_when_outside_history(conn):
    data = route(base=datetime(2026, 10, 9, 15, tzinfo=UTC))
    data[0][1]["timestamp"] = "2026-10-08T11:43:20.250000Z"
    data[0][1]["payload"]["unused"] = "x" * 1500
    persist(conn, data)
    result = rare_local.load(
        conn,
        load_rules(),
        now=NOW,
        power=POWER,
        system_address=ADDRESS,
        budget=rare_local.ReadBudget(history_days=1, max_payload_bytes=1000),
    )
    assert "payload_budget_exceeded" in result["coverage"]["reasons"]
    assert result["proposal"]["merits_per_hour"] is None
