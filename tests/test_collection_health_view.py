# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Collection cards project acquired facts, never inferred acquisition or database freshness."""

from __future__ import annotations

import builtins
import copy
import gettext
import io
import socket
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from emerit import i18n, powerplay, terms
from emerit.app import frame_view

NOW = datetime(2026, 10, 27, 12, 0, tzinfo=UTC)
ENGLISH = {
    "Journaux du jeu": "Game journals",
    "Données des joueurs": "Data from players",
    "Base locale": "Local database",
    "Collectes programmées": "Scheduled collections",
    "Cette session d’Emerit": "This Emerit session",
    "Réception EDDN activée": "EDDN reception enabled",
    "Réception EDDN désactivée": "EDDN reception disabled",
    "État de réception EDDN inconnu": "EDDN reception status unknown",
    "Mode hors ligne : réception EDDN désactivée": "Offline mode: EDDN reception disabled",
    "Un autre Emerit collecte déjà : cette fenêtre ne reçoit pas EDDN": (
        "Another Emerit is already collecting: this window does not receive EDDN"
    ),
    "Aucune erreur d’écriture signalée": "No write error reported",
    "État des écritures inconnu": "Write status unknown",
    "Totaux de la base": "Database totals",
    "Événements de journal : {0}": "Journal events: {0}",
    "Systèmes avec état Powerplay : {0}": "Systems with a Powerplay state: {0}",
    "Ventes de minerai avec mérites : {0}": "Ore sales with merits: {0}",
    "Résumé daté du {0}": "Summary dated {0}",
    "Date du résumé inconnue": "Summary date unknown",
    "Cette date est celle du résumé reçu, pas celle d’une nouvelle lecture de la base.": (
        "This is the date of the received summary, not of a fresh database read."
    ),
    "La nouvelle lecture du résumé a échoué. Le dernier résumé reçu reste affiché.": (
        "The new summary could not be read. The last received summary is still shown."
    ),
    "Le résumé de la base n’a pas pu être lu.": "The database summary could not be read.",
    "Tâches automatiques activées": "Automatic tasks enabled",
    "Tâches automatiques coupées": "Automatic tasks off",
    "État des tâches automatiques inconnu": "Automatic task status unknown",
    "Tâches en cours : {0}": "Running tasks: {0}",
    "Tâches dont le dernier essai a échoué : {0}": "Tasks whose last attempt failed: {0}",
    "Tâches en retard : {0}": "Overdue tasks: {0}",
    "Tâches en pause : {0}": "Paused tasks: {0}",
    "Réglages des journaux": "Journal settings",
    "Lecture activée pour cette session": "Journal reading enabled for this session",
    "Lecture désactivée pour cette session": "Journal reading disabled for this session",
    "Dossier des journaux introuvable": "Journal folder not found",
    "Un autre Emerit collecte déjà : cette fenêtre ne lit pas les journaux": (
        "Another Emerit is already collecting: this window does not read journals"
    ),
    "État de lecture inconnu": "Journal reading status unknown",
    "Dernier événement de journal connu : {0}": "Latest known journal event: {0}",
    "Dernier événement de journal connu : date inconnue": "Latest known journal event: date unknown",
    "Cette date peut venir de cette session ou de l'historique. Elle n'indique pas une lecture récente du dossier affiché.": (
        "This date may come from this session or historical records. It does not mean the folder shown has been read recently."
    ),
    "Journaux : {0} lignes lues, {1} événements retenus": "Journals: {0} lines read, {1} events kept",
    "EDDN : {0} messages reçus, {1} gardés, {2} reconnexions": (
        "EDDN: {0} messages received, {1} kept, {2} reconnections"
    ),
    "Base : {0} écritures appliquées, {1} rejetées, {2} en attente": (
        "Database: {0} writes applied, {1} rejected, {2} pending"
    ),
    "Collecte active": "Collection active",
    "Collecte coupée": "Collection off",
    "État de la collecte inconnu": "Collection status unknown",
    "Cette fenêtre collecte": "This window is collecting",
    "Cette fenêtre ne collecte pas": "This window is not collecting",
    "Relecture des journaux nécessaire : utilise « Relire les journaux ».": (
        "Journal re-read needed: use “Re-read the journals”."
    ),
    "État de la relecture des journaux inconnu": "Journal re-read status unknown",
    "Un autre Emerit collecte": "Another Emerit is collecting",
    "Écriture impossible": "Cannot write",
    "Un problème est survenu lors de l'enregistrement. Le journal technique de l'écran Collecte donne le détail.": (
        "A problem occurred while saving. The technical log on the Collection screen gives the details."
    ),
    "Relecture des journaux nécessaire (nouveaux événements retenus) : lancée seule si cette fenêtre collecte": (
        "Journal re-read needed (newly retained events): starts automatically if this window is collecting"
    ),
    "inconnu": "unknown",
}


