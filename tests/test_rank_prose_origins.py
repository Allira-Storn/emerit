# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""A missing departure keeps its explanation under structured composition."""

from datetime import UTC, datetime

import pytest

from emerit import loops, score
from emerit import rank_prose as prose
from emerit.rules import load_rules


@pytest.mark.parametrize("effect", ["acquisition", "reinforcement", "undermining"])
def test_native_origin_absence_remains_an_explanation(effect):
    rules = load_rules()
    assert rules.loops.origins[effect]
    target = loops.Target(loops.Place(17, "Opaque Target", (1, 2, 3)), effect)
    ctx = loops.LoopContext(
        None,
        power="Arissa Lavigny-Duval",
        own=(),
        capacity=None,
        required_pad="L",
        max_age_hours=24,
        now=datetime(2026, 10, 10, 9, tzinfo=UTC),
    )
    public, _ = loops._transport_line(target, ctx, rules, score.Calibration(), "opaque label")
    with prose.structured():
        structured, _ = loops._transport_line(target, ctx, rules, score.Calibration(), "opaque label")
    assert prose.render(structured.detail, prose.canonical("fr")) == public.detail
