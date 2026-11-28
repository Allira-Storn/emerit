# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Task identity and the reader's viewport survive only current owned table updates."""

from __future__ import annotations

import copy

import pytest

from tests import test_collection_health_qt as health_cases
from tests import test_collection_jobs_view as cases

ui = health_cases.ui


@pytest.fixture
def jobs_ui(ui, monkeypatch):
    from PySide6.QtWidgets import QLineEdit

    from emerit.app import collection_jobs_qt, collection_log_qt, qt

    host, _, app = ui
    calls = []

    def forbidden(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("Task selection must not acquire settings or open/request a system")

    for name in ("_ui_state", "_persist", "open_system", "_copy_name"):
        monkeypatch.setattr(host, name, forbidden, raising=False)
    monkeypatch.setattr(host.engine, "request", forbidden, raising=False)
    host.jobs_table = collection_jobs_qt.CollectionJobsTable(host, language=cases.language("fr"))
    host.jobs_table.setMinimumHeight(150)
    # D400: this reduced health Host also exercises the actual task-detail owner.
    from types import FunctionType

    for name, method in vars(collection_jobs_qt.CollectionJobsMixin).items():
        if isinstance(method, FunctionType):
            monkeypatch.setattr(host, name, method.__get__(host, type(host)), raising=False)
    host._init_collection_jobs()
    host.collection_job_detail = collection_jobs_qt.CollectionJobDetail()
    host.jobs_table.selectionModel().selectionChanged.connect(host._on_collection_job_selection)
    host.focus_elsewhere = QLineEdit()
    # D401: retain the old raw-log assertions through the actual owned panel.
    for name, method in vars(collection_log_qt.CollectionLogMixin).items():
        if isinstance(method, FunctionType):
            monkeypatch.setattr(host, name, method.__get__(host, type(host)), raising=False)
    host._init_collection_log()
    host.collection_log_panel = collection_log_qt.CollectionLogPanel()
    host.log_text = host.collection_log_panel.text
    host.log_text.setMaximumHeight(70)
    host.layout().addWidget(host.jobs_table)
    host.layout().addWidget(host.collection_job_detail)
    host.layout().addWidget(host.focus_elsewhere)
    host.layout().addWidget(host.collection_log_panel)
    host._render_collection_log(initial=True)
    host.collection_log_panel.fold.setChecked(True)  # Explicit reader gesture in this legacy fixture only.
    host._apply_activity = lambda result: qt.MainWindow._apply_activity(host, result)
    host.forbidden_calls = calls
    app.processEvents()
    return host, app


def rows(names):
    return cases.collection_jobs_view.job_rows(
        [cases.job(name, label=str(name), last_status="ok") for name in names],
        cases.NOW,
        lang=cases.language("fr"),
    )


def fill(host, data, code="fr", guard=lambda: True):
    return host.jobs_table.show_jobs(data, language=cases.language(code), guard=guard)


def key_row(table, key):
    return next(row for row in range(table.rowCount()) if table.row_key(row) == key)


def selected(table):
    return [table.row_key(index.row()) for index in table.selectionModel().selectedRows(0)]


def snapshot(table):
    return (
        tuple(tuple(table.item(row, col).text() for col in range(5)) for row in range(table.rowCount())),
        tuple(table.row_key(row) for row in range(table.rowCount())),
        tuple(selected(table)),
        table.currentColumn(),
        table.verticalScrollBar().value(),
        table.horizontalScrollBar().value(),
    )


@pytest.mark.parametrize("code", ["fr", "en"])
def test_five_header_documents_are_canonical_with_captured_translations_and_no_settings_reads(jobs_ui, code):
    host, _ = jobs_ui
    assert fill(host, cases.collection_jobs_view.job_rows([cases.job()], cases.NOW, lang=cases.language(code)), code)
    table = host.jobs_table
    assert table.keys == list(cases.COLUMNS)
    assert (
        tuple(table.horizontalHeaderItem(i).text() for i in range(5))
        == {
            "fr": cases.COLUMNS,
            "en": cases.EN_COLUMNS,
        }[code]
    )
    assert (
        tuple(table.horizontalHeaderItem(i).toolTip() for i in range(5))
        == {
            "fr": cases.HELPS,
            "en": cases.EN_HELPS,
        }[code]
    )
    assert host.forbidden_calls == [] and table.columns_key is None


def test_initial_error_order_is_not_replaced_by_qt_initial_column_sort(jobs_ui):
    host, _ = jobs_ui
    received = cases.collection_jobs_view.job_rows(
        [
            cases.job("z-ordinary", label="z-ordinary", last_status="ok"),
            cases.job("z-error", label="z-error"),
            cases.job("a-error", label="a-error", running=True),
            cases.job("a-ordinary", label="a-ordinary", last_status="ok"),
        ],
        cases.NOW,
        lang=cases.language("fr"),
    )
    assert fill(host, received)
    assert [host.jobs_table.row_key(r) for r in range(4)] == ["z-error", "a-error", "z-ordinary", "a-ordinary"]
    assert host.jobs_table.horizontalHeader().sortIndicatorSection() == -1


@pytest.mark.parametrize("descending", [False, True])
def test_user_header_sort_is_kept_when_new_errors_and_input_order_change(jobs_ui, descending):
    from PySide6.QtCore import Qt

    host, _ = jobs_ui
    fill(host, rows(["gamma", "alpha", "beta"]))
    table = host.jobs_table
    order = Qt.SortOrder.DescendingOrder if descending else Qt.SortOrder.AscendingOrder
    table.sortItems(0, order)
    data = cases.collection_jobs_view.job_rows(
        [
            cases.job("gamma", label="gamma"),
            cases.job("beta", label="beta", last_status="ok"),
            cases.job("alpha", label="alpha", last_status="ok"),
        ],
        cases.NOW,
        lang=cases.language("fr"),
    )
    fill(host, data)
    assert (table.horizontalHeader().sortIndicatorSection(), table.horizontalHeader().sortIndicatorOrder()) == (
        0,
        order,
    )
    assert [table.item(r, 0).text() for r in range(3)] == sorted(["alpha", "beta", "gamma"], reverse=descending)


def test_date_and_next_sort_are_numeric_even_when_their_display_strings_would_sort_differently(jobs_ui):
    from PySide6.QtCore import Qt

    host, _ = jobs_ui
    jobs = [
        cases.job("two", last_status="ok", last_finished_at="2026-10-27T10:00:00Z", due_in_seconds=600),
        cases.job("eleven", last_status="ok", last_finished_at="2026-10-27T01:00:00Z", due_in_seconds=60),
        cases.job("one", last_status="ok", last_finished_at="2026-10-27T11:00:00Z", due_in_seconds=3600),
    ]
    fill(host, cases.collection_jobs_view.job_rows(jobs, cases.NOW, lang=cases.language("fr")))
    table = host.jobs_table
    table.sortItems(2, Qt.SortOrder.AscendingOrder)
    assert [table.row_key(r) for r in range(3)] == ["eleven", "two", "one"]
    table.sortItems(3, Qt.SortOrder.AscendingOrder)
    assert [table.row_key(r) for r in range(3)] == ["eleven", "two", "one"]


def test_selection_column_both_scrollbars_focus_and_manual_width_follow_apply_time_reading(jobs_ui):
    from PySide6.QtCore import QItemSelectionModel

    host, app = jobs_ui
    names = [f"task-{index:02d}" for index in range(36)]
    fill(host, rows(names))
    table = host.jobs_table
    # A new document is already available; the reader then changes task and viewport before its application.
    pending = rows(list(reversed(names)))
    table.setCurrentCell(
        key_row(table, "task-07"),
        3,
        QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows,
    )
    table.horizontalHeader().resizeSection(4, 1500)
    app.processEvents()
    assert table.verticalScrollBar().maximum() > 0 and table.horizontalScrollBar().maximum() > 0
    table.verticalScrollBar().setValue(table.verticalScrollBar().maximum() - 1)
    table.horizontalScrollBar().setValue(min(73, table.horizontalScrollBar().maximum()))
    host.focus_elsewhere.setFocus()
    app.processEvents()
    focus = app.focusWidget()
    before = (table.verticalScrollBar().value(), table.horizontalScrollBar().value())
    manual = dict(table._manual)
    assert fill(host, pending)
    app.processEvents()
    assert selected(table) == ["task-07"] and table.currentColumn() == 3
    assert (table.verticalScrollBar().value(), table.horizontalScrollBar().value()) == before
    assert app.focusWidget() is focus is host.focus_elsewhere
    assert table._manual == manual and table.columnWidth(4) == 1500


@pytest.mark.parametrize("mode", ["removed", "duplicate-new", "duplicate-old", "current-only", "multiple"])
def test_missing_or_ambiguous_selection_is_cleared_without_choosing_a_different_task(jobs_ui, mode):
    from PySide6.QtCore import QItemSelectionModel

    host, _ = jobs_ui
    table = host.jobs_table
    fill(host, rows(["wanted", "wanted"] if mode == "duplicate-old" else ["wanted", "other"]))
    index = table.model().index(0, 1)
    if mode == "current-only":
        table.selectionModel().setCurrentIndex(index, QItemSelectionModel.SelectionFlag.NoUpdate)
        assert selected(table) == []
    else:
        table.setCurrentCell(
            0, 1, QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows
        )
        if mode == "multiple":
            table.selectionModel().select(
                table.model().index(1, 0),
                QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
            )
    incoming = (
        ["other", "new"]
        if mode == "removed"
        else ["wanted", "wanted"]
        if mode == "duplicate-new"
        else ["wanted", "other"]
    )
    assert fill(host, rows(incoming))
    assert selected(table) == [] and not table.selectionModel().currentIndex().isValid()


def test_table_focus_stays_on_the_same_widget_when_its_selected_task_moves(jobs_ui):
    host, app = jobs_ui
    fill(host, rows(["a", "b", "c"]))
    table = host.jobs_table
    table.selectRow(1)
    table.setFocus()
    app.processEvents()
    before = app.focusWidget()
    fill(host, rows(["c", "a", "b"]))
    app.processEvents()
    assert selected(table) == ["b"] and app.focusWidget() is before


def test_false_guard_mutates_nothing_and_does_not_acquire_resources(jobs_ui):
    host, _ = jobs_ui
    fill(host, rows(["a", "b"]))
    table = host.jobs_table
    table.selectRow(1)
    before = snapshot(table)
    assert fill(host, rows(["c"]), guard=lambda: False) is False
    assert snapshot(table) == before and host.forbidden_calls == []


def test_retirement_after_generic_fill_skips_restoration_and_releases_both_signal_blockers(jobs_ui, monkeypatch):
    host, _ = jobs_ui
    fill(host, rows(["a", "b"]))
    table = host.jobs_table
    table.selectRow(1)
    current = [True]
    original = table.fill

    def retire(*args, **kwargs):
        original(*args, **kwargs)
        current[0] = False

    monkeypatch.setattr(table, "fill", retire)
    assert fill(host, rows(["b", "c"]), guard=lambda: current[0]) is False
    assert not table.signalsBlocked() and not table.selectionModel().signalsBlocked()
    assert selected(table) == []


def test_task_clicks_have_no_system_address_menu_shortcuts_or_network_action(jobs_ui):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QPushButton

    host, _ = jobs_ui
    fill(host, rows(["a", "b"]))
    table = host.jobs_table
    assert table.list_keys == [] and table.findChildren(QPushButton) == []
    assert table.contextMenuPolicy() != Qt.ContextMenuPolicy.CustomContextMenu
    assert all(table.row_system(row) is None for row in range(table.rowCount()))
    QTest.mouseClick(
        table.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        table.visualItemRect(table.item(0, 0)).center(),
    )
    QTest.keyClick(table, Qt.Key.Key_Return)
    table.cellDoubleClicked.emit(0, 0)
    assert selected(table) == ["a"] and host.forbidden_calls == []


@pytest.mark.parametrize("change", ["engine", "engine-settings", "window-settings", "language", "token"])
def test_main_apply_rejects_a_late_worker_result_before_it_can_fill_the_new_table(jobs_ui, monkeypatch, change):
    host, _ = jobs_ui
    fill(host, rows(["kept"]))
    host.log_text.setPlainText("KEPT LOG")
    before = snapshot(host.jobs_table)
    host._request_collection_activity()
    _, compute, apply = host.queued[-1]
    result = compute()
    if change == "engine":
        host.engine = host.owner_factory()
    elif change == "engine-settings":
        host.engine.settings = copy.copy(host.engine.settings)
    elif change == "window-settings":
        host.settings = copy.copy(host.settings)
    elif change == "language":
        host.selected[0] = cases.language("en")
    else:
        host._collection_view_token += 1

    def forbidden(*_args, **_kwargs):
        raise AssertionError("A late result cannot fill the task table")

    monkeypatch.setattr(host.jobs_table, "show_jobs", forbidden)
    apply(result)
    assert snapshot(host.jobs_table) == before and host.log_text.toPlainText() == "KEPT LOG"


def test_main_applies_the_current_worker_document_with_the_users_latest_selection(jobs_ui):
    host, _ = jobs_ui
    fill(host, rows(["markets", "rescan"]))
    host.engine.dashboard_value["jobs"] = [cases.job("rescan", label="Rescan"), cases.job("markets")]
    host._request_collection_activity()
    _, compute, apply = host.queued[-1]
    result = compute()
    host.jobs_table.selectRow(key_row(host.jobs_table, "rescan"))
    apply(result)
    assert selected(host.jobs_table) == ["rescan"]
    assert host.log_text.toPlainText() == "Synthetic technical log <&>"
