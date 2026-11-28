# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
import json
import sqlite3

from emerit.config import Settings
from emerit.observations import ops_from_journal_event, pp_observation_from_event
from emerit.storage import repo
from tests.conftest import sample_events


def _apply(conn: sqlite3.Connection, ops) -> None:
    repo.apply_many(conn, ops)


def test_location_with_powerplay_produces_system_and_observation(conn: sqlite3.Connection, settings: Settings) -> None:
    location = sample_events()[2]
    ops = ops_from_journal_event(location, source="journal", gateway_at=None, settings=settings, enforce_scope=False)
    assert [fn.__name__ for fn, _ in ops] == ["upsert_system", "record_pp_observation"]
    _apply(conn, ops)
    row = conn.execute(
        "SELECT name, x, controlling_power, powerplay_state, powers, reinforcement FROM systems"
    ).fetchone()
    assert tuple(row) == ("Test Alpha", 10.0, "Arissa Lavigny-Duval", "Exploited", '["Arissa Lavigny-Duval"]', 100)


def test_unoccupied_system_keeps_conflict_progress(conn: sqlite3.Connection, settings: Settings) -> None:
    jump = sample_events()[4]
    observation = pp_observation_from_event(jump, source="eddn", gateway_at="2026-09-14T18:01:02Z")
    assert observation is not None
    assert observation.controlling_power is None and observation.powerplay_state == "Unoccupied"
    assert observation.conflict_progress == [
        {"Power": "Li Yong-Rui", "ConflictProgress": 0.4},
        {"Power": "Aisling Duval", "ConflictProgress": 0.1},
    ]
    _apply(conn, ops_from_journal_event(jump, source="eddn", gateway_at=None, settings=settings, enforce_scope=True))
    stored = conn.execute("SELECT conflict_progress, pp_source FROM systems WHERE system_address = 1002").fetchone()
    assert json.loads(stored["conflict_progress"])[0]["Power"] == "Li Yong-Rui" and stored["pp_source"] == "eddn"


def test_docked_station_signals_and_rings(conn: sqlite3.Connection, settings: Settings) -> None:
    for event in sample_events():
        _apply(
            conn,
            ops_from_journal_event(event, source="journal", gateway_at=None, settings=settings, enforce_scope=False),
        )
    station = conn.execute(
        "SELECT station_name, landing_pads, dist_from_star_ls, is_stronghold_carrier FROM stations"
    ).fetchone()
    assert station["station_name"] == "Test Terminal" and json.loads(station["landing_pads"]) == {
        "Small": 2,
        "Medium": 1,
        "Large": 0,
    }
    assert station["dist_from_star_ls"] == 38.2 and station["is_stronghold_carrier"] == 0
    classes = sorted(r[0] for r in conn.execute("SELECT signal_class FROM signal_sightings").fetchall())
    assert classes == ["res_hazardous", "stronghold_carrier"]
    rings = conn.execute("SELECT body_name, reserve_level, rings FROM body_rings").fetchone()
    assert rings["body_name"] == "Test Beta 2" and rings["reserve_level"] == "PristineResources"
    assert json.loads(rings["rings"])[0]["class"] == "eRingClass_Metalic"
    hotspots = conn.execute("SELECT signals FROM ring_signals WHERE body_id = 8").fetchone()
    assert json.loads(hotspots["signals"]) == {"platinum": 2}


def test_stronghold_carrier_docking_is_flagged(conn: sqlite3.Connection, settings: Settings) -> None:
    docked = {
        "timestamp": "2026-09-14T18:00:00Z",
        "event": "Docked",
        "StationName": "Porte-vaisseaux de forteresse",
        "StationType": "SurfaceStation",
        "MarketID": 777,
        "StarSystem": "Paesia",
        "SystemAddress": 3657466647274,
        "StarPos": [1.0, 2.0, 3.0],
    }
    _apply(conn, ops_from_journal_event(docked, source="eddn", gateway_at=None, settings=settings, enforce_scope=True))
    row = conn.execute("SELECT is_stronghold_carrier, is_carrier FROM stations WHERE market_id = 777").fetchone()
    assert tuple(row) == (1, 0)


def test_scope_filter_only_applies_to_eddn(settings: Settings) -> None:
    far = dict(sample_events()[4])
    far.pop("PowerplayState")
    far.pop("PowerplayConflictProgress")
    far["StarPos"] = [5000.0, 0.0, 0.0]
    assert ops_from_journal_event(far, source="eddn", gateway_at=None, settings=settings, enforce_scope=True) == []
    assert ops_from_journal_event(far, source="journal", gateway_at=None, settings=settings, enforce_scope=False) != []


