# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Read one owned log excerpt without moving the reader on each Collection update."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from emerit.app import collection_log, theme
from emerit.app.collection_health_qt import CollectionContext, CollectionResult
from emerit.app.fit import FlowLayout, WrapLabel, bounded_resize
from emerit.i18n import N_

COPY_ACTION = N_("Copier pour un rapport de bug…")
COPY_TITLE = N_("Aperçu du journal technique")
COPY_LABEL = N_("Copier")
CANCEL_LABEL = N_("Annuler")
COPY_SUCCESS = N_("Extrait copié dans le presse-papiers.")
COPY_EXPIRED = N_("Cet aperçu n’est plus disponible. Ferme-le et ouvre un nouvel aperçu.")
COPY_FAILED = N_("Copie impossible. Réessaie.")


def _label() -> WrapLabel:
    label = WrapLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


class CollectionLogPanel(QWidget):
    """Keep cause and excerpt scope visible while its reading controls are folded."""

    def __init__(self) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        header = QHBoxLayout()
        self.fold = QToolButton()
        self.fold.setCheckable(True)
        self.fold.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.fold.setArrowType(Qt.ArrowType.RightArrow)
        self.counter, self.status, self.note = _label(), _label(), _label()
        self.note.setStyleSheet(theme.muted_style())
        header.addWidget(self.fold)
        header.addWidget(self.counter, 1)
        layout.addLayout(header)
        layout.addWidget(self.status)
        layout.addWidget(self.note)
        self.body = QWidget()
        column = QVBoxLayout(self.body)
        column.setContentsMargins(0, 0, 0, 0)
        controls = FlowLayout()
        self.errors_only = QCheckBox()
        self.folder = QPushButton()
        self.copy_report = QPushButton()
        controls.addWidget(self.errors_only)
        controls.addWidget(self.folder)
        controls.addWidget(self.copy_report)
        column.addLayout(controls)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setMaximumBlockCount(400)
        self.text.setMinimumHeight(4 * self.text.fontMetrics().lineSpacing() + 2 * self.text.frameWidth())
        column.addWidget(self.text, 1)
        layout.addWidget(self.body, 1)
        self.body.hide()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self._painted_text = ""
        self._callbacks = None

    def reset_controls(self, guard: Callable[[], bool]) -> bool:
        with QSignalBlocker(self.fold), QSignalBlocker(self.errors_only):
            for button in (self.fold, self.errors_only):
                if not guard():
                    return False
                button.setChecked(False)
        return guard()

    def show_view(
        self,
        view: Mapping[str, Any],
        guard: Callable[[], bool],
        on_change: Callable[[], None],
        on_folder: Callable[[], None] | None,
        *,
        on_copy: Callable[[], None] | None = None,
        copy_label: str = "",
    ) -> bool:
        opened = self.fold.isChecked()
        changes = [
            (self.fold.setText, view["title"]),
            (self.counter.setText, view["counter"]),
            (self.errors_only.setText, view["filter_label"]),
            (self.folder.setText, view["folder_label"]),
            (self.folder.setEnabled, on_folder is not None),
            (self.copy_report.setText, copy_label),
            (self.copy_report.setEnabled, on_copy is not None),
            (self.status.setText, view["status"]),
            (self.status.setVisible, bool(view["status"])),
            (self.note.setText, view["note"]),
            (self.note.setVisible, bool(view["note"])),
            (self.body.setVisible, opened),
            (self.fold.setArrowType, Qt.ArrowType.DownArrow if opened else Qt.ArrowType.RightArrow),
        ]
        for setter, value in changes:
            if not guard():
                return False
            setter(value)
        if not guard():
            return False
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Expanding if opened else QSizePolicy.Policy.Maximum,
        )
        if opened and view["text"] != self._painted_text:
            horizontal, vertical = self.text.horizontalScrollBar(), self.text.verticalScrollBar()
            x, y, bottom = horizontal.value(), vertical.value(), vertical.value() == vertical.maximum()
            if not guard():
                return False
            self.text.setPlainText(view["text"])
            if not guard():
                return False
            self._painted_text = view["text"]
            for scrollbar, value in ((horizontal, x), (vertical, vertical.maximum() if bottom else y)):
                if not guard():
                    return False
                scrollbar.setValue(value)
        if not guard():
            return False
        if self._callbacks is not None:
            for signal, callback in self._callbacks:
                signal.disconnect(callback)
        if not guard():
            return False

        def changed(_checked: bool = False) -> None:
            if guard():
                on_change()

        def folder(_checked: bool = False) -> None:
            if guard() and on_folder is not None:
                on_folder()

        def preview(_checked: bool = False) -> None:
            if guard() and on_copy is not None:
                on_copy()

        self._callbacks = (
            (self.fold.toggled, changed),
            (self.errors_only.toggled, changed),
            (self.folder.clicked, folder),
            (self.copy_report.clicked, preview),
        )
        for signal, callback in self._callbacks:
            if not guard():
                return False
            signal.connect(callback)
        return guard()