class Translation(gettext.NullTranslations):
    def gettext(self, message: str) -> str:
        return ENGLISH.get(message, message)


def language(code: str = "fr") -> i18n.Lang:
    return i18n.Lang(code, Translation() if code == "en" else None)


def job(name: str, **over: Any) -> dict[str, Any]:
    return {
        "name": name,
        "enabled": True,
        "network": False,
        "running": False,
        "last_status": "ok",
        "last_ok_at": "2026-10-27T10:00:00Z",
        "interval_seconds": 4 * 3600,
        "boundary_at": None,
        **over,
    }


def health(**over: Any) -> dict[str, Any]:
    return {
        "at": "2026-10-27T12:00:00Z",
        "started": True,
        "started_at": "2026-10-27T06:00:00Z",
        "collecting": True,
        "journal_enabled": True,
        "eddn_enabled": True,
        "offline": False,
        "jobs_enabled": True,
        "journal": {"reading": True, "why": None, "path": "Synthetic journals"},
        "journal_missing": False,
        "journal_choice": None,
        "other_collector": None,
        "warnings": ["Synthetic warning <&>"],
        "last_journal_at": "2024-02-03T04:05:06+01:00",
        "retention_ok": True,
        "counters": {
            "journal": {"lines": 1200, "events": 45},
            "eddn": {"received": 800, "kept": 12, "reconnects": 2},
            "writer": {"applied": 14, "failures": 0, "backlog": 3},
        },
        "jobs": [job("markets", network=True), job("rescan", running=True)],
        "write_failure": None,
        "writer_stopped": False,
        **over,
    }


def database(**over: Any) -> dict[str, Any]:
    return {
        "status": {"journal_events": 123456, "systems_with_powerplay": 7001, "mined_sales_with_merits": 8},
        "at": "2026-10-26T13:14:00Z",
        "previous": False,
        **over,
    }


def project(value: Any, *, summary: Any = None, code: str = "fr") -> dict[str, Any]:
    return frame_view.collection_health_view(value, NOW, database=summary, language=language(code))


def cards(value: dict[str, Any]) -> dict[str, dict[str, Any]]:
    assert [item["key"] for item in value["cards"]] == ["journals", "players", "database", "jobs"]
    return {item["key"]: item for item in value["cards"]}


def text(item: dict[str, Any]) -> str:
    return "\n".join([item["status"], *item["lines"]])


@pytest.mark.parametrize("code", ["fr", "en"])
def test_uncertain_discord_alert_is_visible_in_collection_even_with_jobs_disabled(code: str) -> None:
    value = health(jobs_enabled=False)
    rendered = project(value, summary=database(uncertain_discord_alerts=1), code=code)
    assert any("Discord" in warning for warning in rendered["warnings"])
    assert not any("Discord" in warning for warning in project(value, summary=database(), code=code)["warnings"])


