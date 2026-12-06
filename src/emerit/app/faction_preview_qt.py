# SPDX-License-Identifier: GPL-3.0-or-later
"""A small local faction preview with one owned worker and a RAM-only detail."""

from __future__ import annotations

from threading import Event
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from emerit import i18n
from emerit.app import faction_preview, settings_view, theme
from emerit.app.fit import WrapLabel, WrappingWidget, bounded_resize
from emerit.app.tab_workspace import exposed
from emerit.app.tables_qt import DataTable
from emerit.i18n import tr

VIEW_KEY = "settings-faction-preview"


def _label(text: str = "") -> QLabel:
    label = WrapLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(
        Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
    )
    label.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    return label


class FactionPresenceDialog(QDialog):
    """Show exactly the received presences without a reader or navigation action."""

    def __init__(self, main: Any, snapshot: faction_preview.Snapshot) -> None:
        super().__init__(main)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setSizeGripEnabled(True)
        self.lang = i18n.interface()
        values = settings_view.faction_preview_view(snapshot, self.lang, include_rows=True)
        self.setWindowTitle(values["title"])
        layout = QVBoxLayout(self)
        self.heading = _label(values["title"])
        theme.set_font(self.heading, "title")
        layout.addWidget(self.heading)
        self.read_at = _label(values["read_at"])
        layout.addWidget(self.read_at)
        self.help = _label(values["help"])
        layout.addWidget(self.help)
        self.empty = _label(values["empty"])
        self.empty.setVisible(bool(values["empty"]))
        layout.addWidget(self.empty)
        self.table = DataTable(main, facet="overview", row_actions=False, say=str)
        self.table.fill(values["columns"], values["rows"], numeric={2})
        layout.addWidget(self.table, 1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.close_button = QPushButton(tr("Fermer"))
        self.close_button.clicked.connect(self.reject)
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)
        bounded_resize(self, 880, 560)


