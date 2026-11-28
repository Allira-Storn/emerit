# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""The shared field owns validation without starting a route or changing its caller's focus."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QVBoxLayout, QWidget

from emerit import guide, i18n
from emerit.app import guide_qt, theme


@pytest.fixture(params=["fr", "en"])
def field(request: pytest.FixtureRequest) -> Iterator[guide_qt.CoordinatesField]:
    app = QApplication.instance() or QApplication([])
    previous = i18n.current()
    i18n.install(request.param)
    widget = guide_qt.CoordinatesField(place=lambda: "Synthetic body")
    try:
        yield widget
    finally:
        widget.close()
        widget.deleteLater()
        app.processEvents()
        i18n.install(previous)


@pytest.mark.parametrize("text", ["", "   "])
def test_optional_blank_is_valid_but_cannot_start_guidance(field: guide_qt.CoordinatesField, text: str) -> None:
    field.setText(text)
    go = QSignalSpy(field.go_requested)
    add = QSignalSpy(field.add_requested)
    assert field.validate()
    assert field.position() is None and not field.readout.text()
    assert not field.go_button.isEnabled() and not field.add_button.isEnabled()
    field.go()
    field.add()
    assert go.count() == add.count() == 0


def test_required_blank_uses_the_callers_translated_message_and_optional_validation_clears_it(
    field: guide_qt.CoordinatesField,
) -> None:
    from emerit.app.ground_qt import NO_POSITION_WORDS

    assert not field.validate(required=True, missing_words=NO_POSITION_WORDS)
    assert field.readout.text() == i18n.tr(NO_POSITION_WORDS)
    assert theme.color("danger") in field.readout.styleSheet()
    assert not field.go_button.isEnabled() and not field.add_button.isEnabled()
    assert field.validate()
    assert field.readout.text() == "" and field.readout.styleSheet() == theme.muted_style()


def test_required_default_and_clear_do_not_leave_a_stale_error(field: guide_qt.CoordinatesField) -> None:
    assert not field.validate(required=True)
    assert field.readout.text() == i18n.tr(guide_qt.REQUIRED_COORDINATES_WORDS)
    field.clear()
    assert field.readout.text() == ""
    assert field.readout.styleSheet() == theme.muted_style()


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("12,5,13", guide_qt.AMBIGUOUS_WORDS),
        ("unreadable", guide_qt.BAD_WORDS),
        ("91 / 4", guide_qt.BAD_WORDS),
        ("3 / 361", guide_qt.BAD_WORDS),
        ("nan / 4", guide_qt.BAD_WORDS),
    ],
)
def test_invalid_syntax_keeps_one_readout_and_never_uses_the_missing_message(
    field: guide_qt.CoordinatesField, text: str, words: str
) -> None:
    field.setText(text)
    before = field.readout.text()
    assert not field.validate(required=True, missing_words="Synthetic missing point")
    assert field.readout.text() == before == i18n.tr(words)
    assert theme.color("danger") in field.readout.styleSheet()
    assert field.position() is None
    assert not field.go_button.isEnabled() and not field.add_button.isEnabled()


@pytest.mark.parametrize("initial", ["", "12,5,13", "unreadable"])
def test_typing_a_correction_replaces_the_error_without_another_submission(
    field: guide_qt.CoordinatesField, initial: str
) -> None:
    field.setText(initial)
    assert not field.validate(required=True)
    go = QSignalSpy(field.go_requested)
    add = QSignalSpy(field.add_requested)
    field.show()
    field.activateWindow()
    field.edit.setFocus(Qt.FocusReason.OtherFocusReason)
    QApplication.processEvents()
    assert QApplication.activeWindow() is field and field.edit.hasFocus()
    field.edit.selectAll()
    QTest.keyClicks(field.edit, "-36.2150 / 70.6123")
    assert field.position() == (-36.215, 70.6123)
    assert field.readout.text() == i18n.tr(guide_qt.READ_WORDS).format(guide_qt.coordinates_text(-36.215, 70.6123))
    assert field.readout.styleSheet() == theme.muted_style()
    assert field.go_button.isEnabled() and field.add_button.isEnabled()
    assert field.validate(required=True)
    assert go.count() == add.count() == 0


@pytest.mark.parametrize("text", ["-36.2150 / 70.6123", "-36,2150 / 70,6123", "-36.2150 - 70.6123"])
def test_validation_uses_existing_syntax_without_normalizing_the_entry(
    field: guide_qt.CoordinatesField, text: str
) -> None:
    field.setText(text)
    assert field.validate(required=True)
    assert field.text() == text and field.position() == (-36.215, 70.6123)
    field.place = lambda: None
    assert field.validate(required=True)
    assert not field.go_button.isEnabled() and not field.add_button.isEnabled()


def test_validation_leaves_focus_to_the_caller_and_displays_missing_words_as_plain_text(
    field: guide_qt.CoordinatesField,
) -> None:
    host = QWidget()
    layout = QVBoxLayout(host)
    other = QLineEdit()
    layout.addWidget(field)
    layout.addWidget(other)
    host.resize(350, 180)
    host.show()
    host.activateWindow()
    other.setFocus(Qt.FocusReason.OtherFocusReason)
    QApplication.processEvents()
    try:
        assert QApplication.activeWindow() is host and other.hasFocus()
        words = "Synthetic <b>missing</b> coordinate: a long message that must wrap within the field."
        assert not field.validate(required=True, missing_words=words)
        QApplication.processEvents()
        assert other.hasFocus() and field.readout.text() == words
        assert field.readout.textFormat() == Qt.TextFormat.PlainText
        assert field.readout.heightForWidth(field.readout.width()) <= field.readout.height()
        assert field.readout.width() <= host.contentsRect().width()
    finally:
        field.setParent(None)
        host.close()
        host.deleteLater()


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Enter])
def test_dialog_still_requires_a_point_and_enter_goes_once_after_correction(
    field: guide_qt.CoordinatesField, key: Qt.Key
) -> None:
    calls: list[guide.Step] = []
    engine = SimpleNamespace(
        surface_status=lambda: None,
        clock=lambda: datetime(2026, 10, 8, 10, 0, tzinfo=UTC),
    )
    actions = SimpleNamespace(engine=engine, main=SimpleNamespace(), go_to=calls.append)
    dialog = guide_qt.CoordinatesDialog(actions)
    dialog.body.setEditText("Synthetic body")
    dialog.show()
    dialog.activateWindow()
    dialog.field.edit.setFocus(Qt.FocusReason.OtherFocusReason)
    QApplication.processEvents()
    try:
        assert QApplication.activeWindow() is dialog and dialog.field.edit.hasFocus()
        assert dialog.field.validate()
        assert not dialog.go_button.isEnabled() and not dialog.add_button.isEnabled()
        QTest.keyClick(dialog.field.edit, key)
        assert dialog.isVisible() and calls == []
        QTest.keyClicks(dialog.field.edit, "3 / 4")
        assert dialog.go_button.isEnabled() and dialog.add_button.isEnabled()
        assert dialog.go_button.isDefault() and not dialog.close_button.isDefault()
        QTest.keyClick(dialog.field.edit, key)
        assert len(calls) == 1 and not dialog.isVisible()
        assert (calls[0].latitude, calls[0].longitude) == (3.0, 4.0)
        assert calls[0].system_address is None and calls[0].radius is None
    finally:
        dialog.close()
        dialog.deleteLater()
