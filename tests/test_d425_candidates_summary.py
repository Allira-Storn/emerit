# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Successful ranking summaries keep their owner's captured UI language."""

from __future__ import annotations

from copy import deepcopy

import pytest

from emerit import i18n
from emerit.app import collection_jobs_view, present
from emerit.app import engine as engine_module
from emerit.app.jobs import Job
from tests.test_collection_jobs_view import NOW, job
from tests.test_ship_roles_engine import owner as owner


@pytest.mark.parametrize(
    ("total", "verified", "check", "excluded", "fr", "en"),
    [
        (
            0,
            0,
            0,
            0,
            "0 système : 0 vérifié, 0 à confirmer sur place, 0 écarté",
            "0 systems: 0 verified, 0 to check on site, 0 excluded",
        ),
        (
            1,
            1,
            0,
            0,
            "1 système : 1 vérifié, 0 à confirmer sur place, 0 écarté",
            "1 system: 1 verified, 0 to check on site, 0 excluded",
        ),
        (
            2,
            0,
            1,
            1,
            "2 systèmes : 0 vérifié, 1 à confirmer sur place, 1 écarté",
            "2 systems: 0 verified, 1 to check on site, 1 excluded",
        ),
        (
            3,
            2,
            1,
            0,
            "3 systèmes : 2 vérifiés, 1 à confirmer sur place, 0 écarté",
            "3 systems: 2 verified, 1 to check on site, 0 excluded",
        ),
        (
            3,
            0,
            1,
            2,
            "3 systèmes : 0 vérifié, 1 à confirmer sur place, 2 écartés",
            "3 systems: 0 verified, 1 to check on site, 2 excluded",
        ),
        (
            3,
            0,
            2,
            1,
            "3 systèmes : 0 vérifié, 2 à confirmer sur place, 1 écarté",
            "3 systems: 0 verified, 2 to check on site, 1 excluded",
        ),
    ],
)
@pytest.mark.parametrize("code", ["fr", "en"])
def test_plural_forms_follow_each_actual_count_and_captured_catalogue(
    monkeypatch, total, verified, check, excluded, fr, en, code
):
    lang = i18n.lang(code)
    other = i18n.lang("en" if code == "fr" else "fr")
    monkeypatch.setattr(i18n, "_active", other._catalogue)
    monkeypatch.setattr(i18n, "_language", other.code)
    counts = {"recommandable": verified, "à vérifier": check, "exclu": excluded}
    original = deepcopy(counts)
    assert engine_module._candidates_success_summary(total, counts, lang=lang) == {"fr": fr, "en": en}[code]
    assert counts == original


@pytest.mark.parametrize("code", ["fr", "en"])
def test_real_scheduler_records_success_in_the_captured_language(owner, monkeypatch, code):
    engine, _settings, _requests = owner
    captured = i18n.lang(code)
    other = i18n.lang("en" if code == "fr" else "fr")
    monkeypatch.setattr(i18n, "interface", lambda: captured)
    monkeypatch.setattr(i18n, "_active", other._catalogue)
    monkeypatch.setattr(i18n, "_language", other.code)
    monkeypatch.setattr(engine_module.candidate_engine, "now_iso", lambda: engine_module.iso_utc(engine.clock()))
    engine._job_role_context()
    monkeypatch.setattr(engine_module.candidate_engine, "generate_messages", lambda *_args, **_kwargs: [])
    published = []
    original_emit = engine._emit

    def receive(kind, payload):
        if kind == "candidates":
            published.append(deepcopy(payload))
            # The global language may differ after commit; the result's capture does not.
            monkeypatch.setattr(i18n, "_active", other._catalogue)
            monkeypatch.setattr(i18n, "_language", other.code)
        return original_emit(kind, payload)

    monkeypatch.setattr(engine, "_emit", receive)
    task = Job("candidates", "Synthetic", engine._job_candidates, requested="synthetic")
    assert engine.scheduler.run_job(task) == "ok"
    expected = {
        "fr": "0 système : 0 vérifié, 0 à confirmer sur place, 0 écarté",
        "en": "0 systems: 0 verified, 0 to check on site, 0 excluded",
    }[code]
    assert type(task.last_summary) is str and task.last_summary == expected
    assert len(published) == 1 and published[0]["total"] == 0
    assert published[0]["counts"] == {"recommandable": 0, "à vérifier": 0, "exclu": 0}
    row = engine._job_conn.execute("SELECT status, summary FROM job_runs WHERE job='candidates'").fetchone()
    assert tuple(row) == ("ok", expected)
    assert engine.ranking_still_current(engine.ranking_epoch())


@pytest.mark.parametrize("text", ["3 systèmes : ancien résumé", "foreign {0} – Δ", "RuntimeError: opaque"])
def test_old_and_unknown_summaries_remain_opaque(text):
    value = job("candidates", last_summary=text)
    before = deepcopy(value)
    lang = i18n.lang("en")
    assert present.job_row(value, NOW, lang=lang)[4] == text
    assert collection_jobs_view.job_detail(value, NOW, lang=lang)["summary"] == text
    assert value == before
