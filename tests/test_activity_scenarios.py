# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Verify conditional evaluation and private arithmetic, never a reward tariff."""

from __future__ import annotations

from copy import deepcopy

import pytest

from emerit import activity_scenario_present, activity_scenarios, local_activity_present, sheet
from emerit.app import local_activities, present
from emerit.rules import load_rules
from tests.test_here_screen import _bounty, _candidate

AT = "2026-10-11T10:00:00+00:00"
CONTEXT = (100, "Synthetic Power", ("Synthetic Power", 100, "Synthetic Ship", 1, True, 0, ()))


def packet(*, candidate=None, local=None):
    return activity_scenarios.evaluation_packet(
        local or [], candidate=candidate or {}, rules=load_rules(), at=AT, context=CONTEXT
    )


def evaluation(family="sell_rare_goods", *, cargo=None, blockers=()):
    return {
        "activity_key": family,
        "computed_at": AT,
        "context": CONTEXT,
        "conditions": {
            "status": "blocked" if blockers else "verify",
            "blockers": list(blockers),
            "reason_codes": list(blockers),
            "cargo": cargo,
            **({"rare_eligibility": "eligible"} if family == "sell_rare_goods" else {}),
        },
        "scenario": None,
    }


def calculate(family="sell_rare_goods", *, quantity=20, gain=90, seconds=900, facts=None):
    return activity_scenarios.calculate(
        family,
        quantity=quantity,
        assumed_gain=gain,
        total_seconds=seconds,
        evaluation=facts or evaluation(family),
        entered_at=AT,
    )


def test_no_history_has_three_distinct_condition_evaluations_without_tariff():
    result = packet()
    assert [item["activity_key"] for item in result] == list(activity_scenarios.FAMILIES)
    for item in result:
        assert item["conditions"]["status"] == "verify"
        assert item["scenario"] is None
        assert item["conditions"]["reason_codes"]
        figure, source, decision = activity_scenario_present.summary(item)
        assert figure == (
            "Aucune proposition actuelle" if item["activity_key"] == "sell_rare_goods" else "Gain à définir"
        )
        assert source.startswith("Évaluation des conditions")
        assert (
            decision.startswith("L'éligibilité")
            if item["activity_key"] == "sell_rare_goods"
            else decision.startswith("À vérifier")
        )
        assert "pas encore mesuré" not in decision.casefold()


def test_rare_gain_is_the_whole_lot_and_total_time_not_scaled_by_cargo():
    result = calculate()
    assert result["assumed_lot_merits"] == 90
    assert result["effort_per_hour"] == 80
    assert result["arithmetic_merits_per_hour"] == 360
    assert result["proposed_merits_per_hour"] == 360
    assert result["kind"] == "private_hypothesis" and result["gain_basis"] == "lot"
    bigger = calculate(quantity=40)
    assert bigger["arithmetic_merits_per_hour"] == 360


@pytest.mark.parametrize("family", ["powerplay_cz", "power_kills"])
def test_combat_hypothesis_is_not_a_dps_or_team_reward_multiplier(family):
    facts = evaluation(family)
    facts["irrelevant_dps"] = 10000
    facts["team_size"] = 4
    result = calculate(family, quantity=10, gain=7, seconds=1000, facts=facts)
    assert result["assumed_lot_merits"] == 70
    assert result["proposed_merits_per_hour"] == 252
    assert result["gain_basis"] == "action"
    assert result["activity_key"] == family


@pytest.mark.parametrize("family", activity_scenarios.FAMILIES)
def test_zero_gain_is_received_while_unknown_gain_preserves_effort(family):
    unknown = calculate(family, gain=None)
    zero = calculate(family, gain=0)
    assert unknown["arithmetic_merits_per_hour"] is None
    assert unknown["effort_per_hour"] == 80
    assert unknown["missing"] == ["assumed_gain"]
    assert zero["arithmetic_merits_per_hour"] == 0
    assert zero["missing"] == []
    assert "Scénario : ≈ 0 mérites/h" == activity_scenario_present.summary({**evaluation(family), "scenario": zero})[0]


@pytest.mark.parametrize(
    "key,value,error",
    [
        ("quantity", True, "quantity"),
        ("quantity", 1.5, "quantity"),
        ("quantity", -1, "quantity"),
        ("gain", False, "assumed_gain"),
        ("gain", 1.5, "assumed_gain"),
        ("gain", -1, "assumed_gain"),
        ("seconds", 0, "total_seconds"),
        ("seconds", -1, "total_seconds"),
        ("seconds", True, "total_seconds"),
        ("seconds", float("nan"), "total_seconds"),
        ("seconds", float("inf"), "total_seconds"),
        ("seconds", "1", "total_seconds"),
    ],
)
def test_invalid_numbers_do_not_become_unknown_or_zero(key, value, error):
    with pytest.raises(ValueError, match=error):
        calculate(**{key: value})


