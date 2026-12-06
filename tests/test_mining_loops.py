# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Exercise ring extraction, docking, resupply, split sales, reconnects and refinery output in mining circuits."""

from __future__ import annotations

import math
import sqlite3
from contextlib import closing
from typing import Any

import pytest

from emerit import candidates as engine
from emerit import loops, mining_loops, score, sheet, trials
from emerit.collector import run_backfill
from emerit.config import Settings
from emerit.journal.events import RETAINED_EVENTS
from emerit.powerplay import parse_timestamp
from emerit.records import MarketItem, StationSighting
from emerit.rules import load_rules
from emerit.storage import db, repo
from tests.conftest import write_journal
from tests.test_candidates import _ring

RULES = load_rules()
POWER = "Arissa Lavigny-Duval"
SUPPORT, TARGET = 9201, 9202
DEPOT, BIRCH, AMBER, LINDEN = 92011, 92021, 92022, 92023
NOW_LOOP = "2026-10-03T10:37:00Z"


def test_historical_bids_search_only_the_selected_market_and_commodity(conn):
    rows = [
        (1, "gold", 10, "2026-01-01", "2026-01-05"),
        (1, "gold", 20, "2026-01-02", "2026-01-05"),
        (1, "gold", 21, "2026-01-02", "2026-01-05"),
        (1, "gold", 0, "2026-01-03", "2026-01-06"),
        (2, "gold", 99, "2026-01-04", "2026-01-08"),
        (1, "silver", 98, "2026-01-04", "2026-01-08"),
    ]
    conn.executemany(
        "INSERT INTO market_observations(market_id,commodity,sell_price,observed_at,last_confirmed_at,source,change_kind)"
        " VALUES (?,?,?,?,?,'test','change')",
        rows,
    )
    queries = []
    conn.set_trace_callback(queries.append)
    try:
        assert repo.market_price_between(conn, 1, "gold", "2026-01-04", "2026-01-05") == 21
        assert repo.market_price_between(conn, 1, "gold", "2026-01-06", "2026-01-07") is None
    finally:
        conn.set_trace_callback(None)
    plan = conn.execute("EXPLAIN QUERY PLAN " + queries[-1]).fetchall()
    assert any("market_id=? AND commodity=?" in row[3] for row in plan)


def _ev(stamp: str, event: str, **fields: Any) -> dict[str, Any]:
    return {"timestamp": f"2026-10-03T{stamp}Z", "event": event, **fields}


