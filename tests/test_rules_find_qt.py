# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise real Rules text ranges, reading gestures and the shared deferred restore."""

from __future__ import annotations

import builtins
import io
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from emerit import activities, i18n, sheet, terms

NOW = datetime(2026, 10, 28, 20, tzinfo=UTC)


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    application = QApplication.instance() or QApplication([])
    application.setQuitOnLastWindowClosed(False)
    assert application.platformName() == "offscreen"
    state, client = i18n.capture_interface(), terms.language()
    i18n.install("fr")
    terms.install("fr")
    yield application
    i18n.restore_interface(state)
    terms.install(client)


@pytest.fixture
def window(app, settings, monkeypatch):
    from emerit import net
    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow
    from emerit.storage import db, schema

    settings = replace(settings, offline_mode=True, eddn_enabled=False, jobs_enabled=False, update_check=False)
    settings.data_dir.mkdir()
    connection = db.connect(settings.db_path)
    try:
        schema.initialize(connection)
    finally:
        connection.close()
    monkeypatch.setattr(net.HttpClient, "request", lambda *a, **kw: pytest.fail("No network in local find"))
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    main = MainWindow(engine, settings, background_views=False)
    main.resize(944, 760)
    main.show()
    main.tabs.setCurrentWidget(main.rules_page)
    app.processEvents()
    main.timer.stop()
    main.coalesce.stop()
    assert main._rules_received is not None
    yield main
    main.stop_views()
    engine.unsubscribe(main.listener)
    main.quitting = True
    main.close()
    engine.stop()
    app.processEvents()


def bundle(label="A"):
    sections = []
    for number in (1, 2):
        section = sheet.Section(f"Section {number}", key=f"find-{number}")
        section.p(f"ALPHA_{label}" if number == 1 else "OMEGA_TARGET")
        section.p("😀 Café Cafe\u0301 Straße")
        section.table(sheet.Table(("Left", "Right"), [["TABLE_NEEDLE", "OTHER_CELL"]]))
        for row in range(45):
            section.p(f"Synthetic {label} section {number} row {row}. " * 5)
        sections.append(section)
    return activities.RulesDocumentView.from_document(sheet.Document(f"Find {label}", "", [], sections))


def receive(window, monkeypatch, value):
    language = window._rules_context_held.language

    def received(*, lang):
        assert lang is language
        return value

    monkeypatch.setattr(window.engine, "rules_document_for_ui", received)
    window._invalidate_rules_document()
    window._sync_rules_document()
    assert window._rules_received.document is value
    return window._rules_received


def highlighted(window):
    from emerit.app.rules_find_qt import _FIND_OWNER, _FIND_PROPERTY

    return [
        value for value in window.rules_view.extraSelections() if value.format.property(_FIND_PROPERTY) == _FIND_OWNER
    ]


def find(window, query, direction=1):
    window.rules_find_entry.setText(query)
    return window._find_rules_text(direction)


def deny_acquisition(monkeypatch, window):
    def denied(*args, **kwargs):
        raise AssertionError("Local find acquired new facts")

    for owner, name in (
        (builtins, "open"),
        (io, "open"),
        (sqlite3, "connect"),
        (Path, "open"),
        (Path, "stat"),
        (Path, "resolve"),
        (window.engine, "rules_view"),
        (window.engine, "rules_document_for_ui"),
        (window.engine, "clock"),
    ):
        monkeypatch.setattr(owner, name, denied)


def observe_restore(window, monkeypatch):
    from emerit.app import system_sheet

    observed = {"scheduled": 0, "entered": 0, "done": 0}
    original = system_sheet.QTimer

    class ObservedTimer:
        @staticmethod
        def singleShot(*args):
            if len(args) == 3 and args[1] is window.rules_view:
                observed["scheduled"] += 1
                callback = args[2]

                def invoke():
                    observed["entered"] += 1
                    try:
                        callback()
                    finally:
                        observed["done"] += 1

                return original.singleShot(args[0], args[1], invoke)
            return original.singleShot(*args)

    monkeypatch.setattr(system_sheet, "QTimer", ObservedTimer)
    return observed


