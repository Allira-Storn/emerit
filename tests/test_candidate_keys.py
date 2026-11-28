# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Check metadata preserves French output while decisions survive a text change."""

from __future__ import annotations

import json
import re
from dataclasses import replace

import pytest

from emerit import candidates, checks, mining_loops, score
from emerit.rules import MINING_ACTIVITY, load_rules
from emerit.storage import repo
from emerit.trials import TrialSummary
from tests.test_candidates import NOW, _populate


def _legacy_parts(text: str) -> tuple[str, str]:
    """The pre-E1 rendering contract, frozen here to detect accidental French changes."""
    if " : " in text:
        return tuple(text.split(" : ", 1))
    if text.endswith(")") and " (" in text:
        head, _, tail = text[:-1].rpartition(" (")
        return head, tail
    return text, ""


def _assert_parts(point: checks.Point, *, verified: bool = False) -> None:
    automatic = "`" in point.text or point.text.startswith(
        ("stations et pads", "prix et demande", "classe de ", "corps posables du système", "état Powerplay")
    )
    cleaned = re.sub(r"\s*:[^:]*`[^:]*$", "", re.sub(r"\s*\([^()]*`[^()]*\)", "", point.text)).strip()
    assert point.display == cleaned
    if not verified:
        assert point.automatic == automatic
    if point.automatic:
        assert point.label == cleaned
    else:
        assert (point.label, point.detail) == _legacy_parts(point.text)


def test_generated_points_keep_french_and_collection_choices(conn, settings) -> None:
    _populate(conn)
    result = candidates.generate(conn, settings, load_rules(), now=NOW)
    for candidate in result:
        row = candidate.as_row()
        assert [point.text for point in checks.points(row)] == candidate.checklist
        assert [point.text for point in checks.points(row, verified=True)] == candidate.verified
        assert checks.reasons(row) == candidate.reasons
        for point in candidate.check_points:
            _assert_parts(point)
        for point in candidate.verified_points:
            _assert_parts(point, verified=True)
    run_id = candidates.store(conn, settings, result, parameters={})
    candidates.rerank(conn, run_id, frozenset({"bounty_hunting"}))
    for row in repo.candidates_to_rerank(conn, run_id):
        metadata = json.loads(row["check_points_all"])
        expected = [point["text"] for point in metadata if not point["mining"]]
        assert json.loads(row["checklist"]) == expected


@pytest.mark.parametrize("body", [None, {}, {"mining_locations": 2}])
def test_ground_points_keep_original_parts(body) -> None:
    candidate = candidates.Candidate(1, "Fixture")
    if body is not None:
        body = {"short": "1 a", "class": "rocky", "observed_at": "2026-09-14T18:00:00Z", **body}
    candidates._planetary_checks(candidate, {"body": body, "commodity": "platinum"}, load_rules())
    for point in candidate.check_points:
        _assert_parts(point)
    for point in candidate.verified_points:
        _assert_parts(point, verified=True)


@pytest.mark.parametrize("at_work", [False, True])
def test_projection_parts_preserve_the_joined_text(at_work) -> None:
    projection = mining_loops.RigProjection(2, 2, 150, 75, ((2, 150), (3, 225)), at_work=at_work)
    text = mining_loops.rig_projection_text(projection)
    label, detail = mining_loops.rig_projection_parts(projection)
    assert (label, detail) == _legacy_parts(text)
    assert text == f"{label} : {detail}"


def test_check_and_reason_keys_do_not_depend_on_displayed_words() -> None:
    first = checks.Point("identical", "Localized label", kind="orders", automatic=True, mining=True)
    second = replace(first, mining=False, kind="carrier", automatic=False)
    evidence = {"check_points_all": [first.as_dict(), second.as_dict()]}
    assert candidates.check_points_for(evidence, []) == [second]
    assert candidates.check_points_for(evidence, [MINING_ACTIVITY]) == [first, second]
    row = {
        "evidence": {
            "check_points": [first.as_dict()],
            "reason_points": [{"text": "kept", "kind": ""}, {"text": "wording entirely changed", "kind": "set_aside"}],
        }
    }
    assert checks.points(row)[0].automatic
    assert checks.reasons(row, exclude=frozenset({"set_aside"})) == ["kept"]
    legacy = {"checklist": ["stations et pads (`emerit enrich`)"]}
    assert not checks.points(legacy)[0].automatic
    assert checks.points(legacy)[0].display == legacy["checklist"][0]


@pytest.mark.parametrize("stale_sales", [0, 1])
def test_penalty_note_uses_explicit_missing_observation_flag(monkeypatch, stale_sales) -> None:
    rules = load_rules()
    calibration = score.Calibration(tons_per_hour={"asteroid": 40.0}, session_samples={"asteroid": 3})
    context = score.Context(activity="undermining", system_stale=stale_sales)
    factor = score.penalty_factor(context, calibration, rules)
    assert factor.unread_penalties
    translated = replace(factor, detail="Unread penalties in a different interface language")
    monkeypatch.setattr(score, "penalty_factor", lambda *args, **kwargs: translated)
    result = score.score_candidate(250_000, "laser", TrialSummary(), calibration, rules, context)
    assert translated.detail in result.notes