def _spread(start: str, end: str, items: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    """`items` (événement, champs) répartis à intervalles réguliers de `start` à `end` compris."""
    from datetime import datetime

    begin = datetime.fromisoformat(f"2026-10-03T{start}+00:00")
    finish = datetime.fromisoformat(f"2026-10-03T{end}+00:00")
    step = (finish - begin) / max(1, len(items) - 1)
    out = []
    for index, (event, fields) in enumerate(items):
        moment = begin + step * index
        out.append({"timestamp": moment.strftime("%Y-%m-%dT%H:%M:%SZ"), "event": event, **fields})
    return out


def _mining(
    prospectors: int,
    collectors: int,
    refined: dict[str, int],
    prospected: int,
    syntheses: int,
    materials: tuple[tuple[str, float], ...] = (("tritium", 9.0),),
) -> list:
    """Une session : prospecteurs, prospections, collecteurs, tonnes raffinées et synthèses entremêlés."""
    found = [{"Name": name, "Proportion": proportion} for name, proportion in materials]
    blocks: list[list[tuple[str, dict[str, Any]]]] = [
        [("LaunchDrone", {"Type": "Prospector"})] * prospectors,
        [("ProspectedAsteroid", {"Materials": found, "Content": "x"})] * prospected,
        [("LaunchDrone", {"Type": "Collection"})] * collectors,
        [("MiningRefined", {"Type": f"${commodity}_name;"}) for commodity, tons in refined.items() for _ in range(tons)],
        [("Synthesis", {"Name": "Limpet Basic", "Materials": [{"Name": "iron", "Count": 10}, {"Name": "nickel",
                                                                                              "Count": 10}]})]
        * syntheses,
    ]  # fmt: skip
    # chaque sorte répartie sur toute la session, comme en jeu : des collecteurs partent jusqu'à la fin
    placed = [((index + 0.5) / len(block), rank, item) for rank, block in enumerate(blocks) for index, item in
              enumerate(block)]  # fmt: skip
    return [item for _position, _rank, item in sorted(placed, key=lambda entry: (entry[0], entry[1]))]


def _station_fields(name: str, market: int, services: list[str], system: str, address: int) -> dict[str, Any]:
    return {
        "StationName": name,
        "StationType": "Outpost",
        "MarketID": market,
        "StarSystem": system,
        "SystemAddress": address,
        "StationServices": services,
    }


def loop_events() -> list[dict[str, Any]]:
    """Generate a mixed-ore run with a reconnect and two buyers."""
    support = {"ControllingPower": POWER, "Powers": [POWER], "PowerplayState": "Fortified"}
    target = {"Powers": [POWER], "PowerplayState": "Unoccupied"}
    ring = {"Body": "Appui 3 A Ring", "BodyType": "PlanetaryRing", "StarSystem": "Appui", "SystemAddress": SUPPORT}
    sell = {"AvgPricePaid": 0}
    load = {"Commander": "Test", "FID": "F1", "Ship": "LakonMiner", "ShipID": 23, "Credits": 1, "Loan": 0}
    events = [
        _ev("08:46:12", "LoadGame", **load),
        _ev("08:46:18", "Loadout", Ship="lakonminer", ShipID=23, CargoCapacity=214,
            Modules=[{"Slot": "LargeHardpoint1", "Item": "hpt_miningtoolv2_fixed_large"}]),
        _ev("08:46:46", "Powerplay", Power="A. Lavigny-Duval", Rank=52, Merits=80_000, TimePledged=1),
        _ev("08:46:47", "Location", StarSystem="Appui", SystemAddress=SUPPORT, StarPos=[0.0, 0.0, 0.0], Docked=False,
            **support),
        _ev("08:46:49", "Cargo", Vessel="Ship", Count=0, Inventory=[]),
        _ev("08:51:06", "SupercruiseEntry", StarSystem="Appui", SystemAddress=SUPPORT),
        _ev("08:53:07", "SupercruiseExit", Body="Dépôt", BodyType="Station", StarSystem="Appui",
            SystemAddress=SUPPORT),
        _ev("08:54:12", "Docked", **_station_fields("Dépôt", DEPOT, ["dock", "rearm"], "Appui", SUPPORT)),
        _ev("08:54:42", "BuyDrones", Type="Drones", Count=140, BuyPrice=101, TotalCost=14_140),
        _ev("08:58:18", "Undocked", StationName="Dépôt", MarketID=DEPOT),
        _ev("08:58:58", "SupercruiseEntry", StarSystem="Appui", SystemAddress=SUPPORT),
        _ev("09:00:19", "SupercruiseExit", **ring),
        _ev("09:01:12", "SupercruiseEntry", StarSystem="Appui", SystemAddress=SUPPORT),
        _ev("09:01:29", "SupercruiseExit", **ring),
    ]  # fmt: skip
    events += _spread("09:02:10", "09:38:30", _mining(95, 76, {"lowtemperaturediamond": 52, "tritium": 70}, 87, 9))
    events += [
        _ev("09:38:44", "LoadGame", **load),
        _ev("09:38:49", "Location", StarSystem="Appui", SystemAddress=SUPPORT, StarPos=[0.0, 0.0, 0.0], Docked=False,
            **support),
        _ev("09:38:52", "Cargo", Vessel="Ship", Count=136, Inventory=[
            {"Name": "lowtemperaturediamond", "Count": 52}, {"Name": "tritium", "Count": 70},
            {"Name": "drones", "Count": 14}]),
    ]  # fmt: skip
    events += _spread("09:39:55", "09:46:50", _mining(21, 22, {"tritium": 18}, 12, 6))
    events += [
        _ev("09:46:55", "EjectCargo", Type="drones", Count=4, Abandoned=True),
        _ev("09:47:02", "MiningRefined", Type="$tritium_name;"),
        _ev("09:47:04", "Cargo", Vessel="Ship", Count=141),
        _ev("09:50:24", "StartJump", JumpType="Hyperspace", StarSystem="Cible", SystemAddress=TARGET),
        _ev("09:50:43", "FSDJump", StarSystem="Cible", SystemAddress=TARGET, StarPos=[17.0, 0.0, 0.0],
            JumpDist=17.0, **target),
        _ev("09:53:28", "Docked", **_station_fields("Birch", BIRCH, ["dock", "commodities"], "Cible", TARGET)),
        _ev("09:53:37", "Market", MarketID=BIRCH, StationName="Birch", StarSystem="Cible"),
        _ev("09:54:29", "Undocked", StationName="Birch", MarketID=BIRCH),
        _ev("09:56:40", "Docked", **_station_fields("Amber", AMBER, ["dock", "commodities", "rearm"], "Cible", TARGET)),
        _ev("09:56:48", "Market", MarketID=AMBER, StationName="Amber", StarSystem="Cible"),
        _ev("09:58:22", "MarketSell", MarketID=AMBER, Type="tritium", Count=89, SellPrice=56_000,
            TotalSale=89 * 56_000, **sell),
        _ev("09:58:23", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=4_121, TotalMerits=84_121),
        _ev("09:59:26", "Undocked", StationName="Amber", MarketID=AMBER),
        _ev("10:03:12", "Docked", **_station_fields("Linden", LINDEN, ["dock", "commodities"], "Cible", TARGET)),
        _ev("10:03:18", "Market", MarketID=LINDEN, StationName="Linden", StarSystem="Cible"),
        _ev("10:03:25", "MarketSell", MarketID=LINDEN, Type="lowtemperaturediamond", Count=52, SellPrice=160_000,
            TotalSale=52 * 160_000, **sell),
        _ev("10:03:26", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=6_881, TotalMerits=91_002),
        _ev("10:03:54", "Shutdown"),
    ]  # fmt: skip
    return events


def afternoon_events() -> list[dict[str, Any]]:
    """Generate a return to the support ring with a restock and two differently priced sales."""
    support = {"ControllingPower": POWER, "Powers": [POWER], "PowerplayState": "Fortified"}
    target = {"Powers": [POWER], "PowerplayState": "Unoccupied"}
    ring = {"Body": "Appui 3 A Ring", "BodyType": "PlanetaryRing", "StarSystem": "Appui", "SystemAddress": SUPPORT}
    sell = {"AvgPricePaid": 0}
    load = {"Commander": "Test", "FID": "F1", "Ship": "LakonMiner", "ShipID": 23, "Credits": 1, "Loan": 0}
    linden = _station_fields("Linden", LINDEN, ["dock", "commodities"], "Cible", TARGET)
    amber = _station_fields("Amber", AMBER, ["dock", "commodities", "rearm"], "Cible", TARGET)
    tern = _station_fields("Tern", 92024, ["dock"], "Cible", TARGET)
    events = [
        _ev("11:45:27", "LoadGame", **load),
        _ev("11:45:52", "Location", StarPos=[17.0, 0.0, 0.0], Docked=True, **linden, **target),
        _ev("11:45:53", "Loadout", Ship="lakonminer", ShipID=23, CargoCapacity=214,
            Modules=[{"Slot": "LargeHardpoint1", "Item": "hpt_miningtoolv2_fixed_large"}]),
        _ev("11:45:54", "Cargo", Vessel="Ship", Count=0, Inventory=[]),
        _ev("11:46:24", "Undocked", StationName="Linden", MarketID=LINDEN),
        _ev("11:48:03", "Docked", **tern),
        _ev("11:49:14", "Undocked", StationName="Tern", MarketID=92024),
        _ev("11:52:33", "Docked", **amber),
        _ev("11:52:54", "BuyDrones", Type="Drones", Count=214, BuyPrice=101, TotalCost=21_614),
        _ev("11:52:57", "Cargo", Vessel="Ship", Count=214),
        _ev("11:54:06", "Undocked", StationName="Amber", MarketID=AMBER),
        _ev("11:55:19", "FSDJump", StarSystem="Appui", SystemAddress=SUPPORT, StarPos=[0.0, 0.0, 0.0], JumpDist=17.0,
            **support),
        _ev("11:57:09", "SupercruiseExit", **ring),
    ]  # fmt: skip
    mining = _spread(
        "11:58:44",
        "12:29:05",
        _mining(36, 74, {"bromellite": 194, "tritium": 20}, 31, 2, (("bromellite", 7.2), ("tritium", 4.0))),
    )
    mining += [_ev(stamp, "EjectCargo", Type="drones", Count=count, Abandoned=True)
               for stamp, count in (("12:06:55", 76), ("12:21:44", 20), ("12:24:39", 16))]  # fmt: skip
    events += sorted(mining, key=lambda e: e["timestamp"])
    events += [
        _ev("12:30:56", "FSDJump", StarSystem="Cible", SystemAddress=TARGET, StarPos=[17.0, 0.0, 0.0], JumpDist=17.0,
            **target),
        _ev("12:32:59", "Docked", **amber),
        *[_ev(f"12:33:0{index}", "MiningRefined", Type="$tritium_name;") for index in range(3)],
        _ev("12:33:08", "Market", MarketID=AMBER, StationName="Amber", StarSystem="Cible"),
        _ev("12:33:19", "MarketSell", MarketID=AMBER, Type="tritium", Count=20, SellPrice=56_000,
            TotalSale=20 * 56_000, **sell),
        _ev("12:33:20", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=926, TotalMerits=91_928),
        _ev("12:34:16", "MarketSell", MarketID=AMBER, Type="tritium", Count=3, SellPrice=56_000, TotalSale=3 * 56_000,
            **sell),
        _ev("12:34:43", "Undocked", StationName="Amber", MarketID=AMBER),
        _ev("12:37:53", "Docked", **linden),
        _ev("12:38:00", "Market", MarketID=LINDEN, StationName="Linden", StarSystem="Cible"),
        _ev("12:38:05", "MarketSell", MarketID=LINDEN, Type="bromellite", Count=194, SellPrice=78_000,
            TotalSale=194 * 78_000, **sell),
        _ev("12:38:06", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=12_516, TotalMerits=104_444),
        _ev("12:38:07", "Cargo", Vessel="Ship", Count=0),
        _ev("12:38:21", "Shutdown"),
    ]  # fmt: skip
    return events


AFTERNOON_PRICES = {AMBER: {"tritium": 56_000, "bromellite": 48_000}, LINDEN: {"tritium": 45_000, "bromellite": 78_000}}


def _afternoon(settings: Settings, *, noon: bool = False) -> sqlite3.Connection:
    """La base de la boucle de l'après-midi (et de celle de midi quand `noon`), dérivée, avec les marchés des deux
    stations de la cible relus pendant la boucle."""
    if noon:
        write_journal(settings.journal_dir, "Journal.2026-10-03T084600.01.log", loop_events())
    write_journal(settings.journal_dir, "Journal.2026-10-03T120100.01.log", afternoon_events())
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    repo.set_squadron_state(
        conn,
        {"name": "IVY", "faction": "Ivy Survey", "principal": "powerplay_merits", "faction_advantage": "mining",
         "joined_at": "2026-09-18T02:07:00Z"},
    )  # fmt: skip
    trials.rebuild(conn, settings, RULES)
    for market, prices in AFTERNOON_PRICES.items():
        repo.record_market_observations(
            conn,
            market,
            "2026-10-03T09:57:00Z",
            None,
            "journal",
            [MarketItem(commodity, price, 0, 3, 0) for commodity, price in prices.items()],
            None,
        )
    if noon:
        repo.record_market_observations(
            conn, AMBER, "2026-10-03T09:57:00Z", None, "journal", [MarketItem("lowtemperaturediamond", 160_000, 0, 3, 0)],
            None,
        )  # fmt: skip
    return conn


def test_system_guides_share_journal_input_and_keep_the_same_estimates(settings, monkeypatch):
    from emerit.app.engine import AppEngine

    with closing(_afternoon(settings)) as conn:
        _world(conn)
    moment = parse_timestamp("2026-10-03T12:42:00Z")
    app = AppEngine(settings, clock=lambda: moment)
    requests = 0
    read = repo.mining_loop_events

    def counted(conn):
        nonlocal requests
        requests += 1
        return read(conn)

    monkeypatch.setattr(repo, "mining_loop_events", counted)

    def guide(address, name):
        result = app.guide(address, name, allow_enrichment=False)
        assert result is not None
        return result["candidate"], result["text"]

    support = guide(SUPPORT, "Appui")
    target = guide(TARGET, "Cible")
    assert requests == 1 and target != support
    # Independent uncached reads of both systems produce the same scores and sheet text.
    monkeypatch.setattr(mining_loops.JournalHistory, "read", lambda self, conn: mining_loops._read_events(conn))
    assert support == guide(SUPPORT, "Appui")
    assert target == guide(TARGET, "Cible")
    assert requests == 3


def test_shared_history_still_reads_historical_prices_and_native_corrections(settings, monkeypatch):
    history = mining_loops.JournalHistory()
    with closing(_afternoon(settings)) as writer, closing(db.connect_readonly(settings.db_path)) as reader:

        def measured():
            with history.using(reader):
                return mining_loops.measure(reader, RULES)

        reader.execute("SAVEPOINT first_sheet")
        before = measured()
        events = history.read(reader)
        assert before == mining_loops.measure(reader, RULES)
        writer.execute(
            "UPDATE market_observations SET sell_price=100000 WHERE market_id=? AND commodity='tritium'", (LINDEN,)
        )
        assert measured() == before
        reader.execute("RELEASE first_sheet")
        reader.execute("SAVEPOINT second_sheet")
        updated = measured()
        assert history.read(reader) is events
        assert updated != before and updated == mining_loops.measure(reader, RULES)
        writer.execute("UPDATE journal_events SET payload=json_set(payload,'$.Count',1000) WHERE event='BuyDrones'")
        assert history.read(reader) is events and measured() == updated
        reader.execute("RELEASE second_sheet")
        reader.execute("SAVEPOINT corrected_sheet")
        corrected = measured()
        assert corrected != updated and corrected == mining_loops.measure(reader, RULES)
        reader.execute("RELEASE corrected_sheet")
        monkeypatch.setattr(mining_loops.JournalHistory, "max_bytes", 1)
        small = mining_loops.JournalHistory()
        reader.execute("SAVEPOINT bounded")
        assert small.read(reader) == tuple(small.read(reader))
        assert small._events is None
        reader.execute("RELEASE bounded")


def test_the_afternoon_loop_counts_its_second_sale_and_buys_its_drones_on_the_way(settings: Settings) -> None:
    conn = _afternoon(settings)
    try:
        measures = mining_loops.measure(conn, RULES)
    finally:
        conn.close()
    (loop,) = measures.loops
    assert loop.main_commodity == "bromellite" and loop.first_of_chain
    assert [(stop.station, stop.role) for stop in loop.stops] == [
        ("Linden", "before"), ("Tern", "before"), ("Amber", "drones"), ("Amber", "extra"), ("Linden", "sale"),
    ]  # fmt: skip
    assert loop.searched == 0 and loop.markets == 2 and loop.rearm_station == "Amber"
    assert loop.sale_stop is not None and loop.sale_stop.station == "Linden" and loop.sale_stop.rearm is False
    assert loop.phases["restock"] == 93  # 11:52:33 → 11:54:06, l'escale seule
    assert loop.phases["transit"] == 234  # 12:29:05 → 12:32:59, jusqu'à Amber
    assert loop.phases["sale"] == 104 + 190 + 28  # Amber, le trajet jusqu'à Linden, Linden
    assert loop.phases["search"] == 0
    assert "vente 5,4 min (2 escales)" in mining_loops.phases_text(loop)
    d = loop.drones
    assert (d.bought, d.syntheses, d.prospectors, d.collectors, d.ejected, d.gap) == (214, 2, 36, 74, 112, 0)
    assert loop.drones_per_ton == pytest.approx(110 / loop.tons, abs=1e-3) and loop.drones_per_ton < 0.55
    projection = mining_loops.project(loop, measures, RULES)
    assert projection is not None and projection.detour_seconds == 0
    assert projection.trip_seconds == pytest.approx(234 + 322 + 234, abs=0.1)
    assert projection.hold.tons == 214 and projection.hold.start_drones == math.ceil(loop.drones_per_ton * 214)


def test_two_loops_of_one_ring_are_measured_by_the_commodity_they_aimed_at(settings: Settings) -> None:
    conn = _afternoon(settings, noon=True)
    try:
        measures = mining_loops.measure(conn, RULES)
        bromellite = trials.summarize(conn, SUPPORT, recent=3, commodity="bromellite")
        mixed = trials.summarize(conn, SUPPORT, recent=3)
    finally:
        conn.close()
    assert [loop.main_commodity for loop in measures.loops] == ["tritium", "bromellite"]
    aimed = measures.drones_per_ton(SUPPORT, "Appui", "bromellite")
    assert aimed is not None and aimed[0] == pytest.approx(110 / measures.loops[1].tons, abs=1e-3)
    assert "sur ta(tes) 1 boucle(s) de Bromellite" in aimed[1]
    noon = measures.drones_per_ton(SUPPORT, "Appui", "tritium")
    assert noon is not None and noon[0] == pytest.approx(214 / 141, abs=1e-3)
    mixed_ratio = measures.drones_per_ton(SUPPORT, "Appui")
    assert mixed_ratio is not None and noon[0] > mixed_ratio[0] > aimed[0]
    assert measures.syntheses(SUPPORT, "bromellite") == (2, 1) and measures.syntheses(SUPPORT, "tritium") == (15, 1)
    legs = measures.legs(SUPPORT, TARGET, "bromellite")
    assert legs is not None and legs.loops == 1 and legs.commodity == "bromellite" and legs.sale_stops == 2
    # le débit et le panier : la session de bromellite seule, pas les trois mêlées
    assert bromellite.sessions == 1 and mixed.sessions >= 3
    assert bromellite.recent_refined["bromellite"] > 0.9 * sum(bromellite.recent_refined.values())
    assert bromellite.tons_per_hour > mixed.tons_per_hour


def test_historical_basket_guides_a_coherent_sale_and_restock(settings: Settings) -> None:
    """Le panier historique guide le plan retenu et reste consultable avec sa portée."""
    conn = _afternoon(settings)
    try:
        _ring(conn, SUPPORT, "Appui", 3, "Appui 3", [("Appui 3 A Ring", "eRingClass_Icy")])
        seen = "2026-10-03T12:38:00Z"
        # comme Eurybia 3 A Ring : un hotspot de bromellite (×2) et un de tritium
        repo.upsert_ring_signals(
            conn, SUPPORT, "Appui", 3, "Appui 3 A Ring", {"bromellite": 2, "tritium": 1}, seen, "journal"
        )
        for market, name, services in ((AMBER, "Amber", ["dock", "rearm"]), (LINDEN, "Linden", ["dock"])):
            repo.upsert_station(
                conn,
                StationSighting(market, TARGET, "Cible", name, "Outpost", None, 1_600.0, None, services, False, False,
                                seen, "journal", max_pad="L"),
            )  # fmt: skip
        now = parse_timestamp("2026-10-03T12:42:00Z")
        c = engine.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=now)
        assert c.pp_activity == "acquisition" and c.evidence["acquisition_source"]["name"] == "Appui"
        assert (c.best_commodity, c.best_station, c.best_sell_price) == ("tritium", "Amber", 56_000)
        receipt = c.evidence["mining_basket_receipt"]
        assert receipt["state"] == "complete" and receipt["branch"] == "historical"
        assert [(row["commodity"], row["tons"], row["option"]["station"]) for row in receipt["rows"]] == [
            ("bromellite", 194, "Linden"),
            ("tritium", 20, "Amber"),
        ]
        assert c.best_activity == "sell_mined_resources" and c.merits_per_hour_est is not None
        assert c.evidence["acquisition_source"].get("restock_station") in (None, c.best_station)
        assert c.merit_score["tons_per_hour"]["source"] == "appui"
        data = sheet.build(conn, c, now, settings=settings, rules=RULES)
        text = sheet.render(data, settings, RULES, now)
    finally:
        conn.close()
    retained = next(line for line in text.splitlines() if "Option de vente indicative" in line)
    assert "Amber" in retained and f"≈ {c.evidence['best_merits_per_ton']:.0f} mérites/t" in retained
    assert "Bromellite" in text and "Tritium" in text and "Amber" in text
    assert "Composition historique" in text
    assert "ordre retenu pour son réarmement" not in text  # Linden est le mieux payé
    # l'anneau de l'appui est prospecté (31 astéroïdes) : rien à prospecter ; les Destinations disent son anneau, et le
    # RES d'ici reste celui de la chasse aux primes
    assert "prospecter et noter la teneur" not in text
    from emerit.app import present

    row = c.as_row()
    assert present.site_text(row) == present.ring_class_text("Icy", short=True) and "?" not in present.site_text(row)
    assert "R" not in present.verification_flags(row).split()
    tips = " ".join(tip for tip in present.candidate_tooltips(row, RULES, now) if tip)
    assert "Appui 3 A Ring, l'anneau de l'appui (Appui) où miner" in tips