@pytest.mark.parametrize(
    "query,selected", [("cafe", "Café"), ("😀", "😀"), ("strasse", "Straße"), ("TABLE_NEEDLE", "TABLE_NEEDLE")]
)
def test_real_document_ranges_cover_accents_utf16_and_table_cells(window, app, monkeypatch, query, selected):
    receive(window, monkeypatch, bundle())
    app.processEvents()
    assert find(window, query)
    app.processEvents()
    extras = highlighted(window)
    assert len(extras) == 1 and extras[0].cursor.selectedText() == selected
    assert not window.rules_view.textCursor().hasSelection()
    raw = window.rules_view.document().toRawText()
    start = raw.index(selected)
    expected = len(raw[:start].encode("utf-16-le")) // 2
    assert extras[0].cursor.selectionStart() == expected
    assert extras[0].cursor.selectionEnd() == expected + len(selected.encode("utf-16-le")) // 2


def test_real_typing_next_previous_and_actual_wrap(window, app, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    receive(window, monkeypatch, bundle())
    app.processEvents()
    entry = window.rules_find_entry
    entry.setFocus()
    QTest.keyClicks(entry, "cafe")
    app.processEvents()
    assert window.rules_find_status.text() == "Occurrence 1 sur 4"
    QTest.keyClick(entry, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    app.processEvents()
    assert window.rules_find_status.text() == "Occurrence 4 sur 4 · Retour à la fin"
    QTest.keyClick(entry, Qt.Key.Key_Return)
    app.processEvents()
    assert window.rules_find_status.text() == "Occurrence 1 sur 4 · Retour au début"
    window.rules_find_next.click()
    app.processEvents()
    assert highlighted(window)[0].cursor.selectedText() == "Cafe\u0301"
    assert window.rules_find_status.text() == "Occurrence 2 sur 4"
    assert find(window, "OMEGA_TARGET")
    window.rules_find_next.click()
    app.processEvents()
    assert window.rules_find_status.text() == "Occurrence 1 sur 1"


def test_empty_missing_and_clear_preserve_personal_selection_and_other_extras(window, app, monkeypatch):
    from PySide6.QtGui import QTextCursor
    from PySide6.QtWidgets import QTextEdit

    receive(window, monkeypatch, bundle())
    app.processEvents()
    assert find(window, "OMEGA_TARGET")
    app.processEvents()
    cursor = window.rules_view.document().find("ALPHA_A")
    personal = cursor.selectedText()
    window.rules_view.setTextCursor(cursor)
    other = QTextEdit.ExtraSelection()
    other.cursor = QTextCursor(cursor)
    window.rules_view.setExtraSelections([*window.rules_view.extraSelections(), other])
    position = window.rules_view.verticalScrollBar().value()
    window.rules_find_clear.click()
    app.processEvents()
    assert window.rules_view.textCursor().selectedText() == personal
    assert len(window.rules_view.extraSelections()) == 1 and not highlighted(window)
    assert window.rules_view.verticalScrollBar().value() == position
    assert not window.rules_find_entry.text() and not window.rules_find_status.text()
    assert not find(window, "unknown-needle")
    assert window.rules_find_status.text() == "Aucun résultat dans le texte affiché"
    assert not window.rules_find_next.isEnabled()
    assert not find(window, " \t\u0301")
    assert not window.rules_find_status.text() and not highlighted(window)
    assert window.rules_find_clear.isEnabled()


@pytest.mark.parametrize("replacement", ["base", "combat"])
def test_replacement_without_gesture_drops_old_highlight_even_after_real_restore(window, app, monkeypatch, replacement):
    receive(window, monkeypatch, bundle())
    app.processEvents()
    pending = []
    monkeypatch.setattr(window, "_defer_rules_navigation", pending.append)
    assert find(window, "OMEGA_TARGET")
    assert len(highlighted(window)) == 1
    before = window.rules_view.verticalScrollBar().value()
    if replacement == "base":
        receive(window, monkeypatch, bundle("B"))
    else:
        window._rules_combat_context = window._rules_context_held
        window._rules_combat_fragment = "<p>COMBAT_CHANGED</p>"
        window._render_rules_document()
    assert window.rules_find_entry.text() == "OMEGA_TARGET"
    assert not highlighted(window) and not window.rules_find_status.text()
    app.processEvents()
    for callback in pending:
        callback()
    assert not highlighted(window) and not window.rules_view.textCursor().hasSelection()
    assert window.rules_view.verticalScrollBar().value() == before


@pytest.mark.parametrize("gesture", ["mouse", "return"])
def test_real_find_before_actual_shared_restore_keeps_range_and_position_without_io(window, app, monkeypatch, gesture):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    receive(window, monkeypatch, bundle())
    app.processEvents()
    observed = observe_restore(window, monkeypatch)
    receive(window, monkeypatch, bundle("B"))
    assert observed == {"scheduled": 1, "entered": 0, "done": 0}
    window.rules_find_entry.setText("OMEGA_TARGET")
    with monkeypatch.context() as denied:
        deny_acquisition(denied, window)
        if gesture == "mouse":
            button = window.rules_find_next
            QTest.mouseClick(button, Qt.MouseButton.LeftButton, pos=button.rect().center(), delay=0)
        else:
            QTest.keyClick(window.rules_find_entry, Qt.Key.Key_Return, delay=0)
        assert observed == {"scheduled": 1, "entered": 0, "done": 0}
        assert highlighted(window)[0].cursor.selectedText() == "OMEGA_TARGET"
        app.processEvents()
        assert observed == {"scheduled": 1, "entered": 1, "done": 1}
        extra = highlighted(window)[0]
        assert extra.cursor.selectedText() == "OMEGA_TARGET"
        assert window.rules_view.verticalScrollBar().value() > 500
        assert 0 <= window.rules_view.cursorRect(extra.cursor).top() < window.rules_view.viewport().height()


@pytest.mark.parametrize("last", ["find", "anchor", "clear"])
def test_last_gesture_find_anchor_or_clear_wins_before_drain(window, app, monkeypatch, last):
    receive(window, monkeypatch, bundle())
    app.processEvents()
    received = receive(window, monkeypatch, bundle("B"))
    assert find(window, "OMEGA_TARGET")
    if last == "find":
        assert window._navigate_rules_section(received, "find-1")
        window._find_rules_text()
    elif last == "anchor":
        assert window._navigate_rules_section(received, "find-1")
    else:
        expected = window.rules_view.verticalScrollBar().value()
        window._clear_rules_find()
    app.processEvents()
    if last == "find":
        assert window.rules_view.verticalScrollBar().value() > 500
        assert highlighted(window)[0].cursor.selectedText() == "OMEGA_TARGET"
    elif last == "anchor":
        cursor = window.rules_view.document().find("ALPHA_B")
        assert 0 <= window.rules_view.cursorRect(cursor).top() < 90
    else:
        assert not highlighted(window) and not window.rules_find_entry.text()
        assert window.rules_view.verticalScrollBar().value() == expected


def test_find_shortcut_is_single_and_preserves_destinations_and_global_search(window, app):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QKeySequence, QShortcut
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    key = QKeySequence(QKeySequence.StandardKey.Find)
    assert [item.key() for item in window.findChildren(QShortcut)].count(key) == 1
    QTest.keyClick(window, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
    app.processEvents()
    assert QApplication.focusWidget() is window.rules_find_entry
    window.tabs.setCurrentWidget(window.candidates_page)
    QTest.keyClick(window, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
    app.processEvents()
    assert QApplication.focusWidget() is window.search_filter
    window.tabs.setCurrentWidget(window.guide_page)
    assert not window.search_shortcut.isEnabled()
    QTest.keyClick(window, Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier)
    app.processEvents()
    assert QApplication.focusWidget() is window.context_bar.search


def test_clear_before_restore_retains_the_fresh_personal_selection(window, app, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    receive(window, monkeypatch, bundle())
    app.processEvents()
    observed = observe_restore(window, monkeypatch)
    receive(window, monkeypatch, bundle("B"))
    assert observed == {"scheduled": 1, "entered": 0, "done": 0}
    cursor = window.rules_view.document().find("OMEGA_TARGET")
    assert cursor.hasSelection()
    window.rules_view.setTextCursor(cursor)
    window.rules_view.ensureCursorVisible()
    window.rules_find_entry.setText("cafe")
    expected_cursor = cursor.position(), cursor.anchor(), cursor.selectedText()
    expected_scroll = window.rules_view.verticalScrollBar().value()
    assert expected_scroll > 500
    button = window.rules_find_clear
    QTest.mouseClick(button, Qt.MouseButton.LeftButton, pos=button.rect().center(), delay=0)
    assert observed == {"scheduled": 1, "entered": 0, "done": 0}
    app.processEvents()
    assert observed == {"scheduled": 1, "entered": 1, "done": 1}
    actual = window.rules_view.textCursor()
    assert (actual.position(), actual.anchor(), actual.selectedText()) == expected_cursor
    assert window.rules_view.verticalScrollBar().value() == expected_scroll
    assert not highlighted(window) and not window.rules_find_entry.text()


def test_no_result_before_restore_keeps_the_last_reading_position(window, app, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    receive(window, monkeypatch, bundle())
    app.processEvents()
    observed = observe_restore(window, monkeypatch)
    receive(window, monkeypatch, bundle("B"))
    assert observed == {"scheduled": 1, "entered": 0, "done": 0}
    entry = window.rules_find_entry
    entry.setText("OMEGA_TARGET")
    QTest.keyClick(entry, Qt.Key.Key_Return, delay=0)
    expected_scroll = window.rules_view.verticalScrollBar().value()
    expected_cursor = window.rules_view.textCursor().position()
    assert expected_scroll > 500
    entry.setText("not-present-anywhere")
    QTest.keyClick(entry, Qt.Key.Key_Return, delay=0)
    assert observed == {"scheduled": 1, "entered": 0, "done": 0}
    app.processEvents()
    assert observed == {"scheduled": 1, "entered": 1, "done": 1}
    assert window.rules_view.verticalScrollBar().value() == expected_scroll
    assert window.rules_view.textCursor().position() == expected_cursor
    assert not highlighted(window) and not window.rules_view.textCursor().hasSelection()
    assert window.rules_find_status.text() == "Aucun résultat dans le texte affiché"


def test_find_controls_have_visible_text_and_a_role_based_placeholder_at_944(window, app):
    from PySide6.QtCore import QPoint, QRect
    from PySide6.QtGui import QColor, QPalette
    from PySide6.QtWidgets import QPushButton

    from emerit.app import theme

    app.processEvents()
    assert window.width() == 944
    for button, text in (
        (window.rules_find_previous, "Occurrence précédente"),
        (window.rules_find_next, "Occurrence suivante"),
    ):
        assert type(button) is QPushButton
        assert button.text() == button.accessibleName() == button.toolTip() == text
        assert button.icon().isNull() and button.width() >= button.sizeHint().width()
        assert window.rect().contains(QRect(button.mapTo(window, QPoint()), button.size()))
    assert window.rules_find_entry.width() >= 80
    assert window.rules_find_entry.palette().color(QPalette.ColorRole.PlaceholderText) == QColor(theme.color("muted"))
