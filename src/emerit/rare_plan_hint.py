# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Immutable local keys for one admitted nearby-search reference."""

from dataclasses import dataclass

SourceKey = tuple[str, int, int, int]


@dataclass(frozen=True, slots=True)
class OriginHint:
    market_id: int
    commodity: str
    expected_system_address: int


@dataclass(frozen=True, slots=True)
class NearbyHint:
    source: SourceKey
    center_address: int
    center_name: str
    radius: float
    searched_at: str
    candidates: tuple[OriginHint, ...]
    reasons: tuple[str, ...]
    markets_seen: int
    markets_inspected: int
    candidate_pairs: int


@dataclass(frozen=True, slots=True)
class NearbyReference:
    center_address: int
    source: SourceKey
    epoch: int
    content_key: str | None
    hint: NearbyHint | None
