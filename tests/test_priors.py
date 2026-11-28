# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Measured mining priors (decision D164): presence rates per ring class from prospected asteroids, with and without
a hotspot, the ring classes that carry hotspots, and their precedence over the community table in the rules."""

from __future__ import annotations

import sqlite3
import tomllib
from datetime import UTC, datetime
from typing import Any

from emerit import priors, trials
from emerit.collector import run_backfill
from emerit.config import Settings
from emerit.records import MarketItem
from emerit.rules import load_rules, parse_rules
from emerit.storage import db, repo
from tests.conftest import write_journal
from tests.test_trials import _ev

RULES = load_rules()


def _asteroid(stamp: str, *materials: tuple[str, float]) -> dict[str, Any]:
    return _ev(
        stamp,
        "ProspectedAsteroid",
        Materials=[{"Name": name, "Proportion": share} for name, share in materials],
        Content="$AsteroidMaterialContent_Medium;",
        Remaining=100.0,
    )


def _ring_session(day_events: list[dict[str, Any]], ring: str, body_id: int, hotspots: list[dict[str, Any]]):
    """A drop on `ring` (DSS-scanned first, so its hotspots are known), then the prospecting in `day_events`."""
    return [
        _ev("18:00:00", "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="r1"),
        _ev("18:00:05", "LoadGame", Commander="Secret", FID="F1", Ship="Type11", Credits=1, Loan=0),
        _ev(
            "18:00:10",
            "Location",
            Docked=False,
            StarSystem="Target",
            SystemAddress=1002,
            StarPos=[11.0, 21.0, 31.0],
            ControllingPower="Li Yong-Rui",
            Powers=["Li Yong-Rui"],
            PowerplayState="Exploited",
        ),
        _ev(
            "18:02:00",
            "Scan",
            ScanType="Detailed",
            BodyName="Target 2",
            BodyID=7,
            SystemAddress=1002,
            DistanceFromArrivalLS=900.0,
            ReserveLevel="PristineResources",
            Rings=[
                {"Name": "Target 2 A Ring", "RingClass": "eRingClass_Metalic", "MassMT": 1.0e10},
                {"Name": "Target 2 B Ring", "RingClass": "eRingClass_Icy", "MassMT": 1.0e10},
            ],
        ),
        _ev("18:02:30", "SAASignalsFound", BodyName=ring, BodyID=body_id, SystemAddress=1002, Signals=hotspots),
        _ev(
            "18:10:01",
            "SupercruiseExit",
            StarSystem="Target",
            SystemAddress=1002,
            Body=ring,
            BodyID=body_id,
            BodyType="PlanetaryRing",
        ),
        _ev("18:10:30", "LaunchDrone", Type="Prospector"),
        *day_events,
        _ev("18:40:00", "MiningRefined", Type="$platinum_name;", Type_Localised="Platine"),
        _ev("18:41:00", "SupercruiseEntry", StarSystem="Target", SystemAddress=1002),
        _ev("18:50:00", "Shutdown"),
    ]


def _prepare(settings: Settings) -> sqlite3.Connection:
    # metallic ring with a platinum hotspot: 4 asteroids, platinum in 3, gold in 1
    metallic = [
        _asteroid("18:11:00", ("Platinum", 30.0), ("Gold", 12.0)),
        _asteroid("18:12:00", ("Platinum", 25.0)),
        _asteroid("18:13:00", ("Gallite", 20.0)),
        _asteroid("18:14:00", ("Platinum", 35.0)),
    ]
    write_journal(
        settings.journal_dir,
        "Journal.2026-09-14T180000.01.log",
        _ring_session(metallic, "Target 2 A Ring", 8, [{"Type": "Platinum", "Type_Localised": "Platine", "Count": 2}]),
    )
    # icy ring with a tritium hotspot, the day after: 2 asteroids, bromellite in 1, no platinum anywhere
    icy = [
        _asteroid("18:11:00", ("Bromellite", 15.0), ("Water", 40.0)),
        _asteroid("18:12:00", ("Water", 50.0)),
    ]
    events = _ring_session(icy, "Target 2 B Ring", 9, [{"Type": "Tritium", "Count": 1}])
    for ev in events:
        ev["timestamp"] = ev["timestamp"].replace("2026-09-14", "2026-09-15")
    write_journal(settings.journal_dir, "Journal.2026-09-15T180000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    trials.rebuild(conn, settings, RULES)
    return conn


def test_priors_are_measured_per_ring_class_with_and_without_a_hotspot(settings: Settings) -> None:
    conn = _prepare(settings)
    result = priors.measure(conn, RULES.laser)
    conn.close()
    assert result.asteroids == 6 and result.sessions == 2 and result.rings_with_hotspots == 2
    # platinum on the metallic ring is counted with its hotspot: 3 of 4 asteroids, 30 % on average
    spot = result.spot["platinum"]["metallic"]
    assert (spot.n, spot.hits) == (4, 3) and spot.rate == 0.75 and round(spot.proportion / spot.hits, 1) == 30.0
    # gold and gallite are counted without a hotspot of theirs, over the same 4 asteroids
    assert (result.plain["gold"]["metallic"].n, result.plain["gold"]["metallic"].hits) == (4, 1)
    assert result.plain["gallite"]["metallic"].hits == 1
    # a commodity the table expects on that class but never seen counts as 0 of 4; one it never expects is absent
    assert (result.plain["osmium"]["metallic"].n, result.plain["osmium"]["metallic"].hits) == (4, 0)
    assert "platinum" not in result.plain or "icy" not in result.plain["platinum"]
    assert result.plain["bromellite"]["icy"].rate == 0.5
    low, high = spot.interval()
    assert 0.2 < low < 0.75 < high <= 1.0
    # hotspot rings per class come from the DSS scans
    assert result.hotspots == {"platinum": {"metallic": 1}, "tritium": {"icy": 1}}


def test_measured_rates_take_precedence_when_enough_asteroids_back_them(settings: Settings) -> None:
    conn = _prepare(settings)
    result = priors.measure(conn, RULES.laser)
    conn.close()
    text = priors.render_toml(result, datetime(2026, 9, 26, tzinfo=UTC), min_reported=2)
    data = tomllib.loads(text)
    assert data["measured"] == "2026-09-26" and data["asteroids"] == 6
    assert (
        data["frequency"]["gold"]["metallic"]["n"] == 4
        and data["hotspot_frequency"]["platinum"]["metallic"]["rate"] == 0.75
    )
    assert data["hotspots"]["tritium"] == {"icy": 1}
    table = {
        "commodities": {
            "gold": {"metallic": ["laser"], "hotspot": False, "frequency": {"metallic": 0.15}},
            "platinum": {"metallic": ["laser"], "hotspot": True},
        }
    }
    # with a high threshold the community table stays; with a low one the measurement wins
    strict = parse_rules({"verification": {"prior_min_asteroids": 100}}, table, priors_data=data)
    assert strict.frequency_of("gold", "metallic") == 0.15 and strict.hotspot_prior("metallic", "platinum") == 0.15
    loose = parse_rules({"verification": {"prior_min_asteroids": 4}}, table, priors_data=data)
    assert loose.frequency_of("gold", "metallic") == 0.25
    assert loose.hotspot_prior("metallic", "platinum") == 0.75 and loose.hotspot_prior("metallic") == 0.15
    # the hotspot set is the table's plus every commodity seen with a hotspot
    assert loose.hotspots == frozenset({"platinum", "tritium"})
    assert loose.measured_priors.asteroids == 6 and loose.measured_priors.measured == "2026-09-26"
    # the shipped file is loaded by default and carries real measurements
    assert RULES.measured_priors.asteroids > 1000 and "platinum" in RULES.measured_priors.hotspot_frequency


def test_a_market_that_neither_buys_nor_sells_gets_no_first_row(conn: sqlite3.Connection) -> None:
    idle = MarketItem(commodity="platinum", sell_price=5000, buy_price=0, demand=0, supply=0)
    busy = MarketItem(commodity="platinum", sell_price=5000, buy_price=0, demand=40, supply=0)
    assert repo.record_market_observations(conn, 1, "2026-09-14T10:00:00Z", None, "spansh", [idle], None) == (0, 0)
    assert conn.execute("SELECT count(*) FROM market_observations").fetchone()[0] == 0
    # once a market has bought the commodity, its demand falling to zero is a change worth keeping
    assert repo.record_market_observations(conn, 1, "2026-09-14T11:00:00Z", None, "eddn", [busy], None) == (1, 0)
    assert repo.record_market_observations(conn, 1, "2026-09-14T12:00:00Z", None, "eddn", [idle], None) == (1, 0)
    rows = conn.execute("SELECT demand, is_latest, change_kind FROM market_observations ORDER BY obs_id").fetchall()
    assert [tuple(r) for r in rows] == [(40, 0, "first"), (0, 1, "change")]


def test_invalid_readings_and_conflicting_signals_cannot_raise_the_shipped_prior(settings: Settings):
    import json

    conn = _prepare(settings)
    rows = conn.execute(
        "SELECT event_id, payload FROM journal_events WHERE event='ProspectedAsteroid' ORDER BY timestamp LIMIT 3"
    ).fetchall()
    for row, values in zip(rows, [(125,), (True,), (2, 5)], strict=True):
        event = json.loads(row["payload"])
        event["Materials"] = [{"Name": "Platinum", "Proportion": value} for value in values]
        conn.execute("UPDATE journal_events SET payload=? WHERE event_id=?", (json.dumps(event), row["event_id"]))
    conn.execute("UPDATE ring_signals SET coverage='conflicting' WHERE body_name='Target 2 A Ring'")
    result = priors.measure(conn, RULES.laser)
    conn.close()
    assert result.asteroids == 3 and result.rings_with_hotspots == 1
    assert "platinum" not in result.spot
    assert result.plain["platinum"]["metallic"].hits == result.plain["platinum"]["metallic"].n == 1
