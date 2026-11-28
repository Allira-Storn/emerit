# SPDX-License-Identifier: GPL-3.0-or-later
"""Compose bounded catalogue origins and local buyers in one read snapshot."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from copy import deepcopy
from datetime import datetime
from typing import Any

from emerit import (
    market_selection,
    rare_buyer_discovery,
    rare_identity,
    rare_origin_discovery,
    rare_remote_forecast,
    rare_ship_plan,
)
from emerit.powerplay import iso_utc


def _personal_sale_proof(proof: Any, quote: Any, scope: str, system_address: Any) -> bool:
    """Accept only the canonical proof for this exact price and commander."""
    if not isinstance(proof, Mapping) or not isinstance(quote, Mapping):
        return False
    integers = ("sale_event_id", "dock_event_id", "system_address", "market_id", "price", "quantity")
    if any(type(proof.get(key)) is not int or proof[key] <= 0 for key in integers):
        return False
    return bool(
        proof.get("version") == "native_sale_1"
        and proof["dock_event_id"] != proof["sale_event_id"]
        and type(system_address) is int
        and proof["system_address"] == system_address
        and proof.get("scope") == scope
        and quote.get("source") == "native_personal_sale"
        and all(
            type(quote.get(key)) is int and quote[key] == proof[key] for key in ("sale_event_id", "market_id", "price")
        )
        and isinstance(proof.get("commodity"), str)
        and proof["commodity"] == quote.get("commodity")
        and isinstance(proof.get("observed_at"), str)
        and proof["observed_at"] == quote.get("observed_at")
    )


def _scope_personal_quotes(facts: Any, selected: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Keep a native sale price only for the selected commander's scope."""
    if not isinstance(facts, Mapping):
        return None
    key = selected.get("selection_key")
    scope = key[1] if isinstance(key, (tuple, list)) and len(key) == 4 else None
    scopes = facts.get("forecast_sale_scopes")
    proofs = facts.get("forecast_sale_proofs")
    if not isinstance(scope, str) or len(scope) != 64 or not isinstance(scopes, Mapping):
        return None
    result = deepcopy(dict(facts))
    lots = result.get("lots")
    if not isinstance(lots, (list, tuple)):
        return result
    for lot in lots:
        if not isinstance(lot, dict):
            continue
        sale, quote = lot.get("sale_event_id"), lot.get("native_sale_quote")
        if not isinstance(quote, Mapping):
            continue
        proof = proofs.get(sale) if isinstance(proofs, Mapping) and type(sale) is int else None
        if (
            type(sale) is not int
            or quote.get("sale_event_id") != sale
            or scopes.get(sale) != scope
            or not _personal_sale_proof(proof, quote, scope, facts.get("system_address"))
        ):
            lot.pop("native_sale_quote", None)
    return result


