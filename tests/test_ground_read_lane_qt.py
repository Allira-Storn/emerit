# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Ground command admission follows its own real reader, independently of general views."""

from __future__ import annotations

import sys
import time
from datetime import UTC, datetime
from threading import Event
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QScrollArea
from shiboken6 import isValid

from emerit.app.engine import AppEngine
from emerit.app.qt import MainWindow
from emerit.collector import run_backfill
from emerit.config import Settings
from emerit.records import EventRow
from emerit.storage import db, repo
from tests.conftest import write_journal
from tests.test_fleet import outfit
from tests.test_trials import _ev

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)
ADDRESS, BODY = 902, "Synthetic ground lane 3"


def wait(predicate: Any, seconds: float = 3) -> bool:
    deadline = time.perf_counter() + seconds
    while True:
        while not predicate() and time.perf_counter() < deadline:
            QApplication.processEvents()
            time.sleep(0.001)
        # A queued invalidation can revoke the condition during the final event pass.
        QApplication.processEvents()
        if predicate():
            return True
        if time.perf_counter() >= deadline:
            return False


@pytest.fixture
def lane(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    class Frozen(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)

    for name, module in tuple(sys.modules.items()):
        if name.startswith("emerit") and getattr(module, "datetime", None) is datetime:
            monkeypatch.setattr(module, "datetime", Frozen)
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.isoformat())
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    old_font = QFont(app.font())
    app.setFont(QFont("Segoe UI", 9))
    settings = Settings(
        journal_dir=tmp_path / "journals",
        data_dir=tmp_path / "data",
        power="Arissa Lavigny-Duval",
        reference_system="Synthetic ground lane",
        offline_mode=True,
        eddn_enabled=False,
        jobs_enabled=False,
        update_check=False,
        journal_backfill=True,
    )
    settings.journal_dir.mkdir()
    events = [
        _ev("19:00:00", "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="SYNTHETIC"),
        _ev("19:00:01", "LoadGame", FID="F_SYNTHETIC_GROUND", ShipID=1, Ship="anaconda", GameMode="Solo"),
        _ev("19:00:02", "GameModeChange", GameMode="MainGame"),
        _ev("19:00:03", "Loadout", **outfit(1, name="SYNTHETIC ground entry hull")),
        _ev("19:00:04", "Powerplay", Power=settings.power, Merits=1000),
        _ev(
            "19:00:05",
            "Location",
            StarSystem="Synthetic ground lane",
            SystemAddress=ADDRESS,
            StarPos=[0, 0, 0],
            Population=1_000_000,
            Powers=[settings.power],
            ControllingPower=settings.power,
            PowerplayState="Exploited",
        ),
    ]
    write_journal(settings.journal_dir, "Journal.2026-09-14T190000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    rows = [dict(row) for row in conn.execute("SELECT * FROM journal_events ORDER BY event_id")]
    conn.execute("BEGIN IMMEDIATE")
    repo.upsert_body(
        conn,
        ADDRESS,
        "Synthetic ground lane",
        3,
        BODY,
        "Rocky body",
        "rocky",
        True,
        1200,
        0.12,
        NOW.isoformat(),
        "journal",
    )
    repo.upsert_body_mining_locations(conn, ADDRESS, "Synthetic ground lane", 3, BODY, 19, NOW.isoformat(), "journal")
    repo.save_ground_spot(conn, None, ADDRESS, BODY, 17, 1, 2, "[]", None, "original", NOW.isoformat())
    repo.set_meta(conn, "ui:here_oriented", "1")
    conn.commit()
    conn.close()
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW, background_writes=True)
    fields = (
        "line_no",
        "byte_offset",
        "timestamp",
        "event",
        "system_address",
        "star_system",
        "market_id",
        "body_id",
        "payload",
        "commander_scope",
        "fleet_ship_id",
    )
    native_rows = [EventRow(**{key: row[key] for key in fields}) for row in rows]
    engine.live.feed_rows(native_rows)
    engine._on_fleet_committed(native_rows)
    engine._job_role_context()
    main = MainWindow(engine, settings, background_views=True)
    main.resize(1520, 1000)
    main.timer.stop()
    main.coalesce.stop()
    main.guide.timer.stop()
    main._ground_settle.stop()
    main.show()
    main.open_system(ADDRESS, "Synthetic ground lane", facet="ground", allow_enrichment=False)
    panel = main.consulted.ground_panel
    releases: list[Event] = []
    try:
        sheet = main.consulted
        # Wait for the displayed system and survey. Unrelated hidden views may remain in flight.
        assert wait(
            lambda: (
                isinstance(getattr(main, "_market_selection_stamp", None), str)
                and panel.data is not None
                and not panel._read_pending
                and sheet._loading is None
                and not sheet._guide_stale
                and getattr(sheet, "_guide_admitted_key", None) == (sheet._guide_key(), sheet._document_navigation)
            )
        )
        main.coalesce.stop()
        main.pending.clear()
        panel.timer.stop()
        # The initial guide can change the survey's cache context. Receive a survey of that admitted context.
        panel._load_survey(force=True)
        assert wait(
            lambda: (
                panel._read_status == "ready"
                and panel.body == BODY
                and panel._command_current(panel._command_capture())
            )
        )
        yield SimpleNamespace(main=main, panel=panel, engine=engine, releases=releases)
    finally:
        for release in releases:
            release.set()
        if hasattr(engine, "flush_writes"):
            assert engine.flush_writes(3)
        wait(lambda: not panel._pending_form)
        for sheet in main.sheets:
            sheet.ground_panel.timer.stop()
        main.timer.stop()
        main.coalesce.stop()
        main.guide.timer.stop()
        main._ground_settle.stop()
        main.stop_views()
        engine.unsubscribe(main.listener)
        main.quitting = True
        children = list(main.sheets)
        main.close()
        main.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        assert not isValid(main) and all(not isValid(child) for child in children)
        engine.stop()
        app.setFont(old_font)


def hold_general(lane: Any) -> Event:
    entered, release = Event(), Event()
    lane.releases.append(release)

    def compute() -> None:
        entered.set()
        assert release.wait(10)

    lane.main._request_once("test:unrelated-general", compute, lambda result: None)
    assert wait(entered.is_set)
    return release


def save_entry(lane: Any, note: str) -> None:
    panel = lane.panel
    home = next(row for row in panel.rows if row.get("number") == 17)
    assert panel.new_deposit(home, (1.01, 2.01))
    panel.coordinates.setText("1.0100 / 2.0100")
    panel.ore_checks["iridium"].setChecked(True)
    panel.note.setText(note)
    click_visible(panel.save_button)


def click_visible(widget: Any) -> None:
    for _ in range(6):
        QApplication.processEvents()
    ancestor = widget.parentWidget()
    while ancestor is not None:
        if isinstance(ancestor, QScrollArea):
            point = widget.mapTo(ancestor.widget(), widget.rect().center())
            ancestor.ensureVisible(point.x(), point.y(), 8, 8)
            for _ in range(6):
                QApplication.processEvents()
        ancestor = ancestor.parentWidget()
    assert widget.isVisible() and widget.isEnabled()
    assert widget.visibleRegion().contains(widget.rect().center())
    QTest.mouseClick(widget, Qt.MouseButton.LeftButton)


def deposits(lane: Any) -> list[dict[str, Any]]:
    conn = db.connect_readonly(lane.engine.settings.db_path)
    try:
        assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
        return [dict(row) for row in repo.ground_deposits(conn, ADDRESS, BODY)]
    finally:
        conn.close()


def test_two_committed_entries_rearm_while_the_general_view_is_still_running(lane: Any) -> None:
    release = hold_general(lane)
    save_entry(lane, "first actual entry")
    assert wait(
        lambda: len(deposits(lane)) == 1 and not lane.panel._pending_form and lane.panel._cache_commands_current
    )
    assert [row["note"] for row in deposits(lane)] == ["first actual entry"]
    assert not release.is_set() and lane.panel.new_deposit_button.isEnabled()
    save_entry(lane, "second actual entry")
    assert wait(
        lambda: len(deposits(lane)) == 2 and not lane.panel._pending_form and lane.panel._cache_commands_current
    )
    assert [row["note"] for row in deposits(lane)] == ["first actual entry", "second actual entry"]
    assert not release.is_set()
    assert wait(
        lambda: not lane.panel._read_pending and not any(":ground:read:" in name for name in lane.main._appliers)
    )
    assert lane.panel._command_current(lane.panel._command_capture())
    assert not release.is_set()


def test_a_real_write_failure_retains_the_draft_and_allows_retry_while_general_is_held(
    lane: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = hold_general(lane)
    actual = repo.save_ground_deposit
    attempts: list[str] = []

    def write(*args: Any, **kwargs: Any) -> Any:
        attempts.append("write")
        if len(attempts) == 1:
            raise OSError("synthetic private writer failure")
        return actual(*args, **kwargs)

    monkeypatch.setattr(repo, "save_ground_deposit", write)
    save_entry(lane, "retry the actual failed entry")
    assert wait(lambda: attempts and not lane.panel._pending_form)
    assert deposits(lane) == []
    assert lane.panel.note.text() == "retry the actual failed entry"
    assert lane.panel.ore_checks["iridium"].isChecked()
    assert "private" not in lane.panel.message.text()
    assert lane.panel.save_button.isEnabled() and not release.is_set()
    click_visible(lane.panel.save_button)
    assert wait(lambda: len(attempts) == 2 and not lane.panel._pending_form and lane.panel._cache_commands_current)
    assert [row["note"] for row in deposits(lane)] == ["retry the actual failed entry"]
    assert not release.is_set()
