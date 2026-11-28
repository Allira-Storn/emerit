# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Hotspots relevés par corps (Spansh) dans l'évaluation, et débit hors hotspot comparable.

18/09/2026 : « Comment 14 G. Antlia avec 151 mérites par tonne peut avoir un score de 3 064 ? ». Spansh relève
le platine ×3 sur le corps 2 (anneaux 2 A métallique et 2 B riche en métaux) : l'évaluation ne regardait que les
relevés par anneau, jugeait le platine hors hotspot et lui donnait le débit hors hotspot, 24,5 t/h, médiane de
trois sessions d'autres vaisseaux (Cobra Mk III, 2 à 17 t) face aux 479 t/h du Type-11 en hotspot.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace

import pytest

from emerit import candidates as engine
from emerit import score
from emerit.config import Settings
from emerit.storage import repo
from tests.test_candidates import NOW, RULES, _ago, _market, _ring, _station, _system


def _antlia(conn: sqlite3.Connection, second_ring: str | None) -> None:
    _system(conn, 3100, "Antlia", "Zemina Torval", "Exploited")
    rings = [("Antlia 2 A Ring", "eRingClass_Metalic")]
    if second_ring is not None:
        rings.append(("Antlia 2 B Ring", second_ring))
    _ring(
        conn,
        3100,
        "Antlia",
        2,
        "Antlia 2",
        rings,
    )
    # relevé Spansh au niveau du corps : il ne dit pas lequel des deux anneaux porte le hotspot
    repo.upsert_ring_signals(conn, 3100, "Antlia", 2, "Antlia 2", {"platinum": 3, "painite": 2}, _ago(3), "spansh")
    _station(conn, 31001, 3100, "Clifford Point", "M")
    _market(conn, 31001, "platinum", 239292, 1268, 2)


