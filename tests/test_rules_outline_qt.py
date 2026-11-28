# SPDX-License-Identifier: GPL-3.0-or-later
"""Rules outline gestures retain their received owner across layout and replies."""

from __future__ import annotations

import builtins
import io
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from emerit import activities, i18n, sheet, terms

NOW = datetime(2026, 10, 28, 19, tzinfo=UTC)


@pytest.fixture
def app(monkeypatch, request):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    application = QApplication.instance() or QApplication([])
    application.setQuitOnLastWindowClosed(False)
    assert application.platformName() == "offscreen"
    interface, client = i18n.capture_interface(), terms.language()
    i18n.install(getattr(request, "param", "fr"))
    terms.install("fr")
    yield application
    i18n.restore_interface(interface)
    terms.install(client)


def document(label="A", *, keys=("rules-first", "rules-second", "rules-third")):
    sections = []
    for number, key in enumerate(keys, 1):
        section = sheet.Section("Same", key=key)
        section.p(f"TARGET_{number}_{label}")
        for row in range(35):
            section.p(f"Synthetic {label} section {number} paragraph {row}. " * 4)
        sections.append(section)
    return activities.RulesDocumentView.from_document(sheet.Document(f"Rules {label}", "", [], sections))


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
    monkeypatch.setattr(net.HttpClient, "request", lambda *a, **kw: pytest.fail("No network in Rules navigation"))
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    main = MainWindow(engine, settings, background_views=False)
    main.resize(944, 760)
    main.show()
    main.tabs.setCurrentWidget(main.rules_page)
    app.processEvents()
    assert main._rules_received is not None and main._rules_outline_received is main._rules_received
    main.timer.stop()
    main.coalesce.stop()
    yield main
    main.stop_views()
    engine.unsubscribe(main.listener)
    main.quitting = True
    main.close()
    engine.stop()
    app.processEvents()


def receive(window, monkeypatch, value):
    language = window._rules_context_held.language

    def received(*, lang):
        assert lang is language
        return value

    monkeypatch.setattr(window.engine, "rules_document_for_ui", received)
    window._invalidate_rules_document()
    window._sync_rules_document()
    assert window._rules_received.document is value
    assert window._rules_outline_received is window._rules_received
    return window._rules_received


def deny_acquisition(monkeypatch, window):
    def denied(*args, **kwargs):
        raise AssertionError("Navigation acquired a new source")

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


def test_glossary_in_the_real_outline_opens_the_received_section(window, app):
    from PySide6.QtCore import Qt

    root = window.rules_outline.topLevelItem(0)
    item = next(
        root.child(index)
        for index in range(root.childCount())
        if root.child(index).data(0, Qt.ItemDataRole.UserRole + 1) == "rules-glossary"
    )
    window.rules_outline.setCurrentItem(item)
    window._activate_rules_outline_item(item)
    app.processEvents()
    assert window.rules_view.verticalScrollBar().value() > 0
    assert "Lexique et légende des signes" in window.rules_view.toPlainText()


