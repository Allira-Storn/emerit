# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Panier réel et part de boucle dans le score, effet des hotspots appris, registre prédictions, cycle courant."""

from __future__ import annotations

import json
import sqlite3
from datetime import timedelta

from emerit import candidates as engine
from emerit import contribution, score, trials
from emerit.app import present, views
from emerit.config import Settings
from emerit.powerplay import iso_utc
from emerit.storage import repo
from tests.conftest import commodity
from tests.test_candidates import NOW, RULES, _ago, _market, _res, _ring, _site, _station, _system
from tests.test_synthesis import _live
from tests.test_verdict import _twin


def _visit(conn: sqlite3.Connection, visit_id: int, address: int, system: str) -> None:
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " cycle_id, res_classes, res_drops, res_drop_list, docked, first_event_id, last_event_id)"
        " VALUES (?, ?, ?, ?, ?, 'FSDJump', 1, '[]', 0, '[]', '[]', 1, 1)",
        (visit_id, address, system, _ago(6), _ago(5)),
    )


def _session(
    conn: sqlite3.Connection,
    session_id: int,
    visit_id: int,
    address: int,
    system: str,
    ring: str,
    refined: dict,
    duration: int,
) -> None:
    conn.execute(
        "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, body_id, body_name, res_class,"
        " threat, started_at, ended_at, end_reason, duration_s, tons, refined, prospected, prospect_summary,"
        " prospectors, collectors, tons_per_hour, ship, tools) VALUES (?, ?, ?, ?, 5, ?, 'res_high', 2, ?, ?, 'saut', ?, ?, ?,"
        " 0, '{}', 0, 0, ?, 'lakonminer', 'laser_medium')",
        (
            session_id,
            visit_id,
            address,
            system,
            ring,
            _ago(5.5),
            _ago(5.0),
            duration,
            sum(refined.values()),
            json.dumps(refined),
            round(sum(refined.values()) / (duration / 3600), 1),
        ),
    )


def _sale(
    conn: sqlite3.Connection,
    sale_id: int,
    session_id: int,
    visit_id: int,
    address: int,
    system: str,
    commodity: str,
    tons: int,
    price: int,
    merits: int | None,
    loop_s: int,
) -> None:
    conn.execute(
        "INSERT INTO sales (sale_id, event_id, session_id, visit_id, sold_at, market_id, station_name, station_type,"
        " system_address, star_system, controlling_power, powerplay_state, pp_activity, commodity, tons, sell_price,"
        " total_sale, avg_price_paid, mined, merits, loop_s, rule_expects) VALUES (?, ?, ?, ?, ?, 1, 'Port', 'Coriolis',"
        " ?, ?, 'Zemina Torval', 'Exploited', 'undermining', ?, ?, ?, ?, 0, 1, ?, ?, 1)",
        (
            sale_id,
            500 + sale_id,
            session_id,
            visit_id,
            _ago(4.8),
            address,
            system,
            commodity,
            tons,
            price,
            tons * price,
            merits,
            loop_s,
        ),
    )


