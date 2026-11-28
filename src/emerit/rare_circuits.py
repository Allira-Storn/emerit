# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Pure two-port loops from separately qualified ship and market evidence."""

from __future__ import annotations

import math
import struct
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from typing import Any

from emerit import rare_catalogue
from emerit.catalog import PAD_RANK, commodity_symbol
from emerit.powerplay import parse_timestamp


def _typed_fact_key(value: Any) -> tuple[Any, ...]:
    """Freeze received facts without conflating scalar types or float bits."""
    kind = type(value)
    if value is None:
        return ("none",)
    if kind is bool:
        return "bool", value
    if kind is int:
        return "int", str(value)
    if kind is float:
        return "float64", struct.pack(">d", value).hex()
    if kind is str:
        return "str", value
    if isinstance(value, Mapping):
        if any(type(key) is not str for key in value):
            raise TypeError("Fact mappings require string keys")
        return "map", tuple((_typed_fact_key(key), _typed_fact_key(value[key])) for key in sorted(value))
    if kind in (tuple, list):
        return "tuple" if kind is tuple else "list", tuple(_typed_fact_key(item) for item in value)
    raise TypeError("Unsupported fact type")


def _immutable(value: object) -> bool:
    return (
        value is None
        or type(value) in (str, int, float, bool)
        or type(value) is tuple
        and all(_immutable(item) for item in value)
        or is_dataclass(value)
        and not isinstance(value, type)
        and type(value).__module__ == __name__
        and type(value).__dataclass_params__.frozen
        and all(_immutable(getattr(value, item.name)) for item in fields(value))
    )


class _Immutable:
    __slots__ = ()

    def __post_init__(self) -> None:
        if any(not _immutable(getattr(self, item.name)) for item in fields(self)):
            raise TypeError("Circuit values must be deeply immutable")


MAX_HISTORY_COMMODITIES = 16


