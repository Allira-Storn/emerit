# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Synthetic pricing, activity attribution and presentation regressions."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Any

import pytest

from emerit import candidates as engine
from emerit import catalog, contribution, score, sheet, strategy, terms, trials
from emerit import loops as power_loops
from emerit.app import present
from emerit.collector import run_backfill
from emerit.config import Settings
from emerit.rules import load_rules
from emerit.storage import db, repo
from tests import test_strategy as board
from tests.conftest import write_journal
from tests.strategy_text import french
from tests.test_body_hotspots import _session
from tests.test_candidates import NOW, _ago, _market, _ring, _station, _system

RULES = load_rules()
ALD = "A. Lavigny-Duval"
POWER = "Arissa Lavigny-Duval"
HOME = 7000000102


def _ev(clock: str, event: str, **fields: Any) -> dict[str, Any]:
    return {"timestamp": f"2025-05-08T{clock}Z", "event": event, **fields}


class _Merits:
    """Les lignes `PowerplayMerits`, leur total suivi comme le jeu l'écrit."""

    def __init__(self) -> None:
        self.total = 900_000

    def __call__(self, clock: str, gained: int) -> dict[str, Any]:
        self.total += gained
        return _ev(clock, "PowerplayMerits", Power=ALD, MeritsGained=gained, TotalMerits=self.total)


# --- le débit d'un hotspot suit sa marchandise ---------------------------------------------------------------------


def _hotspot_sessions(conn: sqlite3.Connection) -> None:
    """Trois sessions de platine en hotspot sur un anneau métallique (750 t/h) et trois de tritium en hotspot sur un
    anneau glacé (440 t/h), au même vaisseau : la médiane commune, 595 t/h, ne dit ni l'un ni l'autre."""
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " cycle_id, res_classes, res_drops, res_drop_list, last_res_drop, docked, first_event_id, last_event_id)"
        " VALUES (1, 3200, 'Rates', ?, ?, 'FSDJump', 1, '[]', 0, '[]', NULL, '[]', 1, 1)",
        (_ago(40), _ago(1)),
    )
    _ring(conn, 3200, "Rates", 5, "Rates 5", [("Rates 5 A Ring", "eRingClass_Metalic")])
    _ring(conn, 3200, "Rates", 7, "Rates 7", [("Rates 7 A Ring", "eRingClass_Icy")])
    repo.upsert_ring_signals(conn, 3200, "Rates", 5, "Rates 5 A Ring", {"platinum": 2}, _ago(3), "journal")
    repo.upsert_ring_signals(conn, 3200, "Rates", 7, "Rates 7 A Ring", {"tritium": 2}, _ago(3), "journal")
    for index in range(3):
        _session(conn, 1 + index, "Rates 5 A Ring", "lakonminer", 750, {"platinum": 750})
        _session(conn, 11 + index, "Rates 7 A Ring", "lakonminer", 440, {"tritium": 440})


def test_a_hotspot_takes_the_rate_of_its_own_commodity(conn: sqlite3.Connection) -> None:
    """Each commodity uses its own measured hotspot rate."""
    _hotspot_sessions(conn)
    cal = score.calibrate(conn, RULES)
    assert cal.hotspot_rate == 595.0 and len(cal.hotspot_sessions) == 6
    assert {(main, klass) for _rate, main, klass, _mine in cal.hotspot_sessions} == {
        ("platinum", "metallic"),
        ("tritium", "icy"),
    }

    def rate(commodity: str | None, ring_class: str | None) -> score.Factor | None:
        return score._context_rate("asteroid", True, cal, RULES, commodity=commodity, ring_class=ring_class)

    # mesurée pour elle-même : la médiane de ses sessions
    platinum, tritium = rate("platinum", "metallic"), rate("tritium", "icy")
    assert platinum is not None and (platinum.value, platinum.source) == (750.0, "toi") and not platinum.note
    assert tritium is not None and tritium.value == 440.0
    # jamais minée en hotspot : les sessions de la même classe d'anneau, ramenées à sa présence, en confiance C
    ltd = rate("lowtemperaturediamond", "icy")
    ratio = RULES.hotspot_prior("icy", "lowtemperaturediamond") / RULES.hotspot_prior("icy", "tritium")
    assert ltd is not None and ltd.source == "règles" and ltd.value == round(440 * ratio, 1)
    assert 0 < ltd.value < tritium.value and ltd.note.startswith(
        "débit jamais mesuré pour cette marchandise en hotspot"
    )
    assert "sur un anneau de cette classe" in ltd.detail
    osmium = rate("osmium", "metallic")
    expected = 750 * min(1.0, RULES.hotspot_prior("metallic", "osmium") / RULES.hotspot_prior("metallic", "platinum"))
    assert osmium is not None and osmium.value == round(expected, 1)
    # sans marchandise connue, la médiane commune reste
    assert rate(None, None).value == 595.0
    # le score le dit en note, et la confiance tombe à C
    merit = score.score_candidate(
        200_000,
        "laser",
        trials.TrialSummary(),
        cal,
        RULES,
        score.Context(activity="acquisition"),
        hotspot=True,
        commodity="lowtemperaturediamond",
        ring_class="icy",
    )
    assert merit.tons_per_hour.value == ltd.value and merit.confidence == "C"
    assert ltd.note in merit.notes and not any("part de la marchandise sur ce site" in n for n in merit.notes)


