# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""A bounded received excerpt has its own coverage, levels and read status."""

from __future__ import annotations

import builtins
import gettext
import io
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from emerit import i18n
from emerit.app import collection_log as feature

NOW = datetime(2026, 10, 27, 12, tzinfo=UTC)
LINES = (
    "orphan continuation",
    "2026-10-27 12:00:00,000 INFO emerit.demo: message contains ERROR",
    "2026-10-27 12:00:01,000 ERROR emerit.demo: first failure",
    "Traceback (most recent call last):",
    "  synthetic frame",
    "RuntimeError: synthetic",
    "",
    "2026-10-27 12:00:02,000 WARNING emerit.demo: caution",
    "2026-10-27 12:00:03,000 CRITICAL emerit.demo: second failure",
    "critical continuation",
    "2026-10-27 12:00:04,000 NOTICE emerit.demo: custom level",
    "custom continuation",
)
TEXT = "\n".join(LINES) + "\n"
ERROR_TEXT = "\n".join(LINES[2:7] + LINES[8:10])
TRUNCATED_FR = "Le début du journal n’est pas inclus dans cet extrait."
TRUNCATED_EN = "The start of the log is not included in this excerpt."
ORPHAN_FR = "Les lignes initiales sans en-tête reconnu sont exclues du filtre d’erreurs."
ORPHAN_EN = "Leading lines without a recognised header are excluded from the error filter."
TRANSLATIONS = {
    "Journal technique": "Technical log",
    "Erreurs seulement": "Errors only",
    "Ouvrir le dossier": "Open folder",
    "Lignes de l’extrait (affichées / reçues) : {0} / {1}": "Excerpt lines (shown / received): {0} / {1}",
    "Extrait vide.": "Empty excerpt.",
    "Aucune ligne d’erreur reconnue dans cet extrait.": "No recognised error lines in this excerpt.",
    "Extrait non reçu.": "No excerpt received.",
    "Journal technique introuvable.": "Technical log not found.",
    "Lecture du journal technique impossible.": "Could not read the technical log.",
    "État de lecture inconnu.": "Read status unknown.",
    TRUNCATED_FR: TRUNCATED_EN,
    ORPHAN_FR: ORPHAN_EN,
    "Le dernier extrait reçu reste affiché.": "The last received excerpt is still shown.",
    "Extrait reçu le {0}.": "Excerpt received on {0}.",
    "Nouvel extrait non reçu.": "No new excerpt received.",
}


class Translation(gettext.NullTranslations):
    def gettext(self, message):
        return TRANSLATIONS.get(message, message)


def language(code):
    return i18n.Lang(code, Translation() if code == "en" else gettext.NullTranslations())


def fragment(text=TEXT, state="ok", truncated=True, path=None):
    return feature.LogFragment(text, state, truncated, path)


def expected(code, filtered):
    en = code == "en"
    return {
        "title": "Technical log" if en else "Journal technique",
        "filter_label": "Errors only" if en else "Erreurs seulement",
        "folder_label": "Open folder" if en else "Ouvrir le dossier",
        "counter": ("Excerpt lines (shown / received): " if en else "Lignes de l’extrait (affichées / reçues) : ")
        + ("7 / 12" if filtered else "12 / 12"),
        "status": "",
        "text": ERROR_TEXT if filtered else TEXT,
        "note": (TRUNCATED_EN if en else TRUNCATED_FR)
        + (("\n" + (ORPHAN_EN if en else ORPHAN_FR)) if filtered else ""),
        "visible_lines": 7 if filtered else 12,
        "total_lines": 12,
    }


@pytest.mark.parametrize("code", ["fr", "en"])
@pytest.mark.parametrize("filtered", [False, True])
def test_entire_excerpt_document_preserves_coverage_and_traceback_with_captured_language(monkeypatch, code, filtered):
    opposite = language("fr" if code == "en" else "en")
    monkeypatch.setattr(i18n, "interface", lambda: opposite)
    assert feature.log_view(fragment(), errors_only=filtered, lang=language(code)) == expected(code, filtered)


def test_records_keep_blank_continuations_and_unknown_headers_stop_error_ownership():
    assert feature.parse_records(TEXT) == (
        feature.LogRecord(None, ("orphan continuation",)),
        feature.LogRecord("INFO", (LINES[1],)),
        feature.LogRecord("ERROR", LINES[2:7]),
        feature.LogRecord("WARNING", (LINES[7],)),
        feature.LogRecord("CRITICAL", LINES[8:10]),
        feature.LogRecord("NOTICE", LINES[10:12]),
    )


@pytest.mark.parametrize(
    "state,status",
    [
        ("missing", "Technical log not found."),
        ("unreadable", "Could not read the technical log."),
        ("legacyunknown", "Read status unknown."),
    ],
)
def test_nonpositive_read_status_never_becomes_zero_or_a_healthy_empty_excerpt(state, status):
    view = feature.log_view(fragment("RAW_LEGACY", state, False), errors_only=False, lang=language("en"))
    assert view["status"] == status
    assert view["counter"] == "Excerpt lines (shown / received): ? / ?"
    assert view["visible_lines"] is view["total_lines"] is None
    assert view["text"] == ("RAW_LEGACY" if state == "legacyunknown" else "")