def test_score_uses_the_measured_basket_and_the_loop_share(conn: sqlite3.Connection, settings: Settings) -> None:
    # Loop : une boucle mesurée ailleurs (17 min de minage sur 23 min de boucle) fixe la part de boucle
    _system(conn, 2000, "Loop", "Zemina Torval", "Exploited")
    _visit(conn, 1, 2000, "Loop")
    _session(conn, 1, 1, 2000, "Loop", "Loop 1 A Ring", {"platinum": 87}, 1037)
    _sale(conn, 1, 1, 1, 2000, "Loop", "platinum", 87, 213487, 10842, 1415)
    for session_id in (2, 3):  # deux autres sessions : le débit de ton vaisseau se calcule sur trois mesures
        _session(conn, session_id, 1, 2000, "Loop", "Loop 1 A Ring", {"platinum": 100}, 1200)
    # Basket : sessions ici sans vente appariée, panier avec une composante sans ordre reçu.
    _system(conn, 2001, "Basket", "Zemina Torval", "Exploited")
    _res(conn, 2001, "res_high", "eddn", 2)
    _ring(conn, 2001, "Basket", 5, "Basket 2", [("Basket 2 A Ring", "eRingClass_Metalic")])
    _site(conn, 2001, "Basket", "2 A Ring", "High")
    _station(conn, 20011, 2001, "Basket Port", "L")
    _market(conn, 20011, "platinum", 200000, 3000, 2)
    _market(conn, 20011, "gold", 56000, 3000, 2)
    _visit(conn, 2, 2001, "Basket")
    _session(conn, 4, 2, 2001, "Basket", "Basket 2 A Ring", {"platinum": 87, "gold": 46, "indite": 29}, 1200)
    _sale(conn, 2, 4, 2, 2001, "Basket", "platinum", 87, 200000, None, 1400)  # non appariée
    calibration = score.calibrate(conn, RULES)
    assert calibration.loop_share == round(1037 / 1415, 3) and calibration.loop_samples == 1
    basket = engine.evaluate_one(conn, 2001, "Basket", settings, RULES, now=NOW)
    merit = basket.merit_score or {}
    options = {o["commodity"]: o for o in basket.alternatives if o["usable"]}
    # les mérites par tonne d'une option ne portent pas les pénalités du système ; celles de Basket ne sont pas
    # relevées : le panier les prend au niveau supposé du fichier de règles (×0,5)
    assert merit["penalty"]["value"] == 0.5
    expected = (87 * options["platinum"]["merits_per_ton"] + 46 * options["gold"]["merits_per_ton"]) / 162 * 0.5
    assert merit["merits_per_ton"]["source"] == "site" and abs(merit["merits_per_ton"]["value"] - expected) < 0.02
    detail = merit["merits_per_ton"]["detail"]
    assert detail.startswith("panier de tes 1 session(s) ici") and "Indite 18% (non valorisé dans ce calcul)" in detail
    rate = merit["tons_per_hour"]["value"]
    assert abs(merit["merits_per_hour"] - rate * merit["merits_per_ton"]["value"] * round(1037 / 1415, 3)) < 1.0
    assert basket.evidence["mining_basket_receipt"]["state"] == "partial"
    assert basket.best_activity == "sell_mined_resources" and basket.merits_per_hour_est is not None
    assert any(note.startswith("boucle : 73% du temps en minage") for note in merit["notes"])


def test_hotspot_gain_is_learned_from_your_prospecting(conn, settings):
    """Historical identity: D419 refuses learned gain while preserving the consumer's independent prior."""
    from tests.d419_observation_fixtures import journal_sessions, material, site

    rings = [(f"{number} A Ring", "eRingClass_Metalic", {"platinum": 200000}) for number in (2, 3, 4)]
    site(conn, rings=rings)
    site(conn, address=1701, name="Recipient")
    for index, (suffix, _klass, _prices) in enumerate(rings, 1):
        repo.upsert_ring_signals(conn, 1700, "Twin", index * 10 + 1, "Twin " + suffix, {"platinum": 1}, _ago(4), "eddn")
    repo.upsert_ring_signals(conn, 1701, "Recipient", 11, "Recipient 2 A Ring", {"platinum": 1}, _ago(4), "eddn")
    journal_sessions(
        conn, settings, [("Twin " + suffix, [material("platinum", 0) for _ in range(12)]) for suffix, _, _ in rings]
    )

    def independent():
        return (
            tuple(tuple(row) for row in conn.execute("SELECT * FROM sales ORDER BY sale_id")),
            tuple(
                tuple(
                    (key, row[key]) for key in row.keys() if key not in {"prospect_summary", "prospect_event_summary"}
                )
                for row in conn.execute("SELECT * FROM mining_sessions ORDER BY session_id")
            ),
        )

    before_inputs = independent()
    before = engine.evaluate_one(conn, 1701, "Recipient", settings, RULES, now=NOW)
    before_option = next(option for option in before.alternatives if option["commodity"] == "platinum")
    assert before_option["hotspot"] and before_option["prior"] > 0
    records = conn.execute(
        "SELECT event_id,payload FROM journal_events WHERE event='ProspectedAsteroid' ORDER BY event_id"
    ).fetchall()
    assert len(records) == 36
    conn.execute("BEGIN IMMEDIATE")
    for index, record in enumerate(records):
        payload = json.loads(record["payload"])
        payload["Materials"] = material("platinum", 30 if index % 12 < 9 else 0)["Materials"]
        conn.execute("UPDATE journal_events SET payload=? WHERE event_id=?", (json.dumps(payload), record["event_id"]))
    conn.execute("COMMIT")
    assert trials.rebuild(conn, settings, RULES)
    assert independent() == before_inputs  # Includes duration, tools, refined output, sales and merits.
    calibration = score.calibrate(conn, RULES)
    assert calibration.hotspot_gain == calibration.hotspot_samples == {}
    after = engine.evaluate_one(conn, 1701, "Recipient", settings, RULES, now=NOW)
    after_option = next(option for option in after.alternatives if option["commodity"] == "platinum")
    assert after_option["prior"] == before_option["prior"]
    assert after.merit_score == before.merit_score and after.merits_per_hour_est == before.merits_per_hour_est


