# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Generated surface-mining scenarios for vehicle holds, rig rates, transfers and sale attribution."""

from __future__ import annotations

import dataclasses
import json
import math
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from emerit import candidates as engine
from emerit import loops, mining_loops, score, trials
from emerit.collector import run_backfill
from emerit.config import Settings
from emerit.records import MarketItem
from emerit.rules import load_rules
from emerit.storage import db, repo
from tests.conftest import write_journal
from tests.test_candidates import NOW, _ago, _station, _system

RULES = load_rules()
POWER = "Arissa Lavigny-Duval"
SUPPORT, TARGET = 9201, 9202
AMBER = {"StationName": "Amber Quay", "StationType": "Outpost", "MarketID": 9_100_001}
REFINED = {"Type": "$thortveitite_name;", "Type_Localised": "Thortvéitite"}
START = datetime(2026, 7, 4, 8, 30, tzinfo=UTC)


def _at(seconds: float) -> str:
    return (START + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ev(seconds: float, event: str, **fields: Any) -> dict[str, Any]:
    return {"timestamp": _at(seconds), "event": event, **fields}


def _law(tons: int, price: int, advantage: float = 0.10) -> int:
    base = math.floor(RULES.score.acquisition_coefficient * tons * price / 1000.0 + 1e-9)
    return math.floor((1.0 + advantage) * base + 1e-9)


def _collection(start: float, tons: int = 12) -> list[dict[str, Any]]:
    """Une récolte : la raffinerie du Rhino rend une tonne par seconde."""
    return [_ev(start + second, "MiningRefined", **REFINED) for second in range(tons)]


def _arrival(seconds: float, capacity: int = 214) -> list[dict[str, Any]]:
    support = {"ControllingPower": POWER, "Powers": [POWER], "PowerplayState": "Fortified"}
    return [
        _ev(seconds, "LoadGame", Commander="Test", FID="F1", Ship="LakonMiner", ShipID=23, Credits=1, Loan=0),
        _ev(seconds + 1, "Loadout", Ship="lakonminer", ShipID=23, CargoCapacity=capacity, Modules=[]),
        _ev(seconds + 2, "Location", StarSystem="Appui", SystemAddress=SUPPORT, StarPos=[0.0, 0.0, 0.0], Docked=False,
            **support),
        _ev(seconds + 3, "Cargo", Vessel="Ship", Count=0, Inventory=[]),
        _ev(seconds + 300, "SupercruiseExit", StarSystem="Appui", SystemAddress=SUPPORT, Body="Rocher", BodyID=6,
            BodyType="Planet"),
    ]  # fmt: skip


def _sale(seconds: float, tons: int, merits: int) -> list[dict[str, Any]]:
    target = {"Powers": [POWER], "PowerplayState": "Unoccupied"}
    return [
        _ev(seconds, "FSDJump", StarSystem="Cible", SystemAddress=TARGET, StarPos=[17.0, 0.0, 0.0], **target),
        _ev(seconds + 240, "Docked", StarSystem="Cible", SystemAddress=TARGET, **AMBER),
        _ev(seconds + 270, "MarketSell", MarketID=AMBER["MarketID"], Type="thortveitite", Count=tons,
            SellPrice=340_000, TotalSale=tons * 340_000, AvgPricePaid=0),
        _ev(seconds + 271, "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=merits,
            TotalMerits=1_000_000 + merits),
        _ev(seconds + 300, "Shutdown"),
    ]  # fmt: skip


def _derive(settings: Settings, events: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    write_journal(settings.journal_dir, "Journal.2026-07-04T083000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        repo.set_squadron_state(
            conn,
            {"name": "IVY", "faction": "Ivy Survey", "principal": "powerplay_merits", "faction_advantage": "mining",
             "joined_at": "2026-06-10T09:00:00Z"},
        )  # fmt: skip
        trials.rebuild(conn, settings, RULES)
        sessions = [dict(r) for r in conn.execute("SELECT * FROM mining_sessions ORDER BY started_at")]
        sales = [dict(r) for r in conn.execute("SELECT * FROM sales ORDER BY sold_at")]
    finally:
        conn.close()
    return sessions, sales


def test_a_rhino_sortie_is_a_planetary_session_and_its_full_hold_keeps_what_its_refinery_returns(
    settings: Settings,
) -> None:
    events = _arrival(0)
    events.append(_ev(540, "LaunchSRV", SRVType="mev_rhino", SRVType_Localised="VRS Rhino", ID=28,
                      PlayerControlled=True))  # fmt: skip
    events.append(_ev(545, "Cargo", Vessel="SRV", Count=0))
    for k in range(6):  # 72 t : la soute du Rhino est pleine
        events += _collection(900 + 177 * k)
    events.append(_ev(900 + 177 * 5 + 12, "Cargo", Vessel="SRV", Count=72))
    events.append(_ev(1980, "CargoTransfer", Transfers=[{"Type": "thortveitite", "Count": 72, "Direction": "toship"}]))
    events += [
        _ev(1980, "MiningRefined", **REFINED) for _ in range(3)
    ]  # rendues dans la seconde, traitées soute pleine
    events += _collection(2040)
    events.append(_ev(2400, "DockSRV", SRVType="mev_rhino", ID=28))
    events.append(_ev(2404, "Cargo", Vessel="Ship", Count=87))
    paid = _law(84, 340_000)
    events += _sale(2460, 87, paid)
    sessions, sales = _derive(settings, events)
    (session,) = sessions
    assert session["vehicle"] == "mev_rhino" and session["tools"] == "mev_rhino"
    assert session["body_name"] == "Rocher" and session["body_id"] == 6 and session["star_system"] == "Appui"
    assert session["started_at"] == _at(540) and session["ended_at"] == _at(2400)
    assert session["end_reason"] == "retour à bord" and session["duration_s"] == 1860 and session["tons"] == 87
    assert session["collections"] == 7 and session["rigs"] == 2  # la rafale de 3 t n'est pas une récolte pleine
    assert session["tons_per_hour"] == pytest.approx(87 / (1860 / 3600), abs=0.1)
    assert session["prospectors"] == 0 and session["collectors"] == 0
    (sale,) = sales
    assert sale["tons"] == 87 and sale["backlog_tons"] == 3 and sale["from_carrier"] == 0
    assert (
        sale["pp_activity"] == "acquisition" and sale["rule_expects"] == 1 and sale["mined_system_address"] == SUPPORT
    )
    assert sale["merits"] == paid == sale["expected_merits"]
    assert paid < _law(87, 340_000)  # ce qu'Emerit attendait avant, sans la soute du Rhino


def test_a_transfer_from_the_rhino_to_the_ship_is_not_a_carrier_transfer(settings: Settings) -> None:
    events = _arrival(0)
    events.append(_ev(540, "LaunchSRV", SRVType="mev_rhino", ID=28, PlayerControlled=True))
    for k in range(3):
        events += _collection(900 + 177 * k)
    events.append(_ev(1500, "CargoTransfer", Transfers=[{"Type": "thortveitite", "Count": 36, "Direction": "toship"}]))
    events.append(_ev(1560, "DockSRV", SRVType="mev_rhino", ID=28))
    events.append(_ev(1564, "Cargo", Vessel="Ship", Count=36))
    paid = _law(36, 340_000)
    events += _sale(1600, 36, paid)
    sessions, sales = _derive(settings, events)
    (sale,) = sales
    assert sale["from_carrier"] == 0 and sale["backlog_tons"] == 0 and sale["rule_expects"] == 1
    assert sale["merits"] == paid == sale["expected_merits"]
    assert sessions[0]["collections"] == 3 and sessions[0]["rigs"] == 2


def _resume_in_rhino(**location: Any) -> list[dict[str, Any]]:
    position = dict(
        StarSystem="Appui",
        SystemAddress=SUPPORT,
        Body="Rocher",
        BodyID=6,
        Docked=False,
        InSRV=True,
        ControllingPower=POWER,
        Powers=[POWER],
        PowerplayState="Fortified",
    )
    return [
        _ev(1800, "LoadGame", Ship="MEV_Rhino", ShipID=28),
        _ev(1802, "Location", **(position | location)),
    ]


@pytest.mark.parametrize("explicit_shutdown", [True, False])
def test_resumed_rhino_transfers_keep_ship_hold_sale_and_measured_time(settings: Settings, explicit_shutdown) -> None:
    from emerit.app.live import LiveTracker

    transfer = {"Type": "thortveitite", "Direction": "toship"}
    events = _arrival(0) + [_ev(540, "LaunchSRV", SRVType="mev_rhino")] + _collection(900)
    events += [_ev(930, "CargoTransfer", Transfers=[transfer | {"Count": 8}])]
    if explicit_shutdown:
        events.append(_ev(960, "Shutdown"))
    events += _resume_in_rhino() + [_ev(1810, "CargoTransfer", Transfers=[transfer | {"Count": 4}])]
    tracker = LiveTracker(settings, RULES, clock=lambda: START + timedelta(hours=1))
    tracker.feed_events(events)
    state = tracker.snapshot(START + timedelta(hours=1))
    assert state["hold"] == {"thortveitite": 12} and state["cargo_count"] == 12
    assert state["vehicle"]["launched_at"] == _at(540) and state["vehicle"]["count"] == 0
    events += _collection(1900, 3) + [_ev(1960, "DockSRV", SRVType="mev_rhino")]
    paid = _law(15, 340_000)
    sessions, (sale,) = _derive(settings, events + _sale(2200, 15, paid))
    assert sale["from_carrier"] == 0 and sale["rule_expects"] == 1
    assert sale["merits"] == sale["expected_merits"] == paid
    assert sale["loop_s"] is None and sale["merits_per_hour"] is None
    assert {s["vehicle_launched_at"] for s in sessions} == {_at(540)}
    assert [(s["ship"], s["body_id"], s["tons"], s["started_at"]) for s in sessions] == [
        ("lakonminer", 6, 12, _at(540)),
        ("lakonminer", 6, 3, _at(1900)),
    ]


@pytest.mark.parametrize("location", [{}, {"Body": "Autre", "BodyID": 5}, {"SystemAddress": TARGET}])
def test_srv_location_without_matching_launch_preserves_only_observed_cargo(settings: Settings, location) -> None:
    from emerit.app import present
    from emerit.app.live import LiveTracker

    events = _arrival(0)
    if location:
        events += [_ev(540, "LaunchSRV", SRVType="mev_rhino")] + _collection(900)
    tracker = LiveTracker(settings, RULES, clock=lambda: START + timedelta(hours=1))
    tracker.feed_events(
        events
        + _resume_in_rhino(**location)
        + [_ev(1810, "CargoTransfer", Transfers=[{"Type": "thortveitite", "Direction": "toship", "Count": 4}])]
    )
    state = tracker.snapshot(START + timedelta(hours=1))
    assert state["hold"] == {"thortveitite": 4} and state["cargo_count"] == 4
    vehicle = state["vehicle"]
    assert vehicle["count"] is None and vehicle["room"] is None and vehicle["launched_at"] is None
    assert "?/72" in present.hold_summary(None, state)["text"]
    tracker.feed_events([_ev(1830, "Cargo", Vessel="SRV", Count=7), _ev(1840, "DockSRV")])
    assert tracker.snapshot(START + timedelta(hours=1))["cargo_count"] == 11


def test_srv_inventory_read_between_login_and_location_replaces_the_last_count(settings: Settings) -> None:
    from emerit.app.live import LiveTracker

    events = _arrival(0) + [_ev(540, "LaunchSRV", SRVType="mev_rhino")] + _collection(900)
    login, location = _resume_in_rhino()
    events += [
        login,
        _ev(1801, "Cargo", Vessel="SRV", Count=5),
        location,
        _ev(1810, "CargoTransfer", Transfers=[{"Type": "thortveitite", "Direction": "toship", "Count": 4}]),
    ]
    tracker = LiveTracker(settings, RULES, clock=lambda: START + timedelta(hours=1))
    tracker.feed_events(events)
    state = tracker.snapshot(START + timedelta(hours=1))
    assert state["vehicle"]["count"] == 1 and state["cargo_count"] == 4


def test_empty_ship_at_login_keeps_ore_still_carried_by_the_rhino(settings: Settings) -> None:
    events = _arrival(0) + [_ev(540, "LaunchSRV", SRVType="mev_rhino")] + _collection(900)
    login, position = _resume_in_rhino()
    events += [
        login,
        _ev(1801, "Cargo", Vessel="Ship", Count=0, Inventory=[]),
        position,
        _ev(1810, "CargoTransfer", Transfers=[{"Type": "thortveitite", "Direction": "toship", "Count": 12}]),
        _ev(1830, "DockSRV", SRVType="mev_rhino"),
    ]
    _, (sale,) = _derive(settings, events + _sale(2200, 12, _law(12, 340_000)))
    assert sale["mined"] == 1 and sale["rule_expects"] == 1 and sale["from_carrier"] == 0
    assert sale["loop_s"] is None and sale["merits"] == _law(12, 340_000)


def _reconnected_sortie(settings: Settings, initial: str | None, resumed: str | None) -> None:
    events = _arrival(0) + [_ev(540, "LaunchSRV", SRVType="mev_rhino")]
    if initial is None:
        events[0].pop("FID")
    else:
        events[0]["FID"] = initial
    for at in (900, 1077, 1254):
        events += _collection(at)
    login, location = _resume_in_rhino()
    if resumed is not None:
        login["FID"] = resumed
    events += [login, location]
    # A short last segment still witnesses the physical return.
    events += _collection(1850) + [_ev(1996, "DockSRV", SRVType="mev_rhino")]
    sessions, _ = _derive(settings, events)
    assert [s["rigs"] for s in sessions] == [2, None]


@pytest.mark.parametrize("profile", ["F1", None], ids=["identified", "anonymous"])
def test_physical_sortie_counts_setup_and_return_once_across_reconnect(settings: Settings, profile) -> None:
    _reconnected_sortie(settings, profile, profile)
    conn = db.connect(settings.db_path)
    try:
        local = trials.summarize(conn, SUPPORT, vehicle=True)
        global_measurement = score.calibrate(conn, RULES).rhino
        assert local.rhino == global_measurement and local.rhino is not None
        assert local.vehicle_sessions == local.rhino.sorties == 1
        assert local.rhino.setup_seconds == 360 and local.rhino.end_seconds == 135
        assert local.sortie_rate_per_rig is None
    finally:
        conn.close()


@pytest.mark.parametrize("profile", [None, "F2"], ids=["unknown", "different"])
def test_reconnect_cannot_inherit_another_commanders_measurement(settings: Settings, profile) -> None:
    _reconnected_sortie(settings, "F1", profile)
    conn = db.connect(settings.db_path)
    try:
        local = trials.summarize(conn, SUPPORT, vehicle=True)
        assert local.rhino is score.calibrate(conn, RULES).rhino is None
        assert local.rig_tons == local.vehicle_sessions == 0
    finally:
        conn.close()


def test_unknown_srv_model_does_not_supply_an_asteroid_rate(settings: Settings) -> None:
    events = _arrival(0) + [_resume_in_rhino()[1]]
    for at in (1900, 2077, 2254):
        events += _collection(at)
    sessions, _ = _derive(settings, events + [_ev(2700, "DockSRV")])
    assert [(s["vehicle"], s["vehicle_launched_at"], s["rigs"]) for s in sessions] == [("srv", None, None)]
    conn = db.connect(settings.db_path)
    try:
        assert not score.calibrate(conn, RULES).session_samples
    finally:
        conn.close()


def test_docked_location_at_login_keeps_a_real_carrier_withdrawal(settings: Settings) -> None:
    transfer = {"Type": "thortveitite", "Count": 12}
    events = _arrival(0) + [_ev(540, "LaunchSRV", SRVType="mev_rhino")] + _collection(900)
    events += _resume_in_rhino(InSRV=False, Docked=True, StationType="FleetCarrier", MarketID=21)
    events += [
        _ev(1810, "CargoTransfer", Transfers=[transfer | {"Direction": "tocarrier"}]),
        _ev(1820, "CargoTransfer", Transfers=[transfer | {"Direction": "toship"}]),
    ]
    _, (sale,) = _derive(settings, events + _sale(2200, 12, 0))
    assert sale["from_carrier"] == 1 and sale["rule_expects"] == 0


def test_a_trial_sortie_measures_no_rate(settings: Settings) -> None:
    events = _arrival(0)
    events.append(_ev(540, "LaunchSRV", SRVType="mev_rhino", ID=28, PlayerControlled=True))
    events += _collection(1900, tons=11)
    events.append(_ev(2100, "DockSRV", SRVType="mev_rhino", ID=28))
    events.append(_ev(2104, "Cargo", Vessel="Ship", Count=11))
    events += _sale(2200, 11, _law(11, 340_000))
    sessions, sales = _derive(settings, events)
    assert sessions[0]["collections"] == 1 and sessions[0]["rigs"] is None
    assert sales[0]["merits"] == sales[0]["expected_merits"]
    conn = db.connect(settings.db_path)
    try:
        summary = trials.summarize(conn, SUPPORT)
        assert summary.sessions == 0 and summary.vehicle_sessions == 0
        assert "planetary" not in score.calibrate(conn, RULES).tons_per_hour
    finally:
        conn.close()


def test_the_rhino_rules_read_the_rigs_from_the_pace_of_the_collections() -> None:
    """Un cycle de foreuse de 5,9 min (mesuré) : une récolte toutes les 5,9 min, c'est une foreuse ; toutes les 2,95, deux.
    Un écart plus long qu'un cycle (un gisement épuisé, un détour) est une pause, écartée ; l'écart moyen des autres
    donne les foreuses (D217) ; en deçà de trois récoltes, aucun rythme."""
    rhino = RULES.rhino
    assert rhino.vehicles == {"mev_rhino": 72} and rhino.max_rigs == 6 and rhino.rig_chunks == 12
    assert rhino.rig_cycle_minutes == 5.9 and rhino.min_collections == 3 and "edfieldmanual" in rhino.source
    assert rhino.mines("MEV_Rhino") and not rhino.mines("testbuggy") and rhino.capacity("mev_rhino") == 72
    # One long stop interrupts a regular two-rig cycle.
    assert rhino.rigs([2.8, 3.2, 8.0, 2.9, 3.1]) == 2
    assert rhino.rigs([5.9, 6.1]) == 1 and rhino.rigs([1.0, 1.0, 0.9]) == 6 and rhino.rigs([3.0]) is None


def test_the_rig_projection_extrapolates_your_rate_per_rig() -> None:
    """160 t/h à deux foreuses, c'est 80 t/h par foreuse : la fiche dit ce que trois à six en donneraient."""
    summary = trials.TrialSummary(
        sessions=1, tons=128, mining_seconds=2880, vehicle_sessions=1, vehicle_seconds=2880, rig_tons=128,
        rig_seconds=2880 * 2,
    )  # fmt: skip
    projection = mining_loops.rig_projection(summary, RULES.rhino)
    assert projection is not None and projection.rigs == 2 and projection.tons_per_hour == 160.0
    assert projection.per_rig == 80.0 and projection.rate(6) == 480.0 and projection.rate(7) is None
    text = mining_loops.rig_projection_text(projection)
    assert text.startswith("débit du Rhino : 160 t/h sur ta sortie mesurée, ≈ 2 foreuses au rythme de tes récoltes")
    assert "3 foreuses ≈ 240 t/h, 4 ≈ 320, 5 ≈ 400, 6 ≈ 480" in text
    assert mining_loops.rig_projection(trials.TrialSummary(), RULES.rhino) is None


def _ground_world(conn: sqlite3.Connection) -> None:
    """Une cible inoccupée dont une station achète la thortvéitite, et un appui de ta puissance à 17 AL : un anneau
    glacé (diamants basse température, une session mesurée) et un corps rocheux posable où tu as mesuré une sortie du
    Rhino à deux foreuses."""
    _system(conn, TARGET, "Cible", None, "Unoccupied", x=0.0)
    _station(conn, TARGET * 10 + 1, TARGET, "Amber Quay", "L")
    repo.record_market_observations(
        conn,
        TARGET * 10 + 1,
        _ago(1),
        None,
        "ardent",
        [
            MarketItem("thortveitite", 340_000, 0, 469, 0),
            MarketItem("lowtemperaturediamond", 160_000, 0, 3, 0),
            # A higher price for an ore whose presence is still unconfirmed.
            MarketItem("monazite", 740_000, 0, 17, 0),
        ],
        None,
    )
    _system(conn, SUPPORT, "Appui", POWER, "Fortified", x=17.0)
    repo.upsert_body_rings(
        conn, SUPPORT, "Appui", 3, "Appui 3", "CommonResources", [{"name": "Appui 3 A Ring", "class": "eRingClass_Icy"}],
        100.0, _ago(2), "journal",
    )  # fmt: skip
    repo.upsert_ring_signals(
        conn, SUPPORT, "Appui", 3, "Appui 3 A Ring", {"lowtemperaturediamond": 4}, _ago(3), "journal"
    )
    repo.upsert_body(conn, SUPPORT, "Appui", 6, "Appui 1", "Rocky body", "rocky", True, 295.0, 0.64, _ago(3), "journal")
    repo.upsert_body_mining_locations(conn, SUPPORT, "Appui", 6, "Appui 1", 21, _ago(3), "journal")
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " cycle_id, res_classes, res_drops, res_drop_list, last_res_drop, docked, first_event_id, last_event_id)"
        " VALUES (1, ?, 'Appui', ?, ?, 'FSDJump', 1, '[]', 0, '[]', NULL, '[]', 1, 1)",
        (SUPPORT, _ago(5), _ago(4)),
    )
    columns = (
        "session_id, visit_id, system_address, star_system, body_name, started_at, ended_at, end_reason, duration_s,"
        " tons, refined, prospected, prospect_summary, prospectors, collectors, tools, vehicle, collections, rigs"
    )
    conn.execute(
        f"INSERT INTO mining_sessions ({columns}) VALUES (1, 1, ?, 'Appui', 'Appui 3 A Ring', ?, ?, 'saut', 2221, 122,"
        " ?, 0, '{}', 0, 0, 'miningtoolv2_large', NULL, 0, NULL)",
        (SUPPORT, _ago(5), _ago(4.4), json.dumps({"lowtemperaturediamond": 122})),
    )
    conn.execute(
        f"INSERT INTO mining_sessions ({columns}) VALUES (2, 1, ?, 'Appui', 'Appui 1', ?, ?, 'retour à bord', 2880,"
        " 128, ?, 0, '{}', 0, 0, 'mev_rhino', 'mev_rhino', 11, 2)",
        (SUPPORT, _ago(4.3), _ago(3.4), json.dumps({"thortveitite": 128})),
    )


def test_the_ground_ore_of_a_support_is_offered_in_acquisition_at_its_measured_rate(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    """La méthode planétaire évaluée, l'appui propose la thortvéitite de son corps rocheux, au débit de ta sortie du
    Rhino là-bas (et pas à celui de l'anneau) ; la fiche dit les foreuses et ce que d'autres donneraient. Sans elle, le
    minage reste en anneau."""
    _ground_world(conn)
    ground = dataclasses.replace(settings, mining_methods=frozenset({"laser", "planetary"}))
    mixed = engine.evaluate_one(
        conn, TARGET, "Cible", ground, RULES, now=NOW, methods=frozenset({"laser", "planetary"})
    )
    c = engine.evaluate_one(
        conn,
        TARGET,
        "Cible",
        ground,
        RULES,
        now=NOW,
        methods=frozenset({"laser", "planetary"}),
        commodities=frozenset({"thortveitite", "lowtemperaturediamond"}),
    )
    assert c.pp_activity == "acquisition" and c.evidence["acquisition_source"]["name"] == "Appui"
    assert c.best_commodity == "thortveitite" and c.best_method == "planetary" and c.site_kind == "body"
    assert mixed.best_commodity == c.best_commodity and mixed.score_confidence == "C"
    assert mixed.merit_score["merits_per_hour"] == c.merit_score["merits_per_hour"]
    merit = c.merit_score or {}
    rate = merit["tons_per_hour"]
    assert rate["source"] == "appui" and rate["value"] == round(80.0 * 2.5, 1)
    assert "1 sortie(s) du Rhino à Appui" in rate["detail"] and "≈ 2 foreuse(s)" in rate["detail"]
    assert any(v.startswith("débit du Rhino : 160 t/h sur ta sortie mesurée") for v in c.verified)
    assert not any("rendement du Rhino" in item for item in c.checklist)
    # le laser seul : l'anneau de l'appui, à son propre débit
    ring = engine.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert ring.best_method != "planetary" and ring.best_commodity == "lowtemperaturediamond"
    assert (ring.merit_score or {})["tons_per_hour"]["value"] == pytest.approx(122 / (2221 / 3600), abs=0.1)
    by_ore = {(o["commodity"], o["method"]): o for o in mixed.alternatives}
    for evaluated in (c, ring):
        quote = by_ore[evaluated.best_commodity, evaluated.best_method]
        assert quote["station"] == evaluated.best_station
        assert quote["merits_per_hour"] == pytest.approx(evaluated.merit_score["merits_per_hour"], abs=0.2)


def test_a_rhino_acquisition_loop_counts_no_drones() -> None:
    """Le Rhino remplit la soute sans drone : la boucle ne compte ni plan de drones ni rachat."""
    measures = loops.LoopMeasures(jump_seconds=(46.0, 10), stop_seconds=(321.5, 4), jump_ranges={"lakonminer": 25.0})
    source = engine.AcquisitionSource(
        place=loops.Place(SUPPORT, "Appui", (17.06, 0.0, 0.0), "Fortified"),
        distance_ly=17.06,
        faction=None,
        ring_details=[],
        system_classes=[],
        sites=[],
        prospecting={},
        hotspots={},
        hotspots_by_ring={},
        notes=[],
        summary=trials.TrialSummary(),
        measured_rings=frozenset(),
        fragments=0.0,
    )
    target = loops.Place(TARGET, "Cible", (0.0, 0.0, 0.0), "Unoccupied")
    sale = {"station": "Amber Quay", "rearm": False}
    factor = engine.acquisition_loop(
        160.0, 214, source, target, measures, "lakonminer", rules=RULES, sale=sale, method="planetary"
    )
    fill, trip = 214 / 160.0 * 3600.0, 2 * (46.0 + 321.5)
    assert factor is not None and factor.value == round(fill / (fill + trip), 3)
    assert "une soute de 214 t, au Rhino (sans drone)" in factor.detail and "drone par tonne" not in factor.detail
    assert "détour aux drones" not in factor.detail and "réarmement" not in factor.detail


def test_a_support_with_a_belt_only_offers_its_ground_never_its_belt(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    _system(conn, TARGET, "Cible", None, "Unoccupied", x=0.0)
    _station(conn, TARGET * 10 + 1, TARGET, "Birch", "L")
    repo.record_market_observations(
        conn, TARGET * 10 + 1, _ago(1), None, "ardent", [MarketItem("platinum", 123_400, 0, 50, 0)], None
    )
    _system(conn, SUPPORT, "Appui", POWER, "Stronghold", x=25.0)
    repo.upsert_body_rings(
        conn, SUPPORT, "Appui", 0, "Appui A", "CommonResources",
        [{"name": "Appui A Belt", "class": "eRingClass_MetalRich"}], 0.0, _ago(2), "journal",
    )  # fmt: skip
    repo.upsert_body(conn, SUPPORT, "Appui", 7, "Appui A 1", "High metal content body", "hmc", True, 49.0, 0.16,
                     _ago(3), "journal")  # fmt: skip
    repo.upsert_body_mining_locations(conn, SUPPORT, "Appui", 7, "Appui A 1", 16, _ago(3), "journal")
    methods = frozenset({"laser", "planetary"})
    c = engine.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=NOW, methods=methods)
    assert c.evidence["acquisition_source"]["name"] == "Appui"
    assert c.alternatives and all(o.get("method") == "planetary" for o in c.alternatives)
    assert c.best_method == "planetary" and c.best_commodity == "platinum"
    # au laser seul, la ceinture ne fait pas un site : aucun appui
    ring = engine.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert "acquisition_source" not in ring.evidence


def test_a_stop_left_with_the_game_ends_soon_after_its_last_deal(settings: Settings) -> None:
    events = _arrival(0)
    events.append(_ev(540, "LaunchSRV", SRVType="mev_rhino", ID=28, PlayerControlled=True))
    for k in range(3):
        events += _collection(900 + 177 * k)
    events.append(_ev(1560, "DockSRV", SRVType="mev_rhino", ID=28))
    events.append(_ev(1564, "Cargo", Vessel="Ship", Count=36))
    paid = _law(36, 340_000)
    sale = _sale(1600, 36, paid)
    events += [*sale[:-1], _ev(1600 + 1500, "Market", MarketID=AMBER["MarketID"], StationName="Amber Quay"),
               _ev(1600 + 2340, "Shutdown")]  # fmt: skip
    _derive(settings, events)
    conn = db.connect(settings.db_path)
    try:
        (loop,) = mining_loops.measure(conn, RULES).loops
    finally:
        conn.close()
    docked, sold = 1600 + 240, 1600 + 270
    assert loop.phases["sale"] == pytest.approx(sold - docked + RULES.verification.stop_after_deal_seconds)
    assert RULES.verification.stop_after_deal_seconds == 120


def test_time_on_foot_at_the_dock_is_not_the_stop(settings: Settings) -> None:
    events = _arrival(0)
    events.append(_ev(540, "LaunchSRV", SRVType="mev_rhino", ID=28, PlayerControlled=True))
    for k in range(3):
        events += _collection(900 + 177 * k)
    events.append(_ev(1560, "DockSRV", SRVType="mev_rhino", ID=28))
    events.append(_ev(1564, "Cargo", Vessel="Ship", Count=36))
    sale = _sale(1600, 36, _law(36, 340_000))
    station = {"StarSystem": "Cible", "SystemAddress": TARGET, **AMBER, "OnStation": True, "OnPlanet": False}
    events += [
        *sale[:-1],
        _ev(1600 + 300, "Disembark", SRV=False, Taxi=False, Multicrew=False, ID=23, **station),
        _ev(1600 + 300 + 780, "Embark", SRV=False, Taxi=False, Multicrew=False, ID=23, **station),
        _ev(1600 + 1140, "Undocked", StationName="Amber Quay", MarketID=AMBER["MarketID"]),
        _ev(1600 + 1200, "Shutdown"),
    ]
    _derive(settings, events)
    conn = db.connect(settings.db_path)
    try:
        (loop,) = mining_loops.measure(conn, RULES).loops
    finally:
        conn.close()
    assert loop.phases["foot"] == pytest.approx(780)
    assert loop.phases["sale"] == pytest.approx(1140 - 240 - 780)
    assert "à pied à quai 13 min" in mining_loops.excluded_text(loop)
    assert "à pied" not in mining_loops.phases_text(loop)


def test_time_on_foot_is_bounded_to_a_stop_left_with_the_game(settings: Settings) -> None:
    events = _arrival(0)
    events.append(_ev(540, "LaunchSRV", SRVType="mev_rhino", ID=28, PlayerControlled=True))
    for k in range(3):
        events += _collection(900 + 177 * k)
    events.append(_ev(1560, "DockSRV", SRVType="mev_rhino", ID=28))
    events.append(_ev(1564, "Cargo", Vessel="Ship", Count=36))
    sale = _sale(1600, 36, _law(36, 340_000))
    station = {"StarSystem": "Cible", "SystemAddress": TARGET, **AMBER, "OnStation": True, "OnPlanet": False}
    events += [
        *sale[:-1],
        _ev(1600 + 300, "Disembark", SRV=False, Taxi=False, Multicrew=False, ID=23, **station),
        _ev(1600 + 300 + 780, "Embark", SRV=False, Taxi=False, Multicrew=False, ID=23, **station),
        _ev(1600 + 2340, "Shutdown"),
    ]
    _derive(settings, events)
    conn = db.connect(settings.db_path)
    try:
        (loop,) = mining_loops.measure(conn, RULES).loops
    finally:
        conn.close()
    docked, sold, after = 1600 + 240, 1600 + 270, RULES.verification.stop_after_deal_seconds
    walked = sold + after - (1600 + 300)  # à pied dans les deux minutes d'après la vente
    assert loop.phases["foot"] == pytest.approx(walked)
    assert loop.phases["sale"] == pytest.approx(sold + after - docked - walked)


def _full_ship_loop() -> tuple[list[dict[str, Any]], float, float]:
    events = _arrival(0, capacity=202)
    events.append(_ev(540, "LaunchSRV", SRVType="mev_rhino", SRVType_Localised="VRS Rhino", ID=28,
                      PlayerControlled=True))  # fmt: skip
    events.append(_ev(545, "Cargo", Vessel="SRV", Count=0))
    start = 900.0
    for moved in (72, 72, 58):
        for k in range(6):
            events += _collection(start + 180 * k)
        last = start + 180 * 5 + 12
        events.append(_ev(last, "Cargo", Vessel="SRV", Count=72))
        events.append(_ev(last + 30, "CargoTransfer",
                          Transfers=[{"Type": "thortveitite", "Count": moved, "Direction": "toship"}]))  # fmt: skip
        events.append(_ev(last + 32, "Cargo", Vessel="SRV", Count=72 - moved))
        start = last + 60
    # The fifth collection of the third transfer fills the last ten tonnes of ship capacity.
    full = 900.0 + 2 * (180 * 5 + 12 + 60) + 180 * 4 + 9
    for k in range(2):  # le Rhino mine encore, le vaisseau plein
        events += _collection(start + 180 * k)
    ejecting = start + 180 + 60
    events += [_ev(ejecting + n, "EjectCargo", Type="thortveitite", Count=1, Abandoned=False) for n in range(38)]
    events.append(_ev(ejecting + 39, "Cargo", Vessel="SRV", Count=0))
    docked = ejecting + 50
    events.append(_ev(docked, "DockSRV", SRVType="mev_rhino", ID=28))
    events.append(_ev(docked, "Loadout", Ship="lakonminer", ShipID=23, CargoCapacity=202, Modules=[]))
    events.append(_ev(docked + 5, "Cargo", Vessel="Ship", Count=202))
    events += _sale(docked + 60, 202, _law(202, 340_000))
    return events, full, docked


def _num(value: int) -> str:
    return f"{value:,}".replace(",", " ")


def test_a_rhino_that_fills_the_ship_jettisons_what_it_mined_beyond(settings: Settings) -> None:
    events, full, docked = _full_ship_loop()
    sessions, sales = _derive(settings, events)
    (session,) = sessions
    assert session["tons"] == 240 and json.loads(session["ejected"]) == {"thortveitite": 38}
    assert session["hold_full_at"] == _at(full) and session["ended_at"] == _at(docked)
    (sale,) = sales
    assert sale["tons"] == 202 and sale["backlog_tons"] == 0
    assert sale["merits"] == sale["expected_merits"] == _law(202, 340_000)
    # la boucle : le minerai largué, le minage d'au-delà, la même boucle arrêtée au plein
    conn = db.connect(settings.db_path)
    try:
        measures = mining_loops.measure(conn, RULES)
    finally:
        conn.close()
    (loop,) = measures.loops
    assert loop.vehicle and loop.ejected == {"thortveitite": 38} and loop.ejected_tons == 38
    assert loop.hold_full_at == _at(full) and loop.over_seconds == pytest.approx(docked - full)
    halted = mining_loops.stopped(loop)
    assert halted is not None and halted.seconds == pytest.approx(loop.counted_seconds - (docked - full))
    assert halted.merits == loop.merits and halted.merits_per_hour > loop.merits / (loop.counted_seconds / 3600)
    assert mining_loops.drones_text(loop) == "aucun : minage au Rhino"
    text = mining_loops.stopped_text(loop)
    assert text.startswith(f"arrêtée au plein, à {_at(full)[11:16]} UTC : ≈ ") and text.endswith("et 38 t larguées")
    (entry,) = mining_loops.rows(measures, RULES)
    assert entry["projection_text"] == text and entry["stopped"]["over_s"] == round(docked - full)
    lines = mining_loops.render_lines([entry])
    assert f": 240 t (38 larguées), {_num(sale['merits'])} mérites" in lines[0]
    assert any(line.startswith("    soute du vaisseau pleine : arrêtée au plein") for line in lines)


def test_the_live_hold_is_the_ship_while_the_rhino_is_out(settings: Settings) -> None:
    """Pendant une sortie, le jeu n'écrit plus que la soute du Rhino : la jauge garde celle du vaisseau, que les
    transferts emplissent (avant, « Soute vide (33 drones) » quand le Rhino portait 33 t). Le bandeau prévient quand la
    place à bord ne tient plus que ce que les foreuses posées vont rendre, puis quand le vaisseau et le Rhino la
    remplissent ensemble ; les largages du Rhino ne vident pas la soute du vaisseau."""
    from emerit.app import present
    from emerit.app.live import LiveTracker

    events, full, docked = _full_ship_loop()
    tracker = LiveTracker(settings, RULES, clock=lambda: START + timedelta(hours=3))
    # après le deuxième transfert, dans la troisième soute du Rhino : 144 t à bord, 48 t dans le Rhino
    cut = _at(full - 10)
    tracker.feed_events([e for e in events if e["timestamp"] <= cut])
    state = tracker.snapshot(START + timedelta(hours=1))
    vehicle = state["vehicle"]
    assert state["cargo_count"] == 144 and state["hold"] == {"thortveitite": 144}
    assert vehicle["count"] == 48 and vehicle["capacity"] == 72 and vehicle["room"] == 10 and vehicle["rigs"] == 2
    assert vehicle["ship_capacity"] == 202 and vehicle["hold_full_at"] is None
    # la consigne d'abord, après un constat court ; les tonnages à la ligne de soute du bandeau (lot C, M-01)
    phrase = present.rhino_phrase(vehicle)
    assert (
        phrase == "2 foreuses posées : relève-les sans les reposer, puis rentre vendre ; plus que 10 t de place à bord"
    )
    # le vaisseau plein avec ce que porte le Rhino, puis les largages
    tracker.feed_events([e for e in events if cut < e["timestamp"] < _at(docked)])
    state = tracker.snapshot(START + timedelta(hours=2))
    vehicle = state["vehicle"]
    assert state["cargo_count"] == 202 and vehicle["count"] == 0 and vehicle["room"] == 0
    assert vehicle["hold_full_at"] == _at(full) and vehicle["ejected"] == {"thortveitite": 38}
    assert state["session"]["ejected"] == {"thortveitite": 38} and state["session"]["vehicle"] == "mev_rhino"
    phrase = present.rhino_phrase(vehicle)
    assert phrase == (
        "soute du vaisseau pleine avec ce que porte le Rhino : rentre vendre ; ce qu'il récolte encore sera largué"
        " avant l'amarrage"
    )
    # la soute du Rhino pleine, de la place à bord : transférer
    assert present.rhino_phrase({**vehicle, "count": 72, "room": 70}).startswith(
        "soute du Rhino pleine : transfère au vaisseau ;"
    )
    assert present.rhino_phrase({**vehicle, "count": 10, "room": 90}) is None
    # de retour à bord : plus de sortie, la soute est celle que le jeu relit au retour
    sold_at = next(e["timestamp"] for e in events if e["event"] == "MarketSell")
    tracker.feed_events([e for e in events if _at(docked) <= e["timestamp"] < sold_at])
    state = tracker.snapshot(START + timedelta(hours=3))
    assert state["vehicle"] is None and state["cargo_count"] == 202
    tracker.feed_events([e for e in events if e["timestamp"] >= sold_at])
    state = tracker.snapshot(START + timedelta(hours=3))
    assert state["cargo_count"] == 0 and state["hold"] is None


def test_the_sessions_tables_say_the_ore_jettisoned(settings: Settings) -> None:
    """L'onglet Sessions de minage : la session dit ce qu'elle a largué, la boucle ses tonnes larguées et sa reprise
    arrêtée au plein, sous « Soute pleine » (la soute pleine de drones d'un anneau, le vaisseau plein du Rhino)."""
    from emerit.app import sessions_view, views

    events, full, _docked = _full_ship_loop()
    _derive(settings, events)
    conn = db.connect(settings.db_path)
    try:
        view = views.trials_view(conn, rules=RULES)
    finally:
        conn.close()
    tables = sessions_view.tables(view, RULES)
    (session,) = tables["sessions"]["rows"]
    assert session["cells"][10][0].endswith(" · 38 t larguées")
    (loop,) = tables["loops"]["rows"]
    assert loop["cells"][2][:2] == ["240 (38 larguées)", 240.0]
    assert loop["cells"][3][0] == "aucun : minage au Rhino"
    assert loop["cells"][8][0].startswith(f"arrêtée au plein, à {_at(full)[11:16]} UTC")
    assert tables["loops"]["columns"][-1] == "Soute pleine"
    assert "Une boucle au Rhino ne prend pas de drones" in tables["loops"]["note"]


def test_a_transfer_back_to_the_rhino_leaves_the_ship_hold(settings: Settings) -> None:
    """Pendant une sortie, un transfert du vaisseau vers le Rhino (`tosrv`) quitte la soute du vaisseau que l'écran Ici
    suit : 36 t transférées au vaisseau, 10 reprises par le Rhino, il en reste 26 à bord."""
    from emerit.app.live import LiveTracker

    events = _arrival(0)
    events.append(_ev(540, "LaunchSRV", SRVType="mev_rhino", ID=28, PlayerControlled=True))
    for k in range(3):
        events += _collection(900 + 177 * k)
    events.append(_ev(1500, "CargoTransfer", Transfers=[{"Type": "thortveitite", "Count": 36, "Direction": "toship"}]))
    events.append(_ev(1520, "CargoTransfer", Transfers=[{"Type": "thortveitite", "Count": 10, "Direction": "tosrv"}]))
    tracker = LiveTracker(settings, RULES, clock=lambda: START + timedelta(hours=1))
    tracker.feed_events(events)
    state = tracker.snapshot(START + timedelta(hours=1))
    assert state["cargo_count"] == 26 and state["hold"] == {"thortveitite": 26}
    assert state["vehicle"]["count"] == 10 and state["vehicle"]["room"] == 214 - 26 - 10


def _rounds_sortie(rounds: int = 3, rigs: int = 5, period: float = 396.0) -> tuple[list[dict[str, Any]], float]:
    events = _arrival(0)
    events.append(_ev(540, "LaunchSRV", SRVType="mev_rhino", ID=28, PlayerControlled=True))
    events.append(_ev(545, "Cargo", Vessel="SRV", Count=0))
    start = 540.0 + 14 * 60
    for r in range(rounds):
        for k in range(rigs):
            events += _collection(start + r * period + 36 * k)
        moved = 12 * rigs
        events.append(_ev(start + r * period + 36 * rigs + 10, "CargoTransfer",
                          Transfers=[{"Type": "thortveitite", "Count": moved, "Direction": "toship"}]))  # fmt: skip
    docked = start + (rounds - 1) * period + 36 * rigs + 70
    events.append(_ev(docked, "DockSRV", SRVType="mev_rhino", ID=28))
    events.append(_ev(docked + 5, "Cargo", Vessel="Ship", Count=12 * rigs * rounds))
    events += _sale(docked + 60, 12 * rigs * rounds, _law(12 * rigs * rounds, 340_000))
    return events, docked


def test_the_rigs_are_read_at_the_mean_pace_outside_the_pauses() -> None:
    rhino = RULES.rhino
    evening = [0.62, 0.87, 0.58, 0.95, 3.58, 2.47, 0.58, 0.55, 0.6, 2.78, 1.98, 0.68, 0.62, 0.52, 0.6, 2.52, 1.5, 0.57]
    assert rhino.rigs(evening) == 5
    assert rhino.rigs([2.8, 3.2, 8.0, 2.9, 3.1]) == 2
    assert rhino.rigs([6.5, 7.0]) == 1  # chaque récolte a attendu plus d'un cycle : une foreuse relevée en retard


def test_a_sortie_is_read_in_three_times_and_its_loop_counts_the_hold(settings: Settings) -> None:
    """Une sortie se lit en trois temps (installation, travail, retour à bord) ; le débit d'une boucle au Rhino est celui
    du travail, et la boucle compte la soute de minage à ce débit, l'installation, le retour à bord et le trajet : une
    grande soute les amortit (les 1 254 t d'un Panther Clipper Mk II contre les 214 t d'un Type-11 Prospector). Sans
    soute ni boucle chiffrée, le score garde le débit de la sortie entière."""
    events, docked = _rounds_sortie()
    sessions, _sales = _derive(settings, events)
    (session,) = sessions
    first = 540 + 14 * 60
    last = first + 2 * 396 + 36 * 4 + 11
    assert session["rigs"] == 5 and session["collections"] == 15
    assert session["first_tonne_at"] == _at(first) and session["last_tonne_at"] == _at(last)
    conn = db.connect(settings.db_path)
    try:
        summary = trials.summarize(conn, SUPPORT, vehicle=True)
        calibration = score.calibrate(conn, RULES)
        measures = mining_loops.measure(conn, RULES)
    finally:
        conn.close()
    work = summary.rhino
    assert work is not None and work.sorties == 1 and work.tons == 180 and work.rigs == 5
    assert work.setup_seconds == pytest.approx(14 * 60) and work.end_seconds == pytest.approx(docked - last)
    assert work.per_rig == pytest.approx(round(180 / ((last - first) / 3600 * 5), 1))
    assert calibration.rhino == work  # la seule sortie mesurée, partout
    # le trajet : aucune boucle d'ici à ici (la vente est dans la cible), la médiane de tes boucles au Rhino
    trip = engine.rhino_trip(measures, SUPPORT, "thortveitite")
    assert trip is not None and trip.value and "boucle(s) au Rhino" in trip.detail
    scores = {}
    for capacity in (214, 1254):
        merit = score.score_candidate(340_000, "planetary", summary, calibration, RULES, capacity=capacity, trip=trip)
        share, _text = score.rhino_share(work, capacity, trip)
        assert merit.tons_per_hour.value == work.rate and merit.loop_share == share and merit.rhino == work
        assert "au travail : 5 foreuses ×" in merit.tons_per_hour.detail
        assert any(note.startswith("boucle au Rhino : ") for note in merit.notes)
        scores[capacity] = merit
    assert scores[1254].loop_share > scores[214].loop_share
    assert scores[1254].merits_per_hour > scores[214].merits_per_hour
    plain = score.score_candidate(340_000, "planetary", summary, calibration, RULES)
    assert plain.tons_per_hour.value == summary.tons_per_hour and plain.rhino is None


def test_an_acquisition_loop_on_the_ground_adds_the_installation() -> None:
    """En acquisition, la boucle au Rhino appui ⇄ cible remplit la soute au débit au travail, puis compte en plus
    l'installation et le retour à bord de la sortie (D217) ; sans eux, la part de la boucle au travail est plus
    grande."""
    rhino = trials.RhinoWork(1, 232, 122.0, 5, 14 * 60.0, 80.0, "2026-07-05T20:48:47Z")
    measures = loops.LoopMeasures(jump_seconds=(46.0, 10), stop_seconds=(321.5, 4), jump_ranges={"lakonminer": 25.0})
    source = engine.AcquisitionSource(
        place=loops.Place(SUPPORT, "Appui", (17.06, 0.0, 0.0), "Fortified"),
        distance_ly=17.06,
        faction=None,
        ring_details=[],
        system_classes=[],
        sites=[],
        prospecting={},
        hotspots={},
        hotspots_by_ring={},
        notes=[],
        summary=trials.TrialSummary(),
        measured_rings=frozenset(),
        fragments=0.0,
    )
    target = loops.Place(TARGET, "Cible", (0.0, 0.0, 0.0), "Unoccupied")
    bare = engine.acquisition_loop(rhino.rate, 214, source, target, measures, "lakonminer", rules=RULES,
                                   method="planetary")  # fmt: skip
    counted = engine.acquisition_loop(rhino.rate, 214, source, target, measures, "lakonminer", rules=RULES,
                                      method="planetary", work=rhino)  # fmt: skip
    fill, trip = 214 / rhino.rate * 3600.0, 2 * (46.0 + 321.5)
    assert bare is not None and bare.value == round(fill / (fill + trip), 3)
    assert counted is not None and counted.value == round(fill / (fill + 14 * 60.0 + 80.0 + trip), 3)
    assert "(et 15 min d'installation et de retour à bord du Rhino)" in counted.detail


def _possible_ground_world(conn: sqlite3.Connection, monazite_tons: int = 0) -> None:
    _system(conn, TARGET, "Cible", None, "Unoccupied", x=0.0)
    _station(conn, TARGET * 10 + 1, TARGET, "Suri Keep", "L")
    repo.record_market_observations(
        conn, TARGET * 10 + 1, _ago(1), None, "ardent", [MarketItem("monazite", 722_643, 0, 3, 0)], None
    )
    _system(conn, SUPPORT, "Appui", POWER, "Fortified", x=13.8)
    repo.upsert_body_rings(
        conn, SUPPORT, "Appui", 2, "Appui 2", "CommonResources", [{"name": "Appui 2 B Ring", "class": "eRingClass_Rocky"}],
        100.0, _ago(2), "journal",
    )  # fmt: skip
    repo.upsert_ring_signals(conn, SUPPORT, "Appui", 2, "Appui 2 B Ring", {"monazite": 1}, _ago(3), "journal")
    repo.upsert_body(conn, SUPPORT, "Appui", 6, "Appui 1", "Rocky body", "rocky", True, 295.0, 0.32, _ago(3), "journal")
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " cycle_id, res_classes, res_drops, res_drop_list, last_res_drop, docked, first_event_id, last_event_id)"
        " VALUES (1, ?, 'Appui', ?, ?, 'FSDJump', 1, '[]', 0, '[]', NULL, '[]', 1, 1)",
        (SUPPORT, _ago(5), _ago(4)),
    )
    refined = {"thortveitite": 128 - monazite_tons, **({"monazite": monazite_tons} if monazite_tons else {})}
    conn.execute(
        "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, body_name, started_at,"
        " ended_at, end_reason, duration_s, tons, refined, prospected, prospect_summary, prospectors, collectors, tools,"
        " vehicle, collections, rigs) VALUES (2, 1, ?, 'Appui', 'Appui 1', ?, ?, 'retour à bord', 2880, 128, ?, 0, '{}',"
        " 0, 0, 'mev_rhino', 'mev_rhino', 11, 2)",
        (SUPPORT, _ago(4.3), _ago(3.4), json.dumps(refined)),
    )


def _selling_rows(data: dict[str, Any], settings: Settings) -> dict[str, list[str]]:
    from emerit import sheet

    doc = sheet.document(data, settings, RULES, NOW)
    selling = next(s for s in doc.sections if s.key == "selling")
    table = next(payload for kind, payload in selling.blocks if kind == "table")
    return {sheet.plain(row[0]): [sheet.plain(cell) for cell in row] for row in table.rows}


def test_the_sheet_says_the_ground_the_evaluation_retained_never_an_unticked_core(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    from emerit import sheet, terms
    from emerit.rules import METHOD_LABELS

    _possible_ground_world(conn)
    methods = frozenset({"laser", "planetary"})
    ground = dataclasses.replace(settings, mining_methods=methods)
    c = engine.evaluate_one(conn, TARGET, "Cible", ground, RULES, now=NOW, methods=methods)
    assert c.best_commodity == "monazite" and c.best_method == "planetary" and c.site_kind == "body"
    data = sheet.build(conn, c, NOW, settings=ground, rules=RULES)
    row = _selling_rows(data, ground)[terms.term("commodity", "monazite")]
    rocky = sheet.plain(sheet.marked_term("body_class", "rocky"))
    assert row[2] == (
        f"possible au sol sur Appui 1 ({rocky}, emplacements à confirmer) ;"
        " hotspot Appui 2 B Ring (cœur, méthode non activée)"
    )
    assert row[3] == METHOD_LABELS["planetary"]
    routine = dict(sheet.routine_items(data, RULES))
    assert "prospect" not in routine and "res_note" not in routine and "drop" not in routine
    assert sheet.plain(routine["ground"]) == (
        f"repérer au Rhino les gisements de {terms.term('commodity', 'monazite')} sur Appui 1 et noter leurs"
        " emplacements (« Au sol »)"
    )


def test_ground_ore_refined_on_the_body_is_seen_and_needs_no_search(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    """La monazite raffinée par ta sortie du Rhino sur le corps : la fiche dit ses tonnes, et la routine n'a plus de
    gisements à y chercher (D223)."""
    from emerit import sheet, terms

    _possible_ground_world(conn, monazite_tons=40)
    methods = frozenset({"laser", "planetary"})
    ground = dataclasses.replace(settings, mining_methods=methods)
    c = engine.evaluate_one(conn, TARGET, "Cible", ground, RULES, now=NOW, methods=methods)
    assert c.best_commodity == "monazite" and c.best_method == "planetary"
    data = sheet.build(conn, c, NOW, settings=ground, rules=RULES)
    row = _selling_rows(data, ground)[terms.term("commodity", "monazite")]
    assert row[2].startswith("au sol : 40 t raffinées au Rhino sur Appui 1 ;")
    assert "ground" not in dict(sheet.routine_items(data, RULES))


def test_on_a_ground_site_the_here_screen_asks_for_deposits_not_asteroids(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    """L'écran Ici sur un site au sol : en direct, « Gisements au sol » à la place de la prospection des astéroïdes, en
    mots simples (sans les marques des termes) ; pendant une sortie du Rhino, aucune ligne « Prospection » à
    « 0 astéroïde(s) » (D223). Le minerai n'étant que supposé sur le corps, le point qui tient le statut (« Présence de
    … supposée », D224) passe devant elle, qui va dans son infobulle."""
    from emerit import terms
    from emerit.app import present

    _possible_ground_world(conn)
    methods = frozenset({"laser", "planetary"})
    ground = dataclasses.replace(settings, mining_methods=methods)
    candidate = engine.evaluate_one(conn, TARGET, "Cible", ground, RULES, now=NOW, methods=methods).as_row()
    guide = {"candidate": candidate, "system_address": SUPPORT}
    live = {"system_address": SUPPORT, "visit": {"honk_at": None}}

    def labels(state: dict[str, Any]) -> list[str]:
        return [t.label for t in present.here_tasks(guide, state, RULES)]

    monazite = terms.term("commodity", "monazite")
    supposed = f"Présence de {monazite} sur 1 supposée d'après le type du corps"
    waiting = labels(live)
    assert supposed in waiting and "Prospection" not in waiting and "Gisements au sol" not in waiting
    line = next(t for t in present.here_tasks(guide, live, RULES) if t.label == supposed)
    assert line.detail == "en repérer les gisements au Rhino (une foreuse comptée)"
    assert len(line.actions) == 1
    assert line.actions[0].system_address == SUPPORT and line.actions[0].body_name == "Appui 1"
    assert sum(len(task.actions) for task in present.here_tasks(guide, live, RULES)) == 1
    assert (
        f"Gisements au sol : repérer au Rhino les gisements de {monazite} sur Appui 1 et noter leurs emplacements"
        " (« Au sol »)"
    ) in line.tip
    sortie = {"vehicle": "mev_rhino", "prospected": 0, "materials": {}, "tons": 24, "duration_s": 600}
    out = labels({**live, "session": sortie})
    assert "Session de minage" in out and "Prospection" not in out and "Gisements au sol" not in out
    assert not any(task.actions for task in present.here_tasks(guide, {**live, "session": sortie}, RULES))


def test_an_ore_only_supposed_on_the_body_counts_one_rig(settings: Settings) -> None:
    """Known ore with no placement uses the ranking assumption; geology alone uses one rig (D224)."""
    events, _docked = _rounds_sortie()
    _derive(settings, events)
    conn = db.connect(settings.db_path)
    try:
        summary = trials.summarize(conn, SUPPORT, vehicle=True)
        calibration = score.calibrate(conn, RULES)
    finally:
        conn.close()
    work = summary.rhino
    assert work is not None and work.rigs == 5
    price = 722_643
    trip = score.Factor(700)
    inputs = dict(capacity=214, trip=trip)
    seen = score.score_candidate(price, "planetary", summary, calibration, RULES, ground_seen=True, **inputs)
    supposed = score.score_candidate(price, "planetary", summary, calibration, RULES, ground_seen=False, **inputs)
    assert seen.rhino == work and seen.tons_per_hour.value == round(work.per_rig * 2.5, 1)
    positioned = score.score_candidate(
        price, "planetary", summary, calibration, RULES, ground_seen=True, ground_rigs=2, **inputs
    )
    expected = dataclasses.replace(work, rigs=2)
    assert positioned.rhino == expected and positioned.tons_per_hour.value == expected.rate
    assert positioned.loop_share == score.rhino_share(expected, 214, trip)[0]
    assert "ground_placement" not in positioned.as_dict()
    assert positioned.merits_per_hour < seen.merits_per_hour
    assert "meilleur emplacement" in positioned.tons_per_hour.detail
    assert supposed.rhino == work and work.rigs == 5
    assert supposed.tons_per_hour.value == pytest.approx(work.per_rig, abs=0.1) and supposed.confidence == "C"
    assert "au travail : 1 foreuse ×" in supposed.tons_per_hour.detail
    assert "minerai supposé sur ce corps, ni récolté ni noté par toi : au plus bas, une foreuse" in (
        supposed.tons_per_hour.detail
    )
    # une soute plus longue à remplir à une foreuse : plus de temps au travail, mais bien moins de mérites à l'heure
    assert supposed.loop_share > seen.loop_share and supposed.merits_per_hour < seen.merits_per_hour
    three_rig_rate = round(3 * work.per_rig, 1)
    fill = 214 / three_rig_rate * 3600
    expected_high = round(three_rig_rate * seen.merits_per_ton.value * fill / (fill + work.overhead_seconds + 700), 1)
    for result, nominal in ((supposed, 1), (seen, 2.5)):
        assert result.as_dict()["ground_placement"] == {
            "low_rigs": 1,
            "rank_rigs": nominal,
            "high_rigs": 3,
            "low_rate": supposed.merits_per_hour,
            "high_rate": expected_high,
            **({"conditional": True} if result is supposed else {}),
        }
    # The ranking compares sales before it writes the selected sale and its evidence in full.
    for described, observed, rigs in ((supposed, False, None), (seen, True, None), (positioned, True, 2)):
        compared = score.score_candidate(
            price,
            "planetary",
            summary,
            calibration,
            RULES,
            ground_seen=observed,
            ground_rigs=rigs,
            describe_cycle=False,
            **inputs,
        )
        assert compared.merits_per_hour == described.merits_per_hour
        assert compared.confidence == described.confidence and compared.ground_placement == described.ground_placement
        assert compared.loop_share == described.loop_share and described.tons_per_hour.detail
        assert compared.tons_per_hour.detail == ""
    receipt = []
    receipted = score.score_candidate(
        price,
        "planetary",
        summary,
        calibration,
        RULES,
        ground_seen=True,
        describe_cycle=False,
        loop_note_receipt=receipt,
        **inputs,
    )
    assert receipted == seen and receipt[0] is not None and receipted.notes[receipt[0]]
    for rigs in (1, 2.5, 3, 6):
        measured = score.score_candidate(
            price, "planetary", summary, calibration, RULES, ground_seen=True, ground_rigs=rigs, **inputs
        )
        if type(rigs) is int:
            assert measured.ground_placement is None
            assert measured.tons_per_hour.value == round(work.per_rig * rigs, 1)
        else:
            assert measured.ground_placement == seen.ground_placement
    ranked_only = score.score_candidate(
        price, "planetary", summary, calibration, RULES, ground_seen=True, placement_rates=False, **inputs
    )
    assert ranked_only.merits_per_hour == seen.merits_per_hour and ranked_only.ground_placement is None
    no_trip = score.score_candidate(price, "planetary", summary, calibration, RULES, capacity=214, ground_seen=True)
    assert no_trip.ground_placement["low_rate"] is None and no_trip.ground_placement["high_rate"] is None


@pytest.mark.parametrize("acquisition", [False, True])
def test_unknown_placement_keeps_the_same_whole_sortie_and_buyer_on_long_and_zero_trips(acquisition: bool) -> None:
    # The throughput already includes setup and return to the ship. A one-ton hold
    # and a long trip expose rounding the mining fraction before computing income.
    summary = trials.TrialSummary(sessions=1, tons=200, mining_seconds=3600, sortie_rate_per_rig=100)
    settings = dict(
        capacity=1, ground_seen=True, basket=score.Factor(1500, "site"), context=score.Context(activity="acquisition")
    )
    for seconds in (0, 30_000, 90_000):
        nominal_fill = 3600 / 250
        route = (
            {"loop": score.Factor(nominal_fill / (nominal_fill + seconds), trip_seconds=seconds)}
            if acquisition
            else {"trip": score.Factor(seconds)}
        )
        result = score.score_candidate(260_000, "planetary", summary, score.Calibration(), RULES, **settings, **route)
        placement = result.as_dict()["ground_placement"]
        assert result.merits_per_ton.value == 1500
        expected = [round(1500 * 3600 / (3600 / (100 * n) + seconds), 1) for n in (1, 2.5, 3)]
        assert [placement["low_rate"], result.merits_per_hour, placement["high_rate"]] == expected
        assert 0 < expected[0] <= expected[1] <= expected[2]
    for no_basis in (dataclasses.replace(summary, sortie_rate_per_rig=None), trials.TrialSummary()):
        missing = score.score_candidate(
            260_000, "planetary", no_basis, score.Calibration(), RULES, **settings, trip=score.Factor(0)
        )
        assert missing.ground_placement == {
            "low_rigs": 1,
            "rank_rigs": 2.5,
            "high_rigs": 3,
            "low_rate": None,
            "high_rate": None,
        }


def test_small_measured_per_rig_rate_still_fills_the_hold_at_one_rig() -> None:
    duration = 120_000
    work = trials.rhino_work(
        [
            {
                "vehicle": "mev_rhino",
                "tons": 1,
                "rigs": 1,
                "started_at": _at(0),
                "ended_at": _at(duration),
                "first_tonne_at": _at(0),
                "last_tonne_at": _at(duration),
            }
        ]
    )
    per_rig = trials.tons_per_hour(1, duration, per_rig=True)
    assert work is not None and work.per_rig == pytest.approx(0.03) and per_rig == pytest.approx(work.per_rig)
    for split in (None, work):
        summary = trials.TrialSummary(
            sessions=1,
            tons=1,
            mining_seconds=duration,
            sortie_rate_per_rig=per_rig,
            rhino=split,
        )
        for seen in (True, False):
            result = score.score_candidate(
                260_000,
                "planetary",
                summary,
                score.Calibration(),
                RULES,
                basket=score.Factor(1500, "site"),
                context=score.Context(activity="acquisition"),
                capacity=1,
                ground_seen=seen,
                trip=score.Factor(0),
            )
            assert result.ground_placement["low_rate"] == 45
            assert 45 <= result.merits_per_hour <= result.ground_placement["high_rate"]


def test_a_reported_ore_can_borrow_one_sorties_rate_without_its_basket_or_paid_merits(conn: sqlite3.Connection) -> None:
    _ground_world(conn)
    calibration = score.calibrate(conn, RULES)
    assert calibration.session_samples["planetary"] == 1 and calibration.rhino is None
    assert calibration.rhino_sortie_per_rig == 80.0
    origin = score.Context(activity="acquisition")
    options = dict(capacity=200, trip=score.Factor(600), ground_seen=True, commodity="serendibite")
    target = trials.TrialSummary()
    global_rate = score.score_candidate(280_000, "planetary", target, calibration, RULES, origin, **options)
    assert global_rate.tons_per_hour.value == 200.0 and global_rate.tons_per_hour.source == "toi"
    assert global_rate.measured is None and global_rate.confidence == "C" and global_rate.rhino is None
    assert "sur d’autres sites" in global_rate.tons_per_hour.detail
    assert (
        global_rate.ground_placement["low_rate"]
        < global_rate.merits_per_hour
        < global_rate.ground_placement["high_rate"]
    )

    work = trials.RhinoWork(1, 40, 50.0, 6, 600, 150, _at(0))
    system = trials.TrialSummary(
        sessions=1,
        tons=40,
        mining_seconds=2400,
        rhino=work,
        recent_refined={"monazite": 40},
        merits=14_000,
        loop_seconds=3600,
    )
    nearby = score.score_candidate(
        280_000, "planetary", target, calibration, RULES, origin, ground_reference=system, **options
    )
    assert nearby.tons_per_hour.value == 125 and nearby.rhino == work
    assert nearby.measured is None and nearby.merits_per_ton == global_rate.merits_per_ton
    assert nearby.confidence == "C" and "dans les relevés du système" in nearby.tons_per_hour.detail
    assert nearby.loop_share == pytest.approx((200 / 125 * 3600) / (200 / 125 * 3600 + 600 + 750))

    sparse = dataclasses.replace(calibration, rhino=work)
    distant = score.score_candidate(280_000, "planetary", target, sparse, RULES, origin, **options)
    assert distant.tons_per_hour.value == nearby.tons_per_hour.value and distant.loop_share == nearby.loop_share
    assert distant.ground_placement == nearby.ground_placement and distant.measured is None


def test_an_ore_noted_at_a_ground_spot_is_seen(conn: sqlite3.Connection, settings: Settings) -> None:
    """La monazite notée à un emplacement d'Appui 1 (facette « Au sol ») y est vue : le score garde tes foreuses, et
    aucun point « présence … supposée » ne tient le statut ; sans elle, une foreuse, confiance C, et le point (D224)."""
    _possible_ground_world(conn)
    methods = frozenset({"laser", "planetary"})
    ground = dataclasses.replace(settings, mining_methods=methods)
    supposed = engine.evaluate_one(conn, TARGET, "Cible", ground, RULES, now=NOW, methods=methods)
    assert supposed.best_commodity == "monazite" and supposed.best_method == "planetary"
    assert supposed.score_confidence == "C" and supposed.merits_per_hour_est is not None
    assert supposed.merit_score["confidence"] == "C"
    assert supposed.evidence["mining_basket_receipt"]["state"] == "not_historical"
    # la sortie d'Appui 1 n'est pas lue en trois temps : ses deux foreuses, lues au rythme des récoltes, font une sur deux
    rate = (supposed.merit_score or {})["tons_per_hour"]
    assert supposed.merit_score["ground_placement"]["rank_rigs"] == 1
    assert rate["value"] == pytest.approx(160.0 / 2, abs=0.1)
    assert any(item.startswith("présence de ") and "supposée" in item for item in supposed.checklist)
    repo.insert_ground_sample(
        conn,
        _at(-60),
        "harvest",
        SUPPORT,
        "Appui 1",
        -12.5,
        33.25,
        None,
        None,
        None,
        "mev_rhino",
        "monazite",
        12,
    )
    unlocated = engine.evaluate_one(conn, TARGET, "Cible", ground, RULES, now=NOW, methods=methods)
    best = next(o for o in unlocated.alternatives if o["commodity"] == "monazite" and o["method"] == "planetary")
    assert best["ground_harvested"] and engine.ground_seen(best) and "ground_rigs" not in best
    assert unlocated.merit_score["tons_per_hour"]["value"] == round(80.0 * 2.5, 1)
    repo.save_ground_spot(
        conn, None, SUPPORT, "Appui 1", 4, -12.5, 33.25,
        json.dumps([{"commodity": "monazite", "count": 3}]), None, None, _ago(1),
    )  # fmt: skip
    conn.commit()
    seen = engine.evaluate_one(conn, TARGET, "Cible", ground, RULES, now=NOW, methods=methods)
    assert seen.best_commodity == "monazite" and seen.best_method == "planetary"
    assert seen.score_confidence == "C" and seen.merits_per_hour_est is not None
    assert seen.merit_score["confidence"] == "C"
    best = next(o for o in seen.alternatives if o["commodity"] == "monazite" and o["method"] == "planetary")
    assert best["ground_noted"] and engine.ground_seen(best)
    rate = (seen.merit_score or {})["tons_per_hour"]
    assert rate["source"] == "toi" and "dans les relevés du système" in rate["detail"]
    assert "Placement estimé : 2,5 foreuses" in rate["detail"] and seen.merit_score["measured"] is None
    assert rate["value"] == round(80.0 * 2.5, 1)
    assert not any(item.startswith("présence de ") for item in seen.checklist)

    for moment in (0, 240):
        repo.insert_ground_sample(
            conn,
            _at(moment),
            "harvest",
            SUPPORT,
            "Appui 1",
            -12.5,
            33.25,
            None,
            None,
            1_200_000,
            "mev_rhino",
            "monazite",
            12,
        )
    conn.commit()
    positioned = engine.evaluate_one(conn, TARGET, "Cible", ground, RULES, now=NOW, methods=methods)
    best = next(o for o in positioned.alternatives if o["commodity"] == "monazite" and o["method"] == "planetary")
    assert best["ground_rigs"] == 1 and engine.ground_seen(best)
    rate = positioned.merit_score["tons_per_hour"]
    assert rate["value"] == pytest.approx(160.0 / 2, abs=0.1) and "meilleur emplacement" in rate["detail"]
    assert 0 < positioned.merits_per_hour_est < seen.merits_per_hour_est


def test_a_ground_ore_never_mined_there_is_not_valued_on_the_basket_of_other_sorties(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    _possible_ground_world(conn)
    methods = frozenset({"laser", "planetary"})
    ground = dataclasses.replace(settings, mining_methods=methods)
    supposed = engine.evaluate_one(conn, TARGET, "Cible", ground, RULES, now=NOW, methods=methods)
    value = (supposed.merit_score or {})["merits_per_ton"]
    assert "panier de tes" not in value["detail"] and value["value"] > 0
    repo.save_ground_spot(
        conn, None, SUPPORT, "Appui 1", 4, -12.5, 33.25,
        json.dumps([{"commodity": "monazite", "count": 3}]), None, None, _ago(1),
    )  # fmt: skip
    conn.commit()
    seen = engine.evaluate_one(conn, TARGET, "Cible", ground, RULES, now=NOW, methods=methods)
    assert (seen.merit_score or {})["merits_per_hour"] > (supposed.merit_score or {})["merits_per_hour"] > 0


def test_an_ore_qualified_from_a_capture_is_seen(conn: sqlite3.Connection, settings: Settings) -> None:
    """D229 : une capture d'écran prise sur Appui 1 pendant une sortie, encore à qualifier, ne dit aucun minerai (une
    foreuse, confiance C) ; qualifiée en monazite (son minerai choisi dans la facette « Au sol »), la monazite y est vue :
    le score garde tes foreuses, comme pour un minerai noté à un emplacement, et la routine n'a plus de gisements à y
    chercher."""
    from emerit import sheet

    _possible_ground_world(conn)
    methods = frozenset({"laser", "planetary"})
    ground = dataclasses.replace(settings, mining_methods=methods)
    repo.insert_ground_capture(conn, _ago(1), SUPPORT, "Appui 1", -12.5, 33.25, 1_200_000.0)
    conn.commit()
    supposed = engine.evaluate_one(conn, TARGET, "Cible", ground, RULES, now=NOW, methods=methods)
    assert supposed.best_method == "planetary" and supposed.score_confidence == "C"
    assert supposed.merits_per_hour_est is not None and supposed.merit_score["confidence"] == "C"
    assert supposed.evidence["mining_basket_receipt"]["state"] == "not_historical"
    assert sheet.ground_task(supposed.as_row()) is not None
    capture = conn.execute("SELECT * FROM ground_deposits").fetchone()
    repo.save_ground_deposit(
        conn, int(capture["id"]), SUPPORT, "Appui 1", None, -12.5, 33.25, "monazite", None, None, _ago(0.5),
        source="screenshot",
    )  # fmt: skip
    conn.commit()
    seen = engine.evaluate_one(conn, TARGET, "Cible", ground, RULES, now=NOW, methods=methods)
    best = next(o for o in seen.alternatives if o["commodity"] == "monazite" and o["method"] == "planetary")
    assert best["ground_noted"] and engine.ground_seen(best)
    rate = (seen.merit_score or {})["tons_per_hour"]
    assert "supposé" not in rate["detail"] and rate["value"] == round(80.0 * 2.5, 1)
    assert engine.ground_seen_by_body(conn, SUPPORT)["appui 1"] >= {"monazite", "thortveitite"}
    assert sheet.ground_task(seen.as_row()) is None