def read(
    conn: sqlite3.Connection,
    rules: Any,
    *,
    now: datetime,
    power: str,
    departure_address: int,
    selected: Mapping[str, Any],
    selection: market_selection.Snapshot,
    checkpoint: Callable[[], None],
    role_snapshot: Any = None,
    role_context: Any = None,
    facts_for_b: Callable[[int], Mapping[str, Any] | None] | None = None,
    facts_for_bs: Callable[[tuple[int, ...], Any], Mapping[str, Any]] | None = None,
    hypothetical_departure: bool = False,
    shared_witnesses: rare_identity.Witnesses | None = None,
) -> dict[str, Any]:
    """Examine a bounded partial catalogue; the caller owns cancellation and publication."""
    if type(hypothetical_departure) is not bool:
        raise ValueError("Invalid hypothetical departure option")
    if role_context is not None and (
        role_context.status != "received"
        or role_context.planning.future_budget is None
        or selected.get("source_kind") != "role"
        or selected.get("role_identity") != role_context.semantic_key
        or facts_for_b is not None
        or facts_for_bs is not None
    ):
        raise ValueError("Invalid future rare role")
    if facts_for_b is not None and facts_for_bs is not None:
        raise ValueError("Conflicting rare-measurement readers")
    conn.execute("SAVEPOINT rare_remote_search")
    try:
        budget = rare_buyer_discovery.SharedRarityBudget(strict_probe=True)
        witnesses = (
            shared_witnesses
            if shared_witnesses is not None and shared_witnesses.scan_limits is not None
            else rare_identity.Witnesses()
        )
        limits = []

        def extra_symbols():
            if witnesses.scan_limits is None:
                rare_ship_plan.capture_witnesses(
                    conn,
                    iso_utc(now),
                    limits,
                    checkpoint,
                    witnesses,
                    budget=budget.share(3 if facts_for_bs is not None else 2),
                    strict_sql_errors=True,
                )
            else:
                limits.extend(witnesses.scan_limits)
            return witnesses.additional_symbols(conn, rare_ship_plan.MAX_BUYER_PREFILTER_SYMBOLS, checkpoint)

        origins = rare_origin_discovery.read(
            conn,
            now=now,
            departure_address=departure_address,
            extra_symbols=extra_symbols,
            selected=selected,
            selection=selection,
            checkpoint=checkpoint,
        )
        result: dict[str, Any] = {
            "status": "empty" if origins["status"] == "conditional" else origins["status"],
            "departure": origins.get("departure"),
            "ship_key": selected.get("selection_key"),
            "power": power,
            "source_at": iso_utc(now),
            "purchase": None,
            "best": None,
            "reasons": list(origins.get("reasons") or []),
            "coverage": {"complete": False, "origins": origins.get("coverage"), "purchases_examined": 0},
        }
        if limits:
            result["coverage"]["identity_limits"] = list(dict.fromkeys(limits))
        if role_context is not None:
            result.update(source_kind="role", role_identity=role_context.semantic_key)
            _budget, budget_reason = rare_remote_forecast.role_purchase_budget(role_context)
            if budget_reason is not None:
                result["reasons"].append(budget_reason)
                result["status"] = "unavailable"
        if not origins.get("departure"):
            return result
        departure = {
            **origins["departure"],
            "outbound_load_matches": role_context is None and not hypothetical_departure,
        }
        purchases = origins.get("purchases") or ()
        origins_by_good = ((purchase["market_id"], purchase["commodity"]) for purchase in purchases)
        identifications = (
            rare_buyer_discovery.read_identities(
                conn,
                origins_by_good,
                now,
                budget.share(2) if facts_for_bs is not None else budget,
                checkpoint,
                witnesses=witnesses,
            )
            if purchases
            else None
        )
        observations = []
        for purchase in purchases:
            checkpoint()
            observed = rare_buyer_discovery.read(
                conn,
                rules,
                now=now,
                power=power,
                purchase=purchase,
                selected=selected,
                selection=selection,
                checkpoint=checkpoint,
                rarity_budget=budget,
                identifications=identifications,
            )
            result["coverage"]["purchases_examined"] += 1
            if result["purchase"] is None and observed.get("purchase") is not None:
                result["purchase"] = observed["purchase"]
                result["status"] = "unavailable"
            observations.append(observed)
        facts_by_system: Mapping[int, Any] = {}
        if facts_for_bs is not None:
            addresses = tuple(
                dict.fromkeys(
                    port["system_address"]
                    for observed in observations
                    for offer in observed.get("offers") or ()
                    if isinstance(offer, Mapping)
                    and isinstance((port := offer.get("port")), Mapping)
                    and type(port.get("system_address")) is int
                    and port["system_address"] > 0
                )
            )
            if addresses:
                receipt = facts_for_bs(addresses, budget)
                checkpoint()
                if not isinstance(receipt, Mapping) or not isinstance(receipt.get("facts_by_system"), Mapping):
                    raise TypeError("Invalid rare-measurement receipt")
                facts_by_system = receipt["facts_by_system"]
                coverage = receipt.get("coverage")
                coverage = dict(coverage) if isinstance(coverage, Mapping) else {"complete": False, "reasons": []}
                selected_key = selected.get("selection_key")
                scope = selected_key[1] if isinstance(selected_key, (tuple, list)) and len(selected_key) == 4 else None
                missing_proof = False
                for facts in facts_by_system.values():
                    if not isinstance(facts, Mapping) or not isinstance(scope, str):
                        continue
                    scopes, proofs = facts.get("forecast_sale_scopes"), facts.get("forecast_sale_proofs")
                    if not isinstance(scopes, Mapping):
                        continue
                    for lot in facts.get("lots") or ():
                        if not isinstance(lot, Mapping):
                            continue
                        sale, quote = lot.get("sale_event_id"), lot.get("native_sale_quote")
                        if type(sale) is not int or scopes.get(sale) != scope or not isinstance(quote, Mapping):
                            continue
                        proof = proofs.get(sale) if isinstance(proofs, Mapping) else None
                        if not _personal_sale_proof(proof, quote, scope, facts.get("system_address")):
                            missing_proof = True
                            break
                if missing_proof:
                    coverage["complete"] = False
                    coverage["reasons"] = list(
                        dict.fromkeys([*(coverage.get("reasons") or []), "personal_sale_proof_missing"])
                    )
                result["coverage"]["measurements"] = coverage
        choices = []
        for observed in observations:
            for offer in observed.get("offers") or ():
                checkpoint()
                if not isinstance(offer, Mapping):
                    continue
                port = offer.get("port")
                address = port.get("system_address") if isinstance(port, Mapping) else None
                one = {**observed, "offers": [offer]}
                scoped_facts = (
                    _scope_personal_quotes(facts_by_system[address], selected)
                    if type(address) is int and address in facts_by_system
                    else None
                )
                projected = rare_remote_forecast.estimate(
                    one,
                    selected,
                    departure=departure,
                    rules=rules,
                    power=power,
                    now=now,
                    role_snapshot=role_snapshot,
                    **({"role_context": role_context} if role_context is not None else {}),
                    **({"facts_b": scoped_facts} if scoped_facts is not None else {}),
                )
                if role_context is not None:
                    for reason in projected.get("reasons") or ():
                        if reason in {"future_budget_unknown", "future_budget_invalid", "future_budget_zero"}:
                            if reason not in result["reasons"]:
                                result["reasons"].append(reason)
                best = projected.get("best")
                if best is None:
                    continue
                sale_quote = (best.get("forecast") or {}).get("sale_quote") or {}
                if scoped_facts is not None and sale_quote.get("source") == "native_personal_sale":
                    proofs = scoped_facts.get("forecast_sale_proofs")
                    sale_id = sale_quote.get("sale_event_id")
                    proof = proofs.get(sale_id) if isinstance(proofs, Mapping) else None
                    scope_key = selected.get("selection_key")
                    scope = scope_key[1] if isinstance(scope_key, (tuple, list)) and len(scope_key) == 4 else None
                    if isinstance(scope, str) and _personal_sale_proof(proof, sale_quote, scope, address):
                        best["personal_sale_proof"] = deepcopy(proof)
                best["purchase"] = observed.get("purchase")
                choices.append((best, one))
        if choices:
            best, observed = min(choices, key=lambda choice: rare_remote_forecast.ranking_key(choice[0]))
            if facts_for_b is not None:
                checkpoint()
                address = best["offer"]["port"]["system_address"]
                facts = facts_for_b(address)
                if facts is not None:
                    candidate = rare_remote_forecast.estimate(
                        observed,
                        selected,
                        departure=departure,
                        rules=rules,
                        power=power,
                        now=now,
                        role_snapshot=role_snapshot,
                        facts_b=facts,
                    ).get("best")
                    if candidate is not None:
                        candidate["purchase"] = observed.get("purchase")
                        best = candidate
            result["best"] = best
            result["status"] = "conditional"
        return result
    finally:
        conn.execute("RELEASE rare_remote_search")
