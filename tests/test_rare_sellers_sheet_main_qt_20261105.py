# SPDX-License-Identifier: GPL-3.0-or-later
"""Real MainWindow and shared worker on frozen, synthetic inputs."""

from dataclasses import replace
from threading import Event
from time import monotonic

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QWidget
from shiboken6 import isValid

from emerit import i18n
from emerit.app import qt
from emerit.rare_nearby import Request
from tests.test_rare_circuit_reader import _prepare
from tests.test_rare_sellers_sheet_qt_20261105 import result
from tests.test_ship_roles_engine import Frozen
from tests.test_ship_roles_engine import owner as owner


@pytest.mark.parametrize("destroy_parent", [False, True])
def test_real_sheet_qt_destruction_cancels_work_and_discards_late_result(owner, monkeypatch, destroy_parent):
    engine, settings, _requests = _prepare(owner)
    monkeypatch.setattr(qt, "datetime", Frozen)
    app = QApplication.instance() or QApplication([])
    entered, release, finished = Event(), Event(), Event()
    observed = []

    def read(request, *, cancel, time_budget_seconds):
        entered.set()
        assert release.wait(5)
        observed.append(cancel.is_set())
        finished.set()
        return result()

    monkeypatch.setattr(engine, "search_rare_nearby", read)
    main = qt.MainWindow(engine, settings)
    main.timer.stop()
    sheet = main.consulted
    other = main.here.rare_sellers
    sellers = sheet.rare_sellers
    parent = QWidget() if destroy_parent else None
    if parent is not None:
        sellers.setParent(parent)
    try:
        sheet.rare_circuit._visible = lambda: True
        sheet.rare_circuit._navigation = lambda: (False, None, None)
        sheet._physical_target = lambda: (1, "Center")
        sellers.sync()
        assert entered.wait(5)
        callback = main._appliers["rare_sellers:consulted"]
        (parent if parent is not None else sellers).deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert not isValid(sellers)
        assert sellers._lifetime.stopped
        assert sellers._cancel.is_set()
        requests = []
        monkeypatch.setattr(main, "_request_rare_sellers", lambda *args: requests.append(args))
        monkeypatch.setattr(sheet.rare_circuit, "_sync_automatic", lambda: None)
        monkeypatch.setattr(sheet.rare_circuit, "_sync_history", lambda: None)
        sheet.rare_circuit.sync()
        sellers._apply_radius()
        sellers._retry()
        sellers._render()
        assert requests == []
        callback((sellers._serial, sellers._frame, sellers._source, result()))
        assert not other._stopped
        release.set()
        assert finished.wait(5)
        app.processEvents()
        assert observed == [True]
    finally:
        release.set()
        main.stop_views()
        main.close()


