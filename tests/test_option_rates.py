# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Compare per-option mining estimates and synthetic reward attribution."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from emerit import candidates as engine
from emerit import contribution, score, trials
from emerit.collector import run_backfill
from emerit.config import Settings
from emerit.rules import load_rules
from emerit.storage import db, repo
from tests.conftest import write_journal
from tests.test_audit_review import _best_line, _hotspot_sessions, _reference_presence
from tests.test_body_hotspots import _session
from tests.test_candidates import NOW, _ago, _market, _ring, _site, _station, _system

RULES = load_rules()
ALD = "A. Lavigny-Duval"
POWER = "Arissa Lavigny-Duval"


def _implied(c: engine.Candidate, option: dict[str, Any]) -> float:
    """Le débit qu'une ligne du tableau suppose : ses mérites par heure ÷ (mérites par tonne × boucle × pénalités ×
    part de la demande)."""
    share = option.get("demand_share")
    share = 1.0 if share is None else min(1.0, float(share))
    chain = c.merit_score["loop_share"] * (c.merit_score["penalty"]["value"] or 1.0) * share
    return float(option["merits_per_hour"]) / (float(option["merits_per_ton"]) * chain)


def _near(c: engine.Candidate, option: dict[str, Any], rate: float) -> bool:
    """La ligne suppose-t-elle ce débit ? Ses mérites par tonne sont affichés au dixième (5 % d'une eau à 0,9) : la
    ligne suit la loi exacte, l'écart permis suit cet arrondi."""
    return _implied(c, option) == pytest.approx(rate, rel=0.05 / float(option["merits_per_ton"]) + 0.01)


