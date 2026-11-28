# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Exercise supply quotas, rank changes, Powerplay deliveries, loss-making sales and combined return trips."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from emerit import candidates as engine
from emerit import i18n, loops, terms, trials
from emerit.collector import run_backfill
from emerit.config import Settings
from emerit.powerplay import cycle_id
from emerit.records import MarketItem, PPObservation, StationSighting
from emerit.rules import LoopRules, load_rules
from emerit.score import Calibration, calibrate
from emerit.sheet import plain
from emerit.storage import db, repo
from tests.conftest import write_journal

RULES = load_rules()
NOW = datetime(2026, 10, 25, 14, 30, tzinfo=UTC)
ALD = "A. Lavigny-Duval"
ARISSA = "Arissa Lavigny-Duval"
HOME, RELAY, TARGET, ELSEWHERE = 1001, 1002, 1003, 1004
DEPOT, TERMINAL, EXCHANGE, ELSEWHERE_PORT = 3001, 3002, 3003, 3004
PADS = {"Small": 4, "Medium": 6, "Large": 4}
EVERYTHING = frozenset(engine.SCOREABLE_ACTIVITIES)


def _ev(stamp: str, event: str, **fields: Any) -> dict[str, Any]:
    return {"timestamp": f"2026-10-25T{stamp}Z", "event": event, **fields}


def _jump(stamp: str, name: str, address: int, x: float, dist: float) -> dict[str, Any]:
    fields: dict[str, Any] = {"StarSystem": name, "SystemAddress": address, "StarPos": [x, 0.0, 0.0], "JumpDist": dist}
    if address == HOME:
        fields.update(ControllingPower=ALD, Powers=[ALD], PowerplayState="Stronghold")
    elif address == TARGET:
        fields.update(ControllingPower="Li Yong-Rui", Powers=["Li Yong-Rui", ALD], PowerplayState="Exploited")
    return _ev(stamp, "FSDJump", **fields)


def _dock(stamp: str, station: str, market_id: int, system: str, address: int) -> dict[str, Any]:
    return _ev(
        stamp,
        "Docked",
        StationName=station,
        StationType="Coriolis",
        MarketID=market_id,
        StarSystem=system,
        SystemAddress=address,
        LandingPads=PADS,
        StationServices=["dock", "commodities", "powerplay"],
    )


def _collect(stamp: str, count: int) -> dict[str, Any]:
    return _ev(
        stamp,
        "PowerplayCollect",
        Power=ALD,
        Type="lavignystrategicreports",
        Type_Localised="Rapports stratégiques",
        Count=count,
    )


def _deliver(stamp: str, count: int) -> dict[str, Any]:
    return _ev(
        stamp,
        "PowerplayDeliver",
        Power=ALD,
        Type="lavignystrategicreports",
        Type_Localised="Rapports stratégiques",
        Count=count,
    )


def _merits(stamp: str, gained: int, total: int) -> dict[str, Any]:
    return _ev(stamp, "PowerplayMerits", Power=ALD, MeritsGained=gained, TotalMerits=total)


BIOWASTE = ("biowaste", "Biodéchets")
FUEL = ("hydrogenfuel", "Carburant à base d'hydrogène")


def _buy(stamp: str, count: int, price: int, good: tuple[str, str] = BIOWASTE) -> dict[str, Any]:
    return _ev(
        stamp,
        "MarketBuy",
        MarketID=DEPOT,
        Type=good[0],
        Type_Localised=good[1],
        Count=count,
        BuyPrice=price,
        TotalCost=count * price,
    )


def _sell(
    stamp: str, market_id: int, count: int, price: int, paid: int, good: tuple[str, str] = BIOWASTE
) -> dict[str, Any]:
    return _ev(
        stamp,
        "MarketSell",
        MarketID=market_id,
        Type=good[0],
        Type_Localised=good[1],
        Count=count,
        SellPrice=price,
        TotalSale=count * price,
        AvgPricePaid=paid,
    )


