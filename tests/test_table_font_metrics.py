# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Native metric events renew delegated widths without reloading rows or overriding manual choices."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from types import MethodType, SimpleNamespace
from typing import Any

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QFont, QFontDatabase, QFontMetrics
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

from emerit import i18n, markets, terms
from emerit.app import ground_qt, markets_qt, sessions_view, strategy_tables, tables_qt
from emerit.msg import say
from tests.test_markets_location import data as market_data
from tests.test_sessions_window_formats import _view

NOW = datetime(2026, 9, 29, 12, tzinfo=UTC)


class _Bar:
    def __init__(self, owner: _Recorder, name: str, value: int, maximum: int = 300) -> None:
        self.owner, self.name, self.position, self.maximum = owner, name, value, maximum

    def value(self) -> int:
        self.owner.trace.append(("read", self.name, self.position))
        return self.position

    def setValue(self, value: int) -> None:  # noqa: N802 - Qt protocol
        self.position = min(max(value, 0), self.maximum)
        self.owner.trace.append(("restore", self.name, value, self.position))


class _Recorder:
    """Exercise the actual helpers without allocating a table for every guard."""

    def __init__(self) -> None:
        self._metric_measure_ready = True
        self._metric_measure_pending = False
        self.sizing = True
        self.columns = 7
        self.content = "initial"
        self.trace: list[Any] = []
        self.horizontal = _Bar(self, "horizontal", 90)
        self.vertical = _Bar(self, "vertical", 80)
        self.next_ranges = (300, 300)
        self.during_measure: Any = None

    def columnCount(self) -> int:  # noqa: N802 - Qt protocol
        self.trace.append(("columns", self.columns))
        return self.columns

    def horizontalScrollBar(self) -> _Bar:  # noqa: N802 - Qt protocol
        self.trace.append("horizontal")
        return self.horizontal

    def verticalScrollBar(self) -> _Bar:  # noqa: N802 - Qt protocol
        self.trace.append("vertical")
        return self.vertical

    def _schedule_metric_measure(self) -> None:
        tables_qt.DataTable._schedule_metric_measure(self)

    def _remeasure_metrics(self) -> None:
        tables_qt.DataTable._remeasure_metrics(self)

    def _measure(self) -> None:
        assert self._metric_measure_pending is False
        self.trace.append(("measure", self.columns, self.content))
        self.horizontal.maximum, self.vertical.maximum = self.next_ranges
        self.horizontal.position = self.vertical.position = 0
        if self.during_measure is not None:
            self.during_measure()


@pytest.fixture
def queued(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, Any, Any]]:
    calls: list[tuple[int, Any, Any]] = []
    monkeypatch.setattr(tables_qt, "QTimer", SimpleNamespace(singleShot=lambda *args: calls.append(args)))
    return calls


@pytest.mark.parametrize("ready", (None, False, True))
@pytest.mark.parametrize("sizing", (False, True))
def test_scheduler_only_queues_ready_delegated_tables(queued: list[Any], ready: bool | None, sizing: bool) -> None:
    table = _Recorder()
    table.sizing = sizing
    if ready is None:
        del table._metric_measure_ready
    else:
        table._metric_measure_ready = ready
    table._schedule_metric_measure()
    expected = ready is True and sizing
    assert table._metric_measure_pending is expected and not table.trace
    assert len(queued) == int(expected)
    if expected:
        delay, context, callback = queued[0]
        assert delay == 0 and context is table and callback.__self__ is table
        assert callback.__func__ is _Recorder._remeasure_metrics


@pytest.mark.parametrize("requests", (1, 2, 30))
def test_queued_request_is_coalesced_and_uses_the_current_content(queued: list[Any], requests: int) -> None:
    table = _Recorder()
    for _ in range(requests):
        table._schedule_metric_measure()
    assert len(queued) == 1 and table._metric_measure_pending
    table.columns, table.content = 3, "replacement"
    queued[0][2]()
    assert ("measure", 3, "replacement") in table.trace
    assert not table._metric_measure_pending and len(queued) == 1
    before = list(table.trace)
    queued[0][2]()
    assert table.trace == before
    table._schedule_metric_measure()
    assert len(queued) == 2


