"""Captured client terms reach native mining creation and cache projection."""

from __future__ import annotations

import os
from copy import deepcopy
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"

import pytest

from emerit import i18n, rank_prose, sheet, terms
from emerit.app import present, views
from tests.test_mining_facet_projection import received
from tests.test_powerplay_sheet_refresh import visible as visible
from tests.test_routine_task_language import TWIN, freeze_owners
from tests.test_selling_context_qt import prepare_ship
from tests.test_tracking import NOW


@pytest.fixture(autouse=True)
def isolated_context_and_frozen_clocks(monkeypatch):
    assert Path(views.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
    previous = i18n.current(), terms.current()
    freeze_owners(monkeypatch, NOW)
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def test_native_initial_and_cached_compact_use_captured_client_terms(request, monkeypatch):
    app, engine, main, seconds = request.getfixturevalue("visible")
    prepare_ship(engine, monkeypatch)
    i18n.install("en")
    terms.install("fr")
    owner = main.consulted
    original_facets = present.here_facets
    observed = []

    with rank_prose.structured():
        reason = rank_prose.text("state {0}", rank_prose.term("pp_state", "Fortified"))
    synthetic = received(loop=None, mining_only=8642)
    synthetic["activity_scores"][1].update(avoided="followed", detail=reason)

    def facets(*args, **kwargs):
        if kwargs.get("mining_candidate") is None:
            return original_facets(*args, **kwargs)
        assert kwargs["lang"].code == "en" and kwargs["terms_code"] == "fr"
        previous = i18n.current(), terms.current()
        i18n.install("fr")
        terms.install("en")
        try:
            assert (i18n.current(), terms.current()) == ("fr", "en")
            # The native guide/cache are real; only the projection's activity is a synthetic contrast case.
            kwargs = {**kwargs, "mining_candidate": deepcopy(synthetic)}
            result = original_facets(*args, **kwargs)
            text = sheet.render_text(result["mining"])
            observed.append((kwargs.get("only"), kwargs.get("selling_reference") is not None, text))
            return result
        finally:
            i18n.install(previous[0])
            terms.install(previous[1])

    monkeypatch.setattr(present, "here_facets", facets)
    main.open_system(TWIN, "Twin", facet="mining", allow_enrichment=False)
    seconds[0] += 61
    owner.refresh_guide()
    app.processEvents()
    initial = list(observed)
    assert any(only is None and not compact for only, compact, _text in initial)
    assert any(only == "mining" and compact for only, compact, _text in initial)
    expected = terms.term("pp_state", "Fortified", "fr")
    unexpected = terms.term("pp_state", "Fortified", "en")
    assert expected != unexpected
    for _only, _compact, text in initial:
        assert "activity excluded from ranking" in text.lower()
        assert expected in text and unexpected not in text
    assert expected in owner.facet_texts["mining"].toPlainText()

    count = len(observed)
    assert owner._try_cached_guide(), (owner._cache_projection_key(), len(main.sheet_cache))
    app.processEvents()
    restored = observed[count:]
    assert any(only == "mining" and compact for only, compact, _text in restored)
    for only, compact, text in restored:
        if only == "mining" and compact:
            assert "activity excluded from ranking" in text.lower()
            assert expected in text and unexpected not in text
    assert expected in owner.facet_texts["mining"].toPlainText()
    assert (i18n.current(), terms.current()) == ("en", "fr")
