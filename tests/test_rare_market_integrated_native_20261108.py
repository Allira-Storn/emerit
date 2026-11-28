# SPDX-License-Identifier: GPL-3.0-or-later
"""One frozen synthetic Engine-to-worker-to-panel seller discovery witness."""

import sys
import threading
import time
import traceback

import pytest

pytest.importorskip("PySide6")

import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt, QThread, Slot
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import rare_catalogue_sellers, rare_nearby, rare_nearby_registry
from emerit.app.qt import MainWindow
from emerit.app.rare_nearby_qt import SearchPanel
from emerit.storage import db
from tests.test_rare_catalogue_sellers_20261108 import SYMBOL, center, seller
from tests.test_rare_ship_plan import AT, capture
from tests.test_ship_roles_engine import owner as owner


class Host:
    """Real panel and registry publication with a deliberately minimal host."""

    def __init__(self, engine):
        self.engine = engine
        self.quitting = False
        self._rare_stopping = False
        self._nearby_registry = rare_nearby_registry.RegistryState()
        self.sheets = ()

    def _publish_rare_nearby(self, result):
        MainWindow._publish_rare_nearby(self, result)

    def open_system(self, *_args, **_kwargs):
        raise AssertionError("The synthetic witness does not open a sheet")

    def _copy_name(self, *_args):
        raise AssertionError("The synthetic witness does not write to the clipboard")


class OwnedPanel:
    """Dispose only the synthetic panel and its receiver on their GUI thread."""

    def __init__(self, app, panel):
        self.app, self.panel = app, panel
        self.receiver = None
        self.panel_patch = pytest.MonkeyPatch()
        self.renderer_patched = self.receiver_connected = False
        self.panel_watched = self.receiver_watched = False
        self.worker = None
        self.gui_ident = threading.get_ident()
        self.destroyed = []
        destroyed = self.destroyed

        def panel_destroyed(_object=None):
            destroyed.append(("panel", threading.get_ident()))

        def receiver_destroyed(_object=None):
            destroyed.append(("receiver", threading.get_ident()))

        self.panel_destroyed, self.receiver_destroyed = panel_destroyed, receiver_destroyed

    def __enter__(self):
        return self

    def watch_panel(self):
        self.panel.destroyed.connect(self.panel_destroyed, Qt.ConnectionType.DirectConnection)
        self.panel_watched = True

    def trace_render(self, callback):
        self.panel_patch.setattr(self.panel, "_render", callback)
        self.renderer_patched = True

    def watch_receiver(self, receiver):
        self.receiver = receiver
        receiver.destroyed.connect(self.receiver_destroyed, Qt.ConnectionType.DirectConnection)
        self.receiver_watched = True

    def connect_receiver(self, receiver):
        self.watch_receiver(receiver)
        self.panel._bridge.completed.disconnect(self.panel._receive)
        self.panel._bridge.completed.connect(receiver.receive)
        self.receiver_connected = True

    def __exit__(self, _kind, primary, _traceback):
        try:
            panel, receiver = self.panel, self.receiver
            assert QThread.currentThread() == self.app.thread()
            self.worker = panel._worker._thread if panel._worker is not None else None
            panel.stop()
            if self.worker is not None and self.worker.is_alive():
                raise RuntimeError("Synthetic worker did not stop; Qt bridge kept alive")
            if self.receiver_connected:
                panel._bridge.completed.disconnect(receiver.receive)
            self.panel_patch.undo()
            if self.renderer_patched:
                del panel._render
            panel.close()
            if receiver is not None:
                receiver.deleteLater()
                QCoreApplication.sendPostedEvents(receiver, QEvent.Type.DeferredDelete)
            panel.deleteLater()
            QCoreApplication.sendPostedEvents(panel, QEvent.Type.DeferredDelete)
            self.app.processEvents()
            assert not shiboken6.isValid(panel)
            assert receiver is None or not shiboken6.isValid(receiver)
            expected = []
            if self.panel_watched:
                expected.append(("panel", self.gui_ident))
            if self.receiver_watched:
                expected.append(("receiver", self.gui_ident))
            assert sorted(self.destroyed) == sorted(expected)
        except BaseException as cleanup_error:
            if primary is None:
                raise
            primary.add_note("Synthetic panel cleanup failed: " + repr(cleanup_error))
        return False


