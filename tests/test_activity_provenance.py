# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Displayed activity explanations never determine provenance or station exclusion decisions."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from emerit import candidates, loops, sheet
from emerit.config import Settings
from emerit.rules import load_rules
from emerit.score import Calibration

RULES = load_rules()


@pytest.mark.parametrize("scope", ["here", "effect", "rules"])
def test_bounty_provenance_survives_rewording(scope: str) -> None:
    candidate = candidates.Candidate(system_address=42, system_name="Synthetic", pp_activity="reinforcement")
    candidate.population = 1000
    calibration = Calibration(bounty_credits_per_hour=100_000.0)
    if scope == "here":
        calibration.bounty_rates[(42, "reinforcement")] = 5000.0
        calibration.bounty_samples[(42, "reinforcement")] = RULES.score.min_samples
    elif scope == "effect":
        calibration.bounty_rate_by_target["reinforcement"] = 5000.0
        calibration.bounty_target_samples["reinforcement"] = RULES.score.min_samples
    score = candidates.bounty_score(candidate, RULES, calibration, address=42)
    assert score is not None and score.merits_per_hour
    assert score.source == ("rules" if scope == "rules" else "measured")
    expected = {
        "here": "déjà compris dans ta mesure ici",
        "effect": "déjà compris dans tes mesures du même effet, ailleurs",
        "rules": None,
    }[scope]
    for detail in (score.detail, "translated explanation", "fichier de règles"):
        assert sheet._in_measure(replace(score, detail=detail).as_dict()) == expected


def test_legacy_activity_without_provenance_does_not_claim_a_measurement() -> None:
    assert sheet._in_measure({"confidence": "A", "detail": "measured here"}) is None


@pytest.mark.parametrize("rules_factor", [None, "_unit_value", "quota_factor", "_per_ton"])
def test_loop_provenance_is_composed_from_factors_before_their_text(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, rules_factor: str | None
) -> None:
    from tests.test_power_loops import EVERYTHING, NOW, TARGET, _prepare

    conn = _prepare(settings)
    try:
        for name in ("_unit_value", "quota_factor", "_per_ton"):
            original = getattr(loops, name)

            def translated(*args, _original=original, _rules=name == rules_factor, **kwargs):
                factor = _original(*args, **kwargs)
                assert factor is not None
                # Contradictory prose proves only the structured provenance is read.
                return replace(factor, from_rules=_rules, text="translated data" if _rules else "fichier de règles")

            monkeypatch.setattr(loops, name, translated)
        candidate = candidates.evaluate_one(conn, TARGET, "Synthetic", settings, RULES, now=NOW, activities=EVERYTHING)
        scores = {score["key"]: score for score in candidate.activity_scores or []}
        expected = {
            loops.TRANSPORT: rules_factor in {"_unit_value", "quota_factor"},
            loops.FLOOD: rules_factor == "_per_ton",
            loops.COMBINED: rules_factor is not None,
        }
        for key, from_rules in expected.items():
            score = scores[key]
            assert score["source"] == ("rules" if from_rules else "measured")
            assert (sheet._in_measure(score) is None) == from_rules
    finally:
        conn.close()


def test_community_loop_factors_mark_their_source() -> None:
    target = loops.Target(loops.Place(42, "Synthetic"), "undermining", "Li Yong-Rui", 0.15)
    power = "Arissa Lavigny-Duval"
    assert loops._unit_value(target, RULES, Calibration(), power).from_rules
    assert loops._per_ton(target, 40, RULES, Calibration(), power).from_rules
    quota = loops.quota_factor(loops.LoopMeasures(rank=100), RULES)
    assert quota is not None and quota.from_rules


@pytest.mark.parametrize("rule", [{}, {"excluded": "true"}, [], None])
def test_old_station_exclusion_requires_evaluation(monkeypatch: pytest.MonkeyPatch, rule: object) -> None:
    monkeypatch.setattr(
        candidates.repo,
        "station_free_rows",
        lambda conn, run_id: [{"status": "exclu", "station_free": json.dumps(rule)}],
    )
    assert candidates.station_free_flips(None, 1, frozenset())  # type: ignore[arg-type]


def test_another_primary_exclusion_is_not_reversed_by_stationless_activity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        candidates.repo,
        "station_free_rows",
        lambda conn, run_id: [
            {"status": "exclu", "station_free": json.dumps({"excluded": False, "keep_with": ["power_kills"]})}
        ],
    )
    assert not candidates.station_free_flips(None, 1, frozenset({"power_kills"}))  # type: ignore[arg-type]
