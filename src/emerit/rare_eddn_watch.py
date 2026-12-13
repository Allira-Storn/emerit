# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded, in-memory dependencies and reservations for rare EDDN evidence.

Registry operations are deliberately lock-free: the Engine must hold the same
lock that guards source generations and action admission when calling them.
This module never reads SQLite, a clock, configuration, or network data.
"""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass, fields
from typing import Any

from emerit.rare_pp_impact import _capture_operations as _capture_pp_operations
from emerit.rare_pp_impact import _identities as _pp_identities
from emerit.records import MarketItem, PPObservation, SignalSighting, StationSighting
from emerit.storage import repo

MAX_RECEIPT_MARKETS = 512
MAX_RECEIPT_SYSTEMS = 512
MAX_UNION_MARKETS = 8192
MAX_UNION_SYSTEMS = 8192
MAX_SCOPE_MARKETS = 64
MAX_SCOPE_SYSTEMS = 64
MAX_RESERVATIONS = 2048
MAX_OVERFLOW_RESERVATIONS = 2048
MAX_BATCH_OPERATIONS = 64
MAX_BATCH_NODES = 8192
MAX_BATCH_TEXT_BYTES = 131_072
MAX_BATCH_TEXT_ITEM = 8192
MAX_BATCH_DEPTH = 8
MAX_MARKET_FIELD_BYTES = 256
MAX_SELLER_SYMBOLS = 512


def _seller_symbols(values: frozenset[str]) -> bool:
    return (
        type(values) is frozenset
        and len(values) <= MAX_SELLER_SYMBOLS
        and all(type(value) is str and 0 < len(value) <= 256 for value in values)
    )


def _ids(value: Any, limit: int) -> frozenset[int] | None:
    """Receive only already bounded, strictly positive integer identities."""
    if type(value) not in (tuple, list, frozenset, set) or len(value) > limit:
        return None
    if any(type(item) is not int or item <= 0 for item in value):
        return None
    return frozenset(value)


@dataclass(frozen=True, slots=True)
class Dependencies:
    """One immutable source-read receipt; incomplete means global watch."""

    markets: frozenset[int]
    systems: frozenset[int]
    complete: bool
    target_system: int | None = None
    seller_symbols: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if (
            type(self.markets) is not frozenset
            or type(self.systems) is not frozenset
            or _ids(self.markets, MAX_RECEIPT_MARKETS) is None
            or _ids(self.systems, MAX_RECEIPT_SYSTEMS) is None
            or type(self.complete) is not bool
            or not _seller_symbols(self.seller_symbols)
            or (self.target_system is not None and (type(self.target_system) is not int or self.target_system <= 0))
            or (self.complete and (self.target_system is None or self.target_system not in self.systems))
        ):
            raise ValueError("Invalid rare dependency receipt")


class DependencyRecorder:
    """Collect one result locally; only explicit completion seals its scope."""

    def __init__(self) -> None:
        self._markets: set[int] = set()
        self._systems: set[int] = set()
        self._seller_symbols: frozenset[str] = frozenset()
        self._invalid = False
        self._sealed = False
        self._target_system: int | None = None

    def _record(self, value: Any, items: set[int], limit: int) -> None:
        if self._sealed or type(value) is not int or value <= 0:
            self._invalid = True
        elif value not in items and len(items) >= limit:
            self._invalid = True
        else:
            items.add(value)

    def market(self, value: Any) -> None:
        self._record(value, self._markets, MAX_RECEIPT_MARKETS)

    def system(self, value: Any) -> None:
        self._record(value, self._systems, MAX_RECEIPT_SYSTEMS)

    def sellers(self, symbols: frozenset[str]) -> None:
        """A new sale offer for one of these commodities can come from any port."""
        if self._sealed or not _seller_symbols(symbols) or not _seller_symbols(self._seller_symbols | symbols):
            self._invalid = True
        else:
            self._seller_symbols |= symbols

    def target_system(self, value: Any) -> None:
        if (
            self._sealed
            or type(value) is not int
            or value <= 0
            or (self._target_system is not None and self._target_system != value)
        ):
            self._invalid = True
            return
        self._target_system = value
        self.system(value)

    def incomplete(self) -> None:
        self._invalid = True

    def complete(self) -> None:
        if self._target_system is None:
            self._invalid = True
        self._sealed = True

    def freeze(self) -> Dependencies:
        return Dependencies(
            frozenset(self._markets),
            frozenset(self._systems),
            self._sealed and not self._invalid,
            self._target_system,
            self._seller_symbols,
        )


@dataclass(frozen=True, slots=True)
class Scope:
    """Keys a pending operation can affect, or an explicitly unknown scope."""

    markets: frozenset[int]
    systems: frozenset[int]
    unknown: bool
    seller_symbols: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if (
            type(self.markets) is not frozenset
            or type(self.systems) is not frozenset
            or _ids(self.markets, MAX_SCOPE_MARKETS) is None
            or _ids(self.systems, MAX_SCOPE_SYSTEMS) is None
            or type(self.unknown) is not bool
            or not _seller_symbols(self.seller_symbols)
            or (not self.unknown and not self.markets and not self.systems)
        ):
            raise ValueError("Invalid rare mutation scope")

    @classmethod
    def receive(
        cls,
        markets: Any = (),
        systems: Any = (),
        *,
        unknown: bool = False,
        seller_symbols: frozenset[str] = frozenset(),
    ) -> Scope:
        left = _ids(markets, MAX_SCOPE_MARKETS)
        right = _ids(systems, MAX_SCOPE_SYSTEMS)
        if (
            type(unknown) is not bool
            or unknown
            or left is None
            or right is None
            or (not left and not right)
            or not _seller_symbols(seller_symbols)
        ):
            return cls(frozenset(), frozenset(), True)
        return cls(left, right, False, seller_symbols)


class _UnknownBatch(ValueError):
    pass


class _CloneBudget:
    def __init__(self) -> None:
        self.nodes = 0
        self.text_bytes = 0

    def clone(self, value: Any, depth: int = 0) -> Any:
        self.nodes += 1
        if self.nodes > MAX_BATCH_NODES or depth > MAX_BATCH_DEPTH:
            raise _UnknownBatch("Batch clone limit")
        kind = type(value)
        if value is None or kind in (int, bool):
            return value
        if kind is float:
            if not math.isfinite(value):
                raise _UnknownBatch("Non-finite batch value")
            return value
        if kind is str:
            size = len(value.encode("utf-8"))
            self.text_bytes += size
            if size > MAX_BATCH_TEXT_ITEM or self.text_bytes > MAX_BATCH_TEXT_BYTES:
                raise _UnknownBatch("Batch text limit")
            return value
        if kind in (tuple, list, frozenset):
            result = [self.clone(item, depth + 1) for item in value]
            return tuple(result) if kind is tuple else frozenset(result) if kind is frozenset else result
        if kind is dict:
            if any(type(key) is not str for key in value):
                raise _UnknownBatch("Unknown dictionary key")
            return {self.clone(key, depth + 1): self.clone(item, depth + 1) for key, item in value.items()}
        if kind in (MarketItem, PPObservation, StationSighting, SignalSighting):
            return kind(**{field.name: self.clone(getattr(value, field.name), depth + 1) for field in fields(value)})
        raise _UnknownBatch("Unknown batch value")


def _clone_operations(ops: Any) -> tuple[tuple[Any, tuple[Any, ...]], ...]:
    if type(ops) not in (tuple, list) or not 0 < len(ops) <= MAX_BATCH_OPERATIONS:
        raise _UnknownBatch("Unknown batch")
    budget = _CloneBudget()
    result = []
    for op in ops:
        if type(op) not in (tuple, list) or len(op) != 2 or not callable(op[0]) or type(op[1]) not in (tuple, list):
            raise _UnknownBatch("Unknown operation")
        result.append((op[0], tuple(budget.clone(value) for value in op[1])))
    return tuple(result)


_NEUTRAL_OPERATIONS = frozenset(
    {
        repo.upsert_signal_sighting,
        # None of these operations writes to a rare commodity, station or system projection.
        repo.upsert_body,
        repo.upsert_body_mining_locations,
        repo.upsert_body_rings,
        repo.upsert_ring_signals,
    }
)

_SYSTEM_OPERATIONS = {
    repo.upsert_system: (6, 7),
    repo.set_system_faction: (6, 7, 8),
    repo.set_system_details: (6,),
    repo.set_system_security: (3,),
    repo.set_system_government: (3,),
    repo.set_system_factions: (4, 5, 6),
    repo.record_faction_history: (6, 7),
}
_MARKET_OPERATIONS = {
    repo.upsert_market: (6,),
    repo.record_market_observations: (6,),
    repo.record_public_market_observations: (6, 7),
    repo.set_station_status: (3,),
    repo.set_station_faction: (4, 5),
}


def _positive(value: Any) -> int:
    if type(value) is not int or value <= 0:
        raise _UnknownBatch("Unknown identity")
    return value


def _batch_scope(ops: tuple[tuple[Any, tuple[Any, ...]], ...]) -> Scope | None:
    markets: set[int] = set()
    systems: set[int] = set()
    seller_symbols: set[str] = set()
    pp_count = 0
    try:
        for fn, args in ops:
            if fn in _NEUTRAL_OPERATIONS:
                continue
            if fn in _SYSTEM_OPERATIONS:
                if len(args) not in _SYSTEM_OPERATIONS[fn]:
                    raise _UnknownBatch("Unknown system arguments")
                systems.add(_positive(args[0]))
            elif fn is repo.record_pp_observation:
                if len(args) not in (1, 2) or type(args[0]) is not PPObservation:
                    raise _UnknownBatch("Unknown Powerplay observation")
                pp_count += 1
                if pp_count > 1:
                    raise _UnknownBatch("Multiple Powerplay observations")
                systems.add(_positive(args[0].system_address))
            elif fn is repo.upsert_station:
                if len(args) != 1 or type(args[0]) is not StationSighting:
                    raise _UnknownBatch("Unknown station sighting")
                markets.add(_positive(args[0].market_id))
                systems.add(_positive(args[0].system_address))
            elif fn is repo.set_station_body:
                if len(args) != 6:
                    raise _UnknownBatch("Unknown station body arguments")
                markets.add(_positive(args[0]))
                systems.add(_positive(args[1]))
            elif fn in _MARKET_OPERATIONS:
                if len(args) not in _MARKET_OPERATIONS[fn]:
                    raise _UnknownBatch("Unknown market arguments")
                markets.add(_positive(args[0]))
                if fn in (repo.record_market_observations, repo.record_public_market_observations):
                    for item in args[4]:
                        if type(item) is not MarketItem:
                            raise _UnknownBatch("Unknown commodity")
                        if item.buy_price is not None and item.buy_price > 0:
                            seller_symbols.add(item.commodity)
            else:
                raise _UnknownBatch("Unrecognised EDDN operation")
    except (IndexError, TypeError, ValueError):
        return Scope.receive(unknown=True)
    if not markets and not systems:
        return None  # Positive proof: only operations known not to alter rare inputs.
    return Scope.receive(markets=markets, systems=systems, seller_symbols=frozenset(seller_symbols))


class CommodityImpact:
    """One non-reusable Writer proof; unknown never becomes a no-op."""

    def __init__(self, market_id: int) -> None:
        self.market_id = market_id
        self._claimed = False
        self._finished = False
        self._unchanged = False
        self._eligible = True

    def claim(self) -> bool:
        if self._claimed or self._finished:
            self._eligible = False
            return False
        self._claimed = True
        return True

    @property
    def unchanged(self) -> bool:
        return self._eligible and self._claimed and self._finished and self._unchanged


@dataclass(frozen=True, slots=True)
class PreparedBatch:
    """Original operations or a bounded independent clone, with their scope."""

    ops: Any
    scope: Scope | None
    commodity_impact: CommodityImpact | None


def prepare_batch(ops: Any) -> PreparedBatch:
    """Clone bounded inputs; unsupported input falls back to global guarding."""
    try:
        if type(ops) in (tuple, list) and any(
            type(op) in (tuple, list) and len(op) == 2 and op[0] is repo.record_pp_observation for op in ops
        ):
            # Use the same strict grammar and budgets as the Writer's PP proof.
            # A station without its system cannot establish the spatial scope.
            received = _capture_pp_operations(ops)
            systems, markets = _pp_identities(received)
            for fn, args in received:
                if fn is repo.upsert_station:
                    _positive(args[0].system_address)
            return PreparedBatch(received, Scope.receive(markets=markets, systems=systems), None)
        received = _clone_operations(ops)
        scope = _batch_scope(received)
        impact = None
        if (
            len(received) == 2
            and received[0][0] is repo.upsert_market
            and received[1][0] in {repo.record_market_observations, repo.record_public_market_observations}
        ):
            first, second = received[0][1], received[1][1]
            if (
                len(first) == 6
                and len(second) in _MARKET_OPERATIONS[received[1][0]]
                and _positive(first[0]) == _positive(second[0])
            ):
                impact = CommodityImpact(first[0])
        return PreparedBatch(received, scope, impact)
    except Exception:  # noqa: BLE001 - an unclassifiable batch still needs its original write
        return PreparedBatch(ops, Scope.receive(unknown=True), None)


def _market_projection(conn: sqlite3.Connection, market_id: int) -> tuple[Any, ...]:
    """Bound the exact market identity fields used by rare readers."""
    rows = conn.execute(
        "SELECT CASE WHEN system_name IS NULL OR (typeof(system_name)='text'"
        " AND length(CAST(system_name AS BLOB))<=?) THEN system_name END,"
        " (system_name IS NULL OR (typeof(system_name)='text' AND length(CAST(system_name AS BLOB))<=?)),"
        " CASE WHEN station_name IS NULL OR (typeof(station_name)='text'"
        " AND length(CAST(station_name AS BLOB))<=?) THEN station_name END,"
        " (station_name IS NULL OR (typeof(station_name)='text' AND length(CAST(station_name AS BLOB))<=?)),"
        " CASE WHEN is_carrier IS NULL OR typeof(is_carrier)='integer' THEN is_carrier END,"
        " (is_carrier IS NULL OR typeof(is_carrier)='integer')"
        " FROM markets WHERE market_id=? LIMIT 2",
        (MAX_MARKET_FIELD_BYTES,) * 4 + (market_id,),
    ).fetchall()
    if len(rows) > 1:
        raise _UnknownBatch("Conflicting market identity")
    if not rows:
        return ("absent",)
    row = rows[0]
    if row[1] != 1 or row[3] != 1 or row[5] != 1:
        raise _UnknownBatch("Invalid market identity")
    return ("received", row[0], row[2], row[4])


def apply_batch(conn: sqlite3.Connection, batch: PreparedBatch) -> None:
    """Apply the cloned original operations once in Writer's transaction."""
    if not conn.in_transaction:
        raise RuntimeError("Rare EDDN proof requires the existing Writer transaction")
    impact = batch.commodity_impact
    before = None
    if impact is not None:
        try:
            before = _market_projection(conn, impact.market_id)
        except Exception:  # noqa: BLE001 - inability to classify must not suppress the business write
            pass
    inserted = None
    for fn, args in batch.ops:
        result = repo.apply_owned_op(conn, fn, args)
        if impact is not None and fn in {repo.record_market_observations, repo.record_public_market_observations}:
            if type(result) is tuple and len(result) == 2 and all(type(n) is int and n >= 0 for n in result):
                inserted = result[0]
    if impact is not None:
        try:
            after = _market_projection(conn, impact.market_id) if before is not None else None
            impact._unchanged = before is not None and before == after and inserted == 0
        except Exception:  # noqa: BLE001 - a failed proof remains conservative
            impact._unchanged = False
        impact._finished = True