def test_prediction_ledger_compares_loops_with_the_score_before_them(settings):
    """Historical identity: timestamps before and after a loop still do not prove a prediction timeline."""
    from emerit.app import sessions_view
    from tests.test_trials import _prepare

    conn = _prepare(settings)
    try:
        before = trials.prediction_ledger(conn, 1002)
        conn.execute("BEGIN IMMEDIATE")
        for run_id, stamp in ((80, "2026-09-14T17:00:00Z"), (81, "2026-09-14T23:00:00Z")):
            conn.execute(
                "INSERT INTO candidate_runs (run_id,generated_at,power,mode,reference_system,parameters,candidate_count) VALUES (?,?,'Test','undermining','Synthetic','{}',1)",
                (run_id, stamp),
            )
            conn.execute(
                "INSERT INTO candidates (run_id,rank,system_address,system_name,status,score,reasons,checklist,evidence) VALUES (?,1,1002,'Target','à vérifier',1,'[]','[]',?)",
                (run_id, json.dumps({"merits_per_hour_est": 1803.2 * run_id, "score_confidence": "C"})),
            )
        conn.execute("COMMIT")
        after = trials.prediction_ledger(conn, 1002)
        assert after == before and len(after) == 1
        row = after[0]
        assert row["merits"] == 400 and row["loop_s"] == 2459 and row["measured_per_hour"] == 585.6
        assert row["prediction_status"] == "timeline_unconfirmed"
        assert all(row[key] is None for key in ("predicted_per_hour", "predicted_confidence", "predicted_at", "ratio"))
        assert "prédiction indisponible" in trials.render_ledger(after)[0]
        table_row = sessions_view.tables(views.trials_view(conn, 1002))["ledger"]["rows"][0]
        assert table_row["cells"][6][0] == "-" and table_row["address"] == 1002
        assert table_row["cells"][4][1] == row["measured_per_hour"]
    finally:
        conn.close()


def test_legacy_hotspot_mentions_do_not_calibrate_event_presence(conn: sqlite3.Connection, settings: Settings) -> None:
    # Three legacy summaries do not establish covered prospecting events.
    for index in range(3):
        address, system = 2100 + index, f"Spot{index}"
        _system(conn, address, system, "Zemina Torval", "Exploited")
        _ring(conn, address, system, 5, f"{system} 2", [(f"{system} 2 A Ring", "eRingClass_Metalic")])
        repo.upsert_ring_signals(conn, address, system, 6, f"{system} 2 A Ring", {"platinum": 1}, _ago(4), "eddn")
        _visit(conn, 100 + index, address, system)
        conn.execute(
            "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, body_id, body_name,"
            " res_class, threat, started_at, ended_at, end_reason, duration_s, tons, refined, prospected,"
            " prospect_summary, prospectors, collectors, tons_per_hour, ship) VALUES (?, ?, ?, ?, 6, ?, 'res_high', 2,"
            " ?, ?, 'saut', 900, 40, '{\"platinum\": 40}', 12, ?, 8, 0, 160.0, 'lakonminer')",
            (
                20 + index,
                100 + index,
                address,
                system,
                f"{system} 2 A Ring",
                _ago(5.5),
                _ago(5.2),
                '{"platinum": {"count": 9, "max": 40.0, "sum": 300.0}}',
            ),
        )
    calibration = score.calibrate(conn, RULES)
    assert "platinum" not in calibration.hotspot_samples
    assert "platinum" not in calibration.hotspot_gain
    # A separate ring keeps its rule-based prior without a fabricated calibration.
    _twin(conn)
    twin = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW)
    platinum = next(o for o in twin.alternatives if o["commodity"] == "platinum")
    assert platinum["hotspot"]


