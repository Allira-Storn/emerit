# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Acquisition mining rules, support selection and paired payouts using independent synthetic sales."""

from __future__ import annotations

import json
import math
import sqlite3
from typing import Any

import pytest

from emerit import candidates as engine
from emerit import loops, score, sheet, trials
from emerit.collector import run_backfill
from emerit.config import Settings
from emerit.records import MarketItem
from emerit.rules import load_rules, merits_with_advantage
from emerit.storage import db, repo
from tests.conftest import write_journal
from tests.test_candidates import NOW, _ago, _ring, _station, _system

RULES = load_rules()
POWER = "Arissa Lavigny-Duval"
SUPPORT, TARGET = 9101, 9102


def _law(tons: int, price: int, advantage: float = 0.10) -> int:
    """Apply the two truncations to the loaded acquisition coefficient."""
    base = math.floor(RULES.score.acquisition_coefficient * tons * price / 1000.0 + 1e-9)
    return int(merits_with_advantage(base, advantage))


def test_the_acquisition_law_is_measured_sourced_and_dated() -> None:
    """Check the published calibration separately from the interval implied by five synthetic sales."""
    law = RULES.score
    assert law.acquisition_coefficient == 0.752 and law.acquisition_measured_at == "2026-10-02"
    assert law.acquisition_interval == (0.751984, 0.752002)
    assert "Quatre ventes de minerai d'astéroïde et une vente de minerai du Rhino" in law.acquisition_source
    assert "appariées aux mérites des journaux" in law.acquisition_source
    assert "en acquisition hors conflit, depuis un appui Consolidé" in law.acquisition_source
    assert law.effect_law("acquisition") == 0.752
    assert law.effect_law("undermining") is None and law.effect_law("reinforcement") is None
    assert law.merits_coefficient == 0.6768
    assert _law(72, 62_500) == 3_722 and _law(54, 175_000) == 7_816
    assert _law(23, 62_500) == 1189 and _law(145, 84_500) == 10_134 and _law(147, 84_500) != 10_134
    assert _law(150, 316_750) == 39_301 and _law(154, 316_750) == 40_350 and _law(154, 316_750, 0.0) == 36_682
    # Invert the whole squadron award to recover a half-open interval for the coefficient.
    bounds = []
    for merits, amount in (
        (3_722, 72 * 62_500),
        (7_816, 54 * 175_000),
        (1189, 23 * 62_500),
        (10_134, 145 * 84_500),
        (39_301, 150 * 316_750),
    ):
        n = math.ceil(merits / 1.10)
        bounds.append((n * 1000.0 / amount, (n + 1) * 1000.0 / amount))
    low, high = max(b[0] for b in bounds), min(b[1] for b in bounds)
    assert math.floor(low * 1e6) / 1e6 == 0.752000 and math.floor(high * 1e6) / 1e6 == 0.752009
    assert low <= law.acquisition_coefficient < high
    assert law.acquisition_coefficient == pytest.approx(0.6768 * 10 / 9, abs=1e-6)


def _ev(stamp: str, event: str, **fields: Any) -> dict[str, Any]:
    return {"timestamp": stamp, "event": event, **fields}


