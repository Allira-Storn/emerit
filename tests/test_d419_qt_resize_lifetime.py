"""Deferred resize work must follow live Qt widget ownership."""

import sys
from datetime import datetime

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QSize
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import QApplication, QWidget
from shiboken6 import isValid

from emerit import alerts, collector, powerplay, share, strategy, trials
from emerit.app import engine as engine_module
from emerit.app import jobs, live, powerplay_qt, qt
from emerit.app.qt import MainWindow
from emerit.storage import repo
from tests.test_d419_personal_powerplay_snapshot import real_ranking as real_ranking
from tests.test_strategy import NOW


@pytest.fixture(autouse=True)
def frozen_clocks(monkeypatch):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

    for module in (alerts, share, strategy, engine_module, live, qt, jobs, collector, powerplay, trials, repo):
        if hasattr(module, "datetime"):
            monkeypatch.setattr(module, "datetime", Frozen)


@pytest.mark.parametrize(
    "scenario,kind",
    (
        ("live", "powerplay"),
        ("live", "squad"),
        ("owner", "powerplay"),
        ("owner", "squad"),
        ("child", "powerplay"),
        ("child", "squad"),
        ("viewport_replaced", "squad"),
    ),
)
def test_deferred_resize_respects_destroyed_widgets(real_ranking, monkeypatch, kind, scenario):
    engine, candidate, _context = real_ranking
    assert engine.settings.offline_mode and not engine.settings.jobs_enabled
    app = QApplication.instance() or QApplication([])
    errors = []
    original_hook = sys.excepthook

    def observe_error(error_type, error, traceback):
        errors.append((error_type.__name__, str(error)))
        original_hook(error_type, error, traceback)

    monkeypatch.setattr(sys, "excepthook", observe_error)
    main = MainWindow(engine, engine.settings)
    main.timer.stop()
    main.resize(1200, 900)
    main.show()
    main.open_system(candidate.system_address, candidate.system_name, facet="powerplay", allow_enrichment=False)
    if kind == "squad":
        main.tabs.setCurrentWidget(main.squad_page)
    for _ in range(5):
        app.processEvents()
    if kind == "powerplay":
        owner = main.consulted.powerplay_panel
        viewport = owner.charts_scroll.viewport()
        victim = owner.pp_chart
        timer = owner._chart_margin_timer
    else:
        owner = main.squad_page
        owner._fill({})
        owner.table.horizontalHeader().resizeSection(0, 211)
        viewport = owner.table.viewport()
        victim = owner.table
        timer = owner._column_fit_timer
    for _ in range(3):
        app.processEvents()
    main.stop_views()
    engine.unsubscribe(main.listener)
    engine.stop()
    timer.stop()
    calls = []
    fired = []
    timer.timeout.connect(lambda: fired.append(True))
    if kind == "powerplay":
        original = powerplay_qt.sync_margins

        def sync(charts):
            calls.append(viewport.width())
            return original(charts)

        monkeypatch.setattr(powerplay_qt, "sync_margins", sync)
    else:
        original = owner._fit_columns

        def fit():
            calls.append(viewport.width())
            return original()

        monkeypatch.setattr(owner, "_fit_columns", fit)
    manual = dict(owner._manual) if kind == "squad" else None
    try:
        if scenario == "live":
            container = owner.charts_scroll if kind == "powerplay" else owner.table
            initial = container.size()
            viewport_initial = viewport.width()
            container.resize(initial.width() + 31, initial.height())
            first_width = viewport.width()
            container.resize(initial.width() + 57, initial.height())
            second_width = viewport.width()
            assert viewport_initial < first_width < second_width
            assert timer.isActive()
            for _ in range(4):
                app.processEvents()
            assert calls and calls[-1] == viewport.width()
            print("RESIZE_WIDTHS", kind, viewport_initial, first_width, second_width, viewport.width(), calls[-1])
            assert fired and not errors
            if kind == "squad":
                assert owner._manual == manual and owner.table.columnWidth(0) == 211
        else:
            old_size = viewport.size()
            QCoreApplication.sendEvent(
                viewport, QResizeEvent(QSize(old_size.width() + 17, old_size.height()), old_size)
            )
            assert timer.isActive()
            if scenario == "owner":
                main.quitting = True
                main.close()
                main.deleteLater()
                QCoreApplication.sendPostedEvents(main, QEvent.Type.DeferredDelete)
                assert not isValid(owner) and not isValid(timer)
            elif scenario == "child":
                target = victim
                target.deleteLater()
                QCoreApplication.sendPostedEvents(target, QEvent.Type.DeferredDelete)
                assert not isValid(target) and isValid(owner)
            else:
                # Emerit never replaces this viewport itself. Qt's public API is
                # used only to check safety of the already-scheduled callback.
                area = owner.charts_scroll if kind == "powerplay" else owner.table
                area.setViewport(QWidget())
                if isValid(viewport):
                    QCoreApplication.sendPostedEvents(viewport, QEvent.Type.DeferredDelete)
                assert not isValid(viewport) and isValid(owner)
            for _ in range(4):
                app.processEvents()
            assert not errors and not calls
            assert bool(fired) is (scenario != "owner")
    finally:
        if isValid(main):
            main.quitting = True
            main.close()
            main.deleteLater()
            QCoreApplication.sendPostedEvents(main, QEvent.Type.DeferredDelete)
        for _ in range(3):
            app.processEvents()
    assert not errors
