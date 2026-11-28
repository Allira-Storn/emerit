# SPDX-License-Identifier: GPL-3.0-or-later
"""Compose an admitted remote buyer with the central rare forecast."""

from __future__ import annotations

import math
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime
from typing import Any

from emerit import (
    rare_catalogue,
    rare_catalogue_plan,
    rare_circuits,
    rare_eligibility,
    rare_forecast,
    rare_identity,
    rare_role_context,
)
from emerit.catalog import commodity_symbol
from emerit.powerplay import iso_utc, parse_timestamp


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _positive_int(value: Any) -> bool:
    return type(value) is int and value > 0


def _distance(value: Any) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def _dated(value: Any, now: datetime) -> bool:
    try:
        parsed = parse_timestamp(value) if isinstance(value, str) else None
        return parsed is not None and parsed <= now
    except (ValueError, TypeError, AttributeError, OverflowError):
        return False


def ranking_key(best: Mapping[str, Any]) -> tuple[Any, ...]:
    """Order admitted offers by selected rate, then its source, effort and identity."""
    forecast = _mapping(best.get("forecast"))
    trips = _mapping(best.get("trips"))
    circuit = _mapping(best.get("circuit"))
    origin, target = _mapping(circuit.get("buy_port")), _mapping(circuit.get("base"))
    purchase = _mapping(_mapping(circuit.get("evidence")).get("purchase_quote"))
    identities = (
        origin.get("system_address"),
        origin.get("market_id"),
        target.get("system_address"),
        target.get("market_id"),
    )
    symbol = purchase.get("commodity")
    if not all(_positive_int(value) for value in identities) or not isinstance(symbol, str) or not symbol:
        raise ValueError("Invalid rare-offer ranking identity")

    def finite(value: Any) -> float | None:
        try:
            return float(value) if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None
        except OverflowError:
            return None

    measured = finite(forecast.get("merits_per_hour"))
    values = _mapping(forecast.get("rule_projection")).get("merits_per_hour")
    model = finite(values[0]) if isinstance(values, (list, tuple)) and values else None
    chosen = measured if measured is not None else model
    first = finite(_mapping(trips.get("first_sale")).get("duration_seconds"))
    repeat = finite(_mapping(trips.get("repeat")).get("duration_seconds"))
    return (
        chosen is None,
        -chosen if chosen is not None else 0,
        measured is None,
        first is None,
        first if first is not None else 0,
        repeat is None,
        repeat if repeat is not None else 0,
        identities[0],
        identities[1],
        commodity_symbol(symbol),
        identities[2],
        identities[3],
    )


def _role_admitted(selected: Mapping[str, Any], role: Any) -> bool:
    """A role is an explicit planning owner, never a fabricated fleet ship."""
    if not isinstance(role, rare_role_context.RareRoleContext) or role.status != "received":
        return False
    context = role.planning
    budget = context.future_budget
    return bool(
        context.source_kind == "role"
        and context.scenario == "future_configuration_budget"
        and isinstance(budget, rare_circuits.FutureCargoBudget)
        and isinstance(budget.role_fingerprint, str)
        and budget.role_fingerprint
        and isinstance(role.semantic_key, tuple)
        and len(role.semantic_key) >= 2
        and role.semantic_key[1] == budget.role_fingerprint
        and selected.get("source_kind") == "role"
        and selected.get("role_identity") == role.semantic_key
        and selected.get("selection_key") is None
        and selected.get("capacity") == context.nominal_capacity
        and selected.get("required_pad") == context.required_pad
        and selected.get("maximum_jump_range") is None
        and not selected.get("loadout_ref")
    )


def role_purchase_budget(role: Any) -> tuple[int | None, str | None]:
    """Qualify a future allocation without interpreting an unknown reserve as zero."""
    if not isinstance(role, rare_role_context.RareRoleContext) or role.status != "received":
        return None, "rare_role_unavailable"
    if role.planning.source_kind != "role" or role.planning.scenario != "future_configuration_budget":
        return None, "rare_role_unavailable"
    budget = role.planning.future_budget
    if not isinstance(budget, rare_circuits.FutureCargoBudget) or budget.rejected_budget_evidence:
        return None, "rare_role_unavailable"
    capacity, reserves = budget.capacity.value, budget.reserves.value
    if type(capacity) is int and type(reserves) is int and reserves > capacity:
        return None, "future_budget_invalid"
    amount = budget.purchase_budget
    if amount is None:
        return None, "future_budget_unknown"
    if amount == 0:
        return 0, "future_budget_zero"
    return amount, None