def test_the_rules_screen_shows_the_drone_rules(settings: Settings) -> None:
    """L'écran Règles dit les règles des drones, leur source et ce qui est un choix d'Emerit."""
    from emerit import activities

    text = sheet.render_text(activities.rules_document(RULES, settings))
    assert "une synthèse « Limpet Basic » en rend 4 pour Fer 10, Nickel 10" in text
    assert f"mesuré : {RULES.drones.source}" in text
    assert "collecteurs en vol à une reconnexion" in text and "choix d’Emerit" in text
    assert "une vente qui la vide ne paie que ce qu'elle tenait" in text


def test_a_carrier_transfer_counted_twice_by_the_game_leaves_no_gap() -> None:
    base = {"inventory": None, "hold_drones": None, "count": None, "name": None, "type": None, "drones_moved": None,
            "ship_id": None}  # fmt: skip

    def event(stamp: str, name: str, **fields: Any) -> mining_loops._Event:
        return mining_loops._Event(parse_timestamp(f"2026-09-30T{stamp}Z"), name, {**base, **fields})  # type: ignore[arg-type]

    hold = mining_loops._Hold(
        [
            event("12:37:00", "Cargo", inventory="array", hold_drones=140),
            event("12:44:37", "CargoTransfer", drones_moved=-140),
            event("12:44:45", "CargoTransfer", drones_moved=-140),
            event("12:44:48", "Cargo", count=0),
        ],
        RULES.drones,
    )
    assert hold.at(parse_timestamp("2026-09-30T12:44:50Z")) == 0
    assert hold.gaps(parse_timestamp("2026-09-30T12:37:01Z"), parse_timestamp("2026-09-30T12:45:00Z")) == []


