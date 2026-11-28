# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Structures de données échangées entre normalisation, tailer, écoute EDDN et stockage."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class EventRow:
    """Un événement de journal retenu, prêt à être inséré."""

    line_no: int
    byte_offset: int
    timestamp: str
    event: str
    system_address: int | None
    star_system: str | None
    market_id: int | None
    body_id: int | None
    payload: str
    commander_scope: str | None = None
    fleet_ship_id: int | None = None


@dataclass(slots=True)
class MarketItem:
    commodity: str
    sell_price: int | None
    buy_price: int | None
    demand: int | None
    supply: int | None
    demand_bracket: int | None = None
    supply_bracket: int | None = None
    mean_price: int | None = None


@dataclass(slots=True)
class PPObservation:
    system_address: int
    star_system: str | None
    observed_at: str
    gateway_at: str | None
    source: str
    event: str
    controlling_power: str | None
    powerplay_state: str | None
    powers: list[str] = field(default_factory=list)
    control_progress: float | None = None
    reinforcement: int | None = None
    undermining: int | None = None
    conflict_progress: list[dict[str, Any]] | None = None
    cycle_id: int = 0

    def identity(self) -> tuple[str | None, str | None, tuple[str, ...]]:
        """Ce qui définit un changement d'état : contrôleur, état, puissances présentes."""
        return (self.controlling_power, self.powerplay_state, tuple(sorted(self.powers)))


@dataclass(frozen=True, slots=True)
class ArchiveSampleNeighbors:
    """Whether the adjacent dated groups in these files agree with this Powerplay identity and cycle."""

    before: tuple[str, bool] | None
    after: tuple[str, bool] | None
    conflict: bool


@dataclass(slots=True)
class StationSighting:
    market_id: int
    system_address: int | None
    star_system: str | None
    station_name: str
    station_type: str | None
    landing_pads: dict[str, int] | None
    dist_from_star_ls: float | None
    station_economy: str | None
    services: list[str] | None
    is_carrier: bool
    is_stronghold_carrier: bool
    seen_at: str
    source: str
    max_pad: str | None = None
    body_name: str | None = None  # corps d'une station posée sur une planète, quand la source le dit
    # faction qui contrôle la station : ses prix suivent l'état BGS de CETTE faction, pas celui du système
    controlling_faction: str | None = None


@dataclass(slots=True)
class SignalSighting:
    system_address: int
    star_system: str | None
    signal_name: str
    signal_type: str | None
    is_station: bool | None
    signal_class: str
    seen_at: str
    source: str
    threat_level: int | None = None
    spawning_power: str | None = None
    opposing_power: str | None = None


@dataclass(slots=True)
class MarketSnapshot:
    market_id: int
    station_name: str | None
    star_system: str | None
    station_type: str | None
    captured_at: str
    file_mtime: str | None
    sha256: str
    item_count: int
    payload_zlib: bytes
    trigger: str
