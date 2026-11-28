# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Independent synthetic snapshot and caller-transaction checks for basket payments."""

from __future__ import annotations

import json
import sqlite3
import sys
from datetime import UTC, datetime, timedelta

import pytest

from emerit import rare_local, trials
from emerit.collector import run_backfill
from emerit.config import Settings
from emerit.journal.market_snapshot import snapshot_ops
from emerit.rules import load_rules
from emerit.storage import db, repo

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)
POWER = "Arissa Lavigny-Duval"
ADDRESS = 202


def _stamp(moment):
    return moment.isoformat().replace("+00:00", "Z")


@pytest.fixture
def prepared(tmp_path, monkeypatch, request):
    """Build fresh native inputs through the parser; never reuse private snapshots."""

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
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.isoformat())
    rules = load_rules()
    windows = rules.verification
    envelope = (
        max(
            windows.merits_pairing_seconds,
            windows.bounty_pairing_seconds,
            windows.bounty_fallback_seconds,
            windows.handin_follow_seconds,
            windows.donation_merits_follow_seconds,
            windows.donation_merits_lead_seconds,
            trials.HANDIN_LEAD.total_seconds(),
        )
        + 1
    )
    second = NOW - timedelta(seconds=2 * envelope + 20)
    first = second - timedelta(seconds=envelope + 2)
    base = first - timedelta(seconds=60)

    def event(moment, kind, **payload):
        return {"timestamp": _stamp(moment), "event": kind, **payload}

    def at(seconds):
        return base + timedelta(seconds=seconds)

    raw = [
        event(at(0), "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1"),
        event(at(1), "LoadGame", FID="F_SYNTHETIC_WAL", ShipID=1, Ship="anaconda", GameMode="Solo"),
        event(at(2), "GameModeChange", GameMode="MainGame"),
        event(
            at(3),
            "Loadout",
            ShipID=1,
            Ship="anaconda",
            CargoCapacity=100,
            MaxJumpRange=25.0,
            Modules=[{"Slot": "FrameShiftDrive", "Item": "int_hyperdrive_size5_class5"}],
        ),
        event(at(4), "Powerplay", Power=POWER, Merits=1000, Rank=5),
        event(
            at(5),
            "Location",
            StarSystem="Synthetic origin",
            SystemAddress=101,
            StarPos=[0, 0, 0],
            Powers=["Li Yong-Rui"],
            ControllingPower="Li Yong-Rui",
            PowerplayState="Fortified",
        ),
        event(at(6), "Docked", MarketID=11, StationName="Synthetic source", StationType="Coriolis"),
        event(at(7), "Cargo", Vessel="Ship", Count=0, Inventory=[]),
        event(at(10), "MarketBuy", Type="rare_alpha", Count=10, MarketID=11, BuyPrice=100, TotalCost=1000),
        event(at(20), "MarketBuy", Type="rare_beta", Count=20, MarketID=11, BuyPrice=100, TotalCost=2000),
        event(
            at(21),
            "Cargo",
            Vessel="Ship",
            Count=30,
            Inventory=[{"Name": "rare_alpha", "Count": 10}, {"Name": "rare_beta", "Count": 20}],
        ),
        event(at(30), "Undocked"),
        event(
            at(40),
            "FSDJump",
            StarSystem="Synthetic destination",
            SystemAddress=ADDRESS,
            StarPos=[40, 0, 0],
            Powers=[POWER],
            ControllingPower=POWER,
            PowerplayState="Exploited",
        ),
        event(at(41), "Docked", MarketID=22, StationName="Synthetic buyer", StationType="Coriolis"),
        event(
            first,
            "MarketSell",
            Type="rare_alpha",
            Count=10,
            MarketID=22,
            SellPrice=1000,
            TotalSale=10000,
            AvgPricePaid=100,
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
        ),
        event(second + timedelta(seconds=1), "PowerplayMerits", Power=POWER, MeritsGained=200, TotalMerits=1300),
        event(second + timedelta(seconds=2), "Cargo", Vessel="Ship", Count=0, Inventory=[]),
        event(NOW - timedelta(seconds=1), "Powerplay", Power=POWER, Merits=1300, Rank=5),
    ]
    if getattr(request, "param", None) == "foreign_payment_power":
        first_payment = next(row for row in raw if row["event"] == "PowerplayMerits")
        first_payment["Power"] = "Li Yong-Rui"
    journal_dir = tmp_path / "journals"
    journal_dir.mkdir()
    (journal_dir / "Journal.2026-09-14T180000.01.log").write_text(
        "".join(json.dumps(row) + "\n" for row in raw), encoding="utf-8"
    )
    settings = Settings(
        journal_dir=journal_dir,
        data_dir=tmp_path / "data",
        power=POWER,
        offline_mode=True,
        eddn_enabled=False,
        jobs_enabled=False,
        update_check=False,
    )
    assert run_backfill(settings) == 0
    connection = db.connect(settings.db_path)
    try:
        snapshot = {
            "timestamp": _stamp(at(55)),
            "MarketID": 22,
            "Items": [{"Name": key, "Rare": True} for key in ("rare_alpha", "rare_beta")],
        }
        connection.execute("BEGIN IMMEDIATE")
        for operation, arguments in snapshot_ops(json.dumps(snapshot).encode(), snapshot, "synthetic", None):
            operation(connection, *arguments)
        connection.commit()
        trials.rebuild(connection, settings, rules)
        assert [row[0] for row in connection.execute("SELECT merits FROM sales ORDER BY event_id")] == [100, 200]
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        yield connection, settings, rules, first
    finally:
        connection.close()


