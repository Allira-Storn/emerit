# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Journal details project only acquired facts, with in-memory interface translations."""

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
from types import MappingProxyType
from typing import Any

import pytest

from emerit import i18n, powerplay
from emerit.app import frame_view
from emerit.net import HttpClient

ENGLISH = {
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
}
NOTE = {
    "fr": "Cette date peut venir de cette session ou de l'historique. Elle n'indique pas une lecture récente du dossier affiché.",
    "en": "This date may come from this session or historical records. It does not mean the folder shown has been read recently.",
}
UNKNOWN_DATE = {
    "fr": "Dernier événement de journal connu : date inconnue",
    "en": "Latest known journal event: date unknown",
}
UNKNOWN_MODE = {"fr": "État de lecture inconnu", "en": "Journal reading status unknown"}


@pytest.fixture(params=("fr", "en"))
def language(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """Use actual Lang formatting without reading any installed catalogue."""
    code = request.param

    class Translation(gettext.NullTranslations):
        def gettext(self, message: str) -> str:
            return ENGLISH.get(message, message) if code == "en" else message

    catalogue = Translation()
    chosen = i18n.Lang(code, catalogue)
    monkeypatch.setattr(i18n, "_active", catalogue)
    monkeypatch.setattr(i18n, "_language", code)
    monkeypatch.setattr(i18n, "interface", lambda: chosen)
    return code


def project(health: Any, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Forbid resource acquisition and real clocks only during the pure call."""
    attempts: list[str] = []

    def forbidden(*_args: Any, **_kwargs: Any) -> None:
        attempts.append("resource or clock acquisition")
        raise AssertionError("The journal details projection must not acquire resources")

    class NoClock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            forbidden()

        @classmethod
        def today(cls) -> datetime:
            forbidden()

    with monkeypatch.context() as guard:
        for owner, names in (
            (builtins, ("open",)),
            (io, ("open",)),
            (Path, ("open", "stat", "glob", "rglob", "iterdir", "exists", "is_file", "is_dir")),
            (sqlite3, ("connect",)),
            (HttpClient, ("request",)),
            (socket, ("socket", "create_connection")),
            (time, ("time", "monotonic")),
            (frame_view, ("health_view", "banners")),
        ):
            for name in names:
                guard.setattr(owner, name, forbidden)
        guard.setattr(frame_view, "datetime", NoClock)
        guard.setattr(powerplay, "datetime", NoClock)
        result = frame_view.journal_details_view(health)
    assert attempts == []
    return result


@pytest.mark.parametrize(
    ("journal", "fr", "en"),
    [
        (
            {"reading": True, "why": None},
            "Lecture activée pour cette session",
            "Journal reading enabled for this session",
        ),
        (
            {"reading": False, "why": "off"},
            "Lecture désactivée pour cette session",
            "Journal reading disabled for this session",
        ),
        ({"reading": False, "why": "missing"}, "Dossier des journaux introuvable", "Journal folder not found"),
        (
            {"reading": False, "why": "other"},
            "Un autre Emerit collecte déjà : cette fenêtre ne lit pas les journaux",
            "Another Emerit is already collecting: this window does not read journals",
        ),
        (None, "État de lecture inconnu", "Journal reading status unknown"),
    ],
    ids=("enabled", "disabled", "missing", "other", "unknown"),
)
@pytest.mark.parametrize("known", (False, True), ids=("unknown-date", "historical-date"))
def test_reading_mode_and_known_historical_date_are_independent(
    language: str,
    monkeypatch: pytest.MonkeyPatch,
    journal: Any,
    fr: str,
    en: str,
    known: bool,
) -> None:
    health = {"journal": journal, "last_journal_at": "2025-09-14T21:34:39+02:00" if known else None}
    assert project(health, monkeypatch) == {
        "status_text": fr if language == "fr" else en,
        "known_event_text": (
            "Dernier événement de journal connu : 14/09/2025 19:34 UTC"
            if language == "fr"
            else "Latest known journal event: 14 Sep 2025 19:34 UTC"
        )
        if known
        else UNKNOWN_DATE[language],
        "known_event_note": NOTE[language],
    }


@pytest.mark.parametrize(
    "journal",
    [
        {},
        False,
        [],
        "reading",
        {"reading": True},
        {"why": None},
        {"reading": 1, "why": None},
        {"reading": 0, "why": "off"},
        {"reading": "true", "why": None},
        {"reading": True, "why": "off"},
        {"reading": False, "why": None},
        {"reading": False, "why": []},
        {"reading": False, "why": "unknown"},
    ],
    ids=(
        "empty",
        "bool",
        "list",
        "text",
        "no-reason",
        "no-reading",
        "int-true",
        "int-false",
        "text-true",
        "contradictory",
        "null-reason",
        "list-reason",
        "unknown-reason",
    ),
)
def test_invalid_journal_mode_never_becomes_enabled_or_hides_a_valid_date(
    language: str, monkeypatch: pytest.MonkeyPatch, journal: Any
) -> None:
    result = project({"journal": journal, "last_journal_at": "2025-09-14T19:34:00Z"}, monkeypatch)
    assert result == {
        "status_text": UNKNOWN_MODE[language],
        "known_event_text": (
            "Dernier événement de journal connu : 14/09/2025 19:34 UTC"
            if language == "fr"
            else "Latest known journal event: 14 Sep 2025 19:34 UTC"
        ),
        "known_event_note": NOTE[language],
    }


@pytest.mark.parametrize(
    "stamp",
    [
        None,
        "",
        "   ",
        "not-a-date",
        "2026-02-30T12:00:00Z",
        0,
        1,
        True,
        False,
        1.5,
        b"2026-10-23T12:00:00Z",
        datetime(2026, 10, 23, 12, tzinfo=UTC),
        [],
        {},
    ],
    ids=(
        "none",
        "empty",
        "blank",
        "text",
        "invalid-day",
        "zero",
        "one",
        "true",
        "false",
        "float",
        "bytes",
        "datetime",
        "list",
        "mapping",
    ),
)
def test_missing_or_invalid_date_is_unknown_without_changing_a_valid_mode(
    language: str, monkeypatch: pytest.MonkeyPatch, stamp: Any
) -> None:
    assert project({"journal": {"reading": True, "why": None}, "last_journal_at": stamp}, monkeypatch) == {
        "status_text": "Lecture activée pour cette session"
        if language == "fr"
        else "Journal reading enabled for this session",
        "known_event_text": UNKNOWN_DATE[language],
        "known_event_note": NOTE[language],
    }


@pytest.mark.parametrize(
    ("stamp", "fr", "en"),
    [
        ("2026-01-01T00:04:05+02:00", "31/12/2025 22:04 UTC", "31 Dec 2025 22:04 UTC"),
        ("2026-10-23T01:09:59.999Z", "23/10/2026 01:09 UTC", "23 Oct 2026 01:09 UTC"),
        ("2026-10-23T01:09:00", "23/10/2026 01:09 UTC", "23 Oct 2026 01:09 UTC"),
    ],
    ids=("offset-year-boundary", "fractional-seconds", "naive-utc"),
)
def test_absolute_date_uses_utc_year_and_interface_date_format(
    language: str, monkeypatch: pytest.MonkeyPatch, stamp: str, fr: str, en: str
) -> None:
    result = project({"journal": None, "last_journal_at": stamp}, monkeypatch)
    assert result["status_text"] == UNKNOWN_MODE[language]
    assert result["known_event_text"] == (
        "Dernier événement de journal connu : " + fr if language == "fr" else "Latest known journal event: " + en
    )
    assert result["known_event_note"] == NOTE[language]


@pytest.mark.parametrize("health", (None, False, 0, [], "health"), ids=("none", "false", "zero", "list", "text"))
def test_absent_or_foreign_snapshot_has_explicit_unknown_texts(
    language: str, monkeypatch: pytest.MonkeyPatch, health: Any
) -> None:
    assert project(health, monkeypatch) == {
        "status_text": UNKNOWN_MODE[language],
        "known_event_text": UNKNOWN_DATE[language],
        "known_event_note": NOTE[language],
    }


def test_projection_does_not_mutate_the_acquired_snapshot_or_read_other_facts(
    language: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    health = {
        "journal": {"reading": False, "why": "off", "path": "Synthetic <&é>"},
        "last_journal_at": "2025-09-14T19:34:00Z",
        "journal_choice": "Pending synthetic choice",
        "counters": {"journal": {"lines": 99, "events": 5}},
    }
    before = copy.deepcopy(health)
    result = project(MappingProxyType(health), monkeypatch)
    assert health == before
    assert set(result) == {"status_text", "known_event_text", "known_event_note"}
    assert result["status_text"] == (
        "Lecture désactivée pour cette session" if language == "fr" else "Journal reading disabled for this session"
    )
    assert "Synthetic" not in " ".join(result.values()) and "99" not in " ".join(result.values())
