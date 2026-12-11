# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Evidence for a sale's channel, local legality and identifiable supplier."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from typing import Any

from emerit import terms
from emerit.catalog import commodity_symbol
from emerit.i18n import N_, Lang
from emerit.rules import GameRules, load_rules

RESET = frozenset(
    {
        "CargoTransfer",
        "CollectCargo",
        "EjectCargo",
        "MiningRefined",
        "ColonisationContribution",
        "PowerplayCollect",
        "PowerplayDeliver",
        "Died",
        "LoadGame",
        "Shutdown",
        "ShipyardSwap",
        "ShipyardNew",
        "NewCommander",
        "ClearSavedGame",
        "MissionCompleted",
        "MissionAccepted",
        "MissionFailed",
        "MissionAbandoned",
        "Synthesis",
        "BuyDrones",
        "SellDrones",
        "SearchAndRescue",
    }
)
RECEIPTS = RESET | {"MarketBuy", "Cargo"}
FLAGS = ("StolenGoods", "IllegalGoods", "BlackMarket")
EFFECTS = {
    "lawful_black": N_("Vente au marché noir d’une faction légale. Sa sécurité et son influence devraient diminuer."),
    "criminal_black": N_(
        "Vente au marché noir d’une faction criminelle. Sa sécurité et son influence devraient augmenter."
    ),
    "criminal_open": N_("La faction criminelle accepte le fret volé sur son marché ordinaire."),
}


@cache
def _legal_flags_transition() -> str:
    return load_rules().power_kills.legacy_crime_until


def sale_legality(data: Mapping[str, Any], at: str) -> bool | None:
    flags = [data.get(k) for k in FLAGS]
    if any(value is True for value in flags):
        return False
    if "IllegalGoods" not in data and at and at[:10] < _legal_flags_transition():
        flags[1] = False
    return True if all(value is False for value in flags) else None


@dataclass
class SourceLot:
    """Track only a purchase made from an empty ship, until a conflicting movement."""

    empty: bool = False
    source: str | None = None
    symbol: str = ""
    count: int = 0

    def forget(self) -> None:
        self.empty, self.source, self.symbol, self.count = False, None, "", 0

    def observe(self, event: str, data: Mapping[str, Any], source: str | None) -> str | None:
        n = data.get("Count")
        if event == "Cargo" and data.get("Vessel") in (None, "Ship"):
            if type(n) is not int or n != self.count:
                self.forget()
            if self.source and isinstance(data.get("Inventory"), list):
                matching = [
                    item
                    for item in data["Inventory"]
                    if isinstance(item, dict) and commodity_symbol(str(item.get("Name") or "")) == self.symbol
                ]
                if len(matching) != 1 or matching[0].get("Count") != self.count:
                    self.forget()
            self.empty = type(n) is int and n == 0 and ("Inventory" not in data or data["Inventory"] == [])
            return None
        if event in RESET:
            self.forget()
        if event not in ("MarketBuy", "MarketSell"):
            return None
        key = commodity_symbol(data["Type"]) if isinstance(data.get("Type"), str) else ""
        if type(n) is not int or n <= 0 or not key:
            self.forget()
            return None
        if event == "MarketBuy" and source and (self.empty or (self.source == source and self.symbol == key)):
            self.source, self.symbol, self.empty = source, key, False
            self.count += n
            return None
        if event == "MarketSell" and self.source and key == self.symbol and n <= self.count:
            origin = self.source
            self.count -= n
            if self.count == 0:
                self.forget()
                self.empty = True
            return origin
        self.forget()
        return None


def port_type(raw: Any, rules: GameRules) -> str | None:
    key = terms.canonical("government", raw)
    if key in rules.criminal_port_governments:
        return "criminal"
    if key in rules.lawful_port_governments:
        return "lawful"
    return None


def sale(data: Mapping[str, Any], port: str | None, source: str | None) -> dict[str, Any]:
    facts = {key: data[key] for key in FLAGS if type(data.get(key)) is bool}
    illicit = facts.get("StolenGoods") is True or facts.get("IllegalGoods") is True
    if facts.get("BlackMarket") is True and illicit and port in ("criminal", "lawful"):
        facts["effect"] = port + "_black"
        if source and port == "lawful":
            facts["supplier"] = source
    if facts.get("BlackMarket") is False and facts.get("StolenGoods") is True and port == "criminal":
        facts["effect"] = "criminal_open"
    return facts


def description(data: Mapping[str, Any], lang: Lang) -> list[str]:
    parts = []
    for key, yes, no in (
        ("StolenGoods", N_("Fret volé"), N_("Fret non volé")),
        ("IllegalGoods", N_("Marchandise interdite à ce port"), N_("Marchandise autorisée à ce port")),
        ("BlackMarket", N_("Marché noir"), N_("Marché ordinaire")),
    ):
        if key in data:
            parts.append(lang.tr(yes if data[key] else no))
    if effect := data.get("effect"):
        parts.append(lang.tr(EFFECTS[effect]))
    if data.get("supplier"):
        parts.append(
            lang.tr("La vente devrait bénéficier à l’économie de la faction fournisseuse {0}.").format(data["supplier"])
        )
    return parts