@pytest.mark.parametrize("pending", (None, False, True))
@pytest.mark.parametrize("guard", ("not_ready", "missing_ready", "external", "zero_columns"))
def test_callback_consumes_unavailable_requests_without_native_access_or_retry(
    queued: list[Any], pending: bool | None, guard: str
) -> None:
    table = _Recorder()
    if pending is None:
        del table._metric_measure_pending
    else:
        table._metric_measure_pending = pending
    if guard == "not_ready":
        table._metric_measure_ready = False
    elif guard == "missing_ready":
        del table._metric_measure_ready
    elif guard == "external":
        table.sizing = False
    else:
        table.columns = 0
    table._remeasure_metrics()
    assert not getattr(table, "_metric_measure_pending", False) and not queued
    assert table.trace == ([("columns", 0)] if pending is True and guard == "zero_columns" else [])


@pytest.mark.parametrize("maximums", ((300, 300), (31, 17), (0, 0)))
def test_override_runs_between_scroll_capture_and_native_range_restoration(maximums: tuple[int, int]) -> None:
    table = _Recorder()
    table._metric_measure_pending = True
    table.next_ranges = maximums
    table._remeasure_metrics()
    assert table.trace == [
        ("columns", 7),
        "horizontal",
        "vertical",
        ("read", "horizontal", 90),
        ("read", "vertical", 80),
        ("measure", 7, "initial"),
        ("restore", "horizontal", 90, min(90, maximums[0])),
        ("restore", "vertical", 80, min(80, maximums[1])),
    ]
    assert table.horizontal.position == min(90, maximums[0])
    assert table.vertical.position == min(80, maximums[1])


def test_new_metric_event_during_dispatch_gets_one_fresh_request(queued: list[Any]) -> None:
    table = _Recorder()
    table._schedule_metric_measure()
    table.during_measure = table._schedule_metric_measure
    queued[0][2]()
    assert table._metric_measure_pending and len(queued) == 2
    table.during_measure = None
    table.content = "newer"
    queued[0][2]()
    queued[1][2]()
    assert [entry for entry in table.trace if isinstance(entry, tuple) and entry[0] == "measure"] == [
        ("measure", 7, "initial"),
        ("measure", 7, "newer"),
    ]
    assert not table._metric_measure_pending and len(queued) == 2


class _Ledger(tables_qt.DataTable):
    def __init__(self, main: Any) -> None:
        self.measurements = 0
        self.paints: list[tuple[int, int, int]] = []
        self.metric_events: list[tuple[str, int, int, bool]] = []
        super().__init__(main, facet="measures")

    def _measure(self) -> None:
        self.measurements += 1
        super()._measure()

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt API
        super().changeEvent(event)
        if getattr(self, "_metric_measure_ready", False) and event.type() in (
            QEvent.Type.FontChange,
            QEvent.Type.ApplicationFontChange,
        ):
            self.metric_events.append(
                (
                    event.type().name,
                    self.font().pointSize(),
                    self.horizontalHeader().font().pointSize(),
                    self._metric_measure_pending,
                )
            )

    def paintEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        if self.columnCount():
            column = self.columnCount() - 1
            header = self.horizontalHeader()
            self.paints.append((self.font().pointSize(), self.columnWidth(column), header.sectionSizeHint(column)))
        super().paintEvent(event)


def _settle(app: QApplication) -> None:
    for _ in range(4):
        app.processEvents()


def _font(widget: Any, points: int) -> None:
    font = QFont(widget.font())
    font.setPointSize(points)
    widget.setFont(font)


def _snapshot(table: Any) -> tuple[Any, ...]:
    rows = tuple(
        tuple(
            (
                id(item),
                item.text(),
                item.toolTip(),
                item.data(Qt.ItemDataRole.UserRole),
                item.data(tables_qt.NAME_ROLE),
                item.data(tables_qt.KEY_ROLE),
                getattr(item, "key", None),
                item.checkState(),
                item.textAlignment(),
            )
            for column in range(table.columnCount())
            if (item := table.item(row, column)) is not None
        )
        for row in range(table.rowCount())
    )
    header = table.horizontalHeader()
    return (
        rows,
        tuple(table.keys),
        tuple(table.labels),
        tuple(table.helps),
        tuple(table.numeric),
        tuple(table.isColumnHidden(column) for column in range(table.columnCount())),
        tuple(table.isRowHidden(row) for row in range(table.rowCount())),
        table.currentItem(),
        table.currentColumn(),
        header.sortIndicatorSection(),
        header.sortIndicatorOrder(),
        tuple((index.row(), index.column()) for index in table.selectedIndexes()),
        dict(table.choices),
        table.needle,
    )


