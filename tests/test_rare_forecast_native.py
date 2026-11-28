# SPDX-License-Identifier: GPL-3.0-or-later
"""Rare forecasts qualify one paired payment through the native journal pipeline."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from emerit import fleet, rare_catalogue_plan, rare_forecast, rare_local, trials
from emerit.journal.tailer import JournalTailer
from emerit.records import MarketItem
from emerit.rules import load_rules
from emerit.storage import db, repo
from tests.test_fleet import outfit
from tests.test_fleet_tailer import journal, writer_for

BASE = datetime(2026, 9, 14, 18, tzinfo=UTC)
POWER = "Arissa Lavigny-Duval"


def _startup(fid, ship):
    return [
        ("LoadGame", {"FID": fid, "ShipID": ship, "GameMode": "Open"}),
        ("GameModeChange", {"GameMode": "MainGame"}),
        ("Loadout", outfit(ship, capacity=40)),
        ("Powerplay", {"Power": POWER, "Rank": 5}),
    ]


def _write_at(settings, name, events, offset):
    journal(
        settings,
        name,
        [
            (kind, {**payload, "timestamp": (BASE + timedelta(seconds=offset + i)).isoformat()})
            for i, (kind, payload) in enumerate(events)
        ],
    )


@pytest.mark.parametrize(
    "case,merits,stop_samples",
    [
        ("same-commander-other-ship", 150.0, 0),
        ("different-commander", None, 0),
        ("different-payment-owner", None, 1),
        ("payment-after-anchor", None, 1),
        ("different-departure-market", 150.0, 0),
        ("unoccupied-known-origin", 150.0, 1),
        ("unoccupied-unknown-origin", 150.0, 1),
        ("historical-changed-state", None, 1),
    ],
)
def test_native_pair_scope_and_snapshot_bound_forecast(settings, monkeypatch, case, merits, stop_samples):
    settings = replace(settings, jobs_enabled=False, offline_mode=True, update_check=False)
    earlier = case == "payment-after-anchor"
    now = BASE + timedelta(seconds=11, microseconds=500_000) if earlier else BASE + timedelta(hours=1)
    monkeypatch.setattr(repo, "now_iso", now.isoformat)
    origin = {"StarSystem": "Synthetic Origin", "SystemAddress": 101}
    target = {"StarSystem": "Synthetic Destination", "SystemAddress": 202}
    goods = {"Type": "soontillrelics", "Count": 20}
    events = _startup("F_SYNTHETIC_A", 17) + [
        ("Cargo", {"Vessel": "Ship", "Count": 0, "Inventory": []}),
        (
            "FSDJump",
            {**origin, "StarPos": [120, 0, 0], "PowerplayState": "Fortified", "ControllingPower": "Li Yong-Rui"},
        ),
        ("Docked", {**origin, "MarketID": 11, "StationName": "Synthetic Seller", "StationType": "Coriolis"}),
        ("MarketBuy", {**goods, "MarketID": 11, "BuyPrice": 100, "TotalCost": 2000, "StolenGoods": False}),
        ("Undocked", {"MarketID": 99 if case == "different-departure-market" else 11}),
        ("FSDJump", {**target, "StarPos": [0, 0, 0], "PowerplayState": "Fortified", "ControllingPower": POWER}),
        ("Docked", {**target, "MarketID": 22, "StationName": "Synthetic Buyer", "StationType": "Coriolis"}),
        ("MarketSell", {**goods, "MarketID": 22, "SellPrice": 1000, "TotalSale": 20000, "AvgPricePaid": 100}),
    ]
    if case == "different-payment-owner":
        events.append(("Commander", {"FID": "F_SYNTHETIC_B", "Name": "Synthetic Pilot"}))
    events.append(("PowerplayMerits", {"Power": POWER, "MeritsGained": 100, "TotalMerits": 100}))
    unoccupied = case.startswith("unoccupied-") or case == "historical-changed-state"
    if case in {"unoccupied-unknown-origin", "historical-changed-state"}:
        events = [(kind, data) for kind, data in events if kind != "Cargo"]
    if case.startswith("unoccupied-"):
        for kind, data in events:
            if kind == "FSDJump" and data.get("SystemAddress") == 202:
                data.pop("ControllingPower")
                data.update(PowerplayState="Unoccupied", Powers=[POWER])
    if case == "historical-changed-state":
        events.append(("FSDJump", {**target, "StarPos": [0, 0, 0], "PowerplayState": "Unoccupied", "Powers": [POWER]}))
    _write_at(settings, "Journal.synthetic.01.log", events, 0)
    if case in {"same-commander-other-ship", "different-commander"}:
        fid = "F_SYNTHETIC_B" if case == "different-commander" else "F_SYNTHETIC_A"
        _write_at(settings, "Journal.synthetic.02.log", _startup(fid, 23), 60)

    writer = writer_for(settings)
    try:
        JournalTailer(settings, writer, clock=lambda: now).run_once()
        assert writer.barrier(10)
    finally:
        writer.stop()

    rules = load_rules()
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, rules)
        sale = conn.execute(
            "SELECT s.merits,s.event_id,s.merits_event_id,j.commander_scope,p.commander_scope,p.timestamp"
            " FROM sales s JOIN journal_events j ON j.event_id=s.event_id"
            " JOIN journal_events p ON p.event_id=s.merits_event_id"
        ).fetchone()
        assert sale is not None and sale[0] == 100
        assert (sale[3] != sale[4]) is (case == "different-payment-owner")
        assert (datetime.fromisoformat(sale[5]) > now) is earlier
        selected = fleet.load(conn, rules, now)["selected"]
        assert selected["status"] == "received"
        assert (selected["selection_key"][1] != sale[3]) is (case == "different-commander")
        assert selected["selection_key"][2] == (
            23 if case in {"same-commander-other-ship", "different-commander"} else 17
        )

        conn.execute("BEGIN IMMEDIATE")
        repo.record_market_observations(
            conn,
            11,
            (BASE + timedelta(seconds=6)).isoformat(),
            None,
            "synthetic",
            [MarketItem("soontillrelics", 0, 100, 0, 20 if case == "historical-changed-state" else 30)],
            None,
        )
        conn.execute("COMMIT")
        facts = rare_local.load(conn, rules, now=now, power=POWER, system_address=202)
        group = facts["groups"][0]
        assert group["sale_event_ids"] == [sale[1]] and group["cycle_count"] == 0
        assert group["observed_merits_per_ton"] == 5.0
        if case in {"unoccupied-unknown-origin", "historical-changed-state"}:
            assert group["source_market_id"] is None
        if unoccupied:
            assert facts["current"]["state"] == "Unoccupied"
            assert facts["current"]["target_power"] is None
            assert facts["eligibility"]["effect_eligibility"] == "eligible"
        if earlier:
            assert "payment_notification_outside_window" in group["limitations"]
        plan = rare_catalogue_plan.load(
            conn,
            rules,
            now=now,
            system_address=202,
            selected=selected,
            candidate={
                "pp_activity": "acquisition",
                "controlling_power": None,
                "powerplay_state": "Unoccupied",
                "rare_acquisition_power_present": True,
            }
            if unoccupied
            else {"pp_activity": "reinforcement", "controlling_power": POWER},
        )
        forecast = rare_forecast.estimate(facts, selected, plan)
        assert forecast["quantity"] == (20 if case == "historical-changed-state" else 30)
        assert forecast["duration_seconds"] > 0
        assert forecast["merits"] == merits
        assert forecast["timing"]["purchase_sample_count"] == stop_samples
        if case == "historical-changed-state":
            projection = forecast["historical_projection"]
            assert forecast["merits_per_hour"] is None
            assert projection["merits"] == 100 and projection["quantity"] == 20
            assert projection["merits_per_hour"] == pytest.approx(100 * 3600 / forecast["duration_seconds"])
    finally:
        conn.close()


@pytest.mark.parametrize(
    "case",
    ["no-market-quote", "market-older", "market-newer", "market-same-time", "illegal", "unknown-legality", "carrier"],
)
def test_native_sale_price_is_a_dated_model_input_without_a_payment(settings, monkeypatch, case):
    from emerit.app import local_activities

    settings = replace(settings, jobs_enabled=False, offline_mode=True, update_check=False)
    now = BASE + timedelta(hours=1)
    monkeypatch.setattr(repo, "now_iso", now.isoformat)
    origin = {"StarSystem": "Synthetic Origin", "SystemAddress": 101}
    target = {"StarSystem": "Synthetic Destination", "SystemAddress": 202}
    sale = {
        "Type": "soontillrelics",
        "Count": 20,
        "MarketID": 22,
        "SellPrice": 1000,
        "TotalSale": 20000,
        "AvgPricePaid": 100,
        "StolenGoods": False,
        "BlackMarket": False,
    }
    if case == "illegal":
        sale["BlackMarket"] = True
    elif case == "unknown-legality":
        sale.pop("BlackMarket")
    events = _startup("F_SYNTHETIC_PRICE", 17) + [
        ("Cargo", {"Vessel": "Ship", "Count": 0, "Inventory": []}),
        ("FSDJump", {**origin, "StarPos": [120, 0, 0]}),
        ("Docked", {**origin, "MarketID": 11, "StationName": "Synthetic Seller", "StationType": "Coriolis"}),
        (
            "MarketBuy",
            {
                "Type": "soontillrelics",
                "Count": 20,
                "MarketID": 11,
                "BuyPrice": 100,
                "TotalCost": 2000,
                "StolenGoods": False,
            },
        ),
        ("Undocked", {"MarketID": 11}),
        ("FSDJump", {**target, "StarPos": [0, 0, 0], "PowerplayState": "Fortified", "ControllingPower": POWER}),
        (
            "Docked",
            {
                **target,
                "MarketID": 22,
                "StationName": "Synthetic Buyer",
                "StationType": "FleetCarrier" if case == "carrier" else "Coriolis",
            },
        ),
        ("MarketSell", sale),
        ("FSDJump", {**target, "StarPos": [0, 0, 0], "PowerplayState": "Unoccupied", "Powers": [POWER]}),
    ]
    _write_at(settings, "Journal.synthetic.price.log", events, 0)
    writer = writer_for(settings)
    try:
        JournalTailer(settings, writer, clock=lambda: now).run_once()
        assert writer.barrier(10)
    finally:
        writer.stop()
    rules = load_rules()
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, rules)
        facts = rare_local.load(conn, rules, now=now, power=POWER, system_address=202)
        assert len(facts["lots"]) == 1 and facts["lots"][0]["merits"] is None
        permitted = case not in {"illegal", "unknown-legality", "carrier"}
        assert ("native_sale_quote" in facts["lots"][0]) is permitted
        selected = fleet.load(conn, rules, now)["selected"]
        candidate = {
            "pp_activity": "acquisition",
            "powerplay_state": "Unoccupied",
            "controlling_power": None,
            "rare_acquisition_power_present": True,
            "evidence": {"squadron": {"merits": 0}},
        }
        conn.execute("BEGIN IMMEDIATE")
        repo.record_market_observations(
            conn, 11, BASE.isoformat(), None, "synthetic", [MarketItem("soontillrelics", 0, 100, 0, 30)], None
        )
        if case.startswith("market-"):
            sale_at = datetime.fromisoformat(facts["lots"][0]["sold_at"])
            offset = {"market-older": -1, "market-newer": 1, "market-same-time": 0}[case]
            repo.record_market_observations(
                conn,
                22,
                (sale_at + timedelta(seconds=offset)).isoformat(),
                None,
                "synthetic",
                [MarketItem("soontillrelics", 1200, 0, 100, 0)],
                None,
            )
        conn.execute("COMMIT")
        plan = rare_catalogue_plan.load(
            conn, rules, now=now, system_address=202, selected=selected, candidate=candidate
        )
        packet = local_activities.evaluations(
            [facts],
            rules,
            now=now,
            power=POWER,
            system_address=202,
            current={},
            candidate=candidate,
            fleet_snapshot={"selected": selected},
            ship_plans={"sell_rare_goods": {"catalogue_plan": plan}},
        )
        forecast = packet[0]["automatic"]["forecast"]
        if not permitted:
            assert "rule_projection" not in forecast
        else:
            market_wins = case in {"market-newer", "market-same-time"}
            assert forecast["sale_quote"]["price"] == (1200 if market_wins else 1000)
            assert (forecast["sale_quote"].get("source") == "native_personal_sale") is not market_wins
            assert forecast["rule_projection"]["merits"] == ([33, 36] if market_wins else [27, 30])
            assert forecast["merits"] is forecast["merits_per_hour"] is None
            assert forecast["reference"] is None
    finally:
        conn.close()