@pytest.mark.parametrize("code", ["fr", "en"])
def test_four_complete_documents_keep_session_counts_and_database_totals_in_their_own_scope(code: str) -> None:
    french = {
        "overview": "Cette fenêtre collecte",
        "warnings": ["Synthetic warning <&>"],
        "cards": [
            {
                "key": "journals",
                "title": "Journaux du jeu",
                "status": "Lecture activée pour cette session",
                "lines": [
                    "Dernier événement de journal connu : 03/02/2024 03:05 UTC",
                    "Cette date peut venir de cette session ou de l'historique. Elle n'indique pas une lecture récente du dossier affiché.",
                    "Cette session d’Emerit",
                    "Journaux : 1\u202f200 lignes lues, 45 événements retenus",
                ],
                "action": None,
            },
            {
                "key": "players",
                "title": "Données des joueurs",
                "status": "Réception EDDN activée",
                "lines": ["Cette session d’Emerit", "EDDN : 800 messages reçus, 12 gardés, 2 reconnexions"],
                "action": None,
            },
            {
                "key": "database",
                "title": "Base locale",
                "status": "Aucune erreur d’écriture signalée",
                "lines": [
                    "Cette session d’Emerit",
                    "Base : 14 écritures appliquées, 0 rejetées, 3 en attente",
                    "Totaux de la base",
                    "Événements de journal : 123\u202f456",
                    "Systèmes avec état Powerplay : 7\u202f001",
                    "Ventes de minerai avec mérites : 8",
                    "Résumé daté du 26/10/2026 13:14 UTC",
                    "Cette date est celle du résumé reçu, pas celle d’une nouvelle lecture de la base.",
                ],
                "action": None,
            },
            {
                "key": "jobs",
                "title": "Collectes programmées",
                "status": "Tâches automatiques activées",
                "lines": [
                    "Tâches en cours : 1",
                    "Tâches dont le dernier essai a échoué : 0",
                    "Tâches en retard : 0",
                    "Tâches en pause : 0",
                ],
                "action": None,
            },
        ],
    }
    english = {
        "overview": "This window is collecting",
        "warnings": ["Synthetic warning <&>"],
        "cards": [
            {
                "key": "journals",
                "title": "Game journals",
                "status": "Journal reading enabled for this session",
                "lines": [
                    "Latest known journal event: 3 Feb 2024 03:05 UTC",
                    "This date may come from this session or historical records. It does not mean the folder shown has been read recently.",
                    "This Emerit session",
                    "Journals: 1,200 lines read, 45 events kept",
                ],
                "action": None,
            },
            {
                "key": "players",
                "title": "Data from players",
                "status": "EDDN reception enabled",
                "lines": ["This Emerit session", "EDDN: 800 messages received, 12 kept, 2 reconnections"],
                "action": None,
            },
            {
                "key": "database",
                "title": "Local database",
                "status": "No write error reported",
                "lines": [
                    "This Emerit session",
                    "Database: 14 writes applied, 0 rejected, 3 pending",
                    "Database totals",
                    "Journal events: 123,456",
                    "Systems with a Powerplay state: 7,001",
                    "Ore sales with merits: 8",
                    "Summary dated 26 Oct 2026 13:14 UTC",
                    "This is the date of the received summary, not of a fresh database read.",
                ],
                "action": None,
            },
            {
                "key": "jobs",
                "title": "Scheduled collections",
                "status": "Automatic tasks enabled",
                "lines": [
                    "Running tasks: 1",
                    "Tasks whose last attempt failed: 0",
                    "Overdue tasks: 0",
                    "Paused tasks: 0",
                ],
                "action": None,
            },
        ],
    }
    assert project(health(), summary=database(), code=code) == {"fr": french, "en": english}[code]


@pytest.mark.parametrize("value", [None, False, 0, [], "partial"])
def test_non_mapping_health_does_not_turn_missing_facts_into_enabled_or_zero(value: Any) -> None:
    result = cards(project(value))
    assert result["journals"]["status"] == "État de lecture inconnu"
    assert result["players"]["status"] == "État de réception EDDN inconnu"
    assert result["database"]["status"] == "État des écritures inconnu"
    assert result["jobs"]["status"] == "État des tâches automatiques inconnu"
    assert all(item["action"] is None for item in result.values())
    assert "Journaux : 0 lignes lues" not in text(result["journals"])
    assert "Événements de journal : 0" not in text(result["database"])


@pytest.mark.parametrize(
    ("section", "field", "card", "expected"),
    [
        ("journal", "lines", "journals", "Journaux : inconnu lignes lues, 45 événements retenus"),
        ("eddn", "received", "players", "EDDN : inconnu messages reçus, 12 gardés, 2 reconnexions"),
        ("writer", "applied", "database", "Base : inconnu écritures appliquées, 0 rejetées, 3 en attente"),
    ],
)
@pytest.mark.parametrize("invalid", [None, True, -1, 1.5, "2", [], {}])
def test_invalid_session_count_is_unknown_without_discarding_its_valid_neighbours(
    section: str, field: str, card: str, expected: str, invalid: Any
) -> None:
    received = health()
    received["counters"][section][field] = invalid
    assert expected in cards(project(received))[card]["lines"]


@pytest.mark.parametrize("invalid", [None, True, -1, 1.5, "2", [], {}])
def test_invalid_sql_total_is_unknown_without_becoming_a_write_error(invalid: Any) -> None:
    summary = database()
    summary["status"]["journal_events"] = invalid
    item = cards(project(health(), summary=summary))["database"]
    assert "Événements de journal : inconnu" in item["lines"]
    assert "Systèmes avec état Powerplay : 7\u202f001" in item["lines"]
    assert item["status"] == "Aucune erreur d’écriture signalée"


