# SPDX-License-Identifier: GPL-3.0-or-later
"""Dated, bounded per-seller projections over one caller-owned snapshot."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from emerit import rare_buyer_discovery, rare_nearby, rare_remote_forecast, rare_remote_search
from emerit.powerplay import iso_utc

MAX_REQUESTED = 512
MAX_EXAMINED = 16
MAX_PERSONAL_ADDRESSES = 80


def key(offer: rare_nearby.Offer) -> tuple[int, int, str]:
    return offer.system_address, offer.market_id, offer.commodity


@dataclass(frozen=True, slots=True)
class Request:
    nearby: rare_nearby.Result
    offers: tuple[rare_nearby.Offer, ...]
    panel_token: str
    nonce: int
    revision: int
    mode: str
    context_stamp: tuple[Any, ...]

    def checked(self) -> Request:
        if (
            not isinstance(self.nearby, rare_nearby.Result)
            or not isinstance(self.panel_token, str)
            or not 1 <= len(self.panel_token) <= 128
            or type(self.nonce) is not int
            or self.nonce <= 0
            or type(self.revision) is not int
            or self.revision < 0
            or self.mode not in ("visible_batch", "selected_row", "continuation_batch")
            or type(self.context_stamp) is not tuple
            or type(self.offers) is not tuple
            or len(self.offers) > MAX_REQUESTED
            or (self.mode == "selected_row" and len(self.offers) != 1)
            or (self.mode == "continuation_batch" and not 1 <= len(self.offers) <= MAX_EXAMINED)
            or any(not isinstance(item, rare_nearby.Offer) for item in self.offers)
        ):
            raise ValueError("Invalid seller estimate request")
        all_offers = self.nearby.seller_offers
        all_leads = self.nearby.seller_leads
        if type(all_offers) is not tuple or type(all_leads) is not tuple:
            raise ValueError("Seller catalogue snapshot unavailable")
        allowed = (*all_offers, *all_leads)
        identities = tuple(key(item) for item in self.offers)
        if len(set(identities)) != len(identities) or any(item not in allowed for item in self.offers):
            raise ValueError("Seller request differs from admitted list")
        if any(
            type(address) is not int
            or address <= 0
            or type(market) is not int
            or market <= 0
            or not isinstance(symbol, str)
            or not symbol
            or len(symbol) > 128
            or not symbol.isascii()
            or symbol != symbol.casefold()
            for address, market, symbol in identities
        ):
            raise ValueError("Invalid seller identity")
        return self


def _rate(best: Mapping[str, Any]) -> tuple[float | None, str | None]:
    forecast = best.get("forecast") or {}
    measured = forecast.get("merits_per_hour")
    projection = forecast.get("rule_projection") or {}
    model = projection.get("merits_per_hour")

    def valid(value: Any) -> float | None:
        if type(value) not in (int, float):
            return None
        try:
            number = float(value)
            return number if math.isfinite(number) and number >= 0 else None
        except OverflowError:
            return None

    value = valid(measured)
    if value is not None:
        return value, "measured"
    value = valid(model[0]) if isinstance(model, (tuple, list)) and model else None
    return (value, "model_c") if value is not None else (None, None)


def read(
    conn: Any,
    request: Request,
    rules: Any,
    *,
    now: datetime,
    power: str,
    selected: Mapping[str, Any],
    selection: Any,
    checkpoint: Callable[[], None],
    role_context: Any = None,
    facts_for_bs: Callable[[tuple[int, ...], Any], Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Re-admit seller quotes and project a bounded subset on the same connection.

    The caller owns the snapshot, cooperative deadline, source and UI admission.
    Seller identities are re-admitted, not represented as continuous quote IDs.
    """
    request.checked()
    if role_context is not None and facts_for_bs is not None:
        raise ValueError("Future roles cannot borrow personal measurements")
    checkpoint()
    center, coordinates = rare_nearby._resolve_center(conn, request.nearby.center_name, checkpoint=checkpoint)
    if (
        center["system_address"] != request.nearby.center_address
        or center["name"] != request.nearby.center_name
        or tuple(coordinates) != request.nearby.center_coordinates
    ):
        raise ValueError("Seller departure changed")
    departure = {
        "system_address": center["system_address"],
        "system_name": center["name"],
        "coordinates": tuple(coordinates),
        "outbound_load_matches": False,
    }
    rows = []
    discoveries = []
    shared = rare_buyer_discovery.SharedRarityBudget(strict_probe=True)
    identifications = None
    examined = 0
    for index, item in enumerate(request.offers):
        checkpoint()
        row = {
            "key": key(item),
            "status": "not_examined_budget",
            "reason": "purchase_limit",
            "rate": None,
            "rate_source": None,
            "rank_key": None,
            "best": None,
            "coverage": None,
        }
        rows.append(row)
        if index >= MAX_EXAMINED:
            continue
        examined += 1
        if item.kind != "offer" or item.station_closed is True or item.seller_identity_confirmed is False:
            row.update(status="unavailable", reason="seller_not_confirmed")
            continue
        quote = rare_buyer_discovery._quote(conn, item.market_id, item.commodity, now)
        if (
            quote is None
            or item.quote_not_unique
            or any(
                quote.get(name) != expected
                for name, expected in (
                    ("buy_price", item.price),
                    ("supply", item.stock),
                    ("observed_at", item.quote_at),
                    ("source", item.quote_source),
                )
            )
        ):
            row.update(status="quote_changed", reason="quote_changed_or_unavailable")
            continue
        if quote.get("last_confirmed_at") != item.confirmed_at:
            row.update(status="quote_changed", reason="confirmation_changed")
            continue
        if identifications is None:
            sellers = (
                (offer.market_id, offer.commodity) for offer in request.offers[:MAX_EXAMINED] if offer.kind == "offer"
            )
            identifications = rare_buyer_discovery.read_identities(
                conn, sellers, now, shared.share(2) if facts_for_bs is not None else shared, checkpoint
            )
        observed = rare_buyer_discovery.read(
            conn,
            rules,
            now=now,
            power=power,
            purchase={
                "system_address": item.system_address,
                "market_id": item.market_id,
                "commodity": item.commodity,
                "observation_id": quote["obs_id"],
            },
            selected=selected,
            selection=selection,
            checkpoint=checkpoint,
            rarity_budget=shared,
            identifications=identifications,
            include_all_admitted=True,
            priority_order=True,
        )
        coverage = observed.get("coverage")
        row["coverage"] = dict(coverage) if isinstance(coverage, Mapping) else {}
        purchase = observed.get("purchase")
        port = purchase.get("port") if isinstance(purchase, Mapping) else None
        if isinstance(port, Mapping) and (
            port.get("system_name") != item.system
            or port.get("station_name") != item.station
            or port.get("coordinates") != item.coordinates
            or port.get("approach_ls") != item.approach_ls
        ):
            row.update(status="unavailable", reason="seller_location_changed")
            continue
        reasons = observed.get("reasons") or ()
        refusals = row["coverage"].get("refusals") or {}
        if reasons:
            reason = reasons[0]
        elif observed.get("offers"):
            reason = "rate_unavailable"
        elif observed.get("leads"):
            reason = "buyer_eligibility_unknown"
        elif isinstance(refusals, Mapping) and refusals.get("buyer_rarity_unverified"):
            reason = "buyer_evidence_incomplete"
        else:
            reason = "no_admitted_buyer"
        row.update(status="unavailable", reason=reason)
        if not isinstance(purchase, Mapping):
            continue
        row["coverage"]["eligible_admitted"] = len(observed.get("offers") or ())
        row["coverage"]["eligible_evaluated"] = 0
        discoveries.append((row, observed))
    # Preserve the former five-per-purchase personal acquisition priority before
    # considering the additional admitted buyers. A bounded reader must not
    # interpret an address outside its request as an absent personal measure.
    ordered = []
    for additional in (False, True):
        for _, observed in discoveries:
            offers = observed.get("offers") or ()
            for offer in offers[5:] if additional else offers[:5]:
                if (
                    isinstance(offer, Mapping)
                    and isinstance((port := offer.get("port")), Mapping)
                    and type(port.get("system_address")) is int
                    and port["system_address"] > 0
                ):
                    ordered.append(port["system_address"])
    all_addresses = tuple(dict.fromkeys(ordered))
    addresses = all_addresses[:MAX_PERSONAL_ADDRESSES]
    facts, personal = (
        {},
        {
            "complete": False,
            "requested": len(addresses),
            "examined": 0,
            "reasons": ["personal_measurements_unavailable"],
        },
    )
    if addresses and facts_for_bs is not None:
        received = facts_for_bs(addresses, shared)
        checkpoint()
        if not isinstance(received, Mapping) or not isinstance(received.get("facts_by_system"), Mapping):
            raise TypeError("Invalid personal measurement receipt")
        facts = received["facts_by_system"]
        coverage = received.get("coverage")
        personal = dict(coverage) if isinstance(coverage, Mapping) else personal
        selected_key = selected.get("selection_key")
        scope = selected_key[1] if isinstance(selected_key, (tuple, list)) and len(selected_key) == 4 else None
        for fact in facts.values():
            if not isinstance(fact, Mapping):
                continue
            scopes, proofs = fact.get("forecast_sale_scopes"), fact.get("forecast_sale_proofs")
            if not isinstance(scopes, Mapping):
                continue
            for lot in fact.get("lots") or ():
                if not isinstance(lot, Mapping):
                    continue
                sale, quote = lot.get("sale_event_id"), lot.get("native_sale_quote")
                if type(sale) is int and scopes.get(sale) == scope and isinstance(quote, Mapping):
                    proof = proofs.get(sale) if isinstance(proofs, Mapping) else None
                    if not rare_remote_search._personal_sale_proof(proof, quote, scope, fact.get("system_address")):
                        personal["complete"] = False
                        personal["reasons"] = list(
                            dict.fromkeys([*(personal.get("reasons") or []), "personal_sale_proof_missing"])
                        )
    personal["applicability"] = "not_applicable" if role_context is not None else "applicable"
    personal["requested_total"] = len(all_addresses)
    personal["not_requested"] = len(all_addresses) - len(addresses)
    if personal["not_requested"]:
        personal["complete"] = False
        personal["reasons"] = list(dict.fromkeys([*(personal.get("reasons") or ()), "address_input_limit"]))
    for row, observed in discoveries:
        row["batch_personal_coverage"] = dict(personal)
        if isinstance(row["batch_personal_coverage"].get("reasons"), list):
            row["batch_personal_coverage"]["reasons"] = list(row["batch_personal_coverage"]["reasons"])
        row["batch_personal_coverage_at"] = iso_utc(now)
        choices = []
        for offer in observed.get("offers") or ():
            checkpoint()
            port = offer.get("port") if isinstance(offer, Mapping) else None
            address = port.get("system_address") if isinstance(port, Mapping) else None
            scoped = (
                rare_remote_search._scope_personal_quotes(facts.get(address), selected) if address in facts else None
            )
            projected = rare_remote_forecast.estimate(
                {**observed, "offers": [offer]},
                selected,
                departure=departure,
                rules=rules,
                power=power,
                now=now,
                **({"role_context": role_context} if role_context is not None else {}),
                **({"facts_b": scoped} if scoped is not None else {}),
            )
            row["coverage"]["eligible_evaluated"] += 1
            best = projected.get("best")
            if best is not None:
                sale_quote = (best.get("forecast") or {}).get("sale_quote") or {}
                if scoped is not None and sale_quote.get("source") == "native_personal_sale":
                    proofs = scoped.get("forecast_sale_proofs")
                    sale_id = sale_quote.get("sale_event_id")
                    proof = proofs.get(sale_id) if isinstance(proofs, Mapping) else None
                    selected_key = selected.get("selection_key")
                    scope = (
                        selected_key[1] if isinstance(selected_key, (tuple, list)) and len(selected_key) == 4 else None
                    )
                    if isinstance(scope, str) and rare_remote_search._personal_sale_proof(
                        proof, sale_quote, scope, address
                    ):
                        best["personal_sale_proof"] = dict(proof)
                choices.append(best)
        if choices:
            best = min(choices, key=rare_remote_forecast.ranking_key)
            rate, source = _rate(best)
            row.update(
                status="known_zero" if rate == 0 else "estimated" if rate is not None else "unavailable",
                reason=None if rate is not None else "rate_unavailable",
                rate=rate,
                rate_source=source,
                rank_key=rare_remote_forecast.ranking_key(best) if rate is not None else None,
                best=best,
            )
    return {
        "status": "completed",
        "at": iso_utc(now),
        "rows": tuple(rows),
        "actions_current": False,
        "coverage": {
            "complete": False,
            "requested": len(rows),
            "examined": examined,
            "not_examined_budget": len(rows) - examined,
            "personal": personal,
        },
    }
