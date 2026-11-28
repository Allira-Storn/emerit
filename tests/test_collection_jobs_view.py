# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""The task table keeps canonical documents, explicit language and technical sort identities."""

from __future__ import annotations

import builtins
import copy
import gettext
import io
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from emerit import i18n
from emerit.app import collection_jobs_view, present, track_view

NOW = datetime(2026, 10, 27, 12, tzinfo=UTC)
COLUMNS = ("Tâche", "État", "Dernière exécution", "Prochaine", "Résumé")
HELPS = (
    "Tâche automatique du moteur.",
    "État : ok, erreur (message dans le résumé), en cours, demandée, désactivée.",
    "Fin de la dernière exécution.",
    "Prochaine exécution prévue ; « maintenant » si elle est due.",
    "Résumé de la dernière exécution.",
)
EN_COLUMNS = ("Task", "State", "Last run", "Next", "Summary")
EN_HELPS = (
    "Automatic background task.",
    "Status: OK, error (see the summary), running, requested, disabled.",
    "When the last run finished.",
    "Next scheduled run; “now” if it is due.",
    "Summary of the last run.",
)
HELP_FR = (
    "Demande à Ardent les acheteurs des marchandises minables autour de la référence (prix, demandes)."
    " Toutes les 6 h, au début d'une session de jeu et quand la référence change ; jamais deux fois en moins de 30 min."
)
HELP_EN = (
    "Asks Ardent for the buyers of minable commodities around the reference system (prices, demand)."
    " Every 6 h, when a game session starts and when the reference changes; never twice within 30 min."
)
TRANSLATIONS = {
    **dict(zip(COLUMNS, EN_COLUMNS, strict=True)),
    **dict(zip(HELPS, EN_HELPS, strict=True)),
    HELP_FR: HELP_EN,
    "marchés (Ardent)": "markets (Ardent)",
    "ok": "OK",
    "erreur": "error",
    "en cours": "running",
    "désactivée": "disabled",
    "demandée ({0})": "requested ({0})",
    "jamais exécutée": "never run",
    "maintenant": "now",
    "dans {0}": "in {0}",
    "à l'instant": "just now",
    "il y a {0} min": "{0} min ago",
    "il y a {0} h": "{0} h ago",
    "il y a {0} j": "{0} d ago",
    "{0} min": "{0} min",
    "{0} h": "{0} h",
    "{0} j": "{0} d",
    "{0} j {1} h": "{0} d {1} h",
    " ; intervalle {0} h": "; interval {0} h",
    " ; intervalle {0} min": "; interval {0} min",
    " ; tâche réseau, ignorée hors ligne": "; network task, skipped while offline",
}


class Translation(gettext.NullTranslations):
    def gettext(self, message: str) -> str:
        return TRANSLATIONS.get(message, message)


def language(code: str) -> i18n.Lang:
    return i18n.Lang(code, Translation() if code == "en" else gettext.NullTranslations())


def install_global(monkeypatch: pytest.MonkeyPatch, code: str) -> i18n.Lang:
    selected = language(code)
    monkeypatch.setattr(i18n, "_active", Translation() if code == "en" else gettext.NullTranslations())
    monkeypatch.setattr(i18n, "_language", code)
    monkeypatch.setattr(i18n, "interface", lambda: selected)
    return selected


def job(name: Any = "markets", **over: Any) -> dict[str, Any]:
    return {
        "name": name,
        "label": "legacy label",
        "enabled": True,
        "running": False,
        "requested": None,
        "last_status": "erreur",
        "last_finished_at": "2026-10-27T11:30:00Z",
        "due_in_seconds": 1800,
        "interval_seconds": 21600,
        "network": True,
        "last_summary": "SYNTHETIC_SUMMARY",
        **over,
    }


@pytest.mark.parametrize("code", ["fr", "en"])
def test_explicit_documents_are_complete_in_the_captured_language_despite_the_opposite_global(monkeypatch, code):
    install_global(monkeypatch, "en" if code == "fr" else "fr")
    texts = {
        "fr": ["marchés (Ardent)", "erreur", "il y a 30 min", "dans 30 min", "SYNTHETIC_SUMMARY"],
        "en": ["markets (Ardent)", "error", "30 min ago", "in 30 min", "SYNTHETIC_SUMMARY"],
    }
    tips = {
        "fr": "marchés (Ardent) (markets) ; intervalle 6 h ; tâche réseau, ignorée hors ligne\n"
        + HELP_FR
        + "\nSYNTHETIC_SUMMARY",
        "en": "markets (Ardent) (markets); interval 6 h; network task, skipped while offline\n"
        + HELP_EN
        + "\nSYNTHETIC_SUMMARY",
    }
    stamp = datetime(2026, 10, 27, 11, 30, tzinfo=UTC).timestamp()
    assert collection_jobs_view.job_rows([job()], NOW, lang=language(code)) == [
        {
            "key": "markets",
            "cells": [
                [texts[code][0], None, tips[code]],
                [texts[code][1], None, tips[code]],
                [texts[code][2], stamp, tips[code]],
                [texts[code][3], 1800.0, tips[code]],
                [texts[code][4], None, tips[code]],
            ],
        }
    ]


