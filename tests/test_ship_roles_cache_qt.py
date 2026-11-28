# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Effective role changes alone own their advice cache and visible warm returns."""

import time
from dataclasses import replace

from PySide6.QtTest import QTest

from emerit import fleet, ship_roles
from emerit.storage import db
from tests.test_acquisition_mining_source import TARGET, TARGET_NAME
from tests.test_acquisition_mining_source import frozen_clocks as frozen_clocks
from tests.test_acquisition_mining_source import native_window as native_window
from tests.test_fleet import NOW as FLEET_NOW
from tests.test_fleet import add, base, outfit


def pinned_book(engine):
    conn = db.connect(engine.settings.db_path)
    try:
        add(conn, base(), start=int((engine.clock() - FLEET_NOW).total_seconds()) - 20)
        selected = fleet.load(conn, engine.rules, engine.clock())["selected"]
    finally:
        conn.close()
    key = selected["selection_key"]
    reference = ship_roles.LoadoutReference(**selected["loadout_ref"])
    document = ship_roles.convert_legacy()
    document = replace(
        document, roles=tuple(ship_roles.RoleConfig(role.role, "pinned", key, reference) for role in document.roles)
    )
    engine.set_profile(ship_roles_document=document, ship_roles_expected=None)["handle"].result(5)
    engine._job_role_context()
    return document


def test_identical_pinned_book_keeps_the_real_guide_and_warm_tab_return(native_window, monkeypatch):
    app, engine, main = native_window
    pinned_book(engine)
    main.refresh_candidates_table(force=True)
    main.flush_pending()
    app.processEvents()
    main.coalesce.stop()
    main.pending.clear()
    key_before = main.consulted._cache_projection_key()
    entry = main.sheet_cache.get(key_before, "guide", allow_dirty=True)
    assert entry is not None, {
        "failed": main.consulted._cache_failed_presentation,
        "pending": main.consulted._cache_guide_pending,
        "admitted": main.consulted._guide_admitted_key,
        "context": engine.role_context_stamp(),
    }
    assert not entry.dirty and engine.ranking_epoch_matches(entry.value.get("ranking_epoch"))
    calls = []
    events = []
    original = engine.guide
    render = main.consulted._render_received_guide

    def guide(*args, **kwargs):
        calls.append(True)
        events.append("computed")
        return original(*args, **kwargs)

    def receive(*args, **kwargs):
        events.append("cache" if kwargs.get("cached") else "fresh")
        return render(*args, **kwargs)

    monkeypatch.setattr(engine, "guide", guide)
    monkeypatch.setattr(main.consulted, "_render_received_guide", receive)
    conn = db.connect(engine.settings.db_path)
    try:
        add(
            conn,
            [("Loadout", outfit(capacity=240))],
            start=int((engine.clock() - FLEET_NOW).total_seconds()) - 10,
            line_start=3,
        )
    finally:
        conn.close()
    # Isolate the role owner: D299's independent physical-ship receipt is covered elsewhere.
    engine._role_inputs_changed("synthetic role receipt")
    engine._job_role_context()
    assert not engine.ranking_epoch_matches(entry.value.get("ranking_epoch"))
    assert not {"guide", "role_guide"} & main.pending
    assert main.consulted._cache_projection_key() == key_before
    main.tabs.setCurrentWidget(main.candidates_page)
    main.open_system(TARGET, TARGET_NAME, facet="todo", allow_enrichment=False)
    app.processEvents()
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline and "fresh" not in events:
        app.processEvents()
        QTest.qWait(20)
    assert calls == [True]
    assert events.index("cache") < events.index("computed") < events.index("fresh")
    updated = main.sheet_cache.get(key_before, "guide", allow_dirty=True)
    assert updated is not None and engine.ranking_epoch_matches(updated.value.get("ranking_epoch"))


def test_unchanged_epoch_restores_cached_guide_without_an_immediate_computation(native_window, monkeypatch):
    app, engine, main = native_window
    pinned_book(engine)
    main.refresh_candidates_table(force=True)
    main.flush_pending()
    app.processEvents()
    main.coalesce.stop()
    main.pending.clear()
    key = main.consulted._cache_projection_key()
    entry = main.sheet_cache.get(key, "guide", allow_dirty=True)
    assert entry is not None and engine.ranking_epoch_matches(entry.value.get("ranking_epoch"))
    calls = []
    renders = []
    original_guide = engine.guide
    original_render = main.consulted._render_received_guide

    def guide(*args, **kwargs):
        calls.append(True)
        return original_guide(*args, **kwargs)

    def render(*args, **kwargs):
        renders.append(kwargs.get("cached"))
        return original_render(*args, **kwargs)

    monkeypatch.setattr(engine, "guide", guide)
    monkeypatch.setattr(main.consulted, "_render_received_guide", render)
    main.tabs.setCurrentWidget(main.candidates_page)
    main.open_system(TARGET, TARGET_NAME, facet="todo", allow_enrichment=False)
    app.processEvents()
    assert True in renders and not calls


def test_one_changed_role_receipt_recomputes_the_visible_guide_once(native_window, monkeypatch):
    app, engine, main = native_window
    document = pinned_book(engine)
    main.refresh_candidates_table(force=True)
    main.flush_pending()
    app.processEvents()
    main.coalesce.stop()
    main.pending.clear()
    calls = []
    original = engine.guide

    def guide(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(engine, "guide", guide)
    changed = replace(
        document,
        roles=tuple(
            replace(role, overrides=(("reserves", ship_roles.EvidenceValue(0, "user", "t")),))
            if role.role == "laser_mining"
            else role
            for role in document.roles
        ),
    )
    engine.set_profile(ship_roles_document=changed, ship_roles_expected=ship_roles.dump_roles(document))[
        "handle"
    ].result(5)
    engine._job_role_context()
    assert "role_guide" in main.pending
    main.flush_pending()
    app.processEvents()
    assert calls == [True]
