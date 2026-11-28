# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Committed penalties retain their received text after a failed language change."""

from copy import deepcopy
from pathlib import Path

import pytest

from emerit import i18n, terms
from emerit.app import present, views
from emerit.storage import db
from tests.test_powerplay_sheet_refresh import visible as visible
from tests.test_routine_task_language import TWIN, freeze_owners, ring_world
from tests.test_sheet_loading import Held
from tests.test_tracking import NOW


@pytest.fixture(autouse=True)
def isolated_context(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    assert Path(views.__file__).resolve().is_relative_to(root / "src")
    previous = i18n.current(), terms.current()
    freeze_owners(monkeypatch, NOW)
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


@pytest.mark.parametrize("ui,client", [("en", "fr"), ("fr", "en")])
def test_committed_penalties_keep_context_a_after_context_b_fails(request, monkeypatch, ui, client):
    _app, engine, main, seconds = request.getfixturevalue("visible")
    conn = db.connect(engine.settings.db_path)
    try:
        ring_world(conn, monkeypatch, NOW)
    finally:
        conn.close()
    engine.set_system_penalties(TWIN, "Twin", "standard", "high")
    assert engine.flush_writes()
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
    candidate = model["candidate"]
    assert candidate["ssp"] == "standard" and candidate["bfp"] == "high"
    assert candidate["penalties_observed_at"].startswith("2026-09-29T")
    info, readings = model["penalties_info"], model["readings"]
    assert info == panel.penalties_info.text()
    if ui == "en":
        assert info == "noted on 29 Sep"
    else:
        assert info.startswith("relevées ")
    effect = present.effect_word("undermining", terms_code=client)
    expected = f"{effect} penalties: {info}" if ui == "en" else f"Pénalités de {effect} : {info}"
    assert readings["summary"].split(" · ", 1)[0] == expected
    before = panel.readings_summary.text(), panel.penalties_info.text()
    held = Held(main, lambda name: name.endswith(":guide"))
    monkeypatch.setattr(main, "_request_view", held)
    i18n.install("fr" if ui == "en" else "en")
    terms.install("en" if client == "fr" else "fr")
    panel._apply_readings(readings, TWIN)
    assert (panel.readings_summary.text(), panel.penalties_info.text()) == before
    seconds[0] += 61
    panel.refresh_guide()
    assert held.names() == ["consulted:guide"]

    def fail(*args, **kwargs):
        raise RuntimeError("Synthetic context B failure")

    monkeypatch.setattr(engine, "guide", fail)
    held.run("consulted:guide")
    assert (panel.readings_summary.text(), panel.penalties_info.text()) == before
    assert panel._guide_stale and not panel._cache_commands_current