@dataclass(frozen=True, slots=True)
class HistoryRouteSeed(_Immutable):
    """Only received identities and provenance, never historical trade values."""

    basket_id: str
    origin_key: tuple[int, int]
    sale_key: tuple[int, int]
    commodity_keys: tuple[str, ...]
    purchase_event_ids: tuple[int, ...]
    sale_event_ids: tuple[int, ...]
    last_sale_at: str | None

    def __post_init__(self) -> None:
        super(HistoryRouteSeed, self).__post_init__()
        if not isinstance(self.basket_id, str) or not self.basket_id:
            raise ValueError("A history route requires its received basket identity")
        for key in (self.origin_key, self.sale_key):
            if len(key) != 2 or any(type(value) is not int or value <= 0 for value in key):
                raise ValueError("History port identities must be positive integers")
        if self.origin_key[1] == self.sale_key[1]:
            raise ValueError("History purchase and sale must use distinct markets")
        if (
            not 0 < len(self.commodity_keys) <= MAX_HISTORY_COMMODITIES
            or any(not isinstance(key, str) or not key or key != key.strip() for key in self.commodity_keys)
            or len(set(self.commodity_keys)) != len(self.commodity_keys)
        ):
            raise ValueError("History commodity membership must be complete and bounded")
        for references in (self.purchase_event_ids, self.sale_event_ids):
            if (
                not references
                or any(type(value) is not int or value <= 0 for value in references)
                or len(set(references)) != len(references)
            ):
                raise ValueError("History references must be positive and unique")
        if set(self.purchase_event_ids).intersection(self.sale_event_ids):
            raise ValueError("A native event cannot be both a purchase and a sale")
        if self.last_sale_at is not None and not isinstance(self.last_sale_at, str):
            raise TypeError("The historical date is received text or unknown")

    def packet(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class HistoryRoutePurchase(_Immutable):
    """One received purchase identity and its native date, without trade values."""

    origin_key: tuple[int, int]
    commodity: str
    purchase_event_id: int
    purchase_at: str

    def __post_init__(self) -> None:
        super(HistoryRoutePurchase, self).__post_init__()
        if len(self.origin_key) != 2 or any(type(value) is not int or value <= 0 for value in self.origin_key):
            raise ValueError("History port identities must be positive integers")
        if not isinstance(self.commodity, str) or not self.commodity or self.commodity != self.commodity.strip():
            raise ValueError("A history purchase requires its received commodity key")
        if type(self.purchase_event_id) is not int or self.purchase_event_id <= 0:
            raise ValueError("A history purchase requires its positive native reference")
        if not isinstance(self.purchase_at, str) or "T" not in self.purchase_at:
            raise ValueError("A history purchase requires its native timestamp")
        try:
            parse_timestamp(self.purchase_at)
        except (TypeError, ValueError, OverflowError) as error:
            raise ValueError("A history purchase requires its native timestamp") from error


@dataclass(frozen=True, slots=True)
class HistoryTwoOriginRouteSeed(_Immutable):
    """Two ordered purchase members and their common sale, never historical amounts."""

    basket_id: str
    purchases: tuple[HistoryRoutePurchase, HistoryRoutePurchase]
    sale_key: tuple[int, int]
    sale_event_ids: tuple[int, ...]
    last_sale_at: str | None

    def __post_init__(self) -> None:
        super(HistoryTwoOriginRouteSeed, self).__post_init__()
        if not isinstance(self.basket_id, str) or not self.basket_id:
            raise ValueError("A history route requires its received basket identity")
        if len(self.purchases) != 2 or any(type(purchase) is not HistoryRoutePurchase for purchase in self.purchases):
            raise ValueError("A two-origin history route requires exactly two owned purchases")
        if len(self.sale_key) != 2 or any(type(value) is not int or value <= 0 for value in self.sale_key):
            raise ValueError("History port identities must be positive integers")
        if len({key[1] for key in (*self.origin_keys, self.sale_key)}) != 3:
            raise ValueError("A two-origin history route requires three distinct markets")
        if len(set(self.commodity_keys)) != 2 or len(set(self.purchase_event_ids)) != 2:
            raise ValueError("Each history purchase must have its own commodity and native reference")
        if parse_timestamp(self.purchases[0].purchase_at) >= parse_timestamp(self.purchases[1].purchase_at):
            raise ValueError("History purchase order must be strictly established")
        if (
            len(self.sale_event_ids) < 2
            or any(type(value) is not int or value <= 0 for value in self.sale_event_ids)
            or len(set(self.sale_event_ids)) != len(self.sale_event_ids)
            or set(self.purchase_event_ids).intersection(self.sale_event_ids)
        ):
            raise ValueError("History sale references must be positive, unique and separate from purchases")
        if self.last_sale_at is not None and not isinstance(self.last_sale_at, str):
            raise TypeError("The historical date is received text or unknown")

    @property
    def commodity_keys(self) -> tuple[str, str]:
        return self.purchases[0].commodity, self.purchases[1].commodity

    @property
    def purchase_event_ids(self) -> tuple[int, int]:
        return self.purchases[0].purchase_event_id, self.purchases[1].purchase_event_id

    @property
    def origin_keys(self) -> tuple[tuple[int, int], tuple[int, int]]:
        return self.purchases[0].origin_key, self.purchases[1].origin_key

    def packet(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class HistorySeedAdmission(_Immutable):
    seed: HistoryRouteSeed | HistoryTwoOriginRouteSeed | None
    reasons: tuple[str, ...]

    @property
    def admitted(self) -> bool:
        return self.seed is not None


def history_route_seed(basket: Mapping[str, Any], *, membership_admitted: bool) -> HistorySeedAdmission:
    """Whitelist one owner-admitted basket without copying amounts or equipment."""
    if membership_admitted is not True:
        return HistorySeedAdmission(None, ("history_membership_unqualified",))
    if not isinstance(basket, Mapping):
        return HistorySeedAdmission(None, ("history_membership_unqualified",))
    lines = basket.get("lines")
    if not isinstance(lines, list | tuple) or not lines or any(not isinstance(line, Mapping) for line in lines):
        return HistorySeedAdmission(None, ("history_membership_unqualified",))
    if any(not isinstance(line.get("commodity"), str) or not line["commodity"] for line in lines):
        return HistorySeedAdmission(None, ("history_membership_unqualified",))
    keys = tuple(dict.fromkeys(line["commodity"] for line in lines))
    if len(keys) > MAX_HISTORY_COMMODITIES:
        return HistorySeedAdmission(None, ("commodity_limit",))
    origin, sale = basket.get("origin_key"), basket.get("sale_key")
    if not isinstance(origin, list | tuple) or not isinstance(sale, list | tuple):
        return HistorySeedAdmission(None, ("history_port_identity_unknown",))
    if any(line.get("origin_key") not in (list(origin), tuple(origin)) for line in lines):
        return HistorySeedAdmission(None, ("history_port_identity_unknown",))
    purchases, sales = basket.get("purchase_event_ids"), basket.get("sale_event_ids")
    if not isinstance(purchases, list | tuple) or not isinstance(sales, list | tuple):
        return HistorySeedAdmission(None, ("history_membership_unqualified",))
    try:
        seed = HistoryRouteSeed(
            basket_id=basket.get("basket_id"),
            origin_key=tuple(origin),
            sale_key=tuple(sale),
            commodity_keys=keys,
            purchase_event_ids=tuple(purchases),
            sale_event_ids=tuple(sales),
            last_sale_at=basket.get("last_sale_at") if isinstance(basket.get("last_sale_at"), str) else None,
        )
    except (TypeError, ValueError):
        return HistorySeedAdmission(None, ("history_membership_unqualified",))
    return HistorySeedAdmission(seed, ())


def history_two_origin_route_seed(
    basket: Mapping[str, Any], *, membership_admitted: bool, ordered_purchase_event_ids: tuple[int, int]
) -> HistorySeedAdmission:
    """Project revalidated native members without reconstructing a covered packet.

    The local import shares the historical owner's RAM-only validation, rather
    than accepting an old admission boolean or duplicating its chronology rules.
    """
    if membership_admitted is not True or type(ordered_purchase_event_ids) is not tuple:
        return HistorySeedAdmission(None, ("history_membership_unqualified",))
    if len(ordered_purchase_event_ids) != 2 or any(type(value) is not int for value in ordered_purchase_event_ids):
        return HistorySeedAdmission(None, ("history_membership_unqualified",))
    from emerit.rare_local import _history_two_origin_basket_membership

    membership = _history_two_origin_basket_membership(basket)
    if not membership.admitted:
        return HistorySeedAdmission(None, membership.reasons)
    if ordered_purchase_event_ids != membership.ordered_purchase_event_ids:
        return HistorySeedAdmission(None, ("history_membership_unqualified",))
    by_id = {line["purchase_event_id"]: line for line in basket["lines"]}
    try:
        purchases = tuple(
            HistoryRoutePurchase(
                tuple(by_id[identity]["origin_key"]),
                by_id[identity]["commodity"],
                identity,
                by_id[identity]["purchase_at"],
            )
            for identity in ordered_purchase_event_ids
        )
        seed = HistoryTwoOriginRouteSeed(
            basket["basket_id"],
            purchases,
            tuple(basket["sale_key"]),
            tuple(basket["sale_event_ids"]),
            basket.get("last_sale_at") if isinstance(basket.get("last_sale_at"), str) else None,
        )
    except (TypeError, ValueError):
        return HistorySeedAdmission(None, ("history_membership_unqualified",))
    return HistorySeedAdmission(seed, ())


@dataclass(frozen=True, slots=True)
class BudgetEvidence(_Immutable):
    value: str | int | float | bool | tuple | None = None
    origin: str = "unknown"
    unit: str | None = None
    at: str | None = None
    source: str | None = None
    reference: tuple[tuple[str, str | int | None], ...] = ()


@dataclass(frozen=True, slots=True)
class FutureCargoBudget(_Immutable):
    capacity: BudgetEvidence
    reserves: BudgetEvidence
    role_key: str | None
    mode: str | None
    role_fingerprint: str | None
    role_fields: tuple[tuple[str, BudgetEvidence], ...] = ()
    rejected_budget_evidence: tuple[tuple[str, BudgetEvidence], ...] = field(default=(), kw_only=True)

    def __post_init__(self) -> None:
        super(FutureCargoBudget, self).__post_init__()
        for evidence in (self.capacity, self.reserves):
            if not isinstance(evidence, BudgetEvidence) or (
                evidence.value is not None and (type(evidence.value) is not int or evidence.value < 0)
            ):
                raise TypeError("Cargo budget values must be nonnegative integers or unknown")
            if evidence.unit not in (None, "t"):
                raise ValueError("Cargo budget evidence must use tonnes")

    @property
    def purchase_budget(self) -> int | None:
        """An allocation ceiling, never an observation of currently free space."""
        capacity, reserves = _integer(self.capacity.value), _integer(self.reserves.value)
        if capacity is None or reserves is None or reserves > capacity:
            return None
        return capacity - reserves


@dataclass(frozen=True, slots=True)
class PlanningContext(_Immutable):
    source_kind: str
    selection_key: tuple[str | int, ...] | None
    loadout_ref: tuple[tuple[str, str | int | None], ...]
    equipment_at: str | None
    ship_name: str | None
    ship_model: str | None
    scenario: str
    nominal_capacity: int | None
    usable_space: int | None
    retained_cargo: int | None
    cargo_at: str | None
    required_pad: str | None
    reference_maximum_range: float | None
    required_pad_source: str | None = None
    future_budget: FutureCargoBudget | None = field(default=None, kw_only=True)


@dataclass(frozen=True, slots=True)
class Port(_Immutable):
    system_address: int
    market_id: int
    system_name: str | None
    station_name: str | None
    coordinates: tuple[float, float, float] | None
    max_pad: str | None
    approach_ls: float | None
    closed: bool | None
    station_at: str | None
    station_source: str | None
    access: bool | None = None
    legal: bool | None = None
    status: str | None = None
    status_at: str | None = None
    coordinates_record_at: str | None = None


@dataclass(frozen=True, slots=True)
class Quote(_Immutable):
    commodity: str
    price: int | None
    quantity: int | None
    observed_at: str | None
    observation_id: int | None
    source: str | None


@dataclass(frozen=True, slots=True)
class RarityEvidence(_Immutable):
    observed_at: str | None
    snapshot_ids: tuple[int, ...]
    sha256s: tuple[str, ...]
    status: str
    value: bool | None
    relation: str | None


@dataclass(frozen=True, slots=True)
class CommodityIdentity(RarityEvidence):
    """Prospective identification, independently sourced from the two trade quotes."""

    commodity: str
    market_id: int | None = None
    conflicting_report: bool = False
    conflicting_market_id: int | None = None
    conflicting_at: str | None = None


@dataclass(frozen=True, slots=True)
class DeclaredBoundsEvidence(_Immutable):
    capacity: BudgetEvidence
    reserves: BudgetEvidence
    planned_quantity: int | None
    purchase_quote: Quote
    sale_quote: Quote
    demand_limits_sale: bool
    quantity_limited_by: tuple[str, ...]
    role_key: str | None
    role_mode: str | None
    role_fingerprint: str | None


@dataclass(frozen=True, slots=True)
class DeclaredGeometry(_Immutable):
    status: str
    reasons: tuple[str, ...]
    estimated_jumps: int | None
    range_ly: float | None
    range_basis: str | None
    cargo_lower: int | None
    cargo_upper: int | None
    bounds_basis: str
    bounds_evidence: DeclaredBoundsEvidence | BasketQuantityEvidence | TourQuantityEvidence
    range_evidence: tuple[tuple[str, BudgetEvidence], ...]
    conditions: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Leg(_Immutable):
    departure: Port
    arrival: Port
    cargo_load: int | None
    distance_ly: float | None
    minimum_standard_jumps: int | None
    duration_seconds: None = None
    declared_geometry: DeclaredGeometry | None = field(default=None, kw_only=True)


@dataclass(frozen=True, slots=True)
class Limits(_Immutable):
    free_space: int | None
    observed_stock: int | None
    observed_demand: int | None
    demand_limits_sale: bool
    limiting_factors: tuple[str, ...]
    future_purchase_budget: int | None = field(default=None, kw_only=True)


@dataclass(frozen=True, slots=True)
class Commercial(_Immutable):
    purchase_credits: int | None
    sale_credits: int | None
    profit_credits: int | None
    net_profit_credits: None = None


@dataclass(frozen=True, slots=True)
class Evidence(_Immutable):
    purchase_quote: Quote
    sale_quote: Quote
    rarity: RarityEvidence


@dataclass(frozen=True, slots=True)
class BasketLine(_Immutable):
    commodity: str
    quantity: int
    evidence: Evidence
    limits: Limits
    commercial: Commercial
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class BasketQuantityEvidence(_Immutable):
    capacity: BudgetEvidence
    reserves: BudgetEvidence
    planned_quantity: int
    budget_limit: int
    lines: tuple[BasketLine, ...]
    demand_limits_sale: bool
    role_key: str | None
    role_mode: str | None
    role_fingerprint: str | None


@dataclass(frozen=True, slots=True)
class AllocatedLot(_Immutable):
    """The received standalone ceiling and an automatically chosen amount."""

    commodity: str
    maximum_quantity: int
    planned_quantity: int
    unit_profit_credits: int


@dataclass(frozen=True, slots=True)
class BasketAllocation(_Immutable):
    """Bounded allocation for received quotes, never a merit estimate."""

    objective: str
    lots: tuple[AllocatedLot, ...]


@dataclass(frozen=True, slots=True)
class CohortAllocatedLot(_Immutable):
    """One received lot, including its original evidence when not purchased."""

    commodity: str
    maximum_quantity: int
    planned_quantity: int
    unit_profit_credits: int
    omission_reasons: tuple[str, ...]
    evidence: Evidence
    limits: Limits


@dataclass(frozen=True, slots=True)
class CohortBasketAllocation(_Immutable):
    """A bounded received-cohort allocation, never a global or merit optimum."""

    objective: str
    lots: tuple[CohortAllocatedLot, ...]


@dataclass(frozen=True, slots=True)
class Circuit(_Immutable):
    status: str
    reasons: tuple[str, ...]
    source_context: PlanningContext
    base: Port
    buy_port: Port
    legs: tuple[Leg, Leg]
    quantity: int | None
    limits: Limits
    closing_load: int | None
    total_distance_ly: float | None
    minimum_standard_jumps: int | None
    commercial: Commercial
    evidence: Evidence
    duration_seconds: None = None
    merits: None = None
    merits_per_hour: None = None

    def packet(self) -> dict:
        """Return a detached JSON-compatible projection for the window cache."""
        packet = asdict(self)
        if self.source_context.future_budget is None:
            del packet["source_context"]["future_budget"]
            del packet["limits"]["future_purchase_budget"]
        for leg in packet["legs"]:
            if leg["declared_geometry"] is None:
                del leg["declared_geometry"]
        return packet


@dataclass(frozen=True, slots=True)
class SamePortBasket(_Immutable):
    status: str
    reasons: tuple[str, ...]
    source_context: PlanningContext
    base: Port
    buy_port: Port
    lines: tuple[BasketLine, ...]
    quantity_total: int
    budget_limit: int
    legs: tuple[Leg, Leg]
    closing_load: int | None
    total_distance_ly: float | None
    minimum_standard_jumps: int | None
    commercial: Commercial
    omitted_unknown_keys: tuple[str, ...]
    omitted_zero_keys: tuple[str, ...]
    allocation: BasketAllocation | CohortBasketAllocation | None = field(default=None, kw_only=True)
    duration_seconds: None = None
    merits: None = None
    merits_per_hour: None = None

    def packet(self) -> dict:
        """Project this typed alternative without manufacturing a single commodity."""
        packet = asdict(self)
        if self.allocation is None:
            del packet["allocation"]
        if self.source_context.future_budget is None:
            del packet["source_context"]["future_budget"]
            for line in packet["lines"]:
                del line["limits"]["future_purchase_budget"]
        for leg in packet["legs"]:
            if leg["declared_geometry"] is None:
                del leg["declared_geometry"]
        return packet


@dataclass(frozen=True, slots=True)
class TourStop(_Immutable):
    port: Port
    lines: tuple[BasketLine, ...]
    quantity_total: int
    omitted_unknown_keys: tuple[str, ...]
    omitted_zero_keys: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TourQuantityEvidence(_Immutable):
    capacity: BudgetEvidence
    reserves: BudgetEvidence
    planned_quantity: int
    purchased_stop_keys: tuple[tuple[int, int], ...]
    budget_limit: int
    stops: tuple[TourStop, TourStop]
    demand_limits_sale: bool
    role_key: str | None
    role_mode: str | None
    role_fingerprint: str | None


@dataclass(frozen=True, slots=True)
class TourOrder(_Immutable):
    buy_port_keys: tuple[tuple[int, int], tuple[int, int]]
    legs: tuple[Leg, Leg, Leg]


@dataclass(frozen=True, slots=True)
class TwoOriginBasket(_Immutable):
    status: str
    reasons: tuple[str, ...]
    source_context: PlanningContext
    base: Port
    stops: tuple[TourStop, TourStop]
    quantity_total: int
    budget_limit: int
    orders: tuple[TourOrder, TourOrder]
    closing_load: int | None
    total_distance_ly: float | None
    minimum_standard_jumps: int | None
    commercial: Commercial
    duration_seconds: None = None
    merits: None = None
    merits_per_hour: None = None
    allocation: BasketAllocation | None = field(default=None, kw_only=True)

    def packet(self) -> dict:
        """Detach both orders of one basket without inventing aggregate quotes."""
        packet = asdict(self)
        if self.allocation is None:
            del packet["allocation"]
        if self.source_context.future_budget is None:
            del packet["source_context"]["future_budget"]
            for stop in packet["stops"]:
                for line in stop["lines"]:
                    del line["limits"]["future_purchase_budget"]
        for order in packet["orders"]:
            for leg in order["legs"]:
                if leg["declared_geometry"] is None:
                    del leg["declared_geometry"]
        return packet


def _integer(value: object) -> int | None:
    return value if type(value) is int and 0 <= value < 2**63 else None


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        return float(value) if value >= 0 and math.isfinite(value) else None
    except OverflowError:
        return None


def _pad(required: str | None, offered: str | None) -> bool | None:
    return PAD_RANK[required] <= PAD_RANK[offered] if required in PAD_RANK and offered in PAD_RANK else None


def _distance(left: Port, right: Port) -> float | None:
    if left.coordinates is None or right.coordinates is None:
        return None
    try:
        if len(left.coordinates) != 3 or len(right.coordinates) != 3:
            return None
        coordinates = (*left.coordinates, *right.coordinates)
        if any(isinstance(value, bool) or not math.isfinite(value) for value in coordinates):
            return None
        distance = math.dist(left.coordinates, right.coordinates)
        return distance if math.isfinite(distance) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _declared_range(proof: BudgetEvidence) -> tuple[float | None, str | None]:
    if proof.origin not in ("user", "legacy", "observed") or proof.value is None:
        return None, "declared_range_unknown"
    if proof.unit not in (None, "ly"):
        return None, "declared_range_unit_unavailable"
    value = _number(proof.value)
    if value is None:
        return None, "declared_range_unknown"
    return (None, "declared_range_zero") if value == 0 else (value, None)


def _declared_leg(
    evidence: DeclaredBoundsEvidence | BasketQuantityEvidence | TourQuantityEvidence,
    ranges: tuple[tuple[str, BudgetEvidence], ...],
    *,
    lower: int | None,
    upper: int | None,
    bounds_basis: str,
    distance: float | None,
    reasons: tuple[str, ...],
) -> DeclaredGeometry:
    """Qualify one load domain without turning an interval into actual cargo."""
    conditions = (
        "prepared_retained_cargo_at_most_reserves",
        "future_configuration_assumed",
        "declared_range_assumed_constant",
        "straight_line_geometry_not_route",
    )
    failures = list(reasons)
    basis = None
    declared = jumps = None
    if not failures and (lower is None or upper is None):
        failures.append("declared_bounds_unknown")
    if not failures:
        basis = "empty_declared" if upper == 0 else "loaded_declared" if lower > 0 else "minimum_empty_loaded_declared"
        fields = dict(ranges)
        required = (
            ("empty_range",) if upper == 0 else ("loaded_range",) if lower > 0 else ("empty_range", "loaded_range")
        )
        values = []
        for name in required:
            value, reason = _declared_range(fields[name])
            if reason is not None:
                failures.append(reason)
            elif value is not None:
                values.append(value)
        if upper > 0:
            reference = fields["reference_load"]
            count = reference.value if type(reference.value) is int and reference.value >= 0 else None
            if reference.origin not in ("user", "legacy", "observed") or count is None:
                failures.append("declared_reference_unknown")
            elif reference.unit not in (None, "t"):
                failures.append("declared_reference_unit_unavailable")
            elif count < upper:
                failures.append("declared_reference_too_small")
            elif (capacity := _integer(evidence.capacity.value)) is not None and count > capacity:
                failures.append("declared_reference_exceeds_capacity")
        if not failures:
            declared = min(values)
            received_distance = _number(distance)
            if received_distance is None:
                failures.append("declared_distance_unknown")
            else:
                try:
                    ratio = received_distance / declared
                    if not math.isfinite(ratio) or received_distance > 0 and ratio == 0:
                        failures.append("declared_ratio_unusable")
                    else:
                        jumps = math.ceil(ratio)
                except (TypeError, ValueError, OverflowError, ZeroDivisionError):
                    failures.append("declared_ratio_unusable")
    return DeclaredGeometry(
        status="unavailable" if failures else "conditional",
        reasons=tuple(dict.fromkeys(failures)),
        estimated_jumps=None if failures else jumps,
        range_ly=None if failures else declared,
        range_basis=basis,
        cargo_lower=lower,
        cargo_upper=upper,
        bounds_basis=bounds_basis,
        bounds_evidence=evidence,
        range_evidence=ranges,
        conditions=conditions,
    )


def _declared_geometries(
    context: PlanningContext,
    *,
    quantity: int | None,
    purchase_quote: Quote,
    sale_quote: Quote,
    limits: Limits,
    distance: float | None,
) -> tuple[DeclaredGeometry | None, DeclaredGeometry | None]:
    """Receive the existing quantity once; qualify only the optional future model."""
    budget = context.future_budget
    if budget is None or context.source_kind != "role" or context.scenario != "future_configuration_budget":
        return None, None
    evidence = DeclaredBoundsEvidence(
        budget.capacity,
        budget.reserves,
        quantity,
        purchase_quote,
        sale_quote,
        limits.demand_limits_sale,
        limits.limiting_factors,
        budget.role_key,
        budget.mode,
        budget.role_fingerprint,
    )
    return _qualified_geometries(context, quantity=quantity, evidence=evidence, distance=distance)


def _qualified_geometries(
    context: PlanningContext,
    *,
    quantity: int | None,
    evidence: DeclaredBoundsEvidence | BasketQuantityEvidence,
    distance: float | None,
) -> tuple[DeclaredGeometry, DeclaredGeometry]:
    """Qualify the same future bounds for one admitted quantity and its proof."""
    ranges, failures, capacity, reserves = _declared_inputs(context, quantity=quantity)
    if failures:
        outbound = returning = (None, None)
    else:
        outbound = (0, reserves) if reserves is not None else (None, None)
        returning = (
            (quantity, reserves + quantity)
            if reserves is not None and quantity is not None
            else (0, capacity)
            if capacity is not None and reserves is not None
            else (None, None)
        )
    return tuple(
        _declared_leg(
            evidence,
            ranges,
            lower=lower,
            upper=upper,
            bounds_basis=basis,
            distance=distance,
            reasons=failures,
        )
        for (lower, upper), basis in (
            (outbound, "prepared_retained_cargo"),
            (
                returning,
                "capacity_upper_with_unknown_purchase" if quantity is None else "prepared_retained_plus_purchase",
            ),
        )
    )


def _declared_inputs(context: PlanningContext, *, quantity: int | None):
    """Share the existing range/budget qualification without choosing legs."""
    budget = context.future_budget
    failures: tuple[str, ...] = ()
    try:
        fields = dict(budget.role_fields)
        if len(fields) != len(budget.role_fields):
            raise ValueError("Ambiguous declared range evidence")
        ranges = tuple(
            (name, fields.get(name, BudgetEvidence()))
            for name in (
                "empty_range",
                "loaded_range",
                "reference_load",
            )
        )
        if not all(isinstance(proof, BudgetEvidence) for _name, proof in ranges):
            raise TypeError("Unqualified declared range evidence")
    except (TypeError, ValueError):
        ranges = tuple((name, BudgetEvidence()) for name in ("empty_range", "loaded_range", "reference_load"))
        failures = ("declared_bounds_invalid",)
    capacity, reserves = _integer(budget.capacity.value), _integer(budget.reserves.value)
    if budget.rejected_budget_evidence:
        failures = ("rare_budget_evidence_unavailable",)
    elif (
        quantity is not None
        and _integer(quantity) is None
        or (
            capacity is not None
            and reserves is not None
            and (reserves > capacity or quantity is not None and quantity > capacity - reserves)
        )
    ):
        failures = ("declared_bounds_invalid",)
    return ranges, failures, capacity, reserves


def _route_facts(context: PlanningContext, buy_port: Port, sale_port: Port):
    distance = _distance(buy_port, sale_port)
    maximum = _number(context.reference_maximum_range)
    ratio = distance / maximum if distance is not None and maximum is not None and maximum > 0 else None
    jumps = math.ceil(ratio) if ratio is not None and math.isfinite(ratio) else None
    total = distance * 2 if distance is not None and math.isfinite(distance * 2) else None
    return distance, jumps, total


def _physical_legs(
    buy_port: Port,
    sale_port: Port,
    retained: int | None,
    quantity: int | None,
    distance: float | None,
    jumps: int | None,
    geometries: tuple[DeclaredGeometry | None, DeclaredGeometry | None],
) -> tuple[Leg, Leg]:
    return (
        Leg(sale_port, buy_port, retained, distance, jumps, declared_geometry=geometries[0]),
        Leg(
            buy_port,
            sale_port,
            retained + quantity if retained is not None and quantity is not None else None,
            distance,
            jumps,
            declared_geometry=geometries[1],
        ),
    )


def plan_two_port(
    context: PlanningContext,
    buy_port: Port,
    sale_port: Port,
    purchase_quote: Quote,
    sale_quote: Quote,
    rarity: RarityEvidence,
    *,
    demand_limits_sale: bool,
) -> Circuit:
    """Plan B→A→B once; unknown material limits never become free resources."""
    reasons = [
        "dated_quotes_not_guaranteed",
        "personal_allocation_unknown",
        "loaded_range_and_route_unknown",
        "duration_unknown",
        "rare_merit_model_unavailable",
        "approach_to_loop_base_not_included",
        "repeat_availability_unknown",
        "net_costs_unknown",
    ]
    impossible = False
    capacity, space, retained = (
        _integer(context.nominal_capacity),
        _integer(context.usable_space),
        _integer(context.retained_cargo),
    )
    if capacity is None or space is None or retained is None or space + retained != capacity:
        space = retained = None
        reasons.append("cargo_load_unknown")
    if (
        context.source_kind == "session"
        and context.future_budget is None
        and context.scenario == "inconsistent_current_hold"
    ):
        reasons.append("cargo_load_inconsistent")
    stock, demand = _integer(purchase_quote.quantity), _integer(sale_quote.quantity)
    budget = context.future_budget
    if budget is not None:
        space = retained = None
        allocation = budget.purchase_budget
        reasons.append("future_budget_condition_required")
        cap, reserve = _integer(budget.capacity.value), _integer(budget.reserves.value)
        if cap is not None and reserve is not None and reserve > cap:
            impossible = True
            reasons.append("future_budget_invalid")
        active_limits = [("future_purchase_budget", allocation), ("observed_stock", stock)]
    else:
        allocation = None
        active_limits = [("free_space", space), ("observed_stock", stock)]
    if demand_limits_sale:
        active_limits.append(("observed_demand", demand))
    if any(value == 0 for _name, value in active_limits):
        quantity, impossible = 0, True
        reasons.append("purchase_limit_zero")
    elif any(value is None for _name, value in active_limits):
        quantity = None
        reasons.append("quantity_unknown")
    else:
        quantity = min(value for _name, value in active_limits if value is not None)
    limiting = tuple(name for name, value in active_limits if quantity is not None and value == quantity)
    if buy_port.system_address == sale_port.system_address or buy_port.market_id == sale_port.market_id:
        impossible = True
        reasons.append("distinct_systems_required")
    for port in (buy_port, sale_port):
        fits = _pad(context.required_pad, port.max_pad)
        if port.closed is True or port.access is False or port.legal is False or fits is False:
            impossible = True
            reasons.append("port_incompatible")
        if fits is None:
            reasons.append("pad_fit_unknown")
        if port.access is None:
            reasons.append("port_access_unknown")
        if port.closed is None:
            reasons.append("port_status_unknown")
        if port.legal is None:
            reasons.append("commodity_legality_unknown")
        if port.approach_ls is None:
            reasons.append("local_approach_unknown")
    catalogue = rarity.status == "catalogue" and rare_catalogue.known_rare(purchase_quote.commodity)
    observed = rarity.status == "explicit" and rarity.relation == "at_or_before"
    same_good = not isinstance(rarity, CommodityIdentity) or rarity.commodity == purchase_quote.commodity
    if not same_good or rarity.value is not True or not (catalogue or observed):
        impossible = True
        reasons.append("rarity_not_admitted")
    if isinstance(rarity, CommodityIdentity) and rarity.conflicting_report:
        reasons.append("rarity_sources_disagree")
    if purchase_quote.commodity != sale_quote.commodity:
        impossible = True
        reasons.append("commodity_mismatch")
    distance, jumps, total = _route_facts(context, buy_port, sale_port)
    if total is None:
        reasons.append("coordinates_unknown")
    if jumps is None:
        reasons.append("jump_effort_unknown")
    ask, bid = _integer(purchase_quote.price), _integer(sale_quote.price)
    if ask is None or bid is None:
        reasons.append("price_unknown")
    purchase = quantity * ask if quantity is not None and ask is not None else None
    sale = quantity * bid if quantity is not None and bid is not None else None
    profit = sale - purchase if sale is not None and purchase is not None else None
    limits = Limits(space, stock, demand, demand_limits_sale, limiting, future_purchase_budget=allocation)
    outbound_geometry, return_geometry = _declared_geometries(
        context,
        quantity=quantity,
        purchase_quote=purchase_quote,
        sale_quote=sale_quote,
        limits=limits,
        distance=distance,
    )
    return Circuit(
        status="impossible" if impossible else "incomplete" if quantity is None else "conditional",
        reasons=tuple(dict.fromkeys(reasons)),
        source_context=context,
        base=sale_port,
        buy_port=buy_port,
        legs=_physical_legs(
            buy_port, sale_port, retained, quantity, distance, jumps, (outbound_geometry, return_geometry)
        ),
        quantity=quantity,
        limits=limits,
        closing_load=retained,
        total_distance_ly=total,
        minimum_standard_jumps=jumps * 2 if jumps is not None else None,
        commercial=Commercial(purchase, sale, profit),
        evidence=Evidence(purchase_quote, sale_quote, rarity),
    )


_BASKET_CONDITIONS = frozenset(
    (
        "rarity_sources_disagree",
        "dated_quotes_not_guaranteed",
        "personal_allocation_unknown",
        "loaded_range_and_route_unknown",
        "duration_unknown",
        "rare_merit_model_unavailable",
        "approach_to_loop_base_not_included",
        "repeat_availability_unknown",
        "net_costs_unknown",
        "cargo_load_unknown",
        "future_budget_condition_required",
        "pad_fit_unknown",
        "port_access_unknown",
        "port_status_unknown",
        "commodity_legality_unknown",
        "local_approach_unknown",
        "coordinates_unknown",
        "jump_effort_unknown",
        "price_unknown",
    )
)


def _basket_quantity_admitted(single: Circuit, *, demand_limits_sale: bool) -> bool:
    """Classify canonical quantity causes once; an unknown cause never disappears."""
    quantity = single.quantity
    reasons = frozenset(single.reasons)
    if quantity is None:
        return (
            single.status == "incomplete"
            and "quantity_unknown" in reasons
            and reasons <= _BASKET_CONDITIONS | {"quantity_unknown"}
        )
    if quantity > 0:
        return single.status == "conditional" and reasons <= _BASKET_CONDITIONS
    limits = single.limits
    active = (
        limits.future_purchase_budget if single.source_context.future_budget is not None else limits.free_space,
        limits.observed_stock,
        *((limits.observed_demand,) if demand_limits_sale else ()),
    )
    return (
        single.status == "impossible"
        and "purchase_limit_zero" in reasons
        and reasons <= _BASKET_CONDITIONS | {"purchase_limit_zero"}
        and any(type(value) is int and value == 0 for value in active)
    )


def _basket_budget(context: PlanningContext) -> tuple[int | None, bool]:
    budget = context.future_budget
    if budget is not None:
        if context.source_kind != "role" or context.scenario != "future_configuration_budget":
            return None, False
        capacity, reserves = _integer(budget.capacity.value), _integer(budget.reserves.value)
        coherent = not budget.rejected_budget_evidence and not (
            capacity is not None and reserves is not None and reserves > capacity
        )
        return budget.purchase_budget, coherent
    if context.source_kind != "session":
        return None, False
    capacity, space, retained = (
        _integer(context.nominal_capacity),
        _integer(context.usable_space),
        _integer(context.retained_cargo),
    )
    qualified = capacity is not None and space is not None and retained is not None and space + retained == capacity
    return space if qualified else None, True


def _basket_common_facts(single: Circuit):
    return (
        single.source_context,
        single.base,
        single.buy_port,
        single.closing_load,
        single.total_distance_ly,
        single.minimum_standard_jumps,
        tuple(
            (leg.departure, leg.arrival, leg.distance_ly, leg.minimum_standard_jumps, leg.duration_seconds)
            for leg in single.legs
        ),
    )


def _basket_form_admitted(singles: tuple[Circuit, ...], *, demand_limits_sale: bool) -> bool:
    if not singles or type(demand_limits_sale) is not bool or any(not isinstance(row, Circuit) for row in singles):
        return False
    first = singles[0]
    return not (
        first.buy_port.system_address == first.base.system_address
        or first.buy_port.market_id == first.base.market_id
        or any(_basket_common_facts(row) != _basket_common_facts(first) for row in singles)
        or any(row.limits.demand_limits_sale is not demand_limits_sale for row in singles)
    )


def _basket_proofs_admitted(singles: tuple[Circuit, ...], *, context: PlanningContext, budget_limit: int) -> bool:
    future = context.future_budget is not None
    for row in singles:
        limits, proof = row.limits, row.evidence
        if (
            (limits.future_purchase_budget != budget_limit or limits.free_space is not None)
            if future
            else (limits.free_space != budget_limit or limits.future_purchase_budget is not None)
        ):
            return False
        if (
            proof.purchase_quote.commodity != proof.sale_quote.commodity
            or limits.observed_stock != _integer(proof.purchase_quote.quantity)
            or limits.observed_demand != _integer(proof.sale_quote.quantity)
            or any(
                value is not None and _integer(value) is None
                for value in (
                    limits.free_space,
                    limits.future_purchase_budget,
                    limits.observed_stock,
                    limits.observed_demand,
                )
            )
        ):
            return False
    return True


def _basket_unique(singles: tuple[Circuit, ...]) -> tuple[Circuit, ...] | None:
    unique: dict[str, Circuit] = {}
    for row in singles:
        commodity = row.evidence.purchase_quote.commodity
        if commodity in unique and unique[commodity] != row:
            return None
        unique[commodity] = row
    return tuple(unique[key] for key in sorted(unique))


def _basket_lots(rows: tuple[Circuit, ...]):
    unknown = tuple(row.evidence.purchase_quote.commodity for row in rows if row.quantity is None)
    zero = tuple(row.evidence.purchase_quote.commodity for row in rows if row.quantity == 0)
    lines = tuple(
        BasketLine(
            row.evidence.purchase_quote.commodity, row.quantity, row.evidence, row.limits, row.commercial, row.reasons
        )
        for row in rows
        if row.quantity is not None and row.quantity > 0
    )
    return lines, unknown, zero


def same_port_basket(
    singles: tuple[Circuit, ...], *, demand_limits_sale: bool
) -> tuple[SamePortBasket | None, tuple[str, ...]]:
    """Combine all admitted positive lots for one received pair, or refuse it."""

    def refused(reason: str):
        return None, (reason,)

    if not _basket_form_admitted(singles, demand_limits_sale=demand_limits_sale):
        return refused("basket_context_incoherent")
    first = singles[0]
    context, buy, base = first.source_context, first.buy_port, first.base
    budget_limit, coherent = _basket_budget(context)
    if not coherent:
        return refused("basket_context_incoherent")
    if budget_limit is None:
        return refused("basket_budget_unknown")
    future = context.future_budget is not None
    if not _basket_proofs_admitted(singles, context=context, budget_limit=budget_limit):
        return refused("basket_context_incoherent")
    rows = _basket_unique(singles)
    if rows is None:
        return refused("basket_line_conflict")
    if any(row.quantity is not None and _integer(row.quantity) is None for row in rows):
        return refused("basket_quantity_invalid")
    if any(not _basket_quantity_admitted(row, demand_limits_sale=demand_limits_sale) for row in rows):
        return refused("basket_context_incoherent")
    lines, unknown, zero = _basket_lots(rows)
    if len(lines) < 2:
        return refused("basket_insufficient_known_lines")
    quantity = sum(line.quantity for line in lines)
    if quantity > budget_limit:
        return refused("basket_budget_exceeded")
    distance, jumps, total = _route_facts(context, buy, base)
    geometries = (None, None)
    if future:
        budget = context.future_budget
        evidence = BasketQuantityEvidence(
            budget.capacity,
            budget.reserves,
            quantity,
            budget_limit,
            lines,
            demand_limits_sale,
            budget.role_key,
            budget.mode,
            budget.role_fingerprint,
        )
        geometries = _qualified_geometries(context, quantity=quantity, evidence=evidence, distance=distance)
    retained = first.closing_load
    purchase = (
        sum(line.commercial.purchase_credits for line in lines)
        if all(line.commercial.purchase_credits is not None for line in lines)
        else None
    )
    sale = (
        sum(line.commercial.sale_credits for line in lines)
        if all(line.commercial.sale_credits is not None for line in lines)
        else None
    )
    return SamePortBasket(
        status="conditional",
        reasons=tuple(dict.fromkeys(reason for line in lines for reason in line.reasons)),
        source_context=context,
        base=base,
        buy_port=buy,
        lines=lines,
        quantity_total=quantity,
        budget_limit=budget_limit,
        legs=_physical_legs(buy, base, retained, quantity, distance, jumps, geometries),
        closing_load=retained,
        total_distance_ly=total,
        minimum_standard_jumps=jumps * 2 if jumps is not None else None,
        commercial=Commercial(purchase, sale, sale - purchase if sale is not None and purchase is not None else None),
        omitted_unknown_keys=unknown,
        omitted_zero_keys=zero,
    ), ()


def allocate_two_lot_basket(
    singles: tuple[Circuit, ...], *, demand_limits_sale: bool
) -> tuple[SamePortBasket | None, tuple[str, ...]]:
    """Offer a bounded two-lot allocation when complete lots exceed one hold."""

    def refused(reason: str):
        return None, (reason,)

    if type(singles) is not tuple or len(singles) != 2 or any(type(row) is not Circuit for row in singles):
        return refused("allocation_scope_unavailable")
    if not _basket_form_admitted(singles, demand_limits_sale=demand_limits_sale):
        return refused("basket_context_incoherent")
    first = singles[0]
    context, buy, base = first.source_context, first.buy_port, first.base
    budget_limit, coherent = _basket_budget(context)
    if not coherent:
        return refused("basket_context_incoherent")
    if budget_limit is None:
        return refused("basket_budget_unknown")
    if not _basket_proofs_admitted(singles, context=context, budget_limit=budget_limit):
        return refused("basket_context_incoherent")
    unique = _basket_unique(singles)
    if unique is None or len(unique) != 2:
        return refused("basket_line_conflict")
    rows = tuple(unique)
    margins = {}
    for row in rows:
        proof = row.evidence
        commodity = proof.purchase_quote.commodity
        if type(commodity) is not str or not commodity:
            return refused("basket_context_incoherent")
        if not _basket_quantity_admitted(row, demand_limits_sale=demand_limits_sale) or row.quantity is None:
            return refused("allocation_quantity_unknown")
        if _integer(row.quantity) is None or row.quantity == 0:
            return refused("allocation_quantity_unknown")
        for quote in (proof.purchase_quote, proof.sale_quote):
            try:
                if not isinstance(quote.observed_at, str) or not quote.observed_at:
                    return refused("allocation_quote_unknown")
                parse_timestamp(quote.observed_at)
            except (TypeError, ValueError, OverflowError):
                return refused("allocation_quote_unknown")
        ask, bid = _integer(proof.purchase_quote.price), _integer(proof.sale_quote.price)
        if ask is None or bid is None or ask == 0 or bid == 0 or bid <= ask:
            return refused("allocation_positive_margin_unknown")
        canonical = plan_two_port(
            context,
            buy,
            base,
            proof.purchase_quote,
            proof.sale_quote,
            proof.rarity,
            demand_limits_sale=demand_limits_sale,
        )
        if row != canonical:
            return refused("basket_context_incoherent")
        margins[commodity] = bid - ask
    if sum(row.quantity for row in rows) <= budget_limit:
        return refused("allocation_not_needed")
    remaining = budget_limit
    chosen = {}
    for row in sorted(
        rows,
        key=lambda item: (-margins[item.evidence.purchase_quote.commodity], item.evidence.purchase_quote.commodity),
    ):
        commodity = row.evidence.purchase_quote.commodity
        chosen[commodity] = min(row.quantity, remaining)
        remaining -= chosen[commodity]
    if any(chosen[row.evidence.purchase_quote.commodity] == 0 for row in rows):
        return refused("allocation_single_lot_optimal")
    lines = []
    proofs = []
    for row in rows:
        commodity = row.evidence.purchase_quote.commodity
        quantity = chosen[commodity]
        ask, bid = row.evidence.purchase_quote.price, row.evidence.sale_quote.price
        purchase, sale = quantity * ask, quantity * bid
        lines.append(
            BasketLine(
                commodity, quantity, row.evidence, row.limits, Commercial(purchase, sale, sale - purchase), row.reasons
            )
        )
        proofs.append(AllocatedLot(commodity, row.quantity, quantity, margins[commodity]))
    lines = tuple(lines)
    quantity = sum(line.quantity for line in lines)
    distance, jumps, total = _route_facts(context, buy, base)
    geometries = (None, None)
    if context.future_budget is not None:
        budget = context.future_budget
        evidence = BasketQuantityEvidence(
            budget.capacity,
            budget.reserves,
            quantity,
            budget_limit,
            lines,
            demand_limits_sale,
            budget.role_key,
            budget.mode,
            budget.role_fingerprint,
        )
        geometries = _qualified_geometries(context, quantity=quantity, evidence=evidence, distance=distance)
    purchase = sum(line.commercial.purchase_credits for line in lines)
    sale = sum(line.commercial.sale_credits for line in lines)
    return SamePortBasket(
        status="conditional",
        reasons=tuple(dict.fromkeys(reason for line in lines for reason in line.reasons)),
        source_context=context,
        base=base,
        buy_port=buy,
        lines=lines,
        quantity_total=quantity,
        budget_limit=budget_limit,
        legs=_physical_legs(buy, base, first.closing_load, quantity, distance, jumps, geometries),
        closing_load=first.closing_load,
        total_distance_ly=total,
        minimum_standard_jumps=jumps * 2 if jumps is not None else None,
        commercial=Commercial(purchase, sale, sale - purchase),
        omitted_unknown_keys=(),
        omitted_zero_keys=(),
        allocation=BasketAllocation("known_pair_gross_trading_profit", tuple(proofs)),
    ), ()


# The local reader admits at most 16 distinct commodities; this is a software
# work bound for the received cohort, not a game limit.
MAX_SAME_PORT_ALLOCATION_LOTS = 16


def allocate_many_lot_basket(
    singles: tuple[Circuit, ...], *, demand_limits_sale: bool
) -> tuple[SamePortBasket | None, tuple[str, ...]]:
    """Allocate a bounded received cohort for gross profit at observed prices."""

    def refused(reason: str):
        return None, (reason,)

    if type(singles) is not tuple or len(singles) < 3 or any(type(row) is not Circuit for row in singles):
        return refused("allocation_scope_unavailable")
    if len(singles) > MAX_SAME_PORT_ALLOCATION_LOTS:
        return refused("allocation_scope_exceeded")
    if not _basket_form_admitted(singles, demand_limits_sale=demand_limits_sale):
        return refused("basket_context_incoherent")
    if any(
        type(row.evidence.purchase_quote.commodity) is not str or not row.evidence.purchase_quote.commodity
        for row in singles
    ):
        return refused("basket_context_incoherent")
    first = singles[0]
    context, buy, base = first.source_context, first.buy_port, first.base
    budget_limit, coherent = _basket_budget(context)
    if not coherent:
        return refused("basket_context_incoherent")
    if budget_limit is None:
        return refused("basket_budget_unknown")
    if not _basket_proofs_admitted(singles, context=context, budget_limit=budget_limit):
        return refused("basket_context_incoherent")
    unique = _basket_unique(singles)
    if unique is None:
        return refused("basket_line_conflict")
    if len(unique) < 3:
        return refused("allocation_scope_unavailable")
    rows = tuple(unique)
    margins: dict[str, int] = {}
    for row in rows:
        proof = row.evidence
        commodity = proof.purchase_quote.commodity
        if not _basket_quantity_admitted(row, demand_limits_sale=demand_limits_sale):
            return refused("basket_context_incoherent")
        if row.quantity is None or _integer(row.quantity) is None:
            return refused("allocation_input_unknown")
        for quote in (proof.purchase_quote, proof.sale_quote):
            try:
                if not isinstance(quote.observed_at, str) or not quote.observed_at:
                    return refused("allocation_input_unknown")
                parse_timestamp(quote.observed_at)
            except (TypeError, ValueError, OverflowError):
                return refused("allocation_input_unknown")
        ask, bid = _integer(proof.purchase_quote.price), _integer(proof.sale_quote.price)
        if ask is None or bid is None:
            return refused("allocation_input_unknown")
        canonical = plan_two_port(
            context,
            buy,
            base,
            proof.purchase_quote,
            proof.sale_quote,
            proof.rarity,
            demand_limits_sale=demand_limits_sale,
        )
        if row != canonical:
            return refused("basket_context_incoherent")
        margins[commodity] = bid - ask
    if sum(row.quantity for row in rows) <= budget_limit:
        return refused("allocation_not_needed")
    remaining = budget_limit
    chosen = {row.evidence.purchase_quote.commodity: 0 for row in rows}
    for row in sorted(
        rows,
        key=lambda item: (-margins[item.evidence.purchase_quote.commodity], item.evidence.purchase_quote.commodity),
    ):
        commodity = row.evidence.purchase_quote.commodity
        if margins[commodity] > 0:
            chosen[commodity] = min(row.quantity, remaining)
            remaining -= chosen[commodity]
    selected_count = sum(quantity > 0 for quantity in chosen.values())
    if selected_count == 0:
        return refused("allocation_no_positive_margin")
    if selected_count == 1:
        return refused("allocation_single_lot_optimal")
    lines, proofs, omitted_zero = [], [], []
    for row in rows:
        commodity = row.evidence.purchase_quote.commodity
        quantity = chosen[commodity]
        ask, bid = row.evidence.purchase_quote.price, row.evidence.sale_quote.price
        reasons = []
        if row.quantity == 0:
            omitted_zero.append(commodity)
            if row.limits.observed_stock == 0:
                reasons.append("stock_zero")
            if demand_limits_sale and row.limits.observed_demand == 0:
                reasons.append("demand_zero")
            if not reasons:
                reasons.append("capacity_zero")
        elif margins[commodity] < 0:
            reasons.append("negative_margin")
        elif margins[commodity] == 0:
            reasons.append("zero_margin")
        elif quantity == 0:
            reasons.append("capacity_allocation")
        if quantity:
            purchase, sale = quantity * ask, quantity * bid
            lines.append(
                BasketLine(
                    commodity,
                    quantity,
                    row.evidence,
                    row.limits,
                    Commercial(purchase, sale, sale - purchase),
                    row.reasons,
                )
            )
        proofs.append(
            CohortAllocatedLot(
                commodity, row.quantity, quantity, margins[commodity], tuple(reasons), row.evidence, row.limits
            )
        )
    lines = tuple(lines)
    quantity = sum(line.quantity for line in lines)
    distance, jumps, total = _route_facts(context, buy, base)
    geometries = (None, None)
    if context.future_budget is not None:
        budget = context.future_budget
        evidence = BasketQuantityEvidence(
            budget.capacity,
            budget.reserves,
            quantity,
            budget_limit,
            lines,
            demand_limits_sale,
            budget.role_key,
            budget.mode,
            budget.role_fingerprint,
        )
        geometries = _qualified_geometries(context, quantity=quantity, evidence=evidence, distance=distance)
    purchase = sum(line.commercial.purchase_credits for line in lines)
    sale = sum(line.commercial.sale_credits for line in lines)
    return SamePortBasket(
        status="conditional",
        reasons=tuple(dict.fromkeys(reason for line in lines for reason in line.reasons)),
        source_context=context,
        base=base,
        buy_port=buy,
        lines=lines,
        quantity_total=quantity,
        budget_limit=budget_limit,
        legs=_physical_legs(buy, base, first.closing_load, quantity, distance, jumps, geometries),
        closing_load=first.closing_load,
        total_distance_ly=total,
        minimum_standard_jumps=jumps * 2 if jumps is not None else None,
        commercial=Commercial(purchase, sale, sale - purchase),
        omitted_unknown_keys=(),
        omitted_zero_keys=tuple(omitted_zero),
        allocation=CohortBasketAllocation("known_received_cohort_gross_trading_profit", tuple(proofs)),
    ), ()


def _shared_sale_quotes(first: tuple[Circuit, ...], second: tuple[Circuit, ...]) -> bool:
    shared = {row.evidence.sale_quote.commodity for row in first} & {
        row.evidence.sale_quote.commodity for row in second
    }
    quotes = {}
    for row in (*first, *second):
        quote = row.evidence.sale_quote
        if quote.commodity not in shared:
            continue
        key = _typed_fact_key(
            (quote.commodity, quote.price, quote.quantity, quote.observed_at, quote.observation_id, quote.source)
        )
        if quote.commodity in quotes and quotes[quote.commodity] != key:
            return False
        quotes[quote.commodity] = key
    return True


def _port_key(port: Port) -> tuple[int, int]:
    return port.system_address, port.market_id


def _tour_orders(context, base, stops, quantity, budget_limit, retained, distances, jumps, demand_limits_sale):
    budget = context.future_budget
    ranges, failures, _capacity, reserves = (
        _declared_inputs(context, quantity=quantity) if budget is not None else ((), (), None, None)
    )
    orders = []
    for indices, edge_indices in (((0, 1), (0, 1, 2)), ((1, 0), (2, 1, 0))):
        ordered = tuple(stops[index] for index in indices)
        ports = base, ordered[0].port, ordered[1].port, base
        prefixes = 0, ordered[0].quantity_total, quantity
        keys = tuple(_port_key(stop.port) for stop in ordered)
        legs = []
        for index, prefix in enumerate(prefixes):
            edge = edge_indices[index]
            geometry = None
            if budget is not None:
                evidence = TourQuantityEvidence(
                    budget.capacity,
                    budget.reserves,
                    prefix,
                    keys[:index],
                    budget_limit,
                    stops,
                    demand_limits_sale,
                    budget.role_key,
                    budget.mode,
                    budget.role_fingerprint,
                )
                geometry = _declared_leg(
                    evidence,
                    ranges,
                    lower=None if failures else prefix,
                    upper=None if failures or reserves is None else reserves + prefix,
                    bounds_basis="prepared_retained_cargo" if index == 0 else "prepared_retained_plus_purchase",
                    distance=distances[edge],
                    reasons=failures,
                )
            legs.append(
                Leg(
                    ports[index],
                    ports[index + 1],
                    retained + prefix if retained is not None else None,
                    distances[edge],
                    jumps[edge],
                    declared_geometry=geometry,
                )
            )
        orders.append(TourOrder(keys, tuple(legs)))
    return tuple(orders)


def two_origin_basket(
    first: tuple[Circuit, ...], second: tuple[Circuit, ...], *, demand_limits_sale: bool
) -> tuple[TwoOriginBasket | None, tuple[str, ...]]:
    """Admit two complete origin cohorts by global phase, then share one budget."""

    def refused(reason):
        return None, (reason,)

    cohorts = first, second
    if not all(_basket_form_admitted(rows, demand_limits_sale=demand_limits_sale) for rows in cohorts):
        return refused("tour_context_incoherent")
    context, base, retained = first[0].source_context, first[0].base, first[0].closing_load
    if (
        second[0].source_context != context
        or second[0].base != base
        or second[0].closing_load != retained
        or _port_key(first[0].buy_port) == _port_key(second[0].buy_port)
    ):
        return refused("tour_context_incoherent")
    budget_limit, coherent = _basket_budget(context)
    if not coherent:
        return refused("tour_context_incoherent")
    if budget_limit is None:
        return refused("tour_budget_unknown")
    if not all(_basket_proofs_admitted(rows, context=context, budget_limit=budget_limit) for rows in cohorts):
        return refused("tour_context_incoherent")
    if not _shared_sale_quotes(first, second):
        return refused("tour_context_incoherent")
    unique = tuple(_basket_unique(rows) for rows in cohorts)
    if any(rows is None for rows in unique):
        return refused("tour_line_conflict")
    if any(row.quantity is not None and _integer(row.quantity) is None for rows in unique for row in rows):
        return refused("tour_quantity_invalid")
    if any(
        not _basket_quantity_admitted(row, demand_limits_sale=demand_limits_sale) for rows in unique for row in rows
    ):
        return refused("tour_context_incoherent")
    stops = []
    for rows in unique:
        lines, unknown, zero = _basket_lots(rows)
        if not lines:
            return refused("tour_insufficient_known_origins")
        stops.append(TourStop(rows[0].buy_port, lines, sum(line.quantity for line in lines), unknown, zero))
    stops = tuple(sorted(stops, key=lambda stop: _port_key(stop.port)))
    if {line.commodity for line in stops[0].lines} & {line.commodity for line in stops[1].lines}:
        return refused("tour_commodity_overlap")
    quantity = sum(stop.quantity_total for stop in stops)
    if quantity > budget_limit:
        return refused("tour_budget_exceeded")
    return _two_origin_assembled(context, base, stops, quantity, budget_limit, retained, demand_limits_sale), ()


def _two_origin_assembled(
    context, base, stops, quantity, budget_limit, retained, demand_limits_sale, *, allocation=None
):
    """Build both physical orders from admitted stops and their actual loads."""
    ports = base, stops[0].port, stops[1].port, base
    distances = tuple(_distance(ports[index], ports[index + 1]) for index in range(3))
    maximum = _number(context.reference_maximum_range)
    jumps = []
    for distance in distances:
        ratio = distance / maximum if distance is not None and maximum is not None and maximum > 0 else None
        jumps.append(math.ceil(ratio) if ratio is not None and math.isfinite(ratio) else None)
    total = sum(distances) if all(distance is not None for distance in distances) else None
    if total is not None and not math.isfinite(total):
        total = None
    lines = tuple(line for stop in stops for line in stop.lines)
    purchase = (
        sum(line.commercial.purchase_credits for line in lines)
        if all(line.commercial.purchase_credits is not None for line in lines)
        else None
    )
    sale = (
        sum(line.commercial.sale_credits for line in lines)
        if all(line.commercial.sale_credits is not None for line in lines)
        else None
    )
    return TwoOriginBasket(
        "conditional",
        tuple(dict.fromkeys(reason for line in lines for reason in line.reasons)),
        context,
        base,
        stops,
        quantity,
        budget_limit,
        _tour_orders(
            context, base, stops, quantity, budget_limit, retained, distances, tuple(jumps), demand_limits_sale
        ),
        retained,
        total,
        sum(jumps) if all(jump is not None for jump in jumps) else None,
        Commercial(purchase, sale, sale - purchase if sale is not None and purchase is not None else None),
        allocation=allocation,
    )


def allocate_two_origin_basket(
    first: tuple[Circuit, ...], second: tuple[Circuit, ...], *, demand_limits_sale: bool
) -> tuple[TwoOriginBasket | None, tuple[str, ...]]:
    """Adjust two complete single-lot origins without preferring a weaker tour."""

    def refused(reason):
        return None, (reason,)

    if any(type(rows) is not tuple or len(rows) != 1 or type(rows[0]) is not Circuit for rows in (first, second)):
        return refused("allocation_scope_unavailable")
    complete, issues = two_origin_basket(first, second, demand_limits_sale=demand_limits_sale)
    if complete is not None or issues != ("tour_budget_exceeded",):
        return None, issues or ("allocation_not_needed",)
    rows = (first[0], second[0])
    context, base = rows[0].source_context, rows[0].base
    budget_limit, coherent = _basket_budget(context)
    if not coherent or budget_limit is None:
        return refused("tour_context_incoherent")
    margins = {}
    for row in rows:
        proof = row.evidence
        commodity = proof.purchase_quote.commodity
        if type(commodity) is not str or not commodity or not _integer(row.quantity):
            return refused("allocation_input_unknown")
        for quote in (proof.purchase_quote, proof.sale_quote):
            try:
                if not isinstance(quote.observed_at, str) or not quote.observed_at:
                    return refused("allocation_input_unknown")
                parse_timestamp(quote.observed_at)
            except (TypeError, ValueError, OverflowError):
                return refused("allocation_input_unknown")
        ask, bid = _integer(proof.purchase_quote.price), _integer(proof.sale_quote.price)
        if ask is None or bid is None or bid <= ask:
            return refused("allocation_input_unknown")
        if row != plan_two_port(
            context,
            row.buy_port,
            base,
            proof.purchase_quote,
            proof.sale_quote,
            proof.rarity,
            demand_limits_sale=demand_limits_sale,
        ):
            return refused("tour_context_incoherent")
        margins[commodity] = bid - ask
    # With equal margins, any individually sufficient lot ties the unrestricted
    # optimum. Preserve that single route rather than adding an unnecessary stop.
    if len(set(margins.values())) == 1 and any(row.quantity >= budget_limit for row in rows):
        return refused("allocation_single_lot_optimal")
    remaining, chosen = budget_limit, {}
    for row in sorted(
        rows,
        key=lambda item: (-margins[item.evidence.purchase_quote.commodity], item.evidence.purchase_quote.commodity),
    ):
        commodity = row.evidence.purchase_quote.commodity
        chosen[commodity] = min(row.quantity, remaining)
        remaining -= chosen[commodity]
    if any(chosen[row.evidence.purchase_quote.commodity] == 0 for row in rows):
        return refused("allocation_single_lot_optimal")
    stops, proofs = [], []
    for row in rows:
        commodity = row.evidence.purchase_quote.commodity
        quantity = chosen[commodity]
        purchase = quantity * row.evidence.purchase_quote.price
        sale = quantity * row.evidence.sale_quote.price
        line = BasketLine(
            commodity, quantity, row.evidence, row.limits, Commercial(purchase, sale, sale - purchase), row.reasons
        )
        stops.append(TourStop(row.buy_port, (line,), quantity, (), ()))
        proofs.append(AllocatedLot(commodity, row.quantity, quantity, margins[commodity]))
    stops = tuple(sorted(stops, key=lambda stop: _port_key(stop.port)))
    proofs = tuple(sorted(proofs, key=lambda proof: proof.commodity))
    allocation = BasketAllocation("known_two_origin_gross_trading_profit", proofs)
    return _two_origin_assembled(
        context,
        base,
        stops,
        sum(chosen.values()),
        budget_limit,
        rows[0].closing_load,
        demand_limits_sale,
        allocation=allocation,
    ), ()


def allocate_three_lot_two_origin_basket(
    first: tuple[Circuit, ...], second: tuple[Circuit, ...], *, demand_limits_sale: bool
) -> tuple[TwoOriginBasket | None, tuple[str, ...]]:
    """Adjust exactly three received lots only when both origins improve gross profit."""
    if (
        type(first) is not tuple
        or type(second) is not tuple
        or sorted((len(first), len(second))) != [1, 2]
        or any(type(row) is not Circuit for row in (*first, *second))
    ):
        return None, ("allocation_scope_unavailable",)
    complete, issues = two_origin_basket(first, second, demand_limits_sale=demand_limits_sale)
    if complete is not None or issues != ("tour_budget_exceeded",):
        return None, issues or ("allocation_not_needed",)
    rows = (*first, *second)
    context, base = rows[0].source_context, rows[0].base
    budget, coherent = _basket_budget(context)
    if not coherent or budget is None:
        return None, ("tour_context_incoherent",)
    commodities = [row.evidence.purchase_quote.commodity for row in rows]
    if any(type(key) is not str or not key or key != key.strip() for key in commodities):
        return None, ("allocation_input_unknown",)
    symbols = tuple(commodity_symbol(key) for key in commodities)
    if not all(symbols) or len(set(symbols)) != 3:
        return None, ("tour_line_conflict",)
    margins = {}
    for row in rows:
        proof = row.evidence
        if not _integer(row.quantity) or _integer(proof.purchase_quote.quantity) is None:
            return None, ("allocation_input_unknown",)
        if demand_limits_sale and _integer(proof.sale_quote.quantity) is None:
            return None, ("allocation_input_unknown",)
        for quote in (proof.purchase_quote, proof.sale_quote):
            try:
                if not isinstance(quote.observed_at, str) or not quote.observed_at:
                    return None, ("allocation_input_unknown",)
                parse_timestamp(quote.observed_at)
            except (TypeError, ValueError, OverflowError):
                return None, ("allocation_input_unknown",)
        ask, bid = _integer(proof.purchase_quote.price), _integer(proof.sale_quote.price)
        if ask is None or bid is None or bid <= ask:
            return None, ("allocation_input_unknown",)
        if row != plan_two_port(
            context,
            row.buy_port,
            base,
            proof.purchase_quote,
            proof.sale_quote,
            proof.rarity,
            demand_limits_sale=demand_limits_sale,
        ):
            return None, ("tour_context_incoherent",)
        margins[proof.purchase_quote.commodity] = bid - ask

    def allocate(cohort: tuple[Circuit, ...]) -> dict[str, int]:
        remaining = budget
        result = {}
        for row in sorted(
            cohort,
            key=lambda item: (-margins[item.evidence.purchase_quote.commodity], item.evidence.purchase_quote.commodity),
        ):
            key = row.evidence.purchase_quote.commodity
            result[key] = min(row.quantity, remaining)
            remaining -= result[key]
        return result

    def profit(quantities: dict[str, int]) -> int:
        return sum(quantity * margins[key] for key, quantity in quantities.items())

    chosen = allocate(rows)
    if not all(chosen.values()):
        return None, ("allocation_scope_unavailable",)
    if profit(chosen) <= max(profit(allocate(first)), profit(allocate(second))):
        return None, ("allocation_single_origin_optimal",)
    stops = []
    for cohort in (first, second):
        lines = []
        for row in sorted(cohort, key=lambda item: item.evidence.purchase_quote.commodity):
            key = row.evidence.purchase_quote.commodity
            quantity = chosen[key]
            purchase, sale = quantity * row.evidence.purchase_quote.price, quantity * row.evidence.sale_quote.price
            lines.append(
                BasketLine(
                    key, quantity, row.evidence, row.limits, Commercial(purchase, sale, sale - purchase), row.reasons
                )
            )
        stops.append(TourStop(cohort[0].buy_port, tuple(lines), sum(line.quantity for line in lines), (), ()))
    stops = tuple(sorted(stops, key=lambda stop: _port_key(stop.port)))
    proofs = tuple(
        sorted(
            (
                AllocatedLot(key, row.quantity, chosen[key], margins[key])
                for key, row in zip(commodities, rows, strict=True)
            ),
            key=lambda lot: lot.commodity,
        )
    )
    allocation = BasketAllocation("known_three_lot_two_origin_gross_trading_profit", proofs)
    return _two_origin_assembled(
        context,
        base,
        stops,
        sum(chosen.values()),
        budget,
        rows[0].closing_load,
        demand_limits_sale,
        allocation=allocation,
    ), ()