def _loop_events() -> list[dict[str, Any]]:
    """Mine two commodities in a support system and sell them at different ports in an unoccupied target."""
    support = {"ControllingPower": POWER, "Powers": [POWER], "PowerplayState": "Fortified"}
    target = {"Powers": [POWER], "PowerplayState": "Unoccupied"}
    outpost = {"StationName": "Juniper Exchange", "StationType": "Outpost", "MarketID": 83_001}
    settlement = {"StationName": "Orchard Survey Post", "StationType": "OnFootSettlement", "MarketID": 83_002}
    sell = {"AvgPricePaid": 0}
    events = [
        _ev("2025-05-08T11:00:00Z", "LoadGame", Commander="Test", FID="F1", Ship="LakonMiner", Credits=1, Loan=0),
        _ev("2025-05-08T11:00:01Z", "Powerplay", Power="A. Lavigny-Duval", Rank=200, Merits=1_000_000, TimePledged=1),
        _ev("2025-05-08T11:01:00Z", "FSDJump", StarSystem="Appui", SystemAddress=SUPPORT, StarPos=[0.0, 0.0, 0.0],
            **support),
    ]  # fmt: skip
    events += [_ev("2025-05-08T11:30:00Z", "MiningRefined", Type="$tritium_name;") for _ in range(72)]
    events += [_ev("2025-05-08T11:40:00Z", "MiningRefined", Type="$lowtemperaturediamond_name;") for _ in range(54)]
    events += [
        _ev("2025-05-08T12:03:00Z", "FSDJump", StarSystem="Cible", SystemAddress=TARGET, StarPos=[17.0, 0.0, 0.0],
            **target),
        _ev("2025-05-08T12:07:00Z", "Docked", StarSystem="Cible", SystemAddress=TARGET, **outpost),
        _ev("2025-05-08T12:09:10Z", "MarketSell", MarketID=outpost["MarketID"], Type="tritium", Count=72, SellPrice=62_500,
            TotalSale=72 * 62_500, **sell),
        _ev("2025-05-08T12:09:11Z", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=3_722,
            TotalMerits=1_003_722),
        _ev("2025-05-08T12:10:00Z", "Undocked", StationName="Juniper Exchange", MarketID=outpost["MarketID"]),
        _ev("2025-05-08T12:15:00Z", "Docked", StarSystem="Cible", SystemAddress=TARGET, **settlement),
        _ev("2025-05-08T12:16:00Z", "MarketSell", MarketID=settlement["MarketID"], Type="lowtemperaturediamond", Count=54,
            SellPrice=175_000, TotalSale=54 * 175_000, **sell),
        _ev("2025-05-08T12:16:01Z", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=7_816,
            TotalMerits=1_011_538),
        _ev("2025-05-08T13:00:00Z", "Shutdown"),
    ]  # fmt: skip
    return events


def test_two_imported_commodities_match_the_acquisition_law(settings: Settings) -> None:
    """The paired receipts for imported ore match the acquisition payout to the merit."""
    write_journal(settings.journal_dir, "Journal.2025-05-08T110000.01.log", _loop_events())
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        repo.set_squadron_state(
            conn,
            {"name": "Example Miners", "faction": "Sample Consortium", "principal": "powerplay_merits", "faction_advantage": "mining",
             "joined_at": "2025-04-18T12:00:00Z"},
        )  # fmt: skip
        trials.rebuild(conn, settings, RULES)
        rows = [dict(row) for row in conn.execute("SELECT * FROM sales ORDER BY sold_at")]
    finally:
        conn.close()
    assert [(r["commodity"], r["tons"], r["merits"]) for r in rows] == [
        ("tritium", 72, 3_722),
        ("lowtemperaturediamond", 54, 7_816),
    ]
    for row in rows:
        assert row["pp_activity"] == "acquisition" and row["star_system"] == "Cible"
        assert row["mined"] == 1 and row["mined_here"] == 0 and row["mined_system_address"] == SUPPORT
        assert row["rule_expects"] == 1 and row["expected_merits"] == row["merits"]
        assert sheet.sale_control(row) == "+0% vs attendu"
    assert sheet.sale_control({**rows[0], "mined_here": 1, "rule_expects": 0, "merits": None}).startswith(
        "extrait ici en acquisition, aucun mérite attendu"
    )


