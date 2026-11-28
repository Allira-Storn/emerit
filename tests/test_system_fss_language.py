# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Captured system facts and live FSS details keep their own display context."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest

from emerit import i18n, rank_prose, sheet, terms
from emerit.app import present, views
from emerit.app.engine import AppEngine
from emerit.rules import load_rules
from emerit.storage import repo
from tests.test_powerplay_sheet_refresh import visible as visible
from tests.test_sheet_loading import Held
from tests.test_strategy_document_context_qt import frozen_business_clocks as frozen_business_clocks
from tests.test_tracking import LHS, NOW


@pytest.fixture(autouse=True)
def isolated_context():
    """Restore both language owners and refuse imports from another checkout."""
    root = Path(__file__).resolve().parents[1]
    assert Path(present.__file__).resolve().is_relative_to(root / "src")
    previous = i18n.current(), terms.current()
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def honk(tasks):
    return next(task for task in tasks if task.kind == "honk")


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("client", ["fr", "en"])
@pytest.mark.parametrize("completed", [False, True])
def test_live_fss_keeps_state_source_and_utc_with_captured_language(ui, client, completed):
    language = i18n.lang(ui)
    i18n.install("fr" if ui == "en" else "en")
    terms.install("en" if client == "fr" else "fr")
    state = {
        "system_address": 1002,
        "star_system": "Opaque Name",
        "visit": {"honk_at": "2026-09-14T18:05:10Z" if completed else None},
    }
    original = deepcopy(state)
    tasks = present.here_tasks(None, state, load_rules(), lang=language)
    task = honk(tasks)
    assert task.label == "Honk FSS" and task.kind == "honk"
    assert task.state == (present.DONE if completed else present.TODO)
    assert task.group == ("done" if completed else "todo")
    assert task.rank == (present.LIVE_RANK if completed else present.LIVE_TODO_RANK)
    expected = (
        ("completed at 18:05:10 UTC" if completed else "perform a discovery scan on arrival")
        if ui == "en"
        else ("fait à 18:05:10 UTC" if completed else "faire un scan de découverte à l'arrivée")
    )
    assert task.detail == expected
    model = present.here_todo(tasks, [], lang=language)
    group = next(group for group in model["groups"] if group["key"] == task.group)
    row = next(row for row in group["tasks"] if row["kind"] == "honk")
    assert row["label"] == ("FSS honk" if ui == "en" else "Honk FSS")
    assert row["detail"] == expected and row["glyph"] == ("✓" if completed else "☐")
    assert state == original


@pytest.mark.parametrize("completed", [False, True])
def test_live_fss_default_retains_the_canonical_french_detail(completed):
    i18n.install("en")
    terms.install("en")
    state = {"system_address": 1002, "visit": {"honk_at": "2026-09-14T18:05:10Z" if completed else None}}
    task = honk(present.here_tasks(None, state, load_rules()))
    assert task.detail == ("fait à 18:05:10 UTC" if completed else "faire un scan de découverte à l'arrivée")


def test_task_shells_keep_opaque_details_and_folded_names_in_the_captured_language():
    english = i18n.lang("en")
    i18n.install("fr")
    first = present.HereTask("Prospection", present.TODO, "Opaque <detail> ; état", "todo", "prospect", 2)
    second = replace(first, detail="Second opaque detail", rank=3)
    folded = present._fold([first, second], lang=english)
    assert len(folded) == 1 and folded[0].detail == first.detail
    assert f"Also: {english.tr('Prospection')} : Second opaque detail" in folded[0].tip
    gaps = [{"kind": "prospect", "phrases": ["Opaque stored phrase"], "gesture": "", "tip": ""}]
    before = deepcopy(gaps)
    model = present.here_todo(folded, gaps, lang=english)
    row = model["groups"][0]["tasks"][0]
    assert row["label"] == english.tr("Prospection") and row["detail"] == first.detail
    assert "In the sheet: Opaque stored phrase" in row["tip"]
    assert gaps == before


def system_fact(document):
    return next(fact for fact in document.facts if fact.key == "system")


def prepare_system(conn):
    conn.execute("BEGIN IMMEDIATE")
    repo.upsert_system(conn, 1002, "Opaque System", 0, 0, 0, NOW.isoformat(), population=1_000_000)
    repo.set_system_faction(
        conn,
        1002,
        "Opaque Faction",
        "Boom",
        ["Boom", "CivilLiberty"],
        "Industrial",
        NOW.isoformat(),
        pending=["Expansion"],
    )
    repo.set_system_details(conn, 1002, "High", "Independent", "Corporate", None, 5)
    conn.execute("COMMIT")


