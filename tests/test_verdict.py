# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Arbitrage par anneau : une mesure ne parle que de son anneau, verdict « next / reste », conseil de drop."""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from datetime import datetime, timedelta

import pytest

from emerit import candidates as engine
from emerit import sheet, terms, trials
from emerit.app import present
from emerit.config import Settings
from emerit.storage import repo
from tests.conftest import commodity
from tests.test_candidates import NOW, RULES, _ago, _market, _res, _ring, _site, _station, _system


def test_laser_hotspot_status_uses_positive_and_negative_ring_evidence_independently():
    status = engine.laser_hotspot_status
    for coverage in (None, "partial", "conflicting"):
        assert status("platinum", "2 a", {"2 a": {"coverage": coverage, "signals": {"painite": 1}}}) == "unknown"
    complete = {"2 a": {"coverage": "complete", "scope": "ring", "signals": {"painite": 1}}}
    assert status("platinum", "2 a", complete) == "absent"
    assert status("gold", "2 a", complete, any_hotspot=True) == "confirmed"
    partial = {"2 a": {"coverage": "partial", "signals": {"unknownbodysignal": 1}}}
    assert status("gold", "2 a", partial, any_hotspot=True) == "unknown"
    assert status("platinum", "2 b", complete) == "unknown"
    assert status("platinum", "2 a", {"2": {"scope": "body", "signals": {"platinum": 2}}}) == "unknown"
    for kind in ("note", "catalog"):
        sites = [{"key": "2 a", "sources": [{"kind": kind, "material": "platinum"}]}]
        assert status("platinum", "2 a", {}, sites) == "confirmed"
        assert status("platinum", "2 a", complete, sites) == "unknown"
        assert status("platinum", "2 b", {}, sites) == "unknown"


def test_complete_laser_survey_keeps_core_and_plain_coproduct_methods(conn, settings):
    _system(conn, 7131, "Methods", "Zemina Torval", "Fortified")
    name = "Methods 2 A Ring"
    _ring(conn, 7131, "Methods", 2, "Methods 2", [(name, "eRingClass_Metalic")])
    _station(conn, 71311, 7131, "Port", "L")
    for ore in ("painite", "gold"):
        _market(conn, 71311, ore, 200000, 1000, 1)
    repo.upsert_ring_signals(conn, 7131, "Methods", 3, name, {"platinum": 1}, _ago(1), "journal", complete=True)
    result = engine.evaluate_one(conn, 7131, "Methods", settings, RULES, now=NOW, methods=frozenset({"laser", "core"}))
    options = {(o["commodity"], o["method"]): o for o in result.alternatives}
    assert ("painite", "laser") not in options and options["painite", "core"]["usable"]
    gold = options["gold", "laser"]
    assert gold["usable"] and gold["any_hotspot"] and gold["laser_hotspot_status"] == "confirmed"
    assert not gold["hotspot"]


@pytest.mark.parametrize("reinforcement", [False, True])
def test_laser_hotspot_selection_uses_all_compatible_rings(conn, settings, reinforcement):
    from tests.test_audit_review import _hotspot_sessions

    _hotspot_sessions(conn)
    _system(conn, 7130, "Paired", settings.power if reinforcement else "Zemina Torval", "Fortified")
    rings = [("Paired 2 A Ring", "eRingClass_Metalic"), ("Paired 2 B Ring", "eRingClass_Metalic")]
    _ring(conn, 7130, "Paired", 2, "Paired 2", rings)
    _site(conn, 7130, "Paired", rings[0][0], "Hazardous")
    _station(conn, 71301, 7130, "Port", "L")
    _market(conn, 71301, "platinum", 250000, 1000, 1)

    def evaluate():
        return engine.evaluate_one(conn, 7130, "Paired", settings, RULES, now=NOW, methods=frozenset({"laser"}))

    def scan(index, signals):
        repo.upsert_ring_signals(
            conn, 7130, "Paired", 20 + index, rings[index][0], signals, _ago(1), "journal", complete=True
        )

    scan(0, {"painite": 2})
    uncertain = evaluate()
    quote = uncertain.evidence["mining_quote"]
    assert (quote["site"], quote["laser_hotspot_status"]) == (rings[1][0], "unknown")
    assert uncertain.status == "à vérifier" and uncertain.score_confidence == "C"
    assert uncertain.merits_per_hour_est > 0 and not uncertain.best_hotspot
    assert any("DSS" in item and rings[1][0] in item for item in uncertain.checklist)
    scan(1, {})
    absent = evaluate()
    assert not absent.alternatives and absent.best_commodity is None
    assert engine.MINING_ACTIVITY in engine.activity_blocks(absent, RULES) and absent.merits_per_hour_est is None
    # An independent catalogue entry can confirm an unscanned ring.
    _ring(conn, 7130, "Paired", 5, "Paired 5", [("Paired 5 A Ring", "eRingClass_Metalic")])
    repo.upsert_site(
        conn,
        source="catalogue",
        system_name="Paired",
        ring_name="Paired 5 A Ring",
        material="platinum",
        res_level=None,
        overlap="",
        note=None,
        source_url=None,
        fetched_at=_ago(1),
        system_address=7130,
    )
    confirmed = evaluate()
    assert confirmed.best_hotspot and confirmed.best_commodity == "platinum"
    assert (confirmed.alternatives[0]["laser_hotspot_status"], confirmed.alternatives[0]["site"]) == (
        "confirmed",
        "Paired 5 A Ring",
    )


