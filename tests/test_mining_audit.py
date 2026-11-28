# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Synthetic market, fleet, cargo attribution and acquisition regression tests."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from emerit import candidates as engine
from emerit import catalog, loops, sheet, tracking, trials
from emerit.app import present
from emerit.collector import run_backfill
from emerit.config import Settings
from emerit.eddn.normalize import Deduper, normalize_eddn
from emerit.powerplay import stored_powers
from emerit.rules import load_rules
from emerit.storage import db, repo, schema
from tests.conftest import write_journal
from tests.test_candidates import NOW, _market, _ring, _site, _station, _system

RULES = load_rules()
ALD = "A. Lavigny-Duval"
POWER = "Arissa Lavigny-Duval"
BELT, MARKET_SYSTEM, JUNIPER = 7001, 7002, 9100000000091
QAFC = 3_700_099_001  # Synthetic ID within the squadron carrier range.


def _ev(stamp: str, event: str, **fields: Any) -> dict[str, Any]:
    return {"timestamp": stamp, "event": event, **fields}


def _jump(stamp: str, name: str, address: int, **fields: Any) -> dict[str, Any]:
    return _ev(stamp, "FSDJump", StarSystem=name, SystemAddress=address, StarPos=[0.0, 0.0, 0.0], **fields)


def _loadout(stamp: str, ship: str, ship_id: int, capacity: int, *items: str) -> dict[str, Any]:
    modules = [{"Slot": f"Slot{index}", "Item": item} for index, item in enumerate(items)]
    return _ev(stamp, "Loadout", Ship=ship, ShipID=ship_id, CargoCapacity=capacity, Modules=modules)


