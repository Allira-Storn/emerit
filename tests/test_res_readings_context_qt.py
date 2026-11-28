# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Engine notes retain their captured RES presentation across a failed context change."""

from copy import deepcopy
from pathlib import Path

import pytest

from emerit import i18n, terms
from emerit.app import views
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
def test_native_notes_keep_received_context_after_global_change_and_worker_failure(request, monkeypatch, ui, client):
    _app, engine, main, seconds = request.getfixturevalue("visible")
    conn = db.connect(engine.settings.db_path)
    try:
        ring_world(conn, monkeypatch, NOW)
    finally:
        conn.close()
    engine.set_res_note(TWIN, "Twin", "Twin 2 A Ring", "res_high", material="platinum")
    engine.set_res_note(TWIN, "Twin", "Twin 3 B Ring", "none")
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
    model = applied[-1]["model"] if "model" in applied[-1] else applied[-1]
    notes = model["res_notes"]
    readings = model["readings"]
    assert notes == readings["res_text"] == panel.res_note_info.text()
    assert notes.startswith("your notes: " if ui == "en" else "tes notes : ")
    assert terms.term("commodity", "platinum", client) in notes
    assert "2 A Ring" in notes and "3 B Ring" in notes
    assert notes.count("29 Sep" if ui == "en" else "29/09") == 2
    assert ("no RES" if ui == "en" else "aucun RES") in notes
    assert readings["res_label"] == ("Extraction site: " if ui == "en" else "Site d'extraction : ") + notes
    before = (panel.readings_summary.text(), panel.res_note_info.text(), panel.res_absent_info.text())
    held = Held(main, lambda name: name.endswith(":guide"))
    monkeypatch.setattr(main, "_request_view", held)
    i18n.install("fr" if ui == "en" else "en")
    terms.install("en" if client == "fr" else "fr")
    # Applying the received primitive label must not translate it with the new globals.
    panel._apply_readings(readings, TWIN)
    assert panel.res_absent_info.text() == readings["res_label"]
    seconds[0] += 61
    panel.refresh_guide()
    assert held.names() == ["consulted:guide"]

    def fail(*args, **kwargs):
        raise RuntimeError("Synthetic context B failure")

    monkeypatch.setattr(engine, "guide", fail)
    held.run("consulted:guide")
    assert (panel.readings_summary.text(), panel.res_note_info.text(), panel.res_absent_info.text()) == before
    assert panel._guide_stale and not panel._cache_commands_current
    # Only an absent captured field belongs to the legacy global-label branch.
    malformed = {**readings, "res_label": None}
    with pytest.raises(AssertionError):
        panel._apply_readings(malformed, TWIN)
    legacy = {key: value for key, value in readings.items() if key != "res_label"}
    panel._apply_readings(legacy, TWIN)
    assert panel.res_absent_info.text() == i18n.lang(i18n.current()).tr("Site d'extraction : {0}").format(
        readings["res_text"]
    )