ICY_SUMMARY = (
    '{"tritium": {"count": 14, "max": 32.2, "sum": 203.6}, "water": {"count": 6, "max": 23.2, "sum": 71.3},'
    ' "bromellite": {"count": 2, "max": 18.4, "sum": 23.6}}'
)


@pytest.mark.parametrize("with_quote", [False, True])
def test_mining_only_excludes_a_proven_absent_laser_target_and_restores_other_activities(conn, settings, with_quote):
    address, name, port = 7140, "Surveyed", 71401
    ring = name + " 2 A Ring"
    mining = frozenset({engine.MINING_ACTIVITY})
    choices = mining | {"bounty_hunting"}
    _system(conn, address, name, settings.power, "Fortified")
    _ring(conn, address, name, 2, name + " 2", [(ring, "eRingClass_Metalic")])
    _site(conn, address, name, ring, "Hazardous")
    _station(conn, port, address, "Buyer", "L")
    if with_quote:
        _market(conn, port, "platinum", 250000, 1000, 1)
    args = dict(now=NOW, methods=frozenset({"laser"}), commodities=frozenset({"platinum"}))

    def evaluate(activities):
        return engine.evaluate_one(conn, address, name, settings, RULES, **args, activities=activities)

    # A partial survey, including explicit zero confirmed signals, leaves the buyer in play.
    repo.upsert_ring_signals(conn, address, name, 27, ring, {}, _ago(4), "journal", complete=False)
    possible = evaluate(mining)
    assert possible.status != "exclu"
    if with_quote:
        assert possible.best_commodity == "platinum"
    repo.upsert_ring_signals(conn, address, name, 27, ring, {"painite": 1}, _ago(1), "journal", complete=True)
    repo.set_chosen_activities(conn, mining)
    (fresh,) = engine.generate(conn, settings, RULES, **args)
    one = evaluate(mining)
    for candidate in (fresh, one):
        assert candidate.status == "exclu" and candidate.best_activity is None
        assert engine.exclusion_reason(candidate.as_row()) == "aucun hotspot compatible sur les anneaux cartographiés"

    independent = evaluate(choices)
    assert independent.status != "exclu" and independent.best_activity == "bounty_hunting"
    stored = engine.store(conn, settings, [fresh], {})
    for selection, expected in ((choices, independent), (mining, one), (choices, independent)):
        engine.apply_activity_choice(fresh, selection)
        assert (fresh.status, fresh.best_activity) == (expected.status, expected.best_activity)
        assert engine.rerank(conn, stored, selection) == 1
        row = conn.execute("SELECT status,reasons,evidence FROM candidates WHERE run_id=?", (stored,)).fetchone()
        evidence, reasons = json.loads(row["evidence"]), json.loads(row["reasons"])
        assert row["status"] == expected.status and evidence["best_activity"] == expected.best_activity
        projection = {"status": row["status"], "reasons": reasons, "evidence": evidence}
        assert engine.exclusion_reason(projection) == engine.exclusion_reason(expected.as_row())
        assert sum(pt["kind"] == "laser_choice_exclusion" for pt in evidence["reason_points"]) == (selection == mining)
    # The same survey positively identifies a second selected ore, even while
    # the only existing quote targets the absent one.
    other = engine.evaluate_one(
        conn,
        address,
        name,
        settings,
        RULES,
        now=NOW,
        methods=frozenset({"laser"}),
        commodities=frozenset({"platinum", "painite"}),
        activities=mining,
    )
    assert other.status != "exclu" and "laser_hotspot_absent" not in other.evidence
    # Another unsurveyed compatible ring reopens the target even with no market quote.
    _ring(conn, address, name, 3, name + " 3", [(name + " 3 A Ring", "eRingClass_Metalic")])
    possible = evaluate(mining)
    assert possible.status != "exclu" and "laser_hotspot_absent" not in possible.evidence
    # An independent exclusion persists when the player switches to hunting again.
    engine._exclude(one, "separate exclusion")
    previous = engine.store(conn, settings, [one], {})
    engine.apply_activity_choice(one, choices)
    assert one.status == "exclu" and engine.exclusion_reason(one.as_row()) == "separate exclusion"
    assert engine.rerank(conn, previous, choices) == 1
    assert conn.execute("SELECT status FROM candidates WHERE run_id=?", (previous,)).fetchone()[0] == "exclu"


def _visit_with_session(
    conn: sqlite3.Connection, visit_id: int, address: int, system: str, ring: str, body_id: int, summary: str
) -> None:
    drop = f'[{{"at": "{_ago(2.9)}", "body_id": {body_id}, "body_name": "{ring}", "res_class": "res_hazardous", "threat": 4}}]'
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " cycle_id, res_classes, res_drops, res_drop_list, last_res_drop, docked, first_event_id, last_event_id)"
        " VALUES (?, ?, ?, ?, ?, 'FSDJump', 1, '[\"res_hazardous\"]', 1, ?, ?, '[]', 1, 1)",
        (visit_id, address, system, _ago(3), _ago(2), drop, drop[1:-1]),
    )
    conn.execute(
        "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, body_id, body_name, res_class,"
        " threat, started_at, ended_at, end_reason, duration_s, tons, refined, prospected, prospect_summary, prospectors,"
        " collectors, tons_per_hour) VALUES (?, ?, ?, ?, ?, ?, 'res_hazardous', 4, ?, ?, 'supercroisière', 600, 0,"
        " '{}', 17, ?, 17, 0, NULL)",
        (visit_id, visit_id, address, system, body_id, ring, _ago(2.9), _ago(2.7), summary),
    )


