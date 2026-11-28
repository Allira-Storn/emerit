# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Estimate first-sale and repeat effort for an admitted synthetic rare route."""

from copy import deepcopy

import pytest

from emerit import rare_forecast
from tests.test_rare_forecast import evidence


def _inputs():
    facts, selected, plan = evidence()
    offer = plan["planning_offers"][0]
    offer["origin"]["coordinates"] = (0.0, 0.0, 0.0)
    return facts, selected, plan


@pytest.mark.parametrize(
    ("departure", "jumps", "seconds"),
    [
        ({"system_address": 3, "coordinates": (27, 36, 0), "outbound_load_matches": True}, [1, 3], 840),
        ({"system_address": 1}, [0, 3], 780),
        ({"system_address": 2, "outbound_load_matches": True}, [3, 3], 960),
        ({"system_address": 3, "coordinates": (0, 0, 0), "outbound_load_matches": True}, [1, 3], 840),
    ],
    ids=("three_systems", "at_origin", "at_sale_base_without_coordinates", "distinct_coincident_coordinates"),
)
def test_first_sale_and_repeat_share_effort_without_confusing_addresses(departure, jumps, seconds):
    facts, selected, plan = _inputs()
    circuit = next(rare_forecast._planning_circuits(plan, selected))
    original = deepcopy((facts, selected, circuit, departure))

    trips = rare_forecast.estimate_trip_times(facts, selected, circuit, departure=departure)
    first, repeat = trips["first_sale"], trips["repeat"]
    assert first["status"] == repeat["status"] == "conditional"
    assert first["duration_seconds"] == seconds
    assert first["timing"]["jumps"] == jumps
    assert first["timing"]["stop_seconds"] == 300
    if departure["system_address"] == 1:
        assert first["timing"]["ranges_ly"][0] is None
        assert first["timing"]["range_bases"][0] == "same_system"
    if departure["system_address"] == 2:
        assert first == repeat and first["timing"] is not repeat["timing"]
    legacy = rare_forecast.estimate(facts, selected, plan)
    assert repeat["duration_seconds"] == legacy["duration_seconds"] == 960
    assert repeat["timing"] == legacy["timing"]
    assert "merits" not in first and "merits_per_hour" not in first
    assert (facts, selected, circuit, departure) == original


@pytest.mark.parametrize(
    ("departure", "reason"),
    [
        (None, "departure_unknown"),
        ({"system_address": True, "system_name": "Source"}, "departure_unknown"),
        ({"system_address": 2, "outbound_load_matches": False}, "departure_load_unqualified"),
        ({"system_address": 2, "outbound_load_matches": 1}, "departure_load_unqualified"),
        ({"system_address": 3, "coordinates": (45, 0, 0)}, "departure_load_unqualified"),
        ({"system_address": 3, "outbound_load_matches": True}, "departure_coordinates_unknown"),
        (
            {"system_address": 3, "coordinates": (45, float("inf"), 0), "outbound_load_matches": True},
            "departure_coordinates_unknown",
        ),
    ],
)
def test_unqualified_departure_does_not_remove_the_admitted_repeat(departure, reason):
    facts, selected, plan = _inputs()
    circuit = next(rare_forecast._planning_circuits(plan, selected))

    trips = rare_forecast.estimate_trip_times(facts, selected, circuit, departure=departure)
    assert trips["first_sale"] == {"status": "unavailable", "duration_seconds": None, "reasons": [reason]}
    assert trips["repeat"]["duration_seconds"] == 960


def test_distinct_outbound_and_laden_ranges_use_only_compatible_timing():
    facts, selected, plan = _inputs()
    plan["planning_offers"][0].update(range_empty_ly=100, range_laden_ly=30)
    facts["travel_timing"] = {
        "configurations": [
            {"loadout_event_id": 7, "jump_seconds": 90, "jump_sample_count": 3},
            {"loadout_event_id": 55, "jump_seconds": 25, "jump_sample_count": 1},
        ],
        "acquisitions": [
            {"loadout_event_id": 7, "market_id": 10, "commodity": "soontillrelics", "seconds": 90},
            {"loadout_event_id": 7, "market_id": 99, "commodity": "soontillrelics", "seconds": 15},
        ],
    }
    circuit = next(rare_forecast._planning_circuits(plan, selected))
    departure = {"system_address": 3, "coordinates": (90, 0, 0), "outbound_load_matches": True}

    trips = rare_forecast.estimate_trip_times(facts, selected, circuit, departure=departure)
    first, repeat = trips["first_sale"], trips["repeat"]
    assert (first["duration_seconds"], repeat["duration_seconds"]) == (1140, 1230)
    assert first["timing"]["jumps"] == [1, 4] and repeat["timing"]["jumps"] == [2, 4]
    assert first["timing"]["ranges_ly"] == [100, 30]
    assert first["timing"]["range_bases"] == ["declared", "declared"]
    assert first["timing"]["jump_basis"] == "received"
    assert first["timing"]["purchase_handling_seconds"] == 90


def test_origin_departure_can_be_estimated_without_the_repeat_outbound_range():
    facts, selected, plan = _inputs()
    selected.pop("maximum_jump_range")
    plan["planning_offers"][0]["range_laden_ly"] = 30
    circuit = next(rare_forecast._planning_circuits(plan, selected))

    trips = rare_forecast.estimate_trip_times(facts, selected, circuit, departure={"system_address": 1})
    assert trips["first_sale"]["timing"]["jumps"] == [0, 4]
    assert trips["first_sale"]["duration_seconds"] == 840
    assert trips["repeat"]["reasons"] == ["trip_geometry_unavailable"]
    assert trips["repeat"]["duration_seconds"] is None


def test_invalid_buy_and_sale_identity_cannot_create_either_trip():
    facts, selected, plan = _inputs()
    circuit = next(rare_forecast._planning_circuits(plan, selected))
    circuit["base"]["system_address"] = circuit["buy_port"]["system_address"]

    trips = rare_forecast.estimate_trip_times(facts, selected, circuit, departure={"system_address": 1})
    for trip in trips.values():
        assert trip["status"] == "unavailable"
        assert trip["duration_seconds"] is None
        assert trip["reasons"] == ["admitted_rare_route_missing"]
