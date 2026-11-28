"""A visible stale Powerplay reply gets one bounded, deferred retry."""

from __future__ import annotations

from copy import deepcopy

import pytest

from emerit import i18n
from emerit.sheet import Section
from tests.test_powerplay_sheet_refresh import visible as visible
from tests.test_sheet_loading import Held
from tests.test_strategy_document_context_qt import frozen_business_clocks as frozen_business_clocks
from tests.test_tracking import HOME, LHS


def _change_personal_context(main):
    main._market_strict_verification_required = not main._market_strict_verification_required


@pytest.fixture(params=["fr", "en"])
def localized_sheet(request):
    previous = i18n.current()
    i18n.install(request.param)
    try:
        yield request.getfixturevalue("retry_sheet")
    finally:
        i18n.install(previous)


@pytest.fixture
def retry_sheet(visible):
    app, engine, main, seconds = visible
    owner = main.consulted
    assert LHS in owner._powerplay_details
    return app, engine, main, owner, seconds


def _hold_first_request(retry_sheet, monkeypatch, *, projection_changed=False, precompute=False):
    app, engine, main, owner, _seconds = retry_sheet
    details = deepcopy(owner._powerplay_details[LHS])
    counts = []

    def local(*_args, **_kwargs):
        counts.append(len(counts) + 1)
        detail = deepcopy(details)
        section = Section("Synthetic", key=f"metrics:retry-{counts[-1]}")
        section.p(f"SyntheticReply{counts[-1]}")
        detail["document"].sections.append(section)
        return {"independent": detail, "independent_state": "ready", "personal": None, "personal_state": "unavailable"}

    monkeypatch.setattr(engine, "powerplay_local_snapshot", local)
    held = Held(main, lambda name: name == owner._view("here_powerplay"))
    monkeypatch.setattr(main, "_request_view", held)
    owner._powerplay_requested_at.clear()
    owner._powerplay_personal_reacquire = True
    owner._show_powerplay()
    name = owner._view("here_powerplay")
    assert held.names() == [name]
    if precompute:
        _held_name, compute, apply = held.waiting.pop(0)
        result = compute()
    if projection_changed:
        with engine._estimate_ship_lock:
            engine._estimate_ship_revision += 1
    else:
        _change_personal_context(main)
    if precompute:
        apply(result)
    else:
        held.run(name)
    assert owner._powerplay_pending is None
    assert "SyntheticReply1" not in owner.powerplay_panel.detail_text.toPlainText()
    return app, engine, main, owner, held, name


def test_visible_context_refusal_retries_once_and_admits_current_detail(retry_sheet, monkeypatch):
    app, _engine, _main, owner, held, name = _hold_first_request(retry_sheet, monkeypatch)
    app.processEvents()
    assert held.names() == [name]
    held.run(name)
    assert "SyntheticReply2" in owner.powerplay_panel.detail_text.toPlainText()
    app.processEvents()
    assert held.names() == []


def test_second_context_refusal_waits_for_existing_poll(retry_sheet, monkeypatch):
    app, _engine, main, owner, held, name = _hold_first_request(retry_sheet, monkeypatch)
    app.processEvents()
    assert held.names() == [name]
    _change_personal_context(main)
    held.run(name)
    app.processEvents()
    assert held.names() == []
    assert "SyntheticReply2" not in owner.powerplay_panel.detail_text.toPlainText()
    owner._show_powerplay(poll=True)
    assert held.names() == [name]
    held.run(name)
    assert "SyntheticReply3" in owner.powerplay_panel.detail_text.toPlainText()


@pytest.mark.parametrize("action", ["facet", "navigation", "aba", "stop", "newer_request"])
def test_scheduled_retry_respects_later_user_state(retry_sheet, monkeypatch, action):
    app, _engine, main, owner, held, name = _hold_first_request(retry_sheet, monkeypatch)
    if action == "facet":
        owner.show_facet("todo")
    elif action == "navigation":
        main.open_system(HOME, "Maison", facet="todo", allow_enrichment=False)
    elif action == "aba":
        main.open_system(HOME, "Maison", facet="todo", allow_enrichment=False)
        main.open_system(LHS, None, facet="todo", allow_enrichment=False)
    elif action == "stop":
        owner.stop_personal_powerplay()
    else:
        owner._show_powerplay()
        assert held.names() == [name]
    app.processEvents()
    assert held.names() == ([name] if action == "newer_request" else [])


def test_projection_change_keeps_guide_owner_in_charge(retry_sheet, monkeypatch):
    app, _engine, _main, owner, held, _name = _hold_first_request(retry_sheet, monkeypatch, projection_changed=True)
    app.processEvents()
    assert owner._guide_stale
    assert held.names() == []


def test_already_computed_stale_reply_retries_in_both_languages(localized_sheet, monkeypatch):
    app, _engine, _main, owner, held, name = _hold_first_request(localized_sheet, monkeypatch, precompute=True)
    app.processEvents()
    assert held.names() == [name]
    held.run(name)
    assert "SyntheticReply2" in owner.powerplay_panel.detail_text.toPlainText()
