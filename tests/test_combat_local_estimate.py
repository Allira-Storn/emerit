# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Local references retain unknowns without inventing availability or yield."""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from emerit import combat
from emerit.rules import load_rules

START = datetime(2026, 1, 1, 12, tzinfo=UTC)
POWER = "Arissa Lavigny-Duval"
OTHER_POWER = "Li Yong-Rui"
ADDRESS = 2**60 + 7
ZONE = "$Warzone_Powerplay_Med:#index=1;"


def _row(seconds, event, **values):
    at = (START + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")
    return {"timestamp": at, "event": event, "payload": {"timestamp": at, "event": event, **values}}


def _loadout(seconds, *, damage=17, armed=True):
    modules = (
        [
            {
                "Slot": "LargeHardpoint1",
                "Item": "hpt_beamlaser_fixed_large",
                "Engineering": {"Modifiers": [{"Label": "DamagePerSecond", "Value": damage}]},
            }
        ]
        if armed
        else []
    )
    return _row(seconds, "Loadout", Ship="syntheticship", ShipID=41, Modules=modules)


def _snapshot(*, gain=13, extra=(), empty=False, close=True):
    events = [
        _row(-5, "LoadGame", Ship="syntheticship", ShipID=41, GameMode="Solo"),
        _loadout(-4),
        _row(
            -3,
            "Location",
            SystemAddress=ADDRESS,
            StarSystem="Synthetic Site",
            Powers=[POWER, OTHER_POWER],
            PowerplayState="Unoccupied",
        ),
        _row(-2, "Powerplay", Power=POWER, Merits=0),
        _row(0, "SupercruiseDestinationDrop", Type=ZONE),
        _row(5, "FactionKillBond", Reward=123),
    ]
    events.extend(extra)
    if gain is not None:
        events.append(_row(6, "PowerplayMerits", Power=POWER, MeritsGained=gain, TotalMerits=gain))
    if close:
        events.append(_row(30, "SupercruiseEntry"))
    if empty:
        events.extend([_row(40, "SupercruiseDestinationDrop", Type=ZONE), _row(70, "SupercruiseEntry")])
    return combat.derive(
        [{**event, "event_id": index} for index, event in enumerate(events, 1)],
        load_rules(),
        start=START,
        end=START + timedelta(seconds=120),
        now=START + timedelta(seconds=120),
        power=POWER,
    )


def _estimate(data, **kwargs):
    return combat.local_estimate(data, system_address=ADDRESS, power=POWER, **kwargs)


def _variant(data, *, team="present", value=7, seconds=90, at="2026-01-01T12:02:00Z"):
    group = deepcopy(data["groups"][0])
    group.update(team_state=team, duration_seconds=seconds, last_at=at)
    group["rates"]["passage_merits_per_hour"] = value
    identity = 100 + len(data["passages"])
    group["passage_ids"] = [identity]
    passage = deepcopy(data["passages"][0])
    passage.update(id=identity, team_state=team, end=at, observed_until=at, duration_seconds=seconds)
    data["passages"].append(passage)
    return group


def test_received_rate_with_unknown_team_and_purity_is_a_limited_estimate():
    data = _snapshot()
    strict_before = deepcopy(data["proposals"])
    result = _estimate(data)
    assert result["historical_reference"]["value"] == 1560
    assert result["current_estimate"]["value"] == 1560
    assert result["current_estimate"]["kind"] == "contextual_estimate"
    assert result["current_estimate"]["confidence"] == "limited"
    assert result["eligibility"] == "conditional"
    assert "team_state" in result["selection"]["comparison"]["unknown"]
    assert "team_state" not in result["selection"]["comparison"]["matches"]
    assert "exclusive_combat_payment_unknown" in result["reason_codes"]
    assert "weekly_exclusion_not_proven" in result["reason_codes"]
    assert result["merits"]["exclusive_combat"] is None
    assert data["proposals"] == strict_before
    assert data["proposals"][0]["rate"] is None


def test_empty_passage_remains_in_denominator_and_unknown_payment_count():
    result = _estimate(_snapshot(empty=True))
    assert result["historical_reference"]["value"] == 780
    assert result["sample"]["duration_seconds"] == 60
    assert result["sample"]["complete_count"] == 2
    assert result["sample"]["zero_reward_count"] == 1
    assert result["sample"]["payment_unknown_count"] == 1
    assert "some_payments_not_observed" in result["reason_codes"]


def test_observed_zero_is_distinct_from_unobserved_payment():
    zero = _estimate(_snapshot(gain=0))
    missing = _estimate(_snapshot(gain=None))
    assert zero["historical_reference"]["value"] == 0
    assert zero["current_estimate"]["value"] == 0
    assert zero["merits"]["has_observed_payment"] is True
    assert missing["historical_reference"]["value"] is None
    assert missing["current_estimate"]["value"] is None
    assert "payment_not_observed" in missing["reason_codes"]


def test_partial_passage_keeps_sources_but_has_no_fabricated_end_or_rate():
    result = _estimate(_snapshot(close=False))
    assert result["historical_reference"]["value"] is None
    assert result["sample"]["complete_count"] == 0
    assert result["sample"]["partial_count"] == 1
    assert result["provenance"]["complete_passage_ids"] == []
    assert result["provenance"]["end_event_ids"] == [None]
    assert result["provenance"]["events"]


def test_invalid_gain_in_selected_group_does_not_become_zero():
    data = _snapshot(extra=(_row(7, "PowerplayMerits", MeritsGained=True, TotalMerits=13),))
    result = _estimate(data)
    assert result["merits"]["reconciled"] == 13
    assert result["merits"]["unreconciled_gain_count"] == 1
    assert result["historical_reference"]["value"] is None
    assert "selected_gain_unreconciled" in result["reason_codes"]


def test_scan_competitor_is_visible_without_veto_or_causal_kill_claim():
    result = _estimate(_snapshot(extra=(_row(4, "DataScanned", Type="SyntheticScan"),)))
    assert result["current_estimate"]["value"] == 1560
    assert result["merits"]["ambiguous"] == 13
    assert "competing_payment_sources" in result["reason_codes"]
    gain = next(event for event in result["provenance"]["events"] if event["event"] == "PowerplayMerits")
    assert gain["competing_event_ids"]
    assert {event["event"] for event in gain["source_details"]} == {"FactionKillBond", "DataScanned"}
    assert "PilotRank" not in json.dumps(result)


def test_probable_weekly_exclusion_and_unattributed_gains_have_distinct_facts():
    data = _snapshot()
    group = data["groups"][0]
    group["merits"].update(reconciled=20, assignment_probable=7, unattributed=13, combat_candidate=0)
    group["rates"]["passage_merits_per_hour"] = 1560
    result = _estimate(data)
    assert result["historical_reference"]["numerator_merits"] == 13
    assert result["merits"]["weekly_exclusion_status"] == "probable_only"
    assert "probable_assignment_excluded" in result["reason_codes"]
    assert "unattributed_payments" in result["reason_codes"]
    assert result["current_estimate"]["value"] == 1560


@pytest.mark.parametrize(
    "flag",
    [
        "truncated",
        "association_truncated",
        "payload_budget_exceeded",
        "counter_truncated",
        "assignment_context_truncated",
    ],
)
def test_bounded_but_calculable_reference_is_provisional_not_suppressed(flag):
    data = _snapshot()
    data["coverage"][flag] = True
    result = _estimate(data)
    assert result["historical_reference"]["value"] == 1560
    assert result["current_estimate"]["value"] == 1560
    assert result["quality"]["provisional"] is True
    assert result["quality"][flag] is True


def test_counter_or_replay_uncertainty_is_qualified_without_changing_selected_gain():
    data = _snapshot()
    data["coverage"].update(counter_reconciliation_complete=False, retention_complete=False)
    result = _estimate(data)
    assert result["historical_reference"]["value"] == 1560
    assert {"counter_reconciliation_incomplete", "retention_replay_not_confirmed"} <= set(result["reason_codes"])


def test_received_equipment_is_descriptive_and_dps_never_scales_yield():
    data = _snapshot()
    result = _estimate(data)
    assert result["equipment"]["historical_profiles"][0]["known_nominal_dps"] == 17
    data["profiles"]["current"]["known_nominal_dps"] = 1700
    data["profiles"]["history"][0]["known_nominal_dps"] = 1700
    assert _estimate(data)["current_estimate"]["value"] == result["current_estimate"]["value"]
    assert result["equipment"]["dps_scaling_applied"] is False


def test_later_profile_is_not_projected_into_historical_equipment():
    data = _snapshot()
    later = deepcopy(data["profiles"]["current"])
    later.update(source_event_id=999, ship="later_synthetic_ship", signature="different", known_nominal_dps=700)
    data["profiles"]["history"].append(later)
    data["profiles"]["current"] = later
    result = _estimate(data)
    assert result["equipment"]["historical_profiles"][0]["source_event_id"] != 999
    assert result["equipment"]["current_profile"]["source_event_id"] == 999
    assert result["historical_reference"]["value"] == 1560
    assert result["current_estimate"]["value"] is None
    assert "build_signature" in result["selection"]["comparison"]["differences"]


def test_explicit_unarmed_profile_preserves_history_without_current_prediction():
    data = _snapshot()
    data["profiles"]["current"].update(
        weapon_count=0, known_weapon_count=0, unknown_module_slots=[], coverage_complete=True
    )
    result = _estimate(data)
    assert result["historical_reference"]["value"] == 1560
    assert result["current_estimate"]["value"] is None
    assert result["eligibility"] == "unavailable"
    assert "no_offensive_weapons" in result["reason_codes"]


def test_unknown_or_synthesis_equipment_keeps_a_conditional_reference():
    data = _snapshot()
    data["profiles"]["current"] = None
    data["context"]["equipment_state"] = "synthesis_unknown"
    result = _estimate(data)
    assert result["current_estimate"]["value"] == 1560
    assert "current_equipment_unknown" in result["reason_codes"]
    assert "synthesis_effect_not_modelled" in result["reason_codes"]


def test_selection_prefers_known_team_context_instead_of_highest_rate():
    data = _snapshot()
    data["groups"][0]["team_state"] = "absent"
    data["groups"].append(_variant(data, team="present", value=7))
    data["context"]["team_state"] = "present"
    result = _estimate(data)
    assert result["selection"]["group_indexes"] == [1]
    assert result["current_estimate"]["value"] == 7
    assert result["selection"]["alternatives"][0]["value"] == 1560
    assert result["selection"]["alternatives"][0]["omission_reason"] == "lower_selection_priority"


def test_known_different_team_leaves_historical_reference_only():
    data = _snapshot()
    data["groups"][0]["team_state"] = "present"
    data["context"]["team_state"] = "absent"
    result = _estimate(data)
    assert result["historical_reference"]["value"] == 1560
    assert result["current_estimate"]["value"] is None
    assert result["current_estimate"]["context_fit"] == "different"


def test_matching_cycle_then_recency_then_duration_are_transparent_selection_keys():
    data = _snapshot()
    older = data["groups"][0]
    data["context"]["cycle"] = "current_cycle"
    data["groups"].append(_variant(data, team="unknown", value=7))
    older["cycle"] = "current_cycle"
    assert _estimate(data)["selection"]["group_indexes"] == [0]
    data["groups"][1]["cycle"] = "current_cycle"
    assert _estimate(data)["selection"]["group_indexes"] == [1]
    data["groups"][0]["last_at"] = data["groups"][1]["last_at"]
    data["passages"][0]["end"] = data["groups"][1]["last_at"]
    older["duration_seconds"] = 1000
    assert _estimate(data)["selection"]["group_indexes"] == [0]


def test_late_partial_observation_does_not_make_older_complete_sample_the_latest():
    data = _snapshot()
    data["groups"].append(_variant(data, team="unknown", at="2026-01-01T12:01:00Z"))
    partial = deepcopy(data["passages"][0])
    partial.update(
        id=999, end=None, closed=False, partial=True, duration_seconds=None, observed_until="2026-01-01T12:02:00Z"
    )
    data["passages"].append(partial)
    data["groups"][0]["passage_ids"].append(999)
    data["groups"][0].update(partial_count=1, last_at=partial["observed_until"])
    result = _estimate(data)
    assert result["selection"]["group_indexes"] == [1]
    assert result["sample"]["last_complete_at"] == "2026-01-01T12:01:00Z"


def test_old_cycle_is_a_condition_not_an_automatic_ban_or_multiplier():
    data = _snapshot()
    data["context"]["cycle"] = "later_cycle"
    result = _estimate(data)
    assert result["current_estimate"]["value"] == 1560
    assert "confirm_cycle_stability" in result["conditions"]


def test_other_system_player_zone_cannot_make_consulted_zone_applicable():
    data = _snapshot()
    data["context"].update(
        system_address=ADDRESS + 1,
        zone_current=True,
        zone_type=ZONE,
        camp="other_camp",
        powers=[OTHER_POWER],
        power=OTHER_POWER,
    )
    result = _estimate(data)
    assert result["eligibility"] == "conditional"
    assert result["current_estimate"]["value"] == 1560
    assert result["provenance"]["site_context"]["zone_type"] is None
    assert "player_power_not_in_observed_powers" not in result["reason_codes"]


def test_local_site_proof_works_without_population_or_mining_candidate():
    data = _snapshot()
    context = {
        "system_address": ADDRESS,
        "zone_current": True,
        "zone_type": ZONE,
        "camp": "synthetic_camp",
        "power": POWER,
        "powers": [POWER, OTHER_POWER],
        "power_source": "journal",
        "population": None,
        "mining_excluded": True,
    }
    result = _estimate(data, candidate_context=context)
    assert result["eligibility"] == "applicable"
    assert result["current_estimate"]["value"] == 1560


def test_explicit_local_power_conflict_keeps_historical_rate_but_blocks_current():
    result = _estimate(_snapshot(), candidate_context={"system_address": ADDRESS, "powers": [OTHER_POWER]})
    assert result["eligibility"] == "unavailable"
    assert result["historical_reference"]["value"] == 1560
    assert result["current_estimate"]["value"] is None


@pytest.mark.parametrize(
    "changed",
    [{"kind": "operation"}, {"kind": "unclassified"}, {"system_address": ADDRESS + 1}, {"power": OTHER_POWER}],
)
def test_foreign_family_system_or_power_never_supplies_local_cz_rate(changed):
    data = _snapshot()
    data["groups"][0].update(changed)
    result = _estimate(data)
    assert result["selection"]["group_indexes"] == []
    assert result["historical_reference"]["value"] is None
    assert result["current_estimate"]["value"] is None
    assert "local_typed_cz_not_observed" in result["reason_codes"]


def test_current_operation_is_not_extrapolated_as_a_local_cz():
    result = _estimate(_snapshot(), current_context={"mode": "Operation"})
    assert result["historical_reference"]["value"] == 1560
    assert result["current_estimate"]["value"] is None
    assert "current_activity_family_mismatch" in result["reason_codes"]


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1, True])
def test_nonfinite_negative_or_boolean_rate_stays_unknown_and_json_is_finite(value):
    data = _snapshot()
    data["groups"][0]["rates"]["passage_merits_per_hour"] = value
    result = _estimate(data)
    assert result["historical_reference"]["value"] is None
    assert result["current_estimate"]["value"] is None
    json.dumps(result, allow_nan=False)


