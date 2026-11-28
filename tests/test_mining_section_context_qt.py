# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""The real mining document retains A through refused B and actual cache rendering."""

from copy import deepcopy
from pathlib import Path

import pytest

from emerit import i18n, sheet, terms
from emerit.app import present, views
from tests.test_powerplay_sheet_refresh import visible as visible
from tests.test_routine_task_language import (
    TWIN,
    _expected_native_ring_mining,
    _selling_payload_metadata,
    freeze_owners,
)
from tests.test_selling_context_qt import prepare_ship
from tests.test_sheet_loading import Held
from tests.test_tracking import NOW


@pytest.fixture(autouse=True)
def captured_clocks_and_imports(monkeypatch):
    assert Path(views.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
    previous = i18n.current(), terms.current()
    freeze_owners(monkeypatch, NOW)
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


@pytest.mark.parametrize("ui,client", [("en", "en"), ("en", "fr"), ("fr", "en"), ("fr", "fr")])
def test_real_received_mining_a_survives_refused_b_and_is_rendered_again_from_cache(request, monkeypatch, ui, client):
    app, engine, main, seconds = request.getfixturevalue("visible")
    prepare_ship(engine, monkeypatch)
    i18n.install(ui)
    terms.install(client)
    owner = main.consulted
    models = []
    render = owner._render_received_guide

    def receive(model, *args, **kwargs):
        models.append((deepcopy(model), dict(kwargs)))
        return render(model, *args, **kwargs)

    monkeypatch.setattr(owner, "_render_received_guide", receive)
    main.open_system(TWIN, "Twin", facet="mining", allow_enrichment=False)
    seconds[0] += 61
    owner.refresh_guide()
    app.processEvents()
    assert models and owner.guide_address == TWIN
    expected = _expected_native_ring_mining(
        ui,
        client,
        day="29/09",
        english_day="29 Sep",
        captured_at=("29/09/2026 à 12:00:00 UTC", "29 Sep 2026 at 12:00:00 UTC"),
    )

    def receive_complete_model(model):
        section = sheet.section_by_key(model["documents"]["sheet"], "mining")
        assert section == expected
        assert [(kind, _selling_payload_metadata(value)) for kind, value in section.blocks] == [
            (kind, _selling_payload_metadata(value)) for kind, value in expected.blocks
        ]
        compact = present.here_facets(
            model["documents"],
            only="mining",
            selling_reference=model["facet_reference"],
            mining_candidate=model["candidate"],
            lang=i18n.lang(ui),
        )["mining"]
        assert sheet.section_by_key(compact, "mining") == expected

    receive_complete_model(models[-1][0])
    browser = owner.facet_texts["mining"]
    html_a, candidate_a = browser.toHtml(), deepcopy(owner._guide_candidate)
    plain_a = browser.toPlainText()
    for header in expected.blocks[0][1].columns:
        assert header in plain_a
    assert expected.title in plain_a
    cursor = browser.document().find(terms.term("ring_class", "metallic", client))
    assert not cursor.isNull()
    assert cursor.charFormat().toolTip() == terms.tip("ring_class", "metallic", client, translate=i18n.lang(ui).tr)
    held = Held(main, lambda name: name.endswith(":guide"))
    monkeypatch.setattr(main, "_request_view", held)
    i18n.install("fr" if ui == "en" else "en")
    terms.install("fr" if client == "en" else "en")
    seconds[0] += 61
    owner.refresh_guide()
    assert held.names() == ["consulted:guide"]

    def refuse(*args, **kwargs):
        raise RuntimeError("Synthetic mining context B refusal")

    monkeypatch.setattr(engine, "guide", refuse)
    held.run("consulted:guide")
    app.processEvents()
    assert browser.toHtml() == html_a and owner._guide_candidate == candidate_a
    assert owner._guide_stale and not owner._cache_commands_current
    i18n.install(ui)
    terms.install(client)
    before_restore = len(models)
    assert owner._try_cached_guide()
    app.processEvents()
    assert len(models) == before_restore + 1 and models[-1][1].get("cached") is True
    receive_complete_model(models[-1][0])
    assert browser.toHtml() == html_a and browser.toPlainText() == plain_a
    assert owner._guide_candidate == candidate_a