def test_zero_quantity_cannot_have_positive_gain_and_overflow_is_explicit():
    with pytest.raises(ValueError, match="zero_quantity_gain"):
        calculate(quantity=0)
    assert calculate(quantity=0, gain=0)["effort_per_hour"] == 0
    with pytest.raises(ValueError, match="numeric_result_unrepresentable"):
        calculate("power_kills", quantity=10**400, gain=10**400)


def test_missing_time_never_assumes_zero_travel_or_emits_an_hourly_rate():
    result = calculate(seconds=None)
    assert result["total_seconds"] is None
    assert result["effort_per_hour"] is None and result["proposed_merits_per_hour"] is None
    assert result["assumed_lot_merits"] == 90


@pytest.mark.parametrize(
    "current,expected",
    [
        ({}, {"capacity": None, "occupied": None, "free": None}),
        ({"cargo_capacity": 0, "hold_known": True, "cargo_count": 0}, {"capacity": 0, "occupied": 0, "free": 0}),
        ({"cargo_capacity": 20, "hold_known": True, "cargo_count": 15}, {"capacity": 20, "occupied": 15, "free": 5}),
        (
            {"cargo_capacity": True, "hold_known": True, "cargo_count": False},
            {"capacity": None, "occupied": None, "free": None},
        ),
        (
            {"cargo_capacity": 20, "hold_known": False, "cargo_count": 0},
            {"capacity": 20, "occupied": None, "free": None},
        ),
        ({"cargo_capacity": 20, "hold_known": True, "cargo_count": 21}, {"capacity": 20, "occupied": 21, "free": None}),
    ],
)
def test_capacity_occupied_free_and_zero_are_independent(current, expected):
    assert activity_scenarios.cargo_space(current) == expected


@pytest.mark.parametrize("quantity,reason", [(21, "lot_exceeds_capacity"), (10, "lot_exceeds_free_space")])
def test_material_incompatibility_retains_arithmetic_without_a_current_proposal(quantity, reason):
    result = calculate(quantity=quantity, facts=evaluation(cargo={"capacity": 20, "occupied": 15, "free": 5}))
    assert result["conditions"]["status"] == "blocked"
    assert reason in result["conditions"]["blockers"]
    assert result["arithmetic_merits_per_hour"] == 360
    assert result["proposed_merits_per_hour"] is None


def test_zero_population_is_a_context_to_verify_not_an_absence_of_mobile_agents_or_cz():
    candidate = _candidate(population=0)
    native = {
        "activity_key": "powerplay_cz",
        "eligibility": "applicable",
        "conditions": [],
        "equipment": {"current_profile": {"coverage_complete": True, "weapon_count": 2}},
    }
    result = packet(candidate=candidate, local=[native])
    assert result[1]["conditions"]["status"] == "possible"
    assert result[2]["conditions"]["status"] == "verify"
    assert "agents_no_population" in result[2]["conditions"]["reason_codes"]
    assert "agents_no_population" not in result[2]["conditions"]["blockers"]


def test_current_native_weapons_contradiction_blocks_both_combat_families():
    native = {
        "activity_key": "powerplay_cz",
        "equipment": {"current_profile": {"coverage_complete": True, "weapon_count": 0, "unknown_module_slots": []}},
    }
    result = packet(candidate=_candidate(), local=[native])
    assert all(item["conditions"]["status"] == "blocked" for item in result[1:])
    partial = deepcopy(native)
    partial["equipment"]["current_profile"]["coverage_complete"] = False
    assert all(item["conditions"]["status"] == "verify" for item in packet(candidate=_candidate(), local=[partial])[1:])


def test_known_rare_rule_contradiction_is_not_downgraded_by_hypotheses():
    native = {"activity_key": "sell_rare_goods", "eligibility": {"status": "blocked", "reasons": ["effect_ineligible"]}}
    item = packet(local=[native])[0]
    result = calculate(facts=item)
    assert result["conditions"]["status"] == "blocked"
    assert result["proposed_merits_per_hour"] is None
    assert result["arithmetic_merits_per_hour"] == 360


def test_a_historical_equipment_difference_is_not_a_current_ship_veto():
    native = {
        "activity_key": "powerplay_cz",
        "eligibility": "conditional",
        "conditions": ["confirm_observed_context", "confirm_current_typed_zone"],
        "reason_codes": ["known_context_difference"],
    }
    item = packet(local=[native])[1]
    assert item["conditions"]["status"] == "verify"
    assert "known_context_difference" not in item["conditions"]["blockers"]