def test_fleet_carrier_dockings_are_ignored(settings: Settings) -> None:
    docked = {
        "timestamp": "2026-09-14T18:00:00Z",
        "event": "Docked",
        "StationName": "K7T-9XZ",
        "StationType": "FleetCarrier",
        "MarketID": 3700000000,
        "StarSystem": "Test",
        "SystemAddress": 1,
    }
    assert (
        ops_from_journal_event(docked, source="journal", gateway_at=None, settings=settings, enforce_scope=False) == []
    )


def test_landable_bodies_and_planetary_mining_locations(conn: sqlite3.Connection, settings: Settings) -> None:
    scan = {
        "timestamp": "2026-09-15T10:00:00Z",
        "event": "Scan",
        "ScanType": "Detailed",
        "BodyName": "Ega 2 a",
        "BodyID": 12,
        "StarSystem": "Ega",
        "SystemAddress": 1234,
        "PlanetClass": "Rocky body",
        "Landable": True,
        "SurfaceGravity": 3.04,
        "DistanceFromArrivalLS": 812.5,
    }
    signals = {
        "timestamp": "2026-09-15T10:01:00Z",
        "event": "FSSBodySignals",
        "BodyName": "Ega 2 a",
        "BodyID": 12,
        "StarSystem": "Ega",
        "SystemAddress": 1234,
        "Signals": [
            {"Type": "$SAA_SignalType_Biological;", "Type_Localised": "Biologique", "Count": 2},
            {"Type": "$PlanetaryMiningLocation_Name;", "Type_Localised": "Emplacement d'extraction", "Count": 3},
        ],
    }
    giant = {
        "timestamp": "2026-09-15T10:02:00Z",
        "event": "Scan",
        "ScanType": "Detailed",
        "BodyName": "Ega 3",
        "BodyID": 20,
        "StarSystem": "Ega",
        "SystemAddress": 1234,
        "PlanetClass": "Sudarsky class I gas giant",
        "Landable": False,
        "SurfaceGravity": 24.0,
        "DistanceFromArrivalLS": 2000.0,
    }
    for event in (scan, signals, giant):
        _apply(
            conn,
            ops_from_journal_event(event, source="journal", gateway_at=None, settings=settings, enforce_scope=False),
        )
    body = conn.execute("SELECT * FROM bodies WHERE body_id = 12").fetchone()
    assert body["body_class"] == "rocky" and body["landable"] == 1 and body["mining_locations"] == 3
    assert body["gravity"] == 0.31 and body["distance_ls"] == 812.5 and body["star_system"] == "Ega"
    assert body["observed_at"] == "2026-09-15T10:01:00Z" and body["planet_class"] == "Rocky body"
    other = conn.execute("SELECT body_class, landable, mining_locations FROM bodies WHERE body_id = 20").fetchone()
    assert other["body_class"] is None and other["landable"] == 0 and other["mining_locations"] is None
    assert [r["body_id"] for r in repo.landable_bodies(conn, 1234)] == [12]


def test_population_and_penalties_are_stored(conn: sqlite3.Connection, settings: Settings) -> None:
    jump = {
        "timestamp": "2026-09-15T11:00:00Z",
        "event": "FSDJump",
        "StarSystem": "Popular",
        "SystemAddress": 4321,
        "StarPos": [1.0, 2.0, 3.0],
        "Population": 4685476,
    }
    _apply(
        conn, ops_from_journal_event(jump, source="journal", gateway_at=None, settings=settings, enforce_scope=False)
    )
    assert conn.execute("SELECT population FROM systems WHERE system_address = 4321").fetchone()[0] == 4685476
    later = dict(jump, timestamp="2026-09-16T11:00:00Z")
    later.pop("Population")
    _apply(
        conn, ops_from_journal_event(later, source="journal", gateway_at=None, settings=settings, enforce_scope=False)
    )
    assert conn.execute("SELECT population FROM systems WHERE system_address = 4321").fetchone()[0] == 4685476
    repo.set_system_penalties(conn, 4321, "Popular", "high", "standard", 2958, "2026-09-15T12:00:00Z", "vu au panneau")
    row = repo.system_penalties(conn, 4321)
    assert row["ssp"] == "high" and row["bfp"] == "standard" and row["cycle_id"] == 2958
    assert set(repo.all_system_penalties(conn)) == {4321}
    repo.set_system_penalties(conn, 4321, "Popular", None, None, 2958, "2026-09-15T12:00:00Z")
    assert repo.system_penalties(conn, 4321) is None