def _measured(settings: Settings) -> tuple[sqlite3.Connection, mining_loops.MiningLoopMeasures]:
    write_journal(settings.journal_dir, "Journal.2026-10-03T084600.01.log", loop_events())
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    repo.set_squadron_state(
        conn,
        {"name": "IVY", "faction": "Ivy Survey", "principal": "powerplay_merits", "faction_advantage": "mining",
         "joined_at": "2026-09-18T02:07:00Z"},
    )  # fmt: skip
    trials.rebuild(conn, settings, RULES)
    # le marché de Amber relu à l'amarrage (son Market.json) : il achetait les diamants basse température au prix que
    # Linden les a payés, la vente de Linden était donc de la recherche des prix
    repo.record_market_observations(
        conn,
        AMBER,
        "2026-10-03T09:56:48Z",
        None,
        "journal",
        [MarketItem("lowtemperaturediamond", 160_000, 0, 3, 0)],
        None,
    )
    return conn, mining_loops.measure(conn, RULES)


def test_drone_events_are_retained_and_drone_rules_are_sourced() -> None:
    """Les achats, reventes et synthèses de drones sont retenus (leur ajout déclenche la relecture automatique des
    journaux) ; les règles des drones viennent du fichier, sourcées : une tonne chacun, quatre par synthèse « Limpet
    Basic » pour 10 fer et 10 nickel, le réarmement qui les vend."""
    assert {"BuyDrones", "SellDrones", "Synthesis"} <= RETAINED_EVENTS
    drones = RULES.drones
    assert drones.drone_tons == 1 and drones.per_synthesis == 4
    assert drones.synthesis_materials == {"iron": 10, "nickel": 10}
    assert "Achats, synthèses, reconnexions, ventes et largages de drones" in drones.source
    assert "journaux du jeu" in drones.source
    assert drones.sells_drones('["dock", "rearm"]') is True  # journal
    assert drones.sells_drones(["Dock", "Restock"]) is True  # dump Spansh
    assert drones.sells_drones('["dock", "commodities"]') is False
    assert drones.sells_drones(None) is None and drones.sells_drones("[]") is None
    assert RULES.squadron["limpet_synthesis"].discount == pytest.approx(0.5)


