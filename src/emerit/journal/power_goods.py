# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Keep only the Power resources relevant to Odyssey hand-ins in the local journal index."""

from __future__ import annotations

from collections import Counter
from typing import Any

# Journal symbols, not localized names. Source and exclusions are documented in docs/strategy.md.
_DATA = frozenset(
    {
        "powerclassifieddata",
        "poweremployeedata",
        "powerfinancialrecords",
        "powerpropagandadata",
        "powerresearchdata",
    }
)
_ITEMS = frozenset(
    {
        "poweragriculture",
        "powercomputer",
        "powerelectronics",
        "powerequipment",
        "powerexperiment",
        "powerextraction",
        "powerindustrial",
        "powerinventory",
        "powermedical",
        "powermisccomputer",
        "powermiscindust",
        "powerplaymilitary",
        "powerpower",
        "powerresearch",
        "powersecurity",
    }
)
_SYMBOLS = _DATA | _ITEMS
_MOVES = {
    "TransferMicroResources": "Transfers",
    "BuyMicroResources": "MicroResources",
    "SellMicroResources": "MicroResources",
    "TradeMicroResources": "Offered",
    "DropItems": "Items",
}
RECEIPT = "DeliverPowerMicroResources"
EVENTS = frozenset({"BackpackChange", "ShipLocker", RECEIPT, *_MOVES})


def _symbol(name: Any) -> str:
    if not isinstance(name, str) or len(name) > 64 or not name.isascii():
        return ""
    name = name.lower()
    if name.startswith("$") and name.endswith("_name;"):
        name = name[1:-6]
    return name if name in _SYMBOLS else ""


def delivery_symbol(value: Any) -> str:
    """A PowerplayDeliver for a known on-foot symbol never unloads the ship's cargo hold."""
    return _symbol(value)


def _counts(rows: Any, allowed: frozenset[str]) -> list[dict[str, Any]] | None:
    if not isinstance(rows, list):
        return None
    counts: Counter[str] = Counter()
    for row in rows:
        if not isinstance(row, dict):
            return None
        name = _symbol(row.get("Name"))
        if not name:
            continue
        count = row.get("Count")
        if (
            name not in allowed
            or type(count) is not int
            or count <= 0
            or counts[name] + count > 2**31 - 1
            or row.get("MissionID")
        ):
            return None
        counts[name] += count
    return [{"Name": key, "Count": value} for key, value in counts.items()]


def project(ev: dict[str, Any]) -> dict[str, Any] | None:
    """An empty movement is a break in provenance. A complete empty locker is positive evidence."""
    event = ev["event"]
    header = {"timestamp": ev.get("timestamp"), "event": event}
    if event == RECEIPT:
        rows, total = ev.get("MicroResources"), ev.get("TotalCount")
        amounts = _counts(rows, _SYMBOLS)
        if not amounts or type(total) is not int or sum(x["Count"] for x in amounts) != total:
            return header
        for row in rows:
            expected = "Data" if _symbol(row.get("Name")) in _DATA else "Item"
            if row.get("Category") != expected:
                return header
        for item in amounts:
            item["Category"] = "Data" if item["Name"] in _DATA else "Item"
        return {**header, "MicroResources": amounts, "TotalCount": total}
    if event in _MOVES:
        # A purchase, loss or transfer can mimic a pickup. Only its occurrence is relevant.
        rows = ev.get(_MOVES[event], [])
        if _symbol(ev.get("Name")) or _symbol(ev.get("Received")):
            return header
        if isinstance(rows, list) and any(isinstance(row, dict) and _symbol(row.get("Name")) for row in rows):
            return header
        return None
    if event == "ShipLocker":
        if "Items" not in ev and "Data" not in ev:
            return None  # The journal may only announce the separate locker file. Never read it.
        items, data = _counts(ev.get("Items"), _ITEMS), _counts(ev.get("Data"), _DATA)
        if items is None or data is None:
            return header
        return {**header, "Items": items, "Data": data}
    added, removed = _counts(ev.get("Added", []), _SYMBOLS), _counts(ev.get("Removed", []), _SYMBOLS)
    if added is None or removed is None:
        return header
    if not added and not removed:
        return None
    return {**header, "Added": added, "Removed": removed}
