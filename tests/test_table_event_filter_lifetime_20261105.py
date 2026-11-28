# SPDX-License-Identifier: GPL-3.0-or-later
"""Qt event admission preserves resizing while avoiding unrelated header access."""

import gc
import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QSize
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

from emerit.app.tables_qt import DataTable


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def table(app):
    value = DataTable(SimpleNamespace(), facet="synthetic", sizing=True, row_actions=False)
    yield value
    if isValid(value):
        value.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_unrelated_event_does_not_read_header(table, monkeypatch):
    def forbidden():
        pytest.fail("unrelated event tried to access the native header")

    monkeypatch.setattr(table, "horizontalHeader", forbidden)
    table.eventFilter(QObject(), QEvent(QEvent.Type.User))
    table.eventFilter(QObject(), QEvent(QEvent.Type.Destroy))


def test_font_and_style_only_on_header_schedule_measurement(table, monkeypatch):
    header = table.horizontalHeader()
    other = QObject()
    calls = []
    monkeypatch.setattr(table, "_schedule_metric_measure", lambda: calls.append(True))
    for event_type in (QEvent.Type.FontChange, QEvent.Type.ApplicationFontChange, QEvent.Type.StyleChange):
        table.eventFilter(other, QEvent(event_type))
        assert not calls, event_type
        table.eventFilter(header, QEvent(event_type))
        assert calls == [True], event_type
        calls.clear()
        QCoreApplication.sendEvent(header, QEvent(event_type))
        assert calls, event_type
        calls.clear()


def test_viewport_width_resize_schedules_fit_but_equal_width_does_not(table, monkeypatch):
    calls = []
    monkeypatch.setattr(table, "fit_columns", lambda: calls.append(True))
    viewport = table.viewport()
    QCoreApplication.sendEvent(viewport, QResizeEvent(QSize(400, 120), QSize(300, 120)))
    QCoreApplication.processEvents()
    assert calls
    calls.clear()
    QCoreApplication.sendEvent(viewport, QResizeEvent(QSize(400, 140), QSize(400, 120)))
    QCoreApplication.processEvents()
    assert not calls


def test_real_qt_deferred_deletion_of_tables(app):
    destroyed = []
    tables = [DataTable(SimpleNamespace(), facet="synthetic", sizing=True, row_actions=False) for _ in range(20)]
    for index, table in enumerate(tables):
        table.destroyed.connect(lambda _=None, index=index: destroyed.append(index))
        table.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QCoreApplication.processEvents()
    assert sorted(destroyed) == list(range(20))
    assert all(not isValid(table) for table in tables)
    gc.collect()