def test_a_session_elsewhere_in_the_ring_measures_nothing_of_its_hotspot(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    """Unrefined coproducts do not establish an extraction rate for that mineral."""
    address, system = 2200, "Spot"
    _system(conn, address, system, "Zemina Torval", "Exploited")
    _ring(conn, address, system, 5, f"{system} 2", [(f"{system} 2 A Ring", "eRingClass_Metalic")])
    repo.upsert_ring_signals(conn, address, system, 6, f"{system} 2 A Ring", {"platinum": 1}, _ago(4), "eddn")
    _visit(conn, 110, address, system)
    for index, (summary, refined) in enumerate(
        (
            ('{"platinum": {"count": 9, "max": 40.0, "sum": 300.0}}', '{"platinum": 40}'),
            ('{"painite": {"count": 5, "max": 20.0, "sum": 60.0}}', '{"painite": 12}'),  # ailleurs dans l'anneau
            ("{}", '{"painite": 3}'),
        )
    ):
        conn.execute(
            "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, body_id, body_name,"
            " res_class, threat, started_at, ended_at, end_reason, duration_s, tons, refined, prospected,"
            " prospect_summary, prospectors, collectors, tons_per_hour, ship) VALUES (?, 110, ?, ?, 6, ?, 'res_high', 2,"
            " ?, ?, 'saut', 900, 40, ?, 12, ?, 8, 0, 160.0, 'lakonminer')",
            (30 + index, address, system, f"{system} 2 A Ring", _ago(5.5 - index), _ago(5.2 - index), refined, summary),
        )
    calibration = score.calibrate(conn, RULES)
    # None of these legacy summaries gives covered event evidence, including the
    # session that mentions platinum; missing mentions in the others are not zeros.
    assert "platinum" not in calibration.hotspot_samples
    assert "platinum" not in calibration.hotspot_gain


def test_prediction_ledger_preserves_measured_loops_without_an_admitted_timeline(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    _system(conn, 2200, "Ledger", "Zemina Torval", "Exploited")
    _visit(conn, 30, 2200, "Ledger")
    _session(conn, 40, 30, 2200, "Ledger", "Ledger 1 A Ring", {"platinum": 87}, 1037)
    _sale(conn, 50, 40, 30, 2200, "Ledger", "platinum", 87, 213487, 10842, 1415)
    conn.execute(
        "INSERT INTO candidate_runs (run_id, generated_at, power, mode, reference_system, parameters, candidate_count)"
        " VALUES (7, ?, 'Arissa Lavigny-Duval', 'undermining', 'Kamadhenu', '{}', 1)",
        (_ago(6),),
    )
    conn.execute(
        "INSERT INTO candidates (run_id, rank, system_address, system_name, status, score, reasons, checklist, evidence)"
        " VALUES (7, 1, 2200, 'Ledger', 'à vérifier', 213487, '[]', '[]', ?)",
        (json.dumps({"merits_per_hour_est": 1803.2, "score_confidence": "C"}),),
    )
    ledger = trials.prediction_ledger(conn, 2200)
    assert len(ledger) == 1
    row = ledger[0]
    assert row["predicted_per_hour"] is None and row["predicted_confidence"] is None
    assert row["prediction_status"] == "timeline_unconfirmed" and row["ratio"] is None
    assert abs(row["measured_per_hour"] - 10842 * 3600 / 1415) < 0.2
    line = trials.render_ledger(ledger)[0]
    assert "Ledger 1 A Ring" in line and "prédiction indisponible" in line and "×15." not in line
    view = views.trials_view(conn, 2200)
    assert "Prédictions contre réalité" in view["text"] and "html" not in view
    from emerit.app import sessions_view

    (ledger_row,) = sessions_view.tables(view)["ledger"]["rows"]
    assert ledger_row["cells"][6][0] == "-" and ledger_row["address"] == 2200


def test_cycle_play_time_reads_only_events_since_the_tick(conn):
    file_id = repo.ensure_journal_file(conn, "Journal.cycle.log")
    insert = (
        "INSERT INTO journal_events(file_id,line_no,byte_offset,timestamp,event,payload,ingested_at)"
        " VALUES(?,?,0,?,?,'{}',?)"
    )
    old = iso_utc(NOW - timedelta(days=10))
    since = iso_utc(NOW - timedelta(hours=1))
    conn.execute("BEGIN IMMEDIATE")
    conn.executemany(insert, ((file_id, line, old, "LoadGame", old) for line in range(1, 1001)))
    conn.executemany(
        insert, [(file_id, 1001, since, "LoadGame", since), (file_id, 1002, iso_utc(NOW), "Shutdown", iso_utc(NOW))]
    )
    conn.commit()
    # The full archive needs several thousand instructions even when only two events qualify.
    conn.set_progress_handler(lambda: 1, 1200)
    try:
        assert views._open_game_seconds(conn, since, NOW) == 3600
    finally:
        conn.set_progress_handler(None, 0)


def test_cycle_view_counts_merits_mining_and_open_time(conn: sqlite3.Connection, settings: Settings) -> None:
    from emerit.powerplay import cycle_id, cycle_start

    start = cycle_start(cycle_id(NOW))
    first = repo.ensure_journal_file(conn, "Journal.test.log")
    second = repo.ensure_journal_file(conn, "Journal.test2.log")
    events = [
        # cycle précédent : relevé à 1 000, puis un gain de 999 (total écrit 1 999)
        (first, start - timedelta(hours=3), "Powerplay", {"Power": "Arissa Lavigny-Duval", "Merits": 1000, "Rank": 30}),
        (first, start - timedelta(hours=2), "PowerplayMerits", {"MeritsGained": 999, "TotalMerits": 1999}),
        # ce cycle, premier processus de jeu : 2 h ouvertes ; un PowerplayMerits en double (+50, total 2 199)
        # que l'événement réel suivant contredit (+30 continue 2 149, pas 2 199)
        (first, start + timedelta(hours=1), "LoadGame", {"Ship": "lakonminer"}),
        (first, start + timedelta(hours=1, seconds=30), "Powerplay", {"Merits": 1999, "Rank": 32}),
        (first, start + timedelta(hours=1, minutes=30), "PowerplayMerits", {"MeritsGained": 100, "TotalMerits": 2099}),
        (first, start + timedelta(hours=2), "PowerplayMerits", {"MeritsGained": 50, "TotalMerits": 2149}),
        (first, start + timedelta(hours=2, seconds=1), "PowerplayMerits", {"MeritsGained": 50, "TotalMerits": 2199}),
        (first, start + timedelta(hours=2, minutes=30), "PowerplayMerits", {"MeritsGained": 30, "TotalMerits": 2179}),
        (first, start + timedelta(hours=3), "Shutdown", {}),
        # second processus, encore ouvert (pas de Shutdown) : deux chargements, compté du premier au dernier
        # événement plus 30 min, sans dépasser maintenant
        (second, start + timedelta(hours=3, minutes=30), "LoadGame", {"Ship": "lakonminer"}),
        (second, start + timedelta(hours=3, minutes=45), "LoadGame", {"Ship": "lakonminer"}),
    ]
    for index, (file_id, moment, event, payload) in enumerate(events, start=1):
        stamp = iso_utc(moment)
        conn.execute(
            "INSERT INTO journal_events (file_id, line_no, byte_offset, timestamp, event, payload, ingested_at)"
            " VALUES (?, ?, 0, ?, ?, ?, ?)",
            (file_id, index, stamp, event, json.dumps({"timestamp": stamp, "event": event, **payload}), stamp),
        )
    _system(conn, 2200, "Ledger", "Zemina Torval", "Exploited")
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " cycle_id, res_classes, res_drops, res_drop_list, last_res_drop, docked, first_event_id, last_event_id)"
        " VALUES (5, 2200, 'Ledger', ?, ?, 'FSDJump', 1, '[]', 0, '[]', NULL, '[]', 1, 1)",
        (iso_utc(start + timedelta(hours=1, minutes=30)), iso_utc(start + timedelta(hours=2))),
    )
    conn.execute(
        "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, body_id, body_name, res_class,"
        " threat, started_at, ended_at, end_reason, duration_s, tons, refined, prospected, prospect_summary,"
        " prospectors, collectors, tons_per_hour, ship) VALUES (5, 5, 2200, 'Ledger', 6, 'Ledger 1 A Ring', 'res_high',"
        " 3, ?, ?, 'amarrage', 1200, 40, '{\"platinum\": 40}', 0, '{}', 0, 2, 120.0, 'lakonminer')",
        (iso_utc(start + timedelta(hours=1, minutes=40)), iso_utc(start + timedelta(hours=2))),
    )
    conn.execute(
        "INSERT INTO sales (sale_id, event_id, session_id, visit_id, sold_at, market_id, station_name, station_type,"
        " system_address, star_system, pp_activity, commodity, tons, sell_price, total_sale, avg_price_paid, mined,"
        " merits, merits_per_ton, loop_s, mined_here, expected_merits, rule_expects) VALUES (5, 500, 5, 5, ?, NULL,"
        " 'Ledger Port', 'Coriolis', 2200, 'Ledger', 'undermining', 'platinum', 40, 200000, 8000000, 0, 1, 50, 1.25,"
        " 1500, 1, 50.0, 1)",
        (iso_utc(start + timedelta(hours=2)),),
    )
    repo.set_meta(conn, repo.POWERPLAY_RANK_META_KEY, "32")
    repo.set_meta(conn, repo.POWERPLAY_MERITS_META_KEY, "1999")
    cycle = views.cycle_view(conn, start + timedelta(hours=4))
    # +100, +50, puis un +50 écrit deux fois que le +30 suivant dément : +180 et non +230, le chiffre du Bilan et du
    # bandeau de contexte (`contribution.cycle_merits`, D175) ; le total reste celui du jeu, 2 179
    assert cycle["merits"] == 180 == contribution.cycle_merits(conn, start + timedelta(hours=4))
    assert cycle["total_merits"] == 2179
    assert cycle["play_seconds"] == 2 * 3600 + 30 * 60 and cycle["rank"] == 32
    assert cycle["mined_merits"] == 50 and cycle["sold_tons"] == 40 and cycle["mining_seconds"] == 1200
    assert cycle["mining_sessions"] == 1 and cycle["loop_seconds"] == 1500 and cycle["loop_merits_per_hour"] == 120.0
    assert views.merits_at(conn, iso_utc(start - timedelta(hours=1))) == 1999
    assert (
        views.merits_at(conn, iso_utc(start - timedelta(hours=4))) == 1000
    )  # avant tout relevé : le premier moins les gains
    assert views._merit_chain([(10, None), (5, None)], 100) == 115  # sans total écrit : somme brute
    assert views._merit_chain([(10, 110), (10, 120), (7, 117)], 100) == 117  # doublon contredit par la suite
    assert views._merit_chain([(10, 130)], 100) == 110  # chaîne impossible : somme brute
    _twin(conn)
    twin = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW)
    guide = {"candidate": twin.as_row(), "system_address": 1700, "sale_plan": None, "cycle": cycle}
    doc = present.synthesis(guide, _live(hold={}, cargo_count=10), RULES)
    labels = dict(doc.facts)
    # sans effet connu pour ces mérites (aucun saut relevé), aucun point de sape : jamais tous les mérites du cycle
    # divisés par le taux de la sape (I10)
    assert labels["Cycle"] == (
        f"cycle {cycle['cycle']} : +180 mérites depuis le jeudi 07:00 UTC, dont 50 par le minerai (40 t vendues) ;"
        " rang 32, ≈ 2 179 mérites"
    )
    # le compteur d'un système ne reçoit pas les mérites mais les mérites divisés par 4,6 (mesuré)
    assert RULES.control_points(180) == 39 and RULES.merits_per_control_point == 4.6
    assert labels["Temps"] == (
        "minage 20 min sur 1 session(s), de la session à la vente 25 min (120 mérites/h) ; jeu ouvert 2 h 30 depuis"
        " le début du cycle, pauses comprises"
    )
    assert commodity("platinum") in doc.facts[0].value
    assert present.cycle_facts({}) == [] and present.cycle_facts(None) == []
