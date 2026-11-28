# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Whole local-copy payloads use received facts and a bounded lexical path mask."""

from __future__ import annotations

import builtins
import io
import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from emerit import i18n
from emerit.app import collection_log as feature
from tests import test_collection_log as reader_cases

MANUAL = json.loads((Path(__file__).parent / "fixtures" / "collection_log_copy.json").read_text(encoding="utf-8"))
COPY_TRANSLATIONS = {
    "Extrait reçu : toutes les lignes.": "Received excerpt: all lines.",
    "Extrait reçu : erreurs seulement.": "Received excerpt: errors only.",
    "Les chemins absolus reconnus sont masqués. D’autres informations personnelles peuvent rester. "
    "Vérifie l’aperçu avant de copier.": (
        "Recognised absolute paths are masked. Other personal information may remain. Check the preview before copying."
    ),
    "La copie utilise uniquement le presse-papiers. Rien n’est envoyé.": (
        "The copy goes only to the clipboard. Nothing is sent."
    ),
    "[chemin masqué]": "[path masked]",
}


class Translation(reader_cases.Translation):
    def gettext(self, message):
        return COPY_TRANSLATIONS.get(message, super().gettext(message))


def language(code):
    return i18n.Lang(code, Translation())


@pytest.mark.parametrize("code", ["fr", "en"])
@pytest.mark.parametrize("case", MANUAL["mask_cases"], ids=lambda case: case["id"])
def test_whole_path_mask_matches_the_independent_literal_corpus(case, code):
    assert feature.mask_absolute_paths(case["input"], marker=MANUAL[f"marker_{code}"]) == case[f"expected_{code}"]


def test_an_absolute_drive_root_precedes_an_ambiguous_one_letter_uri_scheme():
    assert (
        feature.mask_absolute_paths(
            'path="C://Users/SyntheticPilot/private.log" url=https://example.invalid/api/log',
            marker="[path masked]",
        )
        == 'path="[path masked]" url=https://example.invalid/api/log'
    )


@pytest.mark.parametrize("case", MANUAL["payload_cases"], ids=lambda case: case["id"])
def test_entire_copy_payload_matches_the_manual_language_filter_and_previous_oracle(case, monkeypatch):
    monkeypatch.setattr(i18n, "interface", lambda: language("fr" if case["lang"] == "en" else "en"))
    fragment = feature.LogFragment(case["input"], case["fragment_state"], case["truncated"], None)
    assert (
        feature.log_copy_text(
            fragment,
            errors_only=case["errors_only"],
            lang=language(case["lang"]),
            read_state=case["read_state"],
            previous=case["previous"],
            received_at=datetime.fromisoformat(case["received_at"]),
        )
        == case["expected"]
    )
    assert fragment.text == case["input"] and fragment.path is None


@pytest.mark.parametrize(
    "fragment",
    [
        None,
        "RAW legacy",
        {"text": "", "state": "ok"},
        feature.LogFragment("", "missing", False, None),
        feature.LogFragment("", "unreadable", False, None),
        feature.LogFragment("", "legacyunknown", False, None),
        feature.LogFragment("", "unknown", False, None),
        feature.LogFragment(None, "ok", False, None),
        feature.LogFragment(["RAW"], "ok", False, None),
        feature.LogFragment("", "ok", 1, None),
    ],
    ids=[
        "none",
        "legacy",
        "mapping",
        "missing",
        "unreadable",
        "legacyunknown",
        "unknown",
        "null-text",
        "list-text",
        "flag",
    ],
)
def test_unreceived_or_malformed_sources_cannot_become_a_successfully_empty_copy(fragment):
    assert feature.log_copy_text(fragment, errors_only=False, lang=language("fr")) is None


@pytest.mark.parametrize(
    "options",
    [
        {"previous": True},
        {"previous": True, "read_state": "ok"},
        {"previous": True, "read_state": "unknown"},
        {"read_state": "unreadable"},
        {"read_state": {}},
        {"previous": 1},
        {"errors_only": 0},
        {"lang": None},
    ],
    ids=[
        "previous-no-cause",
        "previous-ok",
        "previous-unknown",
        "current-failed",
        "state-shape",
        "previous-int",
        "filter-int",
        "language",
    ],
)
def test_inconsistent_qualifications_and_implicit_filter_shapes_are_refused(options):
    arguments = {"errors_only": False, "lang": language("fr")} | options
    assert feature.log_copy_text(feature.LogFragment("", "ok", False, None), **arguments) is None


