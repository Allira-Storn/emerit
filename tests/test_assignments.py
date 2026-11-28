# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Match bounties, weekly assignments and trading rewards in a fictional three-system patrol."""

from __future__ import annotations

import math
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from emerit import candidates as engine
from emerit import contribution, loops, trials
from emerit.collector import run_backfill
from emerit.config import Settings
from emerit.rules import load_rules
from emerit.score import Calibration, action_yield, calibrate
from emerit.storage import db, repo
from tests.conftest import write_journal

RULES = load_rules()
ALD = "A. Lavigny-Duval"
POWER = "Arissa Lavigny-Duval"
LHS, ELSEWHERE, HOME = 7000000101, 7000000104, 7000000102
START = datetime(2025, 5, 8, 17, 0, tzinfo=UTC)
END = datetime(2025, 5, 8, 23, 0, tzinfo=UTC)
SQUADRON = {"principal": "powerplay_merits", "faction_advantage": "mining", "faction": "Survey Union",
            "joined_at": "2025-04-10T08:30:00Z"}  # fmt: skip


def _ev(clock: str, event: str, **fields: Any) -> dict[str, Any]:
    return {"timestamp": f"2025-05-08T{clock}Z", "event": event, **fields}


class _Merits:
    """Les lignes `PowerplayMerits`, leur total suivi comme le jeu l'écrit."""

    def __init__(self) -> None:
        self.total = 15_000

    def __call__(self, clock: str, gained: int) -> dict[str, Any]:
        self.total += gained
        return _ev(clock, "PowerplayMerits", Power=ALD, MeritsGained=gained, TotalMerits=self.total)


def _bounty(clock: str, *rewards: int, target: str = "Python") -> dict[str, Any]:
    return _ev(
        clock,
        "Bounty",
        Rewards=[{"Faction": f"Faction {index}", "Reward": reward} for index, reward in enumerate(rewards)],
        Target=target,
        TotalReward=sum(rewards),
        VictimFaction="Pirates",
    )


def _scan(clock: str, rank: str = "Dangerous") -> dict[str, Any]:
    return _ev(clock, "ShipTargeted", TargetLocked=True, ScanStage=3, PilotName_Localised="Pirate", PilotRank=rank)


def _jump(clock: str, name: str, address: int, **fields: Any) -> dict[str, Any]:
    return _ev(clock, "FSDJump", StarSystem=name, SystemAddress=address, StarPos=[0.0, 0.0, 0.0], **fields)


