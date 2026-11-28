# SPDX-License-Identifier: GPL-3.0-or-later
"""The received Score keeps context A after a refused change and cached rendering."""

from copy import deepcopy
from pathlib import Path

import pytest

from emerit import i18n, sheet, terms
from emerit.app import present, views
from tests.test_powerplay_sheet_refresh import visible as visible
from tests.test_routine_task_language import TWIN, _expected_native_ring_score, _selling_payload_metadata, freeze_owners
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
def test_real_received_score_a_survives_refused_b_and_cached_rendering(request, monkeypatch, ui, client):
    app, engine, main, seconds = request.getfixturevalue("visible")
    prepare_ship(engine, monkeypatch)
    i18n.install(ui)
    terms.install(client)
    owner = main.consulted
    models = []
    source_guides = []
    guide = engine.guide
    render = owner._render_received_guide

    def receive_source(*args, **kwargs):
        value = guide(*args, **kwargs)
        source_guides.append(deepcopy(value))
        return value

    def receive(model, *args, **kwargs):
        models.append((deepcopy(model), dict(kwargs)))
        return render(model, *args, **kwargs)

    monkeypatch.setattr(owner, "_render_received_guide", receive)
    monkeypatch.setattr(engine, "guide", receive_source)
    main.open_system(TWIN, "Twin", facet="mining", allow_enrichment=False)
    seconds[0] += 61
    owner.refresh_guide()
    app.processEvents()
    assert models and owner.guide_address == TWIN
    expected = _expected_native_ring_score(ui, client, qt_profile=True)
    expected_model = sheet.Section(
        expected.title,
        [
            (kind, payload)
            for kind, payload in expected.blocks
            if not (isinstance(payload, sheet.Gap) and payload.key == "score")
        ],
        key="score",
    )

    def receive_complete_model(model):
        # Receive the complete canonical document before the existing unknown-gap relay.
        assert source_guides
        raw_score = sheet.section_by_key(source_guides[-1]["document"], "score")
        assert raw_score == expected
        assert [(kind, _selling_payload_metadata(value)) for kind, value in raw_score.blocks] == [
            (kind, _selling_payload_metadata(value)) for kind, value in expected.blocks
        ]
        assert sum(isinstance(payload, sheet.Gap) and payload.key == "score" for _, payload in raw_score.blocks) == 1
        relayed = present.here_documents(source_guides[-1]["document"], None, source_guides[-1]["candidate"])
        assert sum(value["kind"] == "score" for value in relayed["gaps"]) == 1
        section = sheet.section_by_key(model["documents"]["sheet"], "score")
        assert section == expected_model
        assert [(kind, _selling_payload_metadata(value)) for kind, value in section.blocks] == [
            (kind, _selling_payload_metadata(value)) for kind, value in expected_model.blocks
        ]
        compact = present.here_facets(
            model["documents"],
            only="mining",
            selling_reference=model["facet_reference"],
            mining_candidate=model["candidate"],
            lang=i18n.lang(ui),
        )["mining"]
        score_section = sheet.section_by_key(compact, "score")
        # The facet owner deliberately removes the activity table and its typed note.
        visible_expected = sheet.Section(
            expected.title,
            [
                (kind, payload)
                for kind, payload in expected_model.blocks
                if not (kind == "table" and getattr(payload, "key", "") == "activities")
                and not (kind == "note" and isinstance(payload, sheet.BlockText) and payload.key == "first_row")
            ],
            key="score",
        )
        assert score_section == visible_expected
        assert [(kind, _selling_payload_metadata(value)) for kind, value in score_section.blocks] == [
            (kind, _selling_payload_metadata(value)) for kind, value in visible_expected.blocks
        ]

    receive_complete_model(models[-1][0])
    browser = owner.facet_texts["mining"]
    html_a, plain_a, candidate_a = browser.toHtml(), browser.toPlainText(), deepcopy(owner._guide_candidate)
    assert expected.title in plain_a
    for kind, payload in expected.blocks:
        if kind == "table" and not payload.key:
            assert all(column in plain_a for column in payload.columns)
    held = Held(main, lambda name: name.endswith(":guide"))
    monkeypatch.setattr(main, "_request_view", held)
    i18n.install("fr" if ui == "en" else "en")
    terms.install("fr" if client == "en" else "en")
    seconds[0] += 61
    owner.refresh_guide()
    assert held.names() == ["consulted:guide"]

    def refuse(*args, **kwargs):
        raise RuntimeError("Synthetic Score context B refusal")

    monkeypatch.setattr(engine, "guide", refuse)
    held.run("consulted:guide")
    app.processEvents()
    assert browser.toHtml() == html_a and owner._guide_candidate == candidate_a
    assert owner._guide_stale and not owner._cache_commands_current
    i18n.install(ui)
    terms.install(client)
    count = len(models)
    assert owner._try_cached_guide()
    app.processEvents()
    assert len(models) == count + 1 and models[-1][1].get("cached") is True
    receive_complete_model(models[-1][0])
    assert browser.toHtml() == html_a and browser.toPlainText() == plain_a
    assert owner._guide_candidate == candidate_a