def test_a_frequent_cheap_target_no_longer_borrows_a_rate_above_its_own(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    """Derrière du tritium hors hotspot (14,9 % des astéroïdes), l'eau (42,8 %) prenait 2,9 fois son débit, 1 017 t/h
    in this sample : une présence au-dessus de celle de référence ne monte pas le débit, et l'eau garde le
    débit hors hotspot de référence ; les diamants, rares, ne prennent que leur part."""
    _hotspot_sessions(conn)
    cal = score.calibrate(conn, RULES)
    shared, reference = round(cal.hotspot_rate * RULES.score.plain_rate_share, 1), _reference_presence()
    _system(conn, 3700, "Eaux", "Zemina Torval", "Exploited")
    _ring(conn, 3700, "Eaux", 2, "Eaux 2", [("Eaux 2 A Ring", "eRingClass_Icy")])
    _station(conn, 37001, 3700, "Eaux Port", "M")
    _market(conn, 37001, "tritium", 60_000, 5_000, 2)
    _market(conn, 37001, "water", 900, 50_000, 2)
    _market(conn, 37001, "lowtemperaturediamond", 250_000, 5_000, 2)
    c = engine.evaluate_one(conn, 3700, "Eaux", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert c.best_commodity == "tritium" and not c.best_hotspot
    _best_line(c)
    by = {o["commodity"]: o for o in c.alternatives}
    tritium = RULES.frequency_of("tritium", "icy")
    assert _near(c, by["tritium"], round(shared * min(1.0, tritium / reference), 1))
    assert _near(c, by["water"], shared)  # jamais 2,9 fois plus
    ltd = RULES.frequency_of("lowtemperaturediamond", "icy")
    assert _near(c, by["lowtemperaturediamond"], round(shared * ltd / reference, 1))
    # La note qualifie les chiffres sans attribuer une provenance propre aux lignes.
    from emerit.app import present

    note = present._targets_note({"merit_score": c.merit_score}, c.merit_score["tons_per_hour"]["value"])
    assert "Références de l'évaluation" in note and "chaque cible à son débit" not in note


@pytest.mark.parametrize("selected_historical", [False, True])
def test_each_alternative_uses_its_own_basket_provenance(conn, settings, monkeypatch, selected_historical):
    _hotspot_sessions(conn)
    _system(conn, 3700, "Eaux", "Zemina Torval", "Exploited")
    _ring(conn, 3700, "Eaux", 2, "Eaux 2", [("Eaux 2 A Ring", "eRingClass_Icy")])
    _station(conn, 37001, 3700, "Eaux Port", "M")
    _market(conn, 37001, "tritium", 60_000, 5_000, 2)
    _market(conn, 37001, "water", 900, 50_000, 2)
    original_summary = trials.summarize
    historical_commodity = "tritium" if selected_historical else "water"
    historical = trials.TrialSummary(sessions=1, tons=100, mining_seconds=3600, refined={historical_commodity: 100})
    general = trials.TrialSummary(sessions=1, tons=100, mining_seconds=3600)

    def summary(connection, address, *args, **kwargs):
        if address == 3700 and kwargs.get("commodity") is None:
            return general
        return original_summary(connection, address, *args, **kwargs)

    def local(_conn, address, option, *_args, **_kwargs):
        if address == 3700 and option["commodity"] == historical_commodity:
            return historical, "commodity", True
        return general, "system", False

    monkeypatch.setattr(trials, "summarize", summary)
    monkeypatch.setattr(engine, "_local_summary", local)
    candidate = engine.evaluate_one(conn, 3700, "Eaux", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert candidate.best_commodity == "tritium"
    water = next(option for option in candidate.alternatives if option["commodity"] == "water")
    if selected_historical:
        assert candidate.evidence["mining_basket_receipt"]["branch"] == "historical"
    else:
        assert candidate.evidence["mining_basket_receipt"]["branch"] == "single_price"
    assert candidate.best_activity == "sell_mined_resources" and candidate.merits_per_hour_est is not None
    assert water["merits_per_hour"] is not None


def test_a_plain_target_beside_a_hotspot_takes_the_plain_rate(conn: sqlite3.Connection, settings: Settings) -> None:
    """Du samarium hors hotspot dans l'anneau d'un hotspot de platine retenu (750 t/h, tes sessions) : son débit est
    celui d'un anneau sans hotspot, pas celui du platine."""
    _hotspot_sessions(conn)
    cal = score.calibrate(conn, RULES)
    shared, reference = round(cal.hotspot_rate * RULES.score.plain_rate_share, 1), _reference_presence()
    _system(conn, 3800, "Dub", "Zemina Torval", "Exploited")
    _ring(conn, 3800, "Dub", 4, "Dub 4", [("Dub 4 A Ring", "eRingClass_Metalic")])
    repo.upsert_ring_signals(conn, 3800, "Dub", 4, "Dub 4 A Ring", {"platinum": 2}, _ago(3), "journal")
    _station(conn, 38001, 3800, "Dub Hub", "M")
    _market(conn, 38001, "platinum", 200_000, 5_000, 2)
    _market(conn, 38001, "samarium", 40_000, 5_000, 2)
    c = engine.evaluate_one(conn, 3800, "Dub", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert c.best_commodity == "platinum" and c.best_hotspot
    assert c.merit_score["tons_per_hour"]["value"] == 750.0
    samarium = next(o for o in c.alternatives if o["commodity"] == "samarium")
    expected = round(shared * min(1.0, RULES.frequency_of("samarium", "metallic") / reference), 1)
    assert _near(c, samarium, expected) and _implied(c, samarium) < 750.0 / 2
    _best_line(c)


def test_basket_estimates_each_station_using_its_own_price(conn: sqlite3.Connection, settings: Settings) -> None:
    """Tes sessions de platine mesurent le débit de chaque station qui l'achète, mais leur panier se vend au prix de la
    station de la ligne : une station voisine moins bien payée ne prend pas la valeur de la meilleure (Col 285 Sector
    FM-M d7-89, 2 481 t/h supposées à la vérification de D200)."""
    _hotspot_sessions(conn)  # trois sessions de platine à Rates 5 A Ring, 750 t/h
    _station(conn, 32001, 3200, "Rates Best", "L")
    _station(conn, 32002, 3200, "Rates Cheap", "L")
    _market(conn, 32001, "platinum", 200_000, 5_000, 2)
    _market(conn, 32002, "platinum", 150_000, 5_000, 2)
    c = engine.evaluate_one(conn, 3200, "Rates", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    best, cheap = (next(o for o in c.alternatives if o["station"] == name) for name in ("Rates Best", "Rates Cheap"))
    assert c.best_station == "Rates Best" and c.merits_per_hour_est is not None
    assert 0 < cheap["merits_per_hour"] < best["merits_per_hour"]
    assert cheap["merits_per_ton"] < best["merits_per_ton"]
    assert c.evidence["mining_basket_receipt"]["branch"] == "historical"


def test_mining_with_available_prices_and_measurements_remains_comparable(conn, settings):
    """An uncertain basket must not by itself remove a useful mining estimate."""
    _hotspot_sessions(conn)
    _station(conn, 32001, 3200, "Rates Best", "L")
    _market(conn, 32001, "platinum", 200_000, 5_000, 2)
    candidate = engine.evaluate_one(conn, 3200, "Rates", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert candidate.best_activity == "sell_mined_resources"
    assert candidate.merits_per_hour_est is not None and candidate.merits_per_hour_est > 0


def test_historical_ratio_changes_the_rate_without_removing_mining(conn, settings, monkeypatch):
    _hotspot_sessions(conn)
    _system(conn, 3700, "Eaux", "Zemina Torval", "Exploited")
    _ring(conn, 3700, "Eaux", 2, "Eaux 2", [("Eaux 2 A Ring", "eRingClass_Icy")])
    _station(conn, 37001, 3700, "Eaux Port", "M")
    _market(conn, 37001, "tritium", 60_000, 5_000, 2)
    base = score.calibrate(conn, RULES, power=settings.power)
    low = replace(base, laser_basket=(0.5, RULES.score.min_samples))
    high = replace(base, laser_basket=(0.8, RULES.score.min_samples))
    monkeypatch.setattr(score, "calibrate", lambda *_args, **_kwargs: low)
    first = engine.evaluate_one(conn, 3700, "Eaux", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    monkeypatch.setattr(score, "calibrate", lambda *_args, **_kwargs: high)
    second = engine.evaluate_one(conn, 3700, "Eaux", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert (
        first.evidence["mining_basket_receipt"]["branch"]
        == second.evidence["mining_basket_receipt"]["branch"]
        == "ratio"
    )
    assert first.best_activity == second.best_activity == "sell_mined_resources"
    assert 0 < first.merits_per_hour_est < second.merits_per_hour_est
    assert second.merits_per_hour_est / first.merits_per_hour_est == pytest.approx(0.8 / 0.5, rel=0.01)


def test_unpriced_historical_mix_stays_visible_when_ratio_is_used(conn, settings, monkeypatch):
    from emerit import sheet

    _hotspot_sessions(conn)
    _system(conn, 3700, "Eaux", "Zemina Torval", "Exploited")
    _ring(conn, 3700, "Eaux", 2, "Eaux 2", [("Eaux 2 A Ring", "eRingClass_Icy")])
    _station(conn, 37001, 3700, "Eaux Port", "M")
    _market(conn, 37001, "tritium", 60_000, 5_000, 2)
    _session(conn, 30, "Eaux 2 A Ring", "lakonminer", 100, {"bromellite": 100})
    conn.execute("UPDATE mining_sessions SET system_address=3700, star_system='Eaux' WHERE session_id=30")
    base = score.calibrate(conn, RULES, power=settings.power)
    ratio = replace(base, laser_basket=(0.8, RULES.score.min_samples))
    monkeypatch.setattr(score, "calibrate", lambda *_args, **_kwargs: ratio)
    candidate = engine.evaluate_one(conn, 3700, "Eaux", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert candidate.best_activity == "sell_mined_resources" and candidate.merits_per_hour_est is not None
    assert candidate.evidence["mining_basket_receipt"]["branch"] == "ratio"
    document = sheet.render(sheet.build(conn, candidate, NOW, settings=settings, rules=RULES), settings, RULES, NOW)
    assert "Panier historique non classé" in document and "Bromellite" in document
    assert "ratio historique" in document


def _prospected_ring(conn: sqlite3.Connection, events: int, ltd_hits: int) -> None:
    """A legacy summary of events, with diamond mentions and tritium mentions in a third of them."""
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " cycle_id, res_classes, res_drops, res_drop_list, docked, first_event_id, last_event_id)"
        " VALUES (39, 3900, 'Prospe', ?, ?, 'FSDJump', 1, '[]', 0, '[]', '[]', 39, 39)",
        (_ago(3), _ago(2)),
    )
    summary = {
        "lowtemperaturediamond": {"count": ltd_hits, "max": 30.0, "sum": 25.0 * ltd_hits},
        "tritium": {"count": events // 3, "max": 30.0, "sum": 20.0 * (events // 3)},
    }
    conn.execute(
        "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, body_id, body_name, started_at,"
        " ended_at, end_reason, duration_s, tons, refined, prospected, prospect_summary, prospectors, collectors,"
        " tons_per_hour) VALUES (39, 39, 3900, 'Prospe', 3, 'Prospe 1 A Ring', ?, ?, 'supercroisière', 300, 0, '{}', ?, ?,"
        " ?, 0, NULL)",
        (_ago(3), _ago(2.9), events, json.dumps(summary), events),
    )


def test_a_prospected_target_counts_at_its_measured_presence(conn: sqlite3.Connection, settings: Settings) -> None:
    """A legacy session summary cannot establish presence per distinct asteroid; the arithmetic remains bounded."""
    _hotspot_sessions(conn)
    cal = score.calibrate(conn, RULES)
    shared, reference = round(cal.hotspot_rate * RULES.score.plain_rate_share, 1), _reference_presence()
    _system(conn, 3900, "Prospe", "Zemina Torval", "Exploited")
    _ring(conn, 3900, "Prospe", 1, "Prospe 1", [("Prospe 1 A Ring", "eRingClass_Icy")])
    _site(conn, 3900, "Prospe", "1 A Ring", "Low")  # une prospection ne parle que d'un anneau de site
    _prospected_ring(conn, 87, 1)
    _station(conn, 39001, 3900, "Prospe Dock", "M")
    _market(conn, 39001, "lowtemperaturediamond", 400_000, 5_000, 2)
    _market(conn, 39001, "tritium", 60_000, 5_000, 2)
    c = engine.evaluate_one(conn, 3900, "Prospe", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    ltd = next(o for o in c.alternatives if o["commodity"] == "lowtemperaturediamond")
    prior = RULES.frequency_of("lowtemperaturediamond", "icy")
    weight = RULES.verification.prospect_min_asteroids
    assert ltd["prospect"] is None and ltd["measured_presence"] is None
    assert c.best_commodity == "tritium"
    assert _near(c, ltd, round(shared * prior / reference, 1)) and _implied(c, ltd) < shared / 5
    _best_line(c)
    # Arithmetic for a hypothetical qualified sample; no producer claims this legacy count is qualified.
    qualified = {"hits": 1, "asteroids": 87, "method": "laser"}
    assert engine._measured_presence(qualified, prior, weight) == round((1 + prior * weight) / (87 + weight), 4)
    # la mesure seule, ses bornes
    one = {"hits": 1, "asteroids": 3, "method": "laser"}
    assert engine._measured_presence(one, None, weight) is None  # trop peu de cailloux, aucun a priori
    assert engine._measured_presence({**one, "asteroids": 20}, None, weight) == 0.05
    assert engine._measured_presence({**one, "method": "core"}, prior, weight) is None
    assert engine._measured_presence({**one, "hits": 0}, prior, weight) is None


def test_a_ring_class_without_a_prior_is_never_counted_full(conn: sqlite3.Connection, settings: Settings) -> None:
    """Les classes rocheuse et riche en métaux, que la table communautaire décrit mal : une mesure courte (47 cailloux
    riches en métaux) vaut mieux qu'une présence inconnue, et une classe que rien ne décrit prend, au mieux, la
    présence de la classe où la méthode prend la marchandise le plus souvent."""
    assert RULES.measured_priors.rate("samarium", "metal_rich", RULES.verification.prior_min_asteroids) is None
    measured = RULES.frequency_of("samarium", "metal_rich")
    assert measured == RULES.measured_priors.rate("samarium", "metal_rich", RULES.verification.prospect_min_asteroids)
    assert measured > 0 and RULES.frequency_of("samarium", "rocky") is None
    assert RULES.frequency_of("bauxite", "rocky") == round(16 / 23, 3)
    _hotspot_sessions(conn)
    _system(conn, 4000, "Roche", "Zemina Torval", "Exploited")
    _ring(conn, 4000, "Roche", 2, "Roche 2", [("Roche 2 A Ring", "eRingClass_Rocky")])
    _station(conn, 40001, 4000, "Roche Base", "M")
    _market(conn, 40001, "samarium", 40_000, 5_000, 2)
    c = engine.evaluate_one(conn, 4000, "Roche", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    samarium = next(o for o in c.alternatives if o["commodity"] == "samarium")
    assert samarium["prior"] is None and samarium["best_presence"] == RULES.frequency_of("samarium", "metallic")


def _cracked(conn: sqlite3.Connection, moments: list[str]) -> None:
    conn.execute(
        "INSERT INTO journal_files (file_id, file_name, first_seen_at) VALUES (900, 'Journal.cores.log', ?)", (_ago(9),)
    )
    for index, moment in enumerate(moments):
        conn.execute(
            "INSERT INTO journal_events (file_id, line_no, byte_offset, timestamp, event, payload, ingested_at)"
            " VALUES (900, ?, 0, ?, 'AsteroidCracked', ?, ?)",
            (
                index,
                moment,
                json.dumps({"timestamp": moment, "event": "AsteroidCracked", "Body": "Rates 7 A Ring"}),
                moment,
            ),
        )


def test_core_mining_is_measured_by_the_sessions_that_crack_a_core(conn: sqlite3.Connection) -> None:
    """Le débit au cœur ne se lit ni sur la présence en surface (0 t/h dans les hotspots de monazite), ni sur tes
    sessions au laser : seules tes sessions qui ouvrent un cœur le mesurent, et sans elles le cœur n'a pas de score."""
    _hotspot_sessions(conn)
    cal = score.calibrate(conn, RULES)
    # ni cœur ni sol mesurés : leurs options passent après celles qui se chiffrent
    assert "core" not in cal.tons_per_hour and score.unmeasured_methods(cal, RULES) == frozenset(
        {"core", "abrasion", "subsurface", "planetary"}
    )
    blind = score.score_candidate(500_000, "core", trials.TrialSummary(), cal, RULES, hotspot=True, commodity="opal")
    assert blind.merits_per_hour is None and "au cœur" in blind.tons_per_hour.detail
    # trois sessions au cœur : un cœur ouvert dans chacune
    for index in range(3):
        _session(conn, 31 + index, "Rates 7 A Ring", "lakonminer", 90, {"opal": 60, "water": 30})
    moments = [
        str(row[0])
        for row in conn.execute("SELECT started_at FROM mining_sessions WHERE session_id >= 31 ORDER BY session_id")
    ]
    conn.execute("UPDATE mining_sessions SET tools = 'seismic_medium' WHERE session_id >= 31")
    _cracked(
        conn,
        [
            (datetime.fromisoformat(m.replace("Z", "+00:00")) + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
            for m in moments
        ],
    )
    cal = score.calibrate(conn, RULES)
    assert cal.tons_per_hour["core"] == 90.0 and cal.session_samples["core"] == 3
    assert score.unmeasured_methods(cal, RULES) == frozenset({"abrasion", "subsurface", "planetary"})
    # elles ne pèsent pas sur le débit des astéroïdes, ni sur ceux des hotspots
    assert cal.hotspot_rate == 595.0 and len(cal.hotspot_sessions) == 6
    opened = score.score_candidate(500_000, "core", trials.TrialSummary(), cal, RULES, hotspot=True, commodity="opal")
    assert opened.tons_per_hour.value == 90.0 and opened.merits_per_hour_mining is not None
    assert opened.merits_per_hour is None


def test_distinct_ports_with_the_same_name_leave_the_next_consistent_buyer(conn, settings):
    _hotspot_sessions(conn)
    _system(conn, 3200, "Rates", "Zemina Torval", "Exploited")
    for market_id, name, price in ((32001, "Same", 300_000), (32002, "Same", 290_000), (32003, "Other", 265_000)):
        _station(conn, market_id, 3200, name, "L")
        _market(conn, market_id, "platinum", price, 5000, 1)
    result = engine.evaluate_one(conn, 3200, "Rates", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert result.best_station == "Other" and result.best_commodity == "platinum"
    assert result.merit_score["merits_per_hour"] > 0
    assert all(o["merits_per_hour"] is None for o in result.alternatives if o["station"] == "Same")


def test_hourly_winner_can_come_after_six_higher_priced_sales(conn, settings):
    _hotspot_sessions(conn)
    _system(conn, 3200, "Rates", "Zemina Torval", "Exploited")
    repo.upsert_body(conn, 3200, "Rates", 4, "Rates 4", "Rocky body", "rocky", True, 850, 0.31, _ago(4), "journal")
    _session(conn, 30, "Rates 4", "carrier", 100, {"monazite": 100})
    conn.execute("UPDATE mining_sessions SET body_id=4, vehicle='mev_rhino', rigs=2 WHERE session_id=30")
    for market_id in range(32001, 32008):
        _station(conn, market_id, 3200, f"Buyer {market_id}", "L")
        _market(conn, market_id, "monazite", 500_000, 5000, 2)
    _market(conn, 32007, "platinum", 280_000, 5000, 2)
    methods = frozenset({"planetary", "laser"})

    def evaluate():
        return engine.evaluate_one(conn, 3200, "Rates", settings, RULES, now=NOW, methods=methods)

    laser = evaluate()
    assert (laser.best_method, laser.best_commodity, laser.best_station) == ("laser", "platinum", "Buyer 32007")
    receipt = laser.evidence["mining_basket_receipt"]
    assert receipt["selected"]["market_id"] == 32007 and receipt["state"] == "complete"
    assert laser.alternatives[0]["merits_per_hour"] == laser.merit_score["merits_per_hour"]
    conn.execute(
        "UPDATE mining_sessions SET tons=1400, refined=? WHERE session_id=30", (json.dumps({"monazite": 1400}),)
    )
    planetary = evaluate()
    assert (planetary.best_method, planetary.best_commodity) == ("planetary", "monazite")
    assert planetary.merit_score["merits_per_hour"] > laser.merit_score["merits_per_hour"]
    assert planetary.evidence["mining_basket_receipt"]["selected"]["method"] == "planetary"

    # Matching names alone cannot justify applying this high rate to a different body.
    conn.execute("UPDATE mining_sessions SET body_id=6 WHERE session_id=30")
    conflicted = evaluate()
    assert (conflicted.best_method, conflicted.best_commodity) == ("laser", "platinum")
    assert conflicted.merit_score["merits_per_hour"] == laser.merit_score["merits_per_hour"]


def test_a_ground_target_never_takes_your_ship_sessions(conn: sqlite3.Connection, settings: Settings) -> None:
    """Ship mining sessions give no surface mining throughput."""
    _hotspot_sessions(conn)  # six sessions au vaisseau, à Rates
    repo.upsert_body(conn, 3200, "Rates", 4, "Rates 2 a", "Rocky body", "rocky", True, 850.0, 0.31, _ago(4), "journal")
    _station(conn, 32001, 3200, "Rates Landing", "L")
    _market(conn, 32001, "bastnasite", 90_000, 3_000, 2)
    c = engine.evaluate_one(conn, 3200, "Rates", settings, RULES, now=NOW, methods=frozenset({"laser", "planetary"}))
    assert c.best_commodity == "bastnasite" and c.best_method == "planetary"
    rate = c.merit_score["tons_per_hour"]
    assert rate["value"] is None and "planétaire" in rate["detail"] and "Rhino ici" not in rate["detail"]
    assert c.merits_per_hour_est is None


# --- une quête hebdomadaire noyée dans une ligne que le jeu détaille ------------------------------------------------


def _ev(clock: str, event: str, **fields: Any) -> dict[str, Any]:
    return {"timestamp": f"2025-05-08T{clock}Z", "event": event, **fields}


def _rescue_events() -> list[dict[str, Any]]:
    """One composite quest and salvage payment is followed by a repeated breakdown."""
    total = 9_500 - 3_465
    return [
        _ev("13:00:00", "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="r1"),
        _ev("13:00:05", "LoadGame", Commander="Secret", FID="F1", Ship="Anaconda", Credits=1, Loan=0),
        _ev("13:00:06", "Powerplay", Power=ALD, Rank=40, Merits=total, TimePledged=1),
        _ev(
            "13:00:10",
            "FSDJump",
            StarSystem="Juniper",
            SystemAddress=912,
            StarPos=[0.0, 0.0, 0.0],
            ControllingPower=ALD,
            Powers=[ALD],
            PowerplayState="Fortified",
            SystemFaction={"Name": "Juniper Survey"},
        ),
        _ev(
            "13:10:00",
            "Docked",
            StationName="Sample Rescue Port",
            MarketID=9120,
            StationType="Coriolis",
            StarSystem="Juniper",
            SystemAddress=912,
            StationFaction={"Name": "Juniper Survey"},
        ),
        _ev("13:15:00", "SearchAndRescue", MarketID=9120, Name="usscargoblackbox", Count=1, Reward=32_000),
        _ev("13:15:00", "PowerplayMerits", Power=ALD, MeritsGained=3_465, TotalMerits=total + 3_465),
        _ev("13:15:00", "PowerplayMerits", Power=ALD, MeritsGained=3_300, TotalMerits=total + 3_465 + 3_300),
        _ev("13:15:00", "PowerplayMerits", Power=ALD, MeritsGained=165, TotalMerits=total + 3_465 + 3_465),
        _ev("13:15:10", "SearchAndRescue", MarketID=9120, Name="wreckagecomponents", Count=3, Reward=18_000),
        _ev("13:15:10", "PowerplayMerits", Power=ALD, MeritsGained=90, TotalMerits=total + 3_465 + 90),
        _ev("14:30:00", "Shutdown"),
    ]


def test_a_weekly_quest_detailed_after_its_line_is_set_apart(settings: Settings) -> None:
    write_journal(settings.journal_dir, "Journal.2025-05-08T130000.01.log", _rescue_events())
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, RULES)
        rows = conn.execute(
            "SELECT event, timestamp, payload, event_id FROM journal_events ORDER BY event_id"
        ).fetchall()
        lines = [row for row in rows if row["event"] in ("Powerplay", "PowerplayMerits")]
        parts = trials.merit_parts(lines)
        assert list(parts.values()) == [(3_300, 165)]
        handins = [tuple(r) for r in conn.execute("SELECT kind, merits FROM handins ORDER BY handed_at, handin_id")]
        # la quête à part, la boîte noire prend ses 165, les débris leurs 90 ; rien en renfort
        assert ("assignment", 3_300) in handins
        assert [merits for kind, merits in handins if kind == "salvage"] == [165, 90]
        start = datetime(2025, 5, 8, 12, 0, tzinfo=UTC)
        data = contribution.summarize(
            conn, RULES, power=POWER, faction=None, squad=(), start=start, end=start + timedelta(hours=3)
        )
        merits = data["totals"]["merits"]
        assert merits.get("assignment") == 3_300 and merits.get("salvage") == 165 + 90
        assert not merits.get("reinforcement")
        assert data["totals"]["total_merits"] == contribution.merits_between(conn, start, start + timedelta(hours=3))
        assert data["totals"]["total_merits"] == 3_465 + 90
    finally:
        conn.close()


def test_only_a_quest_leaves_a_detailed_line() -> None:
    """A split bounty or scan reward cannot be mistaken for a weekly quest."""
    watch = trials.AssignmentWatch(RULES)
    at = datetime(2025, 5, 12, 12, 15, 0, tzinfo=UTC)
    assert trials.assignment_part(watch, (42, 101), 143, at) == 0
    assert trials.assignment_part(watch, (234, 29), 263, at) == 0
    assert trials.assignment_part(watch, None, 3_465, at) == 0
    assert trials.assignment_part(watch, (3_300, 165), 3_465, at) == 3_300
    # une ligne entière ronde reste une affectation entière, jamais coupée
    assert trials.assignment_part(trials.AssignmentWatch(RULES), (2_400, 2_400), 4_800, at) == 0


@pytest.mark.parametrize("method, expected", [("abrasion", 18), ("subsurface", 36)])
def test_attributed_deposit_sessions_measure_only_their_own_extraction(conn, settings, method, expected):
    _hotspot_sessions(conn)
    for index, signature in enumerate(
        (
            *["abrasion_small"] * 3,
            *["subsurface_medium"] * 3,
            "laser_medium+abrasion_small",
            "unrecognised_small+abrasion_small",
            "",
            "seismic_medium",
        )
    ):
        tons = 18 if signature == "abrasion_small" else 36 if signature == "subsurface_medium" else 900
        _session(conn, 40 + index, "Rates 5 A Ring", "explorer_nx", tons, {"osmium": tons})
        conn.execute("UPDATE mining_sessions SET tools=? WHERE session_id=?", (signature, 40 + index))
    cal = score.calibrate(conn, RULES)
    assert cal.session_samples[method] == 3 and cal.tons_per_hour[method] == expected
    result = score.score_candidate(
        200000, method, trials.TrialSummary(sessions=1, tons=700, mining_seconds=3600), cal, RULES
    )
    assert result.tons_per_hour.value == expected and result.merits_per_hour_mining > 0
    assert result.merits_per_hour is None and "outillages mêlés" not in " ".join(result.notes)
    assert "core" not in cal.tons_per_hour and cal.tons_per_hour["asteroid"] == 595

    _system(conn, 4100, "Deposits", "Zemina Torval", "Exploited")
    _ring(conn, 4100, "Deposits", 21, "Deposits 2", [("Deposits 2 A Ring", "eRingClass_MetalRich")])
    _station(conn, 41001, 4100, "Research Port", "M")
    _market(conn, 41001, "osmium", 200000, 50, 2)
    c = engine.evaluate_one(
        conn, 4100, "Deposits", settings, RULES, now=NOW, methods=frozenset({"abrasion", "subsurface"})
    )
    assert {o["method"] for o in c.alternatives if o["usable"]} == {"abrasion", "subsurface"}
    assert all(o["prior"] is None and o["merits_per_hour"] is None for o in c.alternatives)


@pytest.mark.parametrize("confirmed_hotspot", [True, False])
def test_core_prefers_an_attested_ring_even_when_a_disputed_ring_has_a_res(conn, settings, confirmed_hotspot):
    _system(conn, 4200, "Targets", "Zemina Torval", "Exploited")
    for index, klass in enumerate(("eRingClass_Rocky", "eRingClass_Metalic"), 1):
        body = f"Targets {index}"
        _ring(conn, 4200, "Targets", index, body, [(body + " A Ring", klass)])
        if index == 1 or confirmed_hotspot:
            repo.upsert_ring_signals(
                conn, 4200, "Targets", 10 + index, body + " A Ring", {"rhodplumsite": 1}, _ago(1), "eddn"
            )
    _site(conn, 4200, "Targets", "1 A Ring", "High")
    _station(conn, 42001, 4200, "Research Port", "M")
    _market(conn, 42001, "rhodplumsite", 200000, 50, 2)
    c = engine.evaluate_one(conn, 4200, "Targets", settings, RULES, now=NOW, methods=frozenset({"core"}))
    assert any(o["usable"] and o["site"] == "Targets 2 A Ring" for o in c.alternatives)
