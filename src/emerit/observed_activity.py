# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded immutable receipts of admitted actions, independent of advice and I/O."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

MAX_BYTES = 64 * 1024
MAX_TIES = 4
ACTION_EVENTS = frozenset(
    {
        "MiningRefined",
        "ProspectedAsteroid",
        "LaunchDrone",
        "MarketBuy",
        "ColonisationContribution",
        "MarketSell",
        "Bounty",
        "ShipTargeted",
        "DataScanned",
        "HoloscreenHacked",
        "CommitCrime",
        "PowerplayDeliver",
        "SellExplorationData",
        "MultiSellExplorationData",
        "SellOrganicData",
        "SearchAndRescue",
        "MissionCompleted",
        "RedeemVoucher",
        "FactionKillBond",
        "CapShipBond",
        "CommunityGoalReward",
    }
)
JOURNAL_ACTIONS = frozenset(
    {
        "MissionCompleted",
        "RedeemVoucher",
        "FactionKillBond",
        "CapShipBond",
        "CommunityGoalReward",
    }
)


def integer(value: Any) -> int | None:
    """A received zero is known; coercions and unreasonable integers are not."""
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 2**63 else None


def number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        result = float(value)
    except OverflowError:
        return None
    return result if math.isfinite(result) and result >= 0 else None