def test_calculation_and_memory_copy_inputs_and_bound_families():
    memory = activity_scenarios.ScenarioMemory()
    memory.invalidate(CONTEXT)
    evaluated = packet(
        candidate={"pp_activity": "reinforcement", "controlling_power": "Arissa Lavigny-Duval"},
        local=[{"activity_key": "sell_rare_goods", "eligibility": {"effect_eligibility": "eligible"}}],
    )
    for family, facts in zip(activity_scenarios.FAMILIES, evaluated, strict=True):
        before = deepcopy(facts)
        result = calculate(family, facts=facts)
        assert facts == before
        assert memory.admit(result)
        result["assumed_gain"] = 999
    overlay = memory.overlay(evaluated)
    assert len(overlay) == 3
    assert all(item["scenario"]["assumed_gain"] == 90 for item in overlay)
    overlay[0]["scenario"]["assumed_gain"] = 1
    assert memory.overlay(evaluated)[0]["scenario"]["assumed_gain"] == 90


def test_changed_rare_eligibility_discards_stale_scenario_without_reactivating_it():
    native = {"activity_key": "sell_rare_goods", "eligibility": {"effect_eligibility": "eligible"}}
    original = packet(
        candidate={"pp_activity": "reinforcement", "controlling_power": "Arissa Lavigny-Duval"}, local=[native]
    )
    memory = activity_scenarios.ScenarioMemory()
    memory.invalidate(CONTEXT)
    assert memory.admit(calculate(facts=original[0]))
    assert memory.overlay(original)[0]["scenario"] is not None
    changed = deepcopy(original)
    changed[0]["conditions"].update(rare_eligibility="ineligible", status="blocked", blockers=["effect_ineligible"])
    assert memory.overlay(changed)[0]["scenario"] is None
    assert memory.overlay(original)[0]["scenario"] is None


@pytest.mark.parametrize(
    "context",
    [
        None,
        (101, *CONTEXT[1:]),
        (100, "Another power", CONTEXT[2]),
        (100, CONTEXT[1], (*CONTEXT[2][:3], 2, *CONTEXT[2][4:])),
    ],
)
def test_context_change_erases_old_results_and_return_does_not_reactivate_them(context):
    memory = activity_scenarios.ScenarioMemory()
    memory.invalidate(CONTEXT)
    assert memory.admit(calculate())
    memory.invalidate(context)
    assert not memory.admit(calculate())
    memory.invalidate(CONTEXT)
    assert all(item["scenario"] is None for item in memory.overlay(packet()))


def test_incompatible_family_and_operation_never_enter_system_memory():
    memory = activity_scenarios.ScenarioMemory()
    memory.invalidate(CONTEXT)
    assert not memory.admit({**calculate(), "activity_key": "combat_operations"})
    with pytest.raises(ValueError, match="family"):
        calculate("combat_operations")
    with pytest.raises(ValueError, match="family"):
        calculate("power_kills", facts=evaluation("powerplay_cz"))


def test_three_local_rows_leave_nine_legacy_rows_and_sort_values_exact():
    candidate = _candidate(**_bounty())
    candidate["activity_scores"] = [
        {"key": f"synthetic_{i}", "label": f"Synthetic {i}", "merits_per_hour": i * 100, "detail": "Synthetic"}
        for i in range(9)
    ]
    candidate["chosen_activities"] = ["synthetic_2", "synthetic_8"]
    before = deepcopy(candidate)
    old = present.activities_section(candidate)
    new = present.activities_section(candidate, evaluations=packet(candidate=candidate))
    old_table = next(value for kind, value in old.blocks if kind == "table")
    tables = [value for kind, value in new.blocks if kind == "table"]
    assert len(tables[0].rows) == 3
    assert tables[1] == old_table
    assert candidate == before


def test_packet_absence_preserves_native_d292_rows_and_legacy_present_path():
    native = [
        {"activity_key": "sell_rare_goods", "groups": [], "proposal": {}},
        {"activity_key": "powerplay_cz", "sample": {"complete_count": 1}, "historical_reference": {"value": 0}},
    ]
    assert local_activity_present.rows(native) == local_activity_present.rows(native, evaluations=[])
    assert len(local_activity_present.rows(native)) == 2
    assert local_activity_present.rows(native)[1][1] == "≈ 0"


