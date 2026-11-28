# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Prospective rare-loop effort and conditional rewards from received evidence.

One assigned sale can calibrate reward without pretending that it establishes
a route duration. Ship travel and payment contexts are deliberately separate.
No database, network, clock, UI state or mined-commodity tariff is read here.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from copy import deepcopy
from statistics import median
from typing import Any

from emerit import rare_catalogue
from emerit.catalog import commodity_symbol
from emerit.powerplay import parse_timestamp
from emerit.rules import GameRules
from emerit.score import rare_trade_estimate
from emerit.travel_estimates import TravelAssumptions, duration, geometric_jumps, positive

DEFAULT_ASSUMPTIONS = TravelAssumptions()
_PAYMENT_REFUSALS = frozenset(
    {
        "shared_payment_identity",
        "payment_identity_conflict",
        "payment_total_incomplete",
        "payment_unmeasured",
        "payment_notification_outside_window",
        "concurrent_payment_sources",
        "from_carrier",
        "origin_same_system",
        "illegal_cargo",
        "rarity_conflict",
        "rarity_unknown",
        "rarity_observed_after",
        "origin_unknown",
        "carrier_origin_unknown",
    }
)


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _reward(
    facts: Mapping[str, Any],
    circuit: Mapping[str, Any],
    selected: Mapping[str, Any],
    *,
    historical_context: bool = False,
) -> dict[str, Any] | None:
    key = selected.get("selection_key")
    if not isinstance(key, tuple | list) or len(key) != 4 or not isinstance(key[1], str) or len(key[1]) != 64:
        return None
    scope = key[1]
    payment_scopes = _map(facts.get("forecast_payment_scopes"))
    evidence = _map(circuit.get("evidence"))
    key = commodity_symbol(str(_map(evidence.get("purchase_quote")).get("commodity") or ""))
    origin, target = _map(circuit.get("buy_port")), _map(circuit.get("base"))
    current = _map(facts.get("current"))
    # A later native witness can improve the prospective identification. The
    # historical allowance still belongs to the catalogue entry for this good.
    identity = _map(evidence.get("rarity"))
    catalogue = rare_catalogue.known_rare(key) and (
        "catalogue_rarity" in (circuit.get("planning_assumptions") or ()) or identity.get("commodity") == key
    )
    for group in facts.get("groups") or ():
        if not isinstance(group, Mapping) or group.get("payment_status") != "assigned_nonexclusive":
            continue
        if commodity_symbol(str(group.get("commodity") or "")) != key:
            continue
        origin_unknown = group.get("source_market_id") is None
        if group.get("sale_market_id") != target.get("market_id"):
            continue
        if group.get("source_market_id") != origin.get("market_id") and not (catalogue and origin_unknown):
            continue
        permitted = {"rarity_unknown", "rarity_observed_after"} if catalogue else set()
        if catalogue and origin_unknown:
            permitted.update({"origin_unknown", "carrier_origin_unknown"})
        if (_PAYMENT_REFUSALS - permitted).intersection(group.get("limitations") or ()):
            continue
        sales = group.get("sale_event_ids")
        if (
            not isinstance(sales, tuple | list)
            or not sales
            or len(sales) != group.get("known_payment_count")
            or any(type(sale) is not int or payment_scopes.get(sale) != scope for sale in sales)
        ):
            continue
        rate = positive(group.get("observed_merits_per_ton"))
        # An explicitly observed zero remains a valid zero-reward reference.
        if type(group.get("observed_merits_per_ton")) in (int, float) and group["observed_merits_per_ton"] == 0:
            rate = 0.0
        if rate is None or not group.get("known_payment_count"):
            continue
        context = _map(group.get("context"))
        fields = ("effect", "target_power", "state", "player_power")
        no_controller = all(
            value.get("effect") == "acquisition"
            and value.get("state") == "Unoccupied"
            and value.get("target_power") is None
            for value in (context, current)
        )
        # An observed Unoccupied acquisition has no controller; that absence is
        # known independently in each context, unlike a missing context field.
        required = tuple(field for field in fields if field != "target_power" or not no_controller)
        if historical_context:
            quantity, merits = group.get("quantity"), group.get("recorded_merits")
            if (
                group.get("lot_count") != 1
                or group.get("known_payment_count") != 1
                or type(quantity) is not int
                or positive(quantity) is None
                or quantity != circuit.get("quantity")
                or type(merits) is not int
                or merits < 0
                or (merits != 0 and positive(merits) is None)
                or merits / quantity != rate
                or not context.get("player_power")
                or context["player_power"] != current.get("player_power")
                or not context.get("state")
                or not current.get("state")
                or context["state"] == current["state"]
            ):
                continue
            coverage = _map(facts.get("coverage"))
            try:
                dated = group.get("first_at") == group.get("last_at") and parse_timestamp(
                    coverage.get("start")
                ) <= parse_timestamp(group.get("last_at")) <= parse_timestamp(coverage.get("end"))
            except (TypeError, ValueError, AttributeError, OverflowError):
                dated = False
            if not dated:
                continue
        elif origin_unknown:
            if any(
                value.get("state") == "Unoccupied" and value.get("target_power") is not None
                for value in (context, current)
            ):
                continue
            if any(context.get(field) is None or current.get(field) is None for field in required):
                continue
        if not historical_context and any(
            context.get(field) is not None and current.get(field) is not None and context[field] != current[field]
            for field in fields
        ):
            continue
        return {
            "group_id": group.get("group_id"),
            "merits_per_ton": rate,
            "first_at": group.get("first_at"),
            "last_at": group.get("last_at"),
            "sale_event_ids": deepcopy(sales),
            "known_payment_count": group["known_payment_count"],
            "observed_quantity": group.get("quantity"),
            "unit_price": group.get("unit_price"),
            "origin_unknown": origin_unknown,
            "catalogue_classification": catalogue,
            "limitations": deepcopy(group.get("limitations") or []),
            "context_assumptions": [
                "same_" + field for field in required if context.get(field) is None or current.get(field) is None
            ]
            if not historical_context
            else [],
            **(
                {
                    "recorded_merits": group["recorded_merits"],
                    "historical_state": context["state"],
                    "current_state": current["state"],
                }
                if historical_context
                else {}
            ),
        }
    return None


