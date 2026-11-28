# SPDX-License-Identifier: GPL-3.0-or-later
"""The real sheet stitch keeps admitted cargo text after a failed context change."""

from __future__ import annotations

from copy import deepcopy
from datetime import timedelta
from pathlib import Path

import pytest

from emerit import i18n, sheet, terms
from emerit.app import views
from emerit.collector import run_backfill
from emerit.storage import db, repo
from tests.conftest import write_journal
from tests.test_powerplay_sheet_refresh import visible as visible
from tests.test_routine_task_language import TWIN, freeze_owners, ring_world
from tests.test_sheet_loading import Held
from tests.test_tracking import NOW


@pytest.fixture(autouse=True)
def isolated_context(monkeypatch):
    assert Path(views.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
    previous = i18n.current(), terms.current()
    freeze_owners(monkeypatch, NOW)
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


@pytest.mark.parametrize("ui,client", [("en", "fr"), ("fr", "en")])
def test_committed_cargo_keeps_context_a_after_context_b_fails(request, monkeypatch, ui, client):
    _app, engine, main, seconds = request.getfixturevalue("visible")
    conn = db.connect(engine.settings.db_path)
    try:
        ring_world(conn, monkeypatch, NOW)
    finally:
        conn.close()
    events = [
        {
            "timestamp": (NOW - timedelta(seconds=3)).isoformat(),
            "event": "Loadout",
            "Ship": "type8",
            "ShipID": 909,
            "CargoCapacity": 2000,
            "Modules": [],
        },
        {
            "timestamp": (NOW - timedelta(seconds=2)).isoformat(),
            "event": "Location",
            "StarSystem": "Twin",
            "SystemAddress": TWIN,
            "Docked": False,
        },
        {
            "timestamp": (NOW - timedelta(seconds=1)).isoformat(),
            "event": "Cargo",
            "Vessel": "Ship",
            "Count": 15,
            "Inventory": [
                {"Name": "waterpurifiers", "Count": 8, "Stolen": 0},
                {"Name": "lavianbrandy", "Count": 2, "Stolen": 0},
                {"Name": "drones", "Count": 5, "Stolen": 0},
            ],
        },
    ]
    write_journal(engine.settings.journal_dir, f"Journal.{NOW:%Y-%m-%dT%H%M%S}.hold-context.log", events)
    assert run_backfill(engine.settings) == 0
    conn = db.connect_readonly(engine.settings.db_path)
    try:
        assert repo.cargo_capacity(conn) == 2000
        assert conn.execute("SELECT count(*) FROM journal_events WHERE event = 'Loadout'").fetchone()[0] >= 1
    finally:
        conn.close()
    engine.live.feed_events(events)
    engine._job_role_context()
    assert engine.role_snapshot() is not None
    state = engine.live.snapshot(NOW)
    assert state["hold"] == {"waterpurifiers": 8, "lavianbrandy": 2} and state["cargo_count"] == 15
    i18n.install(ui)
    terms.install(client)
    panel = main.consulted
    applied = []
    original = panel._apply_guide

    def receive(payload):
        applied.append(deepcopy(payload))
        original(payload)

    monkeypatch.setattr(panel, "_apply_guide", receive)
    main.open_system(TWIN, "Twin", facet="todo", allow_enrichment=False)
    seconds[0] += 61
    panel.refresh_guide()
    assert panel.guide_address == TWIN and applied
    model = applied[-1]
    assert model["candidate"]["evidence"]["cargo_capacity"] == 2000
    cargo = sheet.section_by_key(model["documents"]["synthesis"], "hold")
    assert cargo is not None and any(kind == "table" for kind, _ in cargo.blocks)
    expected = (
        "Type-8: 10 t of identified cargo → ≈ 0 merits; 5 t not itemised; 1,985 t free of 2,000"
        if ui == "en"
        else "Type-8 : 10 t de marchandises identifiées → ≈ 0 mérites ; 5 t non détaillées ; "
        "1\u202f985 t libres sur 2\u202f000"
    )
    assert ("strong", expected) in cargo.blocks
    expected_dom = expected.replace("\u202f", " ")
    assert expected_dom in panel.facet_text("todo")
    before = panel.facet_text("todo"), model["facets_html"]["todo"], deepcopy(cargo)
    held = Held(main, lambda name: name.endswith(":guide"))
    monkeypatch.setattr(main, "_request_view", held)
    i18n.install("fr" if ui == "en" else "en")
    terms.install("en" if client == "fr" else "fr")
    seconds[0] += 61
    panel.refresh_guide()
    assert held.names() == ["consulted:guide"]

    def fail(*args, **kwargs):
        raise RuntimeError("Synthetic context B failure")

    monkeypatch.setattr(engine, "guide", fail)
    held.run("consulted:guide")
    assert panel.facet_text("todo") == before[0]
    assert model["facets_html"]["todo"] == before[1] and cargo == before[2]
    assert panel._guide_stale and not panel._cache_commands_current
    assert engine.live.snapshot(NOW)["cargo_count"] == 15