def test_a_sale_that_empties_the_hold_pays_only_the_tonnes_it_held(settings: Settings) -> None:
    """Ore released by a full refinery after space becomes available does not increase the eligible cargo."""
    support = {"ControllingPower": POWER, "Powers": [POWER], "PowerplayState": "Fortified"}
    target = {"Powers": [POWER], "PowerplayState": "Unoccupied"}
    settlement = {"StationName": "Orchard Survey Post", "StationType": "OnFootSettlement", "MarketID": 83_002}
    paid = math.floor(1.10 * math.floor(0.752 * 9 * 84_500 / 1000.0))
    refined = {"Type": "$bromellite_name;"}
    events = [
        _ev("2025-05-08T14:00:00Z", "LoadGame", Commander="Test", FID="F1", Ship="LakonMiner", ShipID=23, Credits=1,
            Loan=0),
        _ev("2025-05-08T14:00:01Z", "Loadout", Ship="lakonminer", ShipID=23, CargoCapacity=10, Modules=[]),
        _ev("2025-05-08T14:00:02Z", "Location", StarSystem="Appui", SystemAddress=SUPPORT, StarPos=[0.0, 0.0, 0.0],
            Docked=False, **support),
        _ev("2025-05-08T14:00:03Z", "Cargo", Vessel="Ship", Count=0, Inventory=[]),
        *[_ev(f"2025-05-08T14:01:{second:02d}Z", "MiningRefined", **refined) for second in range(10)],
        _ev("2025-05-08T14:02:00Z", "EjectCargo", Type="bromellite", Count=1, Abandoned=True),
        _ev("2025-05-08T14:02:00Z", "MiningRefined", **refined),
        _ev("2025-05-08T14:03:00Z", "MiningRefined", **refined),
        _ev("2025-05-08T14:03:30Z", "MiningRefined", **refined),
        _ev("2025-05-08T14:10:00Z", "FSDJump", StarSystem="Cible", SystemAddress=TARGET, StarPos=[17.0, 0.0, 0.0],
            **target),
        _ev("2025-05-08T14:15:00Z", "Docked", StarSystem="Cible", SystemAddress=TARGET, **settlement),
        _ev("2025-05-08T14:15:01Z", "Cargo", Vessel="Ship", Count=10),
        _ev("2025-05-08T14:15:10Z", "MarketSell", MarketID=settlement["MarketID"], Type="bromellite", Count=10,
            SellPrice=84_500, TotalSale=10 * 84_500, AvgPricePaid=0),
        _ev("2025-05-08T14:15:11Z", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=paid,
            TotalMerits=1_000_000 + paid),
        _ev("2025-05-08T14:15:12Z", "Cargo", Vessel="Ship", Count=0),
    ]  # fmt: skip
    write_journal(settings.journal_dir, "Journal.2025-05-08T140000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        repo.set_squadron_state(
            conn,
            {"name": "Example Miners", "faction": "Sample Consortium", "principal": "powerplay_merits", "faction_advantage": "mining",
             "joined_at": "2025-04-18T12:00:00Z"},
        )  # fmt: skip
        trials.rebuild(conn, settings, RULES)
        (row,) = [dict(r) for r in conn.execute("SELECT * FROM sales")]
    finally:
        conn.close()
    assert row["pp_activity"] == "acquisition" and row["tons"] == 10 and row["merits"] == paid
    assert row["backlog_tons"] == 1 and row["expected_merits"] == paid
    assert paid < math.floor(1.10 * math.floor(0.752 * 10 * 84_500 / 1000.0))
    assert sheet.sale_control(row).startswith("+0% vs attendu, ≈ 1 t rendues après soute pleine")


def _acquisition_world(conn: sqlite3.Connection, *, support_x: float = 17.0, state: str = "Fortified") -> None:
    """Seed an unoccupied target and a support system with a measured icy ring and two local prices."""
    _system(conn, TARGET, "Cible", None, "Unoccupied", x=0.0)
    _ring(conn, TARGET, "Cible", 1, "Cible 1", [("Cible 1 A Ring", "eRingClass_Icy")])
    repo.upsert_ring_signals(conn, TARGET, "Cible", 1, "Cible 1 A Ring", {"tritium": 1}, _ago(3), "journal")
    _station(conn, TARGET * 10 + 1, TARGET, "Juniper Exchange", "L")
    repo.record_market_observations(
        conn,
        TARGET * 10 + 1,
        _ago(1),
        None,
        "ardent",
        [MarketItem("tritium", 62_500, 0, 1, 0), MarketItem("lowtemperaturediamond", 175_000, 0, 3, 0)],
        None,
    )
    _system(conn, SUPPORT, "Appui", POWER, state, x=support_x)
    _ring(conn, SUPPORT, "Appui", 3, "Appui 3", [("Appui 3 A Ring", "eRingClass_Icy")])
    repo.upsert_ring_signals(
        conn, SUPPORT, "Appui", 3, "Appui 3 A Ring", {"lowtemperaturediamond": 4, "tritium": 1}, _ago(3), "journal"
    )
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " cycle_id, res_classes, res_drops, res_drop_list, last_res_drop, docked, first_event_id, last_event_id)"
        " VALUES (1, ?, 'Appui', ?, ?, 'FSDJump', 1, '[]', 0, '[]', NULL, '[]', 1, 1)",
        (SUPPORT, _ago(5), _ago(4)),
    )
    conn.execute(
        "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, body_name, started_at,"
        " ended_at, end_reason, duration_s, tons, refined, prospected, prospect_summary, prospectors, collectors, tools)"
        " VALUES (1, 1, ?, 'Appui', 'Appui 3 A Ring', ?, ?, 'saut', 2160, 120, ?, 0, '{}', 0, 0, 'laser_medium')",
        (SUPPORT, _ago(5), _ago(4), json.dumps({"lowtemperaturediamond": 54, "tritium": 66})),
    )


