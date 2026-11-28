# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Native rare-sale payment totals preserve canonical corrections and scope."""

from __future__ import annotations

import json
import sys
from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from emerit import rare_local, trials
from emerit.collector import run_backfill
from emerit.config import Settings
from emerit.journal.market_snapshot import snapshot_ops
from emerit.rules import load_rules
from emerit.storage import db, repo
from tests.conftest import write_journal
from tests.test_fleet import outfit

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)
POWER = "Arissa Lavigny-Duval"
ADDRESS = 202


def stamp(value):
    return value.isoformat().replace("+00:00", "Z")


def receive_native(tmp_path, monkeypatch, change=None):
    """Build a fresh public fixture through the RAW parser and normal owners."""

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)

        @classmethod
        def utcnow(cls):
            return NOW.replace(tzinfo=None)

    for name, module in tuple(sys.modules.items()):
        if name.startswith("emerit") and getattr(module, "datetime", None) is datetime:
            monkeypatch.setattr(module, "datetime", Frozen)
    monkeypatch.setattr(repo, "now_iso", lambda: stamp(NOW))
    rules = load_rules()
    verification = rules.verification
    envelope = (
        max(
            verification.merits_pairing_seconds,
            verification.bounty_pairing_seconds,
            verification.bounty_fallback_seconds,
            verification.handin_follow_seconds,
            verification.donation_merits_follow_seconds,
            verification.donation_merits_lead_seconds,
            trials.HANDIN_LEAD.total_seconds(),
        )
        + 1
    )
    second = NOW - timedelta(seconds=2 * envelope + 20)
    first = second - timedelta(seconds=envelope + 2)
    base = first - timedelta(seconds=60)

    def event(at, kind, **payload):
        return {"timestamp": stamp(at), "event": kind, **payload}

    raw = [
        event(base, "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="SYNTHETIC"),
        event(
            base + timedelta(seconds=1), "LoadGame", FID="F_SYNTHETIC_UNION", ShipID=1, Ship="anaconda", GameMode="Solo"
        ),
        event(base + timedelta(seconds=2), "GameModeChange", GameMode="MainGame"),
        event(base + timedelta(seconds=3), "Loadout", **outfit(1, name="SYNTHETIC union hull")),
        event(base + timedelta(seconds=4), "Powerplay", Power=POWER, Merits=1000, Rank=5),
        event(
            base + timedelta(seconds=5),
            "Location",
            StarSystem="SYNTHETIC origin",
            SystemAddress=101,
            StarPos=[0, 0, 0],
            Powers=["Li Yong-Rui"],
            ControllingPower="Li Yong-Rui",
            PowerplayState="Fortified",
        ),
        event(
            base + timedelta(seconds=6),
            "Docked",
            MarketID=11,
            StationName="SYNTHETIC source",
            StationType="Coriolis",
            StarSystem="SYNTHETIC origin",
        ),
        event(base + timedelta(seconds=7), "Cargo", Vessel="Ship", Count=0, Inventory=[]),
        event(
            base + timedelta(seconds=10),
            "MarketBuy",
            Type="rare_alpha",
            Count=10,
            MarketID=11,
            BuyPrice=100,
            TotalCost=1000,
            StolenGoods=False,
        ),
        event(
            base + timedelta(seconds=20),
            "MarketBuy",
            Type="rare_beta",
            Count=20,
            MarketID=11,
            BuyPrice=100,
            TotalCost=2000,
            StolenGoods=False,
        ),
        event(
            base + timedelta(seconds=21),
            "Cargo",
            Vessel="Ship",
            Count=30,
            Inventory=[
                {"Name": "rare_alpha", "Count": 10, "Stolen": 0},
                {"Name": "rare_beta", "Count": 20, "Stolen": 0},
            ],
        ),
        event(base + timedelta(seconds=30), "Undocked", StationName="SYNTHETIC source"),
        event(
            base + timedelta(seconds=40),
            "FSDJump",
            StarSystem="SYNTHETIC buyer",
            SystemAddress=ADDRESS,
            StarPos=[40, 0, 0],
            Powers=[POWER],
            ControllingPower=POWER,
            PowerplayState="Exploited",
        ),
        event(
            base + timedelta(seconds=41),
            "Docked",
            MarketID=22,
            StationName="SYNTHETIC destination",
            StationType="Coriolis",
            StarSystem="SYNTHETIC buyer",
        ),
        event(
            first,
            "MarketSell",
            Type="rare_alpha",
            Count=10,
            MarketID=22,
            SellPrice=1000,
            TotalSale=10000,
            AvgPricePaid=100,
            StolenGoods=False,
        ),
        event(first + timedelta(seconds=1), "PowerplayMerits", Power=POWER, MeritsGained=100, TotalMerits=1100),
        event(
            second,
            "MarketSell",
            Type="rare_beta",
            Count=20,
            MarketID=22,
            SellPrice=1000,
            TotalSale=20000,
            AvgPricePaid=100,
            StolenGoods=False,
        ),
        event(second + timedelta(seconds=1), "PowerplayMerits", Power=POWER, MeritsGained=200, TotalMerits=1300),
        event(second + timedelta(seconds=2), "Cargo", Vessel="Ship", Count=0, Inventory=[]),
        event(NOW - timedelta(seconds=1), "Powerplay", Power=POWER, Merits=1300, Rank=5),
    ]
    if change:
        change(raw, {"first": first, "second": second, "base": base, "event": event, "envelope": envelope})
    raw.sort(key=lambda row: datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")))
    journals = tmp_path / "synthetic_journals"
    journals.mkdir()
    settings = Settings(
        journal_dir=journals,
        data_dir=tmp_path / "synthetic_data",
        power=POWER,
        reference_system="SYNTHETIC buyer",
        offline_mode=True,
        eddn_enabled=False,
        jobs_enabled=False,
        update_check=False,
        journal_backfill=True,
    )
    write_journal(journals, "Journal.2026-09-14T180000.01.log", raw)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    snapshot = {
        "timestamp": stamp(base + timedelta(seconds=55)),
        "MarketID": 22,
        "StationName": "SYNTHETIC destination",
        "StarSystem": "SYNTHETIC buyer",
        "StationType": "Coriolis",
        "Items": [
            {"Name": key, "Rare": True, "SellPrice": 1000, "BuyPrice": 0, "Stock": 0, "Demand": 1000}
            for key in ("rare_alpha", "rare_beta")
        ],
    }
    conn.execute("BEGIN IMMEDIATE")
    for operation, arguments in snapshot_ops(json.dumps(snapshot).encode(), snapshot, "synthetic-union", None):
        operation(conn, *arguments)
    conn.commit()
    trials.rebuild(conn, settings, rules)
    return conn, settings, rules, raw


def read(conn, rules, **kwargs):
    return rare_local.load(conn, rules, now=NOW, power=POWER, system_address=ADDRESS, include_baskets=True, **kwargs)


def basket(conn, rules, **kwargs):
    return read(conn, rules, **kwargs)["basket_observations"]["baskets"][0]


def assert_canonical_pairing(conn):
    """Receive both owner links before a capture-specific refusal is exercised."""
    rows = list(
        conn.execute(
            "SELECT s.commodity,s.merits,s.merits_event_id,j.event FROM sales s"
            " LEFT JOIN journal_events j ON j.event_id=s.merits_event_id ORDER BY s.event_id"
        )
    )
    assert [(row["commodity"], row["merits"]) for row in rows] == [("rare_alpha", 100), ("rare_beta", 200)]
    assert all(
        type(row["merits_event_id"]) is int and row["merits_event_id"] > 0 and row["event"] == "PowerplayMerits"
        for row in rows
    )
    assert len({row["merits_event_id"] for row in rows}) == 2


def test_native_two_sales_receive_a_complete_reference_total_without_changing_legacy(tmp_path, monkeypatch):
    conn, _settings, rules, _raw = receive_native(tmp_path, monkeypatch)
    try:
        changes = conn.total_changes
        conn.execute("PRAGMA query_only=ON")
        result = read(conn, rules)
        value = result["basket_observations"]["baskets"][0]
        union = value["payment_union"]
        assert (union["complete"], union["merits"], union["known_merits"]) == (True, 300, 300)
        assert (union["version"], union["basis"], union["scope"]) == (1, "canonical_pairing", "retained_basket_sales")
        assert (
            union["payment_event_ids"] == value["payment_event_ids"]
            and union["sale_event_ids"] == value["sale_event_ids"]
        )
        assert union["branch_exclusive"] is False and union["external_status"] == "not_established"
        assert (value["purchased_quantity"], value["sold_quantity"], value["remaining_quantity"]) == (30, 30, 0)
        assert value["assigned_merits"] is None and "payment_branch_not_exclusive" in value["limitations"]
        assert conn.total_changes == changes and not conn.in_transaction
        inherited = deepcopy(result)
        inherited.pop("basket_observations")
        assert inherited == rare_local.load(conn, rules, now=NOW, power=POWER, system_address=ADDRESS)
    finally:
        conn.close()


def test_one_notification_does_not_spread_its_amount_over_two_native_sales(tmp_path, monkeypatch):
    def change(raw, context):
        raw[:] = [row for row in raw if not (row["event"] == "PowerplayMerits" and row["MeritsGained"] == 200)]

    conn, _settings, rules, _raw = receive_native(tmp_path, monkeypatch, change)
    try:
        union = basket(conn, rules)["payment_union"]
        assert union["complete"] is False and union["merits"] is None and union["known_merits"] == 100
        assert len(union["payment_event_ids"]) == 1 and "payment_reference_missing" in union["limitations"]
    finally:
        conn.close()


@pytest.mark.parametrize("correction", ["counter", "duplicate", "parts"])
def test_normal_owner_corrections_supply_the_union_amount(tmp_path, monkeypatch, correction):
    def change(raw, context):
        first_payment = next(row for row in raw if row["event"] == "PowerplayMerits")
        if correction == "counter":
            first_payment["MeritsGained"] = 300
        elif correction == "duplicate":
            raw.append(
                context["event"](
                    context["first"] + timedelta(seconds=1.25),
                    "PowerplayMerits",
                    Power=POWER,
                    MeritsGained=100,
                    TotalMerits=1100,
                )
            )
        else:
            first_payment.update(MeritsGained=2930, TotalMerits=3930)
            raw.extend(
                [
                    context["event"](
                        context["first"] + timedelta(seconds=1),
                        "PowerplayMerits",
                        Power=POWER,
                        MeritsGained=2800,
                        TotalMerits=3800,
                    ),
                    context["event"](
                        context["first"] + timedelta(seconds=1),
                        "PowerplayMerits",
                        Power=POWER,
                        MeritsGained=130,
                        TotalMerits=1130,
                    ),
                ]
            )
            next(row for row in raw if row["event"] == "PowerplayMerits" and row["MeritsGained"] == 200)[
                "TotalMerits"
            ] = 4130
            next(row for row in raw if row["event"] == "Powerplay" and row.get("Merits") == 1300)["Merits"] = 4130

    conn, _settings, rules, _raw = receive_native(tmp_path, monkeypatch, change)
    try:
        amounts = [row[0] for row in conn.execute("SELECT merits FROM sales ORDER BY event_id")]
        expected = 330 if correction == "parts" else 300
        assert amounts == ([130, 200] if correction == "parts" else [100, 200])
        union = basket(conn, rules)["payment_union"]
        assert (union["complete"], union["merits"], union["known_merits"]) == (True, expected, expected)
        assert union["branch_exclusive"] is False
    finally:
        conn.close()


@pytest.mark.parametrize(
    "kind,payload",
    [
        ("CommitCrime", {"CrimeType": "murder", "Faction": "SYNTHETIC faction"}),
        ("DataScanned", {"Type": "DataLink"}),
        ("HoloscreenHacked", {"PowerBefore": "Li Yong-Rui"}),
        ("SearchAndRescue", {"Name": "blackbox", "Count": 1, "Reward": 1000}),
        ("CommunityGoalReward", {"CGID": 1, "Reward": 1000}),
        ("MissionCompleted", {"MissionID": 1, "Name": "SYNTHETIC mission", "Reward": 1000}),
    ],
)
def test_received_owner_competitors_refuse_exclusivity_without_claiming_external_sharing(
    tmp_path, monkeypatch, kind, payload
):
    def change(raw, context):
        raw.append(context["event"](context["first"] + timedelta(seconds=2), kind, **payload))

    conn, _settings, rules, _raw = receive_native(tmp_path, monkeypatch, change)
    try:
        assert_canonical_pairing(conn)
        union = basket(conn, rules)["payment_union"]
        assert union["complete"] is False and union["merits"] is None and union["known_merits"] == 300
        assert union["external_status"] == "not_established" and union["branch_exclusive"] is False
        assert "concurrent_source_present" in union["limitations"]
    finally:
        conn.close()


def test_a_native_nonrare_sale_remains_a_competitor_before_p0_filtering(tmp_path, monkeypatch):
    def change(raw, context):
        raw.append(
            context["event"](
                context["first"] + timedelta(seconds=2),
                "MarketSell",
                Type="aluminium",
                Count=1,
                MarketID=22,
                SellPrice=1000,
                TotalSale=1000,
                AvgPricePaid=0,
                StolenGoods=False,
            )
        )

    conn, _settings, rules, _raw = receive_native(tmp_path, monkeypatch, change)
    try:
        retained = list(
            conn.execute(
                "SELECT s.commodity,s.merits,s.merits_event_id,j.event FROM sales s"
                " LEFT JOIN journal_events j ON j.event_id=s.merits_event_id"
                " WHERE s.commodity IN ('rare_alpha','rare_beta') ORDER BY s.event_id"
            )
        )
        assert [(row["commodity"], row["merits"]) for row in retained] == [("rare_alpha", 100), ("rare_beta", 200)]
        assert all(
            type(row["merits_event_id"]) is int and row["merits_event_id"] > 0 and row["event"] == "PowerplayMerits"
            for row in retained
        )
        assert len({row["merits_event_id"] for row in retained}) == 2
        external = list(
            conn.execute(
                "SELECT s.merits,j.event,j.payload FROM sales s JOIN journal_events j ON j.event_id=s.event_id"
                " WHERE s.commodity='aluminium'"
            )
        )
        assert len(external) == 1 and external[0]["event"] == "MarketSell" and external[0]["merits"] is None
        assert json.loads(external[0]["payload"])["Type"] == "aluminium"
        union = basket(conn, rules)["payment_union"]
        assert union["complete"] is False and union["merits"] is None
        assert "concurrent_source_present" in union["limitations"]
        assert union["external_status"] == "not_established"
    finally:
        conn.close()


def test_a_cut_native_tail_does_not_certify_the_payment_envelope(tmp_path, monkeypatch):
    def change(raw, context):
        raw[:] = [row for row in raw if row["timestamp"] < stamp(NOW - timedelta(seconds=1))]

    conn, _settings, rules, _raw = receive_native(tmp_path, monkeypatch, change)
    try:
        union = basket(conn, rules)["payment_union"]
        assert union["complete"] is False and union["merits"] is None and union["known_merits"] == 300
        assert "payment_envelope_incomplete" in union["limitations"]
    finally:
        conn.close()


def test_a_handin_chain_longer_than_one_lead_keeps_its_later_source(tmp_path, monkeypatch):
    def change(raw, context):
        step = trials.HANDIN_LEAD.total_seconds() * 0.8
        raw.extend(
            [
                context["event"](
                    context["first"] + timedelta(seconds=1 + step),
                    "PowerplayMerits",
                    Power=POWER,
                    MeritsGained=7,
                    TotalMerits=1107,
                ),
                context["event"](
                    context["first"] + timedelta(seconds=1 + 2 * step),
                    "PowerplayMerits",
                    Power=POWER,
                    MeritsGained=11,
                    TotalMerits=1118,
                ),
                context["event"](
                    context["first"] + timedelta(seconds=1 + 2.5 * step),
                    "SearchAndRescue",
                    Name="blackbox",
                    Count=1,
                    Reward=1000,
                ),
            ]
        )
        next(row for row in raw if row["event"] == "PowerplayMerits" and row["MeritsGained"] == 200)["TotalMerits"] = (
            1318
        )
        next(row for row in raw if row["event"] == "Powerplay" and row.get("Merits") == 1300)["Merits"] = 1318

    conn, _settings, rules, _raw = receive_native(tmp_path, monkeypatch, change)
    try:
        union = basket(conn, rules)["payment_union"]
        assert union["complete"] is False and union["merits"] is None and union["known_merits"] == 300
        assert "concurrent_source_present" in union["limitations"]
    finally:
        conn.close()


@pytest.mark.parametrize("field,value", [("Type", "rare_other"), ("Count", 9), ("MarketID", 99)])
def test_a_changed_native_sale_cannot_reuse_stale_canonical_membership(tmp_path, monkeypatch, field, value):
    """Defensive source edits simulate an unreconciled projection, without writing sales."""
    conn, _settings, rules, _raw = receive_native(tmp_path, monkeypatch)
    try:
        source = conn.execute(
            "SELECT event_id,payload FROM journal_events WHERE event='MarketSell' ORDER BY event_id LIMIT 1"
        ).fetchone()
        payload = json.loads(source["payload"])
        payload[field] = value
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE journal_events SET payload=? WHERE event_id=?", (json.dumps(payload), source["event_id"]))
        conn.commit()
        union = basket(conn, rules)["payment_union"]
        assert union["complete"] is False and union["merits"] is None
        assert "payment_membership_incomplete" in union["limitations"]
    finally:
        conn.close()


def test_a_conflicting_received_commander_scope_refuses_the_new_total(tmp_path, monkeypatch):
    conn, _settings, rules, _raw = receive_native(tmp_path, monkeypatch)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "UPDATE journal_events SET commander_scope='synthetic_other_scope' WHERE event='PowerplayMerits' AND event_id=(SELECT min(event_id) FROM journal_events WHERE event='PowerplayMerits')"
        )
        conn.commit()
        union = basket(conn, rules)["payment_union"]
        assert union["complete"] is False and union["merits"] is None and union["known_merits"] == 300
        assert "payment_context_incomplete" in union["limitations"]
    finally:
        conn.close()
