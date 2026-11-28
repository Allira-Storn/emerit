# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
import sqlite3
from datetime import UTC, datetime
from typing import Any

from emerit.config import Settings
from emerit.eddn.normalize import (
    SCHEMA_COMMODITY,
    SCHEMA_FSS_SIGNALS,
    SCHEMA_JOURNAL,
    Deduper,
    normalize_eddn,
)
from emerit.storage import repo

RECEIVED = datetime(2026, 9, 14, 19, 34, 45, tzinfo=UTC)


def _msg(schema: str, message: dict[str, Any], gameversion: str = "4.4.1.1") -> dict[str, Any]:
    return {
        "$schemaRef": schema,
        "header": {
            "uploaderID": "x",
            "softwareName": "test",
            "softwareVersion": "0",
            "gameversion": gameversion,
            "gatewayTimestamp": "2026-09-14T19:34:44.000000Z",
        },
        "message": message,
    }


def _jump(**extra: Any) -> dict[str, Any]:
    base = {
        "timestamp": "2026-09-14T19:34:39Z",
        "event": "FSDJump",
        "StarSystem": "HR 6077",
        "SystemAddress": 2175157668219,
        "StarPos": [40.0, -10.0, 60.0],
        "ControllingPower": "Nakato Kaine",
        "Powers": ["Nakato Kaine"],
        "PowerplayState": "Exploited",
        "PowerplayStateControlProgress": 0.106283,
        "PowerplayStateReinforcement": 0,
        "PowerplayStateUndermining": 0,
        "horizons": True,
        "odyssey": True,
    }
    base.update(extra)
    return base


def test_journal_message_with_powerplay_is_kept(conn: sqlite3.Connection, settings: Settings) -> None:
    outcome = normalize_eddn(_msg(SCHEMA_JOURNAL, _jump()), RECEIVED, settings, Deduper())
    assert outcome.kept and outcome.schema == "journal/1" and len(outcome.ops) == 2
    repo.apply_many(conn, outcome.ops)
    row = conn.execute("SELECT controlling_power, powerplay_state, pp_source, x FROM systems").fetchone()
    assert tuple(row) == ("Nakato Kaine", "Exploited", "eddn", 40.0)
    obs = conn.execute("SELECT gateway_at FROM pp_observations").fetchone()
    assert obs["gateway_at"] == "2026-09-14T19:34:44Z"


def test_filters_legacy_time_duplicate_scope_and_unhandled(settings: Settings) -> None:
    deduper = Deduper()
    assert (
        normalize_eddn(_msg(SCHEMA_JOURNAL, _jump(), gameversion="3.8.0.0"), RECEIVED, settings, deduper).dropped
        == "legacy"
    )
    assert (
        normalize_eddn(
            _msg(SCHEMA_JOURNAL, _jump(timestamp="2026-09-12T19:34:39Z")), RECEIVED, settings, deduper
        ).dropped
        == "time"
    )
    assert (
        normalize_eddn(
            _msg(SCHEMA_JOURNAL, _jump(timestamp="2026-09-14T20:34:39Z")), RECEIVED, settings, deduper
        ).dropped
        == "time"
    )
    assert normalize_eddn(_msg(SCHEMA_JOURNAL, _jump()), RECEIVED, settings, deduper).kept
    assert normalize_eddn(_msg(SCHEMA_JOURNAL, _jump()), RECEIVED, settings, deduper).dropped == "duplicate"
    far = _jump(SystemAddress=1, StarSystem="Colonia", StarPos=[-9530.0, -910.0, 19808.0])
    far.pop("PowerplayState")
    far.pop("ControllingPower")
    assert normalize_eddn(_msg(SCHEMA_JOURNAL, far), RECEIVED, settings, deduper).dropped == "scope"
    other = _msg("https://eddn.edcd.io/schemas/navroute/1", {"timestamp": "2026-09-14T19:34:39Z", "Route": []})
    assert normalize_eddn(other, RECEIVED, settings, deduper).dropped == "unhandled"
    assert normalize_eddn({"header": {}, "message": {}}, RECEIVED, settings, deduper).dropped == "malformed"


