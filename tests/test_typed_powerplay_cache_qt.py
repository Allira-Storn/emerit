# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""The native sheet retains full Strategy cards, not only card-free details."""

from __future__ import annotations

from typing import Any

import pytest

from emerit import strategy
from emerit.app import present, sheet_cache
from emerit.msg import Msg
from tests.test_powerplay_sheet_refresh import visible as visible
from tests.test_strategy_document_context_qt import frozen_business_clocks as frozen_business_clocks
from tests.test_tracking import LHS


@pytest.fixture
def typed_sheet(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Any:
    # Another cache test must not supply the window's native registrations.
    records = {
        cls: spec for cls, spec in sheet_cache._value_types.items() if cls not in (strategy.Metric, strategy.Reason)
    }
    monkeypatch.setattr(sheet_cache, "_value_types", records)
    app, engine, main, seconds = request.getfixturevalue("visible")
    assert strategy.Metric in records and strategy.Reason in records
    owner = main.consulted
    owner.show_facet("todo")
    main.strategy_page.refresh(force=True)
    assert present.dashboard_cards(main.strategy_page.view, LHS)
    seconds[0] += 61
    owner.refresh_guide()
    owner.show_facet("powerplay")
    detail = owner._powerplay_details[LHS]
    assert detail["cards"] and detail["reading"] and detail["windows"]
    assert any(type(metric) is strategy.Metric for card in detail["cards"] for metric in card["metrics"])
    assert any(type(reason) is strategy.Reason for card in detail["cards"] for reason in card["reasons"])
    yield app, engine, main, owner, seconds


def _first_message(detail: dict[str, Any]) -> Msg:
    return next(
        value
        for card in detail["cards"]
        for metric in card["metrics"]
        for value in (metric.label, metric.value)
        if type(value) is Msg
    )


def test_native_typed_detail_restores_without_a_reader_or_worker(
    typed_sheet: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, engine, main, owner, _seconds = typed_sheet
    key = owner._powerplay_cache_key()
    original = owner._powerplay_details[LHS]
    original_message = _first_message(original)
    expected_html = owner._powerplay_html(original)
    original_context = owner._powerplay_prose_key
    retained = main.sheet_cache.get(key, "powerplay")
    assert retained is not None and not retained.dirty
    assert retained.value["detail"]["cards"]
    assert _first_message(retained.value["detail"]) is not original_message

    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        pytest.fail("Restoring a retained typed value must not read or schedule work")

    with monkeypatch.context() as denied:
        denied.setattr(engine, "_read", forbidden)
        denied.setattr(engine, "_connection", forbidden)
        denied.setattr(main, "_request_view", forbidden)
        owner._restore_cached_submodels()
        restored = owner._powerplay_details[LHS]
        assert owner._powerplay_html(restored) == expected_html
        assert owner._powerplay_prose_key == original_context
        assert owner._powerplay_requested_at[LHS] == retained.received_at
        assert restored["generated_at"] == original["generated_at"]
        assert restored["reading"] == original["reading"]
        assert [card["key"] for card in restored["cards"]] == [card["key"] for card in original["cards"]]
        message = _first_message(restored)
        assert message is not original_message
        message.template = "Synthetic mutation of one restored value"
        restored["cards"].clear()
        assert original["cards"] and original_message.template != message.template
        owner._restore_cached_submodels()
        assert owner._powerplay_html(owner._powerplay_details[LHS]) == expected_html
        assert _first_message(owner._powerplay_details[LHS]) is not message


def test_typed_retention_does_not_make_an_invalidated_detail_current(typed_sheet: Any) -> None:
    _app, _engine, main, owner, _seconds = typed_sheet
    key = owner._powerplay_cache_key()
    before = main.sheet_cache.get(key, "powerplay")
    assert before is not None and before.value["detail"]["cards"]
    original_generated = before.value["detail"]["generated_at"]
    original_message = _first_message(before.value["detail"]).template
    revision = main.sheet_cache.source_revision(LHS, "powerplay")
    main.sheet_cache.invalidate(LHS, sections=("powerplay",))
    assert main.sheet_cache.source_revision(LHS, "powerplay") != revision
    owner._restore_cached_submodels()
    assert LHS not in owner._powerplay_details
    assert LHS not in owner._powerplay_requested_at
    assert owner._powerplay_value_revisions.get(LHS) != main.sheet_cache.source_revision(LHS, "powerplay")
    assert main.sheet_cache.get(key, "powerplay") is None
    retained = main.sheet_cache.get(key, "powerplay", allow_dirty=True)
    assert retained is not None and retained.dirty
    detail = retained.value["detail"]
    assert detail["cards"] and detail["generated_at"] == original_generated
    assert any(type(metric) is strategy.Metric for card in detail["cards"] for metric in card["metrics"])
    assert any(type(reason) is strategy.Reason for card in detail["cards"] for reason in card["reasons"])
    assert _first_message(detail).template == original_message
    _first_message(detail).template = "Synthetic mutation of dirty retained value"
    detail["cards"].clear()
    reread = main.sheet_cache.get(key, "powerplay", allow_dirty=True)
    assert reread is not None and reread.dirty
    restored = reread.value["detail"]
    assert restored["cards"] and restored["generated_at"] == original_generated
    assert _first_message(restored).template == original_message
    assert any(type(metric) is strategy.Metric for card in restored["cards"] for metric in card["metrics"])
    assert any(type(reason) is strategy.Reason for card in restored["cards"] for reason in card["reasons"])


def test_shown_reading_restore_waits_for_the_fold_layout(typed_sheet: Any) -> None:
    from tests.test_tracking import NOW

    app, engine, main, owner, _seconds = typed_sheet
    engine.live.feed_events(
        [{"timestamp": NOW.isoformat(), "event": "Location", "SystemAddress": LHS, "StarSystem": "Aster 42"}]
    )
    engine._job_candidates()
    owner.refresh_guide()
    main.resize(944, 900)
    main.show()
    main.activateWindow()
    owner.readings_toggle.setChecked(True)
    for _ in range(8):
        app.processEvents()
    outer = owner._guide_scroll.verticalScrollBar()
    expected = outer.maximum()
    assert expected > 0
    outer.setValue(expected)
    owner._cache_save_reading()
    owner.readings_toggle.setChecked(False)
    for _ in range(8):
        app.processEvents()
    assert outer.maximum() < expected
    owner._cache_restore_reading()
    for _ in range(8):
        app.processEvents()
    assert outer.maximum() == expected
    assert outer.value() == expected
