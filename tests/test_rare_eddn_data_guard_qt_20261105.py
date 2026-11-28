"""Real synthetic Qt sheets retain their rare guard across market commits."""

import json
import threading
import zlib
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

from emerit import rare_eddn_watch as watch
from emerit.app import qt
from emerit.eddn import listener as listener_module
from emerit.eddn.normalize import SCHEMA_COMMODITY
from emerit.powerplay import iso_utc
from emerit.records import MarketItem
from emerit.storage import db, repo
from emerit.storage.writer import Writer
from tests.test_rare_circuit_reader import _prepare
from tests.test_rare_dedicated_lane_20261104 import pump_until
from tests.test_rare_eddn_data_guard_20261105 import power_packet
from tests.test_rare_ship_plan import AT, station
from tests.test_ship_roles_engine import NOW, Frozen
from tests.test_ship_roles_engine import owner as owner


def packet(at, *, market=11, price=100, commodity="syntheticrare"):
    return zlib.compress(
        json.dumps(
            {
                "$schemaRef": SCHEMA_COMMODITY,
                "header": {"gameversion": "4.4.1.1", "gatewayTimestamp": iso_utc(NOW)},
                "message": {
                    "timestamp": iso_utc(at),
                    "marketId": market,
                    "systemName": "Origin",
                    "stationName": "Port 11",
                    "commodities": [{"name": commodity, "sellPrice": 0, "buyPrice": price, "demand": 0, "stock": 30}],
                },
            }
        ).encode("utf-8")
    )


