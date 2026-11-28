# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Estimate mixed loads from synthetic asteroid composition and sale values."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

import pytest

from emerit import mixed_hold, sheet
from emerit.collector import run_backfill
from emerit.config import Settings
from emerit.rules import load_rules
from emerit.storage import db
from tests.conftest import write_journal

RULES = load_rules()
VALUES = {"lowtemperaturediamond": 132.5, "bromellite": 64.0, "tritium": 46.3}


def _ring() -> list[dict[str, float]]:
    """38 cailloux d'un anneau glacé : quelques riches en bromellite, deux diamants, du tritium, du reste."""
    out: list[dict[str, float]] = []
    out += [{"bromellite": 12.0, "water": 3.0}] * 6
    out += [{"lowtemperaturediamond": 5.0, "methaneclathrate": 6.0}] * 2
    out += [{"tritium": 8.0}] * 4
    out += [{"bromellite": 3.0, "water": 6.0}] * 6
    out += [{"water": 5.0, "liquidoxygen": 4.0}] * 20
    return out


def test_the_law_and_the_yield_come_from_the_rules() -> None:
    """La loi du temps (M3) et le rendement d'un caillou gardé, par classe d'anneau, sont mesurés et sourcés ; une
    classe non mesurée ne reçoit aucun conseil."""
    law = RULES.mixed_hold
    assert (law.prospect_seconds, law.kept_seconds, law.ton_seconds) == (6.7, 106.0, 2.6)
    assert law.for_class("icy").tons_per_point == 1.60 and law.for_class("metallic").time_scale == 0.80
    assert law.for_class("rocky") is None and law.min_asteroids == 30 and "80 sessions" in law.source
    assert mixed_hold.advise(_ring(), VALUES, "Ring", "rocky", RULES, 214) is None
    assert mixed_hold.advise(_ring()[:20], VALUES, "Ring", "icy", RULES, 214) is None  # sous 30 prospections
    assert mixed_hold.advise(_ring(), {"water": 0.0}, "Ring", "icy", RULES, 214) is None  # rien de vendable


def test_a_mixed_hold_beats_the_best_single_commodity() -> None:
    """La bromellite seule est la meilleure marchandise ; y ajouter les diamants basse température, rares mais bien
    payés, remplit la soute plus vite à valeur égale : la boucle y gagne, et chaque marchandise a son seuil."""
    advice = mixed_hold.advise(_ring(), VALUES, "Ring 3 A Ring", "icy", RULES, 214, trip_seconds=780.0)
    assert advice is not None and advice.asteroids == 38 and advice.trip_seconds == 780.0
    assert advice.single.commodities == ("bromellite",)
    assert advice.mixed and "lowtemperaturediamond" in advice.best.commodities
    assert advice.best.merits_per_hour > advice.single.merits_per_hour and advice.gain > 0
    for commodity in advice.best.commodities:
        assert 0 < advice.best.thresholds[commodity] < 100
    # le seuil d'un caillou qui ne porte qu'elle : R × temps d'un caillou gardé ÷ (t par point × (mérites/t − R × temps
    # d'une tonne)) ; les diamants, mieux payés, se gardent à plus faible teneur que la bromellite
    best = advice.best
    k, law = RULES.mixed_hold.for_class("icy").tons_per_point, RULES.mixed_hold
    expected = best.rate * law.kept_seconds / (k * (VALUES["bromellite"] - law.ton_seconds * best.rate))
    assert best.thresholds["bromellite"] == pytest.approx(expected, abs=0.05)
    assert best.thresholds["lowtemperaturediamond"] < best.thresholds["bromellite"]
    assert 0 < best.kept_share < 1 and best.loop_seconds == pytest.approx(best.mining_seconds + 780.0)
    # sans trajet chiffré, le minage seul
    alone = mixed_hold.advise(_ring(), VALUES, "Ring 3 A Ring", "icy", RULES, 214)
    assert alone is not None and alone.trip_seconds is None and alone.best.loop_seconds == alone.best.mining_seconds