def _twin(conn: sqlite3.Connection) -> None:
    """Twin : RES HAZ droppé sur l'anneau glacé 3 B (tritium mesuré), platine en hotspot sur l'anneau métallique 2 A."""
    _system(conn, 1700, "Twin", "Zemina Torval", "Exploited")
    _res(conn, 1700, "res_hazardous", "journal", 3)
    _ring(conn, 1700, "Twin", 5, "Twin 2", [("Twin 2 A Ring", "eRingClass_Metalic")])
    _ring(conn, 1700, "Twin", 9, "Twin 3", [("Twin 3 B Ring", "eRingClass_Icy")])
    _site(conn, 1700, "Twin", "2 A Ring", "High")
    repo.upsert_ring_signals(conn, 1700, "Twin", 6, "Twin 2 A Ring", {"platinum": 1}, _ago(4), "eddn")
    repo.upsert_ring_signals(conn, 1700, "Twin", 10, "Twin 3 B Ring", {"tritium": 1}, _ago(4), "eddn")
    _station(conn, 17001, 1700, "Twin Port", "L")
    _market(conn, 17001, "platinum", 200000, 3000, 2)
    _market(conn, 17001, "osmium", 190000, 3000, 2)
    _market(conn, 17001, "tritium", 57000, 3000, 2)
    _visit_with_session(conn, 11, 1700, "Twin", "Twin 3 B Ring", 10, ICY_SUMMARY)


def test_measurement_stays_on_its_ring_and_verdict_says_next(conn, settings):
    """Historical identity: ring-local event readings remain distinct from measured site strength."""
    from tests.d419_observation_fixtures import journal_sessions, material, site

    site(
        conn,
        rings=[
            ("2 A Ring", "eRingClass_Metalic", {"platinum": 200000}),
            ("3 B Ring", "eRingClass_Icy", {"tritium": 57000}),
        ],
    )
    before = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW)
    journal_sessions(
        conn,
        settings,
        [("Twin 2 A Ring", [material("platinum", 0)] * 12), ("Twin 3 B Ring", [material("tritium", 80)] * 12)],
    )
    candidate = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW)
    observations = engine._prospecting(conn, 1700, "Twin")
    assert observations["2 a"]["materials"]["platinum"]["event_mean"] == 0
    assert observations["3 b"]["materials"]["tritium"]["event_mean"] == 80
    assert "tritium" not in observations["2 a"]["materials"] and "platinum" not in observations["3 b"]["materials"]
    assert candidate.best_commodity == before.best_commodity == "platinum"
    for ring in ("Twin 2 A Ring", "Twin 3 B Ring"):
        options = candidate.evidence["ring_options"][ring]["options"]
        assert not any(option["measured"] for option in options)
        # Keep the explicit session counter identical; it legitimately appears in the verdict text.
        assert engine.verdict(candidate.as_row(), ring, 12, RULES) == engine.verdict(before.as_row(), ring, 12, RULES)
    assert candidate.evidence["overlaps"] == []
    assert engine.verdict(candidate.as_row(), "Twin 3 B Ring", 12, RULES)["state"] == "next"


def test_weak_ring_is_dropped_while_other_rings_stay(conn, settings):
    """Historical identity: low event readings cannot justify dropping a physically unverified ring."""
    from tests.d419_observation_fixtures import journal_sessions, material, site

    site(
        conn,
        rings=[
            ("2 A Ring", "eRingClass_Metalic", {"platinum": 200000}),
            ("3 B Ring", "eRingClass_Rocky", {"gallite": 50000}),
        ],
    )
    journal_sessions(conn, settings, [("Twin 3 B Ring", [material("gallite", 1)] + [material("gallite", 0)] * 16)])
    data = engine._prospecting(conn, 1700, "Twin")["3 b"]["materials"]["gallite"]
    assert data["event_known"] == 17 and data["event_positive"] == 1 and data["event_mean"] > 0
    candidate = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW)
    assert candidate.best_commodity == "platinum" and candidate.status != "exclu"
    assert "Twin 3 B Ring" not in candidate.evidence["weak_rings"]
    assert next(option for option in candidate.alternatives if option["commodity"] == "gallite")["usable"]
    result = engine.verdict(candidate.as_row(), "Twin 3 B Ring", 17, RULES)
    assert result["state"] == "next" and "teneur mesurée trop faible" not in result["text"]