def test_a_body_level_hotspot_goes_to_the_only_ring_that_can_carry_it(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    """A body-level hotspot requires ring-specific evidence before it is verified."""
    _antlia(conn, "eRingClass_MetalRich")
    c = engine.evaluate_one(conn, 3100, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    # au laser, le platine ne vient que de l'anneau métallique : le hotspot du corps lui est attribué
    assert c.best_commodity == "platinum" and not c.best_hotspot and c.alternatives[0]["site"] == "Antlia 2 A Ring"
    assert c.evidence["mining_quote"]["laser_hotspot_status"] == "unknown"
    assert c.alternatives[0]["hotspot_body"] == "2" and not c.alternatives[0]["hotspot_shared"]
    # part mesurée sur les relevés par anneau : le platine d'un corps mixte tombe une fois sur deux ici
    share = RULES.hotspot_rings.share("platinum", "metallic", ["metallic", "metal_rich"])
    assert 0.4 < share < 0.6 and c.alternatives[0]["hotspot_share"] == share
    # rien n'est affirmé : le scanner de surface tranche
    assert not any("hotspot" in v for v in c.verified)
    assert any("scanner le corps au DSS" in item and "Antlia 2 A Ring" in item for item in c.checklist)
    # et l'a priori se tient entre la fréquence hors hotspot et le plancher du hotspot
    prior = c.alternatives[0]["prior"]
    # (le plancher du hotspot de platine est mesuré : 65 % des astéroïdes d'un anneau métallique à hotspot, D164)
    assert RULES.frequency_of("platinum", "metallic") < prior < RULES.hotspot_prior("metallic", "platinum")


def test_a_body_level_hotspot_shared_by_two_rings_stays_to_check(conn: sqlite3.Connection, settings: Settings) -> None:
    _antlia(conn, "eRingClass_Metalic")  # deux anneaux métalliques : le hotspot est sur l'un des deux
    c = engine.evaluate_one(conn, 3100, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert not c.best_hotspot and c.alternatives[0]["hotspot_shared"]
    assert not c.alternatives[0]["hotspot"] and all("100%" not in item for item in c.checklist)
    assert any("plusieurs anneaux du corps pourraient le porter" in item for item in c.checklist)
    assert c.evidence["target_rings"] == ["Antlia 2 A Ring", "Antlia 2 B Ring"]
    assert any("Antlia 2 A Ring ou Antlia 2 B Ring" in item for item in c.checklist)
    # deux anneaux métalliques : le platine y tombe forcément, la part mesurée vaut 1
    assert c.alternatives[0]["hotspot_share"] == 1.0


def test_a_lower_yield_res_does_not_hide_a_better_ring_at_the_same_buyer(conn, settings):
    from tests.test_audit_review import _hotspot_sessions

    _hotspot_sessions(conn)
    _system(conn, 7130, "Contrast", settings.power, "Fortified")
    poor = ("Contrast 2 A Ring", "eRingClass_MetalRich")
    rich = ("Contrast 2 B Ring", "eRingClass_Metalic")
    _ring(conn, 7130, "Contrast", 2, "Contrast 2", [poor])
    _station(conn, 71301, 7130, "Port", "L")
    _market(conn, 71301, "samarium", 150000, 2000, 2)
    repo.set_res_note(conn, 7130, "Contrast", poor[0], "res_low", _ago(1))

    def evaluate():
        return engine.evaluate_one(
            conn,
            7130,
            "Contrast",
            settings,
            RULES,
            now=NOW,
            methods=frozenset({"laser"}),
            commodities=frozenset({"samarium"}),
        )

    poor_rate = evaluate().merits_per_hour_est
    _ring(conn, 7130, "Contrast", 2, "Contrast 2", [rich])
    rich_rate = evaluate().merits_per_hour_est
    _ring(conn, 7130, "Contrast", 2, "Contrast 2", [poor, rich])
    selected = evaluate()
    assert selected.merits_per_hour_est == rich_rate > poor_rate > 0
    assert selected.best_prior == RULES.frequency_of("samarium", "metallic")
    assert selected.evidence["target_rings"] == [rich[0]]
    # A direct ring-level hotspot still beats an unexamined site.
    repo.upsert_ring_signals(conn, 7130, "Contrast", 20, poor[0], {"platinum": 1}, _ago(1), "journal", complete=True)
    confirmed = evaluate().alternatives[0]
    assert confirmed["laser_hotspot_status"] == "confirmed" and confirmed["site"] == poor[0]


@pytest.mark.parametrize("first_share", [0.518, 0.0, None])
def test_two_body_signals_use_their_own_location_probability_for_the_same_sale(conn, settings, first_share):
    from tests.test_audit_review import _hotspot_sessions

    _hotspot_sessions(conn)
    _antlia(conn, "eRingClass_MetalRich")
    rules = RULES
    if first_share != 0.518:
        mixed = {} if first_share is None else {"platinum": {"metallic": 0, "metal_rich": 200}}
        rules = replace(rules, hotspot_rings=replace(rules.hotspot_rings, mixed=mixed, anywhere={}))

    def evaluate():
        return engine.evaluate_one(
            conn,
            3100,
            "Antlia",
            settings,
            rules,
            now=NOW,
            methods=frozenset({"laser"}),
            commodities=frozenset({"platinum"}),
        )

    original = evaluate()
    assert original.alternatives[0]["hotspot_share"] == first_share
    ordinary = rules.frequency_of("platinum", "metallic")
    specific = rules.hotspot_prior("metallic", "platinum")
    share = first_share or 0.0
    assert original.best_prior == pytest.approx((1 - share) * ordinary + share * specific, abs=0.0006)
    better = "Antlia 3 A Ring"
    _ring(conn, 3100, "Antlia", 3, "Antlia 3", [(better, "eRingClass_Metalic")])
    repo.upsert_ring_signals(conn, 3100, "Antlia", 3, "Antlia 3", {"platinum": 3}, _ago(3), "spansh")
    selected = evaluate()
    assert selected.merits_per_hour_est == 104467.5 and selected.merits_per_hour_est > original.merits_per_hour_est
    assert selected.best_prior == 0.654 and selected.evidence["target_rings"] == [better]
    assert selected.alternatives[0]["laser_hotspot_status"] == "unknown" and not selected.best_hotspot


def test_unclassified_sibling_does_not_permit_certain_body_attribution(conn, settings):
    _antlia(conn, "Unclassified")
    result = engine.evaluate_one(conn, 3100, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    offer = result.alternatives[0]
    assert offer["usable"] and offer["hotspot_body"] == "2" and offer["hotspot_share"] is None
    assert not offer["hotspot"] and offer["prior"] == RULES.frequency_of("platinum", "metallic")


def test_ring_records_beat_the_body_record(conn: sqlite3.Connection, settings: Settings) -> None:
    """Quand les anneaux d'un corps ont leurs relevés (DSS, EDDN), celui du corps les double : il ne compte plus."""
    by_ring = {"2": {"signals": {"platinum": 3}}, "2 a": {"signals": {}}}
    assert engine._ring_record("2 a", by_ring) == ({"signals": {}}, None)  # relevé sans hotspot : gardé
    assert engine._ring_record("2 b", by_ring) == (None, None)  # un anneau frère a son relevé
    assert engine._ring_record("2 b", {"2": {"signals": {"platinum": 3}}}) == ({"signals": {"platinum": 3}}, "2")
    # Neither a moon survey nor a survey of that moon's ring covers the parent body's rings.
    remote = {"2": by_ring["2"], "2 a": {"scope": "body", "signals": {}}, "2 a a": {"scope": "ring", "signals": {}}}
    assert engine._ring_record("2 b", remote) == (by_ring["2"], "2")
    assert engine._ring_record(None, by_ring) == (None, None)


def _session(conn: sqlite3.Connection, session_id: int, ring: str, ship: str, tons: int, refined: dict) -> None:
    conn.execute(
        "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, body_id, body_name,"
        " res_class, threat, started_at, ended_at, end_reason, duration_s, tons, refined, prospected,"
        " prospect_summary, prospectors, collectors, tons_per_hour, ship, tools) VALUES (?, 1, 3200, 'Rates', 6, ?, NULL,"
        " NULL, ?, ?, 'amarrage', 3600, ?, ?, 0, '{}', 0, 0, NULL, ?, 'laser_medium')",
        (session_id, ring, _ago(30 - session_id), _ago(29 - session_id), tons, json.dumps(refined), ship),
    )


def test_the_plain_rate_only_compares_the_same_ship(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " cycle_id, res_classes, res_drops, res_drop_list, last_res_drop, docked, first_event_id, last_event_id)"
        " VALUES (1, 3200, 'Rates', ?, ?, 'FSDJump', 1, '[]', 0, '[]', NULL, '[]', 1, 1)",
        (_ago(40), _ago(1)),
    )
    # hotspot relevé par corps : les sessions de l'anneau 5 A y sont bien en hotspot
    repo.upsert_ring_signals(conn, 3200, "Rates", 5, "Rates 5", {"platinum": 2}, _ago(3), "spansh")
    for index in range(3):
        _session(conn, 1 + index, "Rates 5 A Ring", "lakonminer", 480, {"platinum": 480})
        _session(conn, 11 + index, "Rates 7 A Ring", "cobramkiii", 20, {"bromellite": 20})
    calibration = score.calibrate(conn, RULES)
    assert calibration.hotspot_rate == 480.0 and calibration.plain_share is None
    # hors hotspot mesuré sur un autre vaisseau : pas comparable, la part du fichier de règles s'applique
    plain = score._context_rate("asteroid", False, calibration, RULES)
    assert plain is not None and plain.source == "règles" and plain.value == 480.0 * RULES.score.plain_rate_share
    # le même vaisseau hors hotspot : la part se mesure et remplace celle des règles
    for index in range(3):
        _session(conn, 21 + index, "Rates 7 A Ring", "lakonminer", 240, {"bromellite": 240})
    calibration = score.calibrate(conn, RULES)
    assert calibration.plain_share == 0.5 and calibration.plain_rate == 240.0
    plain = score._context_rate("asteroid", False, calibration, RULES)
    assert plain.source == "toi" and plain.detail.startswith("50% de ton débit en hotspot, part mesurée sur un même")


def test_the_measured_table_says_where_a_hotspot_falls() -> None:
    """Compare the allocation probabilities kept in the rules."""
    table = RULES.hotspot_rings
    # le platine ne tombe jamais sur un anneau rocheux : sur un corps rocheux + métallique, il est métallique
    assert table.share("platinum", "metallic", ["metallic", "rocky"]) == 1.0
    # sur un corps métallique + riche en métaux, c'est à peu près pile ou face
    assert 0.4 < table.share("platinum", "metallic", ["metallic", "metal_rich"]) < 0.6
    # un seul anneau : aucune question
    assert table.share("platinum", "metallic", ["metallic"]) == 1.0
    # marchandise jamais relevée : pas de pondération inventée
    assert table.share("gold", "metallic", ["metallic", "metal_rich"]) is None
    # classes jamais vues porter ce hotspot : aucune mesure, donc aucune part (et non zero de force)
    assert table.share("platinum", "icy", ["icy", "rocky"]) is None
