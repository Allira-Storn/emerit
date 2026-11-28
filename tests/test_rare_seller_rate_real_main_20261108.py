# SPDX-License-Identifier: GPL-3.0-or-later
"""Real local seller search and explicit rate requests through the native Qt worker."""

from time import monotonic

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit.app import qt
from tests.test_rare_seller_batch_20261108 import engine_listing
from tests.test_ship_roles_engine import Frozen
from tests.test_ship_roles_engine import owner as owner


def _wait(app, predicate):
    deadline = monotonic() + 15
    while monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        QTest.qWait(20)
    assert predicate(), "The synthetic worker did not deliver the expected result"


def test_real_main_search_batch_single_and_tab_return(owner, monkeypatch):
    engine, settings, _request = engine_listing(owner)
    monkeypatch.setattr(qt, "datetime", Frozen)
    app = QApplication.instance() or QApplication([])
    assert app.platformName() == "offscreen"
    replies = []
    real_estimate = engine.estimate_rare_sellers

    def observed(request, *, cancelled=None):
        result = real_estimate(request, cancelled=cancelled)
        replies.append(result["request"])
        return result

    monkeypatch.setattr(engine, "estimate_rare_sellers", observed)
    main = qt.MainWindow(engine, settings, background_views=True)
    main.timer.stop()
    try:
        main.show()
        main.tabs.setCurrentWidget(main.candidates_page)
        # Search from a settled page, including when an empty ranking has no preference to save.
        _wait(app, lambda: main._table_normal_admissions > 0 and main._page_table_inflight is None)
        assert engine.flush_writes(10)
        main.open_rare_nearby()
        panel = main.rare_nearby_panel
        panel.center.setText("Target")
        panel.radius.setValue(300)
        QTest.mouseClick(panel.search, Qt.MouseButton.LeftButton)
        _wait(app, lambda: not panel._running and panel.result is not None)
        assert any(item.market_id == 11 for item in panel.result.seller_offers)
        QTest.mouseClick(panel.estimate_all_button, Qt.MouseButton.LeftButton)
        _wait(app, lambda: panel._estimate_pending is None and bool(panel._estimate_rows))
        key = next(key for key in panel._estimate_rows if key[1] == 11)
        assert panel._estimate_rows[key]["status"] == "estimated"
        assert panel._estimate_rows[key]["rate"] > 0
        table = panel.tables[0]
        for index in range(table.rowCount()):
            table.selectRow(index)
            if panel._selected() is not None and panel._selected().market_id == 11:
                break
        else:
            raise AssertionError("The received seller is missing from the real table")
        batch_row = panel._estimate_rows[key]
        QTest.mouseClick(panel.estimate_selected_button, Qt.MouseButton.LeftButton)
        _wait(
            app,
            lambda: (
                panel._estimate_pending is None
                and key in panel._estimate_rows
                and panel._estimate_rows[key] is not batch_row
            ),
        )
        assert replies[-1].nonce == panel._estimate_nonce
        assert panel._estimate_rows[key]["status"] == "estimated"
        saved = dict(panel._estimate_rows)
        main.tabs.setCurrentWidget(main.squad_page)
        app.processEvents()
        main.tabs.setCurrentWidget(main.candidates_page)
        app.processEvents()
        QTest.qWait(100)
        assert panel._estimate_rows == saved
        assert [request.mode for request in replies] == ["visible_batch", "selected_row"]
    finally:
        main.stop_views()
        main.close()
        app.processEvents()
