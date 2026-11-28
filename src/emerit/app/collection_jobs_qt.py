# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""A task table keeps the reader's selection and viewport across owned updates."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from PySide6.QtCore import QItemSelectionModel, QSignalBlocker, Qt
from PySide6.QtWidgets import QGridLayout, QGroupBox, QScrollArea, QVBoxLayout, QWidget

from emerit.app import collection_jobs_view, present, theme
from emerit.app.collection_health_qt import CollectionContext, CollectionResult, _detach
from emerit.app.collection_jobs_view import task_key
from emerit.app.fit import WrapLabel, WrappingWidget
from emerit.app.tables_qt import DataTable
from emerit.i18n import Lang
from emerit.msg import Msg


@dataclass(frozen=True, eq=False)
class CollectionJobDocument:
    context: CollectionContext
    token: int
    now: datetime
    jobs: tuple[Mapping[str, Any], ...]


@dataclass(frozen=True, eq=False)
class CollectionJobRoute:
    context: CollectionContext
    health_token: int
    health_receipt: Any
    job_name: str


@dataclass(frozen=True)
class _JobWish:
    context: CollectionContext
    job_name: str
    serial: int


def _plain() -> WrapLabel:
    label = WrapLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


class CollectionJobDetail(QGroupBox):
    """Show the selected task's complete text with ordinary scrolling for long summaries."""

    def __init__(self) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = WrappingWidget()
        column = QVBoxLayout(body)
        self.empty, self.name, self.description = _plain(), _plain(), _plain()
        theme.set_font(self.name, "body", bold=True)
        for label in (self.empty, self.name, self.description):
            column.addWidget(label)
        self.facts_body = QWidget()
        grid = QGridLayout(self.facts_body)
        grid.setContentsMargins(0, 0, 0, 0)
        self.facts = []
        for row in range(5):
            label, value = _plain(), _plain()
            grid.addWidget(label, row, 0, Qt.AlignmentFlag.AlignTop)
            grid.addWidget(value, row, 1, Qt.AlignmentFlag.AlignTop)
            self.facts.append((label, value))
        grid.setColumnStretch(1, 1)
        column.addWidget(self.facts_body)
        self.summary_label, self.summary, self.note = _plain(), _plain(), _plain()
        theme.set_font(self.summary_label, "body", bold=True)
        self.note.setStyleSheet(theme.muted_style())
        for label in (self.summary_label, self.summary, self.note):
            column.addWidget(label)
        column.addStretch(1)
        self.scroll.setWidget(body)
        layout.addWidget(self.scroll)
        self._detail_key = None

    def show_view(self, view: Mapping[str, Any], guard: Callable[[], bool], *, key: str | None = None) -> bool:
        reading = self.scroll.verticalScrollBar().value() if key == self._detail_key else 0
        changes = [(self.setTitle, view["title"])]
        for name in ("empty", "name", "description", "summary_label", "summary", "note"):
            label, text = getattr(self, name), view[name]
            changes.extend(((label.setText, text), (label.setVisible, bool(text))))
        changes.append((self.facts_body.setVisible, bool(view["fields"])))
        for index, (label, value) in enumerate(self.facts):
            pair = view["fields"][index] if index < len(view["fields"]) else ("", "")
            changes.extend(((label.setText, pair[0]), (value.setText, pair[1])))
        for setter, value in changes:
            if not guard():
                return False
            setter(value)
        if not guard():
            return False
        self._detail_key = key
        self.scroll.verticalScrollBar().setValue(reading)
        return guard()