def test_a_hold_full_of_drones_and_the_syntheses_that_fill_it() -> None:
    """Au-delà d'un drone par tonne, une soute partie pleine de drones ne se remplit pas sans synthèse : 214 drones à
    1,52 drone par tonne raffinent 141 t, 180 t avec 15 synthèses, et il en faut 28 pour la remplir (280 fer, 280
    nickel), 140 de chaque avec l'avantage « Drones basiques : -50 % ». Sous un drone par tonne, il suffit d'emporter
    ce qu'il faut."""
    ratio = 214 / 141
    plan = mining_loops.hold_plan(214, ratio, 15, RULES.drones)
    assert plan.start_drones == 214 and plan.tons_without_synthesis == pytest.approx(141.0, abs=0.05)
    assert plan.tons == pytest.approx((214 + 60) / ratio, abs=0.05) == pytest.approx(180.5, abs=0.1)
    assert plan.fill_syntheses == math.ceil((ratio * 214 - 214) / 4) == 28
    assert plan.fill_materials == {"iron": 280, "nickel": 280} and not plan.full
    assert mining_loops.hold_plan(214, ratio, 28, RULES.drones).full
    assert mining_loops.hold_plan(214, ratio, 0, RULES.drones, discount=0.5).fill_materials == {
        "iron": 140,
        "nickel": 140,
    }
    light = mining_loops.hold_plan(214, 0.49, 0, RULES.drones)
    assert light.full and light.start_drones == math.ceil(0.49 * 214) and light.fill_syntheses == 0
    text = mining_loops.hold_text(plan, why="mesuré à Appui", measured_syntheses=" (ta médiane)")
    assert text.startswith("soute de 214 t partie pleine de drones, à 1,52 drone par tonne raffinée (mesuré à Appui)")
    assert "141 t sans synthèse, 180 t avec 15 synthèse(s) (ta médiane) ; 28 synthèses la rempliraient (Fer 280" in text
    assert "drones suffisent pour la remplir" in mining_loops.hold_text(light)


def test_the_reconnection_keeps_the_ring_of_the_session(settings: Settings) -> None:
    conn, _measures = _measured(settings)
    try:
        rows = conn.execute(
            "SELECT body_name, end_reason, duration_s, tons FROM mining_sessions ORDER BY started_at"
        ).fetchall()
    finally:
        conn.close()
    sessions = [tuple(row) for row in rows if row["tons"]]
    assert sessions == [("Appui 3 A Ring", "reconnexion", 2221, 122), ("Appui 3 A Ring", "saut", 427, 19)]


def test_the_measured_loop_of_2_october(settings: Settings) -> None:
    conn, measures = _measured(settings)
    conn.close()
    assert len(measures.loops) == 1
    loop = measures.loops[0]
    assert (loop.source_name, loop.target_name, loop.rings) == ("Appui", "Cible", ("Appui 3 A Ring",))
    assert loop.tons == 141 and loop.refined == {"lowtemperaturediamond": 52, "tritium": 89}
    assert loop.merits == 11_002 and loop.points == pytest.approx((3_747 + 6_256) / 4)
    assert loop.effect == "acquisition" and loop.capacity == 214 and loop.first_of_chain
    d = loop.drones
    assert (d.start, d.bought, d.syntheses, d.synthesized, d.prospectors, d.collectors, d.ejected) == (
        0, 140, 15, 60, 116, 98, 4,
    )  # fmt: skip
    assert d.launched == 214 and d.materials == {"iron": 150, "nickel": 150}
    # 5 drones attendus à la reconnexion, 14 relus ; puis 9 de moins que zéro au compte : 18 de plus que lui
    assert d.gap == 18 and d.end == 0
    assert loop.drones_per_ton == pytest.approx(214 / 141, abs=1e-3)
    assert loop.tons_per_hour == pytest.approx(141 / (2648 / 3600), abs=0.1)
    (reconnect,) = loop.reconnects
    assert reconnect.at == "2026-10-03T09:38:44Z" and reconnect.seconds == 85 and reconnect.hold_gap == 9
    # les collecteurs lancés dans les 5 min d'avant le chargement (`reconnect_flight_seconds`) : en vol
    launched = [
        e["timestamp"]
        for e in loop_events()
        if e["event"] == "LaunchDrone"
        and e["Type"] == "Collection"
        and "09:33:44" <= e["timestamp"][11:19] <= "09:38:44"
    ]
    assert reconnect.in_flight == len(launched) > 0
    assert loop.phases["restock"] == 553  # 08:51:06 → 09:00:19, de l'anneau au dépôt et retour
    assert loop.phases["start"] == 882 - 553
    assert loop.phases["mining"] == 2221 + 427 and loop.phases["reconnect"] == 85
    assert loop.phases["transit"] == 386 and loop.phases["sale"] == 166
    assert loop.phases["search"] == 626 - 166  # Birch sans vente, le trajet, Linden en plus de Amber
    assert loop.sale_stop is not None and loop.sale_stop.station == "Amber" and loop.sale_stop.rearm is True
    assert [stop.kind for stop in loop.stops] == ["drones", "search", "sale", "sale"] and loop.searched == 2
    # Linden a vendu les diamants au prix de Amber : de la recherche des prix, pas une escale de vente en plus
    assert [stop.role for stop in loop.stops] == ["drones", "search", "sale", "search"] and loop.markets == 3
    assert loop.rearm_station == "Amber" and loop.main_commodity == "tritium"
    assert loop.counted_seconds == 553 + 2648 + 386 + 166
    assert loop.excluded_seconds == 329 + 85 + 460
    text = mining_loops.excluded_text(loop)
    assert "recherche des prix 7,7 min (3 marchés)" in text and "reconnexion 1,4 min" in text
    assert mining_loops.drones_text(loop).startswith("140 achetés, 15 synthèse(s) (60 drones, Fer 150, Nickel 150),")
    assert "214 lancés (Prospecteur 116, Collecteur 98)" in mining_loops.drones_text(loop)
    assert "soute relue par le jeu : 18 de plus que ce compte" in mining_loops.drones_text(loop)


