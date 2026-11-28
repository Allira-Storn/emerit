# SPDX-License-Identifier: GPL-3.0-or-later
"""Native local seller search retains the most useful of six admitted buyers."""

from threading import Event, current_thread

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit.app import qt
from emerit.records import MarketItem
from emerit.storage import db, repo
from tests.test_rare_seller_batch_20261108 import engine_listing
from tests.test_rare_ship_plan import AT, station
from tests.test_ship_roles_engine import Frozen
from tests.test_ship_roles_engine import owner as owner


def test_real_search_worker_and_panel_evaluate_sixth_profitable_buyer(owner, monkeypatch):
    engine, settings, _request = engine_listing(owner)
    conn = db.connect(settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "UPDATE market_observations SET sell_price=1000000 WHERE market_id=10 AND commodity='soontillrelics'"
        )
        for number in range(1, 6):
            address, market, name = 100 + number, 1000 + number, f"Synthetic buyer {number}"
            repo.upsert_system(conn, address, name, 120 - number, 0, 0, AT)
            conn.execute(
                "UPDATE systems SET controlling_power=?, powerplay_state='Fortified' WHERE system_address=?",
                (settings.power, address),
            )
            station(conn, market, address, name)
            conn.execute("UPDATE stations SET station_type='Coriolis' WHERE market_id=?", (market,))
            repo.upsert_market(conn, market, name, f"Port {market}", False, AT, "synthetic")
            repo.record_market_observations(
                conn, market, AT, None, "synthetic", [MarketItem("soontillrelics", 200, 0, 100, 0)], None
            )
        conn.execute("COMMIT")
    finally:
        conn.close()
    monkeypatch.setattr(qt, "datetime", Frozen)
    app = QApplication.instance() or QApplication([])
    assert app.platformName() == "offscreen"
    events = {"rare_nearby": Event(), "rare_nearby_estimate": Event()}
    calls = []
    original = engine.estimate_rare_sellers

    def observed(request, *, cancelled=None):
        calls.append(current_thread().name)
        return original(request, cancelled=cancelled)

    monkeypatch.setattr(engine, "estimate_rare_sellers", observed)
    main = qt.MainWindow(engine, settings, background_views=True)
    main.timer.stop()
    try:
        main.show()
        main.tabs.setCurrentWidget(main.candidates_page)
        main.open_rare_nearby()
        panel = main.rare_nearby_panel
        panel._bridge.completed.connect(
            lambda name, _value: events[name].set() if name in events else None,
            Qt.ConnectionType.DirectConnection,
        )
        panel.center.setText("Target")
        panel.radius.setValue(300)
        QTest.mouseClick(panel.search, Qt.MouseButton.LeftButton)
        assert events["rare_nearby"].wait(12), "Synthetic local search worker did not return"
        app.processEvents()
        assert panel.result is not None and not panel._running
        QTest.mouseClick(panel.estimate_all_button, Qt.MouseButton.LeftButton)
        assert events["rare_nearby_estimate"].wait(12), "Synthetic estimation worker did not return"
        app.processEvents()
        assert panel._estimate_pending is None
        entry = next(row for key, row in panel._estimate_rows.items() if key[1] == 11)
        assert entry["status"] == "estimated" and entry["rate"] > 0
        assert entry["best"]["offer"]["port"]["market_id"] == 10
        assert entry["coverage"]["eligible_admitted"] == entry["coverage"]["eligible_evaluated"] == 6
        assert calls == ["emerit-rare-nearby"]
        table = panel.tables[0]
        for index in range(table.rowCount()):
            table.selectRow(index)
            if panel._selected() is not None and panel._selected().market_id == 11:
                break
        else:
            raise AssertionError("Synthetic seller was not displayed")
        assert "Acheteurs admissibles évalués : 6 sur 6 retenus localement" in panel.detail.toPlainText()
    finally:
        main.quitting = True
        main.stop_views()
        engine.unsubscribe(main.listener)
        main.close()
        app.processEvents()