def _ledger_projection() -> dict[str, Any]:
    view = _view()
    row = view["ledger"][0]
    view["ledger"] = [dict(row, session_id=index, star_system=f"Synthetic {index:02}") for index in range(64)]
    return sessions_view.tables(view)["ledger"]


@pytest.mark.skipif(os.name != "nt", reason="Windows offscreen fonts")
def test_missing_offscreen_face_can_be_loaded_when_qt_refuses_the_font_path(monkeypatch):
    from PySide6.QtGui import QRawFont

    from tests.conftest import ensure_windows_fonts

    native_face = QRawFont.fromFont
    register = QFontDatabase.addApplicationFontFromData
    registrations = []

    def resolve(font):
        return native_face(font) if registrations else QRawFont()

    def receive(data):
        font_id = register(data)
        registrations.append(font_id)
        return font_id

    monkeypatch.setattr(QRawFont, "fromFont", staticmethod(resolve))
    monkeypatch.setattr(QFontDatabase, "addApplicationFont", staticmethod(lambda path: -1))
    monkeypatch.setattr(QFontDatabase, "addApplicationFontFromData", staticmethod(receive))
    try:
        ensure_windows_fonts()
        assert registrations and all(font_id >= 0 for font_id in registrations)
    finally:
        for font_id in registrations:
            QFontDatabase.removeApplicationFont(font_id)


@pytest.fixture
def native_setup(monkeypatch: pytest.MonkeyPatch) -> Iterator[QApplication]:
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)

    monkeypatch.setattr(ground_qt, "datetime", FixedDatetime)
    monkeypatch.setattr(markets_qt, "datetime", FixedDatetime)
    monkeypatch.setattr(markets_qt.MarketsPanel, "_now", lambda _self: NOW)
    app = QApplication.instance() or QApplication([])
    assert app.platformName() == "offscreen"
    before_font, before_language, before_terms = app.font(), i18n.current(), terms.language()
    if os.name == "nt":
        from tests.conftest import ensure_windows_fonts

        ensure_windows_fonts()
    app.setFont(QFont("Segoe UI", 9))
    yield app
    app.setFont(before_font)
    i18n.install(before_language)
    terms.install(before_terms)
    _settle(app)


