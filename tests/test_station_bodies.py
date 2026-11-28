# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Store and present the body and orbital or surface location of a station from the available observations."""

from __future__ import annotations

import dataclasses
import sqlite3
from datetime import UTC, datetime

from emerit import sheet
from emerit.app.engine import AppEngine
from emerit.app.jobs import Job
from emerit.config import Settings
from emerit.eddn.normalize import SCHEMA_APPROACH, Deduper, normalize_eddn
from emerit.journal.tailer import REPLAY_ON_RESCAN
from emerit.observations import ops_from_journal_event
from emerit.sources import spansh
from emerit.storage import repo

BODY = "Wuik 5 d a"


def _body(conn: sqlite3.Connection, market_id: int) -> str | None:
    row = conn.execute("SELECT body_name FROM stations WHERE market_id = ?", (market_id,)).fetchone()
    return None if row is None else row[0]


def test_schema_23_gives_stations_a_body(conn: sqlite3.Connection) -> None:
    assert int(conn.execute("PRAGMA user_version").fetchone()[0]) >= 23
    assert "body_name" in {row[1] for row in conn.execute("PRAGMA table_info(stations)")}


def test_the_spansh_dump_keeps_the_body_of_surface_stations(conn: sqlite3.Connection, settings: Settings) -> None:
    system = {
        "id64": 42,
        "name": "Wuik",
        "coords": {"x": 0.0, "y": 0.0, "z": 0.0},
        "date": "2026-09-13 09:55:27+00",
        "stations": [
            {
                "name": "Spielberg Orbital",
                "id": 1001,
                "type": "Coriolis Starport",
                "distanceToArrival": 17721.8,
                "landingPads": {"large": 9, "medium": 18, "small": 17},
            }
        ],
        "bodies": [
            {
                "name": BODY,
                "bodyId": 30,
                "type": "Planet",
                "subType": "Rocky body",
                "stations": [
                    {
                        "name": "Wamsteker's Leisure",
                        "id": 1002,
                        "type": "Settlement",
                        "distanceToArrival": 1800.5,
                        "landingPads": {"large": 0, "medium": 1, "small": 0},
                    }
                ],
            }
        ],
    }
    repo.apply_many(conn, spansh.dump_ops(system, settings))
    assert _body(conn, 1002) == BODY and _body(conn, 1001) is None  # l'orbitale reste sans corps


def test_the_journal_and_eddn_give_the_body_of_a_settlement(conn: sqlite3.Connection, settings: Settings) -> None:
    approach = {
        "timestamp": "2026-09-18T20:00:00Z",
        "event": "ApproachSettlement",
        "Name": "Wamsteker's Leisure",
        "MarketID": 1002,
        "SystemAddress": 42,
        "BodyID": 30,
        "BodyName": BODY,
        "Latitude": 1.0,
        "Longitude": 2.0,
    }
    ops = ops_from_journal_event(approach, source="journal", gateway_at=None, settings=settings, enforce_scope=False)
    assert ops and ops[0][0] is repo.set_station_body and repo.set_station_body in REPLAY_ON_RESCAN
    repo.apply_many(conn, ops)
    assert _body(conn, 1002) == BODY
    # l'amarrage ne dit pas le corps : il ne l'efface pas
    docked = {
        "timestamp": "2026-09-18T20:02:00Z",
        "event": "Docked",
        "StationName": "Wamsteker's Leisure",
        "StationType": "OnFootSettlement",
        "MarketID": 1002,
        "SystemAddress": 42,
        "StarSystem": "Wuik",
        "LandingPads": {"Small": 0, "Medium": 1, "Large": 0},
        "DistFromStarLS": 1800.5,
    }
    kw = {"source": "journal", "gateway_at": None, "settings": settings, "enforce_scope": False}
    repo.apply_many(conn, ops_from_journal_event(docked, **kw))
    row = conn.execute("SELECT body_name, station_type, max_pad FROM stations WHERE market_id = 1002").fetchone()
    assert tuple(row) == (BODY, "OnFootSettlement", "M")
    # à quai au sol, `Location` nomme la planète ; à quai en orbite, c'est la station : pas un corps
    ground = {**docked, "event": "Location", "Docked": True, "MarketID": 1003, "StationName": "Sagan Prospect"}
    repo.apply_many(conn, ops_from_journal_event({**ground, "Body": "Wuik 4 a", "BodyType": "Planet"}, **kw))
    orbit = {**docked, "event": "Location", "Docked": True, "MarketID": 1004, "StationName": "Spielberg Orbital"}
    repo.apply_many(conn, ops_from_journal_event({**orbit, "Body": "Spielberg Orbital", "BodyType": "Station"}, **kw))
    assert _body(conn, 1003) == "Wuik 4 a" and _body(conn, 1004) is None
    # EDDN relaie les approches des autres commandants
    message = {**approach, "MarketID": 1005, "Name": "Hair Depot", "BodyName": "Wuik 6 b a", "StarSystem": "Wuik"}
    message["StarPos"] = [0.0, 0.0, 0.0]
    envelope = {
        "$schemaRef": SCHEMA_APPROACH,
        "header": {
            "uploaderID": "x",
            "softwareName": "test",
            "softwareVersion": "0",
            "gameversion": "4.4.1.1",
            "gatewayTimestamp": "2026-09-18T20:00:01.000000Z",
        },
        "message": message,
    }
    outcome = normalize_eddn(envelope, datetime(2026, 9, 18, 20, 0, 2, tzinfo=UTC), settings, Deduper())
    assert outcome.kept and outcome.schema == "approachsettlement/1"
    repo.apply_many(conn, outcome.ops)
    assert _body(conn, 1005) == "Wuik 6 b a"


def test_the_sheet_says_on_which_body_a_station_sits() -> None:
    tags = sheet.station_tags("M", "OnFootSettlement", 1800.5, body="5 d a")
    assert tags == f"M, base au sol sur 5 d a, {sheet._num(1800.5)} sl"
    assert sheet.station_tags("L", "Planetary Outpost", body="4 a") == "L, au sol sur 4 a"
    assert sheet.station_tags("L", None, body="6 b a") == "L, au sol sur 6 b a"  # type inconnu, corps connu
    assert sheet.station_tags("L", "Coriolis Starport", body="3") == "L"  # une orbitale ne se cherche pas au sol
    surface = [{"station_type": "Settlement", "body_name": None}, {"station_type": "Coriolis", "body_name": None}]
    assert sheet.surface_bodies_missing(surface)
    assert not sheet.surface_bodies_missing([{**surface[0], "body_name": BODY}, surface[1]])


def test_an_open_sheet_asks_spansh_once_for_the_missing_bodies(settings: Settings) -> None:
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    engine.scheduler.add(Job("enrich", "enrichissement", lambda: "rien"))
    assert engine.request_enrichment(42, "Wuik") and not engine.request_enrichment(42, "Wuik")  # une fois
    assert engine._enrich_first == [(42, "Wuik")]
    assert engine.scheduler.get("enrich").requested == "fiche"
    # moteur pas démarré (tâches non déclarées) : la demande attend dans la file, sans erreur
    idle = AppEngine(settings, enable_journal=False, enable_eddn=False)
    assert idle.request_enrichment(7, "Ailleurs") and idle._enrich_first == [(7, "Ailleurs")]
    offline = AppEngine(dataclasses.replace(settings, offline_mode=True), enable_journal=False, enable_eddn=False)
    assert not offline.request_enrichment(42, "Wuik")
