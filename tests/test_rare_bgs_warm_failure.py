# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""A failed local BGS projection stays masked during a stale native warm return."""

from __future__ import annotations

from typing import Any

import pytest

from emerit.app import present
from tests.test_observed_activity_qt import _feed
from tests.test_observed_activity_qt import native as native  # noqa: F401
from tests.test_sheet_cache_tab_returns import _ready, _withhold


def test_warm_return_keeps_failed_bgs_cards_masked_after_generation_change(
    native: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, engine, main = native
    here = _ready(app, main)
    cache = main.sheet_cache
    key = here._cache_active_key
    original = cache.get(key, "guide")
    assert original is not None
    cards = original.value["documents"]["cards"]
    previous_html = here._facet_html["todo"]
    old_anchors = {f'<a name="{section.key}">' for section in cards.sections if section.key}
    visible_old_anchors = {anchor for anchor in old_anchors if anchor in previous_html}
    assert visible_old_anchors
    controller = main.bgs_goal_ui
    generation = controller.generation_for(key.address)

    def fail(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("Synthetic local BGS composition failure")

    with monkeypatch.context() as local:
        local.setattr(present, "local_consignes_document", fail)
        here.dashboard_changed()
    failed = cache.get(key, "guide")
    assert failed is not None and failed.value["local_consignes_failed"] is True
    assert failed.value["bgs_facts_generation"] == generation
    assert failed.value["documents"]["cards"] == cards
    assert "Les conseils BGS n’ont pas pu être recalculés." in here.facet_text("todo")
    assert all(anchor not in here._facet_html["todo"] for anchor in visible_old_anchors)

    main.tabs.setCurrentWidget(main.candidates_page)
    waiting, names = _withhold(main, monkeypatch)
    _feed(engine, "PowerplayMerits", 0, Merits=100)
    assert engine.flush_writes(10)
    app.processEvents()
    main.coalesce.stop()
    main.flush_pending()
    assert controller.generation_for(key.address) > generation
    main.tabs.setCurrentWidget(here)
    app.processEvents()

    assert names["guide"] == 1 and any(name == "guide" for name, _compute, _apply in waiting)
    assert names["bgs_consignes"] > 0
    assert here._loading is None and "Données conservées" in here.here_line.text()
    assert not here.acquisition_advice_copy.isEnabled()
    assert "Nouvelles consignes BGS en cours de calcul…" in here.facet_text("todo")
    assert all(anchor not in here._facet_html["todo"] for anchor in visible_old_anchors)
    assert here._documents["cards"] == cards
    retained = cache.get(key, "guide", allow_dirty=True)
    assert retained is not None and retained.value["local_consignes_failed"] is True
    assert retained.value["documents"]["cards"] == cards
    assert retained.admission == original.admission and retained.received_at == original.received_at