def _load(connection, rules):
    return rare_local.load(connection, rules, now=NOW, power=POWER, system_address=ADDRESS, include_baskets=True)


def _union(result):
    baskets = result["basket_observations"]["baskets"]
    assert len(baskets) == 1
    basket = baskets[0]
    assert (basket["purchased_quantity"], basket["sold_quantity"], basket["remaining_quantity"]) == (30, 30, 0)
    return basket["payment_union"]


def test_committed_competitor_waits_until_the_next_coherent_snapshot(prepared, monkeypatch):
    connection, settings, rules, first = prepared
    writer = db.connect(settings.db_path)
    attach = rare_local._attach_basket_payment_unions
    committed = []
    captured = []

    def attach_after_commit(*args, **kwargs):
        assert connection.in_transaction
        before = connection.execute("SELECT COUNT(*) FROM journal_events").fetchone()[0]
        crime_at = _stamp(first + timedelta(milliseconds=500))
        payload = json.dumps({"timestamp": crime_at, "event": "CommitCrime", "CrimeType": "murder"})
        writer.execute("BEGIN IMMEDIATE")
        writer.execute(
            "INSERT INTO journal_events(file_id,line_no,byte_offset,timestamp,event,system_address,"
            "star_system,payload,ingested_at,commander_scope) "
            "SELECT file_id,999,999,?,'CommitCrime',system_address,star_system,?,?,commander_scope "
            "FROM journal_events WHERE event='MarketSell' ORDER BY event_id LIMIT 1",
            (crime_at, payload, _stamp(NOW)),
        )
        writer.commit()
        assert writer.execute("SELECT COUNT(*) FROM journal_events").fetchone()[0] == before + 1
        assert connection.execute("SELECT COUNT(*) FROM journal_events").fetchone()[0] == before
        committed.append(True)
        result = attach(*args, **kwargs)
        captured.append(True)
        return result

    try:
        monkeypatch.setattr(rare_local, "_attach_basket_payment_unions", attach_after_commit)
        first_result = _load(connection, rules)
        first_union = _union(first_result)
        assert first_union["complete"] is True
        assert first_union["merits"] == first_union["known_merits"] == 300
        assert first_union["branch_exclusive"] is False
        assert committed == captured == [True]
        assert connection.in_transaction is False
        monkeypatch.setattr(rare_local, "_attach_basket_payment_unions", attach)
        next_union = _union(_load(connection, rules))
        assert next_union["complete"] is False and next_union["merits"] is None
        assert next_union["known_merits"] == 300
        assert next_union["external_status"] == "not_established"
        assert "concurrent_source_present" in next_union["limitations"]
        assert connection.in_transaction is False
    finally:
        writer.close()