def _purchase_rarity_admitted(purchase: Mapping[str, Any], symbol: str, now: datetime) -> bool:
    """Combine catalogue rarity with the reader's distinct native conflict check."""
    if not symbol or not symbol.isascii() or symbol != symbol.casefold():
        return False
    if "commodity_identity" in purchase:
        identity = purchase["commodity_identity"]
        return rare_identity.admitted(identity, symbol, now) and purchase.get("rarity_source") == (
            "observed" if identity["status"] == "explicit" else "catalogue"
        )
    evidence = purchase.get("rarity")
    if not isinstance(evidence, Mapping):
        return False
    status, value = evidence.get("status"), evidence.get("value")
    if status in {"invalid", "conflict", "budget_exhausted"} or value is False:
        return False
    quote = _mapping(purchase.get("quote"))
    if evidence.get("market_id") not in (None, quote.get("market_id")):
        return False
    source = purchase.get("rarity_source")
    if source == "catalogue":
        return bool(
            symbol.isascii()
            and symbol == symbol.casefold()
            and rare_catalogue.known_rare(symbol)
            and status in {"explicit", "missing", "unavailable"}
            and (status != "explicit" or value is True)
            and (status == "explicit" or value is None)
            and (status != "explicit" or _dated(evidence.get("observed_at"), now))
            and not (status == "unavailable" and evidence.get("observations"))
        )
    if source != "observed" or status != "explicit" or value is not True or evidence.get("relation") != "at_or_before":
        return False
    observed = evidence.get("observed_at")
    if evidence.get("market_id") != quote.get("market_id") or not _dated(observed, now):
        return False
    try:
        return parse_timestamp(observed) <= parse_timestamp(quote["observed_at"])
    except (KeyError, ValueError, TypeError, OverflowError):
        return False


def _role_circuit(
    circuit: dict[str, Any],
    role: rare_role_context.RareRoleContext,
    buy: Mapping[str, Any],
    sale: Mapping[str, Any],
    *,
    quantity: int,
    demand_limits_sale: bool,
    distance: float,
) -> dict[str, Any]:
    """Receive dated quote identities while qualifying the existing future load bounds."""
    context = role.planning
    budget = context.future_budget
    assert budget is not None
    stock, demand = buy.get("supply"), sale.get("demand")
    limits = rare_circuits.Limits(
        None,
        stock,
        demand,
        demand_limits_sale,
        tuple(
            name
            for name, value in (
                ("future_purchase_budget", budget.purchase_budget),
                ("observed_stock", stock),
                ("observed_demand", demand) if demand_limits_sale else ("", None),
            )
            if name and value == quantity
        ),
        future_purchase_budget=budget.purchase_budget,
    )
    purchase = rare_circuits.Quote(
        buy["commodity"], buy.get("buy_price"), stock, buy.get("observed_at"), buy.get("obs_id"), buy.get("source")
    )
    sale_quote = rare_circuits.Quote(
        sale["commodity"],
        sale.get("sell_price"),
        demand,
        sale.get("observed_at"),
        sale.get("obs_id"),
        sale.get("source"),
    )
    geometries = rare_circuits._declared_geometries(
        context, quantity=quantity, purchase_quote=purchase, sale_quote=sale_quote, limits=limits, distance=distance
    )
    if any(item is None for item in geometries):
        raise ValueError("Future role geometry unavailable")
    circuit["source_context"] = asdict(context)
    circuit["limits"] = asdict(limits)
    for leg, geometry in zip(circuit["legs"], geometries, strict=True):
        leg["declared_geometry"] = asdict(geometry)
    circuit["planning_assumptions"] = [
        reason for reason in circuit.get("planning_assumptions", ()) if reason != "planned_empty_hold"
    ] + ["future_configuration_budget", "prepared_retained_cargo_at_most_reserves"]
    return circuit