def test_the_loop_redone_with_a_hold_full_of_drones(settings: Settings) -> None:
    conn, measures = _measured(settings)
    conn.close()
    loop = measures.loops[0]
    projection = mining_loops.project(loop, measures, RULES)
    assert projection is not None
    assert projection.hold.tons == pytest.approx(180.5, abs=0.1) and projection.hold.syntheses == 15
    mining = projection.hold.tons / (141 / 2648)
    assert projection.mining_seconds == pytest.approx(mining, abs=1.0)
    assert projection.trip_seconds == pytest.approx(386 + 166 + 386, abs=0.1) and not projection.back_measured
    assert projection.seconds / 60 == pytest.approx(72.1, abs=0.1)
    assert projection.points == pytest.approx(2_500.75 / 141 * projection.hold.tons, abs=0.5)
    assert projection.points_per_hour == pytest.approx(2_663, abs=3)
    assert "214 drones au départ : 141 t sans synthèse, 180 t avec tes 15 (28 pour la remplir) ; ≈ 72 min" in (
        mining_loops.projection_text(projection)
    )


def test_the_measured_loop_feeds_the_acquisition_trip(settings: Settings) -> None:
    """Le trajet d'une boucle d'acquisition se lit sur tes boucles mesurées de cet appui à cette cible : fin du minage
    → premier amarrage, escale de vente, retour (estimé comme l'aller), la recherche des prix exclue ; une station sans
    réarmement ajoute le détour aux drones mesuré, une station qui l'a les rachète sans détour."""
    conn, measures = _measured(settings)
    conn.close()
    calibrated = loops.LoopMeasures(mining=measures)
    origin = loops.Place(SUPPORT, "Appui", (0.0, 0.0, 0.0), "Fortified")
    target = loops.Place(TARGET, "Cible", (17.0, 0.0, 0.0), "Unoccupied")
    legs = measures.legs(SUPPORT, TARGET)
    assert legs is not None and (legs.transit, legs.sale, legs.back, legs.loops) == (386.0, 166.0, None, 1)
    rearm = loops.mining_trip(origin, target, calibrated, "lakonminer", rearm=True, station="Amber")
    assert rearm is not None and rearm.seconds == 386 + 166 + 386 and rearm.grade == "B"
    assert "mesurée sur 1 boucle(s) de minage" in rearm.text and "retour 6,4 min (estimé comme l'aller)" in rearm.text
    assert "recherche des prix exclue (7,7 min, 3 marchés consultés)" in rearm.text
    assert "drones rachetés à Amber (réarmement), sans détour" in rearm.text
    plain = loops.mining_trip(origin, target, calibrated, "lakonminer", rearm=False, station="Linden")
    assert plain is not None and plain.seconds == rearm.seconds + 553
    assert "Linden sans réarmement : détour aux drones 9,2 min (médiane de tes 1 détour(s) mesuré(s))" in plain.text
    unknown = loops.mining_trip(origin, target, calibrated, "lakonminer")
    assert unknown is not None and unknown.seconds == rearm.seconds and "drones" not in unknown.text
    # la soute de la boucle : à 1,52 drone par tonne mesuré à l'appui, avec tes 15 synthèses
    source = engine.AcquisitionSource(
        place=origin, distance_ly=17.0, faction=None, ring_details=[], system_classes=[], sites=[], prospecting={},
        hotspots={}, hotspots_by_ring={}, notes=[], summary=trials.TrialSummary(), measured_rings=frozenset(),
        fragments=0.0,
    )  # fmt: skip
    factor = engine.acquisition_loop(
        191.7, 214, source, target, calibrated, "lakonminer", rules=RULES, sale={"rearm": True, "station": "Amber"}
    )
    tons = round((214 + 60) / (214 / 141), 1)
    fill = tons / 191.7 * 3600.0
    assert factor is not None and factor.value == round(fill / (fill + rearm.seconds), 3)
    assert "soute de 214 t partie pleine de drones, à 1,52 drone par tonne raffinée (mesuré à Appui" in factor.detail
    assert "180 t avec 15 synthèse(s) (ta médiane sur 1 boucle(s) ici)" in factor.detail


def _world(conn: sqlite3.Connection) -> None:
    """Ce que le journal synthétique ne dit pas : l'anneau de l'appui, et deux stations de la cible qui achètent les
    diamants basse température, la mieux payée sans réarmement (positions et états viennent du journal)."""
    _ring(conn, SUPPORT, "Appui", 3, "Appui 3", [("Appui 3 A Ring", "eRingClass_Icy")])
    seen = "2026-10-03T10:07:00Z"
    for market, name, services in ((AMBER, "Amber", ["dock", "rearm"]), (LINDEN, "Linden", ["dock"])):
        repo.upsert_station(
            conn,
            StationSighting(market, TARGET, "Cible", name, "Outpost", None, 1_600.0, None, services, False, False,
                            seen, "journal", max_pad="L"),
        )  # fmt: skip
    for market, price in ((AMBER, 160_000), (LINDEN, 166_338)):
        repo.record_market_observations(
            conn, market, seen, None, "journal", [MarketItem("lowtemperaturediamond", price, 0, 3, 0)], None
        )


def test_the_loop_prefers_a_sale_station_that_sells_drones(settings: Settings, monkeypatch) -> None:
    """Amber rachète les diamants basse température un peu moins cher que Linden, mais vend des drones : la boucle y vend
    et y rachète ses drones, sans le détour que Linden coûterait. La fiche dit la même vente, aux mêmes mérites par
    tonne que l'évaluation."""
    monkeypatch.setattr(engine, "_basket", lambda *_args, **_kwargs: None)
    conn, _measures = _measured(settings)
    try:
        _world(conn)
        c = engine.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=parse_timestamp(NOW_LOOP))
        assert c.pp_activity == "acquisition" and c.evidence["acquisition_source"]["name"] == "Appui"
        assert (c.best_commodity, c.best_station) == ("lowtemperaturediamond", "Amber")
        receipt = c.evidence["mining_basket_receipt"]
        assert receipt["branch"] == "single_price" and receipt["state"] == "not_historical"
        assert receipt["selected"]["station"] == "Amber"
        assert c.best_activity == "sell_mined_resources" and c.merits_per_hour_est > 0
        note = next(n for n in c.merit_score["notes"] if n.startswith("boucle d'acquisition"))
        assert "drones rachetés à Amber (réarmement), sans détour" in note
        assert "mesurée sur 1 boucle(s) de minage" in note and "partie pleine de drones" in note
    finally:
        conn.close()