def test_received_zeroes_are_kept_for_the_session_and_the_database() -> None:
    received, summary = health(), database()
    for counters in received["counters"].values():
        counters.update(dict.fromkeys(counters, 0))
    summary["status"].update(dict.fromkeys(summary["status"], 0))
    result = cards(project(received, summary=summary))
    assert "Journaux : 0 lignes lues, 0 événements retenus" in result["journals"]["lines"]
    assert "EDDN : 0 messages reçus, 0 gardés, 0 reconnexions" in result["players"]["lines"]
    assert "Base : 0 écritures appliquées, 0 rejetées, 0 en attente" in result["database"]["lines"]
    assert "Événements de journal : 0" in result["database"]["lines"]


@pytest.mark.parametrize(
    ("over", "expected"),
    [
        ({"eddn_enabled": True}, "Réception EDDN activée"),
        ({"eddn_enabled": False}, "Réception EDDN désactivée"),
        ({"eddn_enabled": False, "offline": True}, "Mode hors ligne : réception EDDN désactivée"),
        (
            {"eddn_enabled": False, "other_collector": {"pid": 123}},
            "Un autre Emerit collecte déjà : cette fenêtre ne reçoit pas EDDN",
        ),
        ({"eddn_enabled": True, "offline": True}, "État de réception EDDN inconnu"),
        ({"eddn_enabled": "yes"}, "État de réception EDDN inconnu"),
    ],
)
def test_eddn_activation_and_received_causes_do_not_claim_a_live_connection(
    over: dict[str, Any], expected: str
) -> None:
    item = cards(project(health(**over)))["players"]
    assert item["status"] == expected
    assert item["action"] is None
    assert "connecté" not in text(item) and "récemment" not in text(item)


def test_an_incomplete_eddn_mode_does_not_silently_assume_offline_false() -> None:
    item = cards(project({"eddn_enabled": True}))["players"]
    assert item["status"] == "État de réception EDDN inconnu"


@pytest.mark.parametrize(
    ("failure", "stopped", "expected"),
    [
        (None, False, "Aucune erreur d’écriture signalée"),
        (None, None, "État des écritures inconnu"),
        (False, False, "État des écritures inconnu"),
        ({}, False, "État des écritures inconnu"),
        ({"label": "Synthetic write", "error": "PRIVATE SQL"}, False, "Écriture impossible"),
        (None, True, "Écriture impossible"),
    ],
)
def test_write_status_requires_explicit_evidence_and_never_discloses_the_raw_error(
    failure: Any, stopped: Any, expected: str
) -> None:
    item = cards(project(health(write_failure=failure, writer_stopped=stopped)))["database"]
    assert item["status"] == expected
    assert "PRIVATE SQL" not in text(item)
    assert "corruption" not in text(item) and "perte" not in text(item)
    if isinstance(failure, dict) and failure:
        assert (
            "Un problème est survenu lors de l'enregistrement. Le journal technique de l'écran Collecte donne le détail."
        ) in item["lines"]
        assert "est perdu jusqu'au prochain lancement" not in text(item)


@pytest.mark.parametrize(
    ("missing", "reading", "why", "offered"),
    [
        (True, False, "missing", True),
        (False, False, "missing", False),
        (True, True, None, False),
        (True, False, "off", False),
        (None, False, "missing", False),
    ],
)
def test_journal_settings_action_requires_the_canonical_missing_folder_cause(
    missing: Any, reading: Any, why: Any, offered: bool
) -> None:
    item = cards(project(health(journal_missing=missing, journal={"reading": reading, "why": why})))["journals"]
    if offered:
        assert item["action"] == {"key": "journal", "label": "Réglages des journaux"}
    else:
        assert item["action"] is None


@pytest.mark.parametrize("retained", [True, False, None, 0])
def test_only_an_explicit_false_retention_flag_requests_a_journal_re_read(retained: Any) -> None:
    item = cards(project(health(retention_ok=retained)))["journals"]
    assert any("Relecture des journaux nécessaire" in line for line in item["lines"]) is (retained is False)


def test_running_initial_import_replaces_the_replay_advice_in_both_views(monkeypatch) -> None:
    received = health(retention_ok=False, initial_import_active=True)
    for code, expected in (
        ("fr", "Import de l’historique des journaux en cours."),
        ("en", "Importing journal history."),
    ):
        lang = i18n.lang(code)
        card = frame_view.collection_health_view(received, NOW, language=lang)
        assert expected in cards(card)["journals"]["lines"]
        monkeypatch.setattr(frame_view, "tr", lang.tr)
        tip = frame_view.health_view(received, NOW)["tip"]
        assert expected in tip and lang.tr(frame_view.TIP_RETENTION) not in tip


