# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""The local preview owns one masked, immutable clipboard payload and its context."""

from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from tests import test_collection_log_qt as reader

jobs_ui = reader.jobs_ui
ui = reader.ui
log_ui = reader.log_ui


def corpus():
    return json.loads((Path(__file__).parent / "fixtures/collection_log_copy.json").read_text("utf-8"))["payload_cases"]


@pytest.fixture
def preview_ui(log_ui, monkeypatch):
    from emerit.app import collection_log_qt as feature

    host, app, _ = log_ui

    class Clipboard:
        def __init__(self):
            self.writes = []
            self.fail = False

        def setText(self, text):  # noqa: N802 - Qt API alias
            if self.fail:
                raise RuntimeError("Synthetic clipboard unavailable")
            self.writes.append(text)

    clipboard = Clipboard()

    class Application:
        @staticmethod
        def clipboard():
            return clipboard

    monkeypatch.setattr(feature, "QApplication", Application)
    return host, app, clipboard, feature


def deliver(host, item, *, later=False, text=None):
    from emerit import i18n
    from emerit.app.collection_health_qt import CollectionResult
    from emerit.app.collection_log import LogFragment

    moment = datetime.fromisoformat(item["received_at"])
    host.selected[0] = i18n.lang(item["lang"], strict=True)
    fragment = LogFragment(item["input"] if text is None else text, "ok", False, reader.path(host))
    host._receive_collection_log(
        CollectionResult(host._collection_context(), host._collection_view_token, moment, log_fragment=fragment)
    )
    if later:
        host._receive_collection_log(
            CollectionResult(
                host._collection_context(),
                host._collection_view_token,
                moment + timedelta(hours=1),
                log_fragment=LogFragment("", "unreadable", False, reader.path(host)),
            )
        )
    host.collection_log_panel.errors_only.setChecked(item["errors_only"])


def open_preview(host, app):
    host.collection_log_panel.copy_report.click()
    app.processEvents()
    dialog = host._collection_log_preview
    assert dialog is not None and dialog.isVisible()
    return dialog


@pytest.mark.parametrize("case_id", ["current_all_fr", "current_all_en", "previous_errors_fr", "previous_errors_en"])
def test_preview_and_explicit_copy_equal_the_whole_independent_literal(preview_ui, case_id):
    host, app, clipboard, _ = preview_ui
    item = next(item for item in corpus() if item["id"] == case_id)
    deliver(host, item, later=item["previous"])
    dialog = open_preview(host, app)
    assert dialog.editor.toPlainText() == dialog.snapshot.text == item["expected"]
    assert clipboard.writes == []
    assert not dialog.copy_button.isDefault() and not dialog.copy_button.autoDefault()
    dialog.copy_button.click()
    assert clipboard.writes == [item["expected"]]
    # A widget mutation cannot substitute a different clipboard payload.
    dialog.editor.setPlainText("Synthetic widget mutation")
    dialog.copy_button.click()
    assert clipboard.writes == [item["expected"], item["expected"]]


@pytest.mark.parametrize("case_id", ["ok_empty_fr", "no_errors_en"])
def test_received_empty_or_no_recognised_errors_remain_truthful_copyable_documents(preview_ui, case_id):
    host, app, clipboard, _ = preview_ui
    item = next(item for item in corpus() if item["id"] == case_id)
    deliver(host, item)
    dialog = open_preview(host, app)
    assert dialog.snapshot.text == dialog.editor.toPlainText() == item["expected"]
    dialog.copy_button.click()
    assert clipboard.writes == [item["expected"]]


@pytest.mark.parametrize("gesture", ["cancel", "escape", "cross"])
def test_cancel_escape_and_close_retire_the_callback_without_copy(preview_ui, gesture):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    host, app, clipboard, _ = preview_ui
    deliver(host, corpus()[0])
    dialog = open_preview(host, app)
    old_copy = dialog.copy
    if gesture == "cancel":
        dialog.cancel_button.click()
    elif gesture == "escape":
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
    else:
        dialog.close()
    app.processEvents()
    old_copy()
    assert clipboard.writes == [] and host._collection_log_preview is None