def test_fss_signals_keep_res_and_stronghold_carriers_only(conn: sqlite3.Connection, settings: Settings) -> None:
    message = {
        "timestamp": "2026-09-14T19:34:39Z",
        "event": "FSSSignalDiscovered",
        "StarSystem": "Paesia",
        "SystemAddress": 3657466647274,
        "StarPos": [12.0, 13.0, 14.0],
        "signals": [
            {
                "timestamp": "2026-09-14T19:34:39Z",
                "SignalName": "$MULTIPLAYER_SCENARIO79_TITLE;",
                "SignalType": "ResourceExtraction",
            },
            {
                "timestamp": "2026-09-14T19:34:39Z",
                "SignalName": "K7T-9XZ",
                "SignalType": "FleetCarrier",
                "IsStation": True,
            },
            {
                "timestamp": "2026-09-14T19:34:40Z",
                "SignalName": "Stronghold Carrier",
                "SignalType": "StationMegaShip",
                "IsStation": True,
            },
        ],
    }
    outcome = normalize_eddn(_msg(SCHEMA_FSS_SIGNALS, message), RECEIVED, settings, Deduper())
    assert outcome.kept and len(outcome.ops) == 2
    repo.apply_many(conn, outcome.ops)
    rows = conn.execute(
        "SELECT signal_class, star_system, last_seen_at FROM signal_sightings ORDER BY signal_class"
    ).fetchall()
    assert [tuple(r) for r in rows] == [
        ("res_hazardous", "Paesia", "2026-09-14T19:34:39Z"),
        ("stronghold_carrier", "Paesia", "2026-09-14T19:34:40Z"),
    ]


def test_commodity_messages_respect_watchlist_and_carriers(conn: sqlite3.Connection, settings: Settings) -> None:
    def commodity(**extra: Any) -> dict[str, Any]:
        base = {
            "timestamp": "2026-09-14T19:34:39Z",
            "systemName": "HIP 28122",
            "stationName": "Henry Terminal",
            "marketId": 3223,
            "commodities": [
                {
                    "name": "platinum",
                    "meanPrice": 55505,
                    "buyPrice": 0,
                    "stock": 0,
                    "stockBracket": 0,
                    "sellPrice": 57520,
                    "demand": 2742,
                    "demandBracket": 2,
                },
                {
                    "name": "beer",
                    "meanPrice": 190,
                    "buyPrice": 200,
                    "stock": 500,
                    "stockBracket": 3,
                    "sellPrice": 180,
                    "demand": 0,
                    "demandBracket": 0,
                },
            ],
            "horizons": True,
            "odyssey": True,
            "economies": [],
            "prohibited": [],
        }
        base.update(extra)
        return base

    deduper = Deduper()
    outcome = normalize_eddn(_msg(SCHEMA_COMMODITY, commodity()), RECEIVED, settings, deduper)
    assert outcome.kept and len(outcome.ops) == 2
    repo.apply_many(conn, outcome.ops)
    rows = conn.execute("SELECT commodity, sell_price, demand, gateway_at FROM market_observations").fetchall()
    assert [tuple(r) for r in rows] == [("platinum", 57520, 2742, "2026-09-14T19:34:44Z")]
    market = conn.execute("SELECT system_name, station_name, is_carrier FROM markets").fetchone()
    assert tuple(market) == ("HIP 28122", "Henry Terminal", 0)

    carrier = commodity(marketId=3224, stationName="K7T-9XZ", carrierDockingAccess="all")
    assert normalize_eddn(_msg(SCHEMA_COMMODITY, carrier), RECEIVED, settings, deduper).dropped == "carrier"
    assert normalize_eddn(_msg(SCHEMA_COMMODITY, commodity()), RECEIVED, settings, deduper).dropped == "duplicate"


def test_deduper_expires_old_keys() -> None:
    deduper = Deduper(ttl_seconds=10, max_items=100)
    assert not deduper.is_duplicate("a", now=0.0)
    assert deduper.is_duplicate("a", now=5.0)
    assert not deduper.is_duplicate("a", now=11.0)
    assert len(deduper) == 1
