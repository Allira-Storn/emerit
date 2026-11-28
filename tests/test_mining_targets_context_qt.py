# SPDX-License-Identifier: GPL-3.0-or-later
"""The actual mining facet retains its admitted options after a context change fails."""

from __future__ import annotations

from copy import deepcopy
from datetime import timedelta
from pathlib import Path

import pytest

from emerit import i18n, sheet, terms
from emerit.app import views
from emerit.collector import run_backfill
from emerit.storage import db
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
def test_native_option_document_and_summary_keep_context_a_when_b_is_refused(request, monkeypatch, ui, client):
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
            "Count": 0,
            "Inventory": [],
        },
    ]
    write_journal(engine.settings.journal_dir, f"Journal.{NOW:%Y-%m-%dT%H%M%S}.mining-options.log", events)
    assert run_backfill(engine.settings) == 0
    engine.live.feed_events(events)
    engine._job_role_context()
    assert engine.role_snapshot() is not None
    i18n.install(ui)
    terms.install(client)
    panel = main.consulted
    applied = []
    original = panel._apply_guide

    def receive(payload):
        applied.append(deepcopy(payload))
        original(payload)

    monkeypatch.setattr(panel, "_apply_guide", receive)
    main.open_system(TWIN, "Twin", facet="mining", allow_enrichment=False)
    seconds[0] += 61
    panel.refresh_guide()
    assert panel.guide_address == TWIN and applied
    model = applied[-1]
    section = sheet.section_by_key(model["documents"]["synthesis"], "targets_here")
    title = "What to mine here" if ui == "en" else "Quoi miner ici"
    assert section.title == title
    table = next(payload for kind, payload in section.blocks if kind == "table")
    assert table.columns == (
        ("Commodity", "Ring", "Station", "Merits/t", "Merits/h", "Evidence")
        if ui == "en"
        else ("Marchandise", "Anneau", "Station", "Mérites/t", "Mérites/h", "Preuve")
    )
    assert 1 <= len(table.rows) <= 4 and table.numeric == frozenset({3, 4}) and table.highlight == frozenset({0})
    assert any(
        terms.term("commodity", key, client) in sheet.plain(row[0])
        for key in ("platinum", "osmium", "tritium")
        for row in table.rows
    )
    assert all(f"\x1f{client}\x1e" in row[0] for row in table.rows)
    html = model["facets_html"]["mining"]
    assert 'href="#targets_here"' in html and f">{title}</a>" in html
    assert title in panel.facet_text("mining")
    text = sheet.render_text(sheet.Document("", "", [], [section], kind="synthesis"))
    for row in table.rows:
        assert sheet.plain(row[0]) in text and row[1] in text and row[2] in text
    before = (
        panel.facet_text("mining"),
        panel.facet_texts["mining"].toHtml(),
        deepcopy(section),
        deepcopy(model["candidate"]),
    )
    held = Held(main, lambda name: name.endswith(":guide"))
    monkeypatch.setattr(main, "_request_view", held)
    i18n.install("fr" if ui == "en" else "en")
    terms.install("en" if client == "fr" else "fr")
    seconds[0] += 61
    panel.refresh_guide()
    assert held.names() == ["consulted:guide"]

    def fail(*args, **kwargs):
        raise RuntimeError("Synthetic context B refusal")

    monkeypatch.setattr(engine, "guide", fail)
    held.run("consulted:guide")
    assert panel.facet_text("mining") == before[0] and panel.facet_texts["mining"].toHtml() == before[1]
    assert section == before[2] and panel._guide_candidate == before[3]
    assert panel._guide_stale and not panel._cache_commands_current
