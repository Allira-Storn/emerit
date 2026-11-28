# SPDX-License-Identifier: GPL-3.0-or-later
"""Real MainWindow, frozen synthetic sellers, nearby search and warm sheet return."""

import threading

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from emerit import rare_nearby, rare_nearby_registry
from emerit.app import navigation_trace
from emerit.storage import db
from tests import test_acquisition_mining_source as acquisition_fixture
from tests.test_mining_loops import TARGET
from tests.test_rare_catalogue_sellers_20261108 import SYMBOL, seller
from tests.test_rare_ship_plan import AT, capture
from tests.test_sheet_cache_qt import native as native
from tests.test_sheet_cache_qt import readers, retained
from tests.test_sheet_cache_qt import source_native as source_native


@pytest.fixture
def seeded_before_window(monkeypatch):
    setup_world = acquisition_fixture.setup_world

    def with_rare_sellers(settings):
        conn = setup_world(settings)
        assert conn.in_transaction
        for number in range(1, 65):
            market, name = seller(conn, number, with_quote=False)
            conn.execute("UPDATE systems SET x=? WHERE system_address=?", (100.0 + number / 10.0, 1000 + number))
            capture(conn, market=market, name=name, rare=True, stock=50, commodity=SYMBOL)
        seller(conn, 65, stock=81)
        conn.execute("UPDATE systems SET x=106.5 WHERE system_address=1065")
        conn.execute("UPDATE stations SET status='Damaged',status_at=? WHERE market_id=1001", (AT,))
        return conn

    monkeypatch.setattr(acquisition_fixture, "setup_world", with_rare_sellers)


def test_real_main_original_bridge_and_warm_sheet_survive_seller_discovery(seeded_before_window, native, monkeypatch):
    from time import monotonic

    app, engine, main = native
    sheet = main.consulted
    assert sheet.guide_address == TARGET
    assert sheet.rare_sellers._result is not None, "the actual sheet's seller cache must already be populated"
    sellers_before = sheet.rare_sellers._result
    request = rare_nearby.Request("Cible", 50)
    original = engine.search_rare_nearby(request)
    assert len(original.offers) == 64 and original.seller_offers is None
    main._publish_rare_nearby(original)
    reference = rare_nearby_registry.reference_for(main._nearby_registry, TARGET)
    assert reference is not None and len(reference.hint.candidates) == 64
    cached = retained(main)
    original_admission = cached.admission

    counts = readers(engine, monkeypatch)
    counts["local_rare_search"] = 0
    counts["sql_connection"] = 0
    completed = threading.Event()
    real_search = engine.search_rare_nearby
    real_open = engine._read

    def observed_search(*args, **kwargs):
        counts["local_rare_search"] += 1
        try:
            return real_search(*args, **kwargs)
        finally:
            if kwargs.get("include_catalogue") is True:
                completed.set()

    def observed_open(*args, **kwargs):
        counts["sql_connection"] += 1
        return real_open(*args, **kwargs)

    monkeypatch.setattr(engine, "search_rare_nearby", observed_search)
    monkeypatch.setattr(engine, "_read", observed_open)
    main.tabs.setCurrentWidget(main.candidates_page)
    main.open_rare_nearby()
    panel = main.rare_nearby_panel
    emitted = threading.Event()
    assert panel.center.text() == "Cible"
    panel.radius.setValue(50)
    expected_serial = panel._serial + 1

    def observed_emission(name, payload):
        if name != "rare_nearby" or not isinstance(payload, navigation_trace.Reply):
            return
        if payload.read.component == "rare_market_search" and payload.value[0] == expected_serial:
            emitted.set()

    panel._bridge.completed.connect(observed_emission, Qt.ConnectionType.DirectConnection)
    QTest.mouseClick(panel.search, Qt.MouseButton.LeftButton)
    assert completed.wait(8), "catalogue worker did not finish"
    assert emitted.wait(8), "the real worker did not emit its Qt signal"
    deadline = monotonic() + 8
    while panel._serial == expected_serial and panel._running and monotonic() < deadline:
        QTest.qWait(1)  # Receive the original queued slot without replacing its connection.
    assert panel._serial == expected_serial and not panel._running, "the matching Qt result was not received"
    assert panel.result is not None and panel._failure is None
    assert (panel.result.seller_offers[0].market_id, panel.result.seller_offers[0].stock) == (1065, 81)
    assert panel.tables[0].item(0, 0).text() == "Seller 65"
    assert panel.tables[0].item(0, 5).text() == "81"
    assert "Mérites/h non estimés ici" in panel.context.text()
    assert "personnel" not in (panel.status.text() + panel.context.text()).casefold()
    assert any(item.market_id == 1001 and item.station_closed is True for item in panel.result.seller_leads)
    assert rare_nearby_registry.reference_for(main._nearby_registry, TARGET) is reference
    assert rare_nearby_registry.project_result(panel.result) == rare_nearby_registry.project_result(original)

    counts["sql_statement"] = 0
    for method in ("execute", "executemany", "executescript"):
        original_sql = getattr(db._Cursor, method)

        def observed_sql(cursor, *args, _real=original_sql, **kwargs):
            counts["sql_statement"] += 1
            return _real(cursor, *args, **kwargs)

        monkeypatch.setattr(db._Cursor, method, observed_sql)
    before = counts.copy()
    main.tabs.setCurrentWidget(sheet)
    app.processEvents()
    assert counts == before, (before, counts)
    assert retained(main).admission == original_admission
    assert sheet.rare_sellers._result is sellers_before
    assert sheet.guide_address == TARGET and sheet._loading is None and not sheet._guide_stale
    assert counts["guide"] == 0 and counts["local_rare_search"] == 1
    assert counts["sql_statement"] == 0