def _timing(facts, selected, circuit, assumptions):
    timing = _map(facts.get("travel_timing"))
    admitted = set(selected.get("admissible_loadout_ids") or ())
    loadout = _map(selected.get("loadout_ref")).get("event_id")
    if loadout is not None:
        admitted.add(loadout)
    signature = selected.get("travel_signature")

    def compatible(row):
        return row.get("loadout_event_id") in admitted and (
            row.get("loadout_event_id") == loadout
            or isinstance(signature, str)
            and bool(signature)
            and row.get("travel_signature") == signature
        )

    readings = [row for row in timing.get("configurations") or () if compatible(row)]
    jump_readings = [row for row in readings if positive(row.get("jump_seconds")) is not None]
    jump = median(row["jump_seconds"] for row in jump_readings) if jump_readings else assumptions.jump_seconds
    source = _map(circuit.get("buy_port"))
    commodity = _map(_map(circuit.get("evidence")).get("purchase_quote")).get("commodity")
    stops = [
        row
        for row in timing.get("acquisitions") or ()
        if compatible(row)
        and row.get("market_id") == source.get("market_id")
        and row.get("commodity") == commodity
        and positive(row.get("seconds")) is not None
    ]
    # Docked→Undocked excludes arrival approach; retain that declared allowance
    # separately instead of replacing a complete stop with a partial measurement.
    acquisition = median(row["seconds"] for row in stops) if stops else None
    purchase_stop = assumptions.stop_seconds + acquisition if acquisition is not None else assumptions.stop_seconds
    return (
        jump,
        purchase_stop,
        {
            "jump_seconds": jump,
            "jump_basis": "received" if jump_readings else "planning_assumption",
            "jump_sample_count": sum(row.get("jump_sample_count", 0) for row in jump_readings),
            "stop_seconds": assumptions.stop_seconds,
            "purchase_handling_seconds": acquisition,
            "purchase_handling_basis": "docked_to_undocked" if stops else "included_in_stop_assumption",
            "purchase_sample_count": len(stops),
            "purchase_source_refs": [deepcopy(row.get("source_refs")) for row in stops],
        },
    )