def test_successfully_empty_and_unreceived_are_different():
    empty = feature.log_view(fragment("", "ok", False), errors_only=False, lang=language("fr"))
    unknown = feature.log_view(None, errors_only=False, lang=language("fr"))
    assert (empty["status"], empty["visible_lines"], empty["total_lines"]) == ("Extrait vide.", 0, 0)
    assert unknown["status"] == "Extrait non reçu."
    assert unknown["visible_lines"] is unknown["total_lines"] is None


def test_info_prose_containing_error_is_not_an_error_record():
    view = feature.log_view(fragment(LINES[1] + "\n", truncated=False), errors_only=True, lang=language("en"))
    assert view["text"] == "" and view["visible_lines"] == 0 and view["total_lines"] == 1
    assert view["status"] == "No recognised error lines in this excerpt."


@pytest.mark.parametrize("code", ["fr", "en"])
@pytest.mark.parametrize(
    "state,fr,en",
    [
        ("missing", "Journal technique introuvable.", "Technical log not found."),
        ("unreadable", "Lecture du journal technique impossible.", "Could not read the technical log."),
        ("not_read", "Nouvel extrait non reçu.", "No new excerpt received."),
    ],
)
def test_previous_excerpt_keeps_its_own_original_date_and_current_failure_cause(code, state, fr, en):
    view = feature.log_view(
        fragment(), errors_only=True, lang=language(code), read_state=state, previous=True, received_at=NOW
    )
    wanted = expected(code, True)
    wanted["status"] = (
        en + "\nThe last received excerpt is still shown.\nExcerpt received on 27 Oct 2026 12:00 UTC."
        if code == "en"
        else fr + "\nLe dernier extrait reçu reste affiché.\nExtrait reçu le 27/10/2026 12:00 UTC."
    )
    assert view == wanted


@pytest.mark.parametrize("text", ["", "(pas de journal technique)", "RAW ERROR without a logging header"])
def test_legacy_text_is_available_but_never_qualified_as_a_read_or_filtered_error(text):
    view = feature.log_view(None, errors_only=False, lang=language("en"), legacy_text=text)
    filtered = feature.log_view(None, errors_only=True, lang=language("en"), legacy_text=text)
    assert view["text"] == text and filtered["text"] == ""
    assert view["total_lines"] is filtered["visible_lines"] is None
    assert view["status"] == filtered["status"] == "Read status unknown."


def test_reader_uses_one_bounded_open_and_marks_line_truncation(tmp_path, monkeypatch):
    path = tmp_path / "synthetic.log"
    path.write_bytes(b"one\ntwo\nthree\nfour\n")
    original = Path.open
    calls = []

    def opened(value, *args, **kwargs):
        calls.append((value, args))
        return original(value, *args, **kwargs)

    monkeypatch.setattr(Path, "open", opened)
    received = feature.read_fragment(path, lines=2, bytes_limit=64000)
    assert received == feature.LogFragment("three\nfour", "ok", True, path)
    assert calls == [(path, ("rb",))]


def test_reader_byte_limit_utf8_replacement_and_empty_are_received_states(tmp_path):
    path = tmp_path / "synthetic.log"
    path.write_bytes(b"ignored-prefix\nabc\xffend")
    received = feature.read_fragment(path, bytes_limit=7)
    assert received.state == "ok" and received.truncated and received.path == path
    assert received.text == "abc�end"
    path.write_bytes(b"")
    assert feature.read_fragment(path) == feature.LogFragment("", "ok", False, path)


def test_reader_missing_and_unreadable_do_not_expose_exception_details(tmp_path, monkeypatch):
    missing = tmp_path / "missing.log"
    assert feature.read_fragment(missing) == feature.LogFragment("", "missing", False, missing)

    def forbidden(*args, **kwargs):
        raise PermissionError("PRIVATE_FAILURE_DETAILS")

    monkeypatch.setattr(Path, "open", forbidden)
    assert feature.read_fragment(missing) == feature.LogFragment("", "unreadable", False, missing)


@pytest.mark.parametrize(
    "argument,value",
    [("lines", False), ("lines", 0), ("lines", -1), ("bytes_limit", True), ("bytes_limit", 0), ("bytes_limit", -1)],
)
def test_reader_rejects_invalid_limits_before_opening(tmp_path, monkeypatch, argument, value):
    def forbidden(*args, **kwargs):
        raise AssertionError("Invalid limits must not open a file")

    monkeypatch.setattr(Path, "open", forbidden)
    with pytest.raises((ValueError, TypeError)):
        feature.read_fragment(tmp_path / "synthetic.log", **{argument: value})


def test_projection_never_opens_files_sql_or_reads_the_current_clock(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Projection must use only its received excerpt and language")

    monkeypatch.setattr(builtins, "open", forbidden)
    monkeypatch.setattr(io, "open", forbidden)
    monkeypatch.setattr(sqlite3, "connect", forbidden)
    assert feature.log_view(fragment(), errors_only=True, lang=language("en")) == expected("en", True)
