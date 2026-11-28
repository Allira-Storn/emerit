# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""A full native history remains reusable on actual warm navigation."""

from __future__ import annotations

import sys
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

from emerit import combat, i18n, terms
from emerit.app.engine import AppEngine
from emerit.app.qt import MainWindow
from emerit.collector import prepare_database
from emerit.config import Settings
from emerit.journal.events import RETENTION_SIGNATURE
from emerit.storage import db, repo
from tests.test_fleet import add, outfit
from tests.test_ranking_freshness_reflow import _apply_palette

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)
A, B = 2**60 + 914, 2**60 + 915
ANAME, BNAME = "Synthetic Cache History A", "Synthetic Cache Control B"
POWER = "Arissa Lavigny-Duval"
PASSAGES = 1200


def _history() -> list[tuple[str, dict[str, Any]]]:
    result = []
    base = NOW - timedelta(hours=14)

    def event(second: int, name: str, **payload: Any) -> None:
        result.append((name, {"timestamp": (base + timedelta(seconds=second)).isoformat(), **payload}))

    event(0, "LoadGame", ShipID=1, Ship="anaconda", GameMode="Solo")
    event(1, "GameModeChange", GameMode="MainGame")
    event(2, "Loadout", **outfit(1, name="Synthetic Cache Hull", damage=24))
    event(3, "Location", SystemAddress=A, StarSystem=ANAME, Powers=[POWER], PowerplayState="Unoccupied")
    event(4, "Powerplay", Power=POWER, Merits=0)
    for index in range(PASSAGES):
        start = 10 + index * 40
        event(start, "SupercruiseDestinationDrop", Type="$Warzone_Powerplay_Med:#index=1;")
        if index == 0:
            event(start + 5, "FactionKillBond", Reward=123)
        event(start + 30, "SupercruiseEntry")
    event(
        10 + PASSAGES * 40, "Location", SystemAddress=B, StarSystem=BNAME, Powers=[POWER], PowerplayState="Unoccupied"
    )
    return result


def _settle(app: Any) -> None:
    for _ in range(6):
        app.processEvents()


def _wait(app: Any, predicate: Any) -> None:
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        _settle(app)
        if predicate():
            _settle(app)
            if predicate():
                return
        time.sleep(0.001)
    assert predicate(), "The actual native admission did not finish within its fixed bound"