def test_task_counts_keep_running_failed_overdue_and_paused_separate() -> None:
    received = health(
        offline=True,
        eddn_enabled=False,
        jobs=[
            job("running", running=True),
            job("failed", last_status="erreur", interval_seconds=None, last_ok_at=None),
            job("held", network=True, last_ok_at="2026-10-25T10:00:00Z", interval_seconds=3600),
            job("late", last_status="erreur", last_ok_at="2026-10-25T10:00:00Z", interval_seconds=3600),
            job("disabled", enabled=False),
        ],
    )
    item = cards(project(received))["jobs"]
    assert item["status"] == "Tâches automatiques activées"
    assert item["lines"] == [
        "Tâches en cours : 1",
        "Tâches dont le dernier essai a échoué : 2",
        "Tâches en retard : 1",
        "Tâches en pause : 2",
    ]
    assert item["action"] is None


@pytest.mark.parametrize("value", [None, False, {}, "jobs", [None]])
def test_unreceived_or_malformed_job_list_does_not_assert_four_zeroes(value: Any) -> None:
    item = cards(project(health(jobs=value)))["jobs"]
    assert item["lines"] == [
        "Tâches en cours : inconnu",
        "Tâches dont le dernier essai a échoué : inconnu",
        "Tâches en retard : inconnu",
        "Tâches en pause : inconnu",
    ]


def test_an_acquired_empty_job_list_really_has_four_zeroes() -> None:
    item = cards(project(health(jobs=[])))["jobs"]
    assert item["lines"] == [
        "Tâches en cours : 0",
        "Tâches dont le dernier essai a échoué : 0",
        "Tâches en retard : 0",
        "Tâches en pause : 0",
    ]


@pytest.mark.parametrize("stamp", [None, "not a date", "2026-10-26T13:14:00", True, "2026-10-28T00:00:00Z"])
def test_unknown_summary_date_does_not_borrow_the_health_or_current_date(stamp: Any) -> None:
    item = cards(project(health(), summary=database(at=stamp)))["database"]
    assert "Date du résumé inconnue" in item["lines"]
    assert not any(line.startswith("Résumé daté du ") for line in item["lines"])
    assert "Événements de journal : 123\u202f456" in item["lines"]


def test_previous_database_summary_keeps_its_own_date_and_does_not_replace_live_health() -> None:
    item = cards(project(health(), summary=database(previous=True)))["database"]
    assert "Résumé daté du 26/10/2026 13:14 UTC" in item["lines"]
    assert "Événements de journal : 123\u202f456" in item["lines"]
    assert "La nouvelle lecture du résumé a échoué. Le dernier résumé reçu reste affiché." in item["lines"]
    assert item["status"] == "Aucune erreur d’écriture signalée"
    assert "Cette date est celle du résumé reçu, pas celle d’une nouvelle lecture de la base." in item["lines"]


def test_missing_session_members_are_unknown_but_do_not_erase_known_journal_mode() -> None:
    received = health(counters={})
    result = cards(project(received))
    assert result["journals"]["status"] == "Lecture activée pour cette session"
    assert "Journaux : inconnu lignes lues, inconnu événements retenus" in result["journals"]["lines"]
    assert "EDDN : inconnu messages reçus, inconnu gardés, inconnu reconnexions" in result["players"]["lines"]
    assert "Base : inconnu écritures appliquées, inconnu rejetées, inconnu en attente" in result["database"]["lines"]


def test_missing_sql_summary_does_not_claim_a_previous_success_or_a_new_measurement() -> None:
    item = cards(project(health()))["database"]
    assert "Événements de journal : inconnu" in item["lines"]
    assert "Date du résumé inconnue" in item["lines"]
    assert not any("dernier résumé reçu reste affiché" in line for line in item["lines"])


def test_first_database_read_failure_is_explicit_without_an_invented_previous_summary() -> None:
    item = cards(project(health(), summary=database(status=None, at=None, previous=False, failed=True)))["database"]
    assert "Le résumé de la base n’a pas pu être lu." in item["lines"]
    assert "Événements de journal : inconnu" in item["lines"]
    assert "Date du résumé inconnue" in item["lines"]
    assert not any("dernier résumé reçu reste affiché" in line for line in item["lines"])
    assert item["status"] == "Aucune erreur d’écriture signalée"