@pytest.mark.parametrize("code", ["fr", "en"])
def test_optional_language_defaults_keep_the_entire_legacy_row_and_tooltip(monkeypatch, code):
    install_global(monkeypatch, code)
    expected = {
        "fr": ["marchés (Ardent)", "erreur", "il y a 30 min", "dans 30 min", "SYNTHETIC_SUMMARY"],
        "en": ["markets (Ardent)", "error", "30 min ago", "in 30 min", "SYNTHETIC_SUMMARY"],
    }
    assert present.job_row(job(), NOW) == expected[code]
    assert present.job_tooltip(job()) == (
        "legacy label (markets) ; intervalle 6 h ; tâche réseau, ignorée hors ligne\n"
        + {"fr": HELP_FR, "en": HELP_EN}[code]
        + "\nSYNTHETIC_SUMMARY"
    )


@pytest.mark.parametrize(
    ("over", "state"),
    [
        ({"running": True, "enabled": False, "requested": "RAW"}, "en cours"),
        ({"enabled": False, "requested": "RAW"}, "désactivée"),
        ({"requested": "RAW"}, "demandée (RAW)"),
        ({"last_status": None}, "?"),
        ({"last_status": None, "last_finished_at": None}, "jamais exécutée"),
    ],
)
def test_state_precedence_is_unchanged_in_the_explicit_path(over, state):
    row = collection_jobs_view.job_rows([job("custom", **over)], NOW, lang=language("fr"))[0]
    assert row["cells"][1][0] == state


def test_default_error_partition_uses_canonical_last_status_and_is_stable():
    jobs = [
        job("ordinary", last_status="ok"),
        job("failed-running", running=True),
        job("english-word", last_status="error"),
        job("failed-second"),
        job("disabled", enabled=False, last_status="ok"),
    ]
    rows = collection_jobs_view.job_rows(jobs, NOW, lang=language("en"))
    assert [row["key"] for row in rows] == ["failed-running", "failed-second", "ordinary", "english-word", "disabled"]
    assert rows[0]["cells"][1][0] == "running"


@pytest.mark.parametrize("name", [None, "", 17, "  "])
def test_bad_names_do_not_acquire_an_integer_hash_or_display_identity(name):
    row = collection_jobs_view.job_rows([job(name)], NOW, lang=language("fr"))[0]
    assert row["key"] is None and "address" not in row


def test_duplicate_and_padded_names_keep_the_received_facts_without_a_manufactured_identity():
    rows = collection_jobs_view.job_rows([job("same"), job("same"), job(" exact Name ")], NOW, lang=language("fr"))
    assert [row["key"] for row in rows] == ["same", "same", " exact Name "]
    assert len(rows) == 3 and all("address" not in row for row in rows)


def test_finished_and_due_sort_values_are_received_numbers_not_the_displayed_age_or_unknown_zero():
    jobs = [
        job("utc", last_status="ok", due_in_seconds=0),
        job("offset", last_status="ok", last_finished_at="2026-10-27T12:30:00+01:00", due_in_seconds=30.5),
        job("absent", last_status="ok", last_finished_at=None, due_in_seconds=None),
        job("invalid", last_status="ok", last_finished_at="invalid date", due_in_seconds=-5),
    ]
    rows = collection_jobs_view.job_rows(jobs, NOW, lang=language("fr"))
    assert rows[0]["cells"][2][1] == rows[1]["cells"][2][1] == datetime(2026, 10, 27, 11, 30, tzinfo=UTC).timestamp()
    assert type(rows[0]["cells"][2][1]) is float
    assert [row["cells"][3][1] for row in rows] == [0.0, 30.5, None, -5.0]
    assert rows[2]["cells"][2][:2] == ["-", None]
    assert rows[3]["cells"][2][:2] == ["?", None]
    assert rows[0]["cells"][3][0] == rows[3]["cells"][3][0] == "maintenant"


@pytest.mark.parametrize(
    ("hours", "age", "duration"),
    [(0, "just now", "0 min"), (0.999, "1 h ago", "1 h"), (47.5, "2 d ago", "2 d"), (61, "3 d ago", "2 d 13 h")],
)
def test_explicit_ages_and_waits_keep_their_original_rounding_boundaries(hours, age, duration):
    selected = language("en")
    assert present.ago_text(hours, lang=selected) == age
    assert track_view.duration(hours, lang=selected) == duration
    assert present.job_wait(1, lang=selected) == "1 min"


def test_unknown_names_raw_reasons_and_summaries_are_not_retranslated():
    received = job(
        "custom",
        label="marchés (Ardent)",
        requested="en cours",
        interval_seconds=300,
        last_summary="erreur",
        network=False,
    )
    row = collection_jobs_view.job_rows([received], NOW, lang=language("en"))[0]
    assert [cell[0] for cell in row["cells"]] == [
        "marchés (Ardent)",
        "requested (en cours)",
        "30 min ago",
        "in 30 min",
        "erreur",
    ]
    assert row["cells"][0][2] == "marchés (Ardent) (custom); interval 5 min\nerreur"


def test_projection_does_not_mutate_jobs_or_acquire_resources_or_global_language(monkeypatch):
    received = [job()]
    before = copy.deepcopy(received)
    selected = language("en")

    def forbidden(*_args, **_kwargs):
        raise AssertionError("Task rows must use only received facts and the captured language")

    with monkeypatch.context() as guard:
        for owner, names in (
            (builtins, ("open",)),
            (io, ("open",)),
            (sqlite3, ("connect",)),
            (Path, ("open", "stat", "exists", "is_file", "is_dir", "glob", "iterdir")),
            (time, ("time", "monotonic")),
            (i18n, ("interface",)),
            (present, ("tr",)),
            (track_view, ("tr",)),
        ):
            for name in names:
                guard.setattr(owner, name, forbidden)
        rows = collection_jobs_view.job_rows(received, NOW, lang=selected)
    assert received == before and rows[0]["cells"][0][0] == "markets (Ardent)"
