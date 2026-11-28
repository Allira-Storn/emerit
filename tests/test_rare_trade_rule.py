# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Check the indicative rare model without admitting a measured game tariff."""

from copy import deepcopy
from dataclasses import replace

import pytest

from emerit import score
from emerit.rules import load_rules, parse_rules

SOURCE = "https://forum.stellanebula.de/viewtopic.php?start=10&t=1393"


def _data():
    """Build public, synthetic rule inputs; no player evidence is needed."""
    return {
        "score": {
            "rare_trade": {
                "basis": "profit_or_proceeds",
                "confidence": "C",
                "credits_per_merit": 1000.0,
                "source": SOURCE,
                "source_date": "2025-05-09",
                "reviewed_at": "2026-11-06",
            }
        },
        "powerplay": {
            "bonuses": {"*": {"acquisition": 0.0, "reinforcement": -0.35}},
            "ethos": {
                "multiplier": 1.5,
                "sell_rare_goods": {
                    "acquisition": ["Li Yong-Rui"],
                    "reinforcement": ["Li Yong-Rui"],
                },
                # A mining preference must not leak into the rare model.
                "sell_mined_resources": {"acquisition": ["Zemina Torval"]},
            },
        },
    }


def _estimate(rules, **overrides):
    arguments = {
        "quantity": 80,
        "purchase_price": 1800,
        "sale_price": 30_000,
        "effect": "acquisition",
        "power": "Arissa Lavigny-Duval",
        "squadron_bonus": 0.0,
    }
    arguments.update(overrides)
    return score.rare_trade_estimate(rules, **arguments)


def test_two_bases_keep_their_provenance_without_requiring_a_sale():
    """The two results are model alternatives, never guaranteed reward bounds."""
    data = _data()
    before = deepcopy(data)
    rules = parse_rules(data)
    result = _estimate(rules)
    assert result is not None
    assert result["merits"] == [2256.0, 2400.0]
    assert result["profit_credits"] == 2_256_000
    assert result["sale_proceeds"] == 2_400_000
    assert result["kind"] == "community_two_basis_model"
    assert result["confidence"] == "C"
    assert result["credits_per_merit"] == 1000
    assert result["source"] == SOURCE
    assert result["source_date"] == "2025-05-09"
    assert result["reviewed_at"] == "2026-11-06"
    assert set(result["assumptions"]) == {
        "community_rare_coefficient",
        "profit_or_proceeds_basis",
        "ethos_reference_table",
    }
    assert data == before
    assert _estimate(rules) == result


def test_model_does_not_truncate_the_gain_before_the_hourly_conversion():
    result = _estimate(parse_rules(_data()), quantity=3, purchase_price=1234, sale_price=5678)
    assert result is not None
    assert result["merits"] == pytest.approx([13.332, 17.034])


@pytest.mark.parametrize(
    ("purchase_price", "sale_price", "expected"),
    [(1500, 1000, [0.0, 80.0]), (1000, 1000, [0.0, 80.0]), (0, 1000, [80.0, 80.0])],
    ids=["loss", "break-even", "known-free-purchase"],
)
def test_loss_and_zero_cost_remain_explicit_model_inputs(purchase_price, sale_price, expected):
    result = _estimate(parse_rules(_data()), purchase_price=purchase_price, sale_price=sale_price)
    assert result is not None
    assert result["merits"] == expected


def test_unknown_squadron_bonus_is_not_reported_as_a_known_zero():
    rules = parse_rules(_data())
    known = _estimate(rules, squadron_bonus=0)
    unknown = _estimate(rules, squadron_bonus=None)
    assert known is not None and unknown is not None
    assert known["merits"] == unknown["merits"] == [2256.0, 2400.0]
    assert known["squadron_bonus_known"] is True
    assert unknown["squadron_bonus_known"] is False
    assert known["squadron_factor"] == unknown["squadron_factor"] == 1
    assert "squadron_bonus_not_included" not in known["assumptions"]
    assert "squadron_bonus_not_included" in unknown["assumptions"]