def estimate(
    discovery: Mapping[str, Any],
    selected: Mapping[str, Any],
    *,
    departure: Mapping[str, Any] | None,
    rules: Any,
    power: str,
    now: datetime,
    facts_b: Mapping[str, Any] | None = None,
    role_snapshot: Any = None,
    role_context: rare_role_context.RareRoleContext | None = None,
) -> dict[str, Any]:
    """Project received buyer offers using only separately admitted local references.

    The caller owns the reader snapshot, its publication guards and the departure
    identity. Optional facts belong to one exact buyer and power at that snapshot.
    A purchase remains available when no buyer can be projected.
    """
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("An aware snapshot time is required")
    purchase = _mapping(discovery.get("purchase"))
    result: dict[str, Any] = {
        "status": "unavailable",
        "source_at": discovery.get("at"),
        "ship_key": deepcopy(selected.get("selection_key")),
        "power": power,
        "purchase": deepcopy(purchase) if purchase else None,
        "coverage": deepcopy(discovery.get("coverage")),
        "reasons": list(discovery.get("reasons") or ()),
        "best": None,
    }
    is_role = role_context is not None
    if not is_role and selected.get("source_kind") == "role":
        return {**result, "purchase": None, "reasons": ["rare_role_unavailable"]}
    if is_role:
        if not isinstance(role_context, rare_role_context.RareRoleContext):
            return {**result, "purchase": None, "reasons": ["rare_role_unavailable"]}
        result.update(source_kind="role", role_identity=role_context.semantic_key, ship_key=None)
        if not _role_admitted(selected, role_context):
            return {**result, "purchase": None, "reasons": ["rare_role_unavailable"]}
        role_symbol = _mapping(purchase.get("quote")).get("commodity")
        if purchase and (not isinstance(role_symbol, str) or not _purchase_rarity_admitted(purchase, role_symbol, now)):
            return {**result, "purchase": None, "reasons": ["rare_rarity_unavailable"]}
        budget = role_context.planning.future_budget
        assert budget is not None
        role_budget, reason = role_purchase_budget(role_context)
        if reason is not None:
            return {**result, "reasons": [reason]}
    origin, buy = _mapping(purchase.get("port")), _mapping(purchase.get("quote"))
    symbol, stock, capacity = buy.get("commodity"), buy.get("supply"), selected.get("capacity")
    if (
        discovery.get("status") != "conditional"
        or discovery.get("power") != power
        or not _dated(discovery.get("at"), now)
        or selected.get("status") != "received"
        or not _positive_int(capacity)
        or not _positive_int(stock)
        or not _positive_int(buy.get("buy_price"))
        or not isinstance(symbol, str)
        or not symbol
        or not _positive_int(origin.get("market_id"))
        or not _positive_int(origin.get("system_address"))
        or buy.get("market_id") != origin.get("market_id")
        or not _dated(buy.get("observed_at"), now)
        or not isinstance(power, str)
        or not power.strip()
        or purchase.get("rarity_source") not in {"observed", "catalogue"}
        or (is_role and not _positive_int(buy.get("obs_id")))
    ):
        return result
    if "commodity_identity" in purchase and not _purchase_rarity_admitted(
        purchase, symbol, parse_timestamp(discovery["at"])
    ):
        return {**result, "purchase": None, "reasons": ["rare_rarity_unavailable"]}
    offers = discovery.get("offers")
    if not isinstance(offers, (tuple, list)):
        return result
    choices = []
    for offer in offers:
        offer = _mapping(offer)
        target, sale, candidate = (_mapping(offer.get(key)) for key in ("port", "quote", "candidate"))
        if offer.get("eligibility") != "eligible":
            continue
        eligibility, _ = rare_eligibility.decision(
            rules.activities.get("sell_rare_goods"),
            candidate.get("pp_activity"),
            candidate.get("controlling_power"),
            state=candidate.get("powerplay_state"),
            acquisition_power_present=candidate.get("rare_acquisition_power_present"),
        )
        distance = offer.get("distance_ly")
        demand = sale.get("demand")
        if (
            eligibility != "eligible"
            or not _positive_int(target.get("market_id"))
            or not _positive_int(target.get("system_address"))
            or target.get("system_address") == origin.get("system_address")
            or sale.get("market_id") != target.get("market_id")
            or sale.get("commodity") != symbol
            or not _positive_int(sale.get("sell_price"))
            or not _dated(sale.get("observed_at"), now)
            or (is_role and not _positive_int(sale.get("obs_id")))
            or not _distance(distance)
            or (demand is not None and (type(demand) is not int or demand < 0))
        ):
            continue
        quantity = min(stock, role_budget if is_role else capacity)
        if rules.state_prices.demand_limits_sale:
            if not _positive_int(demand):
                continue
            quantity = min(quantity, demand)
        role = rare_catalogue_plan._matched_role(selected, role_snapshot)
        planning = {
            "commodity": symbol,
            "origin": origin,
            "destination": target,
            "stock": stock,
            "quantity": quantity,
            "capacity_budget": role_budget if is_role else capacity,
            "ask": buy["buy_price"],
            "bid": sale["sell_price"],
            "purchase_price_at": buy["observed_at"],
            "sale_price_at": sale["observed_at"],
            "distance_ly": distance,
            "range_empty_ly": rare_catalogue_plan._declared_range(role, 0, capacity),
            "range_laden_ly": rare_catalogue_plan._declared_range(role, quantity, capacity),
        }
        plan = {"status": "conditional", "planning_offers": [planning]}
        circuit = next(rare_forecast._planning_circuits(plan, selected), None)
        if circuit is None:
            continue
        if is_role:
            circuit = _role_circuit(
                circuit,
                role_context,
                buy,
                sale,
                quantity=quantity,
                demand_limits_sale=rules.state_prices.demand_limits_sale,
                distance=distance,
            )
        if purchase.get("rarity_source") == "observed":
            circuit["planning_assumptions"] = [
                reason for reason in circuit.get("planning_assumptions", ()) if reason != "catalogue_rarity"
            ]
        if "commodity_identity" in purchase:
            identity = purchase["commodity_identity"]
            circuit["evidence"]["rarity"] = deepcopy(identity)
            if identity.get("conflicting_report"):
                circuit["planning_assumptions"].append("rarity_sources_disagree")
        plan = {"status": "conditional", "proposals": [{"circuit": circuit}]}
        facts = {
            "at": iso_utc(now),
            "current": {
                "effect": candidate.get("pp_activity"),
                "state": candidate.get("powerplay_state"),
                "target_power": candidate.get("controlling_power"),
                "player_power": power,
                "rare_acquisition_power_present": candidate.get("rare_acquisition_power_present"),
            },
            "eligibility": {"status": "conditional", "effect_eligibility": "eligible"},
            "groups": [],
            "lots": [],
            "forecast_payment_scopes": {},
        }
        received_facts = _mapping(None if is_role else facts_b)
        observed_context = _mapping(received_facts.get("current"))
        exact_context = all(
            field in observed_context and observed_context[field] == expected
            for field, expected in (
                ("effect", candidate.get("pp_activity")),
                ("state", candidate.get("powerplay_state")),
                ("target_power", candidate.get("controlling_power")),
                ("player_power", power),
            )
        )
        if candidate.get("pp_activity") == "acquisition":
            exact_context = exact_context and observed_context.get("rare_acquisition_power_present") is True
        try:
            same_time = _dated(received_facts.get("at"), now) and parse_timestamp(
                received_facts["at"]
            ) == parse_timestamp(discovery["at"])
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            same_time = False
        if (
            type(received_facts.get("system_address")) is int
            and received_facts["system_address"] == target.get("system_address")
            and received_facts.get("power") == power
            and exact_context
            and same_time
        ):
            for key in ("groups", "lots"):
                if isinstance(received_facts.get(key), (tuple, list)):
                    facts[key] = deepcopy(received_facts[key])
            for key in ("forecast_payment_scopes", "travel_timing", "coverage"):
                if isinstance(received_facts.get(key), Mapping):
                    facts[key] = deepcopy(received_facts[key])
        trips = rare_forecast.estimate_trip_times(facts, selected, circuit, departure=departure)
        forecast = rare_forecast.estimate(facts, selected, plan, rules=rules, candidate=candidate)
        if forecast.get("merits_per_hour") is not None:
            model_facts = {**facts, "groups": [], "forecast_payment_scopes": {}}
            model = rare_forecast.estimate(model_facts, selected, plan, rules=rules, candidate=candidate)
            if model.get("rule_projection") is not None:
                forecast["comparison_rule_projection"] = model["rule_projection"]
        choices.append(
            {"offer": deepcopy(dict(offer)), "circuit": deepcopy(circuit), "forecast": forecast, "trips": trips}
        )
    if choices:
        result.update(status="conditional", best=min(choices, key=ranking_key))
    return result