@dataclass(frozen=True, eq=False)
class CollectionLogDocument:
    context: CollectionContext
    token: int
    at: datetime
    fragment: collection_log.LogFragment | None
    read_state: str | None
    previous: bool
    legacy_text: str | None


@dataclass(frozen=True, eq=False)
class CollectionLogCopy:
    """The admitted local preview remains separate from subsequent reader polls."""

    context: CollectionContext
    log_path: str
    text: str


class _CopyPreviewEditor(QPlainTextEdit):
    """Keep reading and selection, with clipboard effects owned by the dialog."""

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.matches(QKeySequence.StandardKey.Copy) or event.matches(QKeySequence.StandardKey.Cut):
            event.accept()
            return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802 - Qt API
        event.accept()

    def copy(self) -> None:
        """A selected subset is not the admitted clipboard payload."""

    def cut(self) -> None:
        """The preview is read-only and never owns a partial clipboard effect."""


class CollectionLogCopyPreview(QDialog):
    """Copy one frozen, masked plain-text payload only after its final RAM guard."""

    def __init__(
        self,
        parent: QWidget,
        snapshot: CollectionLogCopy,
        guard: Callable[[CollectionLogCopy, CollectionLogCopyPreview], bool],
    ) -> None:
        super().__init__(parent)
        self.snapshot = snapshot
        self._guard = guard
        self._retired = False
        self._copying = False
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        lang = snapshot.context.language
        self.setWindowTitle(lang.tr(COPY_TITLE))
        bounded_resize(self, 800, 680)
        layout = QVBoxLayout(self)
        self.editor = _CopyPreviewEditor()
        self.editor.setFont(parent.collection_log_panel.text.font())
        self.editor.setReadOnly(True)
        self.editor.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.editor.setPlainText(snapshot.text)
        layout.addWidget(self.editor, 1)
        self.status = _label()
        layout.addWidget(self.status)
        buttons = FlowLayout()
        self.copy_button = QPushButton(lang.tr(COPY_LABEL))
        self.cancel_button = QPushButton(lang.tr(CANCEL_LABEL))
        for button in (self.copy_button, self.cancel_button):
            button.setAutoDefault(False)
            button.setDefault(False)
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.copy_button.clicked.connect(self.copy)
        self.cancel_button.clicked.connect(self.reject)
        self.finished.connect(self._finished)

    def _finished(self, _result: int) -> None:
        self._retired = True

    def _expire(self) -> None:
        if self._retired:
            return
        self._retired = True
        self.copy_button.setEnabled(False)
        self.status.setText(self.snapshot.context.language.tr(COPY_EXPIRED))

    def copy(self) -> None:
        if self._retired or self._copying:
            return
        if not self._guard(self.snapshot, self):
            self._expire()
            return
        self._copying = True
        try:
            clipboard = QApplication.clipboard()
            if not self._guard(self.snapshot, self):
                self._expire()
                return
            clipboard.setText(self.snapshot.text)
        except Exception:
            if self._guard(self.snapshot, self):
                self.status.setText(self.snapshot.context.language.tr(COPY_FAILED))
            else:
                self._expire()
        else:
            if self._guard(self.snapshot, self):
                self.status.setText(self.snapshot.context.language.tr(COPY_SUCCESS))
            else:
                self._expire()
        finally:
            self._copying = False