def test_loaded_native_guide_is_retained_then_reused_without_readers(tmp_path, monkeypatch):
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtGui import QFont, QPalette
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from shiboken6 import isValid

    class Frozen(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

    for name, module in tuple(sys.modules.items()):
        if (name == "emerit" or name.startswith("emerit.")) and getattr(module, "datetime", None) is datetime:
            monkeypatch.setattr(module, "datetime", Frozen)
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.isoformat())
    journals = tmp_path / "synthetic-journals"
    journals.mkdir()
    settings = Settings(
        journal_dir=journals,
        data_dir=tmp_path / "synthetic-data",
        power=POWER,
        reference_system=BNAME,
        offline_mode=True,
        eddn_enabled=False,
        jobs_enabled=False,
        update_check=False,
    )
    prepare_database(settings)
    conn = db.connect(settings.db_path)
    try:
        events = add(conn, _history(), file="Journal.loaded-cache.synthetic.log")
        assert len(events) == 2407
        conn.execute("BEGIN IMMEDIATE")
        for address, name, x in ((A, ANAME, 0), (B, BNAME, 1)):
            repo.upsert_system(conn, address, name, x, 0, 0, NOW.isoformat())
            conn.execute(
                "UPDATE systems SET controlling_power=?,powerplay_state='Unoccupied' WHERE system_address=?",
                (POWER, address),
            )
        repo.set_meta(conn, "retention_signature", RETENTION_SIGNATURE)
        repo.set_meta(conn, "ui:here_oriented", "1")
        repo.set_chosen_activities(conn, frozenset({"sell_mined_resources"}))
        conn.commit()
    finally:
        conn.close()
    app = QApplication.instance() or QApplication([])
    old_font, old_palette = QFont(app.font()), QPalette(app.palette())
    old_language, old_terms = i18n.current(), terms.current()
    engine = main = None
    try:
        app.setFont(QFont("Segoe UI", 9))
        _apply_palette(app, False)
        i18n.install("fr")
        terms.install("fr")
        engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
        engine.live.feed_rows(events)
        engine._on_fleet_committed(events)
        engine._job_role_context()
        main = MainWindow(engine, settings, background_views=True)
        main.resize(1200, 800)
        main.timer.stop()
        main.coalesce.stop()
        main.guide.timer.stop()
        requests = []
        real_request = main._request_view

        def request(name: str, compute: Any, apply: Any) -> None:
            item = {"name": name, "done": False}
            requests.append(item)

            def receive(value: Any) -> None:
                apply(value)
                item["done"] = True

            real_request(name, compute, receive)

        monkeypatch.setattr(main, "_request_view", request)
        main.show()
        main.open_system(A, ANAME, facet="todo")
        panel = main.consulted

        def ready(address: int) -> bool:
            return (
                panel.guide_address == address
                and panel._loading is None
                and not panel._guide_without_history
                and not panel._guide_stale
                and panel._guide_admitted_key == (panel._guide_key(), panel._document_navigation)
                and panel._fleet_pending is None
                and panel._fleet_received == engine.advice_fleet_context_stamp
                and all(item["done"] for item in requests)
            )

        _wait(app, lambda: ready(A))
        main.coalesce.stop()
        main.pending.clear()
        capture = next(
            item["detail_data"] for item in panel._local_activity_data if item["activity_key"] == "powerplay_cz"
        )
        assert len(capture["passages"]) == PASSAGES
        assert sum(group["complete_count"] for group in capture["groups"]) == PASSAGES
        assert capture["coverage"]["retention_complete"] and not capture["coverage"]["truncated"]
        assert not capture["coverage"]["payload_budget_exceeded"]
        key, source = panel._cache_projection_key(), panel._cache_guide_source_revision
        original = main.sheet_cache.get(key, "guide")
        # This is the regression oracle after real admission, never a fixture requirement.
        assert original is not None, "A successfully admitted complete native guide must survive retention"
        text = panel.facet_texts["todo"].toPlainText()
        assert text and original.value["local_activities"]
        calls: Counter[str] = Counter()
        sql = []
        for owner, name in ((engine, "guide"), (engine, "_read"), (combat, "load")):
            real = getattr(owner, name)

            def read(*args: Any, _real: Any = real, _name: str = name, **kwargs: Any) -> Any:
                calls[_name] += 1
                return _real(*args, **kwargs)

            monkeypatch.setattr(owner, name, read)
        for name in ("connect", "connect_readonly"):
            real = getattr(db, name)

            def connect(*args: Any, _real: Any = real, **kwargs: Any) -> Any:
                connection = _real(*args, **kwargs)
                connection.set_trace_callback(sql.append)
                return connection

            monkeypatch.setattr(db, name, connect)
        destinations = main.nav.buttons["candidates"]
        assert destinations.isVisible() and destinations.isEnabled()
        navigation_start = len(requests)
        QTest.mouseClick(destinations, Qt.MouseButton.LeftButton)
        drained = []
        view_drained = []
        main._request_view("synthetic_cache_view_drain", lambda: None, lambda _value: view_drained.append(True))
        drain_name = "synthetic_cache_navigation_drain"
        main._appliers[drain_name] = lambda _value: drained.append(True)
        try:
            main.local_ranking_views.request(drain_name, lambda: None)
            _wait(
                app,
                lambda: (
                    bool(drained)
                    and bool(view_drained)
                    and any(item["name"] == "table" for item in requests[navigation_start:])
                    and all(item["done"] for item in requests)
                    and main._page_table_inflight is None
                    and main._page_first_paint_inflight is None
                    and not main.coalesce.isActive()
                ),
            )
        finally:
            main._appliers.pop(drain_name, None)
        assert not calls["guide"] and not calls["load"]
        calls.clear()
        baseline = len(requests)
        sql.clear()
        chip = main.nav.pins.chip(A, last=True)
        assert chip is not None and chip.isVisible() and chip.isEnabled()
        QTest.mouseClick(chip, Qt.MouseButton.LeftButton)
        _settle(app)
        assert len(requests) == baseline and not calls and not sql
        assert panel.facet_texts["todo"].toPlainText() == text
        main.open_system(B, BNAME, facet="todo")
        _wait(app, lambda: ready(B))
        main.coalesce.stop()
        main.pending.clear()
        baseline = len(requests)
        calls.clear()
        sql.clear()
        assert time.monotonic() - original.received_at < 60
        main.open_system(A, ANAME, facet="todo")
        _settle(app)
        assert panel._cache_projection_key() == key
        assert panel._cache_guide_source_revision == source
        assert panel.guide_address == A and panel._loading is None and not panel._guide_stale
        assert panel._cache_commands_current and panel._visible_data_admission() == original.admission
        assert panel.facet_texts["todo"].toPlainText() == text
        assert len(requests) == baseline and not calls and not sql
        assert main.sheet_cache.budget.nodes <= main.sheet_cache.max_nodes
        assert main.sheet_cache.budget.chars <= main.sheet_cache.max_chars
    finally:
        try:
            if main is not None:
                main.timer.stop()
                main.coalesce.stop()
                main.guide.timer.stop()
                main._ground_settle.stop()
                main.stop_views()
                assert not main.views._thread.is_alive() and not main.merits_views._thread.is_alive()
                engine.unsubscribe(main.listener)
                main.quitting = True
                children = main.sheets
                main.close()
                main.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                _settle(app)
                assert not isValid(main) and all(not isValid(child) for child in children)
        finally:
            try:
                if engine is not None:
                    engine.stop()
            finally:
                app.setFont(old_font)
                app.setPalette(old_palette)
                i18n.install(old_language)
                terms.install(old_terms)