class FactionPreviewMixin:
    """Settings owns the widgets; Main owns and stops the reused ViewWorker."""

    def _build_faction_preview(self) -> QWidget:
        if hasattr(self, "_faction_preview_serial"):
            self._cancel_faction_preview(drop_snapshot=True)
        self._faction_preview_serial = getattr(self, "_faction_preview_serial", 0) + 1
        self._faction_preview_cancel = None
        self._faction_preview_pending = None
        self._faction_preview_worker = None
        self._faction_preview_exposure = None
        self._faction_preview_cache_context = None
        self._faction_preview_snapshot = None
        self._faction_preview_dialog = None
        self._faction_preview_stopping = False
        holder = WrappingWidget()
        self._faction_preview_owner = (id(self), id(holder), id(self.squadron_faction))
        owner = self._faction_preview_owner
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        self.faction_preview_name = _label()
        self.faction_preview_button = QPushButton()
        self.faction_preview_button.clicked.connect(self._open_faction_presence)
        self.faction_preview_date = _label()
        self.faction_preview_help = _label(tr(settings_view.FACTION_PREVIEW_HELP))
        layout.addWidget(self.faction_preview_name)
        layout.addWidget(self.faction_preview_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.faction_preview_date)
        layout.addWidget(self.faction_preview_help)
        self.faction_preview_box = holder
        self.squadron_faction.textChanged.connect(lambda _text: self._faction_preview_edited(owner))
        self.squadron_faction.editingFinished.connect(lambda: self._finish_faction_preview(owner))
        self._render_faction_preview()
        return holder

    def _faction_preview_context(self) -> tuple[Any, ...] | None:
        """Describe visible ownership in RAM only, including the exact untrimmed field."""
        try:
            page = getattr(self, "settings_page", None)
            if (
                not hasattr(self, "faction_preview_box")
                or self._faction_preview_stopping
                or getattr(self, "quitting", False)
                or page is None
                or self.engine.stop_event.is_set()
                or not self.isVisible()
                or not exposed(self.tabs, page)
                or not page.isVisible()
                or page.section != "squadron"
            ):
                return None
            return (
                id(self.engine),
                id(self.engine.settings),
                id(self.settings),
                str(self.engine.settings.db_path),
                self.squadron_faction.text(),
            )
        except RuntimeError:
            return None

    def _close_faction_presence(self) -> None:
        dialog = self._faction_preview_dialog
        self._faction_preview_dialog = None
        if dialog is not None:
            dialog.reject()

    def _cancel_faction_preview(self, *, drop_snapshot: bool) -> None:
        self._faction_preview_serial += 1
        if self._faction_preview_cancel is not None:
            self._faction_preview_cancel.set()
        self._faction_preview_cancel = None
        self._faction_preview_pending = None
        self._faction_preview_worker = None
        self._faction_preview_exposure = None
        if drop_snapshot:
            self._faction_preview_snapshot = None
            self._faction_preview_cache_context = None
        self._close_faction_presence()

    def _faction_preview_edited(self, owner: tuple[int, ...]) -> None:
        if owner != self._faction_preview_owner:
            return
        self._cancel_faction_preview(drop_snapshot=True)
        self._render_faction_preview()

    def _finish_faction_preview(self, owner: tuple[int, ...]) -> None:
        if owner != self._faction_preview_owner:
            return
        context = self._faction_preview_context()
        snapshot = self._faction_preview_snapshot
        if context == self._faction_preview_cache_context and snapshot is not None and snapshot.status == "received":
            return
        if self._faction_preview_pending is None:
            self._sync_faction_preview(force=True, owner=owner)

    def _render_faction_preview(self) -> None:
        """Translate a compatible admitted snapshot without SQL, files or a clock."""
        if not hasattr(self, "faction_preview_box"):
            return
        context = self._faction_preview_context()
        if context is not None and (
            self._faction_preview_cache_context is not None
            and self._faction_preview_cache_context != context
            or self._faction_preview_pending is not None
            and self._faction_preview_pending["context"] != context
        ):
            self._cancel_faction_preview(drop_snapshot=True)
        elif context is None:
            self._close_faction_presence()
        raw = self.squadron_faction.text()
        self.faction_preview_box.setVisible(bool(raw.strip()))
        self.faction_preview_button.hide()
        self.faction_preview_date.hide()
        self.faction_preview_help.setText(tr(settings_view.FACTION_PREVIEW_HELP))
        if not raw.strip():
            return
        lang = i18n.interface()
        dialog = self._faction_preview_dialog
        if dialog is not None and dialog.lang.code != lang.code:
            self._close_faction_presence()
        snapshot = self._faction_preview_snapshot
        if self._faction_preview_pending is not None:
            name = tr("Recherche dans les données locales…")
        elif snapshot is not None and self._faction_preview_cache_context == self._faction_preview_context():
            values = settings_view.faction_preview_view(snapshot, lang)
            name = values["name"]
            if snapshot.count is not None:
                self.faction_preview_button.setText(values["button"])
                self.faction_preview_button.show()
            self.faction_preview_date.setText(values["read_at"])
            self.faction_preview_date.setVisible(bool(values["read_at"]))
        elif context is None:
            name = tr("Aperçu local indisponible.")
        else:
            name = tr("Termine la saisie pour consulter les données locales.")
        self.faction_preview_name.setText(name)

    def _sync_faction_preview(
        self, *, hidden: bool = False, force: bool = False, owner: tuple[int, ...] | None = None
    ) -> None:
        if not hasattr(self, "faction_preview_box") or (owner is not None and owner != self._faction_preview_owner):
            return
        context = None if hidden else self._faction_preview_context()
        if context is None:
            if self._faction_preview_exposure is not None:
                self._cancel_faction_preview(drop_snapshot=False)
            return
        if not context[-1].strip():
            self._cancel_faction_preview(drop_snapshot=True)
            self._render_faction_preview()
            return
        pending_worker = self._faction_preview_worker
        if self._faction_preview_pending is not None and (
            pending_worker is not getattr(self, "faction_views", None)
            or getattr(pending_worker, "_stopping", True) is not False
            or self.engine.stop_event.is_set()
        ):
            self._cancel_faction_preview(drop_snapshot=False)
        if not force and context == self._faction_preview_exposure:
            self._render_faction_preview()
            return
        if self._faction_preview_cache_context is not None and context != self._faction_preview_cache_context:
            self._cancel_faction_preview(drop_snapshot=True)
        self._faction_preview_exposure = context
        if not force and self._faction_preview_snapshot is not None and context == self._faction_preview_cache_context:
            self._render_faction_preview()
            return
        self._cancel_faction_preview(drop_snapshot=False)
        self._faction_preview_exposure = context
        worker = getattr(self, "faction_views", None)
        engine, settings = self.engine, self.engine.settings
        raw = context[-1]
        if worker is None or getattr(worker, "_stopping", True) is not False or engine.stop_event.is_set():
            self._faction_preview_snapshot = faction_preview.Snapshot(raw, "unavailable")
            self._faction_preview_cache_context = context
            self._render_faction_preview()
            return
        cancelled = Event()
        self._faction_preview_cancel = cancelled
        self._faction_preview_worker = worker
        ticket = {"serial": self._faction_preview_serial, "owner": self._faction_preview_owner, "context": context}
        self._faction_preview_pending = ticket
        self._render_faction_preview()

        def stopped() -> bool:
            return cancelled.is_set() or engine.stop_event.is_set() or getattr(worker, "_stopping", True) is not False

        def compute() -> dict[str, Any]:
            try:
                result = engine.squadron_faction_preview(raw, expected_settings=settings, cancelled=stopped)
            except Exception:
                result = faction_preview.Snapshot(raw, "unavailable")
            return {"ticket": ticket, "snapshot": result}

        def apply(result: Any) -> None:
            if (
                self._faction_preview_pending != ticket
                or self._faction_preview_exposure != context
                or self._faction_preview_context() != context
                or getattr(self, "faction_views", None) is not worker
                or stopped()
                or type(result) is not dict
                or type(result.get("ticket")) is not dict
            ):
                return
            incoming = result["ticket"]
            if type(incoming.get("serial")) is not int or incoming != ticket:
                return
            snapshot = result.get("snapshot")
            if not faction_preview.valid(snapshot, raw):
                snapshot = faction_preview.Snapshot(raw, "unavailable")
            self._faction_preview_pending = None
            self._faction_preview_cancel = None
            self._faction_preview_snapshot = snapshot
            self._faction_preview_cache_context = context
            self._render_faction_preview()

        self._appliers[VIEW_KEY] = apply
        if self._faction_preview_context() == context and self._faction_preview_pending == ticket and not stopped():
            worker.request(VIEW_KEY, compute)

    def _open_faction_presence(self) -> None:
        context = self._faction_preview_context()
        snapshot = self._faction_preview_snapshot
        if (
            context is None
            or context != self._faction_preview_cache_context
            or snapshot is None
            or snapshot.count is None
            or self._faction_preview_pending is not None
        ):
            return
        if self._faction_preview_dialog is not None:
            self._faction_preview_dialog.raise_()
            return
        dialog = FactionPresenceDialog(self, snapshot)
        self._faction_preview_dialog = dialog

        def finished(_result: int) -> None:
            if self._faction_preview_dialog is dialog:
                self._faction_preview_dialog = None
            if self._faction_preview_context() == context and self._faction_preview_snapshot is snapshot:
                self.faction_preview_button.setFocus(Qt.FocusReason.OtherFocusReason)

        dialog.finished.connect(finished)
        dialog.open()
