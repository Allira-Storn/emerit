# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Pure geometric travel arithmetic shared by activity estimates.

These are planning assumptions, not routes or game-mechanic constants. Native
measurements and declared ranges may replace them without changing the formula.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


def positive(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        return float(value) if math.isfinite(value) and value > 0 else None
    except OverflowError:
        return None


@dataclass(frozen=True)
class TravelAssumptions:
    """Overridable simulation parameters, never labelled as observations."""

    jump_seconds: float = 60.0
    stop_seconds: float = 300.0

    def __post_init__(self) -> None:
        if positive(self.jump_seconds) is None or positive(self.stop_seconds) is None:
            raise ValueError("Planning times must be finite and positive")


def geometric_jumps(distance: float, reach: float, *, minimum: int = 1) -> int | None:
    """Return a lower geometric count, without claiming a routable jump chain."""
    if isinstance(distance, bool) or not isinstance(distance, int | float):
        return None
    try:
        if not math.isfinite(distance) or distance < 0 or positive(reach) is None:
            return None
        ratio = distance / reach
        return max(minimum, math.ceil(ratio - 1e-9)) if math.isfinite(ratio) else None
    except OverflowError:
        return None


def duration(jumps: int, jump_seconds: float, stops: tuple[float, ...]) -> float | None:
    """Add travel and stop effort once; each stop includes its handling time."""
    if type(jumps) is not int or jumps < 0 or positive(jump_seconds) is None:
        return None
    if not stops or any(type(value) not in (int, float) or value < 0 or not math.isfinite(value) for value in stops):
        return None
    try:
        return positive(jumps * jump_seconds + sum(stops))
    except OverflowError:
        return None