def test_unknown_task_fields_do_not_turn_into_disabled_or_fresh_tasks() -> None:
    received = health(jobs=[job("incomplete")])
    del received["jobs"][0]["enabled"]
    item = cards(project(received))["jobs"]
    assert item["lines"] == [
        "Tâches en cours : 0",
        "Tâches dont le dernier essai a échoué : 0",
        "Tâches en retard : inconnu",
        "Tâches en pause : inconnu",
    ]


@pytest.mark.parametrize("interval", [-1, True, "3600"])
def test_invalid_task_interval_makes_the_overdue_count_unknown_without_changing_other_facts(interval: Any) -> None:
    item = cards(project(health(jobs=[job("bad interval", interval_seconds=interval)])))["jobs"]
    assert item["lines"] == [
        "Tâches en cours : 0",
        "Tâches dont le dernier essai a échoué : 0",
        "Tâches en retard : inconnu",
        "Tâches en pause : 0",
    ]


@pytest.mark.parametrize("stamp", ["bad date", "2026-10-27T10:00:00", "2026-10-28T00:00:00Z"])
def test_invalid_task_success_date_cannot_prove_that_a_task_is_fresh(stamp: str) -> None:
    item = cards(project(health(jobs=[job("bad date", last_ok_at=stamp)])))["jobs"]
    assert "Tâches en retard : inconnu" in item["lines"]
    assert "Tâches en pause : 0" in item["lines"]


def test_received_warnings_keep_order_and_are_not_reclassified_or_removed_by_their_prose() -> None:
    received = health(warnings=["Same warning <&>", "Same warning <&>", "Different warning"])
    assert project(received)["warnings"] == ["Same warning <&>", "Same warning <&>", "Different warning"]


def test_captured_english_journal_language_never_borrows_the_global_french_date_or_text(monkeypatch) -> None:
    french = language("fr")
    monkeypatch.setattr(i18n, "interface", lambda: french)
    monkeypatch.setattr(i18n, "_active", gettext.NullTranslations())
    received = {"journal": {"reading": True, "why": None}, "last_journal_at": "2024-02-03T04:05:06+01:00"}
    before = copy.deepcopy(received)
    assert frame_view.journal_details_view(received, language=language("en")) == {
        "status_text": "Journal reading enabled for this session",
        "known_event_text": "Latest known journal event: 3 Feb 2024 03:05 UTC",
        "known_event_note": (
            "This date may come from this session or historical records. It does not mean the folder shown has been read recently."
        ),
    }
    assert received == before and i18n.interface() is french


def test_projection_acquires_nothing_preserves_facts_and_uses_the_canonical_small_helpers(monkeypatch) -> None:
    received, summary = health(), database()
    before = copy.deepcopy((received, summary))
    selected = language("en")
    calls = {"journal": [], "state": []}
    journal_details, source_state = frame_view.journal_details_view, frame_view.source_state

    def journal(value: Any, *, language: Any = None) -> Any:
        calls["journal"].append((value, language))
        return journal_details(value, language=language)

    def state(value: Any, now: datetime, health: Any = None) -> Any:
        calls["state"].append(value)
        return source_state(value, now, health)

    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("A received-fact projection must not acquire resources or another full health view")

    class NoClock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return forbidden()

    with monkeypatch.context() as guard:
        for owner, names in (
            (builtins, ("open",)),
            (io, ("open",)),
            (Path, ("open", "stat", "glob", "rglob", "iterdir", "exists", "is_file", "is_dir")),
            (sqlite3, ("connect",)),
            (socket, ("socket", "create_connection")),
            (time, ("time", "monotonic")),
            (frame_view, ("health_view", "banners")),
            (terms, ("term", "entry", "current")),
            (i18n, ("interface",)),
        ):
            for name in names:
                guard.setattr(owner, name, forbidden)
        guard.setattr(frame_view, "datetime", NoClock)
        guard.setattr(powerplay, "datetime", NoClock)
        guard.setattr(frame_view, "journal_details_view", journal)
        guard.setattr(frame_view, "source_state", state)
        result = frame_view.collection_health_view(received, NOW, database=summary, language=selected)
    assert cards(result)["players"]["status"] == "EDDN reception enabled"
    assert len(calls["journal"]) == 1 and calls["journal"][0][1] is selected
    assert all(any(value is original for original in received["jobs"]) for value in calls["state"])
    assert len(calls["state"]) == len(received["jobs"])
    assert (received, summary) == before