def test_native_reference_and_scenario_never_add_or_merge_their_rates():
    native = [
        {"activity_key": "sell_rare_goods", "groups": [], "proposal": {}},
        {"activity_key": "powerplay_cz", "sample": {}, "historical_reference": {"value": 0}},
    ]
    evaluations = packet(local=native)
    evaluations[1]["scenario"] = calculate("powerplay_cz", quantity=10, gain=7, seconds=1000, facts=evaluations[1])
    rows = local_activity_present.rows(native, evaluations=evaluations)
    assert rows[1][1] == "Scénario : ≈ 252 mérites/h · Repère personnel : ≈ 0 mérites/h"
    assert "Repère historique" in rows[1][3]
    assert "252" not in str(native)


def test_native_todo_anchor_counts_hypotheses_and_exposes_exact_duration():
    evaluations = packet()
    evaluations[0]["scenario"] = calculate(facts=evaluations[0])
    doc = present.synthesis({"local_activity_evaluations": evaluations}, None, load_rules())
    facet = present.here_facets({"synthesis": doc})["todo"]
    rendered = present.facet_html(facet, "todo")
    assert 'href="#activities:scenarios"' in rendered
    assert 'name="activities:scenarios"' in rendered
    assert "3 évaluations" in sheet.render_text(facet)
    assert "1 hypothèse saisie" in sheet.render_text(facet)
    assert "90 mérites" in sheet.render_text(facet)
    assert "retour, achat" in sheet.render_text(facet)


def test_evaluation_adapter_has_no_reader_and_uses_the_captured_moment():
    from datetime import UTC, datetime

    moment = datetime(2026, 10, 11, 10, tzinfo=UTC)
    state = {
        "system_address": 100,
        "ship": "Synthetic Ship",
        "activity_context_revision": 1,
        "hold_known": True,
        "cargo_count": 0,
        "hold": {},
    }
    result = local_activities.evaluations(
        [], load_rules(), now=moment, power="Synthetic Power", system_address=100, current=state, candidate={}
    )
    assert all(item["computed_at"] == AT and item["context"] == CONTEXT for item in result)
    assert all(item["scenario"] is None for item in result)


@pytest.mark.parametrize("count", [False, None])
def test_absent_or_boolean_weapon_count_is_unknown_not_an_unarmed_ship(count):
    native = {
        "activity_key": "powerplay_cz",
        "eligibility": "applicable",
        "equipment": {
            "current_profile": {"coverage_complete": True, "weapon_count": count, "unknown_module_slots": []}
        },
    }
    result = packet(candidate=_candidate(), local=[native])
    assert all(item["conditions"]["status"] == "verify" for item in result[1:])
    assert all("no_offensive_weapons" not in item["conditions"]["blockers"] for item in result[1:])


def test_unknown_requested_power_and_operation_context_are_not_current_proposals():
    native = {
        "activity_key": "powerplay_cz",
        "eligibility": "applicable",
        "reason_codes": ["requested_power_unknown"],
        "equipment": {"current_profile": {"coverage_complete": True, "weapon_count": 2}},
        "detail_data": {"context": {"mode": "Operation"}},
    }
    result = packet(candidate=_candidate(), local=[native])
    assert "requested_power_unknown" in result[1]["conditions"]["reason_codes"]
    assert result[1]["conditions"]["status"] == "verify"
    assert result[2]["conditions"]["status"] == "blocked"
    assert "current_activity_family_mismatch" in result[2]["conditions"]["blockers"]


def test_current_site_conditions_are_part_of_a_scenario_admission_identity():
    old = packet(candidate=_candidate())[2]
    scenario = calculate("power_kills", facts=old)
    changed = packet(candidate=_candidate(pp_activity="reinforcement"))[2]
    assert old["context"] == changed["context"]
    assert scenario["evaluation_identity"] != changed["conditions"]


def test_incompatible_scenario_does_not_promote_the_old_current_estimate():
    native = [
        {"activity_key": "sell_rare_goods", "groups": [], "proposal": {}},
        {
            "activity_key": "powerplay_cz",
            "sample": {},
            "historical_reference": {"value": 0},
            "current_estimate": {"value": 999},
        },
    ]
    evaluations = packet(local=native)
    evaluations[1]["conditions"]["status"] = "blocked"
    evaluations[1]["conditions"]["blockers"] = ["no_offensive_weapons"]
    evaluations[1]["scenario"] = calculate("powerplay_cz", facts=evaluations[1])
    row = local_activity_present.rows(native, evaluations=evaluations)[1]
    assert "999" not in row[1]
    assert row[1] == "Aucune proposition actuelle · Repère personnel : ≈ 0 mérites/h"
    assert "Repère historique" in row[3]
    assert "Estimation conditionnelle" not in row[3]
    assert native[1]["current_estimate"]["value"] == 999
