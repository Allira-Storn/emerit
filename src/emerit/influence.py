# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Read influence independently of changes to a faction's other BGS fields."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import NamedTuple, Protocol

PRECISION = 1e-6


class Reading(Protocol):
    @property
    def first(self) -> datetime: ...
    @property
    def last(self) -> datetime: ...
    @property
    def influence(self) -> float | None: ...


class Period(NamedTuple):
    first: datetime
    last: datetime
    influence: float | None


def _agreed(values: Iterable[float]) -> float | None:
    ordered = sorted(values)
    return ordered[0] if ordered and ordered[-1] - ordered[0] <= PRECISION else None


def periods(runs: Sequence[Reading]) -> list[Period]:
    """Group equal observations, preserving the last supporting time and barriers at contested instants."""
    endpoints: dict[datetime, set[float]] = defaultdict(set)
    for run in runs:
        if run.influence is not None and run.first <= run.last:
            endpoints[run.first].add(run.influence)
            endpoints[run.last].add(run.influence)
    result: list[Period] = []
    for at, values in sorted(endpoints.items()):
        value = _agreed(values)
        previous = result[-1] if result else None
        if previous is not None and (
            value == previous.influence
            or value is not None
            and previous.influence is not None
            and abs(value - previous.influence) <= PRECISION
        ):
            result[-1] = Period(previous.first, at, previous.influence)
        else:
            result.append(Period(at, at, value))
    return result


def at(runs: Sequence[Reading], moment: datetime) -> float | None:
    """Use the latest observed instant. An ambiguous endpoint needs a later reading to resolve it."""
    latest = max(
        (at for run in runs if run.first <= run.last for at in (run.first, run.last) if at <= moment),
        default=None,
    )
    if latest is None:
        return None
    return _agreed({run.influence for run in runs if latest in (run.first, run.last) and run.influence is not None})