def _route_timing(
    facts, selected, circuit, assumptions, *, first_leg_distance=None, same_system_departure=False
) -> tuple[float, dict[str, Any]] | None:
    legs = circuit.get("legs") or ()
    if not isinstance(legs, (list, tuple)) or len(legs) != 2 or any(not isinstance(leg, Mapping) for leg in legs):
        return None
    jumps, ranges, range_bases = [], [], []
    context = _map(circuit.get("source_context"))
    future_role = context.get("source_kind") == "role"
    for index, leg in enumerate(legs):
        if index == 0 and same_system_departure:
            jumps.append(0)
            ranges.append(None)
            range_bases.append("same_system")
            continue
        geometry = _map(leg.get("declared_geometry"))
        declared = positive(geometry.get("range_ly"))
        if future_role:
            reach = declared if geometry.get("status") == "conditional" else None
        else:
            reach = (
                declared
                or positive(context.get("reference_maximum_range"))
                or positive(selected.get("maximum_jump_range"))
            )
        distance = first_leg_distance if index == 0 and first_leg_distance is not None else leg.get("distance_ly")
        count = geometric_jumps(distance, reach) if reach is not None else None
        if count is None:
            return None
        jumps.append(count)
        ranges.append(reach)
        range_bases.append("declared" if declared is not None else "optimistic_native_maximum")
    jump, purchase_stop, timing = _timing(facts, selected, circuit, assumptions)
    seconds = duration(sum(jumps), jump, (purchase_stop, assumptions.stop_seconds))
    if seconds is None:
        return None
    return seconds, {**timing, "jumps": jumps, "ranges_ly": ranges, "range_bases": range_bases}


def _departure_distance(departure: Mapping[str, Any], origin: Mapping[str, Any]) -> float | None:
    start, end = departure.get("coordinates"), origin.get("coordinates")
    for coordinates in (start, end):
        if not isinstance(coordinates, (list, tuple)) or len(coordinates) != 3:
            return None
        if any(type(value) not in (int, float) for value in coordinates):
            return None
    try:
        distance = math.dist(start, end)
    except OverflowError:
        return None
    return distance if math.isfinite(distance) else None


def _trip_result(timing: tuple[float, dict[str, Any]] | None, reason: str) -> dict[str, Any]:
    if timing is None:
        return {"status": "unavailable", "duration_seconds": None, "reasons": [reason]}
    seconds, evidence = timing
    return {"status": "conditional", "duration_seconds": seconds, "timing": evidence, "reasons": []}


def estimate_trip_times(
    facts: Mapping[str, Any],
    selected: Mapping[str, Any],
    circuit: Mapping[str, Any],
    *,
    departure: Mapping[str, Any] | None,
    assumptions: TravelAssumptions = DEFAULT_ASSUMPTIONS,
) -> dict[str, Any]:
    """Estimate the initial C→A→B journey separately from a possible B→A→B repeat loop.

    The caller admits the pair and its ship. Reusing outbound range requires
    a matching planned load. A departure within A's system still takes both stops.
    """
    origin, base = _map(circuit.get("buy_port")), _map(circuit.get("base"))
    origin_address, base_address = origin.get("system_address"), base.get("system_address")
    quantity = circuit.get("quantity")
    commodity = _map(_map(circuit.get("evidence")).get("purchase_quote")).get("commodity")
    if (
        selected.get("status") != "received"
        or circuit.get("status") != "conditional"
        or type(quantity) is not int
        or quantity <= 0
        or not isinstance(commodity, str)
        or not commodity
        or any(type(address) is not int or address <= 0 for address in (origin_address, base_address))
        or origin_address == base_address
    ):
        return {
            "first_sale": _trip_result(None, "admitted_rare_route_missing"),
            "repeat": _trip_result(None, "admitted_rare_route_missing"),
        }

    repeat = _route_timing(facts, selected, circuit, assumptions)
    departure = _map(departure)
    address = departure.get("system_address")
    first = None
    reason = "trip_geometry_unavailable"
    if type(address) is not int or address <= 0:
        reason = "departure_unknown"
    elif address == origin_address:
        first = _route_timing(facts, selected, circuit, assumptions, same_system_departure=True)
    elif departure.get("outbound_load_matches") is not True:
        reason = "departure_load_unqualified"
    elif address == base_address:
        first = deepcopy(repeat)
    else:
        distance = _departure_distance(departure, origin)
        if distance is None:
            reason = "departure_coordinates_unknown"
        else:
            first = _route_timing(facts, selected, circuit, assumptions, first_leg_distance=distance)
    return {"first_sale": _trip_result(first, reason), "repeat": _trip_result(repeat, "trip_geometry_unavailable")}