def test_legacy_mentions_are_not_measured_and_verdict_stays_on_its_ring(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    _twin(conn)
    twin = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW)
    # le tritium mesuré sur 3 B Ring ne passe pas devant la platine en hotspot de 2 A Ring
    assert twin.best_commodity == "platinum" and twin.best_hotspot and twin.status != "exclu"
    assert not any("trop faible" in r for r in twin.reasons)
    rings = twin.evidence["ring_options"]
    assert rings["Twin 2 A Ring"]["options"][0]["commodity"] == "platinum"
    icy = rings["Twin 3 B Ring"]["options"][0]
    assert icy["commodity"] == "tritium" and not icy["measured"] and icy["share"] is None
    assert (
        icy["merits_per_ton"] is not None
        and icy["merits_per_ton"] < rings["Twin 2 A Ring"]["options"][0]["merits_per_ton"]
    )
    # le drop était sur l'autre anneau : le RES listé de 2 A Ring est signalé, pas exigé (bonus de fragments),
    # et le conseil de drop dit où est le HAZ et pourquoi ne pas y aller
    advice = twin.evidence["drop_advice"]
    metallic, icy = terms.term("ring_class", "metallic"), terms.term("ring_class", "icy")
    high, haz = engine.res_text("res_high"), engine.res_text("res_hazardous")
    assert advice.startswith(f"viser 2 A Ring ({metallic}, {high} listé, +75% de fragments), hotspot")
    assert f"pas 3 B Ring ({icy}, {haz} droppé, +100% de fragments : {commodity('tritium')}" in advice
    assert "mérites/t seulement" in advice
    assert not any("RES" in item for item in twin.checklist)
    assert any(r.startswith(f"{high} listé sur 2 A Ring (edpm_res), pas encore droppé") for r in twin.reasons)
    assert any(r.startswith(f"{haz} sur 3 B Ring ({icy}) : pas pour") for r in twin.reasons)
    assert twin.res_level == "res_high" and twin.res_source == "edpm_res"  # le RES de l'anneau visé
    row = twin.as_row()
    here = engine.verdict(row, "Twin 3 B Ring", 17, RULES)
    # la clé pour le code et la couleur, le mot pour toi
    assert (
        here["state"] == "next" and here["key"] == "NEXT" and here["text"].startswith("CHANGER D'ANNEAU : ici Tritium")
    )
    assert here["text"] == f"CHANGER D'ANNEAU : {here['detail']}"
    assert f"mieux : {commodity('platinum')}" in here["text"] and "hotspot, Twin Port" in here["text"]
    there = engine.verdict(row, "Twin 2 A Ring", 0, RULES)
    assert there["state"] == "stay" and there["key"] == "RESTE"
    assert there["text"].startswith("CONTINUER : ")
    nowhere = engine.verdict(row, "Twin 4 A Ring", 0, RULES)
    assert nowhere["state"] == "next" and "rien à vendre depuis cet anneau" in nowhere["text"]
    assert engine.verdict(row, None, 0, RULES) is None


def test_rebuilt_events_stay_on_the_ring_without_establishing_distinct_asteroids(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    _twin(conn)
    start = datetime.fromisoformat(_ago(3).replace("Z", "+00:00"))
    events = [
        ("FSDJump", {"StarSystem": "Twin", "SystemAddress": 1700}),
        ("SupercruiseDestinationDrop", {"Type": "$MULTIPLAYER_SCENARIO79_TITLE;", "Threat": 4}),
        ("SupercruiseExit", {"BodyType": "PlanetaryRing", "Body": "Twin 3 B Ring", "BodyID": 10}),
    ]
    events.extend(
        ("ProspectedAsteroid", {"Materials": [{"Name": "tritium", "Proportion": 14.5 if i < 14 else 0}]})
        for i in range(17)
    )
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("INSERT INTO journal_files (file_id,file_name,first_seen_at) VALUES (1,'synthetic',?)", (_ago(3),))
    for index, (event, payload) in enumerate(events, 1):
        timestamp = (start + timedelta(seconds=index)).isoformat().replace("+00:00", "Z")
        value = {"timestamp": timestamp, "event": event, **payload}
        conn.execute(
            "INSERT INTO journal_events (event_id,file_id,line_no,byte_offset,timestamp,event,system_address,"
            "star_system,payload,ingested_at) VALUES (?,1,?,0,?,?,1700,'Twin',?,?)",
            (index, index, timestamp, event, json.dumps(value), timestamp),
        )
    conn.execute("COMMIT")
    assert trials.rebuild(conn, settings, RULES)
    twin = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW)
    rings = twin.evidence["ring_options"]
    icy = next(option for option in rings["Twin 3 B Ring"]["options"] if option["commodity"] == "tritium")
    assert not icy["measured"] and icy["share"] is None
    observation = engine._prospecting(conn, 1700, "Twin")["3 b"]["materials"]["tritium"]
    assert observation["event_share"] == pytest.approx(14 / 17 * 14.5 / 100)
    assert observation["event_positive"] == 14 and observation["event_known"] == 17
    assert not any(option.get("measured") for option in rings["Twin 2 A Ring"]["options"])
    assert twin.evidence["overlaps"] == []