def test_a_diamond_hotspot_is_ranked_on_the_diamonds_own_presence(conn: sqlite3.Connection, settings: Settings) -> None:
    _hotspot_sessions(conn)
    _system(conn, 3300, "Glace", "Zemina Torval", "Exploited")
    _ring(conn, 3300, "Glace", 1, "Glace 1", [("Glace 1 A Ring", "eRingClass_Icy")])
    repo.upsert_ring_signals(conn, 3300, "Glace", 1, "Glace 1 A Ring", {"lowtemperaturediamond": 3}, _ago(3), "eddn")
    _station(conn, 33001, 3300, "Glace Point", "M")
    _market(conn, 33001, "lowtemperaturediamond", 250_000, 50, 2)
    c = engine.evaluate_one(conn, 3300, "Glace", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert c.best_commodity == "lowtemperaturediamond" and c.best_hotspot
    assert c.alternatives[0]["site_class"] == "icy"
    rate = c.merit_score["tons_per_hour"]
    ratio = RULES.hotspot_prior("icy", "lowtemperaturediamond") / RULES.hotspot_prior("icy", "tritium")
    assert rate["source"] == "règles" and rate["value"] == round(440 * ratio, 1)
    assert c.score_confidence == "C"


# --- le débit hors hotspot suit la présence de la marchandise -------------------------------------------------------


def _reference_presence() -> float:
    """La présence qui fonde le débit hors hotspot de `_hotspot_sessions` : platine et tritium hors de leur hotspot."""
    values = [RULES.frequency_of("platinum", "metallic")] * 3 + [RULES.frequency_of("tritium", "icy")] * 3
    return round(median(values), 4)


def _best_line(c: engine.Candidate) -> None:
    """La ligne retenue reste la meilleure du tableau des options : aucune autre n'y promet plus de mérites/h."""
    retained = c.alternatives[0]["merits_per_hour"]
    assert retained is not None
    others = [o["merits_per_hour"] for o in c.alternatives[1:] if o["usable"] and o["merits_per_hour"] is not None]
    assert all(value <= retained for value in others), (retained, others)


def test_the_plain_rate_follows_the_presence_of_the_commodity(conn: sqlite3.Connection, settings: Settings) -> None:
    """An uncommon target outside a hotspot uses its relative frequency."""
    _hotspot_sessions(conn)
    cal = score.calibrate(conn, RULES)
    reference = _reference_presence()
    assert cal.plain_presence == reference and cal.plain_presence_samples == 6
    shared = round(cal.hotspot_rate * RULES.score.plain_rate_share, 1)
    ltd = RULES.frequency_of("lowtemperaturediamond", "icy")
    assert ltd is not None and ltd < reference / 5
    # un système glacé sans hotspot, qui achète des diamants très cher et du peroxyde d'hydrogène
    _system(conn, 3400, "Fixture Ice", "Zemina Torval", "Exploited")
    _ring(conn, 3400, "Fixture Ice", 5, "Fixture Ice 5", [("Fixture Ice 5 B Ring", "eRingClass_Icy")])
    _station(conn, 34001, 3400, "Sample Ice Port", "M")
    _market(conn, 34001, "lowtemperaturediamond", 310_000, 2_400, 2)
    _market(conn, 34001, "hydrogenperoxide", 3_500, 50_000, 2)
    c = engine.evaluate_one(conn, 3400, "Fixture Ice", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert c.best_commodity == "lowtemperaturediamond" and not c.best_hotspot
    rate = c.merit_score["tons_per_hour"]
    assert rate["source"] == "règles" and rate["value"] == round(shared * ltd / reference, 1)
    assert "ramené à la présence a priori de la marchandise visée hors hotspot" in rate["detail"]
    assert c.score_confidence == "C"
    assert any(n.startswith("débit hors hotspot jamais mesuré pour cette marchandise") for n in c.merit_score["notes"])
    assert not any("part de la marchandise sur ce site non prise en compte" in n for n in c.merit_score["notes"])
    # le peroxyde, plus fréquent que ce qui fonde le débit, garde le débit de référence, jamais au-dessus
    _best_line(c)
    peroxide = next(o for o in c.alternatives if o["commodity"] == "hydrogenperoxide")
    chain = c.merit_score["loop_share"] * (c.merit_score["penalty"]["value"] or 1.0)
    # chaque option suit la chaîne du score (D200), sur la loi exacte : ses mérites par tonne affichés sont arrondis au
    # dixième, soit 2 % d'un minerai bon marché
    rounding = 0.05 / peroxide["merits_per_ton"] + 2e-3
    assert peroxide["merits_per_hour"] == pytest.approx(peroxide["merits_per_ton"] * shared * chain, rel=rounding)
    # une marchandise au moins aussi présente que la référence garde le débit tel quel, et une présence inconnue aussi
    for presence in (reference, 0.243, None):
        kept = score._context_rate("asteroid", False, cal, RULES, presence=presence)
        assert kept is not None and (kept.value, kept.scale) == (shared, None) and "ramené" not in kept.detail
    # hotspot relevé par corps : hors du hotspot, la marchandise n'est plus qu'à sa présence hors hotspot
    spot = score._context_rate("asteroid", True, cal, RULES, commodity="painite", ring_class="metallic")
    mixed = score._context_rate("asteroid", True, cal, RULES, share=0.5, commodity="painite", ring_class="metallic")
    painite = RULES.frequency_of("painite", "metallic")
    outside = round(shared * min(1.0, painite / reference), 1)
    assert spot is not None and mixed is not None and mixed.value == round(0.5 * spot.value + 0.5 * outside, 1)


def test_a_hotspot_is_no_longer_overtaken_by_a_rare_plain_target(conn: sqlite3.Connection, settings: Settings) -> None:
    """A rare target outside a hotspot cannot inherit the hotspot throughput."""
    _hotspot_sessions(conn)
    _system(conn, 3500, "Aen", "Zemina Torval", "Exploited")
    _ring(conn, 3500, "Aen", 3, "Aen 3", [("Aen 3 A Ring", "eRingClass_Icy")])
    repo.upsert_ring_signals(conn, 3500, "Aen", 3, "Aen 3 A Ring", {"tritium": 2}, _ago(3), "eddn")
    _station(conn, 35001, 3500, "Sample Ring Port", "M")
    _market(conn, 35001, "tritium", 64_000, 552, 2)
    _market(conn, 35001, "lowtemperaturediamond", 340_000, 529, 2)
    c = engine.evaluate_one(conn, 3500, "Aen", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert c.best_commodity == "tritium" and c.best_hotspot and c.alternatives[0]["site"] == "Aen 3 A Ring"
    # le débit du hotspot de tritium ne bouge pas : la médiane de tes sessions de tritium en hotspot
    rate = c.merit_score["tons_per_hour"]
    assert (rate["value"], rate["source"]) == (440.0, "toi")
    # les diamants restent une option, à leur présence : sous la ligne retenue
    diamonds = next(o for o in c.alternatives if o["commodity"] == "lowtemperaturediamond")
    assert diamonds["site"] == "Aen 3 A Ring" and diamonds["laser_hotspot_status"] == "unknown"
    assert not diamonds["hotspot"]
    _best_line(c)
    # chaque option à son débit (D200) : les diamants hors hotspot prennent le débit hors hotspot de référence ramené à
    # leur présence, pas celui du hotspot de tritium retenu
    cal = score.calibrate(conn, RULES)
    shared = round(cal.hotspot_rate * RULES.score.plain_rate_share, 1)
    weight = RULES.frequency_of("lowtemperaturediamond", "icy") / _reference_presence()
    chain = c.merit_score["loop_share"] * (c.merit_score["penalty"]["value"] or 1.0)
    own = round(shared * weight, 1)
    assert diamonds["merits_per_hour"] == pytest.approx(diamonds["merits_per_ton"] * own * chain, rel=2e-3)


def test_unknown_ring_classes_still_bound_a_rare_target(conn: sqlite3.Connection, settings: Settings) -> None:
    """An unknown ring class bounds the attainable frequency of a rare commodity."""
    _hotspot_sessions(conn)
    _system(conn, 3600, "Inconnu", "Zemina Torval", "Exploited")
    _station(conn, 36001, 3600, "Sample Mixed Port", "M")
    _market(conn, 36001, "lowtemperaturediamond", 170_000, 500, 2)
    _market(conn, 36001, "platinum", 62_000, 500, 2)
    c = engine.evaluate_one(conn, 3600, "Inconnu", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert c.best_commodity is None and c.merit_score["tons_per_hour"]["value"] is None
    diamonds = next(o for o in c.alternatives if o["commodity"] == "lowtemperaturediamond")
    assert diamonds["prior"] is None and diamonds["best_presence"] == RULES.frequency_of("lowtemperaturediamond", "icy")
    assert diamonds["method_unknown"] and not diamonds["usable"]
    _ring(conn, 3600, "Inconnu", 1, "Inconnu 1", [("Inconnu 1 A Ring", "eRingClass_Icy")])
    _ring(conn, 3600, "Inconnu", 2, "Inconnu 2", [("Inconnu 2 A Ring", "eRingClass_Metalic")])
    c = engine.evaluate_one(conn, 3600, "Inconnu", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert c.best_commodity == "platinum"
    _best_line(c)
    # seuls des diamants : retenus, à leur présence au mieux
    conn.execute("DELETE FROM market_observations WHERE commodity = 'platinum'")
    c = engine.evaluate_one(conn, 3600, "Inconnu", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert c.best_commodity == "lowtemperaturediamond"
    cal = score.calibrate(conn, RULES)
    shared = round(cal.hotspot_rate * RULES.score.plain_rate_share, 1)
    weight = RULES.frequency_of("lowtemperaturediamond", "icy") / _reference_presence()
    assert c.merit_score["tons_per_hour"]["value"] == round(shared * weight, 1)


def test_measured_plain_sessions_found_the_presence_of_their_own_commodity(conn: sqlite3.Connection) -> None:
    """Tes sessions hors hotspot, quand elles mesurent le débit hors hotspot, en fondent aussi la présence : celle de ce
    que tu y minais (ici la bromellite d'un anneau glacé)."""
    _hotspot_sessions(conn)
    _ring(conn, 3200, "Rates", 8, "Rates 8", [("Rates 8 A Ring", "eRingClass_Icy")])
    for index in range(3):
        _session(conn, 21 + index, "Rates 8 A Ring", "lakonminer", 300, {"bromellite": 300})
    cal = score.calibrate(conn, RULES)
    bromellite = RULES.frequency_of("bromellite", "icy")
    assert cal.plain_share is not None and cal.plain_presence == bromellite
    assert {(main, klass) for _rate, main, klass, _mine in cal.plain_sessions} == {("bromellite", "icy")}
    ltd = RULES.frequency_of("lowtemperaturediamond", "icy")
    rate = score._context_rate("asteroid", False, cal, RULES, presence=ltd)
    assert rate is not None and rate.source == "règles" and rate.value == round(cal.plain_rate * ltd / bromellite, 1)
    assert rate.scale == rate.value / cal.plain_rate  # la part du débit arrondi, que reprennent les autres options


# --- une vente de données reprend sa rafale ; le Bilan borne une remise comme la dérivation -------------------------


def _home_journal() -> list[dict[str, Any]]:
    merits = _Merits()
    return [
        _ev("10:00:00", "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="r1"),
        _ev("10:00:05", "LoadGame", Commander="Secret", FID="F1", Ship="Anaconda", Credits=1, Loan=0),
        _ev("10:00:06", "Powerplay", Power=ALD, Rank=120, Merits=merits.total, TimePledged=1),
        _ev(
            "10:00:10",
            "FSDJump",
            StarSystem="Lumen Vale",
            SystemAddress=HOME,
            StarPos=[0.0, 0.0, 0.0],
            ControllingPower=ALD,
            Powers=[ALD],
            PowerplayState="Stronghold",
            SystemFaction={"Name": "Survey Union."},
        ),
        _ev(
            "10:05:00",
            "Docked",
            StationName="Sample Rescue Port",
            MarketID=9,
            StationType="Coriolis",
            StarSystem="Lumen Vale",
            SystemAddress=HOME,
            StationFaction={"Name": "Survey Union."},
        ),  # fmt: skip
        # une vente d'exobiologie : le jeu paie une ligne par espèce AVANT la vente, et la deuxième tombe ronde
        merits("10:10:00", 2_510),
        merits("10:10:01", 2_500),
        merits("10:10:02", 2_520),
        _ev(
            "10:10:03",
            "SellOrganicData",
            MarketID=9,
            BioData=[{"Genus": "g", "Species": f"s{index}", "Value": 9_000_000, "Bonus": 0} for index in range(3)],
        ),
        # une vraie affectation, seule, loin de toute vente
        merits("10:20:00", 3_600),
        # une boîte noire paie une seconde après ; 2 930 dans la même seconde qu'une autre, c'est trop pour elle
        _ev(
            "10:30:00",
            "SearchAndRescue",
            MarketID=9,
            Name="USSCargoBlackBox",
            Name_Localised="Boîte noire",
            Count=1,
            Reward=32_000,
        ),  # fmt: skip
        merits("10:30:01", 3_465),
        _ev(
            "10:40:00",
            "SearchAndRescue",
            MarketID=9,
            Name="USSCargoBlackBox",
            Name_Localised="Boîte noire",
            Count=1,
            Reward=32_000,
        ),  # fmt: skip
        merits("10:40:01", 165),
        _ev("11:00:00", "Shutdown"),
    ]


@pytest.fixture
def home(settings: Settings) -> sqlite3.Connection:
    write_journal(settings.journal_dir, "Journal.2025-05-08T100000.01.log", _home_journal())
    assert run_backfill(settings) == 0
    connection = db.connect(settings.db_path)
    trials.rebuild(connection, settings, RULES)
    yield connection
    connection.close()


START = datetime(2025, 5, 8, 9, 0, tzinfo=UTC)
END = START + timedelta(hours=3)


def test_a_data_sale_takes_back_the_round_lines_of_its_burst(home: sqlite3.Connection) -> None:
    rows = [tuple(r) for r in home.execute("SELECT kind, merits FROM handins ORDER BY handed_at, handin_id")]
    # les trois lignes d'avant la vente sont à elle, la ronde comprise ; l'affectation seule reste une affectation
    assert ("exobiology", 2_510 + 2_500 + 2_520) in rows
    assert [merits for kind, merits in rows if kind == "assignment"] == [3_600]


def test_the_recap_judges_like_the_derivation(home: sqlite3.Connection) -> None:
    data = contribution.summarize(home, RULES, power=POWER, faction=None, squad=(), start=START, end=END)
    merits = data["totals"]["merits"]
    # la ronde de la rafale revient au renfort, comme ses voisines ; seule la vraie affectation reste à part
    assert merits.get("assignment") == 3_600
    # une boîte noire paie au plus 450 (son plafond, celui de la dérivation) : 2 930 ne sont pas son sauvetage
    assert merits.get("salvage") == 165
    assert merits.get("reinforcement") == 2_510 + 2_500 + 2_520 + 3_465
    total = 2_510 + 2_500 + 2_520 + 3_600 + 3_465 + 165
    assert data["totals"]["total_merits"] == contribution.merits_between(home, START, END) == total
    # la dérivation : la boîte noire ne prend pas les 2 930, la suivante prend ses 165
    salvage = [r[0] for r in home.execute("SELECT merits FROM handins WHERE kind = 'salvage' ORDER BY handed_at")]
    assert salvage == [None, 165]


def test_the_watch_gives_back_only_the_burst_before_a_data_sale() -> None:
    watch = trials.AssignmentWatch(RULES)
    at = datetime(2026, 9, 5, 20, 0, tzinfo=UTC)
    assert watch.is_assignment(2_500, at, token="a")
    assert not watch.is_assignment(2_510, at + timedelta(seconds=10))
    watch.saw("SellOrganicData", {"BioData": [{"Value": 9_000_000, "Bonus": 0}]}, at + timedelta(seconds=12))
    assert [token for _when, _gain, token in watch.reclaim()] == ["a"] and watch.reclaim() == []
    # une affectation seule, plus de 15 s avant la vente : aucune rafale ne la relie, elle reste
    assert watch.is_assignment(3_600, at + timedelta(minutes=5), token="b")
    watch.saw("SellExplorationData", {"Systems": ["X"], "BaseValue": 50_000}, at + timedelta(minutes=5, seconds=20))
    assert watch.reclaim() == []


# --- le taux des primes se lit par système et par effet ------------------------------------------------------------


def _kill(address: int, effect: str, amount: int) -> trials.Bounty:
    moment = datetime(2026, 10, 1, 21, 0, tzinfo=UTC)
    return trials.Bounty(1, 1, 1, "2026-10-01T21:00:00Z", moment, address, "X", None, "Unoccupied", effect, "Pirates",
                         None, None, None, amount, rewards=(amount,), unpaid=[0])  # fmt: skip


def test_bounty_bounds_are_kept_per_system_and_effect(settings: Settings) -> None:
    deriver = trials.Deriver(settings, RULES)
    # en renfort, une prime de 501 600 cr payée 100 : R entre 4 966 et 5 016, dans ce système et cet effet seulement
    deriver._learn_rate(trials._rate_key(_kill(7, "reinforcement", 501_600)), 501_600, 100)
    assert set(deriver.bounty_bounds) == {(7, "reinforcement")}
    # passé en acquisition, le même système ne reprend pas ces bornes : la loi n'y lit que 2 604,5
    acquisition = _kill(7, "acquisition", 260_450)
    assert deriver._bounty_law(acquisition, 260_450, 0.0) == {100}
    assert deriver._bounty_law(_kill(7, "reinforcement", 501_600), 501_600, 0.0) == {100}
    assert RULES.activities["bounty_hunting"].rate_for("acquisition") == 2604.5


# --- la soute se vend entière ; la légende du Bilan ; les termes du jeu --------------------------------------------


def test_the_demand_tooltip_says_the_whole_hold_sells() -> None:
    row = {
        "best_demand": 1,
        "best_station": "Hope Port",
        "evidence": {"mining_capacity": 214, "capacity_source": "minage"},
    }
    now = datetime(2026, 10, 2, tzinfo=UTC)
    text = present._demand_tooltip(row, now, RULES)
    assert "Les 214 t de la soute de ton dernier vaisseau de minage peuvent être vendues" in text
    assert "%" not in text
    bounded = replace(RULES, state_prices=replace(RULES.state_prices, demand_limits_sale=True))
    assert "0% vendable au prix affiché" in present._demand_tooltip(row, now, bounded)
    assert "temps de remplissage" in present.CAPACITY_HELP and "soute entière" in present.CAPACITY_HELP
    assert "juge la demande" not in present.CAPACITY_HELP + present.PROFILE_HELP


def test_the_recap_legend_gives_the_acquisition_rate() -> None:
    note = present.activity_note(RULES)
    assert "en acquisition, ÷ 4,0 (mesuré)" in note and "÷ 4,4 en acquisition, supposé" in note


def test_an_unoccupied_system_out_of_reach_says_its_state_in_the_terms_in_use(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    row = {"controlling_power": None, "powerplay_state": "Unoccupied", "pp_activity": None}
    # « Inoccupé », relevé sur le panneau du client (D219) : un terme du client garde sa forme au milieu d'une phrase
    assert sheet.plain(sheet._activity(row, settings, RULES)).startswith("aucun : Inoccupé, ta puissance")
    with terms.using("en"):
        assert sheet.plain(sheet._activity(row, settings, RULES)).startswith("aucun : Unoccupied, ta puissance")
        _system(conn, 3400, "Ailleurs", None, "Unoccupied")
        conn.execute("UPDATE systems SET powers = ? WHERE system_address = 3400", (json.dumps(["Pranav Antal"]),))
        c = engine.evaluate_one(conn, 3400, "Ailleurs", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert c.status == "exclu" and c.evidence["exclusion"].startswith("Unoccupied hors de portée de ta puissance")


# --- un conflit : deux puissances au moins au seuil, dont la tienne ------------------------------------------------


def test_the_conflict_block_takes_its_count_from_the_rules() -> None:
    cal = score.Calibration(
        action_speed={"ship_scan": (94.7, 25)}, action_yield={("ship_scan", "acquisition"): (10.0, 100, 10)}
    )
    candidate = engine.Candidate(system_address=1, system_name="X", pp_activity="acquisition")
    candidate.population = 1_000
    three = replace(RULES, control=replace(RULES.control, conflict_min_powers=3))
    blocked = engine.action_score(candidate, three, cal, key="scan_ships_wakes", kind="ship_scan", address=1)
    assert blocked is not None and "au moins 3 puissances au seuil de conflit, dont la tienne" in blocked.detail


def test_the_acquisition_card_opens_a_conflict_only_with_your_power_at_the_threshold(settings: Settings) -> None:
    conn = board._universe(settings)
    alone, both = board.BASE + 50, board.BASE + 51
    conn.execute("BEGIN IMMEDIATE")
    for address, name, mine in ((alone, "Seule", 0.10), (both, "Mêlée", 0.35)):
        board._system(
            conn,
            address,
            name,
            20.0,
            conflict=[
                {"Power": board.ALD, "ConflictProgress": mine},
                {"Power": "Aisling Duval", "ConflictProgress": 0.5},
            ],
        )
    conn.execute("COMMIT")
    prefs = board._prefs(conn, target_systems=frozenset({alone, both}))
    cards = french(board._cards(strategy.build(conn, RULES, prefs, board.NOW), "acquire_now"))
    assert "Aisling Duval a passé le seuil de conflit (50 % du seuil)." in cards["Seule"]["reasons"]
    assert not any(r.startswith("Conflit d'acquisition ouvert") for r in cards["Seule"]["reasons"])
    assert "Conflit d'acquisition ouvert avec Aisling Duval (50 % du seuil)." in cards["Mêlée"]["reasons"]
    conn.close()


# --- un vaisseau n'est jamais nommé par sa clé brute ---------------------------------------------------------------


def test_a_ship_is_never_named_by_its_raw_key(settings: Settings) -> None:
    assert catalog.ship_name("lakonminer") == "Type-11 Prospector" and catalog.ship_name("LakonMiner", short=True) == (
        "Type-11"
    )
    assert catalog.ship_name("type9_military") == "Type-10 Defender" and catalog.ship_name("some_new_ship") == (
        "Some New Ship"
    )
    assert catalog.ship_name(None) is None and present.ship_label("type8") == "Type-8"
    # sans chargement relu (ni LoadGame ni passage au chantier), le Loadout seul : le nom de la table, pas « type8 »
    events = [
        {"timestamp": "2025-05-30T09:30:00Z", "event": "Fileheader", "part": 1, "language": "French/FR",
         "gameversion": "4.4.1.1", "build": "r1"},
        {"timestamp": "2025-05-30T09:30:01Z", "event": "Loadout", "Ship": "type8", "ShipID": 5, "CargoCapacity": 240,
         "Modules": []},
        {"timestamp": "2025-05-30T09:31:00Z", "event": "Shutdown"},
    ]  # fmt: skip
    write_journal(settings.journal_dir, "Journal.2025-05-30T093000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        fleet = repo.fleet(conn)
        assert fleet.current is not None and fleet.current.name == "Type-8 Transporter"
    finally:
        conn.close()
    # les boucles aussi : un vaisseau sans nom relu au chargement prend celui de la table (vérification finale)
    assert power_loops.LoopMeasures().ship_name("type8") == "Type-8 Transporter"
    assert power_loops.LoopMeasures(ship_names={"type8": "Type-8"}).ship_name("type8") == "Type-8"