def _planning_circuits(plan, selected):
    """Adapt the catalogue owner's dated offers without fabricating rarity events."""
    for proposal in plan.get("proposals") or ():
        yield _map(_map(proposal).get("circuit"))
    offers = list(plan.get("planning_offers") or ())
    alternative = plan.get("quoted_alternative")
    if isinstance(alternative, Mapping) and alternative not in offers:
        offers.append(alternative)
    for offer in offers:
        if not isinstance(offer, Mapping) or offer.get("status", "conditional") != "conditional":
            continue
        origin, target = _map(offer.get("origin")), _map(offer.get("destination"))
        if not origin or not target or origin.get("system_address") == target.get("system_address"):
            continue
        stock = offer.get("stock")
        budget = offer.get("capacity_budget", plan.get("capacity_budget", selected.get("capacity")))
        if type(stock) is not int or stock <= 0 or type(budget) is not int or budget <= 0:
            continue
        quantity = min(stock, budget)
        if type(offer.get("quantity")) is int:
            quantity = min(quantity, offer["quantity"])
        if quantity <= 0 or not offer.get("purchase_price_at"):
            continue
        distance = offer.get("distance_ly")
        yield {
            "status": "conditional",
            "quantity": quantity,
            "buy_port": origin,
            "base": target,
            "source_context": {"reference_maximum_range": selected.get("maximum_jump_range")},
            "legs": [
                {"distance_ly": distance, "declared_geometry": {"range_ly": offer.get("range_empty_ly")}},
                {"distance_ly": distance, "declared_geometry": {"range_ly": offer.get("range_laden_ly")}},
            ],
            "evidence": {
                "purchase_quote": {
                    "commodity": offer.get("commodity"),
                    "quantity": stock,
                    "price": offer.get("ask"),
                    "observed_at": offer.get("purchase_price_at"),
                },
                "sale_quote": {
                    "commodity": offer.get("commodity"),
                    "price": offer.get("bid"),
                    "observed_at": offer.get("sale_price_at"),
                },
            },
            "planning_assumptions": ["planned_empty_hold", "catalogue_rarity", *(offer.get("assumptions") or ())],
        }


def _with_latest_sale_quote(facts, circuit):
    """Use an already qualified native transaction as a dated price, not a reward."""
    try:
        anchor = parse_timestamp(facts.get("at"))
    except (ValueError, TypeError, AttributeError, OverflowError):
        return circuit
    evidence = _map(circuit.get("evidence"))
    symbol = commodity_symbol(str(_map(evidence.get("purchase_quote")).get("commodity") or ""))
    market = _map(circuit.get("base")).get("market_id")
    received = []
    for lot in facts.get("lots") or ():
        quote = _map(_map(lot).get("native_sale_quote"))
        if (
            quote.get("source") != "native_personal_sale"
            or quote.get("market_id") != market
            or commodity_symbol(str(quote.get("commodity") or "")) != symbol
            or positive(quote.get("price")) is None
        ):
            continue
        try:
            at = parse_timestamp(quote.get("observed_at"))
        except (ValueError, TypeError, AttributeError, OverflowError):
            continue
        if at <= anchor:
            received.append((at, quote))
    if not received:
        return circuit
    newest = max(at for at, _ in received)
    quotes = [quote for at, quote in received if at == newest]
    if len({quote["price"] for quote in quotes}) != 1:
        return circuit
    market_quote = _map(evidence.get("sale_quote"))
    try:
        market_at = parse_timestamp(market_quote.get("observed_at"))
    except (ValueError, TypeError, AttributeError, OverflowError):
        market_at = None
    if positive(market_quote.get("price")) is not None and market_at is not None and newest <= market_at <= anchor:
        return circuit
    return {**circuit, "evidence": {**evidence, "sale_quote": deepcopy(quotes[0])}}