def test_legacy_weak_ring_is_not_dropped_from_mention_counts(conn: sqlite3.Connection, settings: Settings) -> None:
    _system(conn, 1701, "Duo", "Zemina Torval", "Exploited")
    _res(conn, 1701, "res_hazardous", "journal", 3)
    _ring(conn, 1701, "Duo", 5, "Duo 2", [("Duo 2 A Ring", "eRingClass_Metalic")])
    _ring(conn, 1701, "Duo", 9, "Duo 3", [("Duo 3 B Ring", "eRingClass_Rocky")])
    repo.upsert_ring_signals(conn, 1701, "Duo", 6, "Duo 2 A Ring", {"platinum": 1}, _ago(4), "eddn")
    _station(conn, 17011, 1701, "Duo Port", "L")
    _market(conn, 17011, "platinum", 200000, 3000, 2)
    _market(conn, 17011, "gallite", 50000, 3000, 2)
    weak = '{"gallite": {"count": 1, "max": 10.0, "sum": 10.0}}'
    _visit_with_session(conn, 12, 1701, "Duo", "Duo 3 B Ring", 10, weak)
    duo = engine.evaluate_one(conn, 1701, "Duo", settings, RULES, now=NOW)
    # One legacy mention cannot establish a weak event-level measurement.
    assert duo.status != "exclu" and duo.best_commodity == "platinum"
    assert not any("teneur mesurée trop faible" in reason for reason in duo.reasons)
    assert "Duo 3 B Ring" not in duo.evidence["weak_rings"]
    gallite = next(o for o in duo.alternatives if o["commodity"] == "gallite")
    assert gallite["usable"] and "teneur mesurée trop faible" not in gallite.get("reason", "")
    result = engine.verdict(duo.as_row(), "Duo 3 B Ring", 17, RULES)
    assert result["state"] == "next" and "teneur mesurée trop faible" not in result["text"]


def test_the_banner_says_the_verdict_and_better_elsewhere(conn: sqlite3.Connection, settings: Settings) -> None:
    """Le verdict sur l'anneau où tu es et « Mieux ailleurs » : le bandeau de l'écran Ici les porte seul ; « À faire
    ici » ne les redit pas."""
    _twin(conn)
    twin = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW).as_row()
    live = {
        "system_address": 1700,
        "star_system": "Twin",
        "visit": {
            "honk_at": _ago(2.95),
            "dwell_seconds": 900,
            "carrier_status": "absent",
            "res_drops": [{"at": _ago(2.9), "body_name": "Twin 3 B Ring", "res_class": "res_hazardous"}],
        },
        "session": {"body_name": "Twin 3 B Ring", "prospected": 17, "materials": {}, "tons": 0, "duration_s": 500},
    }
    guide = {"candidate": twin, "system_address": 1700}
    banner = present.here_banner(guide, live, RULES)
    assert banner is not None and banner["state"] == "NEXT" and banner["tone"] == "warn"
    assert banner["text"].startswith("CHANGER D'ANNEAU : ici Tritium") and banner["elsewhere"] is None
    top = {"system_address": 1800, "system_name": "Better", "merits_per_hour_est": 9000.0, "distance_ly": 40.0}
    banner = present.here_banner(guide, live, RULES, top)
    assert banner is not None and banner["elsewhere"] is not None
    assert (
        banner["elsewhere"]["text"].startswith("Mieux ailleurs : Better · ≈") and "40 AL" in banner["elsewhere"]["text"]
    )
    labels = {task.label for task in present.here_tasks(guide, live, RULES)}
    assert not {"Verdict", "Ailleurs", "Vendre"} & labels
    # avant tout drop, la ligne « Drop sur le RES » porte le conseil ; le verdict attend un anneau
    before = {"system_address": 1700, "visit": {"honk_at": _ago(1), "res_classes": ["res_hazardous"]}}
    tasks = {task.label: task for task in present.here_tasks(guide, before, RULES)}
    assert "viser 2 A Ring" in tasks["Drop sur le RES"].detail and tasks["Drop sur le RES"].group == "todo"
    waiting = present.here_banner(guide, before, RULES)
    assert waiting is not None and waiting["state"] == "EXPLOITER"  # la marchandise retenue, pas un anneau


