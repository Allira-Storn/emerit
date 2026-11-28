"""A blocked acquisition keeps market/history facts without a mining value."""

from __future__ import annotations

from copy import deepcopy

import pytest

from emerit import candidates, score, sheet
from emerit.rules import load_rules


@pytest.mark.parametrize("prior_value", [45.5, 0.0])
def test_ranked_acquisition_blocks_mining_value_without_erasing_other_facts(prior_value):
    rules = load_rules()
    reason = "No synthetic support within reach"
    history = {"merits_per_hour": 4100.0, "loops": 2, "sold_tons": 120}
    mining = score.MeritScore(
        merits_per_hour=2000.0,
        merits_per_hour_mining=3000.0,
        confidence="B",
        tons_per_hour=score.Factor(100.0, "toi", "Observed synthetic mining rate"),
        merits_per_ton=score.Factor(prior_value, "toi", "Previously calculated mining value"),
        price=200000,
        activity="acquisition",
        penalty=score.Factor(0.4, "toi", "Observed synthetic penalty"),
        notes=("Existing synthetic note",),
        measured=deepcopy(history),
    )
    candidate = candidates.Candidate(
        991001,
        "Synthetic acquisition target",
        status="recommandable",
        pp_activity="acquisition",
        powerplay_state="Unoccupied",
        population=10000,
        best_sell_price=200000,
        merit_score=mining.as_dict(),
        merits_per_hour_est=2000.0,
        evidence={"acquisition_block": reason, "best_merits_per_ton": prior_value},
        verification={"trials": {"loops": 2, "merits_per_hour": 4100.0}},
    )
    calibration = score.Calibration(
        power_kill_merits={"acquisition": (10.0, 3)}, action_speed={"power_kill": (50.0, 2)}
    )
    candidates._rank_activities(
        candidate,
        rules,
        calibration,
        address=candidate.system_address,
        activities=frozenset({"sell_mined_resources", "power_kills"}),
        mining=mining,
    )
    activities = {item["key"]: item for item in candidate.activity_scores}
    assert activities["sell_mined_resources"]["blocked"] == candidates.ACQUISITION_MINING_BLOCK
    assert activities["sell_mined_resources"]["detail"] == reason
    assert activities["sell_mined_resources"]["merits_per_hour"] is None
    assert candidate.best_activity == "power_kills" and candidate.merits_per_hour_est == 500.0
    assert candidate.status == "recommandable"
    actual = candidate.merit_score
    assert actual["merits_per_hour"] is None and actual["merits_per_hour_mining"] is None
    assert actual["merits_per_ton"] == {"value": None, "source": None, "detail": ""}
    assert candidate.evidence["best_merits_per_ton"] is None
    assert actual["price"] == 200000 and candidate.best_sell_price == 200000
    assert actual["penalty"] == mining.penalty.as_dict()
    assert actual["measured"] == history and candidate.verification["trials"]["loops"] == 2
    assert reason in actual["notes"] and "Existing synthetic note" in actual["notes"]

    section = sheet._score_section(actual, activities=candidate.activity_scores, ticked=candidate.chosen_activities)
    text = sheet.render_text(sheet.Document("Synthetic", "", [], [section]))
    assert reason in text
    assert sum(kind == "note" and str(payload) == reason for kind, payload in section.blocks) == 1
    assert "Previously calculated mining value" not in text
