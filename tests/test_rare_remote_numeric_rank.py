"""The rate selected for each offer owns the cross-offer numeric ordering."""

from itertools import permutations

import pytest

from emerit.rare_remote_forecast import ranking_key


def offer(a, b, measured, model, *, first=100, repeat=200):
    return {
        "forecast": {"merits_per_hour": measured, "rule_projection": {"merits_per_hour": model}},
        "trips": {"first_sale": {"duration_seconds": first}, "repeat": {"duration_seconds": repeat}},
        "circuit": {
            "buy_port": {"system_address": a, "market_id": a * 10},
            "base": {"system_address": b, "market_id": b * 10},
            "evidence": {"purchase_quote": {"commodity": "soontillrelics"}},
        },
    }


def test_two_origins_and_buyers_compare_numeric_rate_then_source():
    measured_zero = offer(1, 3, 0, [200, 260])
    model_80 = offer(1, 4, None, [80, 140])
    measured_100 = offer(2, 3, 100, [300, 360])
    model_100 = offer(2, 4, None, [100, 150])
    unknown = offer(5, 6, None, [])
    result = sorted([measured_zero, model_80, measured_100, model_100, unknown], key=ranking_key)
    assert result == [measured_100, model_100, model_80, measured_zero, unknown]


def test_first_sale_precedes_repeat_and_identities_are_order_independent():
    fast = offer(1, 3, 100, [], first=90, repeat=300)
    lower_identity = offer(1, 4, 100, [], first=100, repeat=100)
    higher_identity = offer(2, 3, 100, [], first=100, repeat=100)
    for order in permutations([fast, lower_identity, higher_identity]):
        assert sorted(order, key=ranking_key) == [fast, lower_identity, higher_identity]


@pytest.mark.parametrize("invalid", [True, -1, float("inf"), float("nan")])
def test_invalid_rate_never_becomes_a_known_zero(invalid):
    invalid_offer = offer(1, 3, invalid, [])
    zero_offer = offer(2, 4, 0, [])
    assert sorted([invalid_offer, zero_offer], key=ranking_key) == [zero_offer, invalid_offer]