def test_empty_current_context_is_not_replaced_with_snapshot_context():
    result = _estimate(_snapshot(), current_context={})
    assert "social_mode" in result["selection"]["comparison"]["unknown"]
    assert "social_mode" not in result["selection"]["comparison"]["matches"]


def test_input_is_unchanged_output_is_detached_and_ids_are_exact():
    data = _snapshot()
    data["profiles"]["history"][0]["private_note"] = "must_not_render"
    data["ledger"][0]["private_name"] = "must_not_render_either"
    data["groups"][0]["merits"]["private_name"] = "must_not_render_either"
    before = deepcopy(data)
    result = _estimate(data)
    assert data == before
    assert result["system_address"] == ADDRESS
    assert result["computed_at"] == "2026-01-01T12:02:00Z"
    serialized = json.dumps(result, allow_nan=False)
    assert "must_not_render" not in serialized
    result["equipment"]["historical_profiles"][0]["unknown_module_slots"].append("mutation")
    result["selection"]["comparison"]["unknown"].append("mutation")
    assert data == before


def test_missing_measurements_keep_unknown_facts_and_conditions():
    result = combat.local_estimate({}, system_address=ADDRESS, power=POWER)
    assert result["eligibility"] == "unknown"
    assert result["historical_reference"]["value"] is None
    assert result["current_estimate"]["confidence"] == "unknown"
    assert result["sample"]["duration_seconds"] is None
    assert result["sample"]["complete_count"] == 0
    assert result["equipment"]["current_profile"] is None
    assert "confirm_current_typed_zone" in result["conditions"]


@pytest.mark.parametrize("address", [None, True, -1])
def test_invalid_consulted_address_cannot_supply_a_local_rate(address):
    result = combat.local_estimate(_snapshot(), system_address=address, power=POWER)
    assert result["system_address"] is None
    assert result["historical_reference"]["value"] is None
    assert result["eligibility"] == "unknown"
    assert "consulted_system_unknown" in result["reason_codes"]


def test_clock_argument_supplies_current_week_even_when_player_is_elsewhere():
    data = _snapshot()
    data["context"].update(system_address=ADDRESS + 1, cycle=None)
    data["computed_at"] = "2026-01-15T12:00:00Z"
    result = _estimate(data)
    assert result["current_estimate"]["value"] == 1560
    assert "historical_cycle_difference" in result["reason_codes"]
    assert "confirm_cycle_stability" in result["conditions"]