def test_a_target_in_acquisition_is_mined_in_a_support_and_sold_here(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    """Use the support system's measured ring and the destination's buyers across the score and sheet."""
    _acquisition_world(conn)
    c = engine.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=NOW)
    assert c.pp_activity == "acquisition"
    source = c.evidence["acquisition_source"]
    assert source["name"] == "Appui" and source["state"] == "Fortified" and source["distance_ly"] == 17.0
    scores = {s["key"]: s for s in c.activity_scores}
    assert not scores["sell_mined_resources"].get("blocked")
    assert c.merit_score["capacity"] is None
    assert c.evidence["mining_basket_receipt"]["state"] == "complete"
    assert scores["sell_mined_resources"].get("decision_state") != "unavailable"
    assert c.best_activity == "sell_mined_resources" and c.merits_per_hour_est is not None
    assert c.alternatives and all(str(o.get("site") or "").startswith("Appui") for o in c.alternatives)
    assert all(not str(r.get("ring") or "").startswith("Cible") for r in c.evidence["rings"])
    assert [r["ring"] for r in source["here_rings"]] == ["Cible 1 A Ring"]
    ltd = next(o for o in c.alternatives if o["commodity"] == "lowtemperaturediamond")
    assert ltd["merits_per_ton"] == math.floor(0.752 * 2 * 175_000 / 1000) / 2 == 131.5
    merit = c.merit_score or {}
    assert merit["tons_per_hour"]["source"] == "appui" and "1 session(s) à Appui" in merit["tons_per_hour"]["detail"]
    assert merit["tons_per_hour"]["value"] == pytest.approx(120 / (2160 / 3600), abs=0.1)
    assert merit["merits_per_ton"]["value"] == pytest.approx((54 * 131.5 + 66 * 47.0) / 120, abs=0.01)
    assert merit["penalty"]["source"] == "loi" and merit["confidence"] == "C"
    data = sheet.build(conn, c, NOW, settings=settings, rules=RULES)
    retained = [b for b in data["buyers"] if (b["commodity"], b["station"]) == (c.best_commodity, c.best_station)]
    assert retained
    text = sheet.render(data, settings, RULES, NOW)
    assert "Minerai à extraire à Appui" in text and "Où vendre ici le minerai de l'appui" in text
    assert "le minerai extrait ici (1 A Ring) ne paierait rien (guides de la communauté, non mesuré)" in text
    best = next(o for o in c.alternatives if o["commodity"] == c.best_commodity)
    assert f"≈ {best['merits_per_ton']:.0f} mérites/t" in text
    from emerit.app import present

    decided = present.guide_verdict({"candidate": c.as_row()}, None, RULES)
    assert decided is not None and decided["state"] == "EXPLOITER"
    assert decided["phrase"].startswith("miner à Appui, puis vendre ici : viser ")
    plan = engine.sale_plan(
        conn, TARGET, {"lowtemperaturediamond": 54}, settings, RULES, c, NOW, mined_here={"lowtemperaturediamond": 0}
    )
    assert plan["items"][0]["best"]["merits"] == math.floor(0.752 * 54 * 175_000 / 1000)
    local = engine.sale_plan(conn, TARGET, {"tritium": 10}, settings, RULES, c, NOW, mined_here={"tritium": 10})
    assert local["items"][0]["best"]["merits"] == 0


