# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Coherent synthetic SQLite reads, seed diagnostics and caller opt-in."""

from __future__ import annotations

import hashlib
import json
import zlib
from datetime import UTC, datetime, timedelta

import pytest

from emerit import rare_local, trials
from emerit.app import local_activities
from emerit.rules import load_rules

NOW = datetime(2026, 10, 15, 18, tzinfo=UTC)
BASE = NOW - timedelta(hours=2)
POWER = "Arissa Lavigny-Duval"
ADDRESS = 202


def stamp(value):
    return value.isoformat().replace("+00:00", "Z")


def persist_received(conn, settings, *, partial=False, seed_mode=None, replacement=None, second_origin=False):
    """Derive sales through their real owner from newly inserted native rows."""
    events, address, total = [], None, 0
    initial = NOW - timedelta(days=1, hours=1) if seed_mode else BASE

    def event(at, kind, **payload):
        nonlocal address, total
        address = payload.get("SystemAddress", address)
        if kind == "PowerplayMerits":
            total += payload["MeritsGained"]
            payload.update(Power=POWER, TotalMerits=total)
        row = {
            "event_id": len(events) + 1,
            "timestamp": stamp(at),
            "event": kind,
            "system_address": address,
            "payload": {**payload, "timestamp": stamp(at), "event": kind},
        }
        events.append(row)
        return row

    event(initial, "LoadGame", ShipID=17, Ship="synthetic_ship")
    event(
        initial + timedelta(seconds=1),
        "Loadout",
        ShipID=17,
        Ship="synthetic_ship",
        CargoCapacity=100,
        MaxJumpRange=25.0,
        Modules=[{"Slot": "FrameShiftDrive", "Item": "int_hyperdrive_size5_class5"}],
    )
    event(initial + timedelta(seconds=2), "Powerplay", Power=POWER, Rank=5)
    event(initial + timedelta(seconds=3), "Cargo", Count=0, Inventory=[])
    if seed_mode == "tie":
        event(initial + timedelta(seconds=3), "Cargo", Count=0, Inventory=[])
    elif seed_mode == "saturated":
        for index in range(128):
            event(initial + timedelta(seconds=4 + index), "Cargo", Count=0, Inventory=[])
    event(
        BASE + timedelta(seconds=100),
        "FSDJump",
        SystemAddress=101,
        StarSystem="Native A",
        Powers=["Li Yong-Rui"],
        ControllingPower="Li Yong-Rui",
        PowerplayState="Fortified",
    )
    event(
        BASE + timedelta(seconds=101),
        "Docked",
        MarketID=11,
        StationName="Native origin",
        StarSystem="Native A",
        StationType="Coriolis",
    )
    if replacement == "before":
        event(BASE + timedelta(seconds=105), "Cargo", Count=0, Inventory=[])
    event(
        BASE + timedelta(seconds=110),
        "MarketBuy",
        Type="rare_alpha",
        Count=10,
        MarketID=11,
        BuyPrice=100,
        TotalCost=1000,
        StolenGoods=False,
    )
    if second_origin:
        event(BASE + timedelta(seconds=111), "Undocked")
        event(BASE + timedelta(seconds=112), "FSDJump", SystemAddress=303, StarSystem="Native A2")
        event(
            BASE + timedelta(seconds=113),
            "Docked",
            MarketID=33,
            StationName="Native second purchase port with a long observed name",
            StarSystem="Native A2",
            StationType="Coriolis",
        )
    event(
        BASE + timedelta(seconds=120),
        "MarketBuy",
        Type="rare_beta",
        Count=20,
        MarketID=33 if second_origin else 11,
        BuyPrice=100,
        TotalCost=2000,
        StolenGoods=False,
    )
    if replacement == "after":
        event(
            BASE + timedelta(seconds=125),
            "Cargo",
            Count=30,
            Inventory=[{"Name": "rare_alpha", "Count": 10}, {"Name": "rare_beta", "Count": 20}],
        )
    event(BASE + timedelta(seconds=130), "Undocked")
    event(
        BASE + timedelta(seconds=200),
        "FSDJump",
        SystemAddress=ADDRESS,
        StarSystem="Native B",
        Powers=[POWER],
        ControllingPower=POWER,
        PowerplayState="Fortified",
    )
    event(
        BASE + timedelta(seconds=201),
        "Docked",
        MarketID=22,
        StationName="Native destination",
        StarSystem="Native B",
        StationType="Coriolis",
    )
    for seconds, key, quantity in (
        ((210, "rare_alpha", 4),)
        if partial
        else ((210, "rare_alpha", 4), (220, "rare_alpha", 6), (230, "rare_beta", 20))
    ):
        event(
            BASE + timedelta(seconds=seconds),
            "MarketSell",
            Type=key,
            Count=quantity,
            MarketID=22,
            SellPrice=1000,
            TotalSale=1000 * quantity,
            AvgPricePaid=100,
            StolenGoods=False,
        )
        event(BASE + timedelta(seconds=seconds + 1), "PowerplayMerits", MeritsGained=10)
    if not partial:
        event(BASE + timedelta(seconds=232), "Cargo", Count=0, Inventory=[])
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "INSERT INTO journal_files(file_id,file_name,first_seen_at) VALUES(1,'synthetic-p3a.log',?)", (stamp(BASE),)
    )
    for row in events:
        conn.execute(
            "INSERT INTO journal_events(event_id,file_id,line_no,byte_offset,timestamp,event,system_address,"
            "star_system,payload,ingested_at) VALUES(?,1,?,0,?,?,?,?,?,?)",
            (
                row["event_id"],
                row["event_id"],
                row["timestamp"],
                row["event"],
                row["system_address"],
                row["payload"].get("StarSystem"),
                json.dumps(row["payload"]),
                stamp(NOW),
            ),
        )
    conn.execute(
        "INSERT INTO systems(system_address,name,first_seen_at,last_seen_at,controlling_power,powerplay_state) "
        "VALUES(?, 'Native B',?,?,?,'Fortified')",
        (ADDRESS, stamp(BASE), stamp(NOW), POWER),
    )
    raw = json.dumps(
        {
            "timestamp": stamp(BASE),
            "MarketID": 22,
            "Items": [{"Name": key, "Rare": True} for key in ("rare_alpha", "rare_beta")],
        }
    ).encode()
    conn.execute(
        "INSERT INTO market_snapshots(market_id,captured_at,sha256,item_count,payload_zlib,trigger,ingested_at) "
        "VALUES(22,?,?,2,?,'synthetic',?)",
        (stamp(BASE), hashlib.sha256(raw).hexdigest(), zlib.compress(raw), stamp(NOW)),
    )
    conn.commit()
    trials.rebuild(conn, settings, load_rules())
    return events


