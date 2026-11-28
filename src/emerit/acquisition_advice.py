# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Project the already selected mining support without selecting or locating another one."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal


def _name(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _address(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def known_distance(value: Any) -> float | None:
    """Keep an established zero distinct from absent or unusable distance evidence."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) and number >= 0 else None


@dataclass(frozen=True, slots=True)
class AcquisitionMiningAdvice:
    """An immutable advice identity; its distance starts at the consulted sale target."""

    target_address: int | None
    target_name: str | None
    source_address: int | None
    source_name: str | None
    distance_ly: float | None
    source_state: str | None
    generated_at: str | None
    issue: Literal["not_indicated", "unusable", "same_address"] | None = None
    role: Literal["advice"] = field(default="advice", init=False)
    distance_origin: Literal["consulted_target"] = field(default="consulted_target", init=False)

    @property
    def copy_name(self) -> str | None:
        """Return the exact received support name, never the sale target or rendered prose."""
        same = self.target_address is not None and self.source_address == self.target_address
        return _name(self.source_name) if self.issue is None and not same else None


def project(candidate: Mapping[str, Any], *, generated_at: Any = None) -> AcquisitionMiningAdvice | None:
    """Read the acquisition owner's selected support; missing evidence stays missing."""
    if candidate.get("pp_activity") != "acquisition":
        return None
    evidence = candidate.get("evidence")
    raw = evidence.get("acquisition_source") if isinstance(evidence, Mapping) else None
    issue = None
    if raw is None or raw == {}:
        issue = "not_indicated"
    elif not isinstance(raw, Mapping):
        issue = "unusable"
    source = raw if isinstance(raw, Mapping) else {}
    target_address, source_address = _address(candidate.get("system_address")), _address(source.get("address"))
    source_name = _name(source.get("name"))
    if issue is None and source_name is None:
        issue = "not_indicated"
    if target_address is not None and source_address == target_address:
        issue = "same_address"
    return AcquisitionMiningAdvice(
        target_address,
        _name(candidate.get("system_name")),
        source_address,
        source_name,
        known_distance(source.get("distance_ly")),
        _name(source.get("state")),
        _name(generated_at),
        issue,
    )
