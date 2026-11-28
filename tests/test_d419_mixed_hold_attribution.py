# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
from emerit import mixed_hold
from emerit.rules import load_rules


class NoUnattributedReads:
    def execute(self, *args, **kwargs):
        raise AssertionError("Unattributed timestamp ranges must not be read")


def test_ring_observations_are_unknown_without_event_session_attribution():
    assert mixed_hold.ring_asteroids(NoUnattributedReads(), 42, "Synthetic Ring") is None


def test_candidate_does_not_calculate_mixed_advice_from_timestamp_ranges(monkeypatch):
    candidate = {
        "best_method": "laser",
        "best_commodity": "bromellite",
        "best_station": "Synthetic station",
        "system_address": 42,
        "evidence": {
            "mining_capacity": 128,
            "alternatives": [
                {
                    "usable": True,
                    "commodity": "bromellite",
                    "station": "Synthetic station",
                    "site": "Ring",
                    "site_class": "icy",
                    "method": "laser",
                    "merits_per_ton": 64.0,
                }
            ],
        },
    }

    def no_calculation(*args, **kwargs):
        raise AssertionError("Unknown observations must not reach the estimator")

    monkeypatch.setattr(mixed_hold, "advise", no_calculation)
    assert mixed_hold.for_candidate(NoUnattributedReads(), candidate, load_rules()) is None


def test_standalone_adviser_remains_available_for_an_explicit_qualified_sample():
    sample = [{"bromellite": 12.0} for _ in range(38)]
    result = mixed_hold.advise(sample, {"bromellite": 64.0}, "Ring", "icy", load_rules(), 128)
    assert result is not None
    assert result.asteroids == 38
    assert result.best.commodities == ("bromellite",)
    assert result.best.merits_per_hour > 0