def text(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return value if len(value.encode("utf-8")) <= 512 else None
    except UnicodeError:
        return None


def moment(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(UTC) if parsed.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def payload(raw: Any, event: str, at: str, now: datetime, future: timedelta) -> dict[str, Any] | None:
    """Qualify only the new receipt; never change the native producer's validation."""
    when = moment(at)
    if when is None or when > now + future or not isinstance(raw, str):
        return None
    try:
        if len(raw.encode("utf-8")) > MAX_BYTES:
            return None
        value = json.loads(raw)
    except (ValueError, RecursionError, UnicodeError):
        return None
    if not isinstance(value, dict) or value.get("event") != event or value.get("timestamp") != at:
        return None
    return value


@dataclass(frozen=True, slots=True)
class Source:
    """A native SQL reference or a tracker-local identity; only explicit order resolves ties."""

    scope: str
    identity: int
    order: tuple[int, ...] | None = None

    def __post_init__(self) -> None:
        if text(self.scope) is None or integer(self.identity) is None:
            raise ValueError("invalid activity source")
        if self.order is not None and (
            not isinstance(self.order, tuple)
            or not 1 <= len(self.order) <= 4
            or any(integer(value) is None for value in self.order)
        ):
            raise ValueError("invalid activity source order")


@dataclass(frozen=True, slots=True)
class Context:
    visit: int = 0
    address: int | None = None
    system: str | None = None
    ship: str | None = None
    ship_id: int | None = None
    configuration: Source | None = None
    configuration_at: datetime | None = None
    capacity: int | None = None
    mode: str | None = None
    active: bool | None = None
    at: datetime | None = None


@dataclass(frozen=True, slots=True)
class Cargo:
    count: int | None = None
    contents: tuple[tuple[str, int], ...] | None = None
    at: datetime | None = None
    ship: str | None = None
    ship_id: int | None = None
    configuration: Source | None = None


@dataclass(frozen=True, slots=True)
class Action:
    event: str
    at: datetime
    source: Source
    context: Context
    admission: str
    kind: str | None = None
    commodity: str | None = None
    quantity: int | None = None
    credits: float | None = None
    market_id: int | None = None


@dataclass(frozen=True, slots=True)
class Session:
    """The owner's technical session is separate from the last individual action."""

    started_at: datetime
    ended_at: datetime | None
    last_action_at: datetime | None
    open: bool
    address: int | None
    vehicle: str | None
    end_reason: str | None


@dataclass(frozen=True, slots=True)
class Snapshot:
    revision: int = 0
    context: Context = Context()
    cargo: Cargo = Cargo()
    actions: tuple[Action, ...] = ()
    complete: bool = True
    session: Session | None = None

    def current(self, address: int | None) -> bool:
        """A receipt is current only in its received visit and configuration."""
        return bool(
            len(self.actions) == 1
            and self.context.active is True
            and self.context.address == address
            and self.context.configuration is not None
            and self.context.ship is not None
            and self.actions[0].context.visit == self.context.visit
            and self.actions[0].context.configuration == self.context.configuration
            and (self.actions[0].context.ship, self.actions[0].context.ship_id)
            == (self.context.ship, self.context.ship_id)
        )

    @property
    def cargo_current(self) -> bool:
        return bool(
            self.context.active is True
            and self.context.configuration is not None
            and (self.context.ship is not None or self.context.ship_id is not None)
            and self.cargo.configuration == self.context.configuration
            and (self.cargo.ship, self.cargo.ship_id) == (self.context.ship, self.context.ship_id)
        )


def matching_actions(received: Snapshot, address: int | None, *, allow_unlocated: bool = False) -> tuple[Action, ...]:
    """Select received actions for a target without resolving its missing location."""
    return tuple(
        action
        for action in received.actions
        if action.context.address == address
        or (allow_unlocated and action.context.address is None and action.context.mode is not None)
    )


def receive_context(
    previous: Snapshot,
    event: str,
    data: dict[str, Any],
    at: datetime,
    address: int | None,
    system: str | None,
    source: Source,
) -> Snapshot:
    """Receive explicit anchors, never infer a continuous activity from them."""
    old = previous.context
    if old.at is not None and at < old.at:
        return previous
    new = old
    if event in {"LoadGame", "ShipyardSwap", "ShipyardNew", "ShipyardBuy"}:
        new = Context(
            visit=old.visit + 1,
            ship=text(data.get("Ship") or data.get("ShipType")),
            ship_id=integer(data.get("ShipID")),
            mode=text(data.get("GameMode")),
            at=at,
        )
    elif event in {"Location", "FSDJump", "CarrierJump"}:
        new = replace(old, visit=old.visit + 1, address=integer(address), system=text(system), active=True, at=at)
    elif event == "Loadout":
        ship, ship_id = text(data.get("Ship")), integer(data.get("ShipID"))
        matching = (
            ship_id == old.ship_id
            if ship_id is not None and old.ship_id is not None
            else (old.ship is None or ship is not None and old.ship.casefold() == ship.casefold())
        )
        new = replace(
            old,
            ship=ship,
            ship_id=ship_id,
            configuration=source,
            configuration_at=at,
            capacity=integer(data.get("CargoCapacity")),
            at=at,
            visit=old.visit if matching else old.visit + 1,
            address=old.address if matching else None,
            system=old.system if matching else None,
            active=old.active if matching else None,
        )
    elif event in {"Shutdown", "Died"}:
        new = replace(old, visit=old.visit + 1, active=False, configuration=None, capacity=None, at=at)
    elif event == "GameModeChange":
        mode = text(data.get("GameMode") or data.get("Mode"))
        new = replace(old, visit=old.visit + 1, mode=mode, address=None, system=None, active=None, at=at)
    elif event == "Synthesis":
        new = replace(old, configuration=None, capacity=None, at=at)
    if new == old:
        return previous
    return replace(previous, context=new, revision=previous.revision + 1)


def receive_cargo(
    previous: Snapshot,
    count: Any,
    contents: Any,
    at: datetime | None,
    *,
    ordered: bool = True,
    inventory: bool = True,
) -> Snapshot:
    """Copy the existing cargo owner's bounded receipt, not a mining-history total."""
    if at is None or (previous.cargo.at is not None and at < previous.cargo.at):
        return previous
    entries = None
    if isinstance(contents, dict):
        accepted = tuple(
            (key, value) for key, value in contents.items() if text(key) is not None and integer(value) is not None
        )
        if len(accepted) == len(contents) and len(json.dumps(accepted).encode()) <= MAX_BYTES:
            entries = tuple(sorted(accepted))
    context = previous.context
    if context.configuration_at is not None and at < context.configuration_at:
        return previous
    configuration = context.configuration
    if not inventory and previous.cargo.configuration != configuration:
        configuration = None
    if not ordered and context.configuration_at is not None and at <= context.configuration_at:
        configuration = None
    cargo = Cargo(integer(count), entries, at, context.ship, context.ship_id, configuration)
    if cargo == previous.cargo:
        return previous
    return replace(previous, cargo=cargo, revision=previous.revision + 1)


def receive_action(previous: Snapshot, action: Action) -> Snapshot:
    """Keep the latest dated action, with bounded ambiguity rather than invented priority."""
    existing = previous.actions
    if existing and action.at < existing[0].at:
        return previous
    if not existing or action.at > existing[0].at:
        return replace(previous, actions=(action,), revision=previous.revision + 1)
    if all(
        item.source.order is not None and action.source.order is not None and item.source.scope == action.source.scope
        for item in existing
    ):
        orders = [item.source.order for item in (*existing, action)]
        if len(set(orders)) == len(orders):
            latest = max((*existing, action), key=lambda item: item.source.order)
            return replace(previous, actions=(latest,), revision=previous.revision + 1)
        previous = replace(previous, complete=False)
    if len(existing) >= MAX_TIES:
        return replace(previous, complete=False, revision=previous.revision + 1)
    return replace(previous, actions=(*existing, action), revision=previous.revision + 1)