def test_attachment_exception_releases_only_its_own_savepoint(prepared, monkeypatch):
    connection, _settings, rules, _first = prepared
    reached = []

    def fail_capture(*args, **kwargs):
        reached.append(True)
        raise ValueError("synthetic union capture failure")

    monkeypatch.setattr(rare_local, "_capture_union_sources", fail_capture)
    connection.execute("BEGIN IMMEDIATE")
    try:
        repo.set_meta(connection, "synthetic:d316:caller", "retained")
        with pytest.raises(ValueError, match="synthetic union capture failure"):
            _load(connection, rules)
        assert reached == [True]
        assert connection.in_transaction is True
        assert repo.get_meta(connection, "synthetic:d316:caller") == "retained"
        with pytest.raises(sqlite3.OperationalError, match="no such savepoint"):
            connection.execute("RELEASE SAVEPOINT rare_local_read")
        assert connection.in_transaction is True
    finally:
        connection.rollback()
    assert repo.get_meta(connection, "synthetic:d316:caller") is None


@pytest.mark.parametrize("prepared", ["foreign_payment_power"], indirect=True)
def test_native_foreign_power_notification_refuses_a_complete_union(prepared):
    connection, _settings, rules, _first = prepared
    payments = [
        json.loads(row[0])
        for row in connection.execute(
            "SELECT payload FROM journal_events WHERE event='PowerplayMerits' ORDER BY event_id"
        )
    ]
    assert [row["Power"] for row in payments] == ["Li Yong-Rui", POWER]
    assert [row[0] for row in connection.execute("SELECT merits FROM sales ORDER BY event_id")] == [100, 200]
    union = _union(_load(connection, rules))
    assert union["complete"] is False and union["merits"] is None
    assert union["external_status"] == "not_established" and union["branch_exclusive"] is False
    assert len(union["payment_event_ids"]) == 2
    assert "payment_context_incomplete" in union["limitations"]


def test_malformed_retained_competitor_is_bounded_and_cannot_disappear(prepared):
    """A defensive malformed retained row is not claimed as a normal RAW event."""
    connection, _settings, rules, _first = prepared
    malformed = "2026-09-14Tgarbage"
    payload = json.dumps({"timestamp": malformed, "event": "CommitCrime", "CrimeType": "murder"})
    connection.execute("BEGIN IMMEDIATE")
    connection.execute(
        "INSERT INTO journal_events(file_id,line_no,byte_offset,timestamp,event,system_address,"
        "star_system,payload,ingested_at,commander_scope) "
        "SELECT file_id,999,999,?,'CommitCrime',system_address,star_system,?,?,commander_scope "
        "FROM journal_events WHERE event='MarketSell' ORDER BY event_id LIMIT 1",
        (malformed, payload, _stamp(NOW)),
    )
    connection.commit()
    trace = []
    connection.set_trace_callback(trace.append)
    try:
        union = _union(_load(connection, rules))
    finally:
        connection.set_trace_callback(None)
    assert union["complete"] is False and union["merits"] is None
    assert "invalid_event_metadata" in union["limitations"]
    assert union["coverage"]["event_count"] == 1
    capture_queries = [sql for sql in trace if "'CommitCrime'" in sql and "FROM journal_events" in sql]
    assert len(capture_queries) == 1
    assert "timestamp>=" in capture_queries[0] and "timestamp<=" in capture_queries[0]
    assert " LIMIT " in capture_queries[0]