def test_the_sale_plan_adds_the_squadron_advantage_to_the_whole_merits(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    """Apply the squadron bonus to the truncated base award."""
    _acquisition_world(conn)
    repo.set_squadron_state(
        conn,
        {
            "name": "Example Miners",
            "faction": "Sample Consortium",
            "principal": "powerplay_merits",
            "joined_at": _ago(500),
        },
    )
    c = engine.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=NOW)
    assert c.evidence["squadron"]["merits"] == pytest.approx(0.10)
    plan = engine.sale_plan(conn, TARGET, {"lowtemperaturediamond": 54}, settings, RULES, c, NOW, mined_here={})
    assert plan["items"][0]["best"]["merits"] == _law(54, 175_000) == 7_816


def test_without_a_support_in_reach_the_mining_stays_blocked(conn: sqlite3.Connection, settings: Settings) -> None:
    """Only a support system within the configured range for its Powerplay state qualifies."""
    _acquisition_world(conn, support_x=25.0)
    far = engine.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=NOW)
    scores = {s["key"]: s for s in far.activity_scores}
    assert scores["sell_mined_resources"]["blocked"] == engine.ACQUISITION_MINING_BLOCK
    assert "aucun Consolidé à 20 AL ni Défendu à 30 AL connu" in scores["sell_mined_resources"]["detail"]
    assert "acquisition_source" not in far.evidence
    conn.execute("DELETE FROM pp_observations")
    _system(conn, SUPPORT, "Appui", POWER, "Stronghold", x=25.0)
    _system(conn, TARGET, "Cible", None, "Unoccupied", x=0.0)
    near = engine.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=NOW)
    assert near.evidence["acquisition_source"]["state"] == "Stronghold"


