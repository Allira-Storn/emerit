# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Received strategy documents retain their own UI and client context."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from types import MethodType
from typing import Any

import pytest

from emerit import i18n, sheet, terms
from emerit.app import present
from tests.test_powerplay_sheet_refresh import visible as visible
from tests.test_sheet_loading import Held
from tests.test_tracking import LHS, NOW


@pytest.fixture(autouse=True)
def frozen_business_clocks(monkeypatch: pytest.MonkeyPatch) -> None:
    from emerit import powerplay
    from emerit.app import engine, ground_qt, jobs, live, lock, markets_qt, views
    from emerit.journal import tailer
    from emerit.storage import repo

    class Frozen(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)

    # Freeze clock owners, not the datetime type used by parsing or the cache codec.
    for module in (engine, ground_qt, jobs, live, lock, markets_qt, views, present, tailer, repo):
        monkeypatch.setattr(module, "datetime", Frozen)
    monkeypatch.setattr(powerplay, "now_iso", lambda: NOW.isoformat())
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.isoformat())


@pytest.fixture
def received(visible: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    original = i18n.current(), terms.current()
    try:
        _app, engine, main, seconds = visible
        owner = main.consulted
        owner.show_facet("todo")
        # Keep these document/context cases separate from full typed-card cache
        # coverage. Receive a real dashboard outside this radius, without
        # altering any card or value.
        # The shared visible fixture overrides the older public accessor. Restore the actual owner.
        monkeypatch.setattr(engine, "strategy_prefs", MethodType(type(engine).strategy_prefs, engine))
        engine.set_reference_system("Maison")
        engine.set_strategy_filters(1.0, 24)
        assert engine.flush_writes()
        conn = engine._read()
        try:
            prefs = engine._strategy_prefs_from(conn)
            assert prefs.reference_name == "Maison" and prefs.reference == (0.0, 0.0, 0.0)
            assert prefs.radius_ly == 1.0 and LHS not in prefs.target_systems
        finally:
            conn.close()
        main.strategy_page.refresh(force=True)
        assert main.strategy_page.view is not None
        assert not present.dashboard_cards(main.strategy_page.view, LHS)
        seconds[0] += 61
        owner.refresh_guide()
        owner.show_facet("powerplay")
        value = main.sheet_cache.get(owner._powerplay_cache_key(), "powerplay", allow_dirty=True)
        assert value is not None and value.value["detail"] is not None
        detail = value.value["detail"]
        assert detail["cards"] == [] and detail["reading"] and detail["windows"]
        assert _margin(detail) == "Marge"
        yield visible
    finally:
        i18n.install(original[0])
        terms.install(original[1])


def _margin(detail: dict[str, Any]) -> str:
    return next(fact.label for fact in detail["document"].facts if fact.key == "margin")


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_a_held_worker_and_its_render_use_the_admitted_context(
    received: Any, monkeypatch: pytest.MonkeyPatch, ui: str, client: str
) -> None:
    _app, engine, main, seconds = received
    owner = main.consulted
    i18n.install(ui)
    terms.install(client)
    seconds[0] += 61
    owner.refresh_guide()
    assert owner._powerplay_prose_key == (ui, client, 1)
    before = deepcopy(owner._powerplay_details[LHS])
    held = Held(main, lambda name: name.endswith("here_powerplay"))
    monkeypatch.setattr(main, "_request_view", held)
    seconds[0] += 61
    owner._show_powerplay(poll=True)
    assert held.names() == ["consulted:here_powerplay"]
    i18n.install("fr" if ui == "en" else "en")
    terms.install("fr" if client == "en" else "en")
    held.run("consulted:here_powerplay")
    detail = owner._powerplay_details[LHS]
    assert owner._powerplay_prose_key == (ui, client, 1)
    assert _margin(detail) == ("Margin" if ui == "en" else "Marge")
    marker = next(fact.value for fact in detail["document"].facts if fact.key == "powerplay")
    assert sheet.TERM_OPEN in marker and terms.term("pp_state", detail["state"], client) in sheet.plain(marker)
    for key in ("reading", "windows", "series", "factions", "conflicts", "generated_at"):
        assert detail.get(key) == before.get(key), key
    assert _margin(engine.strategy_detail(LHS)) == "Marge"

    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        pytest.fail("Rendering a received document must not reopen its reader")

    with monkeypatch.context() as denied:
        denied.setattr(engine, "_read", forbidden)
        rendered = owner._powerplay_html(detail)
        assert ("Margin" if ui == "en" else "Marge") in rendered
        assert owner._powerplay_prose_key == (ui, client, 1)
        assert owner._powerplay_html(detail) == rendered


def test_a_failed_new_context_retains_the_old_pair_and_attempt_deadline(
    received: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, engine, main, seconds = received
    owner = main.consulted
    old = deepcopy(owner._powerplay_details[LHS])
    old_context = owner._powerplay_prose_key
    assert old_context == ("fr", "fr", 1)
    real = engine.strategy_detail
    held = Held(main, lambda name: name.endswith("here_powerplay"))
    monkeypatch.setattr(main, "_request_view", held)
    i18n.install("en")
    terms.install("en")
    seconds[0] += 61
    owner.refresh_guide()
    key = owner._powerplay_cache_key()
    assert key.language == key.terms_language == "en"
    assert held.names() == ["consulted:here_powerplay"]

    def fail(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("Synthetic context B failure")

    monkeypatch.setattr(engine, "strategy_detail", fail)
    held.run("consulted:here_powerplay")
    value = main.sheet_cache.get(key, "powerplay", allow_dirty=True)
    assert value is not None and value.value["error"]
    assert value.value["prose_key"] == old_context
    assert value.value["detail"] == old
    assert value.received_at == seconds[0]
    owner._restore_cached_submodels()
    assert owner._powerplay_details[LHS] == old
    assert owner._powerplay_prose_key == old_context
    assert owner._powerplay_requested_at[LHS] == seconds[0]
    assert owner._powerplay_details[LHS]["generated_at"] == old["generated_at"]
    retained_html = owner._powerplay_html(owner._powerplay_details[LHS])
    assert "Marge" in retained_html and "Margin" not in retained_html
    assert 'href="#recent"' in retained_html and "Déstabilisation et renforcement" in retained_html
    monkeypatch.setattr(engine, "strategy_detail", real)
    seconds[0] += 61
    owner._show_powerplay(poll=True)
    held.run("consulted:here_powerplay")
    assert owner._powerplay_prose_key == ("en", "en", 1)
    assert _margin(owner._powerplay_details[LHS]) == "Margin"
    assert LHS not in owner._powerplay_errors


def test_a_legacy_request_without_a_projection_key_captures_its_language_once(
    received: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, _engine, main, seconds = received
    owner = main.consulted
    original_request = main._request_view
    held = Held(main, lambda name: name.endswith("here_powerplay"))
    monkeypatch.setattr(main, "_request_view", held)
    i18n.install("en")
    terms.install("fr")
    assert owner._cache_active_key != owner._cache_projection_key()
    seconds[0] += 61
    owner._show_powerplay(poll=True)
    assert held.names() == []
    monkeypatch.setattr(main, "_request_view", original_request)
    owner.refresh_guide()
    assert owner._cache_active_key == owner._cache_projection_key()
    monkeypatch.setattr(main, "_request_view", held)
    monkeypatch.setattr(owner, "_powerplay_cache_key", lambda: None)
    seconds[0] += 61
    owner._show_powerplay(poll=True)
    assert held.names() == ["consulted:here_powerplay"]
    i18n.install("fr")
    terms.install("en")
    held.run("consulted:here_powerplay")
    assert owner._powerplay_prose_key == ("en", "fr", 1)
    assert _margin(owner._powerplay_details[LHS]) == "Margin"


@pytest.mark.parametrize("prose_key", [None, ("xx", "fr", 1), ("fr", "fr", True), ["fr", "fr", 1], ("en", "en", 1)])
def test_missing_malformed_or_unqualified_foreign_context_is_not_restored(
    received: Any, monkeypatch: pytest.MonkeyPatch, prose_key: Any
) -> None:
    _app, _engine, main, _seconds = received
    owner = main.consulted
    key = owner._powerplay_cache_key()
    original = main.sheet_cache.get(key, "powerplay", allow_dirty=True)
    assert original is not None and original.value["detail"] is not None
    value = {**original.value, "prose_key": prose_key, "error": None}
    assert main.sheet_cache.put(key, "powerplay", value, admission=original.admission, received_at=original.received_at)
    owner._restore_cached_submodels()
    assert LHS not in owner._powerplay_details
    assert owner._powerplay_prose_key is None
    assert LHS not in owner._powerplay_requested_at
    held = Held(main, lambda name: name.endswith("here_powerplay"))
    monkeypatch.setattr(main, "_request_view", held)
    owner._show_powerplay()
    assert held.names() == ["consulted:here_powerplay"]


def test_presenters_bind_summaries_economy_and_consignes_without_global_language() -> None:
    original = i18n.current(), terms.current()
    try:
        english = i18n.lang("en")
        i18n.install("fr")
        terms.install("en")
        candidate = {"economy": "$economy_HighTech;", "security": "$SYSTEM_SECURITY_low;"}
        canonical = present.economy_document(candidate)
        explicit = present.economy_document(candidate, lang=english, terms_code="fr")
        assert canonical.facts[0].label == "Système" and explicit.facts[0].label == "System"
        assert terms.term("economy", candidate["economy"], "fr") in sheet.plain(explicit.facts[0].value)
        assert terms.term("security", candidate["security"], "fr") in sheet.plain(explicit.facts[0].value)
        doc = sheet.Document(
            "", "", [], [sheet.Section("opaque", key="recent"), sheet.Section("opaque", key="factions")]
        )
        assert present.facet_summary(doc, "powerplay", lang=english) == [
            ("recent", english.tr("Déstabilisation et renforcement")),
            ("factions", "Factions"),
        ]
        pending = present.consignes_document(None, LHS, NOW, lang=english, terms_code="fr")
        assert pending.sections[0].title == "Strategy instructions"
        view = {"sections": [], "generated_at": "2026-09-29T06:00:00Z"}
        aged = present.consignes_document(view, LHS, NOW, lang=english, terms_code="fr")
        assert "6 h ago" in str(aged.sections[-1].blocks[-1][1])
    finally:
        i18n.install(original[0])
        terms.install(original[1])