def test_frozen_real_worker_finds_65th_seller_without_changing_p0_sheet_projection(owner, monkeypatch):
    engine, settings, _requests = owner  # owner freezes the clock before constructing the engine
    conn = db.connect(settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        center(conn)
        for number in range(1, 65):
            market, name = seller(conn, number, with_quote=False)
            capture(conn, market=market, name=name, rare=True, stock=50, commodity=SYMBOL)
        seller(conn, 65, stock=81)
        conn.execute("UPDATE market_observations SET last_confirmed_at='2026-09-14T19:00:00Z' WHERE market_id=1065")
        conn.execute("UPDATE stations SET status='Damaged',status_at=? WHERE market_id=1001", (AT,))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()

    request = rare_nearby.Request("Center", 200)
    start_p0 = time.monotonic()
    before = engine.search_rare_nearby(request)
    p0_seconds = time.monotonic() - start_p0
    assert before.seller_offers is None and len(before.offers) == 64
    old_hint = rare_nearby_registry.project_result(before)
    assert len(old_hint.candidates) == 64
    start_direct = time.monotonic()
    direct = engine.search_rare_nearby(request, include_catalogue=True)
    direct_seconds = time.monotonic() - start_direct
    assert len(direct.seller_offers) == 64
    print(f"synthetic P0={p0_seconds:.3f}s catalogue-direct={direct_seconds:.3f}s", flush=True)

    calls = []
    stages = []
    worker_done = threading.Event()
    started = time.monotonic()
    search = engine.search_rare_nearby
    open_read = engine._read
    resolve = rare_nearby.MarketRarityReader.resolve_many
    collect = rare_catalogue_sellers.collect

    def mark(name):
        stages.append((name, round(time.monotonic() - started, 3)))

    def traced_open(*args, **kwargs):
        mark("open-start")
        try:
            return open_read(*args, **kwargs)
        finally:
            mark("open-end")

    def traced_resolve(*args, **kwargs):
        mark("resolve-start")
        try:
            return resolve(*args, **kwargs)
        finally:
            mark("resolve-end")

    def traced_collect(*args, **kwargs):
        mark("catalogue-start")
        try:
            return collect(*args, **kwargs)
        finally:
            mark("catalogue-end")

    def observed(*args, **kwargs):
        calls.append((threading.current_thread().name, kwargs.get("include_catalogue")))
        mark("worker-start")
        try:
            return search(*args, **kwargs)
        finally:
            mark("worker-end")
            worker_done.set()

    monkeypatch.setattr(engine, "search_rare_nearby", observed)
    monkeypatch.setattr(engine, "_read", traced_open)
    monkeypatch.setattr(rare_nearby.MarketRarityReader, "resolve_many", traced_resolve)
    monkeypatch.setattr(rare_catalogue_sellers, "collect", traced_collect)
    app = QApplication.instance() or QApplication([])
    host = Host(engine)
    panel = SearchPanel(host, lambda: None)
    with OwnedPanel(app, panel) as ownership:
        ownership.watch_panel()
        receipts = []
        render = panel._render

        def observed_render():
            mark("render-start")
            try:
                return render()
            finally:
                mark("render-end")

        ownership.trace_render(observed_render)

        class Receiver(QObject):
            @Slot(str, object)
            def receive(self, name, receipt):
                mark("receive-start")
                receipts.append((name, QThread.currentThread() == app.thread()))
                try:
                    panel._receive(name, receipt)
                finally:
                    mark("receive-end")

        receiver = Receiver()
        ownership.connect_receiver(receiver)
        panel.resize(944, 700)
        panel.show()
        panel.center.setText("Center")
        panel.radius.setValue(200)
        assert panel.stock_guide.value() == 80
        QTest.mouseClick(panel.search, Qt.MouseButton.LeftButton)
        worker_done.wait(5)  # Avoid monopolising the GIL by polling Qt in a tight Python loop.
        deadline = time.monotonic() + 8
        while panel._running and time.monotonic() < deadline:
            QTest.qWait(20)
        if panel._running:
            worker = panel._worker._thread
            frame = sys._current_frames().get(worker.ident)
            pytest.fail(
                f"worker_running={worker.is_alive()} calls={calls!r} receipts={receipts!r} "
                f"stages={stages[-12:]!r} "
                f"stack={''.join(traceback.format_stack(frame)) if frame else 'unavailable'}"
            )
        assert panel._failure is None and panel.result is not None
        assert calls == [("emerit-rare-nearby", True)]
        # Fleet and search now share this bridge; each must arrive exactly once on the GUI thread.
        assert sorted(receipts) == [("rare_nearby", True), ("rare_nearby_fleet", True)]
        recorded = [(name, elapsed) for name, elapsed in stages if name not in {"resolve-start", "resolve-end"}]
        assert any(name == "catalogue-end" for name, _elapsed in recorded)
        assert any(name == "receive-start" for name, _elapsed in recorded)
        assert any(name == "receive-end" for name, _elapsed in recorded)
        print(f"synthetic worker/Qt stages={recorded!r}", flush=True)
        after = panel.result
        assert after.offers == before.offers and after.leads == before.leads
        assert rare_nearby_registry.project_result(after) == old_hint
        assert len(host._nearby_registry.entries) == 1
        assert 1065 not in {item.market_id for item in old_hint.candidates}
        assert len(after.seller_offers) == 64 and len(after.seller_leads) == 1
        assert (after.seller_offers[0].market_id, after.seller_offers[0].stock) == (1065, 81)
        assert after.seller_offers[0].quote_at == AT
        assert after.seller_offers[0].confirmed_at == "2026-09-14T19:00:00Z"
        assert after.seller_leads[0].market_id == 1001 and after.seller_leads[0].station_closed is True
        offers, leads = panel.tables
        assert offers.item(0, 0).text() == "Seller 65"
        assert offers.item(0, 5).text() == "81"
        assert "19:00:00 UTC" in offers.item(0, 6).text()
        assert leads.item(0, 0).text() == "Seller 1" and leads.item(0, 9).text() == "Fermée"
        panel.hide_small.setChecked(True)
        assert offers.rowCount() == 1 and leads.rowCount() == 0
        offers.selectRow(0)
        assert "2026-09-14T18:00:00Z" in panel.detail.toPlainText()
        assert "19:00:00 UTC" in panel.detail.toPlainText()
    assert ownership.worker is not None and not ownership.worker.is_alive()
    assert sorted(receipts) == [("rare_nearby", True), ("rare_nearby_fleet", True)]