def test_only_certain_hotspot_res_overlaps_are_shown(conn: sqlite3.Connection, settings: Settings) -> None:
    """Hot+RES ne montre que des recoupements certains : mesuré, noté par toi, ou listé avec la marchandise."""
    _twin(conn)
    # une marchandise rocheuse mise de côté : la note « mis de côté » ne doit pas écraser le nom du système dans
    # l'évaluation
    _market(conn, 17001, "bauxite", 5000, 3000, 2)
    twin = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW)
    assert any(r.startswith("mis de côté : ") for r in twin.reasons)
    # la fiche les détaille dans « Où vendre », pas dans ses notes ; de même pour la note d'une évaluation d'avant
    # (« écartés : »), encore en base jusqu'à la suivante
    for prefix in ("mis de côté : ", "écartés : "):
        old = dataclasses.replace(twin, reasons=[r.replace("mis de côté : ", prefix) for r in twin.reasons])
        doc = sheet.document(sheet.build(conn, old, NOW, settings=settings, rules=RULES), settings, RULES, NOW)
        assert prefix not in dict(doc.facts).get("Notes", "")
    # nom court : système bien nommé
    assert twin.evidence["drop_advice"].startswith(f"viser 2 A Ring ({terms.term('ring_class', 'metallic')}")
    # 2 A Ring porte un hotspot de platine et un RES High listé, mais rien ne dit que le RES est dans le hotspot
    # Legacy mentions do not establish a measured overlap, even after a RES drop.
    assert twin.evidence["overlaps"] == []

    # une liste qui nomme la marchandise et le niveau : recoupement listé, mieux payé, donc en tête
    repo.upsert_site(
        conn,
        source="elitemining_res",
        system_name="Twin",
        ring_name="2 A Ring",
        material="platinum",
        res_level="High",
        overlap="",
        note=None,
        source_url=None,
        fetched_at=_ago(1),
        system_address=1700,
    )
    listed = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW)
    combos = [(o["commodity"], o["proof"], o["res_class"]) for o in listed.evidence["overlaps"]]
    assert combos == [("platinum", "liste", "res_high")]
    assert listed.evidence["overlap_best"]["price"] == 200000
    high = terms.term("site", "res_high", short=True)
    assert present.overlap_text(listed.as_row()) == f"{commodity('platinum', short=True)} {high} (listé)"
    assert "listé par elitemining_res" in present.proof_text(listed.evidence["overlaps"][0])

    # ta note l'emporte sur la liste pour le même anneau et le même niveau
    repo.set_res_note(conn, 1700, "Twin", "Twin 2 A Ring", "res_high", _ago(0.2), material="platinum")
    noted = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW)
    assert [(o["commodity"], o["proof"]) for o in noted.evidence["overlaps"]] == [
        ("platinum", "note"),
    ]
    row = noted.as_row()
    assert present.overlap_text(row) == f"{commodity('platinum', short=True)} {high} (noté)"
    assert present.sort_value("overlap", row) == 200000.0
    assert present.filter_candidates([row], spec=present.CandidateFilter(overlap=True)) == [row]
    tip = present.candidate_tooltips(row, RULES)[present.COLUMN_INDEX["overlap"]]
    assert tip.startswith(f"{commodity('platinum')} ×1 sur 2 A Ring : {engine.res_text('res_high')}, noté par toi")
    assert "+75% de fragments" in tip and "fois l'a priori" not in tip
    assert f"hotspot {commodity('platinum')}" in present.res_notes_text(row)
    # la note accorde l'anneau et le hotspot : ce que l'anneau choisi a relevé vient en tête, marqué « ici »
    assert present.hotspot_choices(row, "Twin 2 A Ring", RULES)[:2] == [
        ("hotspot non précisé", ""),
        (f"{commodity('platinum')} (relevé ici)", "platinum"),
    ]
    # le tritium, hotspot de glace, n'est pas proposé pour un anneau métallique : il n'y existe pas
    assert "tritium" not in [symbol for _label, symbol in present.hotspot_choices(row, "Twin 2 A Ring", RULES)]
    # et dans l'autre sens : un hotspot ne laisse que les anneaux qui peuvent le porter
    assert [ring for _label, ring in present.ring_choices(row, "tritium", RULES)] == ["Twin 3 B Ring"]
    assert [ring for _label, ring in present.ring_choices(row, "platinum", RULES)] == ["Twin 2 A Ring"]
    # la synthèse et la fiche citent le recoupement, avec sa preuve
    guide = {"candidate": row, "system_address": 1700, "sale_plan": None}
    doc = present.synthesis(guide, {"system_address": 1700, "star_system": "Twin", "hold": {}, "cargo_count": 0}, RULES)
    targets = next(s for s in doc.sections if s.title.startswith("Cibles"))
    assert next(block for kind, block in targets.blocks if kind == "table").rows[0][5] == (
        f"hotspot + {engine.res_text('res_high')}"
    )
    sheet_text = sheet.render(sheet.build(conn, noted, NOW, settings=settings, rules=RULES), settings, RULES, NOW)
    noted_res = engine.res_text("res_high")
    assert f"Recoupement certain hotspot + RES : {commodity('platinum')} sur 2 A Ring ({noted_res}, noté par toi)" in (
        sheet_text
    )

    # un seuil relevé retire le recoupement mesuré : la preuve dépend de la teneur, pas de l'anneau
    from dataclasses import replace

    strict = replace(RULES, verification=replace(RULES.verification, hotspot_proof_ratio=9.0))
    assert [
        o["proof"] for o in engine.evaluate_one(conn, 1700, "Twin", settings, strict, now=NOW).evidence["overlaps"]
    ] == ["note"]


