# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Exercise exact-ship advice with synthetic complete cycles and combat passages."""

from copy import deepcopy

import pytest

from emerit import activity_scenario_present, rare_local, ship_activity_estimates
from emerit.rules import load_rules
from tests.test_activity_scenarios import packet
from tests.test_combat_local_estimate import ADDRESS as CZ_ADDRESS
from tests.test_combat_local_estimate import _estimate, _snapshot
from tests.test_rare_local import ADDRESS, POWER, conditions, derive, route


def selection(data, *, ids=(2,), current=True, capacity=40):
    loadout = data[0][1]
    payload = {"event": "Loadout", **loadout["payload"], "CargoCapacity": capacity}
    return {
        "selected": {
            "status": "received",
            "payload": payload,
            "ship": {"name": "Synthetic Hauler"},
            "selection_key": ("synthetic-dataset", "scope", 17, "acquired"),
            "loadout_ref": {"event_id": 2},
            "at": loadout["timestamp"],
            "capacity": capacity,
            "maximum_jump_range": 25,
            "is_current": current,
            "admissible_loadout_ids": ids,
            "weapon_profile": {},
        },
    }


def test_received_complete_rare_cycle_is_automatic_without_hypothesis_or_scaling():
    events = route()
    native = derive(events, current=conditions())
    received = selection(events)
    original = deepcopy(native)
    adjusted = ship_activity_estimates.selected_references(
        [native], received, load_rules(), system_address=ADDRESS, power=POWER
    )
    candidate = {"pp_activity": "reinforcement", "controlling_power": POWER, "powerplay_state": "Fortified"}
    result = ship_activity_estimates.automatic_evaluations(
        packet(candidate=candidate, local=adjusted), adjusted, received
    )
    rare = result[0]
    assert rare["scenario"] is None
    assert rare["automatic"]["merits_per_hour"] == 960
    assert rare["automatic"]["quantity"] == 20
    assert rare["automatic"]["duration_seconds"] == 750
    assert native == original
    bigger = selection(events, capacity=400)
    bigger_adjusted = ship_activity_estimates.selected_references(
        [native], bigger, load_rules(), system_address=ADDRESS, power=POWER
    )
    assert bigger_adjusted[0]["proposal"]["merits_per_hour"] is None
    assert "ship_context_changed" in bigger_adjusted[0]["proposal"]["reasons"]


@pytest.mark.parametrize("ids", [(), (999,), (True,)])
def test_unadmitted_reference_never_borrows_a_rare_rate(ids):
    events = route()
    native = derive(events, current=conditions())
    result = rare_local.project_for_ship(native, selection(events, ids=ids)["selected"])
    assert result["proposal"]["merits_per_hour"] is None
    assert result["groups"][0]["observed_merits_per_hour"] == 960


def test_remote_hull_does_not_receive_current_cargo_or_fake_empty_hold():
    events = route()
    native = derive(events, current=conditions(hold_known=True, cargo_count=18, hold={"rare_alpha": 18}))
    received = selection(events, current=False)
    adjusted = ship_activity_estimates.selected_references(
        [native], received, load_rules(), system_address=ADDRESS, power=POWER
    )
    result = ship_activity_estimates.automatic_evaluations(packet(), adjusted, received)
    cargo = result[0]["conditions"]["cargo"]
    assert cargo == {"capacity": 40, "occupied": None, "free": None}
    assert adjusted[0]["current"]["hold_known"] is False
    assert adjusted[0]["current"]["cargo_count"] is None


def test_a_selected_ship_cannot_borrow_identical_armaments_from_another_owner():
    data = _snapshot()
    native = _estimate(data)
    native["detail_data"] = data
    current = data["profiles"]["current"]
    received = {
        "selected": {
            "status": "received",
            "weapon_profile": current,
            "payload": {"Ship": "syntheticship", "ShipID": 41},
            "admissible_loadout_ids": [999],
        }
    }
    original = deepcopy(data)
    projected = ship_activity_estimates.selected_references(
        [native], received, load_rules(), system_address=CZ_ADDRESS, power=POWER
    )[0]
    assert projected["current_estimate"]["value"] is None
    assert data == original
    received["selected"]["admissible_loadout_ids"] = [current["source_event_id"]]
    same = ship_activity_estimates.selected_references(
        [native], received, load_rules(), system_address=CZ_ADDRESS, power=POWER
    )[0]
    assert same["current_estimate"]["value"] == native["current_estimate"]["value"]
    assert same["historical_reference"] == native["historical_reference"]
    assert same["sample"] == native["sample"]


