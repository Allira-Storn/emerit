# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise consecutive seller batches on the real synthetic Main worker."""

from threading import Event, current_thread

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import i18n, trials
from emerit.app import qt
from emerit.records import MarketItem
from emerit.storage import db, repo
from tests.test_rare_circuit_reader import _prepare
from tests.test_rare_ship_plan import AT
from tests.test_ship_roles_engine import Frozen
from tests.test_ship_roles_engine import owner as owner


@pytest.mark.parametrize("language", ["fr", "en"])
def test_real_main_worker_runs_explicit_next_seller_batch(owner, monkeypatch, tmp_path, language):
    old_language = i18n.current()
    i18n.install(language)
    engine, settings, _requests = _prepare(owner)
    conn = db.connect(settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        for index in range(21):
            address, market = 100 + index, 1000 + index
            name, station = f"Synthetic {address}", f"Synthetic Port {market}"
            repo.upsert_system(conn, address, name, 20 + 5 * index, 0, 0, AT)
            conn.execute(
                "UPDATE systems SET controlling_power=?,powerplay_state='Fortified' WHERE system_address=?",
                (settings.power, address),
            )
            conn.execute(
                "INSERT INTO stations(market_id,system_address,star_system,station_name,max_pad,is_carrier,"
                "station_type,first_seen_at,last_seen_at,last_source) VALUES (?,?,?,?,?,0,'Coriolis',?,?,?)",
                (market, address, name, station, "L", AT, AT, "synthetic"),
            )
            repo.upsert_market(conn, market, name, station, False, AT, "synthetic")
            seller = index < 17
            repo.record_market_observations(
                conn,
                market,
                AT,
                None,
                "synthetic",
                [
                    MarketItem(
                        "soontillrelics",
                        0 if seller else 900,
                        100 if seller else 0,
                        0 if seller else 100,
                        80 if seller else 0,
                    )
                ],
                None,
            )
        repo.record_market_observations(
            conn, 10, AT, None, "synthetic", [MarketItem("soontillrelics", 900, 0, 100, 0)], None
        )
        repo.set_meta(conn, trials.META_KEY, trials.fingerprint(conn, settings, engine.rules))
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
        calls.append((request.mode, tuple(item.market_id for item in request.offers), current_thread().name))
        return original(request, cancelled=cancelled)

    monkeypatch.setattr(engine, "estimate_rare_sellers", observed)
    main = qt.MainWindow(engine, settings, background_views=True)
    main.timer.stop()
    copied = []
    monkeypatch.setattr(main, "_copy_name", copied.append)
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
        assert events["rare_nearby"].wait(30), "Synthetic search worker did not return"
        app.processEvents()
        assert panel.result is not None and len(panel.result.seller_offers) >= 17
        QTest.mouseClick(panel.estimate_all_button, Qt.MouseButton.LeftButton)
        assert events["rare_nearby_estimate"].wait(60), "Synthetic first batch did not return"
        app.processEvents()
        assert panel._estimate_pending is None and len(panel._estimate_attempted) == 16
        cohort = panel._estimate_cohort
        current_market = getattr(main, "_market_selection_stamp", None)
        current_result = panel.result
        evidence = {
            "cohort_size": len(cohort),
            "attempted": len(panel._estimate_attempted),
            "ready": panel._estimate_ready(),
            "cohort_current": panel._cohort_current(),
            "same_result": panel._estimate_cohort_result is current_result,
            "ram_key_matches": engine.rare_nearby_ram_key()
            == (current_result.database_identity[0], current_result.database_generation),
            "context_matches": panel._estimate_context == engine.rare_circuit_context_stamp,
            "market_received": isinstance(current_market, str) and bool(current_market),
            "market_matches": panel._estimate_market_stamp == current_market,
            "strict_market_required": main._market_strict_verification_required,
        }
        print("SYNTHETIC_GUARDS", " ".join(f"{key}={value}" for key, value in evidence.items()))
        assert panel.estimate_next_button.isEnabled(), evidence
        before_rows = dict(panel._estimate_rows)
        events["rare_nearby_estimate"].clear()
        QTest.mouseClick(panel.estimate_next_button, Qt.MouseButton.LeftButton)
        assert events["rare_nearby_estimate"].wait(60), "Synthetic continuation worker did not return"
        app.processEvents()
        assert panel._estimate_pending is None and len(panel._estimate_attempted) == len(cohort)
        assert panel._estimate_cohort == cohort and len(calls) == 2
        assert [entry[0] for entry in calls] == ["visible_batch", "continuation_batch"]
        assert all(entry[2] == "emerit-rare-nearby" for entry in calls)
        assert len(calls[0][1]) >= 17 and len(calls[1][1]) == len(cohort) - 16
        assert set(calls[0][1][:16]).isdisjoint(calls[1][1])
        assert all(
            panel._estimate_rows[key] == value
            for key, value in before_rows.items()
            if key in panel._estimate_attempted and key[1] in calls[0][1][:16]
        )
        next_keys = [key for key in panel._sale_admissions if key[1] in calls[1][1]]
        assert next_keys, "No second-batch sale action was admitted"
        next_key = next_keys[0]
        assert next_key in panel._estimate_rows
        table = panel.tables[0]
        for row in range(table.rowCount()):
            table.selectRow(row)
            if panel._selected() is not None and panel._selected().market_id == next_key[1]:
                break
        else:
            raise AssertionError("Second-batch seller not displayed")
        assert panel.copy_sale_button.isEnabled()
        QTest.mouseClick(panel.copy_sale_button, Qt.MouseButton.LeftButton)
        assert len(copied) == 1
        assert panel.grab().save(str(tmp_path / f"{language}-real-worker.png"))
    finally:
        main.quitting = True
        main.stop_views()
        engine.unsubscribe(main.listener)
        main.close()
        app.processEvents()
        i18n.install(old_language)