def test_the_res_never_keeps_a_system_to_verify(conn: sqlite3.Connection, settings: Settings) -> None:
    """Ta décision : un hotspot miné suffit, le RES n'est qu'un bonus optionnel à noter si tu le vois."""
    # système sans aucun RES connu, mais hotspot de platine relevé sur un anneau métallique, teneur mesurée par toi
    _system(conn, 2100, "Hotspot Seul", "Edmund Mahon", "Fortified", 40.0)
    _ring(conn, 2100, "Hotspot Seul", 5, "Hotspot Seul 2", [("Hotspot Seul 2 A Ring", "eRingClass_Metalic")])
    _ring(conn, 2100, "Hotspot Seul", 9, "Hotspot Seul 3", [("Hotspot Seul 3 B Ring", "eRingClass_Icy")])
    repo.upsert_ring_signals(conn, 2100, "Hotspot Seul", 6, "Hotspot Seul 2 A Ring", {"platinum": 1}, _ago(3), "eddn")
    _station(conn, 21001, 2100, "Seul Port", "L")
    _market(conn, 21001, "platinum", 200000, 3000, 2)
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " cycle_id, res_classes, res_drops, res_drop_list, docked, first_event_id, last_event_id)"
        " VALUES (60, 2100, 'Hotspot Seul', ?, ?, 'FSDJump', 1, '[]', 0, '[]', '[]', 60, 60)",
        (_ago(3), _ago(2)),
    )
    conn.execute(
        "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, body_id, body_name,"
        " started_at, ended_at, end_reason, duration_s, tons, refined, prospected, prospect_summary, tons_per_hour)"
        " VALUES (60, 60, 2100, 'Hotspot Seul', 6, 'Hotspot Seul 2 A Ring', ?, ?, 'amarrage', 1200, 40,"
        " '{\"platinum\": 40}', 12, ?, 120.0)",
        (_ago(3), _ago(2), '{"platinum": {"count": 9, "sum": 300.0, "max": 45.0, "motherlode": 0}}'),
    )
    candidate = engine.evaluate_one(conn, 2100, "Hotspot Seul", settings, RULES, now=NOW)
    # aucun RES nulle part : le statut ne s'en soucie pas, la carte du système reste à ta discrétion
    assert candidate.res_level is None and candidate.status == "recommandable"
    assert candidate.checklist == []
    # un hotspot désigne l'anneau : la note le dit, sans rien demander
    assert any("le hotspot désigne l'anneau" in reason for reason in candidate.reasons)
    # la fiche le propose en option, dans la routine, jamais dans ce qui lève « à vérifier »
    doc = sheet.document(sheet.build(conn, candidate, NOW, settings=settings, rules=RULES), settings, RULES, NOW)
    todo = doc.sections[-1]
    assert todo.blocks[0][0] != "strong"  # rien à lever
    optional = [item for kind, payload in todo.blocks if kind == "checks" for item in payload]
    assert any(item.startswith("facultatif : si 2 A Ring porte un RES") for item in optional)
    # sans anneau désigné (ni hotspot ni mesure), c'est la marchandise qui reste à vérifier, pas le RES
    _system(conn, 2101, "Sans Repère", "Edmund Mahon", "Fortified", 41.0)
    _ring(conn, 2101, "Sans Repère", 5, "Sans Repère 2", [("Sans Repère 2 A Ring", "eRingClass_Metalic")])
    _ring(conn, 2101, "Sans Repère", 9, "Sans Repère 3", [("Sans Repère 3 B Ring", "eRingClass_Icy")])
    _station(conn, 21011, 2101, "Repère Port", "L")
    _market(conn, 21011, "platinum", 200000, 3000, 2)
    blind = engine.evaluate_one(conn, 2101, "Sans Repère", settings, RULES, now=NOW)
    assert blind.status == "à vérifier"
    assert not any("RES" in item for item in blind.checklist)
    # seul l'anneau métallique donne le platine au laser : c'est lui que la vérification nomme
    assert any(
        item.startswith(f"teneur en {commodity('platinum')} sur Sans Repère 2 A Ring à vérifier")
        for item in blind.checklist
    )


def test_each_target_reads_like_the_score(conn: sqlite3.Connection, settings: Settings, monkeypatch) -> None:
    """Le tableau des cibles multipliait des mérites bruts par le débit : deux nombres pour un même système.

    Chaque cible passe maintenant par la chaîne du score (pénalités, temps de boucle, demande), et la cible
    retenue vaut exactement le score affiché dans la table des candidats.
    """
    monkeypatch.setattr(engine, "_basket", lambda *_args, **_kwargs: None)
    _system(conn, 2200, "Deux Cibles", "Edmund Mahon", "Fortified", 42.0)
    _ring(conn, 2200, "Deux Cibles", 5, "Deux Cibles 2", [("Deux Cibles 2 A Ring", "eRingClass_Metalic")])
    repo.upsert_ring_signals(conn, 2200, "Deux Cibles", 6, "Deux Cibles 2 A Ring", {"platinum": 1}, _ago(3), "eddn")
    _station(conn, 22001, 2200, "Cibles Port", "L")
    _market(conn, 22001, "platinum", 200000, 3000, 2)
    _market(conn, 22001, "palladium", 60000, 3000, 2)
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at,"
        " arrival_event, cycle_id, res_classes, res_drops, res_drop_list, docked, first_event_id, last_event_id)"
        " VALUES (70, 2200, 'Deux Cibles', ?, ?, 'FSDJump', 1, '[]', 0, '[]', '[]', 70, 70)",
        (_ago(3), _ago(2)),
    )
    conn.execute(
        "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, body_id, body_name,"
        " started_at, ended_at, end_reason, duration_s, tons, refined, prospected, prospect_summary,"
        " tools, tons_per_hour) VALUES (70, 70, 2200, 'Deux Cibles', 6, 'Deux Cibles 2 A Ring', ?, ?, 'amarrage', 1200,"
        " 40, '{\"platinum\": 40}', 12, ?, 'laser_medium', 120.0)",
        (
            _ago(3),
            _ago(2),
            '{"platinum": {"count": 9, "sum": 300.0, "max": 45.0, "motherlode": 0},'
            ' "palladium": {"count": 4, "sum": 80.0, "max": 25.0, "motherlode": 0}}',
        ),
    )
    candidate = engine.evaluate_one(conn, 2200, "Deux Cibles", settings, RULES, now=NOW)
    options = candidate.evidence["ring_options"]["Deux Cibles 2 A Ring"]["options"]
    best = next(o for o in options if o["commodity"] == "platinum")
    assert candidate.merits_per_hour_est is not None
    assert best["merits_per_hour"] == candidate.merits_per_hour_est
    other = next(o for o in candidate.alternatives if o["commodity"] == "palladium")
    # même chaîne pour les deux : le rapport des mérites par heure suit celui des mérites par tonne
    assert other["merits_per_hour"] < best["merits_per_hour"]
    ratio = other["merits_per_hour"] / best["merits_per_hour"]
    assert abs(ratio - other["merits_per_ton"] / best["merits_per_ton"]) < 0.01
    note = present._targets_note({"merit_score": candidate.merit_score}, 120.0)
    assert "Références de l'évaluation" in note and "la ligne retenue vaut le score" not in note and "×" not in note