@pytest.mark.parametrize(
    ("effect", "power", "bonus", "expected", "factors"),
    [
        ("acquisition", "Arissa Lavigny-Duval", 0, [2256, 2400], (1, 1, 1)),
        ("acquisition", "Zemina Torval", 0, [2256, 2400], (1, 1, 1)),
        ("acquisition", "Li Yong-Rui", 0, [3384, 3600], (1, 1.5, 1)),
        ("acquisition", "Li Yong-Rui", 0.1, [3722.4, 3960], (1, 1.5, 1.1)),
        ("reinforcement", "Arissa Lavigny-Duval", 0, [1466.4, 1560], (0.65, 1, 1)),
        ("reinforcement", "Li Yong-Rui", 0.1, [2419.56, 2574], (0.65, 1.5, 1.1)),
    ],
)
def test_effect_and_rare_ethos_apply_once_with_explicit_defence_limits(effect, power, bonus, expected, factors):
    result = _estimate(parse_rules(_data()), effect=effect, power=power, squadron_bonus=bonus)
    assert result is not None
    assert result["merits"] == pytest.approx(expected)
    assert (result["effect_factor"], result["ethos_factor"], result["squadron_factor"]) == factors
    assert ("variable_defence_modifiers_not_included" in result["assumptions"]) is (effect == "reinforcement")


def test_rare_coefficient_is_configurable_and_independent_of_mining_tariffs():
    data = _data()
    original = parse_rules(data)
    data["score"].update(merits_formula="linear", merits_coefficient=98765, merits_rounding=100)
    data["score"]["rare_trade"]["credits_per_merit"] = 2000
    changed = parse_rules(data)
    assert _estimate(original)["merits"] == [2256, 2400]
    assert _estimate(changed)["merits"] == [1128, 1200]


@pytest.mark.parametrize("field", ["purchase_price", "sale_price", "squadron_bonus"])
@pytest.mark.parametrize("bad", [True, -1, float("nan"), float("inf"), "1000", 10**400])
def test_non_numeric_or_unrepresentable_inputs_do_not_escape_as_a_rate(field, bad):
    assert _estimate(parse_rules(_data()), **{field: bad}) is None


@pytest.mark.parametrize("field", ["purchase_price", "sale_price"])
def test_missing_quote_is_not_a_free_purchase_or_a_zero_sale(field):
    assert _estimate(parse_rules(_data()), **{field: None}) is None


@pytest.mark.parametrize("quantity", [None, True, 0, -1, 1.5, "80", 10**400])
def test_quantity_must_be_positive_integral_and_numerically_usable(quantity):
    assert _estimate(parse_rules(_data()), quantity=quantity) is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"sale_price": 0},
        {"effect": "undermining"},
        {"effect": ""},
        {"effect": None},
        {"power": ""},
        {"power": None},
        {"power": 42},
        {"sale_price": 1e308},
        {"squadron_bonus": 1e308},
    ],
)
def test_unsupported_contexts_and_overflow_leave_the_model_unavailable(overrides):
    assert _estimate(parse_rules(_data()), **overrides) is None


def test_missing_rule_has_no_implicit_fallback_to_the_mining_coefficient():
    rules = parse_rules({"score": {"merits_formula": "linear", "merits_coefficient": 1.0}})
    assert rules.score.rare_trade is None
    assert _estimate(rules) is None
    configured = parse_rules(_data())
    assert _estimate(replace(configured, score=replace(configured.score, rare_trade=None))) is None


@pytest.mark.parametrize("section", [{}, [], "profit_or_proceeds"])
def test_present_but_invalid_rule_is_rejected(section):
    with pytest.raises(ValueError):
        parse_rules({"score": {"rare_trade": section}})


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("basis", "profit"),
        ("confidence", "A"),
        ("credits_per_merit", 0),
        ("credits_per_merit", -1),
        ("credits_per_merit", True),
        ("credits_per_merit", float("nan")),
        ("credits_per_merit", float("inf")),
        ("credits_per_merit", "1000"),
        ("credits_per_merit", 10**400),
        ("source", "http://example.org/rule"),
        ("source", ""),
        ("source_date", "2025-02-30"),
        ("source_date", "20250509"),
        ("reviewed_at", None),
        ("reviewed_at", "not-a-date"),
    ],
)
def test_rule_configuration_requires_explicit_finite_and_dated_evidence(field, bad):
    data = _data()
    data["score"]["rare_trade"][field] = bad
    with pytest.raises(ValueError):
        parse_rules(data)


def test_bundled_rule_records_the_community_model_without_the_unverified_anchor():
    rule = load_rules().score.rare_trade
    assert rule is not None
    assert rule.credits_per_merit == 1000
    assert rule.source == SOURCE
    assert rule.source_date == "2025-05-09"
    assert rule.reviewed_at == "2026-11-06"