@pytest.mark.parametrize("status,ids", [("unknown", []), ("received", [999])])
@pytest.mark.parametrize("gain", [15, 0, None])
def test_unadmitted_combat_keeps_its_dated_history_without_a_current_rate(status, ids, gain):
    data = _snapshot(gain=gain)
    native = _estimate(data)
    native["detail_data"] = data
    original = deepcopy(native)
    received = {
        "selected": {
            "status": status,
            "weapon_profile": data["profiles"]["current"],
            "payload": {"Ship": "syntheticship", "ShipID": 41},
            "admissible_loadout_ids": ids,
        }
    }
    projected = ship_activity_estimates.selected_references(
        [native], received, load_rules(), system_address=CZ_ADDRESS, power=POWER
    )[0]
    assert projected["historical_reference"] == original["historical_reference"]
    assert projected["sample"] == original["sample"]
    assert projected["current_estimate"]["value"] is None
    assert (
        ship_activity_estimates.automatic_evaluations(packet(), [projected], received)[1]["automatic"][
            "merits_per_hour"
        ]
        is None
    )
    assert projected["historical_reference"] is not native["historical_reference"]
    assert projected["sample"] is not native["sample"]
    assert projected["detail_data"] == original["detail_data"]
    projected["detail_data"]["context"].clear()
    projected["detail_data"]["profiles"]["history"].clear()
    assert native == original


def test_no_history_produces_three_automatic_capability_evaluations_without_dialog():
    received = selection(route())
    received["selected"]["weapon_profile"] = {
        "weapon_count": 2,
        "coverage_complete": True,
        "total_nominal_dps": 17.5,
        "known_nominal_dps": 17.5,
    }
    result = ship_activity_estimates.automatic_evaluations(packet(), [], received)
    assert len(result) == 3
    for item in result:
        assert item["automatic"]["merits_per_hour"] is None
        assert item["scenario"] is None
        value, source, why = activity_scenario_present.summary(item)
        if item["activity_key"] == "sell_rare_goods":
            assert value == "Aucune proposition actuelle"
            assert source.startswith("Évaluation des conditions")
            assert "éligibilité" in why
        else:
            assert value == "Cadence inconnue"
            assert source.startswith("Estimation automatique")
            assert "Synthetic Hauler" in why
    assert "17,5" in activity_scenario_present.summary(result[1])[2]
    assert "cadence d'élimination" in activity_scenario_present.summary(result[1])[2]


@pytest.mark.parametrize("rate", [0, 120])
def test_known_zero_and_unknown_remain_distinct_and_dps_never_scales_rates(rate):
    received = selection(route())
    native = [{"activity_key": "powerplay_cz", "current_estimate": {"value": rate}}]
    received["selected"]["weapon_profile"] = {"weapon_count": 1, "total_nominal_dps": 999999}
    result = ship_activity_estimates.automatic_evaluations(packet(), native, received)
    assert result[1]["automatic"]["merits_per_hour"] == rate
    assert result[2]["automatic"]["merits_per_hour"] is None


def test_unavailable_explicit_choice_revokes_current_rate_without_rebinding():
    received = selection(route())
    received["selected"]["status"] = "sold"
    result = ship_activity_estimates.automatic_evaluations(
        packet(),
        [{"activity_key": "sell_rare_goods", "proposal": {"merits_per_hour": 960}}],
        received,
    )
    assert result[0]["automatic"]["merits_per_hour"] is None
    assert "selected_ship_unavailable" in result[0]["conditions"]["reason_codes"]