def test_faction_state_and_economy_from_jump_and_docking(conn: sqlite3.Connection, settings: Settings) -> None:
    jump = {
        "timestamp": "2026-09-15T11:00:00Z",
        "event": "FSDJump",
        "StarSystem": "Boomtown",
        "SystemAddress": 5555,
        "StarPos": [1.0, 2.0, 3.0],
        "SystemEconomy": "$economy_Extraction;",
        "SystemSecondEconomy": "$economy_Refinery;",
        "SystemSecurity": "$SYSTEM_SECURITY_medium;",
        "SystemAllegiance": "Federation",
        "SystemGovernment": "$government_Corporate;",
        "SystemFaction": {"Name": "Miners Guild", "FactionState": "Boom"},
        "Factions": [
            {"Name": "Others", "FactionState": "None"},
            {
                "Name": "Miners Guild",
                "FactionState": "Boom",
                "ActiveStates": [{"State": "Boom"}, {"State": "CivilLiberty"}],
                "PendingStates": [{"State": "Expansion", "Trend": 0}],
            },
        ],
    }
    _apply(
        conn, ops_from_journal_event(jump, source="journal", gateway_at=None, settings=settings, enforce_scope=False)
    )
    row = conn.execute(
        "SELECT controlling_faction, faction_state, faction_states, economy FROM systems WHERE system_address = 5555"
    ).fetchone()
    assert tuple(row) == ("Miners Guild", "Boom", '["Boom","CivilLiberty"]', "Extraction")
    details = conn.execute(
        "SELECT security, allegiance, government, secondary_economy, faction_pending_states FROM systems"
        " WHERE system_address = 5555"
    ).fetchone()
    assert tuple(details) == ("medium", "Federation", "Corporate", "Refinery", '["Expansion"]')
    older = dict(jump, timestamp="2026-09-10T11:00:00Z", SystemFaction={"Name": "Miners Guild", "FactionState": "Bust"})
    _apply(
        conn, ops_from_journal_event(older, source="journal", gateway_at=None, settings=settings, enforce_scope=False)
    )
    assert conn.execute("SELECT faction_state FROM systems WHERE system_address = 5555").fetchone()[0] == "Boom"
    docked = {
        "timestamp": "2026-09-15T11:05:00Z",
        "event": "Docked",
        "StarSystem": "Boomtown",
        "SystemAddress": 5555,
        "StationName": "Boom Port",
        "StationType": "Coriolis",
        "MarketID": 777001,
        "StationFaction": {"Name": "Miners Guild", "FactionState": "Boom"},
        "StationEconomy": "$economy_Industrial;",
        "StationState": "UnderRepairs",
        "LandingPads": {"Small": 2, "Medium": 2, "Large": 2},
    }
    _apply(
        conn, ops_from_journal_event(docked, source="journal", gateway_at=None, settings=settings, enforce_scope=False)
    )
    station = conn.execute("SELECT faction_state, economy, status FROM stations WHERE market_id = 777001").fetchone()
    assert tuple(station) == ("Boom", "Industrial", "UnderRepairs")
    repaired = dict(docked, timestamp="2026-09-16T11:05:00Z")
    repaired.pop("StationState")
    _apply(
        conn,
        ops_from_journal_event(repaired, source="journal", gateway_at=None, settings=settings, enforce_scope=False),
    )
    assert conn.execute("SELECT status FROM stations WHERE market_id = 777001").fetchone()[0] is None


def test_ring_scan_without_hotspot_is_recorded_and_never_overwrites(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    scan = {
        "timestamp": "2026-09-15T14:35:28Z",
        "event": "SAAScanComplete",
        "BodyName": "Test Beta 3 A Ring",
        "SystemAddress": 999,
        "BodyID": 58,
        "ProbesUsed": 1,
        "EfficiencyTarget": 0,
    }

    def apply(event: dict) -> list:
        ops = ops_from_journal_event(event, source="journal", gateway_at=None, settings=settings, enforce_scope=False)
        _apply(conn, ops)
        return ops

    apply(scan)
    row = conn.execute("SELECT signals, source FROM ring_signals WHERE body_id = 58").fetchone()
    assert json.loads(row["signals"]) == {} and row["source"] == "journal"  # cartographié, aucun hotspot
    found = {
        **scan,
        "event": "SAASignalsFound",
        "Signals": [{"Type": "tritium", "Type_Localised": "tritium", "Count": 1}],
    }
    apply(found)
    assert json.loads(conn.execute("SELECT signals FROM ring_signals WHERE body_id = 58").fetchone()[0]) == {
        "tritium": 1
    }
    apply(scan)  # une relecture du journal ne remplace pas les hotspots connus par une ligne vide
    assert json.loads(conn.execute("SELECT signals FROM ring_signals WHERE body_id = 58").fetchone()[0]) == {
        "tritium": 1
    }
    assert apply({**scan, "BodyName": "Test Beta 3", "BodyID": 57}) == []  # une planète cartographiée : rien