def _eve(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Date the previous session one day before the main measurement."""
    return [{**event, "timestamp": event["timestamp"].replace("2026-10-25", "2026-10-24")} for event in events]


def _start(stamp: str, merits: int) -> list[dict[str, Any]]:
    """Begin a synthetic trading session at the rank used by the tested allowance tier."""
    return [
        _ev(stamp, "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="r1"),
        _ev(stamp, "LoadGame", Commander="Secret", FID="F1", Ship="Type9", Credits=1, Loan=0),
        _ev(stamp, "Powerplay", Power=ALD, Rank=193, Merits=merits, TimePledged=1_000_000),
        _ev(stamp, "Loadout", Ship="type9", CargoCapacity=400, Modules=[]),
    ]


def eve_first() -> list[dict[str, Any]]:
    """Deliver a full hold before the session ends at the receiving port."""
    return _eve(
        [
            *_start("16:55:00", 50_000),
            _ev(
                "16:55:10",
                "Location",
                Docked=False,
                StarSystem="Example Home",
                SystemAddress=HOME,
                StarPos=[0.0, 0.0, 0.0],
                ControllingPower=ALD,
                Powers=[ALD],
                PowerplayState="Stronghold",
            ),
            _dock("17:00:00", "Depot Station", DEPOT, "Example Home", HOME),
            _collect("17:00:15", 230),
            _collect("17:00:30", 170),
            _ev("17:01:10", "Undocked", StationName="Depot Station", MarketID=DEPOT),
            _jump("17:02:00", "Example Relay", RELAY, 10.0, 10.0),
            _jump("17:02:46", "Example Reach", TARGET, 22.0, 12.0),
            _dock("17:06:00", "Cargo Terminal", TERMINAL, "Example Reach", TARGET),
            _deliver("17:07:00", 400),
            _merits("17:07:00", 2560, 52_560),
            _ev("17:08:00", "Shutdown"),
        ]
    )


def eve_second() -> list[dict[str, Any]]:
    """Collect the remaining allowance and sell a separate fuel load at a loss before shutdown."""
    return _eve(
        [
            *_start("17:10:00", 52_560),
            _ev(
                "17:10:20",
                "Location",
                Docked=True,
                StationName="Cargo Terminal",
                StationType="Coriolis",
                MarketID=TERMINAL,
                StarSystem="Example Reach",
                SystemAddress=TARGET,
                StarPos=[22.0, 0.0, 0.0],
                ControllingPower="Li Yong-Rui",
                Powers=["Li Yong-Rui", ALD],
                PowerplayState="Exploited",
            ),
            _ev("17:11:05", "Undocked", StationName="Cargo Terminal", MarketID=TERMINAL),
            _jump("17:12:00", "Example Relay", RELAY, 10.0, 12.0),
            _jump("17:12:46", "Example Home", HOME, 0.0, 10.0),
            _dock("17:16:00", "Depot Station", DEPOT, "Example Home", HOME),
            _collect("17:17:05", 100),
            _buy("17:17:25", 264, 90, FUEL),
            _ev("17:18:10", "Undocked", StationName="Depot Station", MarketID=DEPOT),
            _jump("17:20:00", "Example Relay", RELAY, 10.0, 10.0),
            _jump("17:20:46", "Example Reach", TARGET, 22.0, 12.0),
            _dock("17:25:00", "Cargo Terminal", TERMINAL, "Example Reach", TARGET),
            _deliver("17:26:00", 100),
            _merits("17:26:00", 640, 53_200),
            _sell("17:26:15", TERMINAL, 264, 80, 90, FUEL),
            _merits("17:26:19", 454, 53_654),
            _ev("17:34:00", "Shutdown"),
        ]
    )


def measured_loop() -> list[dict[str, Any]]:
    """Build two round trips and a final one-way flight with a mid-session rank change."""
    return [
        _ev("12:01:00", "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="r1"),
        _ev("12:01:10", "LoadGame", Commander="Secret", FID="F1", Ship="Type9", Credits=1, Loan=0),
        _ev("12:01:11", "Powerplay", Power=ALD, Rank=193, Merits=53_654, TimePledged=1_000_000),
        _ev("12:01:12", "Loadout", Ship="type9", CargoCapacity=400, Modules=[]),
        _ev(
            "12:01:20",
            "Location",
            Docked=False,
            StarSystem="Example Home",
            SystemAddress=HOME,
            StarPos=[0.0, 0.0, 0.0],
            ControllingPower=ALD,
            Powers=[ALD],
            PowerplayState="Stronghold",
        ),
        # première boucle : 400 rapports, la soute pleine, au rang 193
        _dock("12:10:00", "Depot Station", DEPOT, "Example Home", HOME),
        _collect("12:10:20", 230),
        _collect("12:10:40", 170),
        _ev("12:11:05", "Undocked", StationName="Depot Station", MarketID=DEPOT),
        _jump("12:13:00", "Example Relay", RELAY, 10.0, 10.0),
        _jump("12:13:46", "Example Reach", TARGET, 22.0, 12.0),
        _dock("12:16:00", "Cargo Terminal", TERMINAL, "Example Reach", TARGET),
        _deliver("12:17:00", 400),
        _merits("12:17:00", 2560, 56_214),
        _ev("12:17:03", "PowerplayRank", Power=ALD, Rank=194),
        _ev("12:18:10", "Undocked", StationName="Cargo Terminal", MarketID=TERMINAL),
        # au retour, à vide, le saut porte plus loin : il ne dit rien d'une soute pleine
        _jump("12:20:00", "Example Relay", RELAY, 10.0, 14.0),
        _jump("12:20:46", "Example Home", HOME, 0.0, 10.0),
        # deuxième boucle : la montée de rang a rendu un lot, 230 rapports et 170 t de biodéchets
        _dock("12:23:00", "Depot Station", DEPOT, "Example Home", HOME),
        _collect("12:24:00", 230),
        _buy("12:24:30", 170, 58),
        _ev("12:25:05", "Undocked", StationName="Depot Station", MarketID=DEPOT),
        _jump("12:27:00", "Example Relay", RELAY, 10.0, 10.0),
        _jump("12:27:46", "Example Reach", TARGET, 22.0, 12.0),
        _dock("12:30:00", "Trade Exchange", EXCHANGE, "Example Reach", TARGET),
        _deliver("12:30:35", 230),
        _merits("12:30:36", 1472, 57_686),
        _sell("12:31:05", EXCHANGE, 170, 38, 58),
        _merits("12:31:07", 321, 58_007),
        _ev("12:32:10", "Undocked", StationName="Trade Exchange", MarketID=EXCHANGE),
        _jump("12:34:00", "Example Relay", RELAY, 10.0, 12.0),
        _jump("12:34:46", "Example Home", HOME, 0.0, 10.0),
        # troisième trajet : la soute entière de biodéchets, sans retour relevé
        _dock("12:37:00", "Depot Station", DEPOT, "Example Home", HOME),
        _buy("12:37:20", 400, 60),
        _ev("12:38:05", "Undocked", StationName="Depot Station", MarketID=DEPOT),
        _jump("12:40:00", "Example Relay", RELAY, 10.0, 10.0),
        _jump("12:40:46", "Example Reach", TARGET, 22.0, 12.0),
        _dock("12:43:00", "Cargo Terminal", TERMINAL, "Example Reach", TARGET),
        _sell("12:43:15", TERMINAL, 400, 44, 60),
        _merits("12:43:18", 746, 58_753),
        _ev("12:46:00", "Shutdown"),
    ]


def _market(conn: sqlite3.Connection, market_id: int, items: list[MarketItem]) -> None:
    repo.record_market_observations(conn, market_id, "2026-10-25T12:15:00Z", None, "journal", items, None)


def _prepare(settings: Settings) -> sqlite3.Connection:
    write_journal(settings.journal_dir, "Journal.2026-10-24T165500.01.log", eve_first())
    write_journal(settings.journal_dir, "Journal.2026-10-24T171000.01.log", eve_second())
    write_journal(settings.journal_dir, "Journal.2026-10-25T120100.01.log", measured_loop())
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    conn.execute("BEGIN IMMEDIATE")
    # les marchés relevés : Depot Station vend les biodéchets, les deux stations de Example Reach les cotent sous 500 cr/t
    _market(conn, DEPOT, [MarketItem("biowaste", 30, 60, 0, 5000), MarketItem("tea", 1500, 1600, 0, 900)])
    _market(conn, TERMINAL, [MarketItem("biowaste", 44, 0, 100, 0), MarketItem("tea", 1700, 0, 300, 0)])
    _market(conn, EXCHANGE, [MarketItem("biowaste", 38, 0, 50, 0)])
    # The synthetic squadron membership predates every measured delivery.
    repo.set_squadron_state(conn, SQUADRON_STATE)
    # Apply a dated standard penalty observation before deriving the synthetic sales.
    repo.set_system_penalties(
        conn, TARGET, "Example Reach", "standard", "standard", cycle_id(NOW), "2026-10-25T12:15:00Z"
    )
    conn.execute("COMMIT")
    # la dérivation après l'escadron et le relevé : les mérites attendus d'une revente les portent
    trials.rebuild(conn, settings, RULES)
    return conn


def _scores(candidate: engine.Candidate) -> dict[str, dict[str, Any]]:
    return {str(s["key"]): s for s in candidate.activity_scores}


# Reference values derived independently from the invoices, the four dockings and the public payout rules.
LOOP_SECONDS = (780 + 840) / 2
HOLD = 400 * 3600 / LOOP_SECONDS
QUOTA_RATE = 500 * 60 / 30
UNIT = 6.4
UNIT_BASE = round((2328 + 582 + 2328 + 1339) / 1130, 4)
ASSUMED = 0.5
SQUADRON_STATE = {
    "name": "VALE SURVEY",
    "faction": "Survey Union",
    "principal": "powerplay_merits",
    "faction_advantage": "mining",
    "joined_at": "2026-09-21T15:25:00Z",
    "changed_at": "2026-09-21T16:45:00Z",
}
SQUADRON = 1.10  # l'avantage principal de l'escadron : mérites +10 %
# Integer settlement applies separately to each invoice before the faction advantage.
NEUTRAL = 413 + 292 + 679
WEIGHT = 264 * (1 - 80 / 500) + 170 * (1 - 38 / 500) + 400 * (1 - 44 / 500)
AT_ZERO = round(NEUTRAL / WEIGHT, 4)
PER_TON = AT_ZERO * (1 - 38 / 500) * SQUADRON
AT_ZERO_BARE = round(NEUTRAL / 1.5 / WEIGHT, 4)
COMBINED_RATE = 7871.3


def test_the_rules_file_holds_every_value_of_the_loops() -> None:
    """Rien n'est écrit en dur : la base d'une unité, le quota par paliers, les départs, la loi du marché inondé."""
    rules = RULES.loops
    assert rules.unit_merits == 6 and "novembre 2024" in rules.unit_source
    assert rules.quota_window_minutes == 30 and rules.quota_tiers == ((1, 15), (100, 250), (193, 500))
    assert [rules.quota(rank) for rank in (1, 50, 100, 150, 193, 194, 199)] == [15, 135, 250, 370, 500, 500, 515]
    assert rules.quota(None) is None and "2024-2025" in rules.quota_source
    assert rules.origins == {
        "undermining": ("Stronghold",),
        "reinforcement": ("Stronghold",),
        "acquisition": ("Fortified", "Stronghold"),
    }
    assert (
        rules.from_headquarters and rules.flood_law_power == "Li Yong-Rui" and rules.flood_law_effect == "undermining"
    )
    # le nom de la boucle combinée est un terme du jeu (nom d'Emerit dans les deux langues), plus un champ des règles
    assert not hasattr(rules, "combined_label") and terms.status("activity", loops.COMBINED, "fr") == "emerit"
    assert RULES.activities["flood_markets"].acquisition_conflict_only
    assert not RULES.activities["transport_power_commodities"].acquisition_conflict_only
    # les valeurs par défaut de la dataclass sont celles du fichier, qui y ajoute ses sources
    assert LoopRules() == replace(rules, unit_source="", quota_source="")


def test_a_delivery_that_carries_an_assignment_bonus_is_set_aside() -> None:
    """Deux livraisons au même taux s'accordent à un mérite près ; une troisième, qui porte 1 400 mérites d'une
    assignation rendue au même instant, n'entre pas dans la valeur de l'unité. À égalité, le taux le plus bas."""
    samples = [(400, 2560), (230, 1472), (100, 640 + 1400)]
    assert loops.agreeing(samples, RULES.loops.rounding_merits) == [0, 1]
    assert loops.agreeing([(100, 640 + 1400), (100, 640)], 1.0) == [1]
    assert loops.agreeing([], 1.0) == []


def test_the_measured_loop_is_read_from_the_journals(settings: Settings) -> None:
    """Derive round trips, repeatable quotas and neutral payouts from three separate sessions."""
    conn = _prepare(settings)
    cal = calibrate(conn, RULES, power=ARISSA)
    measures = cal.loops
    assert [(lp.origin, lp.target, lp.seconds, lp.jumps, lp.kinds) for lp in measures.loops] == [
        (HOME, TARGET, 780.0, 4, ("transport",)),
        (HOME, TARGET, 840.0, 4, ("flood", "transport")),
    ]
    # le saut en charge du Type-9 : le plus long de l'aller (12 AL), pas les 14 AL du retour à vide (D195)
    assert measures.jump_seconds == (46.0, 4) and measures.jump_ranges == {"type9": 12.0}
    assert measures.jump_range_for("type9") == (12.0, "type9")
    assert measures.jump_range_for("lakonminer") == (12.0, "type9")  # sans mesure pour lui : un autre, et c'est dit
    assert measures.stop_seconds == (313.0, 2)  # (780 − 4 × 46) ÷ 2 et (840 − 184) ÷ 2
    assert measures.rank == 194
    # le 24/10, 500 au rang 193 ; le 25/10, 630 dont 230 après la montée de rang : 400, moins bien
    assert [(w.rank, w.units, w.after_rank_up, w.quota) for w in measures.windows] == [
        (193, 500, 0, 500),
        (194, 230, 0, 230),
    ]
    assert measures.deliveries == {(TARGET, "undermining"): loops.DeliveryValue(UNIT, 1130, 4)}
    # mises en commun, au niveau sans pénalité et hors avantage d'escadron (D239)
    pooled = loops.DeliveryValue(UNIT_BASE, 1130, 4, 0, (("Example Reach", 1.0),), 0)
    assert measures.delivery_by_effect == {"undermining": pooled}
    assert cal.action_yield[("power_delivery", "undermining")] == (UNIT_BASE, 1130, 4)
    # la valeur d'un système se lit effet par effet dans les mesures des boucles, pas dans la table des remises
    assert ("power_delivery", TARGET) not in cal.action_yield_by_system
    assert NEUTRAL == 413 + 292 + 679
    assert measures.flood == {(TARGET, "undermining"): loops.FloodValue(AT_ZERO, 3, 834)}
    # The synthetic invoices approximate the public law after removing the squadron advantage.
    assert AT_ZERO == pytest.approx(RULES.verification.flood_merits_at_zero, abs=0.003)
    # regroupée par effet, la loi de la sape est hors vulnérabilité : Li Yong-Rui l'est au marché inondé
    assert measures.flood_by_effect["undermining"] == loops.FloodValue(
        AT_ZERO_BARE, 3, 834, (("Example Reach", 1.0),), 0
    )
    # chaque revente a ses mérites attendus, la loi du fichier au mérite près (D239)
    resales = conn.execute("SELECT merits, expected_merits FROM sales WHERE mined = 0 ORDER BY sold_at").fetchall()
    assert [(row["merits"], row["expected_merits"]) for row in resales] == [(454, 454.0), (321, 321.0), (746, 746.0)]
    conn.close()


def test_system_sheets_share_journeys_but_read_each_sheets_rewards(settings, monkeypatch):
    history = loops.JourneyHistory()
    read_events = repo.loop_events
    reads = []

    def observed(conn):
        reads.append(conn)
        return read_events(conn)

    with (
        closing(_prepare(settings)) as writer,
        closing(db.connect_readonly(settings.db_path)) as first,
        closing(db.connect_readonly(settings.db_path)) as second,
    ):
        expected = loops.measure(writer, RULES)
        monkeypatch.setattr(repo, "loop_events", observed)
        for reader in (first, second):
            reader.execute("SAVEPOINT sheet")
        with history.using(first):
            result = loops.measure(first, RULES)
            assert result == expected
            result.jump_ranges.clear()
            result.ship_names.clear()
            result.deliveries.clear()
            with history.using(second):
                assert loops.measure(second, RULES) == expected
                other_level = loops.measure(second, RULES, lambda *_: loops.SystemLevel(penalty=0.5))
                assert other_level.delivery_by_effect != expected.delivery_by_effect
                assert other_level.flood_by_effect != expected.flood_by_effect
            assert loops.measure(first, RULES) == expected
        assert reads == [first]
        with history.using(first):
            # A different connection has no implicit access to this sheet's cache.
            assert loops.measure(second, RULES) == expected
        assert reads == [first, second]


def test_journeys_follow_the_journal_snapshot_after_edits_and_rollback(settings):
    history = loops.JourneyHistory()
    with closing(_prepare(settings)) as writer, closing(db.connect_readonly(settings.db_path)) as reader:
        reader.execute("SAVEPOINT first_sheet")
        with history.using(reader):
            first = loops.measure(reader, RULES)
            assert first.rank == 194
            with db.write_transaction(writer):
                writer.execute(
                    "UPDATE journal_events SET payload=json_set(payload, '$.Rank', 611) WHERE event='PowerplayRank'"
                )
            assert loops.measure(reader, RULES).rank == 194
            with history.using(writer):
                writer.execute("SAVEPOINT updated")
                assert loops.measure(writer, RULES).rank == 611
                writer.execute("RELEASE updated")
                writer.execute("BEGIN IMMEDIATE")
                writer.execute("DELETE FROM journal_events WHERE event='PowerplayRank'")
                assert loops.measure(writer, RULES).rank == 193
                writer.execute("ROLLBACK")
                writer.execute("SAVEPOINT restored")
                assert loops.measure(writer, RULES).rank == 611
            assert loops.measure(reader, RULES).rank == 194


def test_journey_measurements_follow_each_travel_rule(settings):
    history = loops.JourneyHistory()
    with closing(_prepare(settings)) as conn, history.using(conn):
        conn.execute("SAVEPOINT sheet")
        base = loops.measure(conn, RULES)
        variations = (
            replace(RULES, loops=replace(RULES.loops, loop_max_minutes=1)),
            replace(RULES, loops=replace(RULES.loops, quota_window_minutes=1)),
            replace(RULES, verification=replace(RULES.verification, flood_price_max=20)),
        )
        for rules in variations:
            assert loops.measure(conn, RULES) == base
            with loops.JourneyHistory().using(conn):
                expected = loops.measure(conn, rules)
            changed = loops.measure(conn, rules)
            assert (changed.loops, changed.windows) != (base.loops, base.windows)
            assert changed == expected


def test_unverified_or_oversized_journey_is_read_for_each_sheet(settings, monkeypatch):
    history = loops.JourneyHistory()
    reads = []
    read_events = repo.loop_events

    def observed(conn):
        reads.append(conn)
        return read_events(conn)

    with closing(_prepare(settings)) as conn, history.using(conn):
        monkeypatch.setattr(repo, "loop_events", observed)
        assert loops.measure(conn, RULES) == loops.measure(conn, RULES)
        assert len(reads) == 2  # No SQLite snapshot spans the revision and its rows.
        with db.write_transaction(conn):
            conn.execute(
                "CREATE TEMP VIEW journal_events AS SELECT * FROM main.journal_events WHERE event != 'PowerplayRank'"
            )
            assert loops.measure(conn, RULES).rank == 193
            assert loops.measure(conn, RULES).rank == 193
            assert len(reads) == 4
            conn.execute("DROP VIEW temp.journal_events")
            conn.execute(
                "UPDATE journal_events SET payload=json_set(payload, '$.Ship_Localised', ?) WHERE event='LoadGame'",
                ("x" * 262_145,),
            )
        conn.execute("SAVEPOINT large")
        result = loops.measure(conn, RULES)
        assert len(result.ship_names["type9"]) == 262_145
        assert loops.measure(conn, RULES) == result
        assert len(reads) == 6


def test_a_rank_up_lot_is_not_counted_in_the_quota() -> None:
    """A one-off allowance after promotion never raises the recurring collection quota."""
    day = datetime(2026, 10, 25, tzinfo=UTC)

    def at(clock: str) -> datetime:
        hours, minutes, seconds = (int(part) for part in clock.split(":"))
        return day + timedelta(hours=hours, minutes=minutes, seconds=seconds)

    collects = [(at("12:10:20"), 230, 193), (at("12:10:40"), 170, 193), (at("12:24:00"), 230, 194)]
    windows = loops._windows(collects, [at("12:17:03")], timedelta(minutes=30))
    assert [(w.rank, w.units, w.after_rank_up, w.quota) for w in windows] == [(193, 630, 230, 400), (194, 230, 0, 230)]
    quota = loops.quota_factor(loops.LoopMeasures(windows=windows, rank=194), RULES)
    assert quota is not None and quota.value == 400 and quota.grade == "A"
    assert quota.text == (
        "quota 400 unités en 30 min au rang 193 (tes collectes ; sans les 230 pris après une montée de rang, qui rend"
        " un lot à part, une fois ; tu es au rang 194, même palier)"
    )


def test_the_three_lines_of_the_measured_loop(settings: Settings) -> None:
    """Compare independent transport, flooding and combined rates for a measured journey."""
    conn = _prepare(settings)
    candidate = engine.evaluate_one(conn, TARGET, "Example Reach", settings, RULES, now=NOW, activities=EVERYTHING)
    scores = _scores(candidate)
    transport, flood, combined = scores[loops.TRANSPORT], scores[loops.FLOOD], scores[loops.COMBINED]
    assert transport["merits_per_hour"] == round(min(HOLD, QUOTA_RATE) * UNIT, 1) == 6400.0
    assert flood["merits_per_hour"] == round(HOLD * PER_TON, 1)
    assert round(flood["merits_per_hour"]) == 3363
    expected = QUOTA_RATE * UNIT + (HOLD - QUOTA_RATE) * PER_TON
    assert combined["merits_per_hour"] == round(expected, 1) == COMBINED_RATE
    # The mixed session includes a one-off rank award. Removing it bounds the repeatable rate.
    assert combined["merits_per_hour"] < 9_271 and (5099 - 1472) * 60 / 33 < combined["merits_per_hour"]
    assert transport["confidence"] == flood["confidence"] == combined["confidence"] == "A"
    assert combined["label"] == terms.term("activity", loops.COMBINED)
    assert combined["parts"] == [loops.TRANSPORT, loops.FLOOD]
    # d'où vient le chiffre, facteur par facteur
    assert "6,40 mérites l'unité livrée ici (4 livraison(s), 1 130 unités)" in transport["detail"]
    assert (
        "quota 500 unités en 30 min au rang 193 (tes collectes ; tu es au rang 194, même palier), soit 1 000 à l'heure"
        " hors lots des montées de rang" in transport["detail"]
    )
    assert "boucle Example Home ⇄ Example Reach : 14 min, médiane de tes 2 boucle(s) mesurée(s)" in transport["detail"]
    assert "le quota borne à 1 000" in transport["detail"]
    assert flood["detail"].startswith(
        "Biodéchets à 38 cr/t (Trade Exchange), acheté 60 cr/t à Example Home (Depot Station)"
    )
    assert (
        "loi 1,861 × (1 − prix ÷ 500) recalée sur tes 3 revente(s) ici (834 t), avantage d'escadron +10%"
        in flood["detail"]
    )
    assert "achat 24 000 cr par boucle, hors score" in flood["detail"]
    biowaste = terms.term("commodity", "biowaste")
    assert f"1 000 unités à l'heure (quota de 500 par 30 min) à 6,40, le reste en {biowaste}" in combined["detail"]
    # la boucle combinée l'emporte quand les deux sont cochées, jamais avec une seule
    assert candidate.best_activity == loops.COMBINED and candidate.merits_per_hour_est == combined["merits_per_hour"]
    transport_only = engine.choose_activity(candidate.activity_scores, frozenset({loops.TRANSPORT}))
    assert transport_only is not None and transport_only["key"] == loops.TRANSPORT
    assert engine.is_chosen(combined, [loops.TRANSPORT, loops.FLOOD]) and not engine.is_chosen(combined, [loops.FLOOD])
    conn.close()


def test_a_combined_line_says_which_box_is_missing() -> None:
    """Une ligne combinée ne se dit pas « non cochée » : elle nomme la case qui lui manque, du nom qu'elle porte dans
    l'écran Destinations ; une ligne ordinaire garde « (non cochée) », et rien quand elle compte."""
    combined = {"key": loops.COMBINED, "parts": [loops.TRANSPORT, loops.FLOOD]}
    assert engine.tick_suffix(combined, [loops.TRANSPORT]) == " (coche aussi marché inondé)"
    assert engine.tick_suffix(combined, ["bounty_hunting"]) == " (coche transport et marché inondé)"
    assert engine.tick_suffix(combined, [loops.TRANSPORT, loops.FLOOD]) == ""
    assert engine.tick_suffix({"key": loops.FLOOD}, [loops.TRANSPORT]) == " (non cochée)"
    assert engine.tick_suffix({"key": loops.FLOOD}, None) == ""  # une ligne d'avant les cases : tout compte


def test_the_loop_boxes_have_a_short_help_and_english_labels() -> None:
    """Les cases du transport et du marché inondé ont une aide courte qui dit la boucle combinée, et leurs noms courts
    suivent les termes du jeu (formes courtes d'Emerit du client anglais quand l'interface et ses termes sont anglais)."""
    from emerit.app import present

    combined = terms.term("activity", loops.COMBINED)
    for key in (loops.TRANSPORT, loops.FLOOD):
        help_text = present.activity_box_help(key, RULES)
        assert len(help_text) < 600 and f"la boucle combinée « {combined} » compte aussi" in help_text
    assert "500 cr/t au plus" in present.activity_box_help(loops.FLOOD, RULES)
    try:
        i18n.install("en")
        terms.install("en")
        assert present.activity_short(loops.TRANSPORT) == terms.term("activity", loops.TRANSPORT, "en", short=True)
        assert present.activity_short(loops.FLOOD) == "market flooding"
        assert present.activity_short(loops.COMBINED) == "reports + goods"
        assert present.doing_text({"best_activity": loops.FLOOD}) == "market flooding"
        assert engine.tick_suffix({"key": loops.COMBINED, "parts": [loops.TRANSPORT, loops.FLOOD]}, [loops.FLOOD]) == (
            " (check transport too)"
        )
    finally:
        i18n.install("fr")
        terms.install("fr")


def test_the_loops_are_left_unticked_by_default_but_always_shown(settings: Settings) -> None:
    conn = _prepare(settings)
    assert engine.DEFAULT_ACTIVITIES == frozenset({"sell_mined_resources", "bounty_hunting"})
    candidate = engine.evaluate_one(conn, TARGET, "Example Reach", settings, RULES, now=NOW)
    scores = _scores(candidate)
    assert {loops.TRANSPORT, loops.FLOOD, loops.COMBINED} <= set(scores)
    assert candidate.best_activity not in {loops.TRANSPORT, loops.FLOOD, loops.COMBINED}
    assert not engine.is_chosen(scores[loops.COMBINED], candidate.chosen_activities)
    conn.close()


def test_a_hostile_stronghold_carrier_cancels_both_activities(settings: Settings) -> None:
    """Le carrier forteresse de Li Yong-Rui annule le transport et le marché inondé (catalogue), et la boucle combinée
    avec eux : lisibles, sans chiffre, jamais retenus."""
    conn = _prepare(settings)
    conn.execute("BEGIN IMMEDIATE")
    observation = PPObservation(
        TARGET, "Example Reach", "2026-10-25T13:10:00Z", None, "eddn", "FSDJump", "Li Yong-Rui", "Stronghold",
        ["Li Yong-Rui"], 0.5, 0, 0, None, cycle_id(NOW),
    )  # fmt: skip
    repo.record_pp_observation(conn, observation, 0)
    carrier = StationSighting(
        3009, TARGET, "Example Reach", "Stronghold Carrier", "MegaShip", None, 0.0, None, None, False, True,
        "2026-10-25T13:10:00Z", "eddn",
    )  # fmt: skip
    repo.upsert_station(conn, carrier)
    conn.execute("COMMIT")
    target_rules = {}
    candidate = engine.evaluate_one(
        conn,
        TARGET,
        "Example Reach",
        settings,
        RULES,
        now=NOW,
        activities=EVERYTHING,
        activity_target_rules=target_rules,
    )
    assert candidate.carrier_status == "présent" and candidate.evidence.get("carrier_blocks")
    scores = _scores(candidate)
    for key in (loops.TRANSPORT, loops.FLOOD, loops.COMBINED):
        assert scores[key]["blocked"] == engine.CARRIER_BLOCK, key
        assert all(ref.eligible and ref.address == TARGET for ref in target_rules[key])
        assert scores[key]["merits_per_hour"] is None and "Porte-vaisseaux de forteresse" in scores[key]["detail"]
    assert candidate.best_activity not in {loops.TRANSPORT, loops.FLOOD, loops.COMBINED}
    conn.close()


def _elsewhere(conn: sqlite3.Connection, power: str) -> None:
    """« Ailleurs », à 25 AL de Example Home, Exploité de `power`, jamais fait : une station, des biodéchets à 40 cr/t."""
    conn.execute("BEGIN IMMEDIATE")
    repo.upsert_system(conn, ELSEWHERE, "Ailleurs", 25.0, 0.0, 0.0, "2026-10-25T09:00:00Z")
    observation = PPObservation(
        ELSEWHERE, "Ailleurs", "2026-10-25T09:00:00Z", None, "eddn", "FSDJump", power, "Exploited",
        [power], 0.5, 0, 0, None, cycle_id(NOW),
    )  # fmt: skip
    repo.record_pp_observation(conn, observation, 0)
    port = StationSighting(
        ELSEWHERE_PORT, ELSEWHERE, "Ailleurs", "Ailleurs Port", "Coriolis", PADS, 100.0, None, None, False, False,
        "2026-10-25T09:00:00Z", "eddn", max_pad="L",
    )  # fmt: skip
    repo.upsert_station(conn, port)
    _market(conn, ELSEWHERE_PORT, [MarketItem("biowaste", 40, 0, 10, 0)])
    conn.execute("COMMIT")


def test_a_target_never_looped_gets_an_estimated_loop_and_confidence_c(settings: Settings) -> None:
    """Un autre système de Li Yong-Rui, jamais fait : la valeur vient de tes livraisons du même effet (B), la boucle
    est estimée d'après la distance, ton temps par saut et ton temps par escale (C). La loi du marché inondé vient de
    tes reventes en déstabilisation, hors vulnérabilité, et reprend celle de Li Yong-Rui."""
    conn = _prepare(settings)
    _elsewhere(conn, "Li Yong-Rui")
    candidate = engine.evaluate_one(conn, ELSEWHERE, "Ailleurs", settings, RULES, now=NOW, activities=EVERYTHING)
    scores = _scores(candidate)
    transport = scores[loops.TRANSPORT]
    seconds = 2 * (3 * 46.0 + 313.0)  # 25 AL, trois sauts de 12 AL au plus par trajet
    # ses pénalités sont déduites du relevé de Example Reach, Standard/Standard : ×1, sans être mesurées (C)
    assert transport["merits_per_hour"] == round(min(400 * 3600 / seconds, QUOTA_RATE) * UNIT_BASE * SQUADRON, 1)
    assert transport["confidence"] == "C"
    assert (
        "5,82 mesurés sur tes 4 livraison(s) en déstabilisation (1 130 unités), hors avantage d'escadron, au niveau sans"
        " pénalité ; × 1,00 ici (SSP standard / BFP standard : aucune pénalité ; niveau déduit de tes 1 relevé(s), pas"
        " lu ici), puis ton avantage d'escadron +10%" in transport["detail"]
    )
    assert "estimée à 15 min" in transport["detail"]
    flood = scores[loops.FLOOD]
    assert flood["confidence"] == "C"
    assert (
        "recalée sur tes 3 revente(s) en déstabilisation (834 t), au niveau sans pénalité, hors vulnérabilité, × 1,5"
        " (Li Yong-Rui est vulnérable au marché inondé) ; × 1,00 ici" in flood["detail"]
    )
    assert flood["merits_per_hour"] == pytest.approx(
        400 * 3600 / seconds * AT_ZERO_BARE * 1.5 * (1 - 40 / 500) * SQUADRON, abs=0.1
    )
    assert "avantage d'escadron +10%" in flood["detail"]
    assert scores[loops.COMBINED]["confidence"] == "C"
    conn.close()


def test_resales_made_elsewhere_do_not_carry_their_vulnerability(settings: Settings) -> None:
    """Tes reventes de Example Reach portent la vulnérabilité de Li Yong-Rui au marché inondé (×1,5). Contre Zemina Torval,
    qui ne l'est pas, elles donnent la même loi que celle du fichier ramenée à la cible, en B et non ×1,5 de trop."""
    conn = _prepare(settings)
    _elsewhere(conn, "Zemina Torval")
    cal = calibrate(conn, RULES, power=ARISSA)
    zemina = loops.Target(loops.Place(ELSEWHERE, "Ailleurs", (25.0, 0.0, 0.0)), "undermining", "Zemina Torval", 0.15)
    measured = loops._per_ton(zemina, 40, RULES, cal, ARISSA)
    from_file = loops._per_ton(zemina, 40, RULES, Calibration(), ARISSA)
    assert measured.grade == "B" and from_file.grade == "C"
    assert measured.value == pytest.approx(AT_ZERO_BARE * (1 - 40 / 500))
    # la loi apprise et celle du fichier sont toutes deux celles d'un joueur sans avantage d'escadron
    assert measured.value == pytest.approx(from_file.value, rel=0.002)
    assert "hors vulnérabilité" in measured.text and "vulnérable au marché inondé" not in measured.text
    assert "avantage d'escadron" not in measured.text and "avantage d'escadron" not in from_file.text
    # l'avantage du joueur se rend à part, quelle que soit l'origine de la loi
    member = replace(zemina, merit_bonus=0.10)
    for law, calibration in ((measured, cal), (from_file, Calibration())):
        boosted = loops._per_ton(member, 40, RULES, calibration, ARISSA)
        assert boosted.value == pytest.approx(law.value * SQUADRON) and "avantage d'escadron +10%" in boosted.text
    candidate = engine.evaluate_one(conn, ELSEWHERE, "Ailleurs", settings, RULES, now=NOW, activities=EVERYTHING)
    seconds = 2 * (3 * 46.0 + 313.0)
    assert _scores(candidate)[loops.FLOOD]["merits_per_hour"] == round(
        400 * 3600 / seconds * measured.value * SQUADRON, 1
    )
    conn.close()


def test_without_any_measure_the_rules_file_prices_the_transport() -> None:
    """Sans livraison mesurée, la base du fichier × le bonus de l'effet : 6 × 1,15 en déstabilisation."""
    target = loops.Target(loops.Place(1, "Cible", (10.0, 0.0, 0.0)), "undermining", "Li Yong-Rui", 0.15)
    value = loops._unit_value(target, RULES, Calibration(), ARISSA)
    assert value.value == pytest.approx(6.9) and value.grade == "C" and "fichier de règles 6" in value.text
    # la loi du marché inondé, mesurée contre Li Yong-Rui (vulnérable), ramenée à une cible qui ne l'est pas
    zemina = loops.Target(loops.Place(2, "Autre", None), "undermining", "Zemina Torval", 0.15)
    per_ton = loops._per_ton(zemina, 0, RULES, Calibration(), ARISSA)
    assert per_ton.value == pytest.approx(RULES.verification.flood_merits_at_zero / RULES.vulnerability_multiplier)
    here = loops._per_ton(target, 0, RULES, Calibration(), ARISSA)
    assert here.value == pytest.approx(RULES.verification.flood_merits_at_zero) and here.grade == "C"
    # mesurée par un engagé d'Arissa, sans éthos : un engagé de Zemina Torval, dont le marché inondé est l'éthos de
    # sape, gagne ×1,5 de plus
    torval = loops._per_ton(target, 0, RULES, Calibration(), "Zemina Torval")
    assert torval.value == pytest.approx(RULES.verification.flood_merits_at_zero * RULES.ethos_multiplier)
    assert "et à l'éthos de ta puissance (×1,50)" in torval.text


def test_one_delivery_or_another_effect_is_not_a_measure_here() -> None:
    """Une mesure compte ses livraisons, pas ses unités : une seule livraison de 100 unités portant 1 400 mérites
    d'assignation ne vaut pas 23,7 l'unité en A. Et la valeur mesurée en déstabilisation ne dit rien du même système passé à ta
    puissance : en renforcement, la base du fichier reprend."""
    lone = loops.LoopMeasures(deliveries={(1, "undermining"): loops.DeliveryValue(23.7, 100, 1)})
    target = loops.Target(loops.Place(1, "Cible", (10.0, 0.0, 0.0)), "undermining", "Li Yong-Rui", 0.15)
    value = loops._unit_value(target, RULES, Calibration(loops=lone), ARISSA)
    assert value.grade == "C" and value.value == pytest.approx(6.9)
    sapped = loops.LoopMeasures(deliveries={(1, "undermining"): loops.DeliveryValue(6.4, 1130, 4)})
    assert loops._unit_value(target, RULES, Calibration(loops=sapped), ARISSA).grade == "A"
    ours = replace(target, effect="reinforcement", power=ARISSA, bonus=-0.35)
    value = loops._unit_value(ours, RULES, Calibration(loops=sapped), ARISSA)
    assert value.grade == "C" and value.value == pytest.approx(6 * 0.65)


def test_the_flood_pays_in_acquisition_only_in_a_conflict() -> None:
    # deux puissances au moins au seuil de conflit, dont la tienne (refcard d'Ian Doncaster, D195)
    alone = (
        '[{"Power": "Arissa Lavigny-Duval", "ConflictProgress": 0.31}, {"Power": "Li Yong-Rui", "ConflictProgress": 0}]'
    )
    both = (
        '[{"Power": "A. Lavigny-Duval", "ConflictProgress": 0.31}, {"Power": "Li Yong-Rui", "ConflictProgress": 0.4}]'
    )
    others = '[{"Power": "Aisling Duval", "ConflictProgress": 0.31}, {"Power": "Li Yong-Rui", "ConflictProgress": 0.4}]'
    assert not loops.in_conflict(alone, RULES)
    assert loops.in_conflict(both, RULES) and loops.in_conflict(both, RULES, "Arissa Lavigny-Duval")
    assert loops.in_conflict(others, RULES) and not loops.in_conflict(others, RULES, "Arissa Lavigny-Duval")
    assert not loops.in_conflict('[{"Power": "Arissa Lavigny-Duval", "ConflictProgress": 0.2}]', RULES)
    assert not loops.in_conflict(None, RULES) and not loops.in_conflict("pas du json", RULES)


def test_the_strategy_effort_cites_the_combined_loop() -> None:
    """L'effort d'une carte se chiffre sur la meilleure activité cochée, boucle combinée comprise."""
    from emerit import strategy

    scores = [
        {"key": "sell_mined_resources", "label": "Vendre du minerai extrait", "merits_per_hour": 6100.0},
        {"key": loops.TRANSPORT, "label": "Transporter des marchandises Powerplay", "merits_per_hour": 6400.0},
        {
            "key": loops.COMBINED,
            "label": "Rapports + biens peu chers",
            "merits_per_hour": COMBINED_RATE,
            "parts": [loops.TRANSPORT, loops.FLOOD],
        },
    ]
    row = {
        "activity_scores": scores,
        "chosen_activities": ["sell_mined_resources", loops.TRANSPORT, loops.FLOOD],
        "merits_per_hour_est": COMBINED_RATE,
        "best_activity": loops.COMBINED,
        "best_activity_label": "Rapports + biens peu chers",
    }
    card = SimpleNamespace(avoided=[], effort_activity="undermining")
    best, clean = strategy._effort_rates(row, card, RULES)  # type: ignore[arg-type]
    # le nom vient de la clé : un terme, rendu dans ceux de qui montre la carte (C2)
    assert best is not None and str(best.label) == terms.term("activity", loops.COMBINED, "fr") and clean is None
    row["chosen_activities"] = ["sell_mined_resources", loops.TRANSPORT]  # le marché inondé décoché
    best, _clean = strategy._effort_rates(row, card, RULES)  # type: ignore[arg-type]
    assert best is not None and best.key == loops.TRANSPORT


def test_the_rules_screen_states_the_law_the_quota_and_the_loop(settings: Settings) -> None:
    from emerit import activities as activities_doc

    conn = _prepare(settings)
    cal = calibrate(conn, RULES, power=ARISSA)
    doc = activities_doc.rules_document(RULES, settings, cal, {HOME: "Example Home", TARGET: "Example Reach"})

    def flat(key: str) -> str:
        section = next(s for s in doc.sections if s.title == terms.term("activity", key))
        return plain(" ".join(" ".join(r) for r in next(p for k, p in section.blocks if k == "table").rows))

    transport = flat(loops.TRANSPORT)
    assert "6 mérites par unité avant le bonus de l’effet" in transport and "6,90 en déstabilisation" in transport
    assert "3,90 en renforcement (avant résistance et sur-renforcement du système" in transport
    assert "Quota à ton rang (194)" in transport and "500 unités en 30 min au rang 193" in transport
    assert "Le lot ponctuel de montée de rang est exclu" in transport
    # la valeur que le score met en commun, au centième : au niveau sans pénalité et hors avantage d'escadron (D239)
    assert "5,82 mérites par unité livrée, hors avantage d'escadron, au niveau sans pénalité" in transport
    assert "applique les pénalités locales à un taux provenant d’ailleurs" in transport
    assert "Example Home ⇄ Example Reach : durée médiane 14 min" in transport
    assert "Boucles mesurées : 2. Nombre médian de sauts aller-retour : 4." in transport
    assert "arrondis au saut supérieur" in transport and "46,0 s par saut et 5,2 min par escale" in transport
    assert "Type-9 Heavy à 12,0 AL" in transport
    assert "Consolidé à 20 AL" in transport and "système d’appui de ta puissance" in transport
    flood = flat(loops.FLOOD)
    measured = i18n.lang("fr").significant(cal.loops.flood_by_effect["undermining"].at_zero)
    assert f"{measured} × (1 − prix de revente par tonne ÷ 500) en déstabilisation, au niveau sans pénalité" in flood
    assert "si la puissance ciblée est vulnérable" in flood and "Rapports + biens peu chers" in flood
    assert "1,8635 × (1 − prix de revente par tonne ÷ 500)" in flood and "hors avantage d'escadron" in flood
    assert "Li Yong-Rui" in flood and "l’éthos de ta puissance" in flood
    assert "Example Home ⇄ Example Reach : durée médiane 14 min" in flood
    # les deux boucles entrent dans le score : en évidence au catalogue, et leurs sections avec les activités chiffrées
    catalogue = next(s for s in doc.sections if s.title.startswith("Ce qui rapporte"))
    table = next(payload for kind, payload in catalogue.blocks if kind == "table")
    keys = list(RULES.activities)
    assert {keys.index(loops.TRANSPORT), keys.index(loops.FLOOD)} <= table.highlight
    titles = [s.title for s in doc.sections]
    assert titles.index(terms.term("activity", loops.FLOOD)) < titles.index(terms.term("activity", "cartography"))
    conn.close()


def test_in_acquisition_the_rules_cancel_what_cannot_pay() -> None:
    """En acquisition, les marchandises partent d'un système d'appui à portée (20 AL d'un Consolidé) : sans lui, le
    transport est annulé ici ; le marché inondé ne paie que dans un système en conflit. Les deux lignes restent lisibles,
    annulées, et un système où plus rien ne paie reste écarté."""
    from emerit.score import Calibration

    fortified = loops.Place(1, "Appui", (0.0, 0.0, 0.0), "Fortified")
    ctx = loops.LoopContext(
        None,  # type: ignore[arg-type]  # rien n'est lu en base quand la règle annule
        power="Arissa Lavigny-Duval",
        own=[fortified],
        capacity=400,
        required_pad="M",
        max_age_hours=720.0,
        now=NOW,
    )
    far = loops.Target(loops.Place(2, "Libre", (25.0, 0.0, 0.0), "Unoccupied"), "acquisition")
    lines = {line.key: line for line in loops.loop_lines(far, ctx, RULES, Calibration())}
    assert lines[loops.TRANSPORT].blocked == loops.OUT_OF_RANGE_BLOCK
    assert "aucun Consolidé ni Défendu de ta puissance à portée d'appui" in lines[loops.TRANSPORT].detail
    assert lines[loops.FLOOD].blocked == loops.CONFLICT_BLOCK and loops.COMBINED not in lines
    near = replace(far, place=loops.Place(2, "Libre", (15.0, 0.0, 0.0), "Unoccupied"))
    transport = next(line for line in loops.loop_lines(near, ctx, RULES, Calibration()) if line.key == loops.TRANSPORT)
    assert transport.blocked is None and transport.merits_per_hour is None
    assert transport.detail.startswith("durée de boucle inconnue")


def test_the_flood_origin_is_the_one_that_pays_the_most_per_hour() -> None:
    """A more distant supply station can provide a better return when its cargo pays more at the destination."""
    target = loops.Target(loops.Place(TARGET, "Cible", (0.0, 0.0, 0.0)), "undermining", "Li Yong-Rui", 0.15)
    near = loops.Place(HOME, "Proche", (16.0, 0.0, 0.0), "Stronghold")
    far = loops.Place(RELAY, "Plus loin", (22.0, 0.0, 0.0), "Stronghold")
    supplies = {
        HOME: {"liquidoxygen": loops.Offer("liquidoxygen", 652, "Dépôt")},
        RELAY: {"biowaste": loops.Offer("biowaste", 60, "Dock")},
    }
    ctx = SimpleNamespace(
        own=(near, far), by_address={HOME: near, RELAY: far}, supplies=lambda a: supplies[a], ship=None
    )
    quotes = [loops.Offer("biowaste", 38, "Works"), loops.Offer("liquidoxygen", 458, "Institut")]
    measures = loops.LoopMeasures(jump_seconds=(46.0, 8), stop_seconds=(324.0, 4), jump_ranges={"lakonminer": 28.8})
    quote, bought, route = loops._flood_origin(target, quotes, ctx, RULES, measures)
    assert (quote.commodity, bought.station, route.origin.name) == ("biowaste", "Dock", "Plus loin")
    # le même bien des deux côtés : le plus proche l'emporte, sa boucle est plus courte
    supplies[HOME] = {"biowaste": loops.Offer("biowaste", 60, "Dépôt")}
    measures = loops.LoopMeasures(jump_seconds=(46.0, 8), stop_seconds=(324.0, 4), jump_ranges={"lakonminer": 20.0})
    assert loops._flood_origin(target, quotes, ctx, RULES, measures)[2].origin.name == "Proche"


@pytest.mark.parametrize("ui,client", [("en", "fr"), ("fr", "en")])
def test_catalogue_transport_support_uses_the_interface_and_client_languages(settings, ui, client):
    from emerit import activities

    with terms.using(client):
        document = activities.rules_document(RULES, settings, lang=i18n.lang(ui), navigation=True, activity_links=True)
    section = next(s for s in document.sections if s.key == activities.activity_section_key(loops.TRANSPORT))
    row = next(
        row
        for kind, block in section.blocks
        if kind == "table"
        for row in block.rows
        if row[0] == i18n.lang(ui).tr("Ce qui annule ici")
    )
    detail = plain(row[1])
    assert terms.term("item", "stronghold_carrier", client) in detail
    alternatives = [
        i18n.lang(ui).tr("{0} à {1} AL").format(terms.term("pp_state", state, client), i18n.lang(ui).num(distance))
        for state, distance in RULES.mining_rules.acquisition_range_ly.items()
    ]
    assert (" or " if ui == "en" else " ou ").join(alternatives) in detail
    assert ("controlling power" if ui == "en" else "puissance qui contrôle") in detail


@pytest.mark.parametrize("ui,client", [("en", "fr"), ("fr", "en")])
def test_transport_rules_use_the_actual_quota_window_and_carrier_policy(settings, ui, client):
    from dataclasses import replace

    from emerit import activities, score

    lang = i18n.lang(ui, strict=True)
    calibration = score.Calibration(loops=loops.LoopMeasures(rank=193))
    rules = replace(
        RULES,
        loops=replace(RULES.loops, quota_window_minutes=45, quota_source="Custom quota source"),
        exclude_stronghold_carrier=False,
    )
    with terms.using(client):
        rows = activities._transport_loop_rows(rules, settings, calibration, lang=lang, terms_code=client)
        document = plain(" ".join(cell for row in rows for cell in row))
        assert "60 ÷ 45" in document and lang.grouped_decimal(500 * 60 / 45, 1) in document
        assert "Custom quota source" in document and terms.term("pp_state", "Fortified", client) in document
        assert terms.term("item", "stronghold_carrier", client) not in document
        assert ("before the effect bonus" if ui == "en" else "avant le bonus de l’effet") in document
        from emerit import sheet

        document = activities.rules_document(
            rules, settings, calibration, lang=lang, activity_links=True, navigation=True
        )
        section = next(
            part for part in document.sections if part.key == activities.activity_section_key(loops.TRANSPORT)
        )
        whole_card = sheet.render_text(sheet.Document("Rules", "", [], [section]), lang=lang)
        assert ("In the reference observations" if ui == "en" else "Dans les observations de référence") in whole_card
        assert ("rank table in the rules file" if ui == "en" else "barème du fichier de règles") in whole_card
        assert "60 ÷ 45" in whole_card and "Custom quota source" in whole_card
        empty = activities._transport_loop_rows(rules, settings, None, lang=lang, terms_code=client)
        assert any(("insufficient" if ui == "en" else "ne permettent pas") in row[1] for row in empty)
        unknown_rank = score.Calibration(
            loops=loops.LoopMeasures(windows=(loops.QuotaWindow(None, 500, "2025-01-01"),))
        )
        measured = activities._transport_loop_rows(rules, settings, unknown_rank, lang=lang, terms_code=client)
        quota = next(row for row in measured if row[0] == lang.tr("Quota mesuré"))
        assert lang.grouped_decimal(500 * 60 / 45, 1) in quota[1]
        assert quota[2] == lang.tr("Tes collectes dans les journaux")
        other = replace(
            rules,
            exclude_stronghold_carrier=True,
            activities={
                **rules.activities,
                loops.TRANSPORT: replace(rules.activities[loops.TRANSPORT], stronghold_carrier="works"),
            },
        )
        rows = activities._transport_loop_rows(other, settings, calibration, lang=lang, terms_code=client)
        assert terms.term("item", "stronghold_carrier", client) not in plain(str(rows))
        for key, builder in (
            (loops.TRANSPORT, activities._transport_loop_rows),
            (loops.FLOOD, activities._flood_loop_rows),
        ):
            own_only = replace(
                RULES, activities={**RULES.activities, key: replace(RULES.activities[key], targets=("reinforcement",))}
            )
            rows = builder(own_only, settings, calibration, lang=lang)
            assert terms.term("item", "stronghold_carrier", client) not in plain(str(rows))
            restricted = next(
                row
                for row in builder(RULES, settings, calibration, lang=lang)
                if terms.term("item", "stronghold_carrier", client) in plain(row[1])
            )
            assert terms.term("effect", "undermining", client) in plain(restricted[1])
        rows = activities._flood_loop_rows(rules, settings, calibration, lang=lang)
        assert terms.term("item", "stronghold_carrier", client) not in plain(str(rows))