def read(conn, *, include_baskets=True, **kwargs):
    return rare_local.load(
        conn, load_rules(), now=NOW, power=POWER, system_address=ADDRESS, include_baskets=include_baskets, **kwargs
    )


def test_real_reader_is_readonly_and_obtains_fractions_from_trials(conn, settings):
    persist_received(conn, settings)
    before = conn.total_changes
    conn.execute("PRAGMA query_only=ON")
    try:
        result = read(conn)
    finally:
        conn.execute("PRAGMA query_only=OFF")
    assert conn.total_changes == before and conn.in_transaction is False
    value = result["basket_observations"]["baskets"][0]
    assert value["quantity_status"] == "complete"
    assert value["source_context"]["origin_port_observation"]["station_name"] == "Native origin"
    assert [part["quantity"] for part in value["lines"][0]["sale_parts"]] == [4, 6]
    assert value["assigned_merits"] is None


def test_real_reader_partial_sale_emits_unsold_line_without_missing_history(conn, settings):
    persist_received(conn, settings, partial=True)
    value = read(conn)["basket_observations"]["baskets"][0]
    assert value["remaining_quantity"] == 26
    assert value["limitations"][0] == "basket_quantity_remaining"
    assert value["lines"][1]["sale_parts"] == []


def test_true_and_false_use_identical_sql_p0_and_legacy_packet(conn, settings):
    persist_received(conn, settings)
    traces, results = [], []
    for enabled in (False, True):
        trace = []
        conn.set_trace_callback(trace.append)
        try:
            result = read(conn, include_baskets=enabled)
        finally:
            conn.set_trace_callback(None)
        result.pop("basket_observations", None)
        traces.append(trace)
        results.append(result)
    # The union's two bounded reads follow all inherited work in the same savepoint.
    assert traces[1][:-3] == traces[0][:-1]
    assert traces[1][-1] == traces[0][-1] == "RELEASE SAVEPOINT rare_local_read"
    metadata, competitors = traces[1][-3:-1]
    assert metadata.startswith("SELECT j.event_id,j.file_id,f.file_id AS received_file_id,j.fleet_ship_id,")
    assert "LEFT JOIN journal_files f ON f.file_id=j.file_id WHERE j.event_id IN (" in metadata
    assert "CASE WHEN length(CAST(j.commander_scope AS BLOB))<=" in metadata
    native_ids = {str(row[0]) for row in conn.execute("SELECT event_id FROM journal_events")}
    admitted_ids = metadata.split("WHERE j.event_id IN (", 1)[1].split(")", 1)[0].split(",")
    assert admitted_ids and set(admitted_ids).issubset(native_ids)
    assert len(admitted_ids) == len(set(admitted_ids)) <= rare_local.DEFAULT_READ_BUDGET.max_events + 5
    missing = set(trials.ASSIGNMENT_SOURCES).difference(rare_local.EVENTS)
    assert competitors.startswith("SELECT event_id,timestamp,event,system_address,market_id,")
    assert "CASE WHEN length(CAST(payload AS BLOB))<=" in competitors
    assert all(f"'{kind}'" in competitors for kind in missing)
    assert "timestamp>=" in competitors and "timestamp<=" in competitors
    assert "OR rare_utc_key(timestamp) IS NULL" in competitors
    limit = int(competitors.rsplit(" LIMIT ", 1)[1])
    assert 0 < limit <= rare_local.DEFAULT_READ_BUDGET.max_events + 1
    assert json.dumps(results[0], sort_keys=True, allow_nan=False) == json.dumps(
        results[1], sort_keys=True, allow_nan=False
    )
    assert results[0]["coverage"]["rarity_usage"] == results[1]["coverage"]["rarity_usage"]


