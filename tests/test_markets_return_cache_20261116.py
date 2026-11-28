"""A returned sheet avoids a redundant Markets prefetch without reusing stale work."""

import copy
import threading
import time
from dataclasses import replace
from datetime import datetime

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import collector, i18n, powerplay, trials
from emerit.app import present, qt, system_sheet
from emerit.app.engine import AppEngine
from emerit.storage import repo
from tests.test_destinations_first_paint_20261112 import wait_for
from tests.test_sheet_powerplay_preload import PaintProbe
from tests.test_strategy_document_context_qt import frozen_business_clocks as frozen_business_clocks
from tests.test_tracking import HOME, LHS, NOW, _prefs, _prepare
from tests.test_tracking_view import _close


@pytest.mark.parametrize("case", ("ready", "hold_changed", "confirmed", "context_aba", "deferred"))
def test_return_reuses_only_current_markets(settings, monkeypatch, frozen_business_clocks, case):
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
    preload_reads, started = [], []
    original_read = engine._markets_here_read
    original_start = owner._start_markets_preload

    def read(*args, **kwargs):
        if threading.current_thread().name == "emerit-markets-preload":
            preload_reads.append(True)
        return original_read(*args, **kwargs)

    def start(capture):
        original_start(capture)
        started.append(capture)

    monkeypatch.setattr(engine, "_markets_here_read", read)
    monkeypatch.setattr(owner, "_start_markets_preload", start)
    try:
        main.open_system(LHS, None, facet="todo", allow_enrichment=False)
        main.show()
        wait_for(lambda: "paint" in painted and owner._markets_preload_packet is not None)
        assert len(preload_reads) == 1
        initial = owner._markets_preload_packet
        key, revision = initial[2], initial[3]
        capture = initial[1]
        next_navigation = (capture[0], capture[1] + 1, *capture[2:])
        changed_generation = (*next_navigation[:2], next_navigation[2] + 2, *next_navigation[3:])
        assert owner._can_rebind_markets_preload(initial, key, revision, next_navigation)
        assert not owner._can_rebind_markets_preload(initial, key, revision, changed_generation)
        expired = list(initial)
        expired[6] = time.monotonic() - 61
        assert not owner._can_rebind_markets_preload(tuple(expired), key, revision, next_navigation)
        assert not owner._can_rebind_markets_preload(initial, key, (*revision, -1), next_navigation)
        changed_source = list(initial)
        changed_source[4] = (*initial[4][:3], initial[4][3] + 1)
        assert not owner._can_rebind_markets_preload(tuple(changed_source), key, revision, next_navigation)
        bad_choice = list(initial)
        bad_choice[7] = copy.deepcopy(initial[7])
        bad_choice[7]["market_selection"]["stamp"] = "invalid"
        assert not owner._can_rebind_markets_preload(tuple(bad_choice), key, revision, next_navigation)
        if case == "confirmed":
            index = present.SHEET_FACETS.index("markets")
            QTest.mouseClick(owner.facet_bar, Qt.MouseButton.LeftButton, pos=owner.facet_bar.tabRect(index).center())
            wait_for(lambda: owner.markets_panel.data is not None and not owner.markets_panel._here_pending)
            assert owner.markets_panel._cache_commands_current
        elif case == "hold_changed":
            with engine.live._lock:
                engine.live.hold = {"gold": 4}
        if case == "deferred":
            # A callback already queued before the same guide is restored must
            # really run, but its old admission must no longer launch a read.
            fired = []

            def late_start():
                fired.append(True)
                original_start(capture)

            assert owner._markets_preload_attempted == capture
            QTimer.singleShot(0, late_start)
            assert owner._try_cached_guide()
            assert capture[:3] == (
                owner._visible_data_admission(),
                owner._document_navigation,
                owner._cache_context_generation,
            )
            assert owner._markets_preload_attempted is None
            wait_for(lambda: bool(fired))
            assert len(preload_reads) == 1
            assert owner._markets_preload_packet is None
        elif case == "ready":
            # A facet round trip keeps the same context and its completed packet.
            for facet in ("mining", "todo"):
                index = present.SHEET_FACETS.index(facet)
                QTest.mouseClick(
                    owner.facet_bar, Qt.MouseButton.LeftButton, pos=owner.facet_bar.tabRect(index).center()
                )
            assert len(preload_reads) == 1
            assert owner._markets_preload_packet == initial
        else:
            previous_navigation = owner._document_navigation
            main.open_system(HOME, None, facet="todo", allow_enrichment=False)
            # Drain B's actual speculative worker before measuring the return.
            wait_for(
                lambda: (
                    len(preload_reads) == 2
                    and owner._markets_preload_packet is not None
                    and owner._markets_preload_packet[2].address == HOME
                )
            )
            prior_starts = len(started)
            main.open_system(LHS, None, facet="todo", allow_enrichment=False)
            wait_for(
                lambda: (
                    owner.guide_address == LHS
                    and owner._loading is None
                    and owner._document_navigation > previous_navigation
                )
            )
            for _ in range(6):
                app.processEvents()
            if case == "hold_changed":
                # Cargo participates in the guide key: its change causes a
                # genuine cache miss and a newly calculated guide for A.
                assert owner._cache_active_key != capture[3]
                assert owner._cache_activation is None
                wait_for(
                    lambda: (
                        len(preload_reads) == 3
                        and owner._markets_preload_packet is not None
                        and owner._markets_preload_packet[2].address == LHS
                    )
                )
                assert len(started) > prior_starts
                assert owner._markets_preload_packet[5] == (("gold", 4),)
            else:
                assert len(preload_reads) == 2
                assert len(started) == prior_starts
                assert owner._markets_preload_arm is None
                assert owner._markets_preload_packet is None
        index = present.SHEET_FACETS.index("markets")
        QTest.mouseClick(owner.facet_bar, Qt.MouseButton.LeftButton, pos=owner.facet_bar.tabRect(index).center())
        wait_for(lambda: owner.markets_panel.data is not None and not owner.markets_panel._here_pending)
        assert owner.markets_panel.data["hold"] == {"gold": 4 if case == "hold_changed" else 3}
    finally:
        _close(app, engine, main)
        i18n.install(language)
