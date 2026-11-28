# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""A selected task is a received document, not an inferred schedule or a new acquisition."""

from __future__ import annotations

import builtins
import copy
import gettext
import io
import sqlite3

import pytest

from emerit import i18n
from emerit.app import collection_jobs_view
from tests import test_collection_jobs_view as table_cases

NOW = table_cases.NOW
CANDIDATES_FR = (
    "Au démarrage, Emerit recalcule le classement avec les données locales de cette session, même si tes "
    "vaisseaux n’ont pas changé. Si le dernier classement enregistré est consultable, l’écran Destinations "
    "l’affiche avec sa date. Les passages suivants tiennent compte de l’intervalle prévu et des nouvelles "
    "données des journaux et de la collecte."
)
CANDIDATES_EN = (
    "At startup, Emerit recalculates the ranking using local data for this session, even if your ships are "
    "unchanged. When the last saved ranking is available, the Destinations screen shows it with its date. "
    "Later runs follow the configured interval and respond to new journal and collection data."
)
RESCAN_FR = (
    "Relit tous les journaux pour compléter les événements retenus, sans rejouer les observations."
    " Automatique quand une nouvelle version en retient de nouveaux."
)
RESCAN_EN = (
    "Re-reads every journal to complete the retained events, without replaying observations."
    " Automatic when a new version retains new ones."
)
NOTE_FR = "L’intervalle et le délai minimal sont des valeurs configurées. Le délai de reprise après erreur peut être différent."
NOTE_EN = "The interval and minimum gap are configured values. The retry delay after an error may differ."
TRANSLATIONS = {
    **table_cases.TRANSLATIONS,
    "Détail de la tâche": "Task details",
    "Sélectionne une tâche pour voir son détail.": "Select a task to see its details.",
    "classement des destinations": "destination ranking",
    "relecture des journaux": "journal re-read",
    CANDIDATES_FR: CANDIDATES_EN,
    RESCAN_FR: RESCAN_EN,
    "Intervalle configuré": "Configured interval",
    "Délai minimal configuré": "Configured minimum gap",
    "{0} s": "{0} s",
    NOTE_FR: NOTE_EN,
}


class Translation(gettext.NullTranslations):
    def gettext(self, message):
        return TRANSLATIONS.get(message, message)


def language(code):
    return i18n.Lang(code, Translation() if code == "en" else gettext.NullTranslations())


def job(name="candidates", **changes):
    return {
        "name": name,
        "label": "RAW_LABEL",
        "enabled": True,
        "running": False,
        "requested": None,
        "network": False,
        "last_status": "erreur",
        "last_finished_at": "2026-10-27T11:30:00Z" if name == "candidates" else "2026-10-27T11:45:00Z",
        "due_in_seconds": 1800 if name == "candidates" else 120,
        "interval_seconds": 1800 if name == "candidates" else None,
        "min_gap_seconds": 60 if name == "candidates" else 0,
        "last_summary": "RAW_CANDIDATES_ERROR" if name == "candidates" else "RAW_RESCAN_ERROR",
        **changes,
    }


def expected(code, name="candidates"):
    english, candidates = code == "en", name == "candidates"
    return {
        "title": "Task details" if english else "Détail de la tâche",
        "name": ("destination ranking" if english else "classement des destinations")
        if candidates
        else ("journal re-read" if english else "relecture des journaux"),
        "description": (CANDIDATES_EN if english else CANDIDATES_FR)
        if candidates
        else (RESCAN_EN if english else RESCAN_FR),
        "fields": [
            ["State" if english else "État", "error" if english else "erreur"],
            [
                "Last run" if english else "Dernière exécution",
                ("30 min ago" if english else "il y a 30 min")
                if candidates
                else ("15 min ago" if english else "il y a 15 min"),
            ],
            [
                "Next" if english else "Prochaine",
                ("in 30 min" if english else "dans 30 min")
                if candidates
                else ("in 2 min" if english else "dans 2 min"),
            ],
            ["Configured interval" if english else "Intervalle configuré", "30 min" if candidates else "?"],
            ["Configured minimum gap" if english else "Délai minimal configuré", "1 min" if candidates else "0 s"],
        ],
        "summary_label": "Summary" if english else "Résumé",
        "summary": "RAW_CANDIDATES_ERROR" if candidates else "RAW_RESCAN_ERROR",
        "note": NOTE_EN if english else NOTE_FR,
        "empty": "",
    }