@pytest.mark.parametrize("value", [None, 0, 1, "yes", []])
def test_load_rejects_other_types_before_connection_access(value):
    class NoIO:
        def __getattr__(self, name):
            raise AssertionError("connection touched")

    with pytest.raises(TypeError, match="include_baskets"):
        read(NoIO(), include_baskets=value)


@pytest.mark.parametrize("mode,expected", [("single", "complete"), ("tie", "partial"), ("saturated", "partial")])
def test_seed_metadata_qualification_uses_only_existing_bounded_queries(conn, settings, mode, expected):
    persist_received(conn, settings, seed_mode=mode)
    trace = []
    conn.set_trace_callback(trace.append)
    try:
        packet = read(conn, budget=rare_local.ReadBudget(history_days=1))
    finally:
        conn.set_trace_callback(None)
    value = packet["basket_observations"]["baskets"][0]
    assert value["quantity_status"] == expected
    metadata = [sql for sql in trace if "LIMIT 129" in sql]
    payloads = [sql for sql in trace if sql.startswith("SELECT payload FROM journal_events WHERE event_id=")]
    assert len(metadata) == 5 and len(payloads) <= 5
    if mode == "tie":
        assert value["limitations"][0] == "chronological_order_ambiguous"
        assert "initial_context_unqualified" in value["limitations"]
    if mode == "saturated":
        assert "context_seed_limit" in packet["coverage"]["reasons"]


@pytest.mark.parametrize("replacement,expected", [("before", "complete"), ("after", "partial")])
def test_in_window_replacement_only_clears_seed_dependence_before_purchase(conn, settings, replacement, expected):
    persist_received(conn, settings, seed_mode="tie", replacement=replacement)
    value = read(conn, budget=rare_local.ReadBudget(history_days=1))["basket_observations"]["baskets"][0]
    assert value["quantity_status"] == expected
    if replacement == "after":
        assert "chronological_order_ambiguous" in value["limitations"]


def test_reader_releases_own_savepoint_when_supplement_fails(conn, settings, monkeypatch):
    persist_received(conn, settings)

    def fail(*args, **kwargs):
        raise ValueError("synthetic failure")

    monkeypatch.setattr(rare_local, "_basket_observations", fail)
    with pytest.raises(ValueError, match="synthetic failure"):
        read(conn)
    assert conn.in_transaction is False
    conn.execute("BEGIN IMMEDIATE")
    conn.rollback()


def test_existing_transaction_still_belongs_to_its_caller(conn, settings):
    persist_received(conn, settings)
    conn.execute("BEGIN IMMEDIATE")
    try:
        result = read(conn)
        assert result["basket_observations"]["baskets"] and conn.in_transaction is True
    finally:
        conn.rollback()


def test_local_caller_opts_in_only_for_the_rare_branch(conn, monkeypatch):
    calls = []

    def rare(*args, **kwargs):
        calls.append(kwargs)
        return {"activity_key": "sell_rare_goods"}

    monkeypatch.setattr(rare_local, "load", rare)
    monkeypatch.setattr(local_activities.combat, "load", lambda *args, **kwargs: {})
    monkeypatch.setattr(
        local_activities.combat, "local_estimate", lambda *args, **kwargs: {"activity_key": "powerplay_cz"}
    )
    result = local_activities.load(
        conn, load_rules(), now=NOW, power=POWER, system_address=ADDRESS, current={}, candidate={}
    )
    assert [row["activity_key"] for row in result] == ["sell_rare_goods", "powerplay_cz"]
    assert len(calls) == 1 and calls[0]["include_baskets"] is True
