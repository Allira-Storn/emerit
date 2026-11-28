# SPDX-License-Identifier: GPL-3.0-or-later
"""Keep every positional calibration parameter received from D299."""

import inspect
from dataclasses import fields, replace

from emerit import score
from emerit.market_facts import MarketSaleFact

LEGACY_POSITIONAL = tuple(
    """tons_per_hour session_samples merits_coefficient merits_samples coefficient_note
    lot_tons lot_samples ship tools tools_samples loop_share loop_samples rhino
    hotspot_gain hotspot_samples hotspot_rate hotspot_rate_samples hotspot_rate_ship
    plain_rate plain_rate_samples plain_rate_ship hotspot_sessions plain_sessions
    plain_share plain_share_ships plain_presence plain_presence_samples bounty_rates
    bounty_samples bounty_rate_by_target bounty_target_samples bounty_credits_per_hour
    bounty_hour_samples bounty_speed_by_site bounty_site_samples handin_rates
    handin_samples handin_rate_by_kind handin_kind_samples handin_per_item action_yield
    donation_yield action_samples market_sales power_kill_merits power_kill_units
    power_kill_units_by_system power_kill_weight action_speed action_yield_by_system
    last_session_at last_sale_at fragments_sessions basket_ratio basket_samples
    penalties penalty_samples system_ratios system_samples stale_samples donation_rates
    donation_samples donation_ratios donation_scale donation_scale_samples loops
    market_sale_facts""".split()
)


def test_the_complete_legacy_positional_constructor_keeps_its_last_native_facts():
    defaults = score.Calibration()
    arguments = [getattr(defaults, name) for name in LEGACY_POSITIONAL]
    facts = (
        MarketSaleFact(
            17,
            "2026-09-14T20:00:00Z",
            1,
            2,
            "synthetictea",
            "Synthetic System",
            "reinforcement",
            1,
            20,
            10,
            1.0,
            0,
            None,
            None,
        ),
    )
    arguments[-1] = facts
    received = score.Calibration(*arguments, comparison_fingerprint="synthetic-role")
    assert received.market_sale_facts is facts
    assert fields(score.Calibration)[-1].name == "market_sale_facts"
    signature = inspect.signature(score.Calibration)
    positional = tuple(
        name
        for name, parameter in signature.parameters.items()
        if parameter.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    )
    assert positional == LEGACY_POSITIONAL == score.Calibration.__match_args__
    assert signature.parameters["comparison_fingerprint"].kind is inspect.Parameter.KEYWORD_ONLY
    copied = replace(received, lot_tons=3.0)
    assert copied.comparison_fingerprint == "synthetic-role" and copied.market_sale_facts is facts
    assert "comparison_fingerprint" not in copied.as_dict() and "market_sale_facts" not in copied.as_dict()