@pytest.mark.parametrize("app", ["fr", "en"], indirect=True)
@pytest.mark.parametrize("source", ["strategy", "squad"])
def test_glossary_from_real_help_keeps_local_help_and_returns_to_its_location(window, app, source, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QLabel, QMenu

    from emerit.app.rules_qt import GLOSSARY_LINK

    page = window.strategy_page if source == "strategy" else window.squad_page
    window.tabs.setCurrentWidget(page)
    if source == "strategy":
        page.show_subtab("plan")
    app.processEvents()
    monkeypatch.setattr(window.engine, "rules_document_for_ui", lambda **_: pytest.fail("reacquired warm glossary"))
    origin = window._location()
    if source == "strategy":
        page.help_button.setFocus()
        QTest.keyClick(page.help_button, Qt.Key.Key_Space)
        menu = page.help_button.menu()
        assert isinstance(menu, QMenu)
        assert menu.isVisible() and menu.activeAction().text() == i18n.tr(GLOSSARY_LINK)
        assert any(label.text() == page.help_text() for label in menu.findChildren(QLabel))
        QTest.keyClick(menu, Qt.Key.Key_Escape)
        assert window.tabs.currentWidget() is page and not menu.isVisible()
        QTest.keyClick(page.help_button, Qt.Key.Key_Space)
        QTest.keyClick(menu, Qt.Key.Key_Return)
    else:
        if not page.legend_button.isChecked():
            QTest.keyClick(page.legend_button, Qt.Key.Key_Space)
        assert page.sign_legend.isVisible() and page.glossary_button.isVisible()
        assert page.glossary_button.text() == i18n.tr(GLOSSARY_LINK)
        page.glossary_button.setFocus()
        QTest.keyClick(page.glossary_button, Qt.Key.Key_Space)
    app.processEvents()
    assert window.tabs.currentWidget() is window.rules_page
    assert window.rules_outline.currentItem().data(0, Qt.ItemDataRole.UserRole + 1) == "rules-glossary"
    assert window.focusWidget() is window.rules_view
    assert window.rules_view.verticalScrollBar().value() > 0
    window.back_shortcut.activated.emit()
    assert window.tabs.currentWidget() is page and window._location() == origin
    if source == "squad":
        assert page.legend_button.isChecked() and page.sign_legend.isVisible()


@pytest.mark.parametrize("interruption", ["none", "leave", "context", "newer_section"])
def test_cold_glossary_waits_for_its_document_and_respects_newer_navigation(window, app, monkeypatch, interruption):
    from PySide6.QtCore import Qt

    from emerit.app.rules_qt import RulesResult

    window.tabs.setCurrentWidget(window.strategy_page)
    window.engine.settings = replace(window.settings)  # retire the fixture's warm document
    pending = []
    original_request = window._request_view

    def hold_rules(key, compute, complete, *args, **kwargs):
        if key == "rules_document":
            pending.append((window._rules_inflight, complete))
        else:
            original_request(key, compute, complete, *args, **kwargs)

    monkeypatch.setattr(window, "_request_view", hold_rules)
    window.open_glossary()
    assert len(pending) == 1 and window._rules_received is None
    if interruption == "leave":
        window.back_shortcut.activated.emit()
    elif interruption == "context":
        window.engine.settings = replace(window.engine.settings)
    elif interruption == "newer_section":
        # An actual outline gesture after the receipt is painted takes priority
        # over the older request from another screen, including its deferred scroll.
        original_outline = window._render_rules_outline

        def activate_newer(received, guard):
            original_outline(received, guard)
            if received is not None and guard():
                item = window.rules_outline.topLevelItem(0).child(2)
                window.rules_outline.setCurrentItem(item)
                window._activate_rules_outline_item(item)

        monkeypatch.setattr(window, "_render_rules_outline", activate_newer)
    request, finish = pending[0]
    value = document(keys=("rules-first", "rules-glossary", "rules-third"))
    finish(RulesResult(request, "ok", value, NOW))
    if interruption == "context":
        new_request, new_finish = pending[1]
        new_finish(RulesResult(new_request, "ok", value, NOW))
    app.processEvents()
    assert window._pending_glossary is None
    if interruption == "leave":
        assert window.tabs.currentWidget() is window.strategy_page
    elif interruption == "context":
        current = window.rules_outline.currentItem()
        assert current is None or current.data(0, Qt.ItemDataRole.UserRole + 1) != "rules-glossary"
    else:
        key = window.rules_outline.currentItem().data(0, Qt.ItemDataRole.UserRole + 1)
        assert key == ("rules-third" if interruption == "newer_section" else "rules-glossary")
        assert_target_visible_near_top(window, "TARGET_3_A" if interruption == "newer_section" else "TARGET_2_A")


def test_game_term_is_found_in_the_received_rules_document(window, app):
    window.rules_find_entry.setText("Blight")
    window._find_rules_text(1, restart=True)
    app.processEvents()
    assert window._rules_find_matches
    assert window._rules_find_highlight is not None


@pytest.mark.parametrize("app", ["fr", "en"], indirect=True)
def test_market_questions_are_readable_by_keyboard_and_local_find(window, app, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    tree = window.rules_outline
    group = tree.topLevelItem(0).child(0)
    assert group.text(0) == i18n.tr("Par question")
    assert group.childCount() == 4 and group.isExpanded()
    for width in (944, 1536, 1920):
        window.resize(width, 850)
        app.processEvents()
        tree.reflow()
        for index in range(group.childCount()):
            item = group.child(index)
            rect = tree.visualItemRect(item)
            if tree.fontMetrics().horizontalAdvance(item.text(0)) > rect.width():
                assert rect.height() >= 2 * tree.fontMetrics().height()
            else:
                assert rect.height() >= tree.fontMetrics().height()
    window.resize(944, 760)
    app.processEvents()
    tree.setCurrentItem(group)
    tree.setFocus()
    with monkeypatch.context() as no_io:
        deny_acquisition(no_io, window)
        QTest.keyClick(tree, Qt.Key.Key_Left)
        assert not group.isExpanded()
        QTest.keyClick(tree, Qt.Key.Key_Right)
        for index in range(group.childCount()):
            QTest.keyClick(tree, Qt.Key.Key_Down)
            item = tree.currentItem()
            assert item is group.child(index)
            QTest.keyClick(tree, Qt.Key.Key_Return)
            app.processEvents()
            assert_target_visible_near_top(window, item.text(0))
        QTest.keyClick(window, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        app.processEvents()
        assert window.focusWidget() is window.rules_find_entry
        for query in (
            "demande nulle" if i18n.interface().source else "zero demand",
            "prix estimé" if i18n.interface().source else "estimated price",
            "où le minerai" if i18n.interface().source else "where did you mine the ore",
            "0 t",
            "influence",
        ):
            window.rules_find_entry.setText(query)
            assert window._find_rules_text(1, restart=True)
    tree.setCurrentItem(group)
    group.setExpanded(False)
    original = window._rules_received.document
    receive(window, monkeypatch, replace(original))
    replacement = tree.topLevelItem(0).child(0)
    assert tree.currentItem() is replacement and not replacement.isExpanded()


@pytest.mark.parametrize("app", ["fr", "en"], indirect=True)
def test_situation_links_open_the_activity_in_the_same_received_catalogue(window, app, monkeypatch):
    from PySide6.QtCore import QPoint, Qt, QUrl
    from PySide6.QtTest import QTest

    tree, view = window.rules_outline, window.rules_view
    root = tree.topLevelItem(0)
    situations, catalogue = root.child(1), root.child(2)
    assert situations.text(0) == i18n.tr("Par situation du système") and situations.isExpanded()
    assert catalogue.text(0) == i18n.tr("Par activité") and not catalogue.isExpanded()
    assert situations.childCount() == 3 and catalogue.childCount() > 3
    received = window._rules_received
    with monkeypatch.context() as no_io:
        deny_acquisition(no_io, window)
        for width in (944, 1536, 1920):
            window.resize(width, 760)
            tree.setCurrentItem(situations.child(0))
            tree.setFocus()
            QTest.keyClick(tree, Qt.Key.Key_Return)
            app.processEvents()
            assert_target_visible_near_top(window, situations.child(0).text(0))
            point = next(
                p
                for y in range(20, view.viewport().height(), 4)
                for x in range(4, view.viewport().width() // 2, 12)
                if view.anchorAt(p := QPoint(x, y)).startswith("#rules-activity-")
            )
            table = view.cursorForPosition(point).currentTable()
            for row in range(table.rows()):
                for column in range(table.columns()):
                    block = table.cellAt(row, column).firstCursorPosition().block()
                    bounds = view.document().documentLayout().blockBoundingRect(block)
                    for index in range(block.layout().lineCount()):
                        line = block.layout().lineAt(index).naturalTextRect().translated(bounds.topLeft())
                        assert 0 <= line.left() <= line.right() <= view.viewport().width()
        key = view.anchorAt(point)[1:]
        if i18n.interface().source:
            for _ in range(12):
                QTest.keyClick(window.focusWidget(), Qt.Key.Key_Tab)
                if window.focusWidget() is view and view.textCursor().hasSelection():
                    break
            assert view.textCursor().charFormat().anchorHref() == "#" + key
            QTest.keyClick(view, Qt.Key.Key_Return)
        else:
            QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=point)
        app.processEvents()
        item = tree.currentItem()
        assert item.parent() is catalogue and catalogue.isExpanded()
        assert item.data(0, Qt.ItemDataRole.UserRole + 1) == key
        assert window.focusWidget() is view
        assert 0 <= view.cursorRect(view.textCursor()).top() <= 70
        serial = window._rules_navigation_serial
        for url in ("https://example.invalid/#" + key, "#missing", "#"):
            window._open_rules_document_link(QUrl(url))
        assert serial == window._rules_navigation_serial and tree.currentItem() is item
        assert window._rules_received is received
    situations.setExpanded(False)
    receive(window, monkeypatch, replace(received.document))
    root = tree.topLevelItem(0)
    assert not root.child(1).isExpanded() and root.child(2).isExpanded()
    assert tree.currentItem().data(0, Qt.ItemDataRole.UserRole + 1) == key
    window.hide()
    serial = window._rules_navigation_serial
    window._open_rules_document_link(QUrl("#rules-situation-acquisition"))
    assert window._rules_navigation_serial == serial and not root.child(1).isExpanded()
    assert tree.currentItem().data(0, Qt.ItemDataRole.UserRole + 1) == key


def assert_target_visible_near_top(window, marker):
    cursor = window.rules_view.document().find(marker)
    assert not cursor.isNull()
    top = window.rules_view.cursorRect(cursor).top()
    assert 0 <= top <= 70, (marker, top, window.rules_view.verticalScrollBar().value())


@pytest.mark.parametrize("gesture", ["mouse", "return"])
def test_real_gesture_before_actual_reader_restore_keeps_destination_without_acquisition(
    window, app, monkeypatch, gesture
):
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtTest import QTest

    from emerit.app import system_sheet

    receive(window, monkeypatch, document("A"))
    app.processEvents()
    tree = window.rules_outline
    item = tree.topLevelItem(0).child(1)
    tree.setFocus()
    tree.setCurrentItem(item)
    point = tree.visualItemRect(item).center()
    assert tree.viewport().rect().contains(point)
    app.processEvents()
    observed = {"scheduled": 0, "entered": 0, "done": 0}

    class ObservedTimer:
        @staticmethod
        def singleShot(delay, context, callback):
            if context is window.rules_view and delay == 0:
                observed["scheduled"] += 1

                def actual_restore():
                    observed["entered"] += 1
                    callback()
                    observed["done"] += 1

                QTimer.singleShot(delay, context, actual_restore)
            else:
                QTimer.singleShot(delay, context, callback)

    monkeypatch.setattr(system_sheet, "QTimer", ObservedTimer)
    received = receive(window, monkeypatch, document("B"))
    assert observed == {"scheduled": 1, "entered": 0, "done": 0}
    initial_serial = window._rules_navigation_serial
    with monkeypatch.context() as no_io:
        deny_acquisition(no_io, window)
        assert observed["entered"] == 0
        if gesture == "mouse":
            QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=point, delay=0)
        else:
            QTest.keyClick(tree, Qt.Key.Key_Return, delay=0)
        assert observed == {"scheduled": 1, "entered": 0, "done": 0}
        assert window._rules_navigation_serial == initial_serial + 1
        assert window._rules_received is received
        app.processEvents()
        assert observed == {"scheduled": 1, "entered": 1, "done": 1}
        assert_target_visible_near_top(window, "TARGET_2_B")
        app.processEvents()
        assert_target_visible_near_top(window, "TARGET_2_B")


def test_two_native_gestures_keep_the_last_destination_after_layout(window, app, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    receive(window, monkeypatch, document("A"))
    app.processEvents()
    tree = window.rules_outline
    root = tree.topLevelItem(0)
    points = [tree.visualItemRect(root.child(index)).center() for index in (1, 2)]
    receive(window, monkeypatch, document("B"))
    before = window._rules_navigation_serial
    with monkeypatch.context() as no_io:
        deny_acquisition(no_io, window)
        for point in points:
            QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=point, delay=0)
        assert window._rules_navigation_serial == before + 2
        app.processEvents()
        assert_target_visible_near_top(window, "TARGET_3_B")


def test_arrow_selection_and_informative_root_do_not_navigate(window, app, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    receive(window, monkeypatch, document())
    app.processEvents()
    tree = window.rules_outline
    root = tree.topLevelItem(0)
    assert root.text(0) == "Rules A" and not root.flags() & Qt.ItemFlag.ItemIsSelectable
    tree.setCurrentItem(root.child(0))
    before = window._rules_navigation_serial
    with monkeypatch.context() as no_io:
        deny_acquisition(no_io, window)
        QTest.keyClick(tree, Qt.Key.Key_Down, delay=0)
        assert tree.currentItem().data(0, Qt.ItemDataRole.UserRole + 1) == "rules-second"
        window._activate_rules_outline_item(root)
        assert window._rules_navigation_serial == before
        assert window.rules_view.verticalScrollBar().value() == 0


def test_previous_document_keeps_its_own_tree_then_restores_selection_only_by_key(window, app, monkeypatch):
    from PySide6.QtCore import QPersistentModelIndex, Qt

    old = receive(window, monkeypatch, document("A"))
    app.processEvents()
    tree = window.rules_outline
    selected = tree.topLevelItem(0).child(1)
    tree.setCurrentItem(selected)
    persistent = QPersistentModelIndex(tree.indexFromItem(selected))
    window._invalidate_rules_document()
    assert window._rules_received is old and persistent.isValid()
    assert tree.topLevelItem(0).text(0) == "Rules A"
    assert window.rules_status.text().startswith("Document des règles à recalculer.")
    new = receive(window, monkeypatch, document("B"))
    assert new is not old and not persistent.isValid()
    assert tree.topLevelItem(0).text(0) == "Rules B"
    assert tree.currentItem().data(0, Qt.ItemDataRole.UserRole + 1) == "rules-second"
    assert window._rules_navigation_serial == 0
    receive(window, monkeypatch, document("C", keys=("rules-first", "rules-third")))
    assert tree.currentItem() is None


@pytest.mark.parametrize("change", ["replacement", "hidden", "context", "stop"])
def test_delayed_navigation_refuses_a_retired_owner(window, app, monkeypatch, change):
    old = receive(window, monkeypatch, document("A"))
    app.processEvents()
    callbacks, calls = [], []
    monkeypatch.setattr(window, "_defer_rules_navigation", callbacks.append)
    monkeypatch.setattr(window.rules_view, "scrollToAnchor", calls.append)
    assert window._navigate_rules_section(old, "rules-second")
    assert calls == ["rules-second"] and len(callbacks) == 1
    if change == "replacement":
        receive(window, monkeypatch, document("B"))
    elif change == "hidden":
        window.hide()
    elif change == "context":
        window.settings = replace(window.settings)
    else:
        window._stop_rules_document()
    callbacks[0]()
    assert calls == ["rules-second"]
    assert not window._navigate_rules_section(old, "rules-second")


def test_compatible_combat_paint_keeps_the_base_index_and_pending_gesture(window, app, monkeypatch):
    from PySide6.QtCore import QPersistentModelIndex

    received = receive(window, monkeypatch, document())
    app.processEvents()
    item = window.rules_outline.topLevelItem(0).child(1)
    persistent = QPersistentModelIndex(window.rules_outline.indexFromItem(item))
    callbacks, calls = [], []
    monkeypatch.setattr(window, "_defer_rules_navigation", callbacks.append)
    monkeypatch.setattr(window.rules_view, "scrollToAnchor", calls.append)
    assert window._navigate_rules_section(received, "rules-second")
    window._rules_combat_context = window._rules_context()
    window._rules_combat_fragment = "<p>Synthetic compatible combat update.</p>"
    with monkeypatch.context() as no_io:
        deny_acquisition(no_io, window)
        window._render_rules_document()
        assert window._rules_outline_received is received and persistent.isValid()
        callbacks[0]()
    assert calls == ["rules-second", "rules-second"]


def test_long_outline_title_reflows_with_actual_width_and_font_without_acquisition(window, app, monkeypatch):
    from PySide6.QtGui import QFont

    title = "A complete long section title that must remain readable when the outline is narrow"
    section = sheet.Section(title, key="rules-long-title")
    section.p("Synthetic complete content.")
    received = receive(
        window,
        monkeypatch,
        activities.RulesDocumentView.from_document(sheet.Document("Long titles", "", [], [section])),
    )
    app.processEvents()
    tree = window.rules_outline
    item = tree.topLevelItem(0).child(0)
    tree.setCurrentItem(item)
    before = window._rules_navigation_serial
    with monkeypatch.context() as no_io:
        deny_acquisition(no_io, window)
        window.rules_splitter.setSizes([180, 760])
        app.processEvents()
        narrow = tree.visualItemRect(item).height()
        assert narrow > 2 * tree.fontMetrics().lineSpacing()
        window.rules_splitter.setSizes([440, 500])
        app.processEvents()
        wide = tree.visualItemRect(item).height()
        assert wide < narrow
        font = QFont(tree.font())
        font.setPointSizeF(font.pointSizeF() + 5)
        tree.setFont(font)
        app.processEvents()
        assert tree.visualItemRect(item).height() > wide
        assert item.text(0) == title and tree.currentItem() is item
        assert window._rules_received is window._rules_outline_received is received
        assert window._rules_navigation_serial == before
