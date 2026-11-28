# SPDX-License-Identifier: GPL-3.0-or-later
"""The received mining facts keep context A through a refused change and cache restore."""

from copy import deepcopy
from dataclasses import asdict
from pathlib import Path

import pytest

from emerit import i18n, sheet, terms
from emerit.app import present, views
from tests.test_mining_facts_language import KEYS
from tests.test_powerplay_sheet_refresh import visible as visible
from tests.test_routine_task_language import TWIN, freeze_owners
from tests.test_selling_context_qt import prepare_ship
from tests.test_sheet_loading import Held
from tests.test_tracking import NOW


@pytest.fixture(autouse=True)
def frozen_context(monkeypatch):
    assert Path(views.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
    previous = i18n.current(), terms.current()
    freeze_owners(monkeypatch, NOW)
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def facts(document):
    return [fact for fact in document.facts if fact.key in KEYS]


def metadata(values):
    return [(asdict(fact), type(fact.label), type(fact.value)) for fact in values]


@pytest.mark.parametrize("ui,client", [("en", "en"), ("en", "fr"), ("fr", "en"), ("fr", "fr")])
def test_real_raw_facts_reach_model_facet_and_return_to_a_after_refused_b(request, monkeypatch, ui, client):
    app, engine, main, seconds = request.getfixturevalue("visible")
    prepare_ship(engine, monkeypatch)
    i18n.install(ui)
    terms.install(client)
    owner = main.consulted
    source_guides, models, calls = [], [], []
    guide, render, real_facts = engine.guide, owner._render_received_guide, sheet._facts

    def capture(*args, **kwargs):
        before = deepcopy(args[:3])
        result = real_facts(*args, **kwargs)
        assert args[:3] == before
        calls.append((len(args), dict(kwargs)))
        return result

    def receive_source(*args, **kwargs):
        value = guide(*args, **kwargs)
        source_guides.append(deepcopy(value))
        return value

    def receive(model, *args, **kwargs):
        models.append((deepcopy(model), dict(kwargs)))
        return render(model, *args, **kwargs)

    monkeypatch.setattr(sheet, "_facts", capture)
    monkeypatch.setattr(engine, "guide", receive_source)
    monkeypatch.setattr(owner, "_render_received_guide", receive)
    main.open_system(TWIN, "Twin", facet="mining", allow_enrichment=False)
    seconds[0] += 61
    owner.refresh_guide()
    app.processEvents()
    assert models and source_guides and calls
    assert all(count == 6 for count, _kwargs in calls)
    assert any(
        isinstance(kwargs.get("lang"), i18n.Lang) and kwargs["lang"].code == ui and kwargs.get("terms_code") == client
        for _, kwargs in calls
    )
    raw = facts(source_guides[-1]["document"])
    assert [fact.key for fact in raw if fact.key not in {"rate", "notes"}] == ["effect", "distance", "fortress"]
    labels = {
        "effect": "Powerplay effect" if ui == "en" else "Effet",
        "rate": "System multiplier" if ui == "en" else "Multiplicateur du système",
        "distance": "Distance",
        "fortress": terms.term("item", "stronghold_carrier", client),
        "notes": "Notes",
    }
    assert all(fact.label == labels[fact.key] for fact in raw)

    def receive_complete_model(model):
        assert metadata(facts(model["documents"]["sheet"])) == metadata(raw)
        compact = present.here_facets(
            model["documents"],
            only="mining",
            selling_reference=model["facet_reference"],
            mining_candidate=model["candidate"],
            lang=i18n.lang(ui),
        )["mining"]
        assert metadata(facts(compact)) == metadata(raw)

    receive_complete_model(models[-1][0])
    browser = owner.facet_texts["mining"]
    html_a, plain_a, candidate_a = browser.toHtml(), browser.toPlainText(), deepcopy(owner._guide_candidate)
    assert all(
        " ".join(sheet.plain(fact.label).split()) in " ".join(plain_a.split())
        and " ".join(sheet.plain(fact.value).split()) in " ".join(plain_a.split())
        for fact in raw
    )
    held = Held(main, lambda name: name.endswith(":guide"))
    monkeypatch.setattr(main, "_request_view", held)
    i18n.install("fr" if ui == "en" else "en")
    terms.install("fr" if client == "en" else "en")
    seconds[0] += 61
    owner.refresh_guide()
    assert held.names() == ["consulted:guide"]

    def refuse(*args, **kwargs):
        raise RuntimeError("Synthetic mining facts B refusal")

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