def _rule_projection(facts, circuit, seconds, rules, candidate):
    """Use admitted current eligibility and the exact ports' two dated quotes."""
    if rules is None or rules.score.rare_trade is None:
        return None, "rare_reward_rule_missing"
    eligibility = _map(facts.get("eligibility"))
    current = _map(facts.get("current"))
    effect, power = current.get("effect"), current.get("player_power")
    if (
        eligibility.get("effect_eligibility") != "eligible"
        or effect not in ("acquisition", "reinforcement")
        or not isinstance(power, str)
        or not power.strip()
        or (
            effect == "acquisition"
            and (current.get("state") != "Unoccupied" or current.get("target_power") is not None)
        )
        or (
            effect == "reinforcement"
            and (not current.get("target_power") or current.get("state") in (None, "Unoccupied"))
        )
        or any(
            candidate.get(key) is not None and candidate[key] != current.get(field)
            for key, field in (
                ("pp_activity", "effect"),
                ("powerplay_state", "state"),
                ("controlling_power", "target_power"),
            )
        )
    ):
        return None, "rare_rule_context_unknown"
    evidence = _map(circuit.get("evidence"))
    purchase, sale = _map(evidence.get("purchase_quote")), _map(evidence.get("sale_quote"))
    for quote, reason in ((purchase, "rare_purchase_quote_missing"), (sale, "rare_sale_quote_missing")):
        if positive(quote.get("price")) is None:
            return None, reason
        try:
            at = parse_timestamp(quote.get("observed_at"))
            if facts.get("at") is not None and at > parse_timestamp(facts["at"]):
                return None, reason
        except (ValueError, TypeError, AttributeError, OverflowError):
            return None, reason
    if commodity_symbol(str(purchase.get("commodity") or "")) != commodity_symbol(str(sale.get("commodity") or "")):
        return None, "rare_sale_quote_missing"
    squadron = _map(_map(candidate.get("evidence")).get("squadron")).get("merits")
    projection = rare_trade_estimate(
        rules,
        quantity=circuit["quantity"],
        purchase_price=purchase["price"],
        sale_price=sale["price"],
        effect=effect,
        power=power,
        squadron_bonus=squadron,
    )
    if projection is None:
        return None, "rare_rule_context_unknown"
    try:
        rates = [merits * 3600 / seconds for merits in projection["merits"]]
    except OverflowError:
        return None, "rare_rule_context_unknown"
    if any(rate != 0 and positive(rate) is None for rate in rates):
        return None, "rare_rule_context_unknown"
    return {**projection, "merits_per_hour": rates}, None