@pytest.mark.parametrize("code", ["fr", "en"])
@pytest.mark.parametrize("name", ["candidates", "rescan"])
def test_entire_document_uses_received_language_and_literal_task_facts(monkeypatch, code, name):
    table_cases.install_global(monkeypatch, "fr" if code == "en" else "en")
    received = job(name)
    before = copy.deepcopy(received)
    assert collection_jobs_view.job_detail(received, NOW, lang=language(code)) == expected(code, name)
    assert received == before


@pytest.mark.parametrize("code", ["fr", "en"])
def test_empty_document_does_not_choose_a_task_or_fabricate_fields(code):
    assert collection_jobs_view.job_detail(None, NOW, lang=language(code)) == {
        "title": "Task details" if code == "en" else "Détail de la tâche",
        "name": "",
        "description": "",
        "fields": [],
        "summary_label": "",
        "summary": "",
        "note": "",
        "empty": "Select a task to see its details." if code == "en" else "Sélectionne une tâche pour voir son détail.",
    }


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (0, "0 s"),
        (30, "30 s"),
        (90, "90 s"),
        (3600, "1 h"),
        (5400, "90 min"),
        (86400, "24 h"),
        (None, "?"),
        (False, "?"),
        (True, "?"),
        (-1, "?"),
        (float("nan"), "?"),
        (float("inf"), "?"),
        ("30", "?"),
        ({"seconds": 30}, "?"),
    ],
)
def test_configured_durations_keep_exact_values_without_the_wait_minimum(value, text):
    view = collection_jobs_view.job_detail(job(interval_seconds=value, min_gap_seconds=value), NOW, lang=language("en"))
    assert view["fields"][3:] == [["Configured interval", text], ["Configured minimum gap", text]]
    assert view["fields"][2] == ["Next", "in 30 min"]
    assert view["note"] == NOTE_EN


def test_missing_durations_and_absent_due_do_not_imply_zero_or_an_on_demand_schedule():
    received = job(due_in_seconds=None)
    received.pop("interval_seconds")
    received.pop("min_gap_seconds")
    view = collection_jobs_view.job_detail(received, NOW, lang=language("fr"))
    assert view["fields"][2:] == [["Prochaine", "?"], ["Intervalle configuré", "?"], ["Délai minimal configuré", "?"]]
    assert "à la demande" not in str(view)


def test_unknown_task_summary_and_requested_reason_remain_raw_data():
    raw = job("unknown-key", label="RAW <name>&", requested="RAW_REASON", last_summary="RAW <summary>&\n" * 40)
    view = collection_jobs_view.job_detail(raw, NOW, lang=language("en"))
    assert view["name"] == "RAW <name>&" and view["description"] == ""
    assert view["fields"][0] == ["State", "requested (RAW_REASON)"]
    assert view["summary"] == raw["last_summary"]


def test_pure_document_does_not_read_files_sql_or_the_wall_clock(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("The detail must use only its received job, time and language")

    monkeypatch.setattr(builtins, "open", forbidden)
    monkeypatch.setattr(io, "open", forbidden)
    monkeypatch.setattr(sqlite3, "connect", forbidden)
    received = job(last_finished_at="2026-10-27T11:30:00Z", last_ok_at="1999-01-01T00:00:00Z")
    assert collection_jobs_view.job_detail(received, NOW, lang=language("fr")) == expected("fr")


@pytest.mark.parametrize("code,text", [("fr", "1,5 s"), ("en", "1.5 s")])
def test_fractional_configured_seconds_are_not_rounded_to_a_waiting_minute(code, text):
    view = collection_jobs_view.job_detail(job(interval_seconds=1.5), NOW, lang=language(code))
    assert view["fields"][3][1] == text


@pytest.mark.parametrize("changes", [{"running": None}, {"enabled": None}, {"last_status": None}])
def test_partial_state_is_unknown_instead_of_disabled_or_never_run(changes):
    view = collection_jobs_view.job_detail(job(**changes), NOW, lang=language("en"))
    assert view["fields"][0] == ["State", "?"]
