# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Measure one-way travel independently of quota waiting, other docking and subsequent sales."""

from __future__ import annotations

from typing import Any

from emerit import activities, loops
from emerit.collector import run_backfill
from emerit.config import Settings
from emerit.storage import db
from tests.conftest import write_journal
from tests.test_power_loops import RULES

ALD = "A. Lavigny-Duval"
HOME, TARGET = 76101, 76102
CARRIER, DEPOT, EXCHANGE = 3700005511, 83101, 83102


def _ev(stamp: str, event: str, **fields: Any) -> dict[str, Any]:
    return {"timestamp": f"2026-08-11T{stamp}Z", "event": event, **fields}


def _dock(stamp: str, station: str, market_id: int, system: str, address: int, kind: str = "Orbis") -> dict[str, Any]:
    return _ev(
        stamp,
        "Docked",
        StationName=station,
        StationType=kind,
        MarketID=market_id,
        StarSystem=system,
        SystemAddress=address,
        LandingPads={"Small": 4, "Medium": 6, "Large": 4},
        StationServices=["dock", "commodities", "powerplay"],
    )


def mixed_evening() -> list[dict[str, Any]]:
    """Build a fictional delivery and loss-making sale with no observed return."""
    return [
        _ev("12:00:00", "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="r1"),
        _ev("12:00:10", "LoadGame", Commander="Secret", FID="F1", Ship="PantherMkII", Credits=1, Loan=0),
        _ev("12:00:11", "Powerplay", Power=ALD, Rank=132, Merits=20_000, TimePledged=1_200_000),
        _ev("12:00:12", "Loadout", Ship="panthermkii", CargoCapacity=640, Modules=[]),
        _ev(
            "12:02:00",
            "FSDJump",
            StarSystem="Sample Ridge",
            SystemAddress=HOME,
            StarPos=[0.0, 0.0, 0.0],
            JumpDist=18.5,
            ControllingPower=ALD,
            Powers=[ALD],
            PowerplayState="Stronghold",
        ),
        _dock("12:04:00", "TST-001", CARRIER, "Sample Ridge", HOME, "FleetCarrier"),
        _ev("12:05:00", "Undocked", StationName="TST-001", MarketID=CARRIER),
        _dock("12:08:00", "Origin Depot", DEPOT, "Sample Ridge", HOME),
        # l'attente du quota des rapports, puis la collecte et l'achat
        _ev("12:15:00", "PowerplayCollect", Power=ALD, Type="lavignystrategicreports", Count=120),
        _ev("12:15:20", "PowerplayCollect", Power=ALD, Type="lavignystrategicreports", Count=120),
        _ev("12:16:30", "MarketBuy", MarketID=DEPOT, Type="biowaste", Count=400, BuyPrice=72, TotalCost=28_800),
        _ev("12:17:10", "Undocked", StationName="Origin Depot", MarketID=DEPOT),
        _ev(
            "12:19:00",
            "FSDJump",
            StarSystem="Sample Reach",
            SystemAddress=TARGET,
            StarPos=[18.5, 0.0, 0.0],
            JumpDist=18.5,
            ControllingPower="Denton Patreus",
            Powers=["Denton Patreus", ALD],
            PowerplayState="Exploited",
        ),
        _dock("12:24:30", "Target Exchange", EXCHANGE, "Sample Reach", TARGET, "Coriolis"),
        _ev("12:25:00", "PowerplayDeliver", Power=ALD, Type="lavignystrategicreports", Count=240),
        _ev("12:25:01", "PowerplayMerits", Power=ALD, MeritsGained=1440, TotalMerits=21_440),
        _ev(
            "12:25:20",
            "MarketSell",
            MarketID=EXCHANGE,
            Type="biowaste",
            Count=400,
            SellPrice=50,
            TotalSale=20_000,
            AvgPricePaid=72,
        ),
        _ev("12:25:22", "PowerplayMerits", Power=ALD, MeritsGained=600, TotalMerits=22_040),
        _ev("12:30:00", "Shutdown"),
    ]


def _measures(settings: Settings, events: list[dict[str, Any]]) -> loops.LoopMeasures:
    write_journal(settings.journal_dir, "Journal.2026-08-11T120000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        return loops.measure(conn, RULES)
    finally:
        conn.close()


def test_a_trip_never_flown_back_is_measured_one_way(settings: Settings) -> None:
    """Measure the eight minutes between the final purchase and arrival, excluding the quota wait."""
    measures = _measures(settings, mixed_evening())
    assert measures.loops == ()
    assert measures.trips == (
        loops.MeasuredTrip(
            HOME, "Sample Ridge", TARGET, "Sample Reach", 480.0, 1, "2026-08-11T12:16:30Z", ("flood", "transport")
        ),
    )
    assert measures.jump_ranges == {"panthermkii": 18.5}
    assert loops.route_summaries(measures) == []
    assert loops.trip_summaries(measures) == [
        "Sample Ridge → Sample Reach : aller 8,0 min (une fois). Sauts à l’aller : 1. Boucle estimée : 16 min"
        " si le retour dure autant."
    ]


def test_a_one_way_route_prices_the_loop_until_a_loop_is_flown(settings: Settings) -> None:
    """Use both legs of the estimated return trip until a closed loop is measured."""
    measures = _measures(settings, mixed_evening())
    home = loops.Place(HOME, "Sample Ridge", (0.0, 0.0, 0.0), "Stronghold")
    target = loops.Target(loops.Place(TARGET, "Sample Reach", (18.5, 0.0, 0.0), "Exploited"), "undermining")
    route = loops._measured_route(home, target, measures)
    assert route is not None and route.grade == "B" and route.seconds == 960.0
    assert route.text == (
        "boucle Sample Ridge ⇄ Sample Reach ≈ 16 min : l'aller mesuré 8,0 min (1 saut(s), médiane de tes 1 aller(s) sans"
        " retour relevé, de ta dernière collecte ou ton dernier achat à l'amarrage dans la cible), le retour supposé"
        " égal"
    )
    closed = loops.MeasuredLoop(
        HOME, "Sample Ridge", TARGET, "Sample Reach", 780.0, 2, "2026-08-12T20:00:00Z", ("flood",)
    )
    both = loops.LoopMeasures(loops=(closed,), trips=measures.trips)
    route = loops._measured_route(home, target, both)
    assert route is not None and route.grade == "A" and route.seconds == 780.0
    assert loops.trip_summaries(both) == [] and loops.route_summaries(both)[0].startswith("Sample Ridge ⇄ Sample Reach")


def test_the_flood_origin_and_the_rules_screen_know_the_one_way_route(settings: Settings) -> None:
    """Le départ du marché inondé seul prend la route d'un aller, mesurée, devant une estimée ; l'écran Règles la
    résume sous « Ton aller mesuré »."""
    measures = _measures(settings, mixed_evening())
    target = loops.Target(
        loops.Place(TARGET, "Sample Reach", (18.5, 0.0, 0.0), "Exploited"), "undermining", "Denton Patreus", 0.15
    )
    home = loops.Place(HOME, "Sample Ridge", (0.0, 0.0, 0.0), "Stronghold")

    class Context:
        own = (home,)
        by_address = {HOME: home}
        ship = None

        @staticmethod
        def supplies(_address: int) -> dict[str, loops.Offer]:
            return {"biowaste": loops.Offer("biowaste", 72, "Origin Depot")}

    quotes = [loops.Offer("biowaste", 50, "Target Exchange")]
    choice = loops._flood_origin(target, quotes, Context(), RULES, measures)  # type: ignore[arg-type]
    assert choice is not None and choice[2].grade == "B" and choice[2].seconds == 960.0
    rows = activities._measured_routes(measures)
    assert rows[0][0] == "Ton aller mesuré" and rows[0][1].startswith("Sample Ridge → Sample Reach : aller 8,0 min")
    assert "Retour estimé" in rows[0][2] and "Confiance B" in rows[0][2]