def test_two_real_sheets_share_one_worker_and_retire_queued_job_before_read(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    monkeypatch.setattr(qt, "datetime", Frozen)
    app = QApplication.instance() or QApplication([])
    entered, release = Event(), Event()
    calls = []
    path_token, generation = engine.rare_nearby_ram_key()

    def read(request, *, cancel, time_budget_seconds):
        calls.append((request.center, time_budget_seconds))
        if request.center == "Center":
            entered.set()
            assert release.wait(5)
        address = {"Center": 1, "Elsewhere": 3, "Next": 4}[request.center]
        return replace(
            result(),
            request=Request(request.center, request.radius),
            center_address=address,
            center_name=request.center,
            database_identity=(path_token, 1, 2),
            database_generation=generation,
        )

    monkeypatch.setattr(engine, "search_rare_nearby", read)
    main = qt.MainWindow(engine, settings)
    main.timer.stop()
    try:
        here, other = main.here, main.consulted
        current = {"here": (1, "Center"), "consulted": (3, "Elsewhere")}
        for sheet in (here, other):
            sheet.rare_circuit._visible = lambda: True
            sheet.rare_circuit._navigation = lambda: (False, None, None)
            sheet._physical_target = lambda item=sheet: current[item.key]
        here.rare_sellers.sync()
        assert entered.wait(5)
        other.rare_sellers.sync()
        current["consulted"] = (4, "Next")
        other.rare_sellers.sync()
        assert main.rare_sellers_views is not None
        with main.rare_sellers_views._lock:
            assert tuple(main.rare_sellers_views._pending) == ("rare_sellers:consulted",)
        release.set()
        until = monotonic() + 5
        while monotonic() < until and (here.rare_sellers._running or other.rare_sellers._running):
            app.processEvents()
            QTest.qWait(10)
        assert calls == [("Center", 5), ("Next", 5)]
        assert here.rare_sellers._result.center_address == 1
        assert other.rare_sellers._result.center_address == 4
        assert here.rare_sellers._result is not other.rare_sellers._result
        with monkeypatch.context() as guarded:
            guarded.setattr(engine, "_read", lambda: pytest.fail("Seller repaint opened SQLite"))
            for _ in range(5):
                here.rare_sellers.sync()
                other.rare_sellers.sync()
        assert len(calls) == 2
        terminal = engine._rare_eddn_begin(engine.writer)
        assert terminal is not None and engine.rare_eddn_state == "pending"
        here.rare_sellers.sync()
        assert "mise à jour" in here.rare_sellers.status.text()
        assert "peuvent avoir changé" in here.rare_sellers.status.text()
        assert len(calls) == 2
        terminal(True)
        assert engine.rare_eddn_state == "ready"
        here.rare_sellers.sync()
        assert "peuvent avoir changé" in here.rare_sellers.status.text()
        assert len(calls) == 2
    finally:
        release.set()
        main.stop_views()
        main.close()


@pytest.mark.parametrize("language", ["fr", "en"])
def test_real_window_five_lines_remain_scrollable_with_loop_details_open(owner, monkeypatch, tmp_path, language):
    engine, settings, _requests = _prepare(owner)
    monkeypatch.setattr(qt, "datetime", Frozen)
    app = QApplication.instance() or QApplication([])
    state = i18n.capture_interface()
    assert i18n.preview(language)
    path_token, generation = engine.rare_nearby_ram_key()
    original = result()
    offers = tuple(replace(original.offers[0], station=f"Station {index}", market_id=index) for index in range(5))
    read_calls = []

    def read(request, *, cancel, time_budget_seconds):
        read_calls.append(request)
        return replace(
            original,
            request=request,
            center_address=1,
            center_name="Target",
            offers=offers,
            database_identity=(path_token, 1, 2),
            database_generation=generation,
        )

    monkeypatch.setattr(engine, "search_rare_nearby", read)
    main = qt.MainWindow(engine, settings)
    main.timer.stop()
    try:
        copied = []
        monkeypatch.setattr(main, "_copy_name", copied.append)
        main.resize(944, 800)
        main.open_system(1, "Target", facet="todo", allow_enrichment=False)
        main.show()
        app.processEvents()
        sheet = main.consulted
        until = monotonic() + 5
        while monotonic() < until and sheet.rare_sellers._result is None:
            app.processEvents()
            QTest.qWait(10)
        assert sheet.rare_sellers._result is not None
        assert sheet.rare_circuit._shown is not None
        assert not sheet.rare_tools_toggle.isChecked()
        QTest.mouseClick(sheet.rare_tools_toggle, Qt.MouseButton.LeftButton)
        sheet.rare_circuit.panel.fold.setChecked(True)
        app.processEvents()
        QTest.qWait(100)
        assert sheet.rare_circuit.panel.fold.isChecked()
        sellers = sheet.rare_sellers
        assert sheet.facet_stack.isAncestorOf(sellers)
        assert 150 <= sellers.lines_scroll.height() <= 200
        assert sellers.lines_scroll.verticalScrollBar().maximum() > 0, (
            sellers.lines_scroll.height(),
            sellers.lines.height(),
            sellers.line_box.count(),
            sellers.lines_scroll.isVisible(),
            sellers.height(),
            sheet.facet_stack.height(),
            [
                (
                    sellers.line_box.itemAt(i).widget().isHidden(),
                    sellers.line_box.itemAt(i).widget().sizeHint().height(),
                )
                for i in range(sellers.line_box.count())
            ],
        )
        buttons = sellers.lines.findChildren(QPushButton)
        assert len(buttons) == 10
        buttons[0].click()
        assert copied == ["Origin"]
        assert sheet.rare_circuit.panel.fold.isChecked(), "after copy"
        opened = []
        monkeypatch.setattr(main, "open_system", lambda *args, **kwargs: opened.append((args, kwargs)))
        buttons[1].click()
        assert opened == [((2, "Origin"), {"allow_enrichment": False})]
        assert sheet.rare_circuit.panel.fold.isChecked(), "after open"
        assert len(read_calls) == 1
        sheet._guide_scroll.ensureWidgetVisible(sellers)
        app.processEvents()
        QTest.qWait(100)
        assert sheet.rare_circuit.panel.fold.isChecked(), "after main scroll"
        assert main.grab().save(str(tmp_path / f"main_{language}_top.png"))
        sellers.lines_scroll.verticalScrollBar().setValue(sellers.lines_scroll.verticalScrollBar().maximum())
        app.processEvents()
        assert sellers.lines_scroll.verticalScrollBar().value() > 0
        assert sheet.rare_circuit.panel.fold.isChecked(), "after seller scroll"
        assert main.grab().save(str(tmp_path / f"main_{language}_bottom.png"))
        main.activateWindow()
        buttons[-1].setFocus(Qt.FocusReason.OtherFocusReason)
        app.processEvents()
        assert QApplication.focusWidget() is buttons[-1]
        assert sheet.rare_circuit.panel.fold.isChecked(), "after focus"
        position = sellers.lines_scroll.verticalScrollBar().value()
        terminal = engine._rare_eddn_begin(engine.writer)
        assert terminal is not None and engine.rare_eddn_state == "pending"
        sellers.sync()
        app.processEvents()
        assert sheet.rare_circuit.panel.fold.isChecked(), "while pending"
        assert sellers.lines.findChildren(QPushButton)[-1] is buttons[-1]
        assert QApplication.focusWidget() is buttons[-1]
        assert sellers.lines_scroll.verticalScrollBar().value() == position
        assert len(read_calls) == 1
        terminal(True)
        sellers.sync()
        app.processEvents()
        assert sellers.lines.findChildren(QPushButton)[-1] is buttons[-1]
        assert QApplication.focusWidget() is buttons[-1]
        assert sellers.lines_scroll.verticalScrollBar().value() == position
        assert len(read_calls) == 1
        assert sheet.facet_texts["todo"].isVisible()
        assert sheet.facet_texts["todo"].height() > 0
        assert main.size().width() == 944 and main.size().height() == 800
        assert sellers.scope.text().count("Target") == 2
        assert ("peuvent avoir changé" if language == "fr" else "may have changed") in sellers.status.text()
        assert main.isVisible() and not main.isMinimized()
        assert sellers.focusPolicy() != Qt.FocusPolicy.StrongFocus
    finally:
        main.stop_views()
        main.close()
        i18n.restore_interface(state)
