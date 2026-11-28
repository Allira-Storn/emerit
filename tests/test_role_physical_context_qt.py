# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Unreadable calculation roles never own the navigation of physical system facts."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, QPoint
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from emerit import collector, i18n, ship_role_reader
from emerit.app import engine as engine_module
from emerit.app import guide_qt, qt, system_sheet
from emerit.app import live as live_module
from emerit.app.engine import AppEngine
from emerit.journal.status import FLAG_HAS_LAT_LONG, FLAG_IN_SRV
from emerit.powerplay import iso_utc
from emerit.storage import db, repo
from tests.test_candidates import _market, _station, _system
from tests.test_observed_activity_qt import Held

NOW = datetime(2026, 9, 14, 22, tzinfo=UTC)
LAUNCH = iso_utc(NOW - timedelta(minutes=10))
_APP = None


def _position(engine, longitude, *, body="Fixture 1", at=None, receive=True):
    """Let the native watcher admit a synthetic status before a RAM-only paint."""
    serial = getattr(engine, "_fixture_status_serial", 0) + 1
    engine._fixture_status_serial = serial
    value = {
        "event": "Status",
        "timestamp": at or iso_utc(NOW),
        "Flags": FLAG_HAS_LAT_LONG | FLAG_IN_SRV,
        "BodyName": body,
        "Latitude": 0.0,
        "Longitude": longitude,
        "Altitude": 1.0,
        "Heading": 0.0,
        "PlanetRadius": 6_000_000.0,
        "SyntheticPadding": "x" * serial,
    }
    (engine.settings.journal_dir / "Status.json").write_text(json.dumps(value), encoding="utf-8")
    if not receive:
        return None
    received = engine.surface_status()
    assert received is not None and received.body == body and received.longitude == longitude
    return received