def test_four_native_clients_preserve_facts_and_owner_boundaries_across_metric_events(
    native_setup: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = native_setup
    persisted: dict[str, str] = {}
    actions: list[Any] = []
    main = SimpleNamespace(
        engine=SimpleNamespace(),
        _ui_state=lambda key: persisted.get(key),
        _persisted=persisted,
        _persist=lambda key, value: persisted.__setitem__(key, value),
        open_system=lambda *args, **kwargs: actions.append((args, kwargs)),
        _copy_name=lambda value: actions.append(("copy", value)),
    )
    ledger = _Ledger(main)
    strategy = strategy_tables.StrategyTable(main, "power", say=say, cards_of=lambda _address: [])
    ground = ground_qt.GroundTable(main)
    market = markets_qt.MarketsPanel(main, lambda name: name)
    hosts = (ledger, strategy, ground, market)
    assert len(hosts) == 4
    fill_calls: list[Any] = []
    real_fill = ledger.fill

    def fill(_self: Any, *args: Any, **kwargs: Any) -> None:
        fill_calls.append((args, kwargs))
        real_fill(*args, **kwargs)

    monkeypatch.setattr(ledger, "fill", MethodType(fill, ledger))
    common_market: list[str] = []
    monkeypatch.setattr(market.table, "_measure", lambda: common_market.append("measure"))
    monkeypatch.setattr(market.table, "fit_columns", lambda: common_market.append("fit"))
    try:
        for host in hosts:
            host.resize(944, 300)
        _font(ledger, 12)
        assert ledger._metric_measure_pending and ledger.columnCount() == 0
        _settle(app)
        assert ledger.measurements == 0 and not ledger._metric_measure_pending
        for language in ("fr", "en"):
            for host in hosts:
                host.hide()
            i18n.install(language)
            terms.install(language)
            for table in (ledger, strategy.table, ground, market.table):
                _font(table, 9)
                _font(table.horizontalHeader(), 9)
            _settle(app)
            shown = _ledger_projection()
            assert len(shown["columns"]) == 7
            ledger.fill(shown["columns"], shown["rows"], shown["numeric"], shown["help"])
            strategy.apply(
                {
                    "title": "Synthetic power",
                    "subtitle": "Synthetic rows",
                    "columns": ["Système", "Rapport", "Note"],
                    "rows": [
                        {
                            "address": 42,
                            "name": "Synthetic",
                            "cells": [
                                ["Synthetic", "synthetic", "identity"],
                                ["×1.5", 1.5, "ratio"],
                                ["Preserved synthetic note", "note", "help"],
                            ],
                        }
                    ],
                    "numeric": [1],
                    "column_help": {0: "system", 1: "ratio", 2: "note"},
                }
            )
            ground.update_headers()
            ground.setRowCount(1)
            ground_cells = [
                "17",
                "➤",
                "+",
                "Iridium",
                "12.5 / −38.5",
                "1.5 km",
                "090°",
                "1 · 1 t",
                "1 h",
                "",
                "Synthetic note",
            ]
            for column, text in enumerate(ground_cells):
                ground.setItem(0, column, tables_qt.SortItem(text, column))
            ground.refresh_columns([ground_cells])
            ground.horizontalHeader().setSortIndicator(ground_qt.NOTE_COLUMN, Qt.SortOrder.DescendingOrder)
            ground.horizontalHeader().setSortIndicatorShown(True)
            assert not ground._filled
            market.data = market_data()
            market.address = market.data["address"]
            market.lines = markets.board(
                market.data["markets"],
                market.data["listings"],
                now=datetime.fromisoformat(market.data["now"]),
                max_age_hours=720,
                required_pad="L",
                hold=market.data["hold"],
            )
            market._render()
            assert market.table.rowCount() == 2 and not market.table.sizing
            for host in (strategy, ground, market, ledger):
                host.show()
            _settle(app)
            assert not common_market
            ledger.sortByColumn(2, Qt.SortOrder.DescendingOrder)
            ledger.setCurrentCell(12, 6)
            ledger.setFocus()
            ledger.setColumnWidth(0, 177)
            ledger.setColumnWidth(1, 36)
            manual = dict(ledger._manual)
            assert manual[0] == 177 and manual[1] == 36
            ledger.horizontalScrollBar().setValue(min(41, ledger.horizontalScrollBar().maximum()))
            ledger.verticalScrollBar().setValue(min(17, ledger.verticalScrollBar().maximum()))
            positions = (ledger.horizontalScrollBar().value(), ledger.verticalScrollBar().value())
            before = _snapshot(ledger)
            fills = len(fill_calls)
            signals = (QSignalSpy(ledger.columns_changed), QSignalSpy(ledger.filtered))
            measurements = ledger.measurements
            _font(ledger, 12)
            _font(ledger.horizontalHeader(), 12)
            assert ledger._metric_measure_pending
            _settle(app)
            assert ledger.measurements == measurements + 1 and not ledger._metric_measure_pending
            assert ledger._manual == manual and ledger.columnWidth(0) == 177 and ledger.columnWidth(1) == 36
            assert _snapshot(ledger) == before and len(fill_calls) == fills
            assert all(spy.count() == 0 for spy in signals)
            assert ledger.hasFocus()
            assert ledger.horizontalScrollBar().value() == min(positions[0], ledger.horizontalScrollBar().maximum())
            assert ledger.verticalScrollBar().value() == min(positions[1], ledger.verticalScrollBar().maximum())
            header = ledger.horizontalHeader()
            report = ledger.horizontalHeaderItem(6).text()
            assert report == ("Rapport" if language == "fr" else "Ratio")
            assert ledger.columnWidth(6) >= QFontMetrics(header.font()).horizontalAdvance(report)
            assert ledger.columnWidth(6) >= header.sectionSizeHint(6)
            ledger.setFont(QFont())
            header.setFont(QFont())
            _settle(app)
            assert ledger.font().pointSize() == header.font().pointSize() == 9
            measurements = ledger.measurements
            ledger.metric_events.clear()
            app.setFont(QFont("Segoe UI", 12))
            _settle(app)
            assert app.font().pointSize() == ledger.font().pointSize() == header.font().pointSize() == 12
            assert any(
                kind in ("FontChange", "ApplicationFontChange") and pending
                for kind, _table_font, _header_font, pending in ledger.metric_events
            )
            assert ledger.measurements == measurements + 1
            assert _snapshot(ledger) == before and ledger._manual == manual and len(fill_calls) == fills
            app.setFont(QFont("Segoe UI", 9))
            _settle(app)
            assert ledger.font().pointSize() == header.font().pointSize() == 9
            assert _snapshot(ledger) == before and ledger._manual == manual and len(fill_calls) == fills
            measurements = ledger.measurements
            QCoreApplication.sendEvent(ledger, QEvent(QEvent.Type.StyleChange))
            assert ledger._metric_measure_pending
            _settle(app)
            assert ledger.measurements == measurements + 1
            assert _snapshot(ledger) == before and ledger._manual == manual and len(fill_calls) == fills
            _font(ledger.horizontalHeader(), 9)
            _settle(app)
            assert _snapshot(ledger) == before and ledger._manual == manual
            ledger.hide()
            _font(ledger, 9)
            _settle(app)
            ledger.paints.clear()
            _font(ledger, 12)
            _font(ledger.horizontalHeader(), 12)
            measurements = ledger.measurements
            assert ledger._metric_measure_pending
            ledger.show()
            assert ledger.measurements == measurements + 1 and not ledger._metric_measure_pending
            _settle(app)
            assert ledger.measurements == measurements + 1 and ledger.paints
            assert all(points == 12 and width >= hint for points, width, hint in ledger.paints)
            assert _snapshot(ledger) == before and ledger._manual == manual and len(fill_calls) == fills
            QApplication.setActiveWindow(ledger)
            ledger.setFocus()
            _settle(app)
            assert app.activeWindow() is ledger and ledger.hasFocus()
            ledger.copy_current()
            QTest.keyClick(ledger, Qt.Key.Key_Return)
            assert actions[-2][0] == "copy" and actions[-1][1]["facet"] == "measures"
            for table in (strategy.table, ground):
                table.setColumnWidth(table.columnCount() - 1, 177)
                table.setCurrentCell(0, 0)
                saved, saved_manual = _snapshot(table), dict(table._manual)
                calls: list[str] = []
                original = table._measure

                def measure(original: Any = original, calls: list[str] = calls) -> None:
                    calls.append("measure")
                    original()

                monkeypatch.setattr(table, "_measure", measure)
                _font(table, 12)
                _font(table.horizontalHeader(), 12)
                _settle(app)
                assert calls == ["measure"] and _snapshot(table) == saved and table._manual == saved_manual
                assert table.columnWidth(table.columnCount() - 1) == 177
                if table is ground:
                    assert not table._filled and table.horizontalHeader().isSortIndicatorShown()
                    assert table.horizontalHeader().sortIndicatorSection() == ground_qt.NOTE_COLUMN
                monkeypatch.setattr(table, "_measure", original)
            price = market.table.keys.index("markets:sell")
            market.table.setColumnWidth(price, 190)
            market_saved, panel_manual = _snapshot(market.table), dict(market._manual)
            _font(market.table, 12)
            _font(market.table.horizontalHeader(), 12)
            for event_type in (QEvent.Type.ApplicationFontChange, QEvent.Type.StyleChange):
                QCoreApplication.sendEvent(market.table, QEvent(event_type))
                QCoreApplication.sendEvent(market.table.horizontalHeader(), QEvent(event_type))
            market.hide()
            market.show()
            _settle(app)
            assert not common_market and not market.table._metric_measure_pending
            assert _snapshot(market.table) == market_saved and market._manual == panel_manual
            assert market.table.columnWidth(price) == 190 and not market.table._manual
        persisted_before = dict(persisted)
        _font(ledger, 9)
        assert ledger._metric_measure_pending
        measurements = ledger.measurements
        ledger.deleteLater()
        QCoreApplication.sendPostedEvents(ledger, QEvent.Type.DeferredDelete)
        assert not isValid(ledger)
        _settle(app)
        assert ledger.measurements == measurements and persisted == persisted_before
    finally:
        market._selection_ui.timer.stop()
        market._selection_ui.deleteLater()
        for host in hosts:
            if isValid(host):
                host.close()
                host.deleteLater()
                QCoreApplication.sendPostedEvents(host, QEvent.Type.DeferredDelete)
        _settle(app)