@pytest.mark.parametrize("cause", ["missing", "unreadable", "not_read"])
def test_a_retained_readable_excerpt_keeps_its_own_date_and_the_actual_later_cause(cause):
    wanted = {
        "missing": "Technical log not found.",
        "unreadable": "Could not read the technical log.",
        "not_read": "No new excerpt received.",
    }[cause]
    assert feature.log_copy_text(
        feature.LogFragment("Synthetic technical line", "ok", False, None),
        errors_only=False,
        lang=language("en"),
        read_state=cause,
        previous=True,
        received_at=datetime.fromisoformat("2026-10-28T14:00:00+00:00"),
    ) == (
        "Received excerpt: all lines.\n"
        "Excerpt lines (shown / received): 1 / 1\n"
        f"{wanted}\n"
        "The last received excerpt is still shown.\n"
        "Excerpt received on 28 Oct 2026 14:00 UTC.\n"
        "Recognised absolute paths are masked. Other personal information may remain. Check the preview before copying.\n"
        "The copy goes only to the clipboard. Nothing is sent.\n\n"
        "Synthetic technical line"
    )


def test_truncation_and_excluded_orphans_remain_qualified_outside_the_log_line_count():
    text = (
        "orphan line\n"
        "2026-10-28 14:00:00,000 ERROR synthetic: failure\n"
        '  File "/home/SyntheticPilot/private.log", line 7'
    )
    assert feature.log_copy_text(
        feature.LogFragment(text, "ok", True, None),
        errors_only=True,
        lang=language("en"),
        received_at=datetime.fromisoformat("2026-10-28T14:00:00+00:00"),
    ) == (
        "Received excerpt: errors only.\n"
        "Excerpt lines (shown / received): 2 / 3\n"
        "Excerpt received on 28 Oct 2026 14:00 UTC.\n"
        "The start of the log is not included in this excerpt.\n"
        "Leading lines without a recognised header are excluded from the error filter.\n"
        "Recognised absolute paths are masked. Other personal information may remain. Check the preview before copying.\n"
        "The copy goes only to the clipboard. Nothing is sent.\n\n"
        "2026-10-28 14:00:00,000 ERROR synthetic: failure\n"
        '  File "[path masked]", line 7'
    )


@pytest.mark.parametrize("ending", ["", "\n", "\r\n", "\r"])
def test_the_mask_preserves_received_physical_line_terminations(ending):
    text = 'path="/tmp/SyntheticPilot/private.log"' + ending + "next line" + ending
    assert feature.mask_absolute_paths(text, marker="[path masked]") == (
        'path="[path masked]"' + ending + "next line" + ending
    )


def test_all_lines_copy_does_not_strip_received_final_blank_lines():
    assert feature.log_copy_text(
        feature.LogFragment("Synthetic line\n\n", "ok", False, None),
        errors_only=False,
        lang=language("fr"),
        received_at=datetime.fromisoformat("2026-10-28T14:00:00+00:00"),
    ) == (
        "Extrait reçu : toutes les lignes.\n"
        "Lignes de l’extrait (affichées / reçues) : 2 / 2\n"
        "Extrait reçu le 28/10/2026 14:00 UTC.\n"
        "Les chemins absolus reconnus sont masqués. D’autres informations personnelles peuvent rester. "
        "Vérifie l’aperçu avant de copier.\n"
        "La copie utilise uniquement le presse-papiers. Rien n’est envoyé.\n\n"
        "Synthetic line\n\n"
    )


@pytest.mark.parametrize(
    "text,expected",
    [
        ('"/home/SyntheticPilot/private.log" ' * 1000, '"[path masked]" ' * 1000),
        ('File "/home/SyntheticPilot/' + "x" * 60000, "File [path masked]"),
        ("\\\\" + "x" * 60000, "\\\\" + "x" * 60000),
    ],
    ids=["many-quoted-paths", "long-unclosed-path", "long-server-without-share"],
)
def test_long_bounded_lines_keep_whole_paths_or_explicitly_unrecognised_text(text, expected):
    assert feature.mask_absolute_paths(text, marker="[path masked]") == expected


def test_local_copy_projection_uses_no_files_sql_environment_or_current_observation(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Local copy must use only received text, qualifications and language")

    class ReceivedDate(datetime):
        now = staticmethod(forbidden)
        today = staticmethod(forbidden)

    case = MANUAL["payload_cases"][0]
    moment = ReceivedDate.fromisoformat(case["received_at"])
    selected = language(case["lang"])
    fragment = feature.LogFragment(case["input"], "ok", False, None)
    for owner, name in (
        (builtins, "open"),
        (io, "open"),
        (sqlite3, "connect"),
        (Path, "open"),
        (Path, "resolve"),
        (Path, "stat"),
        (Path, "home"),
        (os, "getenv"),
        (os.path, "expanduser"),
        (feature, "read_fragment"),
        (i18n, "interface"),
    ):
        monkeypatch.setattr(owner, name, forbidden)
    monkeypatch.setattr(feature, "datetime", ReceivedDate)
    assert feature.log_copy_text(fragment, errors_only=False, lang=selected, received_at=moment) == case["expected"]


def test_refused_source_never_reaches_the_projection_or_path_mask(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("A refused source cannot be rendered")

    monkeypatch.setattr(feature, "log_view", forbidden)
    monkeypatch.setattr(feature, "mask_absolute_paths", forbidden)
    assert feature.log_copy_text(None, errors_only=False, lang=language("fr")) is None