def test_the_acquisition_loop_counts_the_trip_from_the_support() -> None:
    """Include the laden trip to the target and the return to the support system."""
    measures = loops.LoopMeasures(jump_seconds=(46.0, 10), stop_seconds=(321.5, 4), jump_ranges={"lakonminer": 25.0})
    source = engine.AcquisitionSource(
        place=loops.Place(SUPPORT, "Appui", (14.5, 0.0, 0.0), "Fortified"),
        distance_ly=14.5,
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
    factor = engine.acquisition_loop(200.0, 214, source, target, measures, "lakonminer")
    fill, trip = 214 / 200.0 * 3600.0, 2 * (46.0 + 321.5)
    assert factor is not None and factor.value == round(fill / (fill + trip), 3)
    assert "boucle Appui ⇄ Cible estimée" in factor.detail and "lakonminer" not in factor.detail
    assert engine.acquisition_loop(None, 214, source, target, measures, "lakonminer") is None
    assert engine.acquisition_loop(200.0, 214, source, target, loops.LoopMeasures(), "lakonminer") is None
    merit = score.score_candidate(
        175_000, "laser", trials.TrialSummary(sessions=1, tons=200, mining_seconds=3600), score.Calibration(), RULES,
        score.Context(activity="acquisition"),
        loop=factor,
    )  # fmt: skip
    assert merit.loop_share == factor.value


def test_provisional_support_yields_cache_only_identical_unmeasured_inputs(monkeypatch):
    from dataclasses import replace

    original = score.score_candidate
    calls = []

    def counted(*args, **kwargs):
        calls.append((args[0], args[1]))
        return original(*args, **kwargs)

    monkeypatch.setattr(score, "score_candidate", counted)
    monkeypatch.setattr(engine, "_SUPPORT_CACHE_LIMIT", 2)
    comparison = engine._SupportComparisons()
    context = score.Context(activity="acquisition")
    calibration = score.Calibration()
    inputs = dict(site_name="Synthetic A", fragments_label="", role_context=None, ground_reference=None, capacity=100)

    def estimate(price=250000, summary=None, context=context, cache=comparison, basket=None, **changes):
        return engine._support_yield(
            price,
            "laser",
            summary or trials.TrialSummary(),
            calibration,
            RULES,
            context,
            inputs | changes,
            basket,
            cache,
        )

    assert estimate() == estimate(site_name="Synthetic B")
    assert len(calls) == 1
    assert estimate(price=310000) == estimate(price=310000, cache=None)
    assert len(calls) == 3
    estimate(context=replace(context, merit_bonus=0.1))
    estimate(capacity=85)
    measured = trials.TrialSummary(sessions=1, tons=40, mining_seconds=3600)
    estimate(summary=measured)
    estimate(summary=measured)
    estimate(ground_reference=measured)
    estimate(basket=score.Factor(75.0, "sample", "synthetic"))
    assert len(calls) == 9 and len(comparison.yields) == 2
    estimate(cache=engine._SupportComparisons())
    assert len(calls) == 10


def test_provisional_routes_keep_the_exact_outfit_ring_buyer_and_rearm(monkeypatch):
    from types import SimpleNamespace

    origin = loops.Place(910, "Synthetic Origin", (3.0, 0.0, 0.0))
    target = loops.Place(920, "Synthetic Target", (0.0, 0.0, 0.0))
    source = SimpleNamespace(place=origin)
    measures = loops.LoopMeasures()
    outfit = SimpleNamespace(physical_mining_outfit=True, fleet_ship=object(), role=SimpleNamespace(legacy=False))
    other = SimpleNamespace(physical_mining_outfit=True, fleet_ship=object(), role=SimpleNamespace(legacy=False))
    observed = []

    def route(origin, target, measures, context, *, markets, site, rearm, station, capacity):
        observed.append((context, markets, site, rearm, station, capacity))
        if markets[0][0] == 0:
            return None
        seconds = 200.0 if site.endswith("A Ring") else 400.0
        return loops._Route(origin, seconds, "B" if rearm else "C", "Recorded or estimated trip")

    monkeypatch.setattr(loops, "fleet_mining_trip", route)
    comparison = engine._SupportComparisons()

    def factor(role=outfit, ring="1 A Ring", market=11, rearm=True, capacity=100, cache=comparison):
        sale = {"market_id": market, "station": "Port", "rearm": rearm}
        return engine.acquisition_loop(
            100,
            capacity,
            source,
            target,
            measures,
            None,
            method="laser",
            sale=sale,
            role_context=role,
            route_markets=((market, "Port"),),
            extraction_site=ring,
            comparisons=cache,
        )

    first = factor()
    assert first == factor() and first.value == round(3600 / 3800, 3) and first.source == "toi"
    assert len(observed) == 1
    assert factor(ring="1 B Ring").value == 0.9
    assert factor(rearm=False).source == "règles"
    assert factor(role=other).value == first.value
    assert factor(capacity=50).value != first.value
    assert factor(market=0) is None and factor(market=0) is None
    assert len(observed) == 6
    detailed = factor(cache=None)
    assert detailed.value == first.value and detailed.source == first.source and detailed.detail
    assert first.detail == "" and len(observed) == 7


def test_an_estimated_support_needs_the_margin_to_pass_a_measured_one() -> None:
    """An unmeasured support must exceed the measured option by the configured margin."""
    margin = RULES.score.acquisition_estimate_margin
    assert margin == 0.25
    measured = engine.support_rank(True, 20_400.0, "B", 14.5, margin)
    assert measured > engine.support_rank(True, 21_600.0, "C", 24.5, margin)
    assert engine.support_rank(True, 20_400.0 * 1.26, "C", 24.5, margin) > measured
    assert engine.support_rank(True, 1.0, "C", 24.5, margin) > engine.support_rank(False, 0.0, None, 14.5, margin)
    assert engine.support_rank(True, 100.0, "A", 10.0, margin) > engine.support_rank(True, 100.0, "B", 20.0, margin)


def test_a_ring_where_you_measured_a_session_is_not_set_aside_for_a_low_mean_content() -> None:
    """A legacy aggregate cannot establish distinct asteroids or disqualify a ring."""
    prospect = {"ring": "Sample 3 A Ring", "asteroids": 65, "hits": 18, "share": 0.013, "method": "laser"}
    option = {
        "commodity": "bromellite",
        "usable": True,
        "prospect": prospect,
        "sell_price": 84_500,
        "index": 1.0,
        "site": "Sample 3 A Ring",
    }
    options, weak = engine._apply_ring_measurements([dict(option)], RULES.verification)
    assert not weak and options[0]["usable"]
    options, weak = engine._apply_ring_measurements(
        [dict(option)], RULES.verification, mined=frozenset({"sample 3 a ring"})
    )
    assert not weak and options[0]["usable"]