TRIO = {
    "system_name": "Trio",
    "system_address": 9,
    "evidence": {
        "rings": [
            {"kind": "ring", "ring": "Trio 2 A Ring", "key": "2 a", "class": "metallic"},
            {"kind": "ring", "ring": "Trio 3 B Ring", "key": "3 b", "class": "icy"},
            {"kind": "ring", "ring": "Trio 4 A Ring", "key": "4 a", "class": "icy"},
        ],
        # 2 A relevé avec un hotspot, 3 B relevé sans aucun, 4 A jamais relevé
        "hotspots_by_ring": {
            "2 a": {"ring": "Trio 2 A Ring", "signals": {"platinum": 1}},
            "3 b": {"ring": "Trio 3 B Ring", "signals": {}},
        },
    },
}


def test_the_res_form_follows_what_the_rings_have_been_scanned_for() -> None:
    """Un anneau relevé dit exactement ses hotspots ; un anneau jamais relevé propose ce que sa classe admet."""
    platinum, tritium = commodity("platinum"), commodity("tritium")
    # relevé avec hotspot : celui-ci seul pour cet anneau, marqué « ici »
    assert present.hotspot_choices(TRIO, "Trio 2 A Ring", RULES) == [
        ("hotspot non précisé", ""),
        (f"{platinum} (relevé ici)", "platinum"),
    ]
    # relevé sans aucun hotspot : rien à noter ici, et la platine de l'anneau métallique n'a rien à y faire
    assert present.hotspot_choices(TRIO, "Trio 3 B Ring", RULES) == [("hotspot non précisé", "")]
    # jamais relevé : ce que la classe d'anneau admet, et rien de ce qu'elle n'admet pas
    unknown = dict(present.hotspot_choices(TRIO, "Trio 4 A Ring", RULES))
    icy = terms.term("ring_class", "icy")
    assert unknown.get(f"{tritium} (possible sur anneau {icy})") == "tritium"
    assert "platinum" not in unknown.values() and "painite" not in unknown.values()
    # les anneaux portent leurs hotspots dans leur libellé
    labels = {ring: label for label, ring in present.ring_choices(TRIO, None, RULES)}
    assert labels["Trio 2 A Ring"] == f"2 A Ring ({terms.term('ring_class', 'metallic')}, hotspot {platinum})"
    assert labels["Trio 3 B Ring"] == f"3 B Ring ({icy}, aucun hotspot relevé)"
    assert labels["Trio 4 A Ring"] == f"4 A Ring ({icy}, anneau non relevé)"
    # dans l'autre sens : un hotspot ne laisse que les anneaux qui peuvent le porter
    assert [ring for _label, ring in present.ring_choices(TRIO, "tritium", RULES)] == ["Trio 4 A Ring"]
    assert [ring for _label, ring in present.ring_choices(TRIO, "platinum", RULES)] == ["Trio 2 A Ring"]
    # la bromellite, hotspot de glace, va sur l'anneau jamais relevé comme le tritium
    assert [ring for _label, ring in present.ring_choices(TRIO, "bromellite", RULES)] == ["Trio 4 A Ring"]
    # un hotspot qu'aucun anneau ne peut porter ne piège pas la liste : elle revient complète
    assert len(present.ring_choices(TRIO, "unobtainium", RULES)) == 3
    # la signature ne bouge que si les anneaux ou les hotspots bougent
    assert present.res_form_key(TRIO) == present.res_form_key(dict(TRIO))
    assert present.res_form_key(TRIO) != present.res_form_key({"system_address": 9, "evidence": {}})


@pytest.mark.parametrize("ui,client", [("en", "fr"), ("fr", "en")])
def test_res_choices_keep_survey_coverage_in_the_window_language_and_minerals_in_the_game_language(ui, client):
    from copy import deepcopy

    from emerit import i18n

    lang = i18n.lang(ui, strict=True)
    sample = deepcopy(TRIO)
    with terms.using(client):
        labels = {ring: label for label, ring in present.ring_choices(sample, rules=RULES, lang=lang)}
        assert lang.tr("anneau non relevé") in labels["Trio 4 A Ring"]
        assert lang.tr("aucun hotspot relevé") in labels["Trio 3 B Ring"]
        mineral = terms.term("commodity", "platinum", client)
        measured = {item: label for label, item in present.hotspot_choices(sample, "Trio 2 A Ring", RULES, lang=lang)}
        assert measured == {"": lang.tr("hotspot non précisé"), "platinum": lang.tr("{0} (relevé ici)").format(mineral)}
        sample["evidence"]["hotspots_by_ring"]["2 a"]["coverage"] = "partial"
        partial = dict((ring, label) for label, ring in present.ring_choices(sample, rules=RULES, lang=lang))
        assert mineral in partial["Trio 2 A Ring"] and lang.tr("relevé de hotspots partiel") in partial["Trio 2 A Ring"]
        assert [ring for _, ring in present.ring_choices(sample, "tritium", RULES, lang=lang)] == ["Trio 4 A Ring"]