def test_editor_shortcuts_selection_and_menu_never_copy_a_subset(preview_ui):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    host, app, clipboard, _ = preview_ui
    deliver(host, corpus()[0])
    dialog = open_preview(host, app)
    # The offscreen platform owns a separate RAM clipboard. Observe its signal,
    # without reading it, so a C++ native Copy cannot escape the Python alias.
    assert app.platformName() == "offscreen"
    native_clipboard = app.clipboard()
    native_changes = []

    def changed():
        native_changes.append(True)

    native_clipboard.dataChanged.connect(changed)
    try:
        dialog.editor.selectAll()
        dialog.editor.copy()
        dialog.editor.cut()
        QTest.keyClick(dialog.editor, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClick(dialog.editor, Qt.Key.Key_Insert, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClick(dialog.editor, Qt.Key.Key_Return)
        assert dialog.editor.contextMenuPolicy() == Qt.ContextMenuPolicy.NoContextMenu
        assert clipboard.writes == native_changes == []
        dialog.copy_button.setFocus()
        QTest.keyClick(dialog.copy_button, Qt.Key.Key_Space)
        assert clipboard.writes == [dialog.snapshot.text] and native_changes == []
    finally:
        native_clipboard.dataChanged.disconnect(changed)


def test_compatible_poll_and_filter_change_keep_the_original_payload_without_acquisition(preview_ui, monkeypatch):
    import builtins
    import io
    import sqlite3

    host, app, clipboard, _ = preview_ui
    item = corpus()[0]
    deliver(host, item)
    dialog = open_preview(host, app)
    original_document = host._collection_log_document
    original_payload = dialog.snapshot.text

    def forbidden(*args, **kwargs):
        raise AssertionError("A preview gesture must use received RAM only")

    for name in ("health", "dashboard", "clock"):
        monkeypatch.setattr(host.engine, name, forbidden)
    for owner, name in ((builtins, "open"), (io, "open"), (sqlite3, "connect")):
        monkeypatch.setattr(owner, name, forbidden)
    deliver(host, item, text="2026-10-28 14:05:00,000 INFO synthetic: Later received text")
    host.collection_log_panel.errors_only.setChecked(not item["errors_only"])
    assert host._collection_log_document is not original_document
    assert not host._valid_collection_log_document(original_document)
    dialog.copy_button.click()
    assert dialog.snapshot.text == dialog.editor.toPlainText() == original_payload == item["expected"]
    assert clipboard.writes == [original_payload]


@pytest.mark.parametrize(
    "change",
    [
        "owner",
        "window_settings",
        "engine_settings",
        "data",
        "db",
        "journals",
        "engine_data",
        "engine_db",
        "engine_journals",
        "log_dir",
        "language",
        "stop",
        "quitting",
    ],
)
def test_a_foreign_context_or_mutated_log_dir_cannot_copy_the_frozen_document(preview_ui, change):
    host, app, clipboard, feature = preview_ui
    deliver(host, corpus()[0])
    dialog = open_preview(host, app)
    if change == "owner":
        host.engine = host.owner_factory()
    elif change == "window_settings":
        host.settings = copy.copy(host.settings)
    elif change == "engine_settings":
        host.engine.settings = copy.copy(host.engine.settings)
    elif change in {"data", "db", "journals", "engine_data", "engine_db", "engine_journals", "log_dir"}:
        settings = host.engine.settings if change.startswith("engine_") else host.settings
        key = change.removeprefix("engine_")
        field = {"data": "data_dir", "db": "db_path", "journals": "journal_dir", "log_dir": "log_dir"}[key]
        setattr(settings, field, getattr(settings, field).parent / "retired-synthetic")
    elif change == "language":
        host.selected[0] = reader.cases.language("en")
    elif change == "stop":
        host.engine.stop_event.set()
    else:
        host.quitting = True
    dialog.copy()
    assert clipboard.writes == [] and not dialog.copy_button.isEnabled()
    assert dialog.status.text() == reader.cases.language("fr").tr(feature.COPY_EXPIRED)


def test_replacing_a_dialog_retires_its_original_callback(preview_ui):
    host, app, clipboard, _ = preview_ui
    deliver(host, corpus()[0])
    old = open_preview(host, app)
    old_copy = old.copy
    current = open_preview(host, app)
    assert current is not old
    old_copy()
    assert clipboard.writes == []
    current.copy_button.click()
    assert clipboard.writes == [current.snapshot.text]


@pytest.mark.parametrize("change", ["replacement", "context"])
def test_reentrant_finished_cannot_install_an_older_open_attempt(preview_ui, change):
    host, app, clipboard, _ = preview_ui
    deliver(host, corpus()[0])
    old = open_preview(host, app)
    document = host._collection_log_document
    replacements = []

    def reentered(_result):
        if change == "replacement":
            host._open_collection_log_copy(document)
            replacements.append(host._collection_log_preview)
        else:
            host.settings.log_dir = host.settings.log_dir / "retired"

    old.finished.connect(reentered)
    host._open_collection_log_copy(document)
    app.processEvents()
    assert clipboard.writes == []
    if change == "replacement":
        assert len(replacements) == 1 and host._collection_log_preview is replacements[0]
        assert replacements[0].isVisible()
        replacements[0].copy_button.click()
        assert clipboard.writes == [replacements[0].snapshot.text]
    else:
        assert host._collection_log_preview is None


def test_clipboard_acquisition_revalidates_context_before_the_effect(preview_ui, monkeypatch):
    host, app, clipboard, feature = preview_ui
    deliver(host, corpus()[0])
    dialog = open_preview(host, app)

    class ReentrantApplication:
        @staticmethod
        def clipboard():
            host.settings.log_dir = host.settings.log_dir / "retired"
            return clipboard

    monkeypatch.setattr(feature, "QApplication", ReentrantApplication)
    dialog.copy()
    assert clipboard.writes == [] and not dialog.copy_button.isEnabled()


def test_clipboard_failure_preserves_the_same_preview_for_an_explicit_retry(preview_ui):
    host, app, clipboard, feature = preview_ui
    deliver(host, corpus()[0])
    dialog = open_preview(host, app)
    clipboard.fail = True
    dialog.copy_button.click()
    assert clipboard.writes == []
    assert dialog.status.text() == reader.cases.language("fr").tr(feature.COPY_FAILED)
    assert dialog.copy_button.isEnabled()
    clipboard.fail = False
    dialog.copy_button.click()
    assert clipboard.writes == [dialog.snapshot.text]


@pytest.mark.parametrize("state", ["missing", "unreadable", "unknown"])
def test_no_copyable_fallback_for_unreceived_or_unreadable_fragments(preview_ui, state):
    host, app, clipboard, _ = preview_ui
    reader.deliver(host, state=state)
    assert not host.collection_log_panel.copy_report.isEnabled()
    host._open_collection_log_copy(host._collection_log_document)
    assert host._collection_log_preview is None and clipboard.writes == []


def test_a_typed_pathless_fragment_does_not_acquire_a_copy_owner(preview_ui):
    from emerit.app.collection_health_qt import CollectionResult
    from emerit.app.collection_log import LogFragment

    host, app, clipboard, _ = preview_ui
    host._receive_collection_log(
        CollectionResult(
            host._collection_context(),
            host._collection_view_token,
            reader.cases.NOW,
            log_fragment=LogFragment("Synthetic text", "ok", False, None),
        )
    )
    assert not host.collection_log_panel.copy_report.isEnabled()
    host._open_collection_log_copy(host._collection_log_document)
    assert host._collection_log_preview is None and clipboard.writes == []


@pytest.mark.parametrize("ending", ["\r\n", "\r", "\u2029"])
def test_a_typed_payload_changed_by_the_editor_is_not_installed_or_copied(preview_ui, ending):
    host, app, clipboard, _ = preview_ui
    deliver(host, corpus()[0], text="Synthetic first" + ending + "Synthetic second")
    host.collection_log_panel.copy_report.click()
    app.processEvents()
    assert host._collection_log_preview is None and clipboard.writes == []