def test_the_mining_sessions_screen_shows_the_measured_loops(settings: Settings) -> None:
    """L'onglet Sessions de minage du Bilan dit tes boucles : drones, temps compté et exclu, mérites et points, la
    reconnexion, et la boucle refaite partie soute pleine de drones ; `emerit trials` aussi."""
    from emerit.app import sessions_view, views

    conn, _measures = _measured(settings)
    try:
        view = views.trials_view(conn, rules=RULES)
        for address, since in ((123456789, None), (None, "2026-10-15T21:07:00Z")):
            empty = views.trials_view(conn, address, rules=RULES, since=since)
            assert empty["loops"] == [] and empty["loops_summary"]["loops"] == 0
            assert empty["loops_summary"]["reconnects"] == 0
            assert all(title != "Boucles" for title, *_ in sessions_view.tiles(empty))
        matching = views.trials_view(conn, TARGET, rules=RULES, limit=1, commodity="platinum")
        assert matching["loops_summary"] == view["loops_summary"] and matching["loops"] == view["loops"]
    finally:
        conn.close()
    assert view["loops_summary"]["loops"] == 1 and view["loops_summary"]["reconnects"] == 1
    (row,) = view["loops"]
    assert row["sale_station"] == "Amber" and row["projection"]["tons"] == pytest.approx(180.5, abs=0.1)
    tiles = {title: (value, lines) for title, value, lines in sessions_view.tiles(view)}
    assert (
        tiles["Boucles"][0] == "1 détaillée(s)" and tiles["Boucles"][1][0] == "drones et temps, de l'anneau à la vente"
    )
    tables = sessions_view.tables(view, RULES)
    (loop_row,) = tables["loops"]["rows"]
    assert loop_row["cells"][1][0].startswith("Appui → ") and "Amber" in loop_row["cells"][1][0]
    # la recette des drones vient du fichier de règles, dans les termes du jeu
    assert "(4 drones par synthèse pour Fer 10, Nickel 10)" in tables["loops"]["note"]
    assert "Boucles de minage, les plus récentes d'abord" in view["text"]
    assert "soute pleine de drones : 214 drones au départ" in view["text"]


def test_score_reads_the_mining_loops_with_the_power_loops(settings: Settings) -> None:
    """Le calibrage mesure les boucles de minage avec les boucles de puissance (`loops.measure`)."""
    conn, _measures = _measured(settings)
    try:
        calibration = score.calibrate(conn, RULES, power=POWER)
    finally:
        conn.close()
    assert len(calibration.loops.mining.loops) == 1
    assert calibration.loops.mining.drones_per_ton(SUPPORT, "Appui")[0] == pytest.approx(214 / 141, abs=1e-3)
    assert calibration.loops.mining.syntheses(SUPPORT) == (15, 1)