def test_the_sheet_says_the_advice_in_plain_words() -> None:
    advice = mixed_hold.advise(_ring(), VALUES, "Marble 3 A Ring", "icy", RULES, 214, trip_seconds=780.0)
    assert advice is not None
    text = sheet.plain(sheet.mixed_hold_text(asdict(advice), "Marble"))
    # les marchandises de la mieux payée à la moins bien payée, chacune avec son seuil
    assert text.startswith("Soute mêlée conseillée sur 3 A Ring : garde un caillou de Diamants basse température dès ")
    assert ", Bromellite dès " in text
    assert "un caillou qui en porte plusieurs se juge sur leur somme" in text and "en Bromellite seulement (" in text
    assert "d'après tes 38 prospections de l'anneau" in text and "(confiance C)" in text
    assert "trajet non compté" in sheet.mixed_hold_text({**asdict(advice), "trip_seconds": None}, "Marble")
    # sous un demi-point, tout caillou qui en porte se garde
    loose = asdict(advice)
    loose["best"] = {**loose["best"], "thresholds": {c: 0.2 for c in loose["best"]["commodities"]}}
    assert "à toute teneur" in sheet.plain(sheet.mixed_hold_text(loose, "Marble"))


def _ev(stamp: str, event: str, **fields: Any) -> dict[str, Any]:
    return {"timestamp": f"2026-10-02T{stamp}Z", "event": event, **fields}


def test_the_ring_asteroids_are_the_intact_ones_prospected_there(conn, settings):
    """Historical identity: intact/reread observations at ambiguous times do not prove ownership."""
    from tests.d419_observation_fixtures import journal_sessions, material

    readings = [material("bromellite", 12.5, Remaining=100), material("bromellite", 12.5, Remaining=50)]
    journal_sessions(conn, settings, [("Twin 2 A Ring", readings), ("Twin 3 B Ring", readings)], same_times=True)
    assert conn.execute("SELECT COUNT(*) FROM journal_events WHERE event='ProspectedAsteroid'").fetchone()[0] == 4
    assert conn.execute("SELECT COUNT(*) FROM mining_sessions").fetchone()[0] > 0
    sql = []
    changes = conn.total_changes
    conn.set_trace_callback(sql.append)
    try:
        assert mixed_hold.ring_asteroids(conn, 1700, "Twin 2 A Ring") is None
        assert mixed_hold.ring_asteroids(conn, 1700, "Twin 3 B Ring") is None
    finally:
        conn.set_trace_callback(None)
    assert sql == [] and conn.total_changes == changes


def test_ring_asteroids_refuses_unattributed_synthetic_prospect_events(settings: Settings) -> None:
    """An event timestamp and a session interval cannot establish event ownership."""
    support = {"ControllingPower": "A. Lavigny-Duval", "Powers": ["A. Lavigny-Duval"], "PowerplayState": "Fortified"}

    def prospect(stamp: str, remaining: float, **contents: float) -> dict[str, Any]:
        materials = [{"Name": name, "Proportion": share} for name, share in contents.items()]
        return _ev(stamp, "ProspectedAsteroid", Materials=materials, Content="$AsteroidMaterialContent_High;",
                   Remaining=remaining)  # fmt: skip

    events = [
        _ev("14:00:00", "LoadGame", Commander="Test", FID="F1", Ship="LakonMiner", ShipID=23, Credits=1, Loan=0),
        _ev("14:00:01", "Location", StarSystem="Appui", SystemAddress=9301, StarPos=[0.0, 0.0, 0.0], Docked=False,
            **support),
        _ev("14:05:00", "SupercruiseExit", StarSystem="Appui", SystemAddress=9301, Body="Appui 3 A Ring", BodyID=21,
            BodyType="PlanetaryRing"),
        prospect("14:06:00", 100.0, Bromellite=12.5, Water=3.0),
        prospect("14:06:30", 100.0, LowTemperatureDiamond=4.2),
        prospect("14:07:00", 64.0, Bromellite=12.5),  # entamé : relu
        _ev("14:08:00", "MiningRefined", Type="$bromellite_name;"),
        _ev("14:30:00", "SupercruiseEntry", StarSystem="Appui", SystemAddress=9301),
    ]  # fmt: skip
    write_journal(settings.journal_dir, "Journal.2026-10-02T140000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        from emerit import trials

        assert trials.rebuild(conn, settings, RULES)
        # The journal and session are both present, including the reread, but no
        # event-to-session attribution is admitted for the mixed-hold calculation.
        assert conn.execute("SELECT COUNT(*) FROM journal_events WHERE event='ProspectedAsteroid'").fetchone()[0] == 3
        row = conn.execute("SELECT star_system, body_name, prospected FROM mining_sessions").fetchone()
        assert tuple(row) == ("Appui", "Appui 3 A Ring", 3)
        changes = conn.total_changes
        assert mixed_hold.ring_asteroids(conn, 9301, "appui 3 a ring") is None
        assert mixed_hold.ring_asteroids(conn, 9301, "appui 4 a ring") is None
        assert mixed_hold.ring_asteroids(conn, 9999, "appui 3 a ring") is None
        assert conn.total_changes == changes
    finally:
        conn.close()
