# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Dérivation des essais depuis les journaux : visites, sessions, ventes, vérifications et candidats."""

import dataclasses
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from emerit import candidates as engine
from emerit import terms, trials
from emerit.collector import run_backfill
from emerit.config import Settings
from emerit.records import MarketItem
from emerit.rules import load_rules
from emerit.storage import db, repo
from tests.conftest import write_journal

RULES = load_rules()
NOW = datetime(2026, 9, 14, 20, 0, tzinfo=UTC)  # même cycle Powerplay que les événements (jeudi 10 -> jeudi 17)
NEXT_CYCLE = datetime(2026, 9, 18, 12, 0, tzinfo=UTC)


def _ev(stamp: str, event: str, **fields: Any) -> dict[str, Any]:
    return {"timestamp": f"2026-09-14T{stamp}Z", "event": event, **fields}


def journey() -> list[dict[str, Any]]:
    """Un aller au RES d'un système hostile, minage, vente avec mérites, puis deux autres systèmes."""
    events = [
        _ev("17:59:00", "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="r1"),
        _ev("17:59:10", "LoadGame", Commander="Secret", FID="F1", Ship="Type11", Credits=1, Loan=0),
        _ev(
            "18:00:00",
            "Location",
            Docked=True,
            StationName="Home Port",
            StationType="Coriolis",
            MarketID=100,
            StarSystem="Home",
            SystemAddress=900,
            StarPos=[0.0, 0.0, 0.0],
            ControllingPower="A. Lavigny-Duval",
            Powers=["A. Lavigny-Duval"],
            PowerplayState="Stronghold",
        ),
        _ev("18:01:00", "Undocked", StationName="Home Port", MarketID=100),
        _ev(
            "18:05:00",
            "FSDJump",
            StarSystem="Target",
            SystemAddress=1002,
            StarPos=[10.0, 0.0, 0.0],
            ControllingPower="Li Yong-Rui",
            Powers=["Li Yong-Rui"],
            PowerplayState="Fortified",
        ),
        _ev(
            "18:05:10",
            "FSSDiscoveryScan",
            Progress=0.3,
            BodyCount=5,
            NonBodyCount=4,
            SystemName="Target",
            SystemAddress=1002,
        ),
        _ev(
            "18:05:11",
            "FSSSignalDiscovered",
            SystemAddress=1002,
            SignalName="$MULTIPLAYER_SCENARIO79_TITLE;",
            SignalType="ResourceExtraction",
        ),
        _ev(
            "18:05:12",
            "FSSSignalDiscovered",
            SystemAddress=1002,
            SignalName="Target Dock",
            SignalType="Coriolis",
            IsStation=True,
        ),
        _ev(
            "18:06:00",
            "Scan",
            ScanType="Detailed",
            BodyName="Target 2",
            BodyID=7,
            SystemAddress=1002,
            DistanceFromArrivalLS=900.0,
            ReserveLevel="PristineResources",
            Rings=[{"Name": "Target 2 A Ring", "RingClass": "eRingClass_Metalic", "MassMT": 1.0e10}],
        ),
        _ev(
            "18:10:00",
            "SupercruiseDestinationDrop",
            Type="$MULTIPLAYER_SCENARIO79_TITLE;",
            Type_Localised="Site d'extraction de ressources [Danger]",
            Threat=4,
        ),
        _ev(
            "18:10:01",
            "SupercruiseExit",
            StarSystem="Target",
            SystemAddress=1002,
            Body="Target 2 A Ring",
            BodyID=8,
            BodyType="PlanetaryRing",
        ),
        _ev("18:10:30", "LaunchDrone", Type="Prospector"),
        _ev(
            "18:10:45",
            "ProspectedAsteroid",
            Materials=[{"Name": "Platinum", "Proportion": 31.5}, {"Name": "Osmium", "Proportion": 12.0}],
            MotherlodeMaterial="Serendibite",
            Content="$AsteroidMaterialContent_High;",
            Remaining=100.0,
        ),
        _ev("18:11:00", "LaunchDrone", Type="Collection"),
    ]
    for minute in (14, 18, 22, 26, 30, 34, 38, 40):
        events.append(_ev(f"18:{minute:02d}:00", "MiningRefined", Type="$platinum_name;", Type_Localised="Platine"))
    events += [
        _ev("18:40:30", "MiningRefined", Type="$osmium_name;", Type_Localised="Osmium"),
        _ev("18:41:00", "SupercruiseEntry", StarSystem="Target", SystemAddress=1002),
        _ev(
            "18:50:00",
            "Docked",
            StationName="Target Dock",
            StationType="Coriolis",
            MarketID=777,
            StarSystem="Target",
            SystemAddress=1002,
            DistFromStarLS=120.0,
            LandingPads={"Small": 4, "Medium": 6, "Large": 2},
            StationServices=["dock", "commodities"],
            StationEconomy="$economy_Industrial;",
        ),
        _ev(
            "18:50:30",
            "CommunityGoal",
            CurrentGoals=[
                {
                    "CGID": 859,
                    "Title": "Test CG",
                    "SystemName": "Target",
                    "MarketName": "Target Dock",
                    "Expiry": "2026-09-17T11:00:00Z",
                    "IsComplete": False,
                    "CurrentTotal": 1000,
                    "PlayerContribution": 5,
                    "NumContributors": 10,
                    "TierReached": "Tier 2",
                    "PlayerPercentileBand": 50,
                }
            ],
        ),
        _ev(
            "18:51:00",
            "MarketSell",
            MarketID=777,
            Type="platinum",
            Count=8,
            SellPrice=60000,
            TotalSale=480000,
            AvgPricePaid=0,
        ),
        _ev("18:51:02", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=400, TotalMerits=5000),
        _ev(
            "18:51:10",
            "MarketSell",
            MarketID=777,
            Type="osmium",
            Count=1,
            SellPrice=30000,
            TotalSale=30000,
            AvgPricePaid=0,
        ),
        _ev(
            "18:51:11",
            "Bounty",
            Rewards=[{"Faction": "x", "Reward": 10}],
            Target="ship",
            TotalReward=10,
            VictimFaction="y",
        ),
        _ev("18:51:13", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=5, TotalMerits=5005),
        _ev(
            "18:52:00",
            "MarketSell",
            MarketID=777,
            Type="beer",
            Count=10,
            SellPrice=100,
            TotalSale=1000,
            AvgPricePaid=80,
        ),
        _ev("18:55:00", "Undocked", StationName="Target Dock", MarketID=777),
        _ev(
            "19:00:00",
            "FSDJump",
            StarSystem="Other",
            SystemAddress=1003,
            StarPos=[20.0, 0.0, 0.0],
            ControllingPower="Aisling Duval",
            Powers=["Aisling Duval"],
            PowerplayState="Stronghold",
        ),
        _ev(
            "19:00:20",
            "FSSSignalDiscovered",
            SystemAddress=1003,
            SignalName="Stronghold Carrier",
            SignalType="StationMegaShip",
            IsStation=True,
        ),
        _ev(
            "19:00:25",
            "FSSDiscoveryScan",
            Progress=1.0,
            BodyCount=2,
            NonBodyCount=3,
            SystemName="Other",
            SystemAddress=1003,
        ),
        _ev(
            "19:10:00",
            "FSDJump",
            StarSystem="Quiet",
            SystemAddress=1004,
            StarPos=[30.0, 0.0, 0.0],
            ControllingPower="Li Yong-Rui",
            Powers=["Li Yong-Rui"],
            PowerplayState="Exploited",
        ),
        _ev("19:10:30", "Shutdown"),
    ]
    return events


def _prepare(settings: Settings) -> sqlite3.Connection:
    write_journal(settings.journal_dir, "Journal.2026-09-14T175900.01.log", journey())
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    counts = {"visits": 4, "sessions": 1, "sales": 3, "goals": 1, "donations": 0, "bounties": 1, "handins": 0}
    assert trials.rebuild(conn, settings, RULES) == counts
    return conn


@pytest.mark.parametrize(
    "planned_market,quantity,expected",
    [(777, 8, "tracked_outing"), (888, 8, "changed_outing"), (777, 7, "timeline_unconfirmed")],
)
def test_only_a_preselected_outing_can_be_compared_with_its_paid_loop(settings, planned_market, quantity, expected):
    from emerit import i18n, outings

    events = [e for e in journey() if e.get("Type") not in ("osmium", "$osmium_name;")]
    for event in events:
        if event["event"] == "MarketSell":
            event.update(Count=quantity, TotalSale=quantity * event["SellPrice"])
    events.insert(
        2,
        _ev(
            "17:59:15",
            "Loadout",
            Ship="type11",
            ShipID=10,
            CargoCapacity=200,
            Modules=[{"Slot": "LargeHardpoint1", "Item": "hpt_miningtoolv2_fixed_large"}],
        ),
    )
    write_journal(settings.journal_dir, "Journal.2026-09-14T175900.01.log", events)
    assert run_backfill(settings) == 0
    with closing(db.connect(settings.db_path)) as conn:
        trials.rebuild(conn, settings, RULES)
        scope = outings.owner(conn)
        assert scope
        at = "2026-09-14T18:01:00Z"
        row = {
            "system_address": 1002,
            "system_name": "Target",
            "best_activity": "sell_mined_resources",
            "merits_per_hour_est": 500,
            "score_confidence": "C",
            "evidence": {
                "activity_ships": {"sell_mined_resources": {"model": "type11"}},
                "mining_basket_receipt": {
                    "state": "not_historical",
                    "branch": "single_price",
                    "source_address": 1002,
                    "score_merits_per_hour": 500,
                    "selected": {
                        "market_id": planned_market,
                        "commodity": "platinum",
                        "station": "Port",
                        "site": "Target 2 A Ring",
                        "method": "laser",
                    },
                },
            },
        }
        plan = outings.capture(row, at, at, ("500/h",))
        with db.write_transaction(conn):
            outings.select(conn, scope, plan, at)
        with db.write_transaction(conn):
            later = "2026-09-14T18:02:00Z"
            assert outings.select(conn, scope, {**plan, "selected": later}, later) == plan
        with closing(db.connect(settings.db_path)) as reopened:
            assert outings.current(reopened, identity=scope) == plan
            assert outings.current(reopened, identity="another:commander") is None
            assert repo.get_meta(reopened, f"{outings.PREFIX}{scope}:1002:{at}") is None
        assert outings.current(conn, 1002)["rate"] == 500 and outings.current(conn, 9999) is None
        (ledger,) = trials.prediction_ledger(conn, 1002)
        assert ledger["prediction_status"] == expected
        assert (ledger["ratio"] is not None) == (expected == "tracked_outing")
        rendered = trials.tracked_prediction(ledger, i18n.lang("en"))
        if expected == "timeline_unconfirmed":
            assert rendered is None
        else:
            assert "500" in rendered[0]
        with db.write_transaction(conn):
            outings.select(conn, scope, None, "2026-09-14T18:20:00Z")
        assert outings.current(conn, 1002) is None
        assert trials.prediction_ledger(conn, 1002)[0]["predicted_per_hour"] is None
        assert repo.get_meta(conn, outings.PREFIX + "exists") == "1"


def test_private_instruction_separates_recorded_effort_from_system_observations(settings):
    from emerit import i18n, outings, strategy_follow

    with closing(_prepare(settings)) as conn:
        identity = outings.owner(conn)
        assert identity
        begin = datetime(2026, 9, 14, 18, 8, tzinfo=UTC)
        until = strategy_follow.deadline({"kind": "powerplay"}, begin)
        plan = {
            "address": 1002,
            "name": "Target",
            "action": "Track the local defence",
            "kind": "powerplay",
            "at": "2026-09-14T18:08:00Z",
            "until": until,
            "cycle": trials.cycle_id(begin),
            "faction": None,
            "power": settings.power,
            "owner_power": "Li Yong-Rui",
        }
        with db.write_transaction(conn):
            strategy_follow.save(conn, plan, identity)
        progress = strategy_follow.progress(conn, RULES, NOW)
        assert progress["action"] == plan["action"] and not progress["finished"]
        assert sum(r["merits"] for r in progress["work"]["merits"]) >= 400
        assert "Target" in strategy_follow.describe(progress, i18n.lang("en"))
        with db.write_transaction(conn):
            strategy_follow.save(conn, None, identity)
        assert strategy_follow.progress(conn, RULES, NOW) is None


def test_private_bgs_instruction_ends_on_a_measured_influence_change(settings):
    from emerit import outings, strategy_follow

    start = NOW.replace(hour=18, minute=8)
    with closing(_prepare(settings)) as conn:
        identity = outings.owner(conn)
        name = "Synthetic faction"

        def observe(stamp, level):
            repo.record_faction_history(
                conn,
                1002,
                [{"name": name, "influence": level}],
                name,
                [],
                f"2026-09-14T{stamp}Z",
                "eddn",
                zone_checked=True,
            )

        with db.write_transaction(conn):
            observe("18:03:00", 0.38)
            plan = {
                "address": 1002,
                "name": "Target",
                "action": "Support",
                "kind": "bgs",
                "at": "2026-09-14T18:08:00Z",
                "until": None,
                "cycle": trials.cycle_id(start),
                "faction": name,
                "power": settings.power,
                "owner_power": None,
            }
            strategy_follow.save(conn, plan, identity)
            observe("18:12:00", 0.38)
        assert not strategy_follow.progress(conn, RULES, NOW)["finished"]
        with db.write_transaction(conn):
            observe("18:30:00", 0.42)
            observe("19:30:00", 0.45)
        result = strategy_follow.progress(conn, RULES, NOW)
        assert result["finished"] and result["tick_seen"] == "2026-09-14T18:30:00Z"
        assert (result["baseline"]["influence"], result["latest"]["influence"]) == (0.38, 0.42)
        assert (
            strategy_follow.deadline(
                {"kind": "bgs", "bgs_tick": "23:55", "bgs_tick_margin": 1}, start.replace(hour=0, minute=20)
            )
            == "2026-09-14T00:55:00Z"
        )


def test_acquisition_compares_the_followed_power_at_an_uncontrolled_system(conn):
    from emerit import strategy_follow
    from emerit.records import PPObservation

    plan = {"kind": "acquisition", "address": 8000, "power": "Li Yong-Rui", "cycle": 88}
    measured = "2026-09-14T18:30:00Z"
    repo.record_pp_observation(
        conn,
        PPObservation(
            8000,
            "Target",
            measured,
            None,
            "eddn",
            "FSDJump",
            None,
            "Contested",
            conflict_progress=[
                {"Power": "Aisling Duval", "ConflictProgress": 0.2},
                {"Power": "Li Yong-Rui", "ConflictProgress": 0.37},
            ],
            cycle_id=88,
        ),
    )
    assert strategy_follow.observation(conn, plan, measured) == {"progress": 0.37, "at": measured}
    assert strategy_follow.observation(conn, {**plan, "power": "Zachary Hudson"}, measured) is None


def test_visits_sessions_and_sales(settings: Settings) -> None:
    conn = _prepare(settings)
    try:
        visits = {row["star_system"]: row for row in conn.execute("SELECT * FROM system_visits")}
        target = visits["Target"]
        assert target["honk_at"] == "2026-09-14T18:05:10Z" and target["carrier_seen_at"] is None
        assert json.loads(target["res_classes"]) == ["res_hazardous"] and target["res_drops"] == 1
        assert json.loads(target["last_res_drop"])["body_name"] == "Target 2 A Ring"
        assert [d["body_name"] for d in json.loads(target["res_drop_list"])] == ["Target 2 A Ring"]
        goal = conn.execute("SELECT * FROM community_goals").fetchone()
        assert goal["cgid"] == 859 and goal["market_name"] == "Target Dock"
        assert goal["expiry"] == "2026-09-17T11:00:00Z" and goal["is_complete"] == 0
        payload = conn.execute("SELECT payload FROM journal_events WHERE event = 'CommunityGoal'").fetchone()[0]
        assert "PlayerContribution" not in payload and "PlayerPercentileBand" not in payload
        assert trials.res_drops(conn, 1002)[0]["res_class"] == "res_hazardous"
        assert target["left_at"] == "2026-09-14T19:00:00Z" and target["powerplay_state"] == "Fortified"
        assert target["controlling_power"] == "Li Yong-Rui" and json.loads(target["docked"])[0]["market_id"] == 777
        assert visits["Other"]["carrier_seen_at"] == "2026-09-14T19:00:20Z"
        assert visits["Quiet"]["left_at"] == "2026-09-14T19:10:30Z" and visits["Quiet"]["honk_at"] is None
        assert visits["Home"]["arrival_event"] == "Location"
        assert json.loads(visits["Home"]["docked"])[0]["station_name"] == "Home Port"

        session = conn.execute("SELECT * FROM mining_sessions").fetchone()
        assert session["body_name"] == "Target 2 A Ring" and session["res_class"] == "res_hazardous"
        assert session["threat"] == 4 and json.loads(session["refined"]) == {"platinum": 8, "osmium": 1}
        assert session["tons"] == 9 and session["prospectors"] == 1 and session["collectors"] == 1
        assert session["prospected"] == 1
        assert json.loads(session["prospect_summary"])["platinum"] == {"count": 1, "max": 31.5, "sum": 31.5}
        assert json.loads(session["prospect_summary"])["serendibite"]["motherlode"] == 1
        assert trials.prospecting(conn, 1002)[0][0:2] == ("Target 2 A Ring", 1)
        assert session["ended_at"] == "2026-09-14T18:40:30Z" and session["end_reason"] == "supercroisière"
        assert session["duration_s"] == 1829 and session["tons_per_hour"] == 17.7

        platinum, osmium, beer = conn.execute("SELECT * FROM sales ORDER BY sale_id").fetchall()
        assert platinum["mined"] == 1 and platinum["merits"] == 400 and platinum["merits_per_ton"] == 50.0
        assert platinum["session_id"] == 1 and platinum["loop_s"] == 2459 and platinum["merits_per_hour"] == 585.6
        assert platinum["station_name"] == "Target Dock" and platinum["pp_activity"] == "undermining"
        assert osmium["merits"] is None  # une prime s'est intercalée : pas d'appariement
        assert beer["mined"] == 0 and beer["merits"] is None
    finally:
        conn.close()


def test_ensure_derived_tracks_new_events(settings: Settings) -> None:
    conn = _prepare(settings)
    try:
        assert trials.ensure_derived(conn, settings, RULES) is False
        conn.execute(
            "INSERT INTO journal_events (file_id, line_no, byte_offset, timestamp, event, payload, ingested_at)"
            " VALUES (1, 999, 0, '2026-09-14T19:20:00Z', 'Shutdown', '{\"event\":\"Shutdown\"}', 'x')"
        )
        assert trials.ensure_derived(conn, settings, RULES) is True
        assert trials.ensure_derived(conn, settings, RULES) is False
        assert trials.ensure_derived(conn, settings, RULES, force=True) is True
    finally:
        conn.close()


def test_verifications_and_summary(settings: Settings) -> None:
    conn = _prepare(settings)
    try:
        check = trials.carrier_verification(conn, 1002, RULES, NOW)
        assert check is not None and check["valid"] and check["dwell_s"] == 3290 and check["honk"]
        assert trials.carrier_verification(conn, 1002, RULES, NEXT_CYCLE)["valid"] is False
        assert trials.carrier_verification(conn, 1003, RULES, NOW) is None  # carrier vu
        assert trials.carrier_verification(conn, 1004, RULES, NOW) is None  # pas de honk
        drop = trials.res_verification(conn, 1002, RULES, NOW)
        assert drop["res_class"] == "res_hazardous" and drop["body_name"] == "Target 2 A Ring" and drop["valid"]
        assert trials.res_verification(conn, 1003, RULES, NOW) is None
        summary = trials.summarize(conn, 1002)
        assert summary.sessions == 1 and summary.tons == 9 and summary.tons_per_hour == 17.7
        assert summary.sales == 2 and summary.paired_sales == 1 and summary.merits_per_ton == 50.0
        assert summary.merits_per_hour == 585.6 and summary.best_sale["commodity"] == "platinum"
        assert trials.summarize(conn, None, activity="undermining").merits == 400
        assert trials.summarize(conn, None, activity="reinforcement").sales == 0
        text = trials.render(trials.list_sessions(conn), trials.list_sales(conn), summary)
        assert "Target 2 A Ring" in text and "Target Dock" in text and "50.0" in text and "586" in text
    finally:
        conn.close()


def test_candidate_becomes_recommandable_after_verification(settings):
    """Historical identity: repeated events cannot satisfy D419's distinct-asteroid verification."""
    events = journey()
    original = next(event for event in events if event["event"] == "ProspectedAsteroid")
    repeated = [dict(original, timestamp=f"2026-09-14T18:10:{second:02d}Z") for second in range(46, 59)]
    events.extend(repeated)
    events.sort(key=lambda event: event["timestamp"])
    write_journal(settings.journal_dir, "Journal.2026-09-14T175900.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        assert trials.rebuild(conn, settings, RULES)
        observed = trials.prospecting_events(conn, 1002)
        assert len(observed) == 1 and observed[0][1] == 14
        assert observed[0][2].events == 14 > RULES.verification.prospect_min_asteroids
        repo.record_market_observations(
            conn, 777, "2026-09-14T19:30:00Z", None, "eddn", [MarketItem("platinum", 61000, 0, 3000, 0)], None
        )
        candidate = engine.evaluate_one(conn, 1002, "Target", settings, RULES, now=NOW)
        assert candidate.status == "à vérifier" and candidate.prospected == 0 and candidate.best_share is None
        assert any("teneur" in value and "à vérifier" in value for value in candidate.checklist)
        assert candidate.merits_per_ton == 50.0 and candidate.trials == 1 and candidate.tons_per_hour == 17.7
        assert candidate.best_station == "Target Dock" and candidate.res_source == "drop"
        assert candidate.carrier_status == "sans objet"
        assert any("mérites/t" in value for value in candidate.verified)
    finally:
        conn.close()


def test_candidate_keeps_independent_verifications_without_promoting_event_count(settings: Settings) -> None:
    conn = _prepare(settings)
    try:
        repo.record_market_observations(
            conn, 777, "2026-09-14T19:30:00Z", None, "eddn", [MarketItem("platinum", 61000, 0, 3000, 0)], None
        )
        candidate = engine.evaluate_one(conn, 1002, "Target", settings, RULES, now=NOW)
        # An event does not establish a distinct asteroid or verify the threshold.
        assert candidate.status == "à vérifier" and len(candidate.checklist) == 2, candidate.checklist
        # Target est Fortified : un carrier forteresse ne tient que dans un Stronghold (règle only_in_stronghold), le honk
        # n'y vérifie rien et l'évaluation dit « sans objet », pas « absent » (relecture de l'écran Ici, 28/09/2026)
        assert candidate.carrier_status == "sans objet" and candidate.res_source == "drop"
        assert candidate.res_level == "res_hazardous" and candidate.best_station == "Target Dock"
        assert candidate.merits_per_ton == 50.0 and candidate.trials == 1 and candidate.tons_per_hour == 17.7
        assert not any("Porte-vaisseaux de forteresse" in v for v in candidate.verified)
        assert any("mérites/t" in v for v in candidate.verified) and any("drop" in v for v in candidate.verified)
        assert candidate.ring_classes == ["metallic"] and "Target 2 A Ring" in (candidate.site_summary or "")
        assert candidate.prospected == 0 and candidate.best_share is None, (candidate.prospected, candidate.best_share)
        observed = trials.prospecting_events(conn, 1002)
        assert len(observed) == 1 and observed[0][0] == "Target 2 A Ring" and observed[0][1] == 1
        assert observed[0][2] is not None and observed[0][2].events == 1
        platinum = terms.term("commodity", "platinum")
        assert any("DSS" in item and "Target 2 A Ring" in item for item in candidate.checklist)
        assert (
            f"teneur en {platinum} sur Target 2 A Ring à vérifier (prospecter au moins 10 astéroïdes)"
            in candidate.checklist
        )
        assert candidate.community_goal is not None and any("objectif communautaire" in r for r in candidate.reasons)
        # cycle suivant : Target est Fortified, donc sans carrier forteresse possible (règle only_in_stronghold)
        later = engine.evaluate_one(conn, 1002, "Target", settings, RULES, now=NEXT_CYCLE)
        assert later.carrier_status == "sans objet" and not any(
            "Porte-vaisseaux de forteresse" in item for item in later.checklist
        )
        # le prix a quatre jours : compté jusqu'à trente, mais à confirmer à l'amarrage, et la teneur reste
        assert later.status == "à vérifier" and len(later.checklist) == 3
        assert any(item.startswith("prix à confirmer à l'amarrage : plus revu depuis 4 j") for item in later.checklist)
        assert set(candidate.checklist) <= set(later.checklist)
        assert later.community_goal is None  # objectif expiré au cycle suivant
        # la même évaluation avec la règle désactivée redemande la vérification
        strict = dataclasses.replace(RULES, carrier_only_in_stronghold=False)
        # la règle désactivée, un carrier peut tenir partout : le honk de ce cycle vérifie son absence
        honked = engine.evaluate_one(conn, 1002, "Target", settings, strict, now=NOW)
        assert honked.carrier_status == "absent" and any(
            "Porte-vaisseaux de forteresse absent" in v for v in honked.verified
        )
        later_strict = engine.evaluate_one(conn, 1002, "Target", settings, strict, now=NEXT_CYCLE)
        assert later_strict.status == "à vérifier" and later_strict.carrier_status == "inconnu"
        assert any("à revérifier" in item for item in later_strict.checklist)
        quiet = engine.evaluate_one(conn, 1004, "Quiet", settings, RULES, now=NOW)
        assert quiet.carrier_status == "sans objet"  # Exploited : la question ne se pose pas
        quiet_strict = engine.evaluate_one(conn, 1004, "Quiet", settings, strict, now=NOW)
        assert quiet_strict.carrier_status == "inconnu"
        assert "absence de Porte-vaisseaux de forteresse (scan FSS sur place)" in quiet_strict.checklist
        other = engine.evaluate_one(conn, 1003, "Other", settings, RULES, now=NOW)
        assert other.status == "exclu" and other.carrier_status == "présent"
        text = engine.render(engine.generate(conn, settings, strict, now=NOW), top=5, now=NOW)
        assert "C R T V" not in text and "vérifié par toi" in text and "essais ici" in text
        row = engine.generate(conn, settings, strict, now=NOW)[0].as_row()
        assert row["evidence"]["verification"]["carrier"]["valid"] and row["evidence"]["trials"]["sessions"] == 1
    finally:
        conn.close()


def test_sessions_record_the_mining_tool_of_the_loadout(settings: Settings) -> None:
    """Le Loadout date l'outillage de coupe : chaque session le porte, pour ne comparer que le comparable."""
    events = [
        _ev("18:00:00", "LoadGame", Commander="Secret", FID="F1", Ship="LakonMiner", Credits=1, Loan=0),
        _ev(
            "18:00:10",
            "Loadout",
            Ship="lakonminer",
            CargoCapacity=192,
            Modules=[
                {"Slot": "LargeMiningHardpoint1", "Item": "hpt_miningtoolv2_fixed_large"},
                {"Slot": "Slot08_Size2", "Item": "int_refinery_size2_class5"},
            ],
        ),
        _ev(
            "18:01:00",
            "Location",
            Docked=False,
            StarSystem="Target",
            SystemAddress=1002,
            StarPos=[10.0, 0.0, 0.0],
            ControllingPower="Li Yong-Rui",
            Powers=["Li Yong-Rui"],
            PowerplayState="Fortified",
        ),
        _ev("18:02:00", "ProspectedAsteroid", Materials=[{"Name": "Platinum", "Proportion": 30.0}], Remaining=100.0),
        _ev("18:02:30", "MiningRefined", Type="$platinum_name;"),
        _ev("18:20:00", "Shutdown"),
    ]
    write_journal(settings.journal_dir, "Journal.2026-09-14T180000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, RULES)
        row = conn.execute("SELECT ship, tools FROM mining_sessions ORDER BY session_id DESC LIMIT 1").fetchone()
        assert row["ship"] == "lakonminer" and row["tools"] == "miningtoolv2_large"
        assert trials.DERIVE_VERSION >= 7  # l'outillage change l'empreinte : les tables dérivées se reconstruisent
    finally:
        conn.close()


def test_merits_pair_within_the_game_delay_and_not_beyond(settings: Settings) -> None:
    """Match delayed rewards for a small and large sale, then reject an expired reward."""
    events = [
        _ev("18:00:00", "LoadGame", Commander="Secret", FID="F1", Ship="LakonMiner", Credits=1, Loan=0),
        _ev(
            "18:00:10",
            "Location",
            Docked=True,
            StationName="Target Dock",
            StationType="Coriolis",
            MarketID=200,
            StarSystem="Target",
            SystemAddress=1002,
            StarPos=[10.0, 0.0, 0.0],
            ControllingPower="Li Yong-Rui",
            Powers=["Li Yong-Rui"],
            PowerplayState="Fortified",
        ),
        _ev(
            "18:10:00",
            "MarketSell",
            MarketID=200,
            Type="platinum",
            Count=10,
            SellPrice=200000,
            TotalSale=2000000,
            AvgPricePaid=0,
        ),
        _ev("18:10:07", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=1100, TotalMerits=1100),
        # crédit une minute après : hors fenêtre, la vente reste non appariée
        _ev(
            "18:11:00",
            "MarketSell",
            MarketID=200,
            Type="osmium",
            Count=10,
            SellPrice=190000,
            TotalSale=1900000,
            AvgPricePaid=0,
        ),
        _ev("18:12:00", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=1050, TotalMerits=2150),
        _ev(
            "18:13:00",
            "MarketSell",
            MarketID=200,
            Type="iridium",
            Count=960,
            SellPrice=210000,
            TotalSale=201600000,
            AvgPricePaid=0,
        ),
        _ev("18:13:19", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=134000, TotalMerits=136150),
        _ev("18:20:00", "Shutdown"),
    ]
    write_journal(settings.journal_dir, "Journal.2026-09-14T180000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, RULES)
        sales = {r["commodity"]: r for r in conn.execute("SELECT commodity, merits FROM sales")}
        assert sales["platinum"]["merits"] == 1100
        assert sales["osmium"]["merits"] is None
        assert sales["iridium"]["merits"] == 134000
    finally:
        conn.close()
    assert RULES.verification.merits_pairing_seconds == 45
    assert RULES.verification.donation_merits_follow_seconds == 15  # les dons gardent leur fenêtre courte


def test_a_merit_line_the_game_contradicts_later_pays_nothing(settings: Settings) -> None:
    """20 septembre 2026, 11 h 46 : la vente de 192 t est écrite deux fois, et la vente suivante repart du
    total de la première — la seconde ligne n'a jamais existé pour le serveur."""
    events = [
        _ev("18:00:00", "LoadGame", Commander="Secret", FID="F1", Ship="LakonMiner", Credits=1, Loan=0),
        _ev(
            "18:00:10",
            "Location",
            Docked=True,
            StationName="Target Dock",
            StationType="Coriolis",
            MarketID=200,
            StarSystem="Target",
            SystemAddress=1002,
            StarPos=[10.0, 0.0, 0.0],
            ControllingPower="Li Yong-Rui",
            Powers=["Li Yong-Rui"],
            PowerplayState="Fortified",
        ),
        _ev(
            "18:10:00",
            "MarketSell",
            MarketID=200,
            Type="platinum",
            Count=10,
            SellPrice=200000,
            TotalSale=2000000,
            AvgPricePaid=0,
        ),
        _ev("18:10:02", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=1100, TotalMerits=1100),
        # la ligne en double : même gain, elle repart du total de la première
        _ev("18:10:04", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=1100, TotalMerits=2200),
        _ev(
            "18:20:00",
            "MarketSell",
            MarketID=200,
            Type="osmium",
            Count=10,
            SellPrice=190000,
            TotalSale=1900000,
            AvgPricePaid=0,
        ),
        # la vente suivante repart de 1 100 : c'est elle qui dit laquelle des deux lignes a compté
        _ev("18:20:05", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=1050, TotalMerits=2150),
        _ev("18:25:00", "Shutdown"),
    ]
    write_journal(settings.journal_dir, "Journal.2026-09-14T180000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, RULES)
        sales = {r["commodity"]: r["merits"] for r in conn.execute("SELECT commodity, merits FROM sales")}
        assert sales["platinum"] == 1100
        assert sales["osmium"] == 1050  # la ligne en double ne lui a rien volé
    finally:
        conn.close()


def test_exploration_data_counts_its_gross_value_and_only_at_home(settings: Settings) -> None:
    """Exploration pays on the gross sale value at eligible stations."""
    events = [
        _ev("18:00:00", "LoadGame", Commander="Secret", FID="F1", Ship="LakonMiner", Credits=1, Loan=0),
        _ev(
            "18:00:10",
            "Location",
            Docked=True,
            StationName="Home Port",
            StationType="Coriolis",
            MarketID=100,
            StarSystem="Home",
            SystemAddress=900,
            StarPos=[0.0, 0.0, 0.0],
            ControllingPower="A. Lavigny-Duval",
            Powers=["A. Lavigny-Duval"],
            PowerplayState="Exploited",
        ),
        # une prime d'assignation tombée seule, bien avant la rafale : elle n'appartient pas à la vente
        _ev("18:08:00", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=3600, TotalMerits=3600),
        # la rafale s'étale sur vingt-cinq secondes, un mérite par système vendu : elle compte en entier
        _ev("18:10:00", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=500, TotalMerits=4100),
        _ev("18:10:12", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=148, TotalMerits=4248),
        _ev("18:10:24", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=100, TotalMerits=4348),
        _ev(
            "18:10:25",
            "MultiSellExplorationData",
            Discovered=[{"SystemName": "Loin A", "NumBodies": 9}, {"SystemName": "Loin B", "NumBodies": 7}],
            BaseValue=8998500,
            Bonus=0,
            TotalEarnings=8548575,
        ),
        _ev("18:25:00", "Shutdown"),
    ]
    write_journal(settings.journal_dir, "Journal.2026-09-14T180000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, RULES)
        row = conn.execute("SELECT credits, items, merits FROM handins WHERE kind = 'cartography'").fetchone()
        assert row["credits"] == 8998500  # le brut, pas les 8 548 575 encaissés
        assert row["items"] == 2
        assert row["merits"] == 748  # toute la rafale, sans la prime tombée seule deux minutes plus tôt
    finally:
        conn.close()


def test_an_organic_sale_takes_the_whole_burst_around_it(settings: Settings) -> None:
    """Rang Guans, 28 août 2026 : le jeu paie un lot par espèce et écrit la vente AU MILIEU de la rafale —
    trois lots avant, deux après. Ne prendre que le premier des suivants coûtait un tiers des mérites."""
    events = [
        _ev("18:00:00", "LoadGame", Commander="Secret", FID="F1", Ship="LakonMiner", Credits=1, Loan=0),
        _ev(
            "18:00:10",
            "Location",
            Docked=True,
            StationName="Home Port",
            StationType="Coriolis",
            MarketID=100,
            StarSystem="Home",
            SystemAddress=900,
            StarPos=[0.0, 0.0, 0.0],
            ControllingPower="A. Lavigny-Duval",
            Powers=["A. Lavigny-Duval"],
            PowerplayState="Exploited",
        ),
        _ev("18:10:00", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=399, TotalMerits=399),
        _ev("18:10:00", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=118, TotalMerits=517),
        _ev(
            "18:10:01",
            "SellOrganicData",
            BioData=[
                {"Genus": "$Codex_Ent_Stratum_Genus_Name;", "Value": 19_010_800, "Bonus": 0},
                {"Genus": "$Codex_Ent_Osseus_Genus_Name;", "Value": 9_739_000, "Bonus": 30_000_000},
            ],
        ),
        _ev("18:10:01", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=355, TotalMerits=872),
        _ev("18:10:02", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=118, TotalMerits=990),
        # une prime d'assignation, tombée seule une minute plus tard : elle n'est pas à la remise
        _ev("18:11:30", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=3600, TotalMerits=4590),
        _ev("18:20:00", "Shutdown"),
    ]
    write_journal(settings.journal_dir, "Journal.2026-09-14T180000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, RULES)
        row = conn.execute("SELECT credits, items, merits FROM handins WHERE kind = 'exobiology'").fetchone()
        assert row["credits"] == 58_749_800  # valeur ET prime de premier enregistrement
        assert row["items"] == 2
        assert row["merits"] == 990  # les quatre lots, pas seulement les trois d'avant ni le premier d'après
    finally:
        conn.close()


def test_a_hacked_holoscreen_is_an_action_and_operation_merits_belong_to_nobody(settings: Settings) -> None:
    """Un holo-écran repiraté paie une valeur fixe deux secondes après (mesuré, 11 piratages) ; le mode
    Opération, lui, paie un forfait à la base de première ligne qui n'est d'aucun système de la carte."""
    events = [
        _ev("18:00:00", "LoadGame", Commander="Secret", FID="F1", Ship="LakonMiner", Credits=1, Loan=0),
        _ev(
            "18:00:10",
            "Location",
            Docked=False,
            StarSystem="Target",
            SystemAddress=1002,
            StarPos=[10.0, 0.0, 0.0],
            ControllingPower="Li Yong-Rui",
            Powers=["Li Yong-Rui"],
            PowerplayState="Fortified",
        ),
        _ev("18:05:00", "HoloscreenHacked", PowerBefore="Li Yong-Rui", PowerAfter="A. Lavigny-Duval"),
        _ev("18:05:02", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=121, TotalMerits=121),
        _ev("18:06:00", "HoloscreenHacked", PowerBefore="Yuri Grom", PowerAfter="A. Lavigny-Duval"),
        _ev("18:06:02", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=121, TotalMerits=242),
        # bascule en mode Opération : le forfait de la base de première ligne n'appartient à aucune activité
        _ev("18:10:00", "GameModeChange", GameMode="Operation"),
        _ev("18:12:00", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=1500, TotalMerits=1742),
        _ev("18:20:00", "GameModeChange", GameMode="MainGame"),
        _ev("18:25:00", "HoloscreenHacked", PowerBefore="Li Yong-Rui", PowerAfter="A. Lavigny-Duval"),
        _ev("18:25:02", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=121, TotalMerits=1863),
        _ev("18:30:00", "Shutdown"),
    ]
    write_journal(settings.journal_dir, "Journal.2026-09-14T180000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, RULES)
        rows = conn.execute(
            "SELECT detail, merits FROM handins WHERE kind = 'holoscreen' ORDER BY handed_at"
        ).fetchall()
        assert [(r["detail"], r["merits"]) for r in rows] == [
            ("Li Yong-Rui", 121),
            ("Yuri Grom", 121),  # la puissance affichée avant ne change pas ce que ça paie
            ("Li Yong-Rui", 121),
        ]
        # les 1 500 du mode Opération ne sont allés nulle part
        total = conn.execute("SELECT COALESCE(SUM(merits), 0) FROM handins").fetchone()[0]
        assert total == 363
    finally:
        conn.close()


def test_only_murder_pays_among_crimes(settings: Settings) -> None:
    """Les voies de fait qui précèdent un meurtre ne paient rien, et ne vident pas la file des ventes ;
    le meurtre, lui, paie (mesuré, 25 meurtres aux signaux d'émissions de puissance)."""
    events = [
        _ev("18:00:00", "LoadGame", Commander="Secret", FID="F1", Ship="LakonMiner", Credits=1, Loan=0),
        _ev(
            "18:00:10",
            "Location",
            Docked=False,
            StarSystem="Ennemi",
            SystemAddress=1002,
            StarPos=[10.0, 0.0, 0.0],
            ControllingPower="Li Yong-Rui",
            Powers=["Li Yong-Rui"],
            PowerplayState="Exploited",
        ),
        _ev("18:05:00", "CommitCrime", CrimeType="assault", Victim="Un pilote", Faction="Une faction", Fine=200),
        _ev("18:05:30", "CommitCrime", CrimeType="murder", Victim="Un pilote", Faction="Une faction", Fine=5000),
        _ev("18:05:31", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=242, TotalMerits=242),
        _ev("18:10:00", "Shutdown"),
    ]
    write_journal(settings.journal_dir, "Journal.2026-09-14T180000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, RULES)
        rows = conn.execute("SELECT detail, merits FROM handins WHERE kind = 'crime_kill'").fetchall()
        assert [(r["detail"], r["merits"]) for r in rows] == [("Une faction", 242)]  # le meurtre seul
    finally:
        conn.close()


def test_lost_races_keeps_the_last_of_two_lines_that_start_alike() -> None:
    """Deux événements partis du même total sont une course ; seul le dernier a compté."""
    rows = [
        {"event_id": 1, "event": "PowerplayMerits", "payload": json.dumps({"MeritsGained": 10, "TotalMerits": 110})},
        {"event_id": 2, "event": "PowerplayMerits", "payload": json.dumps({"MeritsGained": 20, "TotalMerits": 130})},
        {"event_id": 3, "event": "PowerplayMerits", "payload": json.dumps({"MeritsGained": 25, "TotalMerits": 135})},
        {"event_id": 4, "event": "Powerplay", "payload": json.dumps({"Merits": 135})},
        # après le relevé, le compte rouvre : ce total de départ ne contredit plus rien
        {"event_id": 5, "event": "PowerplayMerits", "payload": json.dumps({"MeritsGained": 20, "TotalMerits": 130})},
    ]
    assert trials.lost_races(rows) == frozenset({2})


def test_merits_pair_even_when_the_game_pays_far_below_the_law(settings: Settings) -> None:
    """A low but plausible award matches its sale. A subsequent scan award falls below the pairing threshold."""
    events = [
        _ev("18:00:00", "LoadGame", Commander="Secret", FID="F1", Ship="LakonMiner", Credits=1, Loan=0),
        # les 94 t de platine raffinées en vol, avant l'amarrage : les deux ventes sont du minerai
        *(_ev("18:00:05", "MiningRefined", Type="$platinum_name;") for _ in range(94)),
        _ev(
            "18:00:10",
            "Location",
            Docked=True,
            StationName="Fiction Dock",
            StationType="Coriolis",
            MarketID=300,
            StarSystem="Deep",
            SystemAddress=1005,
            StarPos=[20.0, 0.0, 0.0],
            ControllingPower="Nakato Kaine",
            Powers=["Nakato Kaine"],
            PowerplayState="Fortified",
        ),
        _ev(
            "18:10:00",
            "MarketSell",
            MarketID=300,
            Type="platinum",
            Count=90,
            SellPrice=220000,
            TotalSale=19800000,
            AvgPricePaid=0,
        ),
        _ev("18:10:01", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=5400, TotalMerits=5400),
        # la vente suivante n'a rien rapporté : un mérite de scan ne doit pas lui être attribué
        _ev(
            "18:10:30",
            "MarketSell",
            MarketID=300,
            Type="platinum",
            Count=4,
            SellPrice=220000,
            TotalSale=880000,
            AvgPricePaid=0,
        ),
        _ev("18:10:33", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=6, TotalMerits=5406),
        _ev("18:20:00", "Shutdown"),
    ]
    write_journal(settings.journal_dir, "Journal.2026-09-16T180000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, RULES)
        sales = {row["tons"]: row["merits"] for row in conn.execute("SELECT tons, merits FROM sales")}
        # un tiers de la loi du niveau sans pénalité (SSP High / BFP Very High : 2/3 × 1/2), dans la bande
        assert sales[90] == 5400
        assert sales[4] is None  # moins de 0,01 fois la loi : hors bande, rien n'est attribué
    finally:
        conn.close()
    # la bande est en fraction de la loi livrée, celle du niveau sans pénalité : 0,1 à 1,5 (0,2 à 3,0 quand elle était
    # livrée au niveau Standard / Very High, la moitié)
    assert RULES.verification.merits_pairing_ratio_low == 0.1
    assert RULES.verification.merits_pairing_ratio_high == 1.5


def test_best_loops_rank_deposits_by_their_mining_rate(settings: Settings) -> None:
    """Le taux de minage juge le gisement, le taux de boucle ce que l'heure de jeu a rapporté."""
    conn = _prepare(settings)
    try:
        loops = trials.best_loops(conn)
        assert len(loops) == 1
        loop = loops[0]
        assert loop["star_system"] == "Target" and loop["body_name"] == "Target 2 A Ring"
        # mérites de la boucle rapportés au temps miné, puis au temps de boucle : le premier est le plus haut
        assert loop["mining_per_hour"] == 787.3 and loop["measured_per_hour"] == 585.6
        assert loop["mined_share"] == 0.744  # le reste de la boucle : trajet, amarrage, vente
        # une session plus courte que le minimum des règles ne sert pas de référence
        assert trials.best_loops(conn, min_seconds=3600) == []
        # le journal des boucles porte les deux taux
        ledger = trials.prediction_ledger(conn)
        assert ledger[0]["mining_per_hour"] == 787.3 and ledger[0]["mined_share"] == 0.744
        # et la synthèse d'un système dit ce que le gisement paie par heure minée
        summary = trials.summarize(conn, 1002).as_dict()
        assert summary["merits_per_hour_mining"] == 885.0  # 17,7 t/h au tarif mesuré de 50 mérites/t
        assert "mérites/h au minage" in trials.summary_line(summary)
    finally:
        conn.close()


def test_the_trials_summary_says_what_you_sold_and_what_it_paid(settings: Settings) -> None:
    """« Tes sessions ici » doit dire combien de mérites, pour combien de tonnes, de quoi, à quel prix."""
    conn = _prepare(settings)
    try:
        summary = trials.summarize(conn, 1002).as_dict()
        assert summary["sold_by"]["platinum"]["tons"] == 8.0
        assert summary["sold_by"]["platinum"]["merits"] == 400.0
        assert summary["sold_by"]["platinum"]["credits"] == 480_000.0  # 60 000 cr/t sur 8 t
        assert summary["merit_values"] == [400]
        # contrôle : ce que tes ventes ont payé, rapporté aux mérites attendus (le rendement mesuré ici y est déjà)
        assert summary["expected_merits"] > 0 and summary["expected_paid"] == 400
        assert summary["control_ratio"] == round(400 / summary["expected_merits"], 3) == pytest.approx(1.0, abs=0.005)
    finally:
        conn.close()


def test_donation_merits_are_not_credited_again_to_the_delivery_that_follows(settings: Settings) -> None:
    """Consecutive donation payments remain distinct from the following delivery."""
    faction = "M.A. Faction Corp."
    events = [
        _ev("16:00:00", "LoadGame", Commander="Secret", FID="F1", Ship="Anaconda", Credits=1, Loan=0),
        _ev(
            "16:00:10",
            "Location",
            Docked=True,
            StationName="Willow Colony",
            StationType="Outpost",
            MarketID=100,
            StarSystem="Rivale",
            SystemAddress=900,
            StarPos=[0.0, 0.0, 0.0],
            ControllingPower="Li Yong-Rui",
            Powers=["Li Yong-Rui"],
            PowerplayState="Exploited",
        ),
        _ev(
            "16:14:00",
            "MissionAccepted",
            Faction=faction,
            Name="Mission_AltruismCredits",
            MissionID=1,
            Donation="500000",
        ),
        _ev(
            "16:14:05",
            "MissionAccepted",
            Faction=faction,
            Name="Mission_AltruismCredits",
            MissionID=2,
            Donation="500000",
        ),
        _ev(
            "16:14:10",
            "MissionAccepted",
            Faction=faction,
            Name="Mission_AltruismCredits",
            MissionID=3,
            Donation="800000",
        ),
        _ev(
            "16:15:00",
            "MissionCompleted",
            Faction=faction,
            Name="Mission_AltruismCredits_name",
            MissionID=1,
            Donated=500000,
        ),
        _ev("16:15:00", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=40, TotalMerits=1040),
        _ev(
            "16:15:06",
            "MissionCompleted",
            Faction=faction,
            Name="Mission_AltruismCredits_name",
            MissionID=2,
            Donated=500000,
        ),
        _ev("16:15:06", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=40, TotalMerits=1080),
        _ev(
            "16:15:10",
            "MissionCompleted",
            Faction=faction,
            Name="Mission_AltruismCredits_name",
            MissionID=3,
            Donated=800000,
        ),
        _ev("16:15:11", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=64, TotalMerits=1144),
        _ev("16:15:22", "PowerplayDeliver", Power="A. Lavigny-Duval", Type="lavignystrategicreports", Count=40),
        _ev("16:15:23", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=271, TotalMerits=1415),
        _ev("16:40:00", "Shutdown"),
    ]
    write_journal(settings.journal_dir, "Journal.2026-09-14T160000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, RULES)
        handin = conn.execute("SELECT items, merits FROM handins WHERE kind = 'power_delivery'").fetchone()
        assert handin["items"] == 40 and handin["merits"] == 271
        paid = [row["merits"] for row in conn.execute("SELECT merits FROM donations ORDER BY completed_at")]
        assert paid == [40, 40, 64]
    finally:
        conn.close()


def _docked_rival(stamp: str) -> dict[str, Any]:
    return _ev(
        stamp,
        "Location",
        Docked=True,
        StationName="Willow Colony",
        StationType="Outpost",
        MarketID=100,
        StarSystem="Rivale",
        SystemAddress=900,
        StarPos=[0.0, 0.0, 0.0],
        ControllingPower="Li Yong-Rui",
        Powers=["Li Yong-Rui"],
        PowerplayState="Exploited",
    )


def _donation_sale_events(donations: int, gains: int) -> list[dict[str, Any]]:
    events = [_ev("16:30:00", "LoadGame", Commander="Test", FID="F1", Ship="Anaconda"), _docked_rival("16:30:10")]
    events.extend(_ev("16:31:00", "MiningRefined", Type="tritium") for _ in range(4))
    events.append(
        _ev(
            "16:31:01",
            "MarketSell",
            MarketID=100,
            Type="tritium",
            Count=4,
            SellPrice=52312,
            TotalSale=209248,
            AvgPricePaid=0,
        )
    )
    for i in range(max(donations, gains)):
        stamp = f"16:31:{19 + i:02d}"
        if i < gains:
            payment = _ev(
                stamp, "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=81, TotalMerits=1000 + 81 * (i + 1)
            )
            events.append(payment)
        if i < donations:
            events.append(
                _ev(
                    stamp,
                    "MissionCompleted",
                    Name="Mission_AltruismCredits_name",
                    Faction="Faction",
                    MissionID=i + 1,
                    Donated=1_000_000,
                )
            )
        if i < gains:
            events.append(dict(payment))
    return events


@pytest.mark.parametrize(("donors", "awards"), [(0, 1), (2, 2), (3, 3), (2, 3), (1, 1)])
@pytest.mark.parametrize("mission_first", [False, True])
def test_nearby_credit_donations_and_a_quayside_sale_share_no_merit_event(settings, donors, awards, mission_first):
    events = _donation_sale_events(donors, awards) + [_ev("16:32:00", "Shutdown")]
    if mission_first:
        events.sort(key=lambda e: (e["timestamp"], e["event"] != "MissionCompleted"))
    write_journal(settings.journal_dir, "Journal.2026-09-14T163000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, RULES)
        sale = conn.execute("SELECT * FROM sales").fetchone()
        paid = conn.execute("SELECT merits,merits_event_id FROM donations WHERE merits IS NOT NULL").fetchall()
        assert sale["rule_expects"] == 0 and sale["quay_tons"] == 4
        assert sale["merits"] == (None if donors else 81)
        assert bool(sale["donation_overlap"]) == bool(donors)
        assert len(paid) == (donors if donors > 1 else 0)
        assert len({row["merits_event_id"] for row in paid}) == len(paid)
        assert all(row["merits"] == 81 for row in paid)
    finally:
        conn.close()


@pytest.mark.parametrize(("seconds_after", "overlaps"), [(15, True), (16, False)])
def test_donation_written_first_keeps_only_its_own_follow_window(settings, seconds_after, overlaps):
    events = _donation_sale_events(0, 0)
    events.append(_ev("16:31:05", "MissionCompleted", Donated=1_000_000, MissionID=1))
    events.append(_ev(f"16:31:{5 + seconds_after}", "PowerplayMerits", MeritsGained=81, TotalMerits=1081))
    events.append(_ev("16:32:00", "Shutdown"))
    write_journal(settings.journal_dir, "Journal.2026-09-14T163000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, RULES)
        sale = conn.execute("SELECT merits,donation_overlap FROM sales").fetchone()
        assert tuple(sale) == (None if overlaps else 81, int(overlaps))
        assert conn.execute("SELECT merits FROM donations").fetchone()[0] is None
        longer = dataclasses.replace(
            RULES, verification=dataclasses.replace(RULES.verification, donation_merits_lead_seconds=9)
        )
        assert trials.fingerprint(conn, settings, RULES) != trials.fingerprint(conn, settings, longer)
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("first", "second", "last_second", "sale_gain", "donation_gain"),
    [(81, 120, 19, None, None), (120, 81, 19, None, None), (81, 120, 39, 120, 81)],
)
def test_single_donation_cannot_set_its_own_rate_from_two_contested_gains(
    settings, first, second, last_second, sale_gain, donation_gain
):
    events = _donation_sale_events(0, 0) + [
        _ev("16:31:17", "MissionCompleted", MissionID=1, Donated=1_000_000),
        _ev("16:31:18", "PowerplayMerits", MeritsGained=first, TotalMerits=1000 + first),
        _ev(f"16:31:{last_second}", "PowerplayMerits", MeritsGained=second, TotalMerits=1000 + first + second),
        _ev("16:32:00", "Shutdown"),
    ]
    write_journal(settings.journal_dir, "Journal.2026-09-14T163000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, RULES)
        assert tuple(conn.execute("SELECT merits,donation_overlap FROM sales").fetchone()) == (
            sale_gain,
            int(sale_gain is None),
        )
        assert conn.execute("SELECT merits FROM donations").fetchone()[0] == donation_gain
    finally:
        conn.close()


def test_live_sale_waits_for_possible_donation_then_reports_only_established_awards(settings):
    from emerit import sheet
    from emerit.app import present
    from emerit.app.live import LiveTracker

    events = _donation_sale_events(0, 1)
    at = datetime.fromisoformat(events[-1]["timestamp"])
    tracker = LiveTracker(settings, RULES, clock=lambda: at + timedelta(minutes=1))
    tracker.feed_events(events)

    def docking(seconds):
        return tracker.snapshot(at + timedelta(seconds=seconds))["docking_sales"]

    for seconds in (0, 4, 5):
        current = docking(seconds)
        sale = current["sales"][-1]
        assert sale["merits"] is None and sale["payment_pending"]
        assert sheet.SALE_PAYMENT_PENDING in present.docking_sale(current, 900)[1]
    assert docking(6)["sales"][-1]["merits"] == 81
    tracker.feed_events([_ev("16:31:24", "MissionCompleted", MissionID=1, Donated=1_000_000)])
    current = docking(6)
    sale = current["sales"][-1]
    assert sale["merits"] is None and sale["donation_overlap"]
    assert sheet.SALE_DONATION_OVERLAP in sheet.sale_control(sale)
    assert sheet.SALE_DONATION_OVERLAP in present.sale_check(sale)[1]
    mixed = dict(current, sales=[dict(sale, merits=965, rule_expects=1, donation_overlap=0), sale])
    _, label = present.docking_sale(mixed, 900)
    assert "965" in label and sheet.SALE_DONATION_OVERLAP in label and "sans mérite" not in label


def test_donations_next_to_quayside_ore_preserve_an_independent_platinum_sale(settings):
    events = _donation_sale_events(0, 0)
    dock = events[1]
    events[1:2] = [dict(dock, Docked=False)]
    events[2:2] = [
        *[_ev("16:30:45", "MiningRefined", Type="platinum") for _ in range(4)],
        _ev("16:30:55", "Docked", StationName="Willow Colony", StationType="Outpost", MarketID=100),
        _ev(
            "16:30:56",
            "MarketSell",
            MarketID=100,
            Type="platinum",
            Count=4,
            SellPrice=250000,
            TotalSale=1000000,
            AvgPricePaid=0,
        ),
    ]
    for second, total in ((17, 1081), (19, 1162)):
        stamp = f"16:31:{second}"
        events.append(_ev(stamp, "MissionCompleted", Donated=1_000_000, MissionID=second))
        events.append(_ev(stamp, "PowerplayMerits", MeritsGained=81, TotalMerits=total))
    events += [_ev("16:31:22", "PowerplayMerits", MeritsGained=550, TotalMerits=1712), _ev("16:32:00", "Shutdown")]
    write_journal(settings.journal_dir, "Journal.2026-09-14T163000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, RULES)
        assert [tuple(r) for r in conn.execute("SELECT commodity,merits,rule_expects FROM sales ORDER BY sale_id")] == [
            ("platinum", 550, 1),
            ("tritium", None, 0),
        ]
        assert [r[0] for r in conn.execute("SELECT merits FROM donations")] == [81, 81]
    finally:
        conn.close()


def test_live_sale_uses_the_same_independent_donation_without_consuming_the_visit(settings):
    from emerit.app.live import LiveTracker

    events = _donation_sale_events(0, 0) + [
        _ev("16:31:15", "PowerplayMerits", MeritsGained=120, TotalMerits=1120),
        _ev("16:31:16", "MissionCompleted", MissionID=1, Donated=1_000_000),
        _ev("16:31:17", "PowerplayMerits", MeritsGained=81, TotalMerits=1201),
        _ev("16:32:20", "MissionCompleted", MissionID=2, Donated=1_000_000),
        _ev("16:32:21", "PowerplayMerits", MeritsGained=81, TotalMerits=1282),
    ]
    now = datetime.fromisoformat(events[-1]["timestamp"]) + timedelta(seconds=34)
    tracker = LiveTracker(settings, RULES, clock=lambda: now)
    tracker.feed_events(events)
    for _ in range(2):
        row = tracker.snapshot(now)["docking_sales"]["sales"][0]
        assert row["merits"] == 120 and not row["donation_overlap"]
    tracker.feed_events([_ev("16:33:00", "Shutdown")])
    assert [d.merits for d in tracker._deriver.donations] == [81, 81]
    assert tracker._deriver.sales[0].merits == 120


def test_donation_matches_only_its_part_of_a_combined_assignment_award(settings):
    events = [_docked_rival("16:30:10"), _ev("16:30:11", "Powerplay", Merits=1000)]
    for gain, total in ((2881, 3881), (2800, 6681), (81, 6762)):
        events.append(_ev("16:31:00", "PowerplayMerits", MeritsGained=gain, TotalMerits=total))
    events += [
        _ev("16:31:01", "MissionCompleted", Donated=1_000_000, MissionID=1),
        _ev("16:32:00", "PowerplayMerits", MeritsGained=10, TotalMerits=3891),
        _ev("16:33:00", "Shutdown"),
    ]
    write_journal(settings.journal_dir, "Journal.2026-09-14T163000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, RULES)
        assert conn.execute("SELECT merits FROM donations").fetchone()[0] == 81
        assert conn.execute("SELECT merits FROM handins WHERE kind='assignment'").fetchone()[0] == 2800
    finally:
        conn.close()


def test_a_delivery_paid_just_before_a_donation_keeps_its_merits(settings: Settings) -> None:
    """Revue du 26 septembre 2026 : les mérites tombés dans la foulée d'une remise sont les siens, un don rendu
    quelques secondes après ne les reprend pas (le don a les siens, dans la seconde de sa mission)."""
    faction = "M.A. Faction Corp."
    events = [
        _ev("16:30:00", "LoadGame", Commander="Secret", FID="F1", Ship="Anaconda", Credits=1, Loan=0),
        _docked_rival("16:30:10"),
        _ev("16:32:40", "PowerplayDeliver", Power="A. Lavigny-Duval", Type="lavignystrategicreports", Count=83),
        _ev("16:32:41", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=566, TotalMerits=1566),
        _ev(
            "16:32:43",
            "MissionAccepted",
            Faction=faction,
            Name="Mission_AltruismCredits",
            MissionID=1,
            Donation="1000000",
        ),
        _ev(
            "16:32:45",
            "MissionCompleted",
            Faction=faction,
            Name="Mission_AltruismCredits_name",
            MissionID=1,
            Donated=1000000,
        ),
        _ev("16:32:46", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=81, TotalMerits=1647),
        _ev("16:40:00", "Shutdown"),
    ]
    write_journal(settings.journal_dir, "Journal.2026-09-14T163000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, RULES)
        handin = conn.execute("SELECT merits FROM handins WHERE kind = 'power_delivery'").fetchone()
        assert handin["merits"] == 566
        assert [row["merits"] for row in conn.execute("SELECT merits FROM donations")] == [81]
    finally:
        conn.close()


def test_a_donation_too_small_to_pay_does_not_take_the_merits_of_the_next_delivery(settings: Settings) -> None:
    """Un don de 10 000 crédits ne vaut pas un mérite ; la livraison rendue huit secondes après garde les siens."""
    faction = "M.A. Faction Corp."
    events = [
        _ev("16:30:00", "LoadGame", Commander="Secret", FID="F1", Ship="Anaconda", Credits=1, Loan=0),
        _docked_rival("16:30:10"),
        _ev(
            "16:32:34",
            "MissionAccepted",
            Faction=faction,
            Name="Mission_AltruismCredits",
            MissionID=1,
            Donation="10000",
        ),
        _ev(
            "16:32:36",
            "MissionCompleted",
            Faction=faction,
            Name="Mission_AltruismCredits_name",
            MissionID=1,
            Donated=10000,
        ),
        _ev("16:32:44", "PowerplayDeliver", Power="A. Lavigny-Duval", Type="lavignystrategicreports", Count=83),
        _ev("16:32:45", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=566, TotalMerits=1566),
        _ev("16:40:00", "Shutdown"),
    ]
    write_journal(settings.journal_dir, "Journal.2026-09-14T163000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, RULES)
        handin = conn.execute("SELECT merits FROM handins WHERE kind = 'power_delivery'").fetchone()
        assert handin["merits"] == 566
        assert [row["merits"] for row in conn.execute("SELECT merits FROM donations")] == [None]
    finally:
        conn.close()


def test_the_tonnes_that_pay_leave_the_hold_first(settings: Settings) -> None:
    """A partial sale consumes eligible ore before the last, unpaid tonne refined at the station."""
    events = [
        _ev("10:00:00", "LoadGame", Commander="Secret", FID="F1", Ship="Type8", Credits=1, Loan=0),
        _ev(
            "10:00:05",
            "Location",
            StarSystem="Rivale",
            SystemAddress=900,
            StarPos=[0.0, 0.0, 0.0],
            ControllingPower="Li Yong-Rui",
            Powers=["Li Yong-Rui"],
            PowerplayState="Exploited",
        ),
        _ev(
            "10:01:00",
            "SupercruiseExit",
            StarSystem="Rivale",
            SystemAddress=900,
            Body="Rivale 1 A Ring",
            BodyType="PlanetaryRing",
        ),
        *[_ev(f"10:0{2 + i}:00", "MiningRefined", Type="$tritium_name;", Type_Localised="Tritium") for i in range(4)],
        _ev(
            "10:20:00",
            "Docked",
            StationName="Willow Colony",
            StationType="Outpost",
            MarketID=100,
            StarSystem="Rivale",
            SystemAddress=900,
        ),
        _ev("10:20:30", "MiningRefined", Type="$tritium_name;", Type_Localised="Tritium"),  # à quai
        _ev(
            "10:21:00",
            "MarketSell",
            MarketID=100,
            Type="tritium",
            Count=1,
            SellPrice=51000,
            TotalSale=51000,
            AvgPricePaid=0,
        ),
        _ev("10:21:01", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=42, TotalMerits=1042),
        _ev(
            "10:21:30",
            "MarketSell",
            MarketID=100,
            Type="tritium",
            Count=4,
            SellPrice=51000,
            TotalSale=204000,
            AvgPricePaid=0,
        ),
        _ev("10:21:31", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=126, TotalMerits=1168),
        _ev("10:30:00", "Shutdown"),
    ]
    write_journal(settings.journal_dir, "Journal.2026-09-14T100000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, RULES)
        rows = conn.execute("SELECT tons, quay_tons FROM sales WHERE commodity = 'tritium' ORDER BY sold_at").fetchall()
        assert [(r["tons"], r["quay_tons"]) for r in rows] == [(1, 0), (4, 1)]
    finally:
        conn.close()
