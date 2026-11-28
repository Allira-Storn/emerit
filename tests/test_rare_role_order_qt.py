# SPDX-License-Identifier: GPL-3.0-or-later
"""Changing the requested source preserves owner placement and warm results."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtTest import QTest

from emerit.app import qt
from tests.test_advice_fleet_native_qt import _application, _close
from tests.test_rare_circuit_reader import _prepare
from tests.test_rare_role_reader import document
from tests.test_ship_roles_engine import _store
from tests.test_ship_roles_engine import owner as owner


def test_requested_future_order_fits_the_real_viewport_and_warm_roundtrip_keeps_reading_and_focus(owner, monkeypatch):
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
        controller, column = sheet.rare_circuit, sheet.here_docs_holder.layout()
        panel = controller.panel
        tools = sheet.rare_tools_body.layout()
        todo = sheet._todo_column
        document_view = sheet.facet_texts["todo"]

        def assert_owner_order():
            assert column.indexOf(sheet.fleet_selector) == 1 < column.indexOf(sheet.facet_stack)
            document_position = todo.indexOf(document_view)
            toggle_position = todo.indexOf(sheet.rare_tools_toggle)
            body_position = todo.indexOf(sheet.rare_tools_body)
            assert 0 <= document_position < toggle_position < body_position
            assert tools.indexOf(panel) == 0 and tools.indexOf(sheet.rare_sellers) == 1
            assert panel.parentWidget() is sheet.rare_tools_body
            assert sheet.fleet_selector.parentWidget() is sheet.here_docs_holder

        assert_owner_order()
        assert not sheet.rare_tools_toggle.isChecked() and not panel.isVisible()
        sheet._guide_scroll.ensureWidgetVisible(sheet.rare_tools_toggle, 0, 8)
        QTest.mouseClick(sheet.rare_tools_toggle, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert sheet.rare_tools_toggle.isChecked() and panel.isVisible()
        session = controller._shown
        assert session.packet["source_mode"] == "session"
        panel.fold.setChecked(True)
        app.processEvents()
        panel.details_scroll.verticalScrollBar().setValue(35)
        session_reading = panel.reading()
        panel.source_box.setFocus()
        panel.source_box.setCurrentIndex(1)
        app.processEvents()
        future = controller._shown
        assert future is not session and future.packet["source_mode"] == "role"
        assert_owner_order()
        assert panel.source_box.hasFocus()
        main.setFont(QFont("Segoe UI", 12))
        app.processEvents()
        assert (main.width(), main.height()) == (944, 800)
        outer_scroll = sheet._guide_scroll
        viewport = outer_scroll.viewport()
        outer_bar = outer_scroll.verticalScrollBar()
        outer_bar.setValue(outer_bar.minimum())
        for label in panel.groups:
            assert label.isVisible()
            outer_scroll.ensureWidgetVisible(label, 0, 8)
            app.processEvents()
            top = label.mapTo(viewport, label.rect().topLeft()).y()
            bottom = label.mapTo(viewport, label.rect().bottomLeft()).y()
            assert 0 <= top <= bottom < viewport.height(), (label.text(), top, bottom, viewport.height())
        assert outer_bar.value() > outer_bar.minimum()
        panel.fold.setChecked(True)
        app.processEvents()
        panel.details_scroll.verticalScrollBar().setValue(35)
        future_reading = panel.reading()
        parents = panel.parentWidget(), sheet.fleet_selector.parentWidget()
        memories = sheet._here_wide_state, sheet._here_narrow_state, sheet._here_narrow_moved
        before = len(calls)
        with monkeypatch.context() as guarded:
            guarded.setattr(engine, "_read", lambda: (_ for _ in ()).throw(AssertionError("Warm SQL")))
            panel.source_box.setCurrentIndex(0)
            app.processEvents()
            assert controller._shown is session and panel.reading() == session_reading
            assert_owner_order()
            panel.source_box.setCurrentIndex(1)
            app.processEvents()
            assert controller._shown is future and panel.reading() == future_reading
            assert_owner_order()
            assert sheet.rare_tools_toggle.isChecked() and panel.isVisible()
            assert panel.source_box.hasFocus()
        assert len(calls) == before
        assert parents == (panel.parentWidget(), sheet.fleet_selector.parentWidget())
        assert memories == (sheet._here_wide_state, sheet._here_narrow_state, sheet._here_narrow_moved)
    finally:
        _close(main, app)