class Reservation:
    """Opaque identity; decision state remains exclusively in the registry."""

    __slots__ = ()


@dataclass(slots=True)
class _Pending:
    scope: Scope
    promoted: bool


class ReservationCapacityExceeded(RuntimeError):
    """The owner must close rare admission when all tracking is full."""


class Registry:
    """Track a bounded generation union and queued/in-flight reservations.

    The owner must pair every promotion/terminal with its existing admission
    counters and hold its external lock for the entire transition.
    """

    def __init__(
        self,
        *,
        max_markets: int = MAX_UNION_MARKETS,
        max_systems: int = MAX_UNION_SYSTEMS,
        max_reservations: int = MAX_RESERVATIONS,
        max_overflow_reservations: int = MAX_OVERFLOW_RESERVATIONS,
    ) -> None:
        if any(
            type(value) is not int or value <= 0
            for value in (max_markets, max_systems, max_reservations, max_overflow_reservations)
        ):
            raise ValueError("Registry bounds must be positive")
        self._market_limit = max_markets
        self._system_limit = max_systems
        self._reservation_limit = max_reservations
        self._overflow_limit = max_overflow_reservations
        self._markets: set[int] = set()
        self._systems: set[int] = set()
        self._global = False
        self._seller_symbols: set[str] = set()
        self._pending: dict[Reservation, _Pending] = {}
        self._overflow: set[Reservation] = set()

    @property
    def global_watch(self) -> bool:
        return self._global

    @property
    def overflow_count(self) -> int:
        return len(self._overflow)

    def _matches(self, scope: Scope) -> bool:
        return (
            self._global
            or scope.unknown
            or not self._markets.isdisjoint(scope.markets)
            or not self._systems.isdisjoint(scope.systems)
            or not self._seller_symbols.isdisjoint(scope.seller_symbols)
        )

    def reserve(self, scope: Any) -> tuple[Reservation, bool, bool]:
        """Return an opaque ticket, its initial promotion, and overflow status."""
        # Copy and revalidate the fields; a later mutation of a caller's object
        # must not change which operation this registry has reserved.
        try:
            received_scope = (
                Scope.receive(scope.markets, scope.systems, unknown=scope.unknown, seller_symbols=scope.seller_symbols)
                if type(scope) is Scope
                else Scope.receive(unknown=True)
            )
        except (AttributeError, TypeError, ValueError):
            received_scope = Scope.receive(unknown=True)
        overflow = len(self._pending) >= self._reservation_limit
        if overflow and len(self._overflow) >= self._overflow_limit:
            raise ReservationCapacityExceeded("Rare EDDN reservation capacity exhausted")
        promoted = overflow or self._matches(received_scope)
        ticket = Reservation()
        if overflow:
            self._overflow.add(ticket)
        else:
            self._pending[ticket] = _Pending(received_scope, promoted)
        return ticket, promoted, overflow

    def register(self, receipt: Any) -> tuple[Reservation, ...]:
        """Merge one receipt and return reservations newly requiring a fence."""
        try:
            received = (
                Dependencies(
                    receipt.markets, receipt.systems, receipt.complete, receipt.target_system, receipt.seller_symbols
                )
                if type(receipt) is Dependencies
                else Dependencies(frozenset(), frozenset(), False)
            )
        except (AttributeError, TypeError, ValueError):
            received = Dependencies(frozenset(), frozenset(), False)
        if not received.complete:
            self._global = True
        elif not self._global:
            if (
                len(self._markets | received.markets) > self._market_limit
                or len(self._systems | received.systems) > self._system_limit
                or len(self._seller_symbols | received.seller_symbols) > MAX_SELLER_SYMBOLS
            ):
                self._global = True
            else:
                self._markets.update(received.markets)
                self._systems.update(received.systems)
                self._seller_symbols.update(received.seller_symbols)
        promoted = []
        for ticket, state in self._pending.items():
            if not state.promoted and self._matches(state.scope):
                state.promoted = True
                promoted.append(ticket)
        return tuple(promoted)

    def finish(self, ticket: Reservation) -> bool | None:
        """Return fence state, or None when this exact ticket is unavailable."""
        if type(ticket) is not Reservation:
            raise TypeError("A received mutation reservation is required")
        if ticket in self._overflow:
            self._overflow.remove(ticket)
            return True
        state = self._pending.pop(ticket, None)
        return state.promoted if state is not None else None

    def retire(self) -> None:
        """Retire the old generation's union; pending receipts keep their fence."""
        self._markets.clear()
        self._systems.clear()
        self._seller_symbols.clear()
        self._global = False