def test_two_sheets_keep_dated_results_safe_across_commodity_changes(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    conn = db.connect(settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.upsert_system(conn, 3, "Other Target", 0, 5, 0, AT)
        conn.execute(
            "UPDATE systems SET controlling_power=?,powerplay_state='Fortified' WHERE system_address=3",
            (settings.power,),
        )
        station(conn, 30, 3, "Other Target")
        repo.upsert_market(conn, 30, "Other Target", "Port 30", False, AT, "synthetic")
        repo.record_market_observations(
            conn, 30, AT, None, "synthetic", [MarketItem("syntheticrare", 500, 0, 100, 0)], None
        )
        conn.execute("COMMIT")
    finally:
        conn.close()
    monkeypatch.setattr(qt, "datetime", Frozen)
    monkeypatch.setattr(listener_module, "datetime", Frozen)
    settings = replace(settings, commodity_watchlist=None)
    writer = Writer(settings.db_path, batch_size=1, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    engine.writer = writer
    app = QApplication.instance() or QApplication([])
    assert app.platformName() == "offscreen"
    release = threading.Event()
    main = None
    try:
        listener = listener_module.EddnListener(
            settings,
            writer,
            threading.Event(),
            rare_pp_begin=engine._rare_eddn_begin,
            rare_data_begin=engine._rare_eddn_data_begin,
        )
        main = qt.MainWindow(engine, settings, background_views=True)
        main.timer.stop()
        main.coalesce.stop()
        main.show()
        main.tabs.setCurrentWidget(main.here)
        main.here.show_facet("todo")
        here = main.here.rare_circuit
        here.sync()
        assert pump_until(lambda: here._automatic_received and here._shown is not None)
        assert here._shown.packet["plan"]["proposals"]
        here_old = deepcopy(here._shown.packet)
        assert here_old["plan"]["proposals"][0]["circuit"]["base"]["system_address"] == 1
        here.panel.fold.setChecked(True)
        assert pump_until(lambda: bool(here.panel.buttons))
        here_old_button = here.panel.buttons[0]

        main.open_system(3, "Other Target", facet="todo", allow_enrichment=False)
        consulted = main.consulted.rare_circuit
        consulted.sync()
        assert pump_until(lambda: consulted._automatic_received and consulted._shown is not None)
        old = deepcopy(consulted._shown.packet)
        assert old["plan"]["proposals"] and here_old["computed_at"] == old["computed_at"]
        assert old["plan"]["proposals"][0]["circuit"]["base"]["system_address"] == 3
        consulted.panel.fold.setChecked(True)
        assert pump_until(lambda: bool(consulted.panel.buttons))
        old_button = consulted.panel.buttons[0]
        attempted = []
        monkeypatch.setattr(main, "open_system", lambda *args, **kwargs: attempted.append((args, kwargs)))
        stamp = engine.rare_circuit_context_stamp
        listener.process_message(power_packet(NOW - timedelta(seconds=5), address=999))
        assert writer.barrier(10) and writer.failures == 0
        assert engine.rare_circuit_context_stamp == stamp
        consulted.sync()
        assert consulted._automatic_received and consulted._shown.packet == old
        listener.process_message(packet(NOW - timedelta(seconds=4), market=999, commodity="copper"))
        assert writer.barrier(10) and writer.failures == 0
        assert engine.rare_circuit_context_stamp == stamp
        consulted.sync()
        assert consulted._automatic_received and consulted._shown.packet == old

        entered = threading.Event()

        def block(_conn):
            entered.set()
            assert release.wait(15)

        assert writer.submit_receipt(block, timeout=1).accepted and entered.wait(5)
        listener.process_message(packet(NOW - timedelta(seconds=3)))
        assert engine.rare_eddn_state == "pending"
        consulted.sync()
        assert consulted._shown.packet == old and not consulted._automatic_received
        assert consulted.panel.buttons
        assert all(not button.isEnabled() for button in consulted.panel.buttons)
        assert not engine.rare_eddn_action_admitted(stamp)
        old_button.clicked.emit()  # queued stale callback, not just a disabled click
        here_old_button.clicked.emit()
        assert attempted == []
        release.set()
        assert writer.barrier(10) and writer.failures == 0
        consulted.sync()
        assert pump_until(lambda: consulted._automatic_received)
        assert consulted._shown.packet == old

        listener.process_message(packet(NOW - timedelta(seconds=2), price=101))
        assert writer.barrier(10) and writer.failures == 0
        consulted.sync()
        assert pump_until(lambda: consulted._automatic_received and consulted._shown.packet != old)
        assert consulted._shown.packet["plan"]["proposals"][0]["ask"] == 101

        main.tabs.setCurrentWidget(main.here)
        main.here.show_facet("todo")
        here.sync()
        assert pump_until(lambda: here._automatic_received and here._shown.packet != here_old)
        assert here._shown.packet["plan"]["proposals"][0]["ask"] == 101

        # A PP mutation that names only the consulted target must still see the
        # union of the two real sheet dependencies before the Writer commits.
        before_target_change = engine.rare_circuit_semantic_key
        old_here_button = here.panel.buttons[0]
        old_consulted_button = consulted.panel.buttons[0]
        release.clear()
        entered.clear()
        assert writer.submit_receipt(block, timeout=1).accepted and entered.wait(5)
        listener.process_message(power_packet(NOW - timedelta(seconds=1), address=3))
        assert engine.rare_eddn_state == "pending"
        assert not engine.rare_eddn_action_admitted(engine.rare_circuit_context_stamp)
        old_here_button.clicked.emit()
        old_consulted_button.clicked.emit()
        assert attempted == []
        release.set()
        assert writer.barrier(10) and writer.failures == 0
        assert engine.rare_circuit_semantic_key != before_target_change

        # A permanently failed guard preserves the old result while making
        # the unavailable state visible on the next native sheet sync.
        engine._rare_eddn_watch = watch.Registry(max_reservations=1, max_overflow_reservations=1)
        first = engine._rare_eddn_data_begin(writer, scope=watch.Scope.receive(markets=(991,)))
        second = engine._rare_eddn_data_begin(writer, scope=watch.Scope.receive(markets=(992,)))
        assert first is not None and second is not None
        previous_notice = here.panel.notice.text()
        listener.process_message(packet(NOW, market=993))
        assert writer.barrier(10) and writer.failures == 0 and engine.rare_eddn_state == "error"
        here.sync()
        assert here.panel.notice.text() != previous_notice
        assert here.panel.buttons and all(not button.isEnabled() for button in here.panel.buttons)
        assert not engine.rare_eddn_action_admitted(engine.rare_circuit_context_stamp)
        second(False)
        first(False)
    finally:
        release.set()
        if main is not None:
            main.quitting = True
            main.timer.stop()
            main.coalesce.stop()
            main.stop_views()
            engine.unsubscribe(main.listener)
            main.close()
            main.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()
        writer.stop(timeout=10)
        assert not writer.is_alive()
        engine.writer = None