class CollectionLogMixin:
    """Only the existing worker supplies contents; controls read its owned RAM document."""

    def _init_collection_log(self) -> None:
        self._collection_log_document = None
        self._collection_log_controls_context = None
        self._collection_log_render = 0
        self._collection_log_preview = None
        self._collection_log_copy_open_generation = 0

    def _collection_log_path(self, context: CollectionContext) -> Path:
        return context.window_settings.log_dir / "emerit.log"

    def _valid_collection_log_document(self, document: CollectionLogDocument | None) -> bool:
        if (
            document is None
            or document is not self._collection_log_document
            or not self._collection_valid(document.context)
        ):
            return False
        fragment = document.fragment
        return (
            fragment is None
            or fragment.path is None
            or str(fragment.path) == str(self._collection_log_path(document.context))
        )

    def _receive_collection_log(self, result: Any) -> bool:
        if (
            not isinstance(result, CollectionResult)
            or result.token != self._collection_view_token
            or not self._collection_valid(result.context)
        ):
            return False
        previous = self._collection_log_document
        old = previous.fragment if self._valid_collection_log_document(previous) else None
        fragment = result.log_fragment
        if fragment is not None and not isinstance(fragment, collection_log.LogFragment):
            return False
        if fragment is not None and fragment.path is not None:
            if str(fragment.path) != str(self._collection_log_path(result.context)):
                return False
        state = "not_read" if result.failed else fragment.state if fragment is not None else "legacyunknown"
        keep = (
            old is not None
            and old.state == "ok"
            and state in {"not_read", "missing", "unreadable"}
            and (fragment is None or fragment.path == old.path)
        )
        document = CollectionLogDocument(
            result.context,
            result.token,
            previous.at if keep else result.now,
            old if keep else None if result.failed else fragment,
            state,
            keep,
            None if fragment is not None or result.failed else result.log if isinstance(result.log, str) else None,
        )
        self._collection_log_document = document
        self._render_collection_log()
        return self._valid_collection_log_document(document)

    def _render_collection_log(self, *, initial: bool = False) -> None:
        if self._collection_stopping or self.quitting or (not initial and not self.activity_page.isVisible()):
            return
        context = self._collection_context()
        if not self._collection_valid(context):
            return
        document = self._collection_log_document
        if document is not None and not self._valid_collection_log_document(document):
            self._collection_log_document = document = None
        self._collection_log_render += 1
        generation = self._collection_log_render

        def guard() -> bool:
            return (
                generation == self._collection_log_render
                and self._collection_valid(context)
                and document is self._collection_log_document
                and (document is None or self._valid_collection_log_document(document))
            )

        remembered = self._collection_log_controls_context
        if remembered is None or not self._collection_valid(remembered):
            if not self.collection_log_panel.reset_controls(guard):
                return
            self._collection_log_controls_context = context
        view = collection_log.log_view(
            document.fragment if document else None,
            errors_only=self.collection_log_panel.errors_only.isChecked(),
            lang=context.language,
            legacy_text=document.legacy_text if document else None,
            read_state=document.read_state if document else None,
            previous=document.previous if document else False,
            received_at=document.at if document else None,
        )
        can_open = document is not None and document.fragment is not None and isinstance(document.fragment.path, Path)
        can_copy = can_open and document.fragment.state == "ok" and isinstance(document.fragment.text, str)
        if self.collection_log_panel.show_view(
            view,
            guard,
            self._render_collection_log,
            (lambda current=document: self._open_collection_log_folder(current)) if can_open else None,
            on_copy=(lambda current=document: self._open_collection_log_copy(current)) if can_copy else None,
            copy_label=context.language.tr(COPY_ACTION),
        ):
            self._collection_log_display = view

    def _open_collection_log_folder(self, document: CollectionLogDocument) -> None:
        if not self._valid_collection_log_document(document):
            return
        fragment = document.fragment
        if fragment is not None and isinstance(fragment.path, Path):
            self._open_path(fragment.path.parent)

    def _valid_collection_log_copy(self, snapshot: CollectionLogCopy, dialog: CollectionLogCopyPreview) -> bool:
        return (
            self._collection_log_preview is dialog
            and dialog.snapshot is snapshot
            and not dialog._retired
            and self._collection_valid(snapshot.context)
            and snapshot.log_path == str(self._collection_log_path(snapshot.context))
        )

    def _open_collection_log_copy(self, document: CollectionLogDocument) -> None:
        if not self._valid_collection_log_document(document):
            return
        self._collection_log_copy_open_generation += 1
        generation = self._collection_log_copy_open_generation
        fragment = document.fragment
        if fragment is None or not isinstance(fragment.path, Path):
            return
        text = collection_log.log_copy_text(
            fragment,
            errors_only=self.collection_log_panel.errors_only.isChecked(),
            lang=document.context.language,
            read_state=document.read_state,
            previous=document.previous,
            received_at=document.at,
        )
        if (
            text is None
            or generation != self._collection_log_copy_open_generation
            or not self._valid_collection_log_document(document)
        ):
            return
        snapshot = CollectionLogCopy(document.context, str(fragment.path), text)
        dialog = CollectionLogCopyPreview(self, snapshot, self._valid_collection_log_copy)
        if (
            dialog.editor.toPlainText() != text
            or generation != self._collection_log_copy_open_generation
            or not self._valid_collection_log_document(document)
        ):
            dialog.reject()
            return
        old = self._collection_log_preview
        if old is not None:
            old.reject()
        if (
            generation != self._collection_log_copy_open_generation
            or self._collection_log_preview is not None
            or not self._valid_collection_log_document(document)
        ):
            dialog.reject()
            return
        self._collection_log_preview = dialog

        def finished(_result: int) -> None:
            if self._collection_log_preview is dialog:
                self._collection_log_preview = None

        dialog.finished.connect(finished)
        dialog.open()
