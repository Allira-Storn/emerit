# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Collection and presentation follow explicit metadata, even when all wording changes."""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from typing import Any

import pytest

from emerit import candidates, checks, market_selection, sheet
from emerit.app import present, views
from emerit.app.engine import AppEngine
from emerit.config import Settings
from emerit.storage import repo
from tests.test_candidates import NOW, RULES, _system


def row(*points: checks.Point) -> dict[str, Any]:
    return {
        "system_address": 42,
        "system_name": "Fixture",
        "status": "à vérifier",
        "checklist": [point.text for point in points],
        "evidence": {"check_points": [point.as_dict() for point in points]},
    }


@pytest.mark.parametrize("kind", ["stations", "orders", "ring_class", "bodies", "powerplay", "data"])
def test_check_wording_cannot_change_collection_or_gesture(kind: str) -> None:
    original = checks.Point("unrelated text", "label", kind=kind, automatic=True)
    translated = replace(original, text="entirely different", label="translated")
    for point in (original, translated):
        assert present.automatic_points(row(point)) == [point.text]
        waiting = present._check_task(point, {"enrich": "queued"})
        manual = present._check_task(point, {"enrich": "off"})
        assert (waiting.kind, waiting.group, waiting.state) == (kind, "waiting", present.WAIT)
        assert (manual.kind, manual.group, manual.state) == (kind, "todo", present.TODO)
    assert present._check_task(original).detail == present._check_task(translated).detail


def test_words_and_commands_cannot_promote_a_manual_check() -> None:
    misleading = checks.Point("stations et pads (`emerit enrich`)", "label", kind="prospect")
    assert present.automatic_points(row(misleading)) == []
    task = present._check_task(misleading)
    assert (task.kind, task.group, task.state) == ("prospect", "todo", present.TODO)
    legacy = {"checklist": [misleading.text]}
    assert present.automatic_points(legacy) == []
    assert checks.points(legacy)[0].display == misleading.text


def test_gap_and_fact_wording_cannot_change_placement() -> None:
    candidate = {"merits_per_hour_est": None}
    for label in ("libellé", "translated"):
        source = sheet.Document(
            "Fixture",
            "",
            [sheet.Fact("status", label, "anything"), sheet.Fact("notes", label, "retained")],
            [sheet.Section("Section", [("p", sheet.Gap("arbitrary wording", "stations"))], key="selling")],
        )
        synthesis = sheet.Document("Fixture", "", [sheet.Fact("potential", label, "changed text", gap_key="score")], [])
        result = present.here_documents(source, synthesis, candidate)
        assert [fact.key for fact in result["sheet"].facts] == ["notes"]
        assert result["synthesis"].facts == []
        assert [gap["kind"] for gap in result["gaps"]] == ["stations", "score"]
    source.sections[0].blocks = [("p", str(sheet.NO_STATION))]
    assert present.here_documents(source, None, candidate)["gaps"] == []


def test_opening_sheets_requests_the_same_collection_after_wording_changes(
    conn: sqlite3.Connection, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    requested: list[int] = []
    monkeypatch.setattr(app, "request_enrichment", lambda address, name: requested.append(address))
    point = checks.Point("stations et pads", "stations et pads", kind="stations", automatic=True)
    current: dict[str, Any] = row(point)
    monkeypatch.setattr(views, "guide_view", lambda *args, **kwargs: {"candidate": current})
    try:
        app.guide(42, "Fixture")
        current = row(replace(point, text="ports and pads", label="ports and pads"))
        app.guide(42, "Fixture")
        current = row(replace(point, automatic=False))
        app.guide(42, "Fixture")
        assert requested == [42, 42]
        assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
    finally:
        app.stop()


def test_old_ranking_metadata_requests_local_rebuild_and_cannot_rerank(
    conn: sqlite3.Connection, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _system(conn, 42, "Fixture", "Zemina Torval", "Stronghold")
    from emerit import ranking_admission

    parameters = {
        candidates.ALL_ACTIVITIES_KEY: sorted(candidates.SCOREABLE_ACTIVITIES),
        ranking_admission.MINING_POLICY_PARAMETER: ranking_admission.MINING_POLICY_VERSION,
        ranking_admission.CARGO_POLICY_PARAMETER: ranking_admission.CARGO_POLICY_VERSION,
        ranking_admission.BGS_PRICE_POLICY_PARAMETER: ranking_admission.BGS_PRICE_POLICY_VERSION,
    }
    run_id = candidates.store(
        conn,
        settings,
        candidates.generate(conn, settings, RULES, now=NOW),
        parameters,
        expected_selection_stamp=market_selection.load(conn).stamp,
    )
    app = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    requested: list[str] = []
    monkeypatch.setattr(app, "_request_safely", lambda name, *args: requested.append(name))
    try:
        assert not app._rank_in_terms("fr")
        parameters[candidates.TERMS_PARAMETER] = "fr"
        repo.update_candidate_run_parameters(conn, run_id, parameters)
        assert app._rank_in_terms("fr")
        assert requested == ["candidates"]
        assert not app._rerank_candidates(conn, frozenset({"bounty_hunting"}))
    finally:
        app.stop()