def test_a_reload_after_a_long_pause_is_not_a_reconnection(settings: Settings) -> None:
    """Un chargement du jeu au-delà de la pause de minage (`mining_idle_minutes`) n'est pas une reconnexion : la partie
    a été quittée, et la session qui suit ne reprend pas le site de la précédente."""
    ring = {"Body": "Appui 3 A Ring", "BodyType": "PlanetaryRing", "StarSystem": "Appui", "SystemAddress": SUPPORT}
    here = {"StarSystem": "Appui", "SystemAddress": SUPPORT, "StarPos": [0.0, 0.0, 0.0], "Docked": False}
    load = {"Commander": "Test", "FID": "F1", "Ship": "LakonMiner", "ShipID": 23, "Credits": 1, "Loan": 0}
    events = [
        _ev("07:07:00", "LoadGame", **load),
        _ev("07:07:05", "Location", **here),
        _ev("07:08:00", "SupercruiseExit", **ring),
        *[_ev(f"07:{minute + 7:02d}:00", "MiningRefined", Type="$tritium_name;") for minute in range(2, 12)],
        _ev("09:37:00", "LoadGame", **load),
        _ev("09:37:05", "Location", **here),
        *[_ev(f"09:{minute + 7:02d}:00", "MiningRefined", Type="$tritium_name;") for minute in range(32, 42)],
    ]
    write_journal(settings.journal_dir, "Journal.2026-10-03T100000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, RULES)
        rows = conn.execute("SELECT body_name, end_reason FROM mining_sessions ORDER BY started_at").fetchall()
    finally:
        conn.close()
    assert [tuple(row) for row in rows] == [("Appui 3 A Ring", "saut"), (None, "en cours")]


def test_a_refinery_leftover_joins_the_loop_it_comes_from() -> None:
    sessions = [
        {"started_at": "2026-08-10T08:30:00Z", "ended_at": "2026-08-10T08:40:00Z", "duration_s": 600, "prospected": 5},
        {"started_at": "2026-08-10T08:42:00Z", "ended_at": "2026-08-10T08:42:01Z", "duration_s": 1, "prospected": 0},
        {"started_at": "2026-08-10T09:50:00Z", "ended_at": "2026-08-10T10:00:00Z", "duration_s": 600, "prospected": 4},
    ]
    sales = [
        {"sold_at": "2026-08-10T08:42:00Z", "tons": 150},
        {"sold_at": "2026-08-10T08:42:03Z", "tons": 4},
        {"sold_at": "2026-08-10T10:04:00Z", "tons": 150},
    ]
    groups = mining_loops._groups(sessions, sales)  # type: ignore[arg-type]
    assert [(len(g.sessions), [s["tons"] for s in g.sales]) for g in groups] == [(2, [150, 4]), (1, [150])]


def test_the_drone_count_follows_carrier_transfers_and_never_goes_below_zero() -> None:
    """A transfer empties the hold before the next drone launch."""
    base = {"inventory": None, "hold_drones": None, "count": None, "name": None, "type": None, "drones_moved": None,
            "ship_id": None}  # fmt: skip

    def event(stamp: str, name: str, **fields: Any) -> mining_loops._Event:
        return mining_loops._Event(parse_timestamp(f"2026-08-12T{stamp}Z"), name, {**base, **fields})  # type: ignore[arg-type]

    hold = mining_loops._Hold(
        [
            event("14:57:00", "Cargo", inventory="array", hold_drones=0),
            event("15:02:00", "BuyDrones", count=90),
            event("15:09:00", "CargoTransfer", drones_moved=-90),
            event("15:17:00", "LaunchDrone", type="Prospector"),
            event("15:18:00", "Cargo", inventory="array", hold_drones=3),
        ],
        RULES.drones,
    )
    assert hold.at(parse_timestamp("2026-08-12T15:12:00Z")) == 0
    assert hold.at(parse_timestamp("2026-08-12T15:17:30Z")) == 0  # -1 relevé à 0 : un drone de plus que le compte
    assert [
        gap for _at, gap in hold.gaps(parse_timestamp("2026-08-12T14:58:00Z"), parse_timestamp("2026-08-12T15:19:00Z"))
    ] == [1, 3]


LASER = "hpt_miningtoolv2_fixed_large"
ABRASION = "hpt_abrblstr_fixed_small"


@pytest.mark.parametrize(
    "mounts,laser",
    [
        ((LASER,), True),
        ((LASER, "hpt_mininglaser_fixed_medium"), True),
        ((ABRASION,), False),
        ((LASER, ABRASION), False),
    ],
)
def test_laser_predictions_only_borrow_laser_extraction(settings, mounts, laser):
    events = loop_events()
    loadout = next(event for event in events if event["event"] == "Loadout")
    loadout["Modules"] = [{"Slot": f"Hardpoint{i}", "Item": item} for i, item in enumerate(mounts)]
    write_journal(settings.journal_dir, "Journal.2026-10-03T110000.01.log", events)
    assert run_backfill(settings) == 0
    with closing(db.connect(settings.db_path)) as conn:
        trials.rebuild(conn, settings, RULES)
        _world(conn)
        calibration = score.calibrate(conn, RULES)
        history = calibration.loops.mining.extraction_history
        historical = trials.summarize(conn, SUPPORT)
        assert historical.tons == 141 and historical.tons_per_hour == 191.7
        focused, _, has_basket = engine._local_summary(
            conn, SUPPORT, {"method": "laser", "commodity": "tritium"}, historical, RULES, {}, history=history
        )
        assert has_basket is laser
        assert focused.tons == (141 if laser else 0)
        assert focused.refined == ({"tritium": 89, "lowtemperaturediamond": 52} if laser else {})
        assert bool(calibration.basket_reference("laser")[1]) is laser
        assert bool(calibration.loop_reference("laser")[1]) is laser
        assert bool(calibration.basket_samples) and bool(calibration.loop_samples)
        method_resources = calibration.loops.mining.laser_resources
        assert bool(method_resources.drones_per_ton(SUPPORT, "Appui", "tritium")) is laser
        assert bool(method_resources.syntheses(SUPPORT, "tritium")) is laser
        assert calibration.loops.mining.legs(SUPPORT, TARGET).loops == 1
        direct = score.score_candidate(110_000, "laser", historical, calibration, RULES, commodity="tritium")
        assert (direct.tons_per_hour.source == "site") is laser
        candidate = engine.evaluate_one(
            conn, TARGET, "Cible", settings, RULES, now=parse_timestamp(NOW_LOOP), methods=frozenset({"laser"})
        )
        assert candidate.best_method == "laser"
        assert candidate.best_commodity == "lowtemperaturediamond"
        assert (candidate.merit_score["tons_per_hour"]["source"] == "appui") is laser


def test_a_mixed_origin_sale_clears_stock_before_the_next_laser_run(settings):
    events = loop_events()
    loadout = next(event for event in events if event["event"] == "Loadout")
    laser_loadout = {**loadout, "timestamp": "2026-10-03T09:39:01Z"}
    loadout["Modules"] = [{"Slot": "SmallHardpoint1", "Item": ABRASION}]
    events = sorted([*events, laser_loadout, *afternoon_events()], key=lambda event: event["timestamp"])
    write_journal(settings.journal_dir, "Journal.2026-10-03T110000.01.log", events)
    assert run_backfill(settings) == 0
    with closing(db.connect(settings.db_path)) as conn:
        trials.rebuild(conn, settings, RULES)
        cal = score.calibrate(conn, RULES)
        laser = cal.loops.mining.extraction_history.laser
        sales = conn.execute(
            "SELECT sale_id, session_id, commodity, tons FROM sales WHERE mined=1 ORDER BY sold_at"
        ).fetchall()
        mixed = next(row for row in sales if row["commodity"] == "tritium" and row["tons"] == 89)
        assert mixed["session_id"] in laser.session_ids
        assert mixed["sale_id"] not in laser.sale_ids
        later_laser_sale = next(row for row in sales if row["commodity"] == "tritium" and row["tons"] == 20)
        assert later_laser_sale["sale_id"] in laser.sale_ids
        assert trials.summarize(conn, TARGET).sales > 2


def test_laser_stock_and_time_follow_separate_evidence(settings):
    events = loop_events()
    loadout = next(event for event in events if event["event"] == "Loadout")
    events.append(
        {**loadout, "timestamp": "2026-10-03T09:39:01Z", "Modules": [{"Slot": "SmallHardpoint1", "Item": ABRASION}]}
    )
    write_journal(
        settings.journal_dir, "Journal.2026-10-03T110000.01.log", sorted(events, key=lambda e: e["timestamp"])
    )
    assert run_backfill(settings) == 0
    with closing(db.connect(settings.db_path)) as conn:
        trials.rebuild(conn, settings, RULES)
        calibration = score.calibrate(conn, RULES)
        laser = calibration.loops.mining.extraction_history.laser
        diamond = conn.execute("SELECT sale_id FROM sales WHERE commodity='lowtemperaturediamond'").fetchone()[0]
        assert diamond in laser.sale_ids and diamond not in laser.timed_sale_ids
        assert calibration.loop_reference("laser") == (None, 0)
        assert calibration.loop_samples > 0
        filtered = trials.summarize(conn, None, method_history=laser)
        assert filtered.paired_sales == 1 and filtered.loops == 0
        assert filtered.refined == {"tritium": 70, "lowtemperaturediamond": 52}
        assert calibration.loops.mining.legs(SUPPORT, TARGET).loops == 1


@pytest.mark.parametrize(
    "empty_ship", ["original", "zero_id", "other", "unconfirmed", "unspecified", "srv", "inconsistent"]
)
def test_empty_ship_hold_qualifies_only_its_own_later_sales(settings, empty_ship):
    events = loop_events()
    loadout = next(event for event in events if event["event"] == "Loadout")
    loadout["Modules"] = [{"Slot": "SmallHardpoint1", "Item": ABRASION}]
    discard = next(e for e in events if e["event"] == "MarketSell" and e["Type"] == "tritium")
    discard.update(event="EjectCargo", Abandoned=True)
    later = afternoon_events()
    inventory = next(e for e in later if e["event"] == "Cargo" and e["Count"] == 0)
    if empty_ship == "other":
        other = {**loadout, "ShipID": 31, "timestamp": inventory["timestamp"]}
        restore = {**next(e for e in later if e["event"] == "Loadout"), "timestamp": "2026-10-03T11:45:55Z"}
        later.insert(later.index(inventory), other)
        later.append(restore)
    elif empty_ship == "unconfirmed":
        inventory.pop("Count")
    elif empty_ship == "zero_id":
        for event in [*events, *later]:
            if "ShipID" in event:
                event["ShipID"] = 0
    elif empty_ship == "unspecified":
        inventory.pop("Vessel")
    elif empty_ship == "srv":
        inventory["Vessel"] = "SRV"
    elif empty_ship == "inconsistent":
        inventory["Inventory"] = [{"Name": "tritium", "Count": 89}]
    events = sorted([*events, *later], key=lambda e: e["timestamp"])
    write_journal(settings.journal_dir, "Journal.2026-10-03T110000.01.log", events)
    assert run_backfill(settings) == 0
    with closing(db.connect(settings.db_path)) as conn:
        trials.rebuild(conn, settings, RULES)
        laser = score.calibrate(conn, RULES).loops.mining.extraction_history.laser
        sold = conn.execute("SELECT sale_id FROM sales WHERE commodity='tritium' AND tons=20").fetchone()[0]
        assert (sold in laser.sale_ids) is (empty_ship in {"original", "zero_id"})
