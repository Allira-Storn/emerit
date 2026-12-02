# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Collection cards paint detached, owned observations without acquiring resources."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGridLayout, QGroupBox, QPushButton, QVBoxLayout

from emerit import i18n
from emerit.app import collection_log, frame_view, theme
from emerit.app.fit import WrapLabel, WrappingWidget

KEYS = ("journals", "players", "database", "jobs")
EMPTY_TIME = datetime.min.replace(tzinfo=UTC)
_INVALID_FACT = object()


def _label() -> WrapLabel:
    value = WrapLabel()
    value.setTextFormat(Qt.TextFormat.PlainText)
    return value


class CollectionHealthPanel(WrappingWidget):
    """Four ordinary cards wrap into four, two or one columns at their actual width."""

    def __init__(self, parent: Any = None) -> None:
        super().__init__(parent)
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(8)
        self.cards, self.statuses, self.details, self.actions = {}, {}, {}, {}
        self._columns = 0
        for key in KEYS:
            card = QGroupBox()
            column = QVBoxLayout(card)
            status, details = _label(), _label()
            theme.set_font(status, "body", bold=True)
            details.setStyleSheet(theme.muted_style())
            button = QPushButton()
            button.hide()
            column.addWidget(status)
            column.addWidget(details)
            column.addStretch(1)
            column.addWidget(button, alignment=Qt.AlignmentFlag.AlignLeft)
            self.cards[key], self.statuses[key], self.details[key], self.actions[key] = card, status, details, button
        self._arrange()

    def _arrange(self) -> None:
        room = self.width() - self.grid.contentsMargins().left() - self.grid.contentsMargins().right()
        columns = 4 if room >= 1224 else 2 if room >= 608 else 1
        if columns != self._columns:
            for key in KEYS:
                self.grid.removeWidget(self.cards[key])
            for index, key in enumerate(KEYS):
                self.grid.addWidget(self.cards[key], index // columns, index % columns)
            for index in range(4):
                self.grid.setColumnStretch(index, int(index < columns))
            self._columns = columns
            self.updateGeometry()
        self._fit_height()

    def resizeEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        self._arrange()
        super().resizeEvent(event)

    def show_view(self, view: Mapping[str, Any], guard: Callable[[], bool], action: Callable[[], None]) -> bool:
        """Check ownership before every mutator, including callbacks created for an old document."""
        for item in view["cards"]:
            key = item["key"]
            button = self.actions[key]
            for setter, value in (
                (self.cards[key].setTitle, item["title"]),
                (self.statuses[key].setText, item["status"]),
                (self.details[key].setText, "\n".join(item["lines"])),
                (button.setText, item["action"]["label"] if item["action"] else ""),
                (button.setVisible, item["action"] is not None),
            ):
                if not guard():
                    return False
                setter(value)
            if not guard():
                return False
            if getattr(button, "_collection_connected", False):
                button.clicked.disconnect()
                button._collection_connected = False
            if item["action"] is not None:
                button.clicked.connect(lambda _checked=False, valid=guard, run=action: run() if valid() else None)
                button._collection_connected = True
        self._arrange()
        return guard()


@dataclass(frozen=True, eq=False)
class CollectionContext:
    owner: Any
    window_settings: Any
    engine_settings: Any
    paths: tuple[str, ...]
    language: i18n.Lang


@dataclass(frozen=True)
class CollectionResult:
    context: CollectionContext
    token: int
    now: datetime
    dashboard: Mapping[str, Any] | None = None
    log: str = ""
    failed: bool = False
    log_fragment: collection_log.LogFragment | None = None


def _detach(value: Any) -> Any:
    """Keep only the small, primitive observation tree consumed by the presenter."""
    if value is None or type(value) in (str, int, float, bool):
        return value
    if isinstance(value, Mapping):
        return {key: _detach(item) for key, item in value.items() if type(key) is str}
    if isinstance(value, (list, tuple)):
        return [_detach(item) for item in value]
    return _INVALID_FACT


class CollectionHealthMixin:
    """Receive one full native health feed; keep SQL summaries on the existing view worker."""

    def _init_collection_health(self) -> None:
        self._collection_stopping = False
        self._collection_health_token = 0
        self._collection_view_token = 0
        self._collection_health = None
        self._collection_database = None
        self._collection_display = None

    def _collection_context(self) -> CollectionContext:
        owner = self.engine
        return CollectionContext(
            owner,
            self.settings,
            owner.settings,
            (
                str(self.settings.data_dir),
                str(self.settings.db_path),
                str(self.settings.journal_dir),
                str(owner.settings.data_dir),
                str(owner.settings.db_path),
                str(owner.settings.journal_dir),
            ),
            i18n.interface(),
        )

    def _collection_valid(self, context: CollectionContext) -> bool:
        if self._collection_stopping or self.quitting or context.owner is not self.engine:
            return False
        if context.owner.stop_event.is_set():
            return False
        current = self._collection_context()
        return (
            context.window_settings is current.window_settings
            and context.engine_settings is current.engine_settings
            and context.paths == current.paths
            and context.language is current.language
        )

    def _capture_collection_health(self) -> tuple[CollectionContext, int, datetime]:
        self._collection_health_token += 1
        context = self._collection_context()
        return context, self._collection_health_token, context.owner.clock()

    def _receive_collection_health(self, health: Any, stamp: tuple[CollectionContext, int, datetime]) -> None:
        context, token, now = stamp
        if token != self._collection_health_token or not self._collection_valid(context):
            return
        values = health if isinstance(health, Mapping) else {}
        keys = (
            "collecting",
            "other_collector",
            "journal",
            "journal_missing",
            "last_journal_at",
            "retention_ok",
            "initial_import_active",
            "counters",
            "eddn_enabled",
            "offline",
            "write_failure",
            "writer_stopped",
            "jobs_enabled",
            "started_at",
            "jobs",
            "warnings",
        )
        received = _detach({key: values[key] for key in keys if key in values})
        if token != self._collection_health_token or not self._collection_valid(context):
            return
        self._collection_health = (context, token, now, received)
        self._render_collection_health()

    def _render_collection_health(self, *, initial: bool = False) -> None:
        """Paint from RAM only; timestamps and language belong to the acquired observations."""
        if self._collection_stopping or self.quitting:
            return
        if not initial and not self.activity_page.isVisible():
            return
        context = self._collection_context()
        if not self._collection_valid(context):
            return
        health_token = self._collection_health_token
        health, database, now = None, None, EMPTY_TIME
        received = self._collection_health
        if received is not None and self._collection_valid(received[0]):
            _, token, now, health = received
            if token != self._collection_health_token:
                health = None
        summary = self._collection_database
        if summary is not None and self._collection_valid(summary[0]):
            database, now = summary[2], max(now, summary[1])
        view = frame_view.collection_health_view(health, now, database=database, language=context.language)

        def guard() -> bool:
            return (
                self._collection_valid(context)
                and health_token == self._collection_health_token
                and received is self._collection_health
                and summary is self._collection_database
            )

        def journal_action() -> None:
            if guard() and view["cards"][0]["action"] is not None:
                self.show_journal_setting()

        if not self.collection_health_panel.show_view(view, guard, journal_action):
            return
        for setter, value in (
            (self.collection_overview.setText, view["overview"]),
            (self.collection_warnings.setText, "\n".join(view["warnings"])),
            (self.collection_warnings.setVisible, bool(view["warnings"])),
        ):
            if not guard():
                return
            setter(value)
        if guard():
            self._collection_display = view

    def _request_collection_activity(
        self, *, log_reader: Callable[[Any], collection_log.LogFragment] | None = None
    ) -> None:
        context = self._collection_context()
        if not self._collection_valid(context):
            return
        self._collection_view_token += 1
        token = self._collection_view_token
        log_path = self.settings.log_dir / "emerit.log"

        def compute() -> CollectionResult:
            if token != self._collection_view_token or not self._collection_valid(context):
                return CollectionResult(context, token, EMPTY_TIME, failed=True)
            try:
                dashboard = context.owner.dashboard()
                if token != self._collection_view_token or not self._collection_valid(context):
                    return CollectionResult(context, token, EMPTY_TIME, failed=True)
                fragment = log_reader(log_path) if log_reader is not None else None
                if log_reader is not None and not isinstance(fragment, collection_log.LogFragment):
                    raise TypeError("The explicit log reader must return a typed fragment")
                log = fragment.text if fragment is not None else self._log_tail(path=log_path)
                if token != self._collection_view_token or not self._collection_valid(context):
                    return CollectionResult(context, token, EMPTY_TIME, failed=True)
                return CollectionResult(
                    context, token, context.owner.clock(), _detach(dashboard), log, log_fragment=fragment
                )
            except Exception:  # noqa: BLE001 - the owned failure retains only its own previous summary
                if token != self._collection_view_token or not self._collection_valid(context):
                    return CollectionResult(context, token, EMPTY_TIME, failed=True)
                return CollectionResult(context, token, context.owner.clock(), failed=True)

        self._request_view("activity", compute, self._apply_activity)

    def _receive_collection_activity(self, result: Any) -> bool:
        if (
            not isinstance(result, CollectionResult)
            or result.token != self._collection_view_token
            or not self._collection_valid(result.context)
        ):
            return False
        if result.failed:
            previous = self._collection_database
            if (
                previous is not None
                and self._collection_valid(previous[0])
                and isinstance(previous[2].get("status"), Mapping)
            ):
                self._collection_database = (previous[0], previous[1], {**previous[2], "previous": True})
            else:
                self._collection_database = (
                    result.context,
                    result.now,
                    {"status": None, "at": None, "previous": False, "failed": True},
                )
        else:
            dashboard = result.dashboard if isinstance(result.dashboard, Mapping) else {}
            self._collection_database = (
                result.context,
                result.now,
                {
                    "at": dashboard.get("at"),
                    "status": dashboard.get("status"),
                    "previous": False,
                    "uncertain_discord_alerts": dashboard.get("uncertain_discord_alerts"),
                },
            )
        self._render_collection_health()
        return (
            not result.failed and self._collection_valid(result.context) and result.token == self._collection_view_token
        )