def _journal() -> list[dict[str, Any]]:
    merits = _Merits()
    return [
        _ev("17:00:00", "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="r1"),
        _ev("17:00:10", "LoadGame", Commander="Secret", FID="F1", Ship="Anaconda", Credits=1, Loan=0),
        _ev("17:00:11", "Powerplay", Power=ALD, Rank=25, Merits=merits.total, TimePledged=1),
        _jump(
            "19:15:00",
            "Aster 42",
            LHS,
            Powers=[ALD, "Li Yong-Rui"],
            PowerplayState="Unoccupied",
            PowerplayConflictProgress=[
                {"Power": ALD, "ConflictProgress": 0.025},
                {"Power": "Li Yong-Rui", "ConflictProgress": 0.0},
            ],
            SystemFaction={"Name": "Survey Union."},
        ),
        # la prime du Viper, le scan d'un Diamondback, puis la prime et 4 620 mérites dans la même seconde
        _bounty("19:20:00", 260_600, target="Viper"),
        _scan("19:20:01"),
        merits("19:20:02", 110),  # floor(1,10 × floor(260 600 ÷ 2 605))
        merits("19:20:02", 4_620),  # floor(1,10 × 4 200) : aucune source ne paie autant
        # la Python : ses mérites tombent huit secondes après le kill, le scan de la cible suivante entre les deux
        _bounty("19:25:00", 208_500, target="Python"),
        _scan("19:25:06", "Master"),
        merits("19:25:08", 88),  # floor(1,10 × floor(208 500 ÷ 2 605))
        # une prime de deux factions : une ligne par faction, chacune selon la loi
        _bounty("19:35:00", 100_000, 200_000),
        merits("19:35:01", 41),
        merits("19:35:01", 83),
        # un gain qui n'est ni rond ni à la mesure d'un scan : le scan ne le prend pas
        _scan("21:20:00", "Competent"),
        merits("21:20:01", 777),
        # un système inoccupé où seule une autre puissance figure : pas une acquisition pour toi
        _jump(
            "21:30:00",
            "Ailleurs",
            ELSEWHERE,
            Powers=["Pranav Antal"],
            PowerplayState="Unoccupied",
            PowerplayConflictProgress=[{"Power": "Pranav Antal", "ConflictProgress": 0.0}],
        ),
        _bounty("21:31:00", 50_000),
        merits("21:40:00", 120),  # un gain ici reste « sans état », jamais une acquisition
        # chez toi : une livraison de 8 unités payée 44, et 3 600 mérites tombés dans la même seconde
        _jump(
            "22:00:00",
            "Lumen Vale",
            HOME,
            ControllingPower=ALD,
            Powers=[ALD],
            PowerplayState="Stronghold",
            SystemFaction={"Name": "Survey Union."},
        ),
        _ev("22:01:00", "PowerplayDeliver", Power=ALD, Type="powerplay_strategic_reports", Count=8),
        merits("22:01:01", 3_960),  # floor(1,10 × 3 600)
        merits("22:01:01", 44),
        # une grosse vente de minerai : un gain rond qu'elle peut payer reste à elle
        _ev(
            "22:10:00",
            "MarketSell",
            MarketID=1,
            Type="platinum",
            Count=200,
            SellPrice=20_000,
            TotalSale=4_000_000,
            AvgPricePaid=0,
        ),
        merits("22:10:05", 2_200),
        _ev("22:30:00", "Shutdown"),
    ]


@pytest.fixture
def conn(settings: Settings) -> sqlite3.Connection:
    write_journal(settings.journal_dir, "Journal.2025-05-08T170000.01.log", _journal())
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_squadron_state(conn, SQUADRON)
    conn.execute("COMMIT")
    assert trials.ensure_derived(conn, settings, RULES)  # l'escadron entre dans l'empreinte : tout se refait
    yield conn
    conn.close()


def test_a_round_gain_no_source_can_pay_is_an_assignment(conn: sqlite3.Connection) -> None:
    rows = conn.execute("SELECT kind, star_system, pp_activity, merits FROM handins WHERE kind = 'assignment'")
    # 4 620 après une prime de 260 600 cr et un scan, 3 960 après une livraison de 8 unités ; pas les 2 200 d'après une
    # vente de 4 M cr, qui peut les payer
    assert [tuple(row) for row in rows] == [
        ("assignment", "Aster 42", None, 4_620),
        ("assignment", "Lumen Vale", None, 3_960),
    ]
    # le scan du Diamondback n'a rien payé ; la livraison garde ses 44 mérites
    scans = conn.execute("SELECT merits FROM handins WHERE kind = 'ship_scan' ORDER BY handed_at").fetchall()
    assert [row[0] for row in scans] == [None, None, None]
    delivery = conn.execute("SELECT items, merits FROM handins WHERE kind = 'power_delivery'").fetchone()
    assert tuple(delivery) == (8, 44)


def test_bounties_take_the_merits_their_law_explains(conn: sqlite3.Connection) -> None:
    rows = conn.execute("SELECT killed_at, amount, merits, pp_activity FROM bounties ORDER BY killed_at").fetchall()
    assert [tuple(row) for row in rows] == [
        ("2025-05-08T19:20:00Z", 260_600, 110, "acquisition"),
        ("2025-05-08T19:25:00Z", 208_500, 88, "acquisition"),  # huit secondes après le kill, à la loi exacte
        ("2025-05-08T19:35:00Z", 300_000, 124, "acquisition"),  # deux factions, deux lignes : 41 + 83
        ("2025-05-08T21:31:00Z", 50_000, None, None),  # ta puissance ne figure pas : ni acquisition, ni mérites
    ]


def test_the_recap_puts_the_assignment_apart_and_keeps_the_game_total(conn: sqlite3.Connection) -> None:
    data = contribution.summarize(conn, RULES, power=POWER, faction=None, squad=(), start=START, end=END)
    totals = data["totals"]
    # le compteur du jeu ne change pas : seule l'attribution change
    every = 110 + 4_620 + 88 + 41 + 83 + 777 + 120 + 3_960 + 44 + 2_200
    assert totals["total_merits"] == contribution.merits_between(conn, START, END) == every
    assert totals["merits"] == {
        "acquisition": 110 + 88 + 124 + 777,
        "assignment": 4_620 + 3_960,
        "other": 120,
        "reinforcement": 44 + 2_200,
    }
    lhs = next(s for g in data["groups"] for s in g["systems"] if s["address"] == LHS)
    assert lhs["merits"] == {"acquisition": 110 + 88 + 124 + 777, "assignment": 4_620}
    # l'affectation n'a pas de points : seules tes primes et le gain de 777 en font, hors avantage d'escadron
    assert set(lhs["cp"]) == {"acquisition"}
    assert lhs["cp"]["acquisition"] == pytest.approx((110 + 88 + 124 + 777) / 4.4)
    elsewhere = next(s for g in data["groups"] for s in g["systems"] if s["address"] == ELSEWHERE)
    assert elsewhere["merits"] == {"other": 120}
    # le même jugement que la dérivation, sur les mêmes journaux, y compris pour une période qui commence entre une
    # source et ses mérites (le juge voit la minute d'avant)
    derived = sum(row[0] for row in conn.execute("SELECT merits FROM handins WHERE kind = 'assignment'"))
    assert totals["merits"]["assignment"] == derived
    late = contribution.summarize(
        conn, RULES, power=POWER, faction=None, squad=(), start=datetime(2025, 5, 8, 22, 10, 2, tzinfo=UTC), end=END
    )
    assert late["totals"]["merits"] == {"reinforcement": 2_200}  # la vente de 22:10:00 peut payer ces 2 200
    assert contribution.kind_word("assignment", "fr") == "quête hebdomadaire"


def test_undermining_gains_leave_assignments_out(settings: Settings) -> None:
    merits = _Merits()
    events = [
        _ev("17:00:00", "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="r1"),
        _jump(
            "18:00:00", "Cible", 42, ControllingPower="Li Yong-Rui", Powers=["Li Yong-Rui"], PowerplayState="Exploited"
        ),
        merits("18:10:00", 4_000),  # rond et sans source : une affectation, pas de la sape
        _ev(
            "18:20:00",
            "MarketSell",
            MarketID=1,
            Type="tritium",
            Count=100,
            SellPrice=40_000,
            TotalSale=4_000_000,
            AvgPricePaid=0,
        ),  # fmt: skip
        merits("18:20:04", 3_100),  # une vente de 4 M cr peut les payer : de la sape
    ]
    write_journal(settings.journal_dir, "Journal.2025-05-08T170000.01.log", events)
    assert run_backfill(settings) == 0
    with db.connect(settings.db_path) as connection:
        gains = contribution.undermining_gains(connection, RULES, power=POWER, start=START, end=END)
    assert [gain[0] for gain in gains] == [3_100]


def test_a_gain_inside_its_source_window_stays_with_it() -> None:
    watch = trials.AssignmentWatch(RULES)
    at = datetime(2025, 5, 8, 21, 0, tzinfo=UTC)
    assert watch.is_assignment(4_200, at)  # rond, sans source
    assert not watch.is_assignment(4_850, at)  # pas rond
    assert not watch.is_assignment(900, at) and not watch.is_assignment(7_000, at)  # hors de 1 000 à 6 000
    assert watch.is_assignment(4_620, at, 0.10) and not watch.is_assignment(4_620, at)  # n = ceil(m ÷ 1,10)
    watch.saw("MissionCompleted", {"Name": "Mission_Support"}, at)  # sans échelle connue : elle retient tout
    assert not watch.is_assignment(4_200, at)
    watch.saw("PowerplayDeliver", {"Count": 500}, at)
    assert not watch.is_assignment(4_200, at)


def test_a_scan_never_takes_more_than_its_ceiling() -> None:
    def ceiling(event: str, **ev: Any) -> float:
        return trials.handin_ceiling(RULES, event, ev)

    assert ceiling("ShipTargeted") == 100
    assert ceiling("PowerplayDeliver", Count=417) >= 2_847  # 6,83 l'unité
    assert ceiling("PowerplayDeliver", Count=8) < 3_644
    assert ceiling("SellExplorationData") == math.inf  # une vente de données n'a pas de plafond à l'action
    # un objet de sauvetage a le plafond de son nom quand il en a un, le même que celui du juge des affectations
    assert ceiling("SearchAndRescue", Name="USSCargoBlackBox", Count=1) == 450
    assert ceiling("SearchAndRescue", Name="WreckageComponents", Count=2) == 300


def test_bounty_rates_are_read_before_the_squadron_advantage_and_by_effect(conn: sqlite3.Connection) -> None:
    cal = calibrate(conn, RULES, power=POWER)
    assert cal.bounty_samples == {(LHS, "acquisition"): 3}
    assert cal.bounty_rates[(LHS, "acquisition")] == pytest.approx(2606.25, abs=0.1)
    candidate = engine.Candidate(system_address=LHS, system_name="Aster 42", pp_activity="acquisition")
    candidate.res_level = "res_hazardous"
    plain = engine.bounty_score(candidate, RULES, cal, address=LHS)
    boosted = engine.bounty_score(candidate, RULES, cal, address=LHS, merit_bonus=0.10)
    assert plain is not None and boosted is not None and plain.confidence == boosted.confidence == "A"
    assert boosted.merits_per_hour == pytest.approx(plain.merits_per_hour * 1.10, rel=1e-3)
    assert "avantage d'escadron +10%" in boosted.detail
    # un système jamais chassé dans cet effet : le taux de l'effet du fichier de règles, tel quel
    other = engine.Candidate(system_address=7, system_name="Neuf", pp_activity="reinforcement")
    other.res_level = "res_hazardous"
    fresh = replace(cal, bounty_rate_by_target={}, bounty_target_samples={})
    score = engine.bounty_score(other, RULES, fresh, address=7)
    assert score is not None and score.confidence == "C" and "5 008 cr par mérite" in score.detail


def test_here_measures_are_kept_by_effect(conn: sqlite3.Connection) -> None:
    """An undermining sample cannot supply local evidence for acquisition."""
    cal = Calibration(
        power_kill_units_by_system={(LHS, "undermining"): (65.0, 14)},
        power_kill_weight=(6.0, 14),
        action_speed={"power_kill": (18.0, 7), "ship_scan": (94.7, 25)},
        action_yield_by_system={("ship_scan", LHS, "undermining"): (8.0, 400, 5)},
    )
    candidate = engine.Candidate(system_address=LHS, system_name="Aster 42", pp_activity="acquisition")
    candidate.population = 1_000
    kills = engine.power_kill_score(candidate, RULES, cal, address=LHS)
    assert kills is not None and kills.merits_per_hour is None and kills.confidence is None
    sapped = replace(candidate, pp_activity="undermining", controlling_power="Li Yong-Rui")
    kills = engine.power_kill_score(sapped, RULES, cal, address=LHS)
    assert kills is not None and kills.confidence == "A"


def test_an_action_measured_here_in_another_effect_is_not_the_measure_here() -> None:
    """Le rendement à l'action se lit aussi par effet : 121 mérites par holo-écran relevés ici en déstabilisation ne chiffrent pas
    l'acquisition du même système ; c'est la médiane de tes actions en acquisition qui parle, sans la confiance A."""
    cal = Calibration(
        action_speed={"holoscreen": (20.0, 5)},
        action_yield_by_system={("holoscreen", LHS, "undermining"): (121.0, 10, 10)},
        action_yield={("holoscreen", "acquisition"): (60.0, 10, 10)},
    )
    candidate = engine.Candidate(system_address=LHS, system_name="Aster 42", pp_activity="acquisition")
    candidate.orbital_port = True
    score = engine.action_score(candidate, RULES, cal, key="holoscreen_hacking", kind="holoscreen", address=LHS)
    assert score is not None and score.merits_per_hour == pytest.approx(60.0 * 20.0)
    assert score.confidence == "B" and "en " in score.detail and "ici" not in score.detail
    sapped = replace(candidate, pp_activity="undermining", controlling_power="Li Yong-Rui")
    here = engine.action_score(sapped, RULES, cal, key="holoscreen_hacking", kind="holoscreen", address=LHS)
    assert here is not None and here.confidence == "A" and here.merits_per_hour == pytest.approx(121.0 * 20.0)


def test_conflict_only_activities_are_blocked_out_of_conflict() -> None:
    cal = Calibration(
        action_speed={"ship_scan": (94.7, 25)}, action_yield={("ship_scan", "acquisition"): (10.0, 100, 10)}
    )
    candidate = engine.Candidate(system_address=LHS, system_name="Aster 42", pp_activity="acquisition")
    candidate.population = 1_000
    calm = engine.action_score(candidate, RULES, cal, key="scan_ships_wakes", kind="ship_scan", address=LHS)
    assert calm is not None and calm.blocked == loops.CONFLICT_BLOCK and calm.merits_per_hour is None
    hot = engine.action_score(
        candidate, RULES, cal, key="scan_ships_wakes", kind="ship_scan", address=LHS, in_conflict=True
    )
    assert hot is not None and hot.blocked is None and hot.merits_per_hour == pytest.approx(947.0)
    assert RULES.activities["aid_humanitarian_missions"].acquisition_conflict_only
    assert RULES.control.conflict_min_powers == 2


def test_an_isolated_gain_no_longer_makes_the_yield() -> None:
    scans = [(1, 4_620), (1, 10), (1, 12)] + [(1, 0)] * 97
    value, units, paid = action_yield(scans, RULES) or (0.0, 0, 0)
    assert (units, paid) == (100, 3) and value == pytest.approx(12 * 3 / 100)
    ordinary = [(1, 10), (1, 16), (1, 12)] + [(1, 0)] * 7
    assert action_yield(ordinary, RULES) == (pytest.approx(3.8), 10, 3)
    assert action_yield([(1, 0)] * 5, RULES) is None


def test_transport_in_acquisition_takes_your_measured_value_back_to_neutral() -> None:
    target = loops.Target(
        place=loops.Place(LHS, "Aster 42"), effect="acquisition", bonus=0.0, station=True, merit_bonus=0.10
    )
    neutral = loops.LoopMeasures(delivery_neutral=loops.DeliveryValue(5.40, 1167, 6))
    value = loops._unit_value(target, RULES, Calibration(loops=neutral), POWER)
    assert value.grade == "C" and value.value == pytest.approx(5.40 * 1.10)
    assert "5,40 mesurés sur tes 6 livraison(s) d'un autre effet" in value.text
    # sans aucune livraison : la base communautaire, avantage d'escadron compris
    base = loops._unit_value(target, RULES, Calibration(), POWER)
    assert base.grade == "C" and base.value == pytest.approx(6 * 1.10)


def test_delivery_values_give_the_neutral_value(conn: sqlite3.Connection, settings: Settings) -> None:
    by_system, by_effect, neutral = loops.delivery_values(conn, RULES)
    assert by_system == {(HOME, "reinforcement"): loops.DeliveryValue(5.5, 8, 1)}
    # 44 mérites pour 8 unités en renfort : 40 hors avantage d'escadron, ÷ 0,65 hors bonus de l'effet
    assert neutral is not None and neutral.per_unit == pytest.approx(40 / 0.65 / 8, abs=1e-3)


def test_the_derivation_is_redone_when_the_assignment_rules_change(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    before = trials.fingerprint(conn, settings, RULES)
    changed = replace(RULES, verification=replace(RULES.verification, assignment_min=1_500))
    assert trials.fingerprint(conn, settings, changed) != before
    assert f"{trials.DERIVE_VERSION}|" in before and trials.DERIVE_VERSION >= 26