def estimate(
    facts: Mapping[str, Any],
    selected: Mapping[str, Any],
    plan: Mapping[str, Any] | None,
    *,
    assumptions: TravelAssumptions = DEFAULT_ASSUMPTIONS,
    rules: GameRules | None = None,
    candidate: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Rank admitted single-origin plans by conditional merit rate, then duration.

    Basket and multi-origin ownership remains in rare_circuits. This first forecast
    does not allocate their shared rewards or silently use only one basket member.
    """
    result: dict[str, Any] = {
        "status": "unavailable",
        "confidence": "C",
        "quantity": None,
        "duration_seconds": None,
        "merits": None,
        "merits_per_hour": None,
        "assumptions": [],
        "reasons": [],
        "reference": None,
    }
    if selected.get("status") != "received":
        return {**result, "reasons": ["selected_ship_unavailable"]}
    eligibility = _map(facts.get("eligibility"))
    if eligibility.get("status") == "blocked" or eligibility.get("effect_eligibility") == "ineligible":
        return {**result, "status": "blocked", "reasons": list(eligibility.get("reasons") or ())}
    plan = _map(plan)
    if plan.get("status") in {"unavailable", "ineligible"}:
        return {**result, "reasons": list(plan.get("reasons") or ())}
    choices, choice_circuits = [], []
    for circuit in _planning_circuits(plan, selected):
        if rules is not None:
            circuit = _with_latest_sale_quote(facts, circuit)
        quantity = circuit.get("quantity")
        if circuit.get("status") != "conditional" or type(quantity) is not int or quantity <= 0:
            continue
        route_timing = _route_timing(facts, selected, circuit, assumptions)
        if route_timing is None:
            continue
        seconds, timing = route_timing
        reference = _reward(facts, circuit, selected)
        try:
            merits = quantity * reference["merits_per_ton"] if reference is not None else None
            rate = merits * 3600 / seconds if merits is not None else None
        except OverflowError:
            merits = rate = None
        if merits is not None and (merits != 0 and positive(merits) is None or rate != 0 and positive(rate) is None):
            merits = rate = None
        evidence = _map(circuit.get("evidence"))
        projection, missing = (
            (None, None) if rate is not None else _rule_projection(facts, circuit, seconds, rules, _map(candidate))
        )
        choices.append(
            {
                **result,
                "status": "conditional",
                "quantity": quantity,
                "duration_seconds": seconds,
                "merits": merits,
                "merits_per_hour": rate,
                "reference": reference,
                **({"rule_projection": projection} if projection is not None else {}),
                "commodity": _map(evidence.get("purchase_quote")).get("commodity"),
                "origin": deepcopy(circuit.get("buy_port")),
                "destination": deepcopy(circuit.get("base")),
                "purchase_quote": deepcopy(evidence.get("purchase_quote")),
                "sale_quote": deepcopy(evidence.get("sale_quote")),
                "timing": timing,
                "assumptions": [
                    "dated_stock_available",
                    "personal_allocation_unknown",
                    "repeat_availability_unknown",
                    "geometric_route",
                    "sale_stop_planning_assumption",
                    "approach_to_loop_base_not_included",
                    *(["optimistic_native_range"] if "optimistic_native_maximum" in timing["range_bases"] else []),
                    *(
                        ["same_unit_reward_and_payment_conditions", "reward_volume_scaling"]
                        if reference is not None
                        else []
                    ),
                    *(circuit.get("planning_assumptions") or []),
                ],
                "reasons": []
                if rate is not None or projection is not None
                else ["compatible_rare_payment_missing", *([missing] if rules is not None and missing else [])],
            }
        )
        choice_circuits.append(circuit)
    if not choices:
        return {**result, "reasons": ["admitted_rare_route_missing"]}
    best = max(
        range(len(choices)),
        key=lambda index: (
            choices[index]["merits_per_hour"] is not None,
            choices[index]["merits_per_hour"] or 0,
            bool(choices[index].get("rule_projection")),
            (choices[index].get("rule_projection") or {}).get("merits_per_hour", [0])[0],
            -choices[index]["duration_seconds"],
        ),
    )
    chosen = choices[best]
    # A dated what-if is attached only after route selection. It never supplies
    # the current gain/rate or changes the route's ranking.
    if (
        chosen["merits_per_hour"] is None
        and not chosen.get("rule_projection")
        and eligibility.get("effect_eligibility") == "eligible"
    ):
        historical = _reward(facts, choice_circuits[best], selected, historical_context=True)
        if historical is not None:
            merits = historical["recorded_merits"]
            try:
                rate = merits * 3600 / chosen["duration_seconds"]
            except OverflowError:
                rate = None
            if (merits == 0 and rate == 0) or positive(rate) is not None:
                chosen["historical_projection"] = {
                    "merits": merits,
                    "merits_per_hour": rate,
                    "quantity": chosen["quantity"],
                    "duration_seconds": chosen["duration_seconds"],
                    "reference": historical,
                }
    return chosen
