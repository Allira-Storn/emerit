# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""The log reader paints only owned excerpts and never reopens one for a UI gesture."""

from __future__ import annotations

import copy
from dataclasses import replace
from datetime import timedelta

import pytest

from tests import test_collection_jobs_qt as jobs_cases
from tests import test_collection_log as cases

jobs_ui = jobs_cases.jobs_ui
ui = jobs_cases.ui


@pytest.fixture
def log_ui(jobs_ui, monkeypatch):
    host, app = jobs_ui
    host.selected[0] = cases.language("fr")
    host.collection_log_panel.fold.setChecked(False)
    host._render_collection_log(initial=True)
    opened = []
    monkeypatch.setattr(host, "_open_path", opened.append, raising=False)
    return host, app, opened


def path(host):
    return host.settings.log_dir / "emerit.log"


def deliver(host, text=cases.TEXT, *, state="ok", at=cases.NOW, failed=False, legacy=None, context=None):
    from emerit.app.collection_health_qt import CollectionResult

    fragment = None if legacy is not None or failed else cases.fragment(text, state, True, path(host))
    result = CollectionResult(
        context or host._collection_context(),
        host._collection_view_token,
        at,
        None,
        text if legacy is None else legacy,
        failed,
        log_fragment=fragment,
    )
    host._receive_collection_log(result)
    return result


def open_reader(host):
    host.collection_log_panel.fold.setChecked(True)


def display(host):
    panel = host.collection_log_panel
    return panel.counter.text(), panel.status.text(), panel.note.text(), panel.text.toPlainText()


def test_panel_starts_folded_but_status_and_excerpt_coverage_remain_visible(log_ui):
    host, app, _ = log_ui
    deliver(host, state="missing")
    app.processEvents()
    panel = host.collection_log_panel
    assert not panel.fold.isChecked() and panel.body.isHidden()
    assert panel.counter.isVisible() and panel.status.isVisible()
    assert panel.counter.text() == "Lignes de l’extrait (affichées / reçues) : ? / ?"
    assert panel.status.text() == "Journal technique introuvable."


@pytest.mark.parametrize("code", ["fr", "en"])
def test_opening_and_filtering_use_the_same_received_excerpt_without_any_reader(log_ui, monkeypatch, code):
    import builtins
    import io
    import sqlite3

    host, _, _ = log_ui
    host.selected[0] = cases.language(code)
    deliver(host)

    def forbidden(*args, **kwargs):
        raise AssertionError("Log UI gestures must not acquire another observation")

    for name in ("health", "dashboard", "clock"):
        monkeypatch.setattr(host.engine, name, forbidden)
    monkeypatch.setattr(builtins, "open", forbidden)
    monkeypatch.setattr(io, "open", forbidden)
    monkeypatch.setattr(sqlite3, "connect", forbidden)
    open_reader(host)
    host.collection_log_panel.errors_only.setChecked(True)
    wanted = cases.expected(code, True)
    assert display(host) == (wanted["counter"], wanted["status"], wanted["note"], wanted["text"])


def test_folded_updates_do_not_replace_editor_text_and_unchanged_open_text_has_no_setter(log_ui, monkeypatch):
    host, _, _ = log_ui
    editor = host.collection_log_panel.text
    original, calls = editor.setPlainText, []

    def written(text):
        calls.append(text)
        original(text)

    monkeypatch.setattr(editor, "setPlainText", written)
    deliver(host)
    deliver(host)
    assert calls == []
    open_reader(host)
    assert calls == [cases.TEXT]
    deliver(host)
    assert calls == [cases.TEXT]


@pytest.mark.parametrize("at_bottom", [False, True])
def test_new_excerpt_keeps_the_reading_position_or_follows_only_an_existing_bottom(log_ui, at_bottom):
    host, app, _ = log_ui
    open_reader(host)
    old = "\n".join(f"RAW line {i:03d} " + "x" * 80 for i in range(160))
    deliver(host, old)
    app.processEvents()
    bar = host.log_text.verticalScrollBar()
    assert bar.maximum() > 5
    bar.setValue(bar.maximum() if at_bottom else 4)
    before = bar.value()
    deliver(host, old + "\nRAW extra line")
    app.processEvents()
    assert bar.value() == (bar.maximum() if at_bottom else min(before, bar.maximum()))


@pytest.mark.parametrize("state", ["missing", "unreadable"])
def test_failed_read_keeps_only_its_own_previous_excerpt_and_original_date(log_ui, state):
    host, _, _ = log_ui
    open_reader(host)
    deliver(host)
    deliver(host, state=state, at=cases.NOW + timedelta(hours=1))
    assert host.log_text.toPlainText() == cases.TEXT
    assert host.collection_log_panel.counter.text() == "Lignes de l’extrait (affichées / reçues) : 12 / 12"
    cause = "Journal technique introuvable." if state == "missing" else "Lecture du journal technique impossible."
    assert host.collection_log_panel.status.text() == (
        cause + "\nLe dernier extrait reçu reste affiché.\nExtrait reçu le 27/10/2026 12:00 UTC."
    )


