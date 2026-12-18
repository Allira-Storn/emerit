"""Exercise the visible Markets path when a prepared local read is available."""

import gc
import threading
from dataclasses import replace
from datetime import datetime

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import collector, i18n, powerplay, trials
from emerit.app import present, qt, system_sheet
from emerit.app.engine import AppEngine
from emerit.storage import repo
from tests.test_destinations_first_paint_20261112 import wait_for
from tests.test_sheet_powerplay_preload import PaintProbe
from tests.test_strategy_document_context_qt import frozen_business_clocks as frozen_business_clocks
from tests.test_tracking import LHS, NOW, _prefs, _prepare
from tests.test_tracking_view import _close


@pytest.mark.parametrize("case", ("confirmed", "hold_changed", "retry", "close_during_read"))
def test_preloaded_markets_yield_to_visible_read(settings, monkeypatch, frozen_business_clocks, case):
    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)

    for module in (collector, powerplay, trials, system_sheet):
        if hasattr(module, "datetime"):
            monkeypatch.setattr(module, "datetime", FrozenDatetime)
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.isoformat())
    # Collect cycles from the previous window on the GUI thread before starting new readers.
    gc.collect()
    language = i18n.current()
    i18n.install("fr")
    _prepare(settings).close()
    app = QApplication.instance() or QApplication([])
    assert app.platformName() == "offscreen"
    engine = AppEngine(
        replace(settings, jobs_enabled=False), clock=lambda: NOW, enable_journal=False, enable_eddn=False
    )
    monkeypatch.setattr(engine, "strategy_prefs", _prefs)
    engine._job_role_context()
    with engine.live._lock:
        engine.live.hold = {"gold": 3}
    main = qt.MainWindow(engine, engine.settings, background_views=True)
    main.timer.stop()
    owner = main.consulted
    painted = []
    probe = PaintProbe(owner, painted)
    probe.viewport.installEventFilter(probe)
    probe.holder.installEventFilter(probe)
    release, started, preload_started = threading.Event(), threading.Event(), threading.Event()
    original = engine.markets_here
    original_read = engine._markets_here_read
    calls = []

    def visible(*args, **kwargs):
        calls.append(True)
        started.set()
        if not release.wait(20):
            raise TimeoutError("synthetic visible read was not released")
        if case == "retry" and len(calls) == 1:
            raise RuntimeError("synthetic visible read failed")
        result = original(*args, **kwargs)
        result["synthetic_visible"] = True
        return result

    def read(*args, **kwargs):
        if case == "close_during_read" and threading.current_thread().name == "emerit-markets-preload":
            preload_started.set()
            if not release.wait(20):
                raise TimeoutError("synthetic preload was not released")
        return original_read(*args, **kwargs)

    monkeypatch.setattr(engine, "markets_here", visible)
    monkeypatch.setattr(engine, "_markets_here_read", read)
    try:
        main.open_system(LHS, None, facet="todo", allow_enrichment=False)
        main.show()
        wait_for(lambda: "paint" in painted and owner._cache_commands_current)
        if case == "close_during_read":
            wait_for(preload_started.is_set)
            worker = main.markets_preload_views
            assert worker is not None
            stop, timeouts = worker.stop, []

            def recorded_stop(timeout=5.0):
                timeouts.append(timeout)
                stop(timeout=timeout)

            monkeypatch.setattr(worker, "stop", recorded_stop)
            main.stop_views()
            assert timeouts == [0] and main._markets_preload_stopped.is_set()
            release.set()
            worker._thread.join(5)
            app.processEvents()
            assert not worker._thread.is_alive() and owner._markets_preload_packet is None
            return
        wait_for(lambda: owner._markets_preload_packet is not None)
        panel = owner.markets_panel
        assert panel.data is None
        if case == "hold_changed":
            with engine.live._lock:
                engine.live.hold = {"gold": 4}
        index = present.SHEET_FACETS.index("markets")
        QTest.mouseClick(owner.facet_bar, Qt.MouseButton.LeftButton, pos=owner.facet_bar.tabRect(index).center())
        wait_for(started.is_set)
        if case == "hold_changed":
            assert panel.data is None
        else:
            assert panel.data is not None and panel.data["hold"] == {"gold": 3}
            assert panel._here_pending and not panel._cache_commands_current
            assert not panel.recompute.isEnabled()
            previous = panel._around_serial
            panel.request_around(force=True)
            assert panel._around_serial == previous
        release.set()
        if case == "retry":
            wait_for(lambda: panel._here_error is not None and not panel._here_pending)
            assert panel.preload_retry.isVisible() and not panel._cache_commands_current
            panel.preload_retry.click()
        wait_for(lambda: panel.data is not None and panel.data.get("synthetic_visible") and not panel._here_pending)
        assert panel.data["hold"] == {"gold": 4 if case == "hold_changed" else 3}
        assert panel._cache_commands_current
        if case == "retry":
            assert len(calls) == 2 and not panel.preload_retry.isVisible()
    finally:
        release.set()
        probe.viewport.removeEventFilter(probe)
        probe.holder.removeEventFilter(probe)
        try:
            _close(app, engine, main)
        finally:
            i18n.install(language)