class Frozen(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


@pytest.fixture
def physical_window(settings, monkeypatch, request):
    global _APP
    raw = "{invalid" if request.node.name.startswith("test_invalid") else '{"version":999,"roles":[]}'
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("QT_QPA_FONTDIR", "C:/Windows/Fonts")
    for module in (collector, engine_module, live_module, qt):
        if hasattr(module, "datetime"):
            monkeypatch.setattr(module, "datetime", Frozen)
    monkeypatch.setattr(repo, "now_iso", lambda: iso_utc(NOW))
    assert (
        Path(system_sheet.__file__).resolve() == Path(__file__).resolve().parents[1] / "src/emerit/app/system_sheet.py"
    )
    _APP = QApplication.instance() or QApplication([])
    _APP.setFont(QFont("Segoe UI", 9))
    assert _APP.platformName() == "offscreen"
    i18n.install("fr")
    settings = replace(settings, offline_mode=True, jobs_enabled=False, update_check=False)
    collector.prepare_database(settings)
    conn = db.connect(settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, ship_role_reader.META_KEY, raw)
        for address, name in ((42, "Fixture"), (43, "Remote"), (44, "Other")):
            _system(conn, address, name, "Arissa Lavigny-Duval", "Fortified", x=float(address))
            _station(conn, address * 10, address, name + " Port", "M")
            _market(conn, address * 10, "iridium", 20000 + address, 1000, 1)
            repo.upsert_body(
                conn, address, name, 1, name + " 1", "Rocky body", "Planet", True, 100, 0.2, LAUNCH, "journal"
            )
            repo.upsert_body_mining_locations(conn, address, name, 1, name + " 1", 3, LAUNCH, "journal")
        repo.insert_ground_sample(
            conn,
            iso_utc(NOW - timedelta(minutes=8)),
            "harvest",
            42,
            "Fixture 1",
            0.0,
            0.0,
            1.0,
            0.0,
            6_000_000.0,
            "mev_rhino",
            "iridium",
            16,
        )
        conn.commit()
    finally:
        conn.close()
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    engine.live.feed_events(
        [
            {"timestamp": LAUNCH, "event": "Location", "SystemAddress": 42, "StarSystem": "Fixture", "Docked": False},
            {"timestamp": LAUNCH, "event": "LaunchSRV", "SRVType": "mev_rhino", "ID": 1},
        ]
    )
    _position(engine, 0.04)
    engine._job_role_context()
    main = qt.MainWindow(engine, settings)
    main.timer.stop()
    main.resize(944, 740)
    main.show()
    _APP.processEvents()
    try:
        yield _APP, engine, main, raw
    finally:
        main.quitting = True
        main.stop_views()
        main.timer.stop()
        main.coalesce.stop()
        main.close()
        engine.stop()
        main.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        _APP.processEvents()
        assert not shiboken6.isValid(main)
        i18n.install("fr")


def _facts(app, panel, address):
    panel.show_facet("markets")
    app.processEvents()
    assert panel.markets_panel.address == address
    assert panel.markets_panel.data is not None
    assert panel.markets_panel.data["address"] == address
    assert panel._panel_cache_projection_key().address == address
    panel.show_facet("ground")
    app.processEvents()
    assert panel.ground_panel.address == address and panel.ground_panel.data is not None
    assert panel.ground_panel.body in {"Fixture 1", "Remote 1", "Other 1"}
    panel.show_facet("powerplay")
    app.processEvents()
    assert panel._powerplay_shown == address
    assert panel._powerplay_details[address] is not None
    assert panel.guide_address is None and panel._cache_active_key is None
    assert not panel._cache_commands_current and not panel.here_share.isEnabled()
    assert not panel.acquisition_advice_copy.isEnabled()
    assert "role_document_unavailable" not in panel.facet_text("todo")


def test_invalid_cold_remote_facts_and_late_powerplay_keep_their_navigation(physical_window, monkeypatch):
    app, engine, main, raw = physical_window
    main.open_system(43, "Remote", facet="todo", allow_enrichment=False)
    panel = main.consulted
    _facts(app, panel, 43)
    assert panel.verdict_rigs_row.isHidden(), "The current system's rigs do not belong to a remote consultation"
    held = Held(main, lambda name: name == panel._view("here_powerplay"))
    monkeypatch.setattr(main, "_request_view", held)
    panel.powerplay_stale()
    stale, receive = held.take(panel._view("here_powerplay"))
    main.open_system(44, "Other", facet="ground", allow_enrichment=False)
    navigation = panel._document_navigation
    receive(stale)
    assert panel._document_navigation == navigation
    assert panel.ground_panel.address == 44 and panel._powerplay_shown != 43
    monkeypatch.setattr(main, "_request_view", held.real)
    _facts(app, panel, 44)
    pp_key = panel._powerplay_cache_key()
    pp_cached = main.sheet_cache.get(pp_key, "powerplay", allow_dirty=True)
    assert pp_cached is not None, [(key.address, main.sheet_cache.sections(key)) for key in main.sheet_cache.keys()]
    main.open_system(43, "Remote", facet="markets", allow_enrichment=False)
    _facts(app, panel, 43)
    rereads = []
    revision = main.sheet_cache.source_revision(44, "powerplay")
    with monkeypatch.context() as guarded:
        for method in ("markets_here", "markets_around", "ground_view", "strategy_detail"):
            original = getattr(engine, method)

            def read(*args, _method=method, _original=original, **kwargs):
                if _method != "markets_around" or not kwargs.get("cached"):
                    rereads.append(_method)
                return _original(*args, **kwargs)

            guarded.setattr(engine, method, read)
        main.open_system(44, "Other", facet="markets", allow_enrichment=False)
        _facts(app, panel, 44)
        if rereads:
            assert rereads == ["strategy_detail"] and revision != main.sheet_cache.source_revision(44, "powerplay")
        rereads.clear()
        _facts(app, panel, 44)
        assert not rereads, "Changing facets with unchanged physical sources must use their received values"
    conn = db.connect_readonly(engine.settings.db_path)
    try:
        assert repo.get_meta(conn, ship_role_reader.META_KEY) == raw
        assert main.sheet_cache.get(panel._cache_projection_key(), "guide") is None
    finally:
        conn.close()
    engine._write(
        "Synthetic readable profile", lambda connection: repo.delete_meta(connection, ship_role_reader.META_KEY)
    ).result(5)
    engine._role_inputs_changed("synthetic readable")
    engine._job_role_context()
    app.processEvents()
    main.open_system(42, "Fixture", facet="todo", allow_enrichment=False)
    assert panel.guide_address == 42 and panel._cache_commands_current
    engine.target_system("Fixture", "perso", address=42)
    panel._fill_here_share_menu()
    choices = [action for action in panel.here_share_menu.actions() if action.isEnabled()]
    assert choices, "The held action must originate from native, shareable strategy facts"
    action = choices[0]
    action.setParent(main)
    main.addAction(action)  # Keep the native action alive to probe an already queued trigger after menu closure.
    shares = []
    monkeypatch.setattr(main.strategy_page, "share_card", lambda *values: shares.append(values))
    action.trigger()
    assert len(shares) == 1
    shares.clear()
    panel.here_share_menu.popup(panel.here_share.mapToGlobal(QPoint(0, panel.here_share.height())))
    app.processEvents()
    assert panel.here_share_menu.isVisible()
    engine._write(
        "Synthetic unreadable profile", lambda connection: repo.set_meta(connection, ship_role_reader.META_KEY, raw)
    ).result(5)
    engine._role_inputs_changed("synthetic unreadable")
    engine._job_role_context()
    app.processEvents()
    panel.refresh_guide()
    assert panel._physical_guide_failed and not panel.here_share_menu.isVisible()
    action.trigger()
    assert not shares
    with monkeypatch.context() as guarded:
        guarded.setattr(engine, "target_system", lambda *_args, **_kwargs: pytest.fail("A refused guide cannot target"))
        guarded.setattr(engine, "system_cards", lambda *_args: pytest.fail("A refused guide cannot prepare sharing"))
        panel.target_here("perso")
        panel.on_here_target_clicked()
        panel._fill_here_share_menu()
    assert not any(action.isEnabled() for action in panel.here_share_menu.actions())


def test_future_roles_here_keep_received_rigs_and_recovery_without_a_tick_read(physical_window, monkeypatch):
    app, engine, main, raw = physical_window
    main.tabs.setCurrentWidget(main.here)
    panel = main.here
    panel.refresh_guide()
    app.processEvents()
    _facts(app, panel, 42)
    assert not panel.verdict_rigs_row.isHidden() and "4,2" in panel.verdict_rigs.text()
    assert id(panel) in main.guide._watchers and main.guide.timer.isActive()
    assert not main.guide.route.guiding
    assert panel._rigs_ground_action is not None and panel._rigs_ground_action.system_address == 42
    original = panel.verdict_rigs.text()
    with monkeypatch.context() as guarded:
        guarded.setattr(panel, "_rig_reading", lambda *_args: pytest.fail("The failed-guide timer must not read SQL"))
        guarded.setattr(engine, "_read", lambda: pytest.fail("A failed-guide timer never opens a database"))
        guarded.setattr(engine, "rigs_recovered", lambda: pytest.fail("A failed-guide timer never rereads recovery"))
        guarded.setattr(engine, "surface_status", lambda: pytest.fail("A failed-guide timer never opens game files"))
        panel._refresh_rigs()
    assert panel.verdict_rigs.text() == original
    _position(engine, 0.01, receive=False)
    main.guide.tick()  # The existing watcher owner admits the new native reading without a route or editor.
    assert engine._status_watcher.latest.longitude == 0.01
    with monkeypatch.context() as guarded:
        guarded.setattr(engine, "surface_status", lambda: pytest.fail("The moving tick uses the native RAM receipt"))
        guarded.setattr(engine, "_read", lambda: pytest.fail("The moving tick never reads SQL"))
        panel._refresh_rigs()
    assert "1,0" in panel.verdict_rigs.text() and panel.verdict_rigs.text() != original
    _position(engine, 0.06)
    panel._refresh_rigs()
    assert "6,3" in panel.verdict_rigs.text() and "hors de portée" in panel.verdict_rigs.text()
    with monkeypatch.context() as unavailable:
        unavailable.setattr(engine, "_status_watcher", None)
        unavailable.setattr(engine, "_trail", ())
        unavailable.setattr(main.guide, "view", replace(main.guide.view, status=None))
        unavailable.setattr(engine, "surface_status", lambda: pytest.fail("Unknown RAM must not poll a file"))
        panel._refresh_rigs()
    assert panel.verdict_rigs.text() == i18n.tr("Position non datée")
    assert panel._rigs_ground_action is None
    _position(engine, 0.06, body="Fixture 2")
    panel._refresh_rigs()
    assert panel.verdict_rigs.text() == i18n.tr("Position non datée") and panel._rigs_ground_action is None
    _position(engine, 0.06)
    with monkeypatch.context() as stale:
        stale.setattr(engine, "clock", lambda: NOW + timedelta(minutes=3))
        panel._refresh_rigs()
    assert "Position lue" in panel.verdict_rigs.text() and "⚠" not in panel.verdict_rigs.text()
    _position(engine, 0.04)
    main.tabs.setCurrentWidget(main.rules_page)
    assert id(panel) not in main.guide._watchers and not main.guide.timer.isActive()
    main.tabs.setCurrentWidget(panel)
    assert id(panel) in main.guide._watchers and main.guide.timer.isActive()
    assert engine.mark_rigs_recovered()
    app.processEvents()
    panel._refresh_rigs()
    assert panel.verdict_rigs.text() == i18n.tr(guide_qt.RIGS_RECOVERED_STATUS) and panel.rigs_recovered.isEnabled()
    assert id(panel) not in main.guide._watchers and not main.guide.timer.isActive()
    assert engine.undo_rigs_recovered()
    app.processEvents()
    panel.refresh_guide()
    assert not panel.verdict_rigs_row.isHidden()
    assert id(panel) in main.guide._watchers and main.guide.timer.isActive()
    held = Held(main, lambda name: name == panel._view("physical_rigs"))
    monkeypatch.setattr(main, "_request_view", held)
    panel.ground_changed(42)
    stale, receive = held.take(panel._view("physical_rigs"))
    engine.live.feed_events(
        [
            {
                "timestamp": iso_utc(NOW),
                "event": "FSDJump",
                "SystemAddress": 43,
                "StarSystem": "Remote",
                "StarPos": [43, 0, 0],
            }
        ]
    )
    panel.refresh_guide()
    receive(stale)
    assert panel.verdict_rigs_row.isHidden() and panel.here_name.text() == "Remote"
    assert id(panel) not in main.guide._watchers and not main.guide.timer.isActive()
    _facts(app, panel, 43)
    conn = db.connect_readonly(engine.settings.db_path)
    try:
        assert repo.get_meta(conn, ship_role_reader.META_KEY) == raw
        assert conn.execute("SELECT count(*) FROM ground_samples").fetchone()[0] == 1
    finally:
        conn.close()
