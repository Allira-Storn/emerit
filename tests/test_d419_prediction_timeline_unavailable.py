# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Historical prediction is unavailable until a trustworthy publication timeline exists."""

import json

import pytest

from emerit import i18n, sheet, trials
from emerit.app import sessions_view, views
from tests.test_trials import _prepare


@pytest.mark.parametrize("ranking_stamp", [None, "2026-09-14T17:00:00Z", "2026-09-14T23:00:00Z"])
def test_real_observed_loop_does_not_consult_rankings_without_admitted_timeline(settings, ranking_stamp):
    conn = _prepare(settings)
    try:
        if ranking_stamp is not None:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO candidate_runs (run_id,generated_at,power,mode,reference_system,parameters,candidate_count)"
                " VALUES (88,?,'Test','undermining','Synthetic','{}',1)",
                (ranking_stamp,),
            )
            conn.execute(
                "INSERT INTO candidates (run_id,rank,system_address,system_name,status,score,reasons,checklist,evidence)"
                " VALUES (88,1,1002,'Target','à vérifier',1,'[]','[]',?)",
                (json.dumps({"merits_per_hour_est": 123456, "score_confidence": "C"}),),
            )
            conn.execute("COMMIT")
        sql = []
        conn.set_trace_callback(sql.append)
        rows = trials.prediction_ledger(conn, 1002)
        conn.set_trace_callback(None)
        assert len(rows) == 1
        row = rows[0]
        assert row["prediction_status"] == "timeline_unconfirmed"
        assert all(row[key] is None for key in ("predicted_per_hour", "predicted_confidence", "predicted_at", "ratio"))
        assert row["merits"] == 400 and row["loop_s"] == 2459 and row["measured_per_hour"] == 585.6
        assert not any("candidate_runs" in statement.lower() or "candidates" in statement.lower() for statement in sql)
        assert trials.prediction_ledger(conn, 9999) == []
        line = trials.render_ledger(rows)[0]
        assert "prédiction indisponible" in line and "aucune" not in line and "586" in line and "400" in line
        view = views.trials_view(conn, 1002)
        assert view["ledger"] == rows
    finally:
        conn.close()


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_all_views_hide_unadmitted_legacy_prediction_and_preserve_observed_values(ui):
    language = i18n.lang(ui, strict=True)
    row = {
        "session_id": 7,
        "system_address": 1002,
        "star_system": "Target",
        "body_name": "Target 2 A Ring",
        "started_at": "2026-09-14T18:10:00Z",
        "loop_s": 3600,
        "duration_s": 1800,
        "merits": 400,
        "measured_per_hour": 400.0,
        "mining_per_hour": 800.0,
        "mined_share": 0.5,
        "predicted_per_hour": 123456.0,
        "predicted_confidence": "C",
        "predicted_at": "2026-09-14T17:00:00Z",
        "ratio": 0.3,
    }
    expected = "Indisponible" if ui == "fr" else "Unavailable"
    line = sheet._ledger_row(row, "Target", lang=language)
    assert line[2] == expected and line[5] == "-"
    assert "400" in line[3] and "800" in line[4]
    section = sheet._trials_section({"ledger": [row]}, "Target", lang=language)
    text = sheet.render_text(sheet.Document("Target", "", [], [section]))
    assert expected in text and "123456" not in text and "aucune avant" not in text
    assert ("chronologie des prédictions non confirmée" if ui == "fr" else "prediction timeline not confirmed") in text
    table = sessions_view.tables({"ledger": [row]}, lang=language)["ledger"]
    cells = table["rows"][0]["cells"]
    assert cells[3] == [expected, None, None] and cells[6] == ["-", None, None]
    assert cells[4][1] == 400.0 and cells[5][1] == 800.0
    assert "123456" not in trials.render_ledger([row])[0]
