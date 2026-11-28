# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Show a consistent hourly estimate, per-tonne merits and cargo use at current prices."""

from __future__ import annotations

import json
import sqlite3

from emerit import candidates as engine
from emerit import score, sheet, terms, trials
from emerit.app import present


def _session(conn: sqlite3.Connection, session_id: int, started_at: str, refined: dict[str, int]) -> None:
    tons = sum(refined.values())
    conn.execute(
        "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, body_id, body_name,"
        " res_class, threat, started_at, ended_at, end_reason, duration_s, tons, refined, prospected,"
        " prospect_summary, prospectors, collectors, tons_per_hour) VALUES (?, 1, 4200, 'Mix', 6, 'Mix 2 A Ring',"
        " NULL, NULL, ?, ?, 'amarrage', 1800, ?, ?, 0, '{}', 0, 0, NULL)",
        (session_id, started_at, started_at, tons, json.dumps(refined)),
    )


def test_the_site_basket_follows_your_last_sessions(conn: sqlite3.Connection) -> None:
    """Tes premières sessions gardaient or et argent avec le platine ; les dernières, du platine seul : le panier
    du site suit tes `basket_sessions` dernières sessions, ta façon de raffiner d'aujourd'hui."""
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " cycle_id, res_classes, res_drops, res_drop_list, last_res_drop, docked, first_event_id, last_event_id)"
        " VALUES (1, 4200, 'Mix', '2026-09-15T10:00:00Z', '2026-09-16T23:00:00Z', 'FSDJump', 1, '[]', 0, '[]',"
        " NULL, '[]', 1, 1)"
    )
    _session(conn, 1, "2026-09-15T10:00:00Z", {"platinum": 60, "gold": 40})
    _session(conn, 2, "2026-09-15T20:00:00Z", {"platinum": 100})
    _session(conn, 3, "2026-09-16T20:00:00Z", {"platinum": 190, "osmium": 10})
    summary = trials.summarize(conn, 4200, recent=2)
    assert summary.refined == {"platinum": 350, "gold": 40, "osmium": 10}
    assert summary.recent_refined == {"platinum": 290, "osmium": 10} and summary.recent_sessions == 2
    options = [
        {"commodity": "platinum", "merits_per_ton": 120.0, "usable": True},
        {"commodity": "gold", "merits_per_ton": 30.0, "usable": True},
        {"commodity": "osmium", "merits_per_ton": 100.0, "usable": True},
    ]
    basket = engine._basket(summary, options)
    assert basket.value == round((290 * 120.0 + 10 * 100.0) / 300, 2)  # l'or de tes débuts ne compte plus
    platinum = terms.term("commodity", "platinum", short=True)
    assert basket.detail.startswith(f"panier de tes 2 dernière(s) session(s) ici : {platinum} 97%")
    everything = trials.summarize(conn, 4200)
    assert everything.recent_refined == {} and engine._basket(everything, options).value < basket.value


def test_the_candidates_table_shows_merits_per_ton() -> None:
    row = {
        "best_merits_per_ton": 104.23,
        "best_commodity": "platinum",
        "best_station": "Sample Highport",
        "merit_score": {"penalty": {"value": 1.091}},
    }
    assert present.CANDIDATE_COLUMNS[present.COLUMN_INDEX["per_ton"]] == "Mérites/t"
    assert present.per_ton_text(row) == "104" and present.per_ton_text({}) == "-"
    assert present.sort_value("per_ton", row) == 104.23 and "per_ton" in present.DESCENDING_FIRST
    cells = present.candidate_row({**row, "system_name": "Jasper"})
    assert cells[present.COLUMN_INDEX["per_ton"]] == "104" and cells[present.COLUMN_INDEX["system"]] == "Jasper"
    tip = present._per_ton_tooltip(row) or ""
    platinum = terms.term("commodity", "platinum")
    assert tip.startswith(f"{platinum} à Sample Highport : 104 mérites par tonne") and "(×1,09)" in tip


def test_the_score_qualifies_the_hold_factor_without_promising_sales() -> None:
    partial = {"demand_share": 0.531, "demand": 69, "capacity": 130}
    text = score.hold_text(partial) or ""
    assert text == "soute : Paramètres de référence du calcul : capacité retenue 130 t ; part retenue 53%."
    whole = score.hold_text({"demand_share": 1.0, "demand": 1, "capacity": 130}) or ""
    assert whole == "soute : Paramètres de référence du calcul : capacité retenue 130 t ; part retenue 100%."
    assert score.hold_text({"demand_share": None}) is None
    merit = {"merits_per_hour": 13914.0, "confidence": "C", **partial}
    rows = next(p for kind, p in sheet._score_section(merit).blocks if kind == "table").rows
    assert ["soute", "×0,53", text.removeprefix("soute : ")] in rows
    measured = {
        "merits_per_hour": 34877.1,
        "merits_per_ton": 96.3,
        "loops": 4,
        "lost_tons": 60,
        "sold_tons": 725,
        "backlog_tons": 56,
        "quay_tons": 4,
    }
    note = score.measured_text(measured) or ""
    assert note.startswith(f"mesuré ici : {score.fmt_merits(34877.1)} mérites/h sur tes 4 boucle(s), 96 mérites/t")
    assert (
        ", aux prix d'alors, avec le panier que tu minais, 60 t perdues sur 725 (soute pleine, reliquat à quai)" in note
    )
    assert "prix d'aujourd'hui" not in note and "ton débit" not in note
    section = sheet._score_section({**merit, "measured": measured})
    assert ("note", note[0].upper() + note[1:] + ".") in section.blocks