def test_failed_worker_before_log_is_not_reported_as_an_unreadable_file(log_ui):
    host, _, _ = log_ui
    open_reader(host)
    deliver(host)
    deliver(host, failed=True, at=cases.NOW + timedelta(hours=1))
    assert host.log_text.toPlainText() == cases.TEXT
    assert host.collection_log_panel.status.text() == (
        "Nouvel extrait non reçu.\nLe dernier extrait reçu reste affiché.\nExtrait reçu le 27/10/2026 12:00 UTC."
    )


def test_legacy_string_remains_available_with_unknown_counts_and_no_owned_folder(log_ui):
    host, _, opened = log_ui
    open_reader(host)
    deliver(host, legacy="RAW legacy text")
    assert host.log_text.toPlainText() == "RAW legacy text"
    assert host.collection_log_panel.counter.text() == "Lignes de l’extrait (affichées / reçues) : ? / ?"
    assert host.collection_log_panel.status.text() == "État de lecture inconnu."
    host.collection_log_panel.folder.click()
    assert opened == []


def test_folder_action_delegates_to_the_parent_of_the_owned_received_path(log_ui):
    host, _, opened = log_ui
    deliver(host, state="missing")
    open_reader(host)
    host.collection_log_panel.folder.click()
    assert opened == [path(host).parent]


@pytest.mark.parametrize("change", ["owner", "settings", "path", "language", "stop"])
def test_old_folder_receipt_cannot_be_reinterpreted_in_another_context(log_ui, change):
    host, _, opened = log_ui
    deliver(host)
    document = host._collection_log_document
    if change == "owner":
        host.engine = host.owner_factory()
    elif change == "settings":
        host.settings = copy.copy(host.settings)
    elif change == "path":
        host.settings.log_dir = path(host).parent / "retired"
    elif change == "language":
        host.selected[0] = cases.language("en")
    else:
        host.engine.stop_event.set()
    host._open_collection_log_folder(document)
    assert opened == []


def test_foreign_result_does_not_replace_the_owned_log_or_its_view(log_ui):
    host, _, _ = log_ui
    open_reader(host)
    deliver(host)
    previous = host._collection_log_document, display(host)
    context = replace(host._collection_context(), owner=host.owner_factory())
    deliver(host, "FOREIGN LOG", context=context)
    assert host._collection_log_document is previous[0] and display(host) == previous[1]


def test_retired_context_cannot_supply_a_previous_excerpt_for_a_new_read_failure(log_ui):
    host, _, _ = log_ui
    open_reader(host)
    deliver(host)
    host.settings = copy.copy(host.settings)
    host.settings.log_dir = host.settings.log_dir / "different"
    deliver(host, state="unreadable")
    assert host._collection_log_display["text"] == ""
    open_reader(host)
    assert "orphan" not in host.log_text.toPlainText()
    assert host.collection_log_panel.counter.text() == "Lignes de l’extrait (affichées / reçues) : ? / ?"


def test_reentrant_new_receipt_wins_over_an_older_render(log_ui, monkeypatch):
    host, _, _ = log_ui
    open_reader(host)
    panel = host.collection_log_panel
    setter, switched = panel.counter.setText, []

    def reenter(text):
        setter(text)
        if not switched:
            switched.append(True)
            deliver(host, "NEWEST RAW")

    monkeypatch.setattr(panel.counter, "setText", reenter)
    deliver(host, "OLDER RAW")
    assert panel.text.toPlainText() == "NEWEST RAW"
    assert panel.counter.text() == "Lignes de l’extrait (affichées / reçues) : 1 / 1"


def test_opt_in_worker_reads_once_and_derives_legacy_text_from_the_same_fragment(log_ui, monkeypatch):
    host, _, _ = log_ui
    calls = []
    received = cases.fragment(path=path(host))

    def reader(value):
        calls.append(value)
        return received

    def forbidden(*args, **kwargs):
        raise AssertionError("The typed path must not also read the legacy tail")

    monkeypatch.setattr(host, "_log_tail", forbidden)
    host._request_collection_activity(log_reader=reader)
    _, compute, _ = host.queued[-1]
    result = compute()
    assert calls == [path(host)]
    assert result.log_fragment is received and result.log == received.text and not result.failed


def test_retirement_during_the_log_read_blocks_the_next_clock_and_delivery(log_ui):
    host, _, _ = log_ui
    owner = host.engine
    owner.calls.clear()

    def reader(value):
        host.engine = host.owner_factory()
        return cases.fragment(path=value)

    host._request_collection_activity(log_reader=reader)
    _, compute, _ = host.queued[-1]
    result = compute()
    assert result.failed and owner.calls == ["dashboard"]
