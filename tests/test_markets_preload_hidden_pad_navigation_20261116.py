"""Combined synthetic navigation guard for Markets preload and hidden-pad details."""

import threading
from dataclasses import replace
from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import collector, i18n, powerplay, trials
from emerit.app import present, qt, system_sheet
from emerit.app.engine import AppEngine
from emerit.records import MarketItem
from emerit.storage import repo
from tests.test_destinations_first_paint_20261112 import wait_for
from tests.test_markets import _prices, _station
from tests.test_sheet_powerplay_preload import PaintProbe
from tests.test_strategy_document_context_qt import frozen_business_clocks as frozen_business_clocks
from tests.test_tracking import HOME, LHS, NOW, _prefs, _prepare
from tests.test_tracking_view import _close


def test_navigation_revokes_preload_and_hidden_pad_before_old_response(settings, monkeypatch, frozen_business_clocks):
    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)

    for module in (collector, powerplay, trials, system_sheet):
        if hasattr(module, "datetime"):
            monkeypatch.setattr(module, "datetime", FrozenDatetime)
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.isoformat())
    language = i18n.current()
    i18n.install("fr")
    conn = _prepare(settings)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _station(conn, 901, LHS, "Aster 42", "Medium synthetic port", pad="M")
        _prices(
            conn,
            901,
            "Aster 42",
            "Medium synthetic port",
            [MarketItem("platinum", 100_000, 0, 50, 0)],
            seen=NOW.isoformat(),
        )
        conn.execute("COMMIT")
    finally:
        conn.close()
    app = QApplication.instance() or QApplication([])
    assert app.platformName() == "offscreen"
    engine = AppEngine(
        replace(settings, jobs_enabled=False, required_pad="L"),
        clock=lambda: NOW,
        enable_journal=False,
        enable_eddn=False,
    )
    monkeypatch.setattr(engine, "strategy_prefs", _prefs)
    engine._job_role_context()
    main = qt.MainWindow(engine, engine.settings, background_views=True)
    main.timer.stop()
    owner = main.consulted
    paint = []
    probe = PaintProbe(owner, paint)
    probe.viewport.installEventFilter(probe)
    probe.holder.installEventFilter(probe)
    started, release, returned = threading.Event(), threading.Event(), threading.Event()
    original = engine.markets_here
    panel = owner.markets_panel
    apply = panel._apply_here
    old_applied = []

    def blocked(*args, **kwargs):
        started.set()
        if not release.wait(20):
            raise TimeoutError("synthetic visible read not released")
        return original(*args, **kwargs)

    def observe(payload, **kwargs):
        result = apply(payload, **kwargs)
        if not kwargs.get("_speculative") and getattr(getattr(payload, "context", None), "address", None) == LHS:
            old_applied.append(result)
            returned.set()
        return result

    monkeypatch.setattr(engine, "markets_here", blocked)
    monkeypatch.setattr(panel, "_apply_here", observe)
    try:
        main.open_system(LHS, None, facet="todo", allow_enrichment=False)
        main.show()
        wait_for(lambda: "paint" in paint and owner._markets_preload_packet is not None)
        index = present.SHEET_FACETS.index("markets")
        QTest.mouseClick(owner.facet_bar, Qt.MouseButton.LeftButton, pos=owner.facet_bar.tabRect(index).center())
        wait_for(started.is_set)
        assert panel._here_pending and panel._preload_data_waits_visible
        assert panel.data is not None and not panel.hidden_pad_button.isHidden()
        QTest.mouseClick(panel.hidden_pad_button, Qt.MouseButton.LeftButton)
        assert not panel.hidden_pad_text.isHidden() and "Medium synthetic port" in panel.hidden_pad_text.toPlainText()
        main.open_system(HOME, None, facet="todo", allow_enrichment=False)
        assert panel.address != LHS and not panel._preload_data_waits_visible
        assert panel.hidden_pad_button.isHidden() and panel.hidden_pad_text.toPlainText() == ""
        release.set()
        wait_for(returned.is_set)
        assert old_applied == [False]
        assert panel.address != LHS and panel.hidden_pad_button.isHidden()
    finally:
        release.set()
        _close(app, engine, main)
        i18n.install(language)