class CollectionJobsMixin:
    """Keep one owned RAM document for both the task table and its selected detail."""

    def _init_collection_jobs(self) -> None:
        self._collection_job_document = None
        self._collection_job_wish = None
        self._collection_job_serial = 0
        self._collection_job_render = 0
        self._collection_job_selecting = False

    def _job_document_valid(self, document: CollectionJobDocument | None) -> bool:
        return (
            document is not None
            and document is self._collection_job_document
            and self._collection_valid(document.context)
        )

    def _selected_collection_job(self) -> str | None:
        rows = self.jobs_table.selectionModel().selectedRows(0)
        return self.jobs_table.row_key(rows[0].row()) if len(rows) == 1 else None

    def _render_collection_job_detail(self, *, initial: bool = False) -> None:
        if self._collection_stopping or self.quitting or (not initial and not self.activity_page.isVisible()):
            return
        context = self._collection_context()
        if not self._collection_valid(context):
            return
        document = self._collection_job_document
        if document is not None and not self._job_document_valid(document):
            self._collection_job_document = document = None
            self._collection_job_wish = None
        key = self._selected_collection_job()
        matches = [job for job in document.jobs if task_key(job.get("name")) == key] if document and key else []
        job = matches[0] if len(matches) == 1 else None
        self._collection_job_render += 1
        generation = self._collection_job_render
        # The empty shell has no business timestamp to acquire or infer.
        now = document.now if document is not None else datetime.min
        view = collection_jobs_view.job_detail(job, now, lang=context.language)

        def guard() -> bool:
            return (
                self._collection_valid(context)
                and generation == self._collection_job_render
                and document is self._collection_job_document
                and key == self._selected_collection_job()
            )

        if self.collection_job_detail.show_view(view, guard, key=key if job else None):
            self._collection_job_detail_view = view

    def _on_collection_job_selection(self, *_args: Any) -> None:
        if not self._collection_job_selecting:
            self._collection_job_wish = None
        self._render_collection_job_detail()

    def _apply_collection_job_document(self, result: CollectionResult) -> bool:
        def guard() -> bool:
            return self._collection_valid(result.context) and result.token == self._collection_view_token

        if not guard():
            return False
        raw = (result.dashboard or {}).get("jobs") or []
        document = CollectionJobDocument(
            result.context, result.token, result.now, tuple(_detach(job) for job in raw if isinstance(job, Mapping))
        )
        rows = collection_jobs_view.job_rows(document.jobs, document.now, lang=document.context.language)
        if not guard() or not self.jobs_table.show_jobs(rows, language=document.context.language, guard=guard):
            return False
        if not guard():
            return False
        self._collection_job_document = document
        self._consume_collection_job_wish()
        if not guard() or document is not self._collection_job_document:
            return False
        self._render_collection_job_detail()
        return guard()

    def _collection_job_routes(self, stamp: tuple[CollectionContext, int, datetime]) -> dict[str, CollectionJobRoute]:
        context, token, _ = stamp
        received = self._collection_health
        if (
            not self._collection_valid(context)
            or received is None
            or received[0] is not context
            or received[1] != token
            or token != self._collection_health_token
        ):
            return {}
        jobs = received[3].get("jobs") or []
        counts = Counter(task_key(job.get("name")) for job in jobs if isinstance(job, Mapping))
        return {
            name: CollectionJobRoute(context, token, received, name)
            for job in jobs
            if isinstance(job, Mapping)
            and (name := task_key(job.get("name"))) is not None
            and counts[name] == 1
            and job.get("network") is False
            and job.get("last_status") == "erreur"
        }

    def on_collection_job_route(self, route: Any) -> None:
        if (
            not isinstance(route, CollectionJobRoute)
            or not self._collection_valid(route.context)
            or route.health_token != self._collection_health_token
            or route.health_receipt is not self._collection_health
        ):
            return
        jobs = route.health_receipt[3].get("jobs") or []
        matching = [job for job in jobs if isinstance(job, Mapping) and task_key(job.get("name")) == route.job_name]
        if len(matching) != 1 or matching[0].get("network") is not False or matching[0].get("last_status") != "erreur":
            self._collection_job_wish = None
            self.show_collection()
            return
        document = self._collection_job_document
        if (
            self._job_document_valid(document)
            and sum(task_key(job.get("name")) == route.job_name for job in document.jobs) != 1
        ):
            self._collection_job_wish = None
            self.show_collection()
            return
        self._collection_job_serial += 1
        self._collection_job_wish = _JobWish(route.context, route.job_name, self._collection_job_serial)
        self.show_collection()
        self._consume_collection_job_wish()

    def _consume_collection_job_wish(self) -> None:
        wish, document = self._collection_job_wish, self._collection_job_document
        if wish is None:
            return
        if not self._collection_valid(wish.context):
            self._collection_job_wish = None
            return
        if not self._job_document_valid(document):
            return
        self._collection_job_wish = None
        if sum(task_key(job.get("name")) == wish.job_name for job in document.jobs) != 1:
            return
        self._collection_job_selecting = True
        try:
            if self.jobs_table.select_address(None, key=wish.job_name):
                if self._job_document_valid(document) and self._collection_valid(wish.context):
                    self.jobs_table.setFocus(Qt.FocusReason.OtherFocusReason)
        finally:
            self._collection_job_selecting = False
        self._render_collection_job_detail()


class CollectionJobsTable(DataTable):
    """Select task identities without installing system actions or durable preferences."""

    def __init__(self, main: Any, *, language: Lang) -> None:
        super().__init__(main, facet="collection", row_actions=False, columns_key=None)
        self.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        self.show_jobs([], language=language, guard=lambda: True)

    def show_jobs(self, rows: Sequence[Mapping[str, Any]], *, language: Lang, guard: Callable[[], bool]) -> bool:
        """Reconcile the choice made at apply time, without taking focus or ensuring visibility."""
        if not guard():
            return False
        selection = self.selectionModel()
        chosen = selection.selectedRows(0)
        old_keys = Counter(self.row_key(row) for row in range(self.rowCount()))
        key = self.row_key(chosen[0].row()) if len(chosen) == 1 else None
        if task_key(key) is None or old_keys[key] != 1:
            key = None
        current = selection.currentIndex()
        column = current.column() if len(chosen) == 1 and current.row() == chosen[0].row() else 0
        vertical, horizontal = self.verticalScrollBar(), self.horizontalScrollBar()
        reading = vertical.value(), horizontal.value()

        def say(value: Any) -> str:
            if isinstance(value, Msg):
                return language.tr(value.template)
            return "" if value is None else str(value)

        with QSignalBlocker(self), QSignalBlocker(selection):
            if not guard():
                return False
            self.say = say
            self.fill(
                tuple(Msg(text) for text in present.JOB_COLUMNS),
                rows,
                numeric={2, 3},
                column_help={index: Msg(text) for index, text in enumerate(present.JOB_COLUMN_HELP)},
            )
            if not guard():
                return False
            selection.clear()
            matches = [row for row in range(self.rowCount()) if key is not None and self.row_key(row) == key]
            if len(matches) == 1:
                row = matches[0]
                if not guard():
                    return False
                selection.setCurrentIndex(
                    self.model().index(row, max(0, min(column, self.columnCount() - 1))),
                    QItemSelectionModel.SelectionFlag.NoUpdate,
                )
                if not guard():
                    return False
                selection.select(
                    self.model().index(row, 0),
                    QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows,
                )
            elif not guard():
                return False
            # Selection changes may scroll the view internally. Restore reading afterwards.
            for scrollbar, value in ((vertical, reading[0]), (horizontal, reading[1])):
                if not guard():
                    return False
                scrollbar.setValue(value)
        return guard()
