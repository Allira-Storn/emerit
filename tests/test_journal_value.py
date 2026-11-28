# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Keep long opaque journal status text visible and exactly copyable."""

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from tests import test_settings_frame as settings_tests

window = settings_tests.window


def test_native_journal_status_wraps_copies_and_releases_keyboard_focus(window):
    app = QApplication.instance()
    before = window.engine.settings_view()
    value = window.journal_label
    long_path = "D:\\Synthetic\\" + "LongDirectory<&é>" * 16 + "\\Journal"
    expected = long_path + "\nPending synthetic choice <unchanged> & read-only"
    window.show_settings("data")
    app.processEvents()
    value.setText(expected)
    window.settings_page.ensureWidgetVisible(value)
    for _ in range(4):
        app.processEvents()
    assert value.text() == value.toPlainText() == expected
    assert value.isReadOnly() and value.tabChangesFocus()
    assert value.document().size().height() <= value.viewport().height()
    assert value.horizontalScrollBar().maximum() == value.verticalScrollBar().maximum() == 0
    assert window.settings_page.scrolls["data"].horizontalScrollBar().maximum() == 0
    long_height = value.height()
    window.journal_button.setFocus()
    QTest.keyClick(window.journal_button, Qt.Key.Key_Backtab)
    assert value.hasFocus()
    QTest.keyClick(value, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClick(value, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert app.clipboard().text() == expected
    QTest.keyClicks(value, "must not be written")
    assert value.text() == expected
    QTest.keyClick(value, Qt.Key.Key_Tab)
    assert window.journal_button.hasFocus()
    value.setText("Short synthetic status")
    for _ in range(4):
        app.processEvents()
    assert value.document().size().height() <= value.viewport().height()
    assert value.height() < long_height
    assert value.text() == "Short synthetic status"
    assert window.engine.settings_view() == before