def _derive(settings: Settings, events: list[dict[str, Any]]) -> sqlite3.Connection:
    write_journal(settings.journal_dir, "Journal.2026-05-11T230000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    trials.rebuild(conn, settings, RULES)
    return conn


# --- 9. les LTD se minent au laser et à la salve -------------------------------------------------------------------


def test_low_temperature_diamonds_are_mined_at_the_laser_and_the_volley() -> None:
    """Both surface mining tools can extract diamonds in a compatible ring."""
    assert RULES.compatible("lowtemperaturediamond", "icy", frozenset({"laser"})) is True
    assert "lowtemperaturediamond" in RULES.entries(frozenset({"laser"}))
    # la salve et le laser coupent en surface : la méthode « laser » ; les charges sismiques ouvrent le cœur
    assert RULES.tool_methods("miningtoolv2_large") == frozenset({"laser"})
    assert RULES.tool_methods("laser_medium+abrasion_small+seismic") == frozenset({"laser", "abrasion", "core"})
    assert RULES.tool_methods("") == frozenset()


# --- 12. une tonne n'est minée que si elle sort d'un MiningRefined --------------------------------------------------


def _hold_events() -> list[dict[str, Any]]:
    here = {"ControllingPower": "Zemina Torval", "Powers": ["Zemina Torval", POWER], "PowerplayState": "Exploited"}
    dock = {"StationName": "Tern Anchorage", "StationType": "Outpost", "MarketID": 4_200_000_043}
    sell = {"MarketID": 4_200_000_043, "AvgPricePaid": 0}
    return [
        _ev("2026-05-11T23:00:00Z", "LoadGame", Commander="Test Pilot", FID="F1", Ship="LakonMiner", Credits=1, Loan=0),
        _ev("2026-05-11T23:00:01Z", "Powerplay", Power=ALD, Rank=40, Merits=1_000, TimePledged=1),
        _loadout("2026-05-11T23:00:02Z", "lakonminer", 61, 64, "hpt_miningtoolv2_fixed_large", "int_refinery_size4"),
        _jump(
            "2026-05-11T23:01:00Z",
            "Ceinture",
            BELT,
            ControllingPower="Zemina Torval",
            Powers=["Zemina Torval"],
            PowerplayState="Fortified",
        ),  # fmt: skip
        *(_ev("2026-05-11T23:10:00Z", "MiningRefined", Type="$gold_name;") for _ in range(3)),
        _jump("2026-05-12T00:20:00Z", "Citrine Passage", MARKET_SYSTEM, **here),
        # des pirates abattus lâchent de l'argent et de l'or volés : ramassés, pas raffinés
        _ev("2026-05-12T00:25:00Z", "CollectCargo", Type="silver", Stolen=True),
        _ev("2026-05-12T00:25:10Z", "CollectCargo", Type="gold", Stolen=True),
        _ev("2026-05-12T00:30:00Z", "Docked", StarSystem="Citrine Passage", SystemAddress=MARKET_SYSTEM, **dock),
        _ev(
            "2026-05-12T00:33:16Z",
            "MarketSell",
            Type="silver",
            Count=1,
            SellPrice=27_000,
            TotalSale=27_000,
            StolenGoods=True,
            BlackMarket=True,
            **sell,
        ),  # fmt: skip
        # l'or raffiné à la ceinture se vend avec l'or ramassé : trois tonnes raffinées en soute, la vente est minée
        _ev("2026-05-12T00:34:21Z", "MarketSell", Type="gold", Count=4, SellPrice=40_000, TotalSale=160_000, **sell),
        _ev("2026-05-12T00:36:00Z", "Cargo", Vessel="Ship", Count=0, Inventory=[]),
        # la soute est vide : de l'or ramassé ensuite et vendu n'est pas du minerai
        _ev("2026-05-12T00:40:00Z", "Undocked", StationName="Tern Anchorage", MarketID=4_200_000_043),
        _ev("2026-05-12T00:45:00Z", "CollectCargo", Type="gold", Stolen=False),
        _ev("2026-05-12T00:50:00Z", "Docked", StarSystem="Citrine Passage", SystemAddress=MARKET_SYSTEM, **dock),
        _ev("2026-05-12T00:51:00Z", "MarketSell", Type="gold", Count=1, SellPrice=40_000, TotalSale=40_000, **sell),
        _ev("2026-05-12T00:52:00Z", "Undocked", StationName="Tern Anchorage", MarketID=4_200_000_043),
        # deux jours plus tard, de l'or raffiné à la ceinture, gardé en soute plus de 24 h, reste du minerai d'ailleurs
        _jump(
            "2026-05-14T10:00:00Z",
            "Ceinture",
            BELT,
            ControllingPower="Zemina Torval",
            Powers=["Zemina Torval"],
            PowerplayState="Fortified",
        ),  # fmt: skip
        _ev("2026-05-14T10:10:00Z", "MiningRefined", Type="$gold_name;"),
        _jump("2026-05-15T20:00:00Z", "Citrine Passage", MARKET_SYSTEM, **here),
        _ev("2026-05-15T20:05:00Z", "Docked", StarSystem="Citrine Passage", SystemAddress=MARKET_SYSTEM, **dock),
        _ev("2026-05-15T20:06:00Z", "MarketSell", Type="gold", Count=1, SellPrice=40_000, TotalSale=40_000, **sell),
        _ev("2026-05-15T20:10:00Z", "Shutdown"),
    ]


def test_a_ton_is_mined_only_when_it_comes_out_of_the_refinery(settings: Settings) -> None:
    """Mixed bought, scooped and refined inventory must retain its distinct origins."""
    conn = _derive(settings, _hold_events())
    try:
        rows = [
            dict(row)
            for row in conn.execute(
                "SELECT sold_at, commodity, tons, mined, session_id, mined_system_address, mined_here, expected_merits"
                " FROM sales ORDER BY sold_at"
            )
        ]
    finally:
        conn.close()
    stolen, mixed, collected, kept = rows
    assert stolen["commodity"] == "silver" and stolen["mined"] == 0 and stolen["expected_merits"] is None
    assert mixed["mined"] == 1 and mixed["mined_system_address"] == BELT and mixed["mined_here"] == 0
    assert mixed["session_id"] is not None and mixed["expected_merits"] is not None
    assert collected["mined"] == 0 and collected["mined_system_address"] is None
    # vendu 34 h après son raffinage : minerai de la ceinture, sans session attribuée (fenêtre de 24 h)
    assert kept["mined"] == 1 and kept["session_id"] is None and kept["mined_system_address"] == BELT


# --- 11. les porte-vaisseaux d'escadron sur EDDN ---------------------------------------------------------------------


def test_a_squadron_carrier_market_is_told_by_its_tag_and_its_market_id() -> None:
    """A squadron carrier market is told by its tag and its market id."""
    assert catalog.is_squadron_carrier_market(QAFC, "QAFC")
    assert catalog.is_squadron_carrier_market(3_700_099_002, "QRIG") and catalog.is_squadron_carrier_market(
        3_716_263_168, "K0DE"
    )
    assert not catalog.is_squadron_carrier_market(128_000_045, "XA04")
    assert not catalog.is_squadron_carrier_market(4_210_000_044, "2025")
    # la tranche des vraies bases au sol commence à 3 789 600 000 ; un nom qui n'est pas une étiquette n'en est pas
    assert not catalog.is_squadron_carrier_market(3_789_600_000, "ABCD")
    assert not catalog.is_squadron_carrier_market(QAFC, "Qafc") and not catalog.is_squadron_carrier_market(QAFC, None)
    assert catalog.classify_station("FleetCarrier", "QAFC") == (True, False)  # le jeu l'écrit `FleetCarrier`
    assert catalog.classify_station(None, "QAFC", market_id=QAFC) == (True, False)  # jamais un carrier forteresse
    assert catalog.classify_station("Orbis", "XA04", market_id=128_000_045) == (False, False)


def _commodity(market_id: int, station: str, **extra: Any) -> dict[str, Any]:
    message = {
        "systemName": "Juniper Reach",
        "stationName": station,
        "marketId": market_id,
        "timestamp": "2026-06-04T21:00:00Z",
        "commodities": [
            {
                "name": "lowtemperaturediamond",
                "meanPrice": 140_000,
                "buyPrice": 0,
                "stock": 0,
                "stockBracket": 0,
                "sellPrice": 180_000,
                "demand": 300,
                "demandBracket": 2,
            },  # fmt: skip
        ],
        **extra,
    }
    return {
        "$schemaRef": "https://eddn.edcd.io/schemas/commodity/3",
        "header": {
            "uploaderID": "u",
            "softwareName": "s",
            "softwareVersion": "1",
            "gatewayTimestamp": message["timestamp"],
        },
        "message": message,
    }


def test_eddn_drops_the_squadron_carrier_markets_and_keeps_the_real_stations(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    """Eddn drops the squadron carrier markets and keeps the real stations."""
    received = datetime(2026, 6, 4, 21, 0, 5, tzinfo=UTC)
    deduper = Deduper()
    assert normalize_eddn(_commodity(QAFC, "QAFC"), received, settings, deduper).dropped == "carrier"
    typed = _commodity(3_700_099_002, "QRIG", stationType="SquadronCarrier")
    assert normalize_eddn(typed, received, settings, deduper).dropped == "carrier"
    real = normalize_eddn(_commodity(128_000_045, "XA04"), received, settings, deduper)
    assert real.kept
    keep = Settings(**{**{f: getattr(settings, f) for f in settings.__slots__}, "keep_carrier_markets": True})
    kept = normalize_eddn(_commodity(QAFC, "QAFC", timestamp="2026-06-04T21:01:00Z"), received, keep, Deduper())
    repo.apply_many(conn, [*real.ops, *kept.ops])
    flags = dict(conn.execute("SELECT station_name, is_carrier FROM markets").fetchall())
    assert flags == {"XA04": 0, "QAFC": 1}


def test_migration_39_marks_the_squadron_carriers_once(tmp_path: Path) -> None:
    """Migration 39 marks the squadron carriers once."""
    conn = db.connect(tmp_path / "v38.sqlite3")
    schema.initialize(conn)
    conn.execute("PRAGMA user_version = 38")
    markets = [
        (QAFC, "Juniper Reach", "QAFC"),
        (3_700_099_002, "Willow Reach", "QRIG"),
        (128_000_045, "Citrine", "XA04"),
        (4_210_000_044, "Hazel Reach", "2025"),
        (3_789_600_000, "Copper Reef", "Lark Vista"),
    ]
    conn.executemany(
        "INSERT INTO markets (market_id, system_name, station_name, is_carrier, first_seen_at, last_seen_at,"
        " last_source) VALUES (?, ?, ?, 0, '2026-06-04T21:00:00Z', '2026-06-04T21:00:00Z', 'eddn')",
        markets,
    )
    conn.execute(
        "INSERT INTO stations (market_id, system_address, star_system, station_name, station_type, first_seen_at,"
        " last_seen_at, last_source) VALUES (128000045, 1, 'Citrine', 'XA04', 'Orbis', 'x', 'x', 'eddn')"
    )
    schema.initialize(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION >= 39
    flags = dict(conn.execute("SELECT station_name, is_carrier FROM markets").fetchall())
    assert flags == {"QAFC": 1, "QRIG": 1, "XA04": 0, "2025": 0, "Lark Vista": 0}
    assert tuple(conn.execute("SELECT is_carrier, is_stronghold_carrier FROM stations").fetchone()) == (0, 0)
    schema.migrate_v39(conn)  # rejouée : rien ne bouge
    assert dict(conn.execute("SELECT station_name, is_carrier FROM markets").fetchall()) == flags
    conn.close()


# --- 10. le vaisseau de minage et le vaisseau du transport -----------------------------------------------------------


def _fleet_events() -> list[dict[str, Any]]:
    """Alternate a hauler, a volley-equipped miner, a passenger ship and a combat ship."""
    stronghold = {"ControllingPower": POWER, "Powers": [POWER], "PowerplayState": "Stronghold"}
    return [
        _ev(
            "2026-06-02T21:00:00Z",
            "LoadGame",
            Commander="Test Pilot",
            FID="F1",
            Ship="Type8",
            Ship_Localised="Type-8 Transporter",
            ShipID=72,
            Credits=1,
            Loan=0,
        ),  # fmt: skip
        _loadout("2026-06-02T21:00:05Z", "type8", 72, 308),
        _jump("2026-06-02T21:10:00Z", "Quartz Haven", 9001, **stronghold),
        _ev("2026-06-02T21:20:00Z", "PowerplayDeliver", Power=ALD, Type="powerplay_report", Count=308),
        _ev(
            "2026-06-03T06:00:00Z",
            "LoadGame",
            Commander="Test Pilot",
            FID="F1",
            Ship="LakonMiner",
            Ship_Localised="Type-11 Prospector",
            ShipID=61,
            Credits=1,
            Loan=0,
        ),  # fmt: skip
        _loadout("2026-06-03T06:00:05Z", "lakonminer", 61, 202, "hpt_miningtoolv2_fixed_large", "int_refinery_size4"),
        _ev(
            "2026-06-04T18:20:00Z",
            "LoadGame",
            Commander="Test Pilot",
            FID="F1",
            Ship="MediumTransport01",
            Ship_Localised="Lynx Highliner",
            ShipID=33,
            Credits=1,
            Loan=0,
        ),  # fmt: skip
        _loadout("2026-06-04T18:20:03Z", "mediumtransport01", 33, 0),
        _ev(
            "2026-06-04T18:40:00Z",
            "LoadGame",
            Commander="Test Pilot",
            FID="F1",
            Ship="Anaconda",
            ShipID=46,
            Credits=1,
            Loan=0,
        ),  # fmt: skip
        _loadout("2026-06-04T18:40:02Z", "anaconda", 46, 64, "hpt_pulselaser_gimbal_large"),
        _ev("2026-06-04T23:00:00Z", "Shutdown"),
    ]


def test_the_fleet_names_the_mining_ship_and_the_transport_ship(settings: Settings) -> None:
    """Le minage ne prend plus le vaisseau courant (l'Anaconda de chasse, 64 t) mais le dernier Loadout équipé d'un
    outil de minage ; le transport, le vaisseau de ta dernière livraison Powerplay, plus le Lynx Highliner sans soute
    d'une Opération. Un réglage de soute n'est jamais remplacé : l'écart se dit."""
    conn = _derive(settings, _fleet_events())
    try:
        fleet = repo.fleet(conn)
        assert (fleet.current.key, fleet.current.name, fleet.current.capacity) == ("anaconda", "Anaconda", 64)
        assert (fleet.mining.name, fleet.mining.capacity, fleet.mining.tools) == (
            "Type-11 Prospector",
            202,
            "miningtoolv2_large",
        )
        assert (fleet.transport.name, fleet.transport.capacity, fleet.transport_rule) == (
            "Type-8 Transporter",
            308,
            "delivery",
        )
        assert repo.mining_capacity(conn, fleet) == (202, "minage")
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, repo.MINING_CAPACITY_META_KEY, "192")
        conn.execute("COMMIT")
        assert repo.mining_capacity(conn, fleet) == (192, "réglage")  # ton réglage reste celui du calcul
        ctx = loops.LoopContext.load(conn, power=POWER, required_pad="M", max_age_hours=720.0, now=NOW, ships=fleet)
        assert ctx.capacity == 308
        assert ctx.hold_text() == "soute de 308 t (Type-8 Transporter, le vaisseau de ta dernière livraison Powerplay)"
    finally:
        conn.close()


def test_without_a_delivery_the_transport_takes_a_ship_with_a_hold(settings: Settings) -> None:
    """Sans livraison Powerplay, le vaisseau courant s'il a une soute ; dans un Lynx Highliner sans soute, le dernier
    vaisseau qui en avait une."""
    events = [e for e in _fleet_events() if e["event"] != "PowerplayDeliver" and e["timestamp"] < "2026-06-04T18:40"]
    conn = _derive(settings, [*events, _ev("2026-06-04T23:00:00Z", "Shutdown")])
    try:
        fleet = repo.fleet(conn)
        assert fleet.current.key == "mediumtransport01" and fleet.current.capacity == 0
        assert (fleet.transport.key, fleet.transport_rule) == ("lakonminer", "hold")
    finally:
        conn.close()


def test_the_gap_between_your_setting_and_your_mining_ship_is_said() -> None:
    """The gap between your setting and your mining ship is said."""
    ship = {
        "name": "Type-11 Prospector",
        "capacity": 202,
        "tools": "miningtoolv2_large",
        "methods": ["laser"],
        "at": "2026-06-04T17:54:46Z",
    }
    evidence = {"mining_ship": ship, "mining_capacity": 192, "capacity_source": "réglage", "mining_methods": ["laser"]}
    text = sheet.plain(sheet.mining_ship_text(evidence))
    assert text.startswith("Soute de minage réglée à 192 t, ton dernier vaisseau de minage (Type-11 Prospector, salve")
    assert "en emporte 202." in text and "Ton réglage reste celui du calcul" in text
    unset = sheet.plain(sheet.mining_ship_text({**evidence, "mining_capacity": 202, "capacity_source": "minage"}))
    assert unset.startswith("Soute de 202 t de ton dernier vaisseau de minage (Type-11 Prospector")
    # le cœur coché, que la salve ne permet pas
    core = sheet.plain(
        sheet.mining_ship_text({**evidence, "mining_capacity": 202, "mining_methods": ["laser", "core"]})
    )
    assert core.startswith("Cœur réglé(s), que l'outillage de ce vaisseau ne permet pas")
    assert sheet.mining_ship_text({**evidence, "mining_capacity": 202}) is None  # réglage égal : rien à dire
    warning = present.mining_ship_warning(
        activities=frozenset({"sell_mined_resources"}), methods=frozenset({"laser"}), capacity=192, ship=ship
    )
    assert warning == "⚠ soute réglée à 192 t : ton dernier vaisseau de minage (Type-11 Prospector) en emporte 202"
    assert not present.mining_ship_warning(
        activities=frozenset({"bounty_hunting"}), methods=frozenset({"laser"}), capacity=192, ship=ship
    )
    summary = present.profile_summary(
        power=POWER,
        activities=frozenset({"sell_mined_resources"}),
        methods=frozenset({"laser"}),
        capacity=None,
        pad="M",
        reference=None,
        mining_ship=ship,
    )
    assert "soute 202 t (Type-11 Prospector)" in summary


# --- 13. un saut en charge par vaisseau --------------------------------------------------------------------------


def test_an_estimated_loop_jumps_as_far_as_its_ship_does_laden() -> None:
    """An estimated loop jumps as far as its ship does laden."""
    measures = loops.LoopMeasures(
        jump_seconds=(46.0, 8),
        stop_seconds=(324.0, 4),
        jump_ranges={"lakonminer": 28.836, "type8": 20.116},
        ship_names={"lakonminer": "Type-11 Prospector", "type8": "Type-8 Transporter"},
    )
    origin = loops.Place(1, "Quartz Haven", (0.0, 0.0, 0.0), "Stronghold")
    target = loops.Target(loops.Place(2, "Juniper Reach", (28.0, 0.0, 0.0), "Unoccupied"), "acquisition")
    eight = loops._estimated_route(origin, 28.0, target, measures, "type8")
    eleven = loops._estimated_route(origin, 28.0, target, measures, "lakonminer")
    assert "2 saut(s) par trajet" in eight.text and "20,1 AL au plus en charge, Type-8 Transporter" in eight.text
    assert "1 saut(s) par trajet" in eleven.text and eleven.seconds < eight.seconds
    other = loops._estimated_route(origin, 28.0, target, measures, "anaconda")
    # un vaisseau sans nom relu prend celui de la table des noms, jamais la clé brute (« anaconda »)
    assert "mesuré sur Type-8 Transporter faute de mesure pour Anaconda" in other.text


# --- Destinations et écran Stratégie : acquisition seulement là où ta puissance figure ----------------------------


def test_an_unoccupied_system_out_of_your_power_s_reach_is_not_an_acquisition(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    """An unoccupied system out of your power s reach is not an acquisition."""
    _system(conn, 8001, "Pegasi", None, "Unoccupied")
    _ring(conn, 8001, "Pegasi", 5, "Pegasi 2", [("Pegasi 2 A Ring", "eRingClass_Metalic")])
    _site(conn, 8001, "Pegasi", "2 A Ring", "Hazardous")
    _station(conn, 80011, 8001, "Pegasi Port", "L")
    _market(conn, 80011, "platinum", 60_000, 3_000, 2)
    conn.execute("UPDATE systems SET powers = ? WHERE system_address = 8001", (json.dumps(["Pranav Antal"]),))
    out = engine.evaluate_one(conn, 8001, "Pegasi", settings, RULES, now=NOW)
    assert out.pp_activity is None and out.status == "exclu"
    assert out.evidence["exclusion"].startswith("Inoccupé hors de portée de ta puissance")  # le terme du client
    conn.execute("UPDATE systems SET powers = ? WHERE system_address = 8001", (json.dumps(["Pranav Antal", POWER]),))
    assert engine.evaluate_one(conn, 8001, "Pegasi", settings, RULES, now=NOW).pp_activity == "acquisition"
    # l'écran Stratégie : la même règle (`tracking.side`)
    hostile = RULES.hostile_states
    assert tracking.side(POWER, None, "Unoccupied", hostile, ["Pranav Antal"]) is None
    assert tracking.side(POWER, None, "Unoccupied", hostile, ["Pranav Antal", POWER]) == "acquisition"
    assert tracking.side(POWER, None, "Unoccupied", hostile) == "acquisition"  # rien de connu : rien ne l'exclut
    # ce que la table garde : la liste et la progression d'acquisition ; vide, elle ne dit rien
    assert stored_powers('["Pranav Antal"]', None) == frozenset({"Pranav Antal"})
    assert stored_powers(None, '[{"Power": "A. Lavigny-Duval", "ConflictProgress": 0.2}]') == frozenset({POWER})
    assert stored_powers("[]", None) is None and stored_powers(None, None) is None


# --- la loi exacte des primes n'apparie pas un agent de puissance ----------------------------------------------------


def test_the_exact_bounty_law_never_pays_a_power_agent(settings: Settings) -> None:
    """Un agent de Zemina Torval abattu il y a dix secondes, resté sans mérite : sa récompense de 26 050 cr tombe pile
    sur la loi d'acquisition (floor(26 050 ÷ 2 605) = 10, sans escadron), mais un agent ne suit pas la loi des primes ;
    seule la prime d'un pirate, dans la fenêtre de 20 s, peut prendre ces 10 mérites. Avant, la boucle de la loi exacte
    n'écartait que les agents des 6 dernières secondes, et celui-ci les prenait."""
    unoccupied = {"Powers": [POWER, "Zemina Torval"], "PowerplayState": "Unoccupied"}
    events = [
        _ev("2026-06-04T19:05:00Z", "LoadGame", Commander="Test Pilot", FID="F1", Ship="Anaconda", Credits=1, Loan=0),
        _ev("2026-06-04T19:05:01Z", "Powerplay", Power=ALD, Rank=20, Merits=1_000, TimePledged=1),
        _jump("2026-06-04T19:07:00Z", "Juniper Reach", JUNIPER, **unoccupied),
        _ev(
            "2026-06-04T21:00:00Z",
            "Bounty",
            Rewards=[{"Faction": "Sirius", "Reward": 27_000}],
            Target="Python",
            TotalReward=27_000,
            VictimFaction="Zemina Torval",
        ),  # fmt: skip
        _ev("2026-06-04T21:00:10Z", "PowerplayMerits", Power=ALD, MeritsGained=10, TotalMerits=1_010),
        _ev("2026-06-04T21:10:00Z", "Shutdown"),
    ]
    write_journal(settings.journal_dir, "Journal.2026-06-04T190500.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, RULES)
        assert conn.execute("SELECT merits FROM bounties").fetchone()[0] is None
    finally:
        conn.close()


def test_fleet_retains_old_mining_and_delivery_identity_but_skips_obsolete_decoding(settings, monkeypatch):
    events = [
        _loadout("2026-06-04T10:00:00Z", "other", 9, 80),
        *(_loadout(f"2026-06-04T10:{minute:02}:00Z", "other", 9, 80) for minute in range(1, 20)),
        _loadout("2026-06-04T11:00:00Z", "miner", 1, 40, "hpt_miningtoolv2_fixed_large"),
        _ev("2026-06-04T11:30:00Z", "PowerplayDeliver"),
        _loadout("2026-06-04T12:00:00Z", "miner", 1, 0),
        *(_loadout(f"2026-06-04T12:{minute:02}:00Z", "miner", 1, 0) for minute in range(1, 20)),
        _loadout("2026-06-04T13:00:00Z", "current", 0, 0),
    ]
    conn = _derive(settings, events)
    original = repo._ship
    decoded = []

    def count(row, names):
        decoded.append(True)
        return original(row, names)

    monkeypatch.setattr(repo, "_ship", count)
    try:
        fleet = repo.fleet(conn)
        assert fleet.current.ship_id == 0
        assert fleet.mining.ship_id == 1 and fleet.mining.capacity == 40 and fleet.mining.tools
        assert fleet.transport.ship_id == 9 and fleet.transport_rule == "hold"
        assert len(decoded) < len(events) - 2
    finally:
        conn.close()


def test_fleet_still_refuses_malformed_old_loadout(settings):
    conn = _derive(
        settings,
        [
            _loadout("2026-06-04T11:00:00Z", "miner", 1, 40),
            _loadout("2026-06-04T12:00:00Z", "miner", 1, 40, "hpt_miningtoolv2_fixed_large"),
        ],
    )
    try:
        row = conn.execute("SELECT event_id FROM journal_events WHERE event = 'Loadout' ORDER BY timestamp").fetchone()
        for payload in (
            "{broken",
            json.dumps({"Ship": "miner", "ShipID": 1, "Modules": ["not JSON"]}),
            json.dumps({"Modules": [{"Item": "\ud800"}]}),
            json.dumps({"Ship": "miner", "ShipID": 1, "CargoCapacity": "\ud800"}),
            b'{"Ship":"miner","ShipID":1,"Modules":[{"Item":"\xff"}]}',
        ):
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("UPDATE journal_events SET payload = CAST(? AS TEXT) WHERE event_id = ?", (payload, row[0]))
            conn.commit()
            with pytest.raises(sqlite3.OperationalError, match="malformed JSON|decode"):
                repo.fleet(conn)
            assert not conn.in_transaction
    finally:
        conn.close()


def test_fleet_uses_all_cutting_families_and_the_latest_hold_of_the_delivering_hull(settings):
    old, delivery, now = ("2026-06-04T10:00:00Z", "2026-06-04T11:00:00Z", "2026-06-04T12:00:00Z")
    conn = _derive(
        settings,
        [
            _loadout(old, "other", 1, 30),
            _loadout(delivery, "hauler", 2, 70),
            {**_loadout(delivery, "delivery", 3, 90), "ShipID": 1.0},
            _ev(delivery, "PowerplayDeliver"),
            {**_loadout(now, "delivery", 3, 120), "ShipID": 1.0},
            _loadout(now, "other", 1, 65),
            _loadout(now, "current", 4, 25),
        ],
    )
    try:
        row = conn.execute("SELECT MAX(event_id) FROM journal_events WHERE event='Loadout'").fetchone()
        for tool, _family in catalog.MINING_TOOL_FAMILIES:
            item = f"hpt_{tool}_fixed_medium"
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE journal_events SET payload=? WHERE event_id=?",
                (json.dumps(_loadout(now, "current", 4, 25, item)), row[0]),
            )
            found = repo.fleet(conn)
            assert conn.in_transaction and found.mining == found.current
            assert found.mining.tools == catalog.mining_tool_signature([item])
            assert (found.transport.key, found.transport.ship_id, found.transport.capacity) == ("delivery", None, 120)
            assert found.transport_rule == "delivery"
            conn.rollback()
        assert repo.fleet(conn).mining is None
    finally:
        conn.close()


def test_fleet_finishes_one_snapshot_when_an_older_ship_changes_during_the_read(settings, monkeypatch):
    earlier = _loadout("2026-06-04T10:00:00Z", "hauler", 1, 80)
    current = _loadout("2026-06-04T12:00:00Z", "miner", 2, 40, "hpt_mininglaser_fixed_small")
    conn = _derive(settings, [earlier, _ev("2026-06-04T11:00:00Z", "PowerplayDeliver"), current])
    writer = db.connect(settings.db_path)
    original = repo._ship
    try:

        def change_after_newest(row, names):
            monkeypatch.setattr(repo, "_ship", original)
            writer.execute("BEGIN IMMEDIATE")
            writer.execute(
                "UPDATE journal_events SET payload=? WHERE event='Loadout' AND timestamp=?",
                (json.dumps({**earlier, "CargoCapacity": 160}), earlier["timestamp"]),
            )
            writer.commit()
            return original(row, names)

        monkeypatch.setattr(repo, "_ship", change_after_newest)
        first = repo.fleet(conn)
        second = repo.fleet(conn)
        assert first.transport_rule == second.transport_rule == "delivery"
        assert (first.transport.capacity, second.transport.capacity) == (80, 160)
    finally:
        writer.close()
        conn.close()