@pytest.mark.parametrize("ui,client", [("en", "fr"), ("fr", "en")])
def test_native_guide_view_only_opts_the_system_fact_into_explicit_document_language(conn, settings, ui, client):
    prepare_system(conn)
    rules = load_rules()
    captured = rank_prose.RankProseContext(i18n.lang(ui), client, 1)
    i18n.install("fr" if ui == "en" else "en")
    terms.install("en" if client == "fr" else "fr")
    previous = i18n.current(), terms.current()
    native = views.guide_view(conn, settings, rules, 1002, "Opaque System", NOW, prose=captured)
    explicit = views.guide_view(
        conn,
        settings,
        rules,
        1002,
        "Opaque System",
        NOW,
        prose=captured,
        document_lang=captured.lang,
        document_terms_code=client,
    )
    canonical_fact = system_fact(native["document"])
    fact = system_fact(explicit["document"])
    assert canonical_fact.label == "Système" and "population 1,0 M" in canonical_fact.value
    assert fact.label == ("System" if ui == "en" else "Système")
    assert ("population 1.0 M" if ui == "en" else "population 1,0 M") in fact.value
    assert terms.term("bgs_state", "Boom", client) in sheet.plain(fact.value)
    assert terms.term("economy", "Industrial", client) in sheet.plain(fact.value)
    assert (i18n.current(), terms.current()) == previous
    assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0


def test_engine_guide_forwards_explicit_context_but_prose_alone_keeps_legacy_document(conn, settings):
    prepare_system(conn)
    config = replace(settings, jobs_enabled=False, offline_mode=True, update_check=False)
    engine = AppEngine(config, clock=lambda: NOW, enable_journal=False, enable_eddn=False)
    try:
        engine._job_role_context()
        assert engine.role_snapshot() is not None
        captured = rank_prose.RankProseContext(i18n.lang("en"), "fr", 1)
        i18n.install("fr")
        terms.install("en")
        native = engine.guide(1002, "Opaque System", allow_enrichment=False, prose=captured, include_rare_plan=False)
        explicit = engine.guide(
            1002,
            "Opaque System",
            allow_enrichment=False,
            prose=captured,
            include_rare_plan=False,
            document_lang=captured.lang,
            document_terms_code="fr",
        )
        assert system_fact(native["document"]).label == "Système"
        assert "population 1,0 M" in system_fact(native["document"]).value
        fact = system_fact(explicit["document"])
        assert fact.label == "System" and "population 1.0 M" in fact.value
        assert terms.term("bgs_state", "Boom", "fr") in sheet.plain(fact.value)
        assert i18n.current() == "fr" and terms.current() == "en"
    finally:
        engine.stop()


def test_failed_context_b_preserves_a_received_system_fact_and_live_fss_rows(visible, monkeypatch):
    _app, engine, main, seconds = visible
    panel = main.consulted
    panel.show_facet("todo")
    engine.live.feed_events(
        [
            {"timestamp": NOW.isoformat(), "event": "LoadGame", "Ship": "Type11", "GameMode": "Solo"},
            {
                "timestamp": NOW.isoformat(),
                "event": "Location",
                "SystemAddress": LHS,
                "StarSystem": "Aster 42",
                "Docked": False,
            },
        ]
    )
    i18n.install("en")
    terms.install("fr")
    seconds[0] += 61
    panel.refresh_guide()
    assert panel.guide_address == LHS
    previous = deepcopy(panel._documents)
    rows = [{key: deepcopy(value) for key, value in row.items() if key != "widget"} for row in panel.here_tasks.rows]
    widgets = [(row["widget"], row["widget"].text()) for row in panel.here_tasks.rows]
    fact = next(
        fact
        for document in previous.values()
        if isinstance(document, sheet.Document)
        for fact in document.facts
        if fact.key == "system"
    )
    assert fact.label == "System"
    assert any(row["label"] == "FSS honk" and row["detail"] == "perform a discovery scan on arrival" for row in rows)
    held = Held(main, lambda name: name.endswith(":guide"))
    monkeypatch.setattr(main, "_request_view", held)
    i18n.install("fr")
    terms.install("en")
    seconds[0] += 61
    panel.refresh_guide()
    assert held.names() == ["consulted:guide"]

    def fail(*_args, **_kwargs):
        raise RuntimeError("Synthetic context B failure")

    monkeypatch.setattr(engine, "guide", fail)
    held.run("consulted:guide")
    assert panel._documents == previous
    assert [{key: value for key, value in row.items() if key != "widget"} for row in panel.here_tasks.rows] == rows
    assert [(row["widget"], row["widget"].text()) for row in panel.here_tasks.rows] == widgets
    assert not panel._cache_commands_current and panel._guide_stale
    assert "System" == fact.label
