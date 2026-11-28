# SPDX-License-Identifier: GPL-3.0-or-later
"""Find locally in one admitted Rules presentation without acquiring facts."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QPalette, QTextCharFormat, QTextCursor, QTextFormat
from PySide6.QtWidgets import QLineEdit, QPushButton, QTextEdit, QVBoxLayout, QWidget

from emerit import terms
from emerit.app import rules_find, theme
from emerit.app.fit import FlowLayout, WrapLabel
from emerit.i18n import N_, tr

FIELD = N_("Chercher dans le texte affiché")
PREVIOUS = N_("Occurrence précédente")
NEXT = N_("Occurrence suivante")
CLEAR = N_("Effacer")
NOT_FOUND = N_("Aucun résultat dans le texte affiché")
MATCH = N_("Occurrence {0} sur {1}")
WRAPPED_START = N_("Retour au début")
WRAPPED_END = N_("Retour à la fin")

_FIND_PROPERTY = int(QTextFormat.Property.UserProperty) + 1
_FIND_OWNER = "emerit.rules.find"


class _FindEntry(QLineEdit):
    previous_requested = Signal()

    def keyPressEvent(self, event: Any) -> None:
        if (
            event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and event.modifiers() == Qt.KeyboardModifier.ShiftModifier
        ):
            self.previous_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


@dataclass(frozen=True, eq=False)
class _Presentation:
    received: Any
    context: Any
    html: str
    document: Any
    revision: int
    interest: tuple[int, bool]


class RulesFindMixin:
    """Own one query, projection and auxiliary highlight on the GUI thread."""

    def _create_rules_find_reader(self) -> QWidget:
        self._rules_find_presentation: _Presentation | None = None
        self._rules_find_projection: rules_find.FindProjection | None = None
        self._rules_find_matches: tuple[tuple[int, int], ...] = ()
        self._rules_find_index: int | None = None
        self._rules_find_query_used: str | None = None
        self._rules_find_highlight: tuple[int, int] | None = None
        reader = QWidget()
        layout = QVBoxLayout(reader)
        layout.setContentsMargins(0, 0, 0, 0)
        bar = FlowLayout()
        self.rules_find_entry = _FindEntry()
        self.rules_find_entry.setMinimumWidth(0)
        self.rules_find_entry.setPlaceholderText(tr(FIELD))
        self.rules_find_entry.setAccessibleName(tr(FIELD))
        palette = self.rules_find_entry.palette()
        palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(theme.color("muted")))
        self.rules_find_entry.setPalette(palette)
        self.rules_find_previous, self.rules_find_next = QPushButton(tr(PREVIOUS)), QPushButton(tr(NEXT))
        for button, label in (
            (self.rules_find_previous, PREVIOUS),
            (self.rules_find_next, NEXT),
        ):
            button.setAccessibleName(tr(label))
            button.setToolTip(tr(label))
        self.rules_find_clear = QPushButton(tr(CLEAR))
        self.rules_find_status = WrapLabel()
        self.rules_find_status.setTextFormat(Qt.TextFormat.PlainText)
        self.rules_find_status.setStyleSheet(theme.muted_style())
        for widget in (self.rules_find_entry, self.rules_find_previous, self.rules_find_next, self.rules_find_clear):
            bar.addWidget(widget, 1 if widget is self.rules_find_entry else 0)
            widget.setEnabled(False)
        layout.addLayout(bar)
        layout.addWidget(self.rules_find_status)
        layout.addWidget(self.rules_view, 1)
        self.rules_find_entry.textChanged.connect(self._rules_find_query_changed)
        self.rules_find_entry.textEdited.connect(lambda _text: self._find_rules_text(1, restart=True))
        self.rules_find_entry.returnPressed.connect(lambda: self._find_rules_text(1))
        self.rules_find_entry.previous_requested.connect(lambda: self._find_rules_text(-1))
        self.rules_find_previous.clicked.connect(lambda: self._find_rules_text(-1))
        self.rules_find_next.clicked.connect(lambda: self._find_rules_text(1))
        self.rules_find_clear.clicked.connect(self._clear_rules_find)
        return reader

    def _current_rules_find(self) -> _Presentation | None:
        value = self._rules_find_presentation
        if (
            value is None
            or self._rules_stopping
            or self.quitting
            or value.interest != self._rules_interest
            or not self._rules_interest[1]
            or self.tabs.currentWidget() is not self.rules_page
            or not self.rules_page.isVisible()
            or not self.isVisible()
            or value.context is not self._rules_context_held
            or not self._rules_context_valid(value.context)
            or (value.received is not None and value.received is not self._rules_received)
            or value.html != self._rules_combat_html
            or value.document is not self.rules_view.document()
            or value.revision != value.document.revision()
        ):
            return None
        return value

    def _remove_rules_find_highlight(self) -> None:
        current = self.rules_view.extraSelections()
        retained = [selection for selection in current if selection.format.property(_FIND_PROPERTY) != _FIND_OWNER]
        if len(current) != len(retained):
            self.rules_view.setExtraSelections(retained)
        self._rules_find_highlight = None

    def _reset_rules_find_matches(self) -> None:
        self._rules_find_matches = ()
        self._rules_find_index = None
        self._rules_find_query_used = None
        self._remove_rules_find_highlight()
        self.rules_find_status.clear()

    def _update_rules_find_controls(self) -> None:
        value = self._current_rules_find()
        active = value is not None and value.document.characterCount() > 1
        query = self.rules_find_entry.text()
        can_find = active and bool(terms.fold(query))
        if self._rules_find_query_used == query and not self._rules_find_matches:
            can_find = False
        self.rules_find_entry.setEnabled(active)
        self.rules_find_previous.setEnabled(can_find)
        self.rules_find_next.setEnabled(can_find)
        self.rules_find_clear.setEnabled(bool(query) and not self._rules_stopping and not self.quitting)

    def _sync_rules_find_presentation(self, received: Any, guard: Callable[[], bool]) -> None:
        if not guard():
            return
        context, body = self._rules_context_held, self._rules_combat_html
        if not self._rules_context_valid(context) or type(body) is not str:
            self._rules_find_presentation = None
            self._rules_find_projection = None
            self._reset_rules_find_matches()
            self._update_rules_find_controls()
            return
        document = self.rules_view.document()
        previous = self._rules_find_presentation
        same = (
            previous is not None
            and previous.received is received
            and previous.context is context
            and previous.html == body
            and previous.document is document
            and previous.revision == document.revision()
            and previous.interest == self._rules_interest
        )
        if not same:
            self._rules_find_presentation = _Presentation(
                received, context, body, document, document.revision(), self._rules_interest
            )
            self._rules_find_projection = None
            self._reset_rules_find_matches()
        if guard():
            self._update_rules_find_controls()

    def _rules_find_query_changed(self, _text: str) -> None:
        if self._rules_find_query_used != _text:
            self._reset_rules_find_matches()
        self._update_rules_find_controls()

    def _find_rules_text(self, direction: int = 1, *, restart: bool = False) -> bool:
        value = self._current_rules_find()
        if value is None:
            return False
        query = self.rules_find_entry.text()
        if not terms.fold(query):
            self._clear_rules_find(keep_query=True)
            return False
        projection = self._rules_find_projection
        if projection is None:
            projection = rules_find.project_text(value.document.toRawText())
            if (
                sum(2 if ord(character) > 0xFFFF else 1 for character in projection.raw_text)
                != value.document.characterCount() - 1
            ):
                return False
            self._rules_find_projection = projection
        matches = rules_find.find_ranges(projection, query)
        old = self._rules_find_index
        reusable = not restart and self._rules_find_query_used == query and self._rules_find_matches == matches
        wrapped = False
        if matches:
            if reusable and old is not None and 0 <= old < len(matches):
                wanted = old + (1 if direction >= 0 else -1)
                wrapped = len(matches) > 1 and not 0 <= wanted < len(matches)
                index = wanted % len(matches)
            else:
                index = 0 if direction >= 0 else len(matches) - 1
        else:
            index = None
        self._rules_find_matches, self._rules_find_index, self._rules_find_query_used = matches, index, query
        self._rules_navigation_serial += 1
        serial = self._rules_navigation_serial
        translate = value.context.language.tr
        if index is None:
            self._remove_rules_find_highlight()
            self.rules_find_status.setText(translate(NOT_FOUND))
            self._update_rules_find_controls()
            self._preserve_rules_reading(value, serial)
            return False
        status = translate(MATCH).format(index + 1, len(matches))
        if wrapped:
            status += " · " + translate(WRAPPED_START if direction >= 0 else WRAPPED_END)
        self.rules_find_status.setText(status)
        start, end = matches[index]

        def apply() -> None:
            if (
                serial != self._rules_navigation_serial
                or self._current_rules_find() is not value
                or self.rules_find_entry.text() != query
            ):
                return
            self._remove_rules_find_highlight()
            cursor = QTextCursor(value.document)
            cursor.setPosition(start)
            cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
            selection = QTextEdit.ExtraSelection()
            selection.cursor = cursor
            selection.format = QTextCharFormat()
            palette = self.rules_view.palette()
            selection.format.setBackground(palette.brush(QPalette.ColorRole.Highlight))
            selection.format.setForeground(palette.brush(QPalette.ColorRole.HighlightedText))
            selection.format.setProperty(_FIND_PROPERTY, _FIND_OWNER)
            self.rules_view.setExtraSelections([*self.rules_view.extraSelections(), selection])
            self._rules_find_highlight = (start, end)
            cursor.clearSelection()
            cursor.setPosition(start)
            self.rules_view.setTextCursor(cursor)
            self.rules_view.ensureCursorVisible()

        apply()
        self._defer_rules_navigation(apply)
        self._update_rules_find_controls()
        return True

    def _preserve_rules_reading(self, value: _Presentation, serial: int) -> None:
        """Retain the reading state received by a non-moving explicit gesture."""
        cursor = QTextCursor(self.rules_view.textCursor())
        vertical, horizontal = self.rules_view.verticalScrollBar(), self.rules_view.horizontalScrollBar()
        position = vertical.value(), horizontal.value()

        def finish() -> None:
            if serial != self._rules_navigation_serial or self._current_rules_find() is not value:
                return
            self._remove_rules_find_highlight()
            current = self.rules_view.textCursor()
            if (current.position(), current.anchor()) != (cursor.position(), cursor.anchor()):
                self.rules_view.setTextCursor(cursor)
            vertical.setValue(position[0])
            horizontal.setValue(position[1])

        self._defer_rules_navigation(finish)

    def _clear_rules_find(self, *, keep_query: bool = False) -> None:
        if self._rules_stopping or self.quitting or not self._rules_interest[1]:
            return
        value = self._current_rules_find()
        self._rules_navigation_serial += 1
        serial = self._rules_navigation_serial
        if not keep_query:
            previous = self.rules_find_entry.blockSignals(True)
            try:
                self.rules_find_entry.clear()
            finally:
                self.rules_find_entry.blockSignals(previous)
        self._reset_rules_find_matches()
        self._update_rules_find_controls()
        if value is not None:
            self._preserve_rules_reading(value, serial)

    def _focus_rules_find(self) -> None:
        if self._current_rules_find() is not None and self.rules_find_entry.isEnabled():
            self.rules_find_entry.setFocus(Qt.FocusReason.ShortcutFocusReason)
            self.rules_find_entry.selectAll()
