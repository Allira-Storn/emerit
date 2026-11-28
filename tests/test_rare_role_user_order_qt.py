# SPDX-License-Identifier: GPL-3.0-or-later
"""Reordering after a real user scroll saves its physical position before any move."""

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit.app import qt
from tests.test_advice_fleet_native_qt import _application, _close
from tests.test_rare_circuit_reader import _prepare
from tests.test_rare_role_reader import document
from tests.test_ship_roles_engine import _store
from tests.test_ship_roles_engine import owner as owner


def test_user_scroll_then_warm_source_order_roundtrip_preserves_physical_bar_without_sql(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    _store(engine, document())
    app = _application(monkeypatch)
    calls = []
    original = engine.rare_circuit_plan

    def observed(*args, **kwargs):
        calls.append(kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(engine, "rare_circuit_plan", observed)
    main = qt.MainWindow(engine, settings)
    main.timer.stop()
    try:
        main.resize(944, 800)
        main.open_system(1, "Target", facet="todo", allow_enrichment=False)
        main.show()
        app.processEvents()
        sheet = main.consulted
        controller = sheet.rare_circuit
        panel = controller.panel
        outer_scroll = sheet._guide_scroll
        assert not sheet.rare_tools_toggle.isChecked() and not panel.isVisible()
        outer_scroll.ensureWidgetVisible(sheet.rare_tools_toggle, 0, 8)
        QTest.mouseClick(sheet.rare_tools_toggle, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert sheet.rare_tools_toggle.isChecked() and panel.isVisible()
        panel.source_box.setCurrentIndex(1)
        app.processEvents()
        future = controller._shown
        panel.fold.setChecked(True)
        app.processEvents()
        assert panel.details_scroll.isVisible()
        outer_scroll.ensureWidgetVisible(panel.details_scroll, 0, 8)
        app.processEvents()
        panel.restore((True, 35))
        bar = panel.details_scroll.verticalScrollBar()
        assert bar.maximum() > 35 and bar.value() == 35
        viewport = panel.details_scroll.viewport()
        point = viewport.rect().center()
        outer_viewport = outer_scroll.viewport()
        assert outer_viewport.rect().contains(viewport.mapTo(outer_viewport, point))
        QApplication.sendEvent(
            viewport,
            QWheelEvent(
                QPointF(point),
                QPointF(viewport.mapToGlobal(point)),
                QPoint(),
                QPoint(0, -120),
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.NoScrollPhase,
                False,
            ),
        )
        actual = bar.value()
        assert actual > 35 and panel._pending_scroll is None
        before = len(calls)
        with monkeypatch.context() as guarded:
            guarded.setattr(engine, "_read", lambda: (_ for _ in ()).throw(AssertionError("Warm SQL")))
            panel.source_box.setCurrentIndex(0)
            app.processEvents()
            panel.source_box.setCurrentIndex(1)
            app.processEvents()
        assert controller._shown is future and panel.fold.isChecked()
        assert bar.value() == actual and panel.reading()[1] == actual
        assert len(calls) == before
    finally:
        _close(main, app)
