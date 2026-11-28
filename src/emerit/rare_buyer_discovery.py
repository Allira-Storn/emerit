# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded local buyer quotes for one revalidated rare-goods purchase."""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from itertools import zip_longest
from typing import Any

from emerit import market_selection, rare_catalogue_plan, rare_eligibility, rare_identity
from emerit.journal.market_snapshot import rarity_items
from emerit.market_facts import MarketRarityEvidence, MarketRarityReader, RarityBudget, RarityReadUsage
from emerit.powerplay import activity_for, iso_utc, parse_timestamp, stored_powers
from emerit.rare_ship_plan import _identity_facts
from emerit.storage import repo

MAX_BUYERS = 32
MAX_PROPOSALS = 5
_QUERY = (
    "SELECT obs_id, market_id FROM market_observations INDEXED BY ix_market_latest_buyer_commodity_date "
    "WHERE commodity = ? AND is_latest = 1 AND sell_price > 0 "
    "ORDER BY observed_at DESC, market_id ASC, obs_id DESC LIMIT 33"
)


@dataclass
class SharedRarityBudget:
    """A single worker's cumulative P0 allowance across several purchases."""

    limit: RarityBudget = field(default_factory=RarityBudget)
    anchors_used: int = 0
    payloads_used: int = 0
    compressed_used: int = 0
    decompressed_used: int = 0
    strict_probe: bool = False
    parent: SharedRarityBudget | None = field(default=None, repr=False)

    def _physical_remaining(self) -> RarityBudget:
        if (
            not isinstance(self.limit, RarityBudget)
            or any(
                type(count) is not int or count < 0
                for count in (self.anchors_used, self.payloads_used, self.compressed_used, self.decompressed_used)
            )
            or type(self.strict_probe) is not bool
            or (self.parent is not None and not isinstance(self.parent, SharedRarityBudget))
        ):
            raise ValueError("Invalid shared rarity budget")
        available = replace(
            self.limit,
            anchors=max(0, self.limit.anchors - self.anchors_used),
            payloads=max(0, self.limit.payloads - self.payloads_used),
            compressed_bytes=max(0, self.limit.compressed_bytes - self.compressed_used),
            decompressed_bytes=max(0, self.limit.decompressed_bytes - self.decompressed_used),
        )
        if self.parent is not None:
            parent = self.parent._physical_remaining()
            available = replace(
                available,
                anchors=min(available.anchors, parent.anchors),
                payloads=min(available.payloads, parent.payloads),
                compressed_bytes=min(available.compressed_bytes, parent.compressed_bytes),
                decompressed_bytes=min(available.decompressed_bytes, parent.decompressed_bytes),
            )
        return available

    def remaining(self) -> RarityBudget:
        available = self._physical_remaining()
        if self.strict_probe:
            available = replace(available, decompressed_bytes=max(0, available.decompressed_bytes - 1))
        return available

    def share(self, slots: int) -> SharedRarityBudget:
        if type(slots) is not int or slots <= 0:
            raise ValueError("Invalid seller budget share")
        available = self._physical_remaining()
        return SharedRarityBudget(
            limit=replace(
                available,
                anchors=available.anchors // slots,
                payloads=available.payloads // slots,
                compressed_bytes=available.compressed_bytes // slots,
                decompressed_bytes=available.decompressed_bytes // slots,
            ),
            strict_probe=self.strict_probe,
            parent=self,
        )

    def charge(self, usage: Any) -> None:
        self.anchors_used += usage.anchors
        self.payloads_used += usage.payloads
        self.compressed_used += usage.compressed_reserved
        self.decompressed_used += usage.decompressed_bytes
        if self.parent is not None:
            self.parent.charge(usage)


@dataclass
class Identifications:
    """One prospective read for all offers in a caller-owned SQLite snapshot."""

    connection: sqlite3.Connection
    at: datetime
    prefixes: dict[str, list]
    evidence: dict[tuple[int, str], MarketRarityEvidence]
    usage: RarityReadUsage
    limited: bool
    window_id: int


def read_identities(
    conn, purchases: Iterable[tuple[int, str]], now, budget: SharedRarityBudget, checkpoint, *, witnesses=None
):
    exact = sorted(set(purchases), key=lambda item: (item[1], item[0]))
    symbols = tuple(dict.fromkeys(symbol for _, symbol in exact))
    prefixes = {}
    for symbol in symbols:
        if checkpoint is not None:
            checkpoint()
        prefixes[symbol] = conn.execute(_QUERY, (symbol,)).fetchall()
    markets = {market for prefix in prefixes.values() for _, market in prefix[:MAX_BUYERS] if _positive(market)}
    if markets:
        slots = ",".join("(?)" for _ in markets)
        markets = {
            row[0]
            for row in conn.execute(
                f"WITH requested(market) AS (VALUES {slots}) SELECT market FROM requested "
                "WHERE EXISTS(SELECT 1 FROM market_snapshots WHERE market_id=requested.market)",
                tuple(markets),
            )
        }
    # Interleave commodity queues: one good's many potential buyers must not
    # consume all payloads before the first buyer of the next good is examined.
    by_symbol = [
        [(market, symbol) for _, market in prefixes[symbol][:MAX_BUYERS] if market in markets] for symbol in symbols
    ]
    buyers = (entry for group in zip_longest(*by_symbol) for entry in group if entry is not None)
    reader = MarketRarityReader(repo.MarketSnapshotSource(conn), rarity_items)
    limits = []
    try:
        facts = _identity_facts(
            conn,
            symbols,
            iso_utc(now),
            exact,
            reader,
            budget=budget.remaining(),
            reasons=limits,
            checkpoint=checkpoint,
            strict_sql_errors=True,
            witnesses=witnesses,
            buyers=buyers,
        )
    finally:
        budget.charge(reader.usage)
    limited = bool(limits) or rare_identity.incomplete(facts)
    return Identifications(
        conn, now, prefixes, rare_identity.collect(facts), reader.usage, limited, rare_identity.window_id(conn)
    )


def _positive(value: Any) -> bool:
    return type(value) is int and value > 0


def _instant(value: Any, now: datetime) -> datetime | None:
    if not isinstance(value, str) or len(value) > 64 or "T" not in value:
        return None
    try:
        native = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if native.tzinfo is None or native.utcoffset() is None:
            return None
        at = parse_timestamp(value)
        return at if at is not None and at <= now else None
    except (ValueError, TypeError, OverflowError):
        return None


def _quote(conn: sqlite3.Connection, market: int, symbol: str, now: datetime) -> dict[str, Any] | None:
    rows = conn.execute(
        "SELECT obs_id,market_id,commodity,buy_price,sell_price,supply,demand,observed_at,last_confirmed_at,source "
        "FROM market_observations WHERE market_id=? AND commodity=? AND is_latest=1 LIMIT 2",
        (market, symbol),
    ).fetchall()
    if len(rows) != 1:
        return None
    row = dict(rows[0])
    at = _instant(row["observed_at"], now)
    confirmed = _instant(row["last_confirmed_at"], now) if row["last_confirmed_at"] is not None else None
    if at is None or (row["last_confirmed_at"] is not None and (confirmed is None or confirmed < at)):
        return None
    if not isinstance(row["source"], str) or not 0 < len(row["source"]) <= 256:
        return None
    return row


def _bounded_port(port: Any) -> bool:
    if not isinstance(port, Mapping) or not all(
        isinstance(port.get(key), str) and 0 < len(port[key].strip()) <= 256 for key in ("system_name", "station_name")
    ):
        return False
    pad, approach = port.get("max_pad"), port.get("approach_ls")
    if pad is not None and (not isinstance(pad, str) or len(pad) > 16):
        return False
    if approach is not None and (type(approach) not in (int, float) or not math.isfinite(approach) or approach < 0):
        return False
    return _positive(port.get("system_address")) and _positive(port.get("market_id"))


def read(
    conn: sqlite3.Connection,
    rules: Any,
    *,
    now: datetime,
    power: str,
    purchase: Mapping[str, Any],
    selected: Mapping[str, Any],
    selection: market_selection.Snapshot | None = None,
    checkpoint: Callable[[], None] | None = None,
    rarity_budget: SharedRarityBudget | None = None,
    identifications: Identifications | None = None,
    include_all_admitted: bool = False,
    priority_order: bool = False,
) -> dict[str, Any]:
    """Revalidate A and examine a dated prefix of B on the caller's connection.

    The caller owns connection identity, the progress handler, cancellation and
    result publication. Each returned destination has its own Powerplay facts.
    A local empty prefix never proves that no other buyer exists.
    """
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("An aware snapshot time is required")
    if not isinstance(power, str) or not power.strip() or len(power) > 256:
        raise ValueError("A bounded power is required")
    market = purchase.get("market_id")
    address = purchase.get("system_address")
    obs_id = purchase.get("observation_id")
    symbol = purchase.get("commodity")
    if (
        not all(_positive(value) for value in (market, address, obs_id))
        or not isinstance(symbol, str)
        or not symbol
        or len(symbol) > 128
        or not symbol.isascii()
        or symbol != symbol.casefold()
    ):
        raise ValueError("An exact bounded purchase key is required")
    if selected.get("status") != "received":
        raise ValueError("An admitted selected ship is required")
    if type(include_all_admitted) is not bool or type(priority_order) is not bool:
        raise ValueError("Invalid buyer projection scope")
    if rarity_budget is not None and not isinstance(rarity_budget, SharedRarityBudget):
        raise ValueError("A shared rarity budget is required")
    shared_budget = rarity_budget if rarity_budget is not None else SharedRarityBudget()
    result: dict[str, Any] = {
        "status": "unknown",
        "at": iso_utc(now),
        "power": power,
        "purchase": None,
        "offers": [],
        "leads": [],
        "reasons": [],
        "coverage": {
            "complete": False,
            "scope": "local_buyer_quote_prefix",
            "examined": 0,
            "truncated": False,
            "refusals": {},
        },
    }
    if priority_order:
        result["coverage"]["buyer_budget_unverified"] = None

    def check() -> None:
        if checkpoint is not None:
            checkpoint()

    def refuse(reason: str) -> None:
        counts = result["coverage"]["refusals"]
        counts[reason] = counts.get(reason, 0) + 1

    conn.execute("SAVEPOINT rare_buyer_discovery")
    try:
        check()
        choice = selection if selection is not None else market_selection.load(conn)
        origin = rare_catalogue_plan._port(conn, market, selected, choice, now)
        quote = _quote(conn, market, symbol, now)
        if (
            not _bounded_port(origin)
            or origin["system_address"] != address
            or quote is None
            or quote["obs_id"] != obs_id
            or not _positive(quote["buy_price"])
            or not _positive(quote["supply"])
        ):
            result["reasons"].append("purchase_changed_or_unavailable")
            return result
        if identifications is None:
            identifications = read_identities(conn, [(market, symbol)], now, shared_budget, checkpoint)
        if (
            identifications.connection is not conn
            or identifications.at != now
            or symbol not in identifications.prefixes
        ):
            raise ValueError("Commodity identity belongs to another search")
        prefix = identifications.prefixes[symbol]
        result["coverage"]["truncated"] = len(prefix) > MAX_BUYERS
        seen = set()
        buyers = []
        for prefix_row in prefix[:MAX_BUYERS]:
            check()
            row_id, buyer_market = prefix_row[0], prefix_row[1]
            if not _positive(buyer_market) or buyer_market in seen:
                refuse("duplicate_or_invalid_market")
                continue
            seen.add(buyer_market)
            result["coverage"]["examined"] += 1
            item = _quote(conn, buyer_market, symbol, now)
            port = rare_catalogue_plan._port(conn, buyer_market, selected, choice, now)
            if (
                item is None
                or item["obs_id"] != row_id
                or not _positive(item["sell_price"])
                or not _bounded_port(port)
                or port["system_address"] == address
            ):
                refuse("buyer_quote_or_port_unavailable")
                continue
            system_row = conn.execute(
                "SELECT controlling_power,powerplay_state,powers,conflict_progress FROM systems WHERE system_address=?",
                (port["system_address"],),
            ).fetchone()
            if system_row is None:
                refuse("buyer_system_unavailable")
                continue
            system = dict(system_row)
            if any(
                value is not None and (not isinstance(value, str) or len(value) > limit)
                for value, limit in (
                    (system["controlling_power"], 256),
                    (system["powerplay_state"], 256),
                    (system["powers"], 65536),
                    (system["conflict_progress"], 65536),
                )
            ):
                refuse("buyer_system_invalid")
                continue
            effect = activity_for(
                system["controlling_power"],
                system["powerplay_state"],
                power,
                rules.hostile_states,
                stored_powers(system["powers"], system["conflict_progress"]),
            )
            presence = rare_eligibility.acquisition_presence(
                system["powerplay_state"], power, system["powers"], system["conflict_progress"]
            )
            eligible, reason = rare_eligibility.decision(
                rules.activities.get("sell_rare_goods"),
                effect,
                system["controlling_power"],
                state=system["powerplay_state"],
                acquisition_power_present=presence,
            )
            if eligible == "ineligible":
                refuse("buyer_powerplay_ineligible")
                continue
            buyers.append(
                (
                    item,
                    port,
                    {
                        "pp_activity": effect,
                        "controlling_power": system["controlling_power"],
                        "powerplay_state": system["powerplay_state"],
                        "rare_acquisition_power_present": presence,
                    },
                    eligible,
                    reason,
                    {
                        "system_address": port["system_address"],
                        "power": power,
                        "controlling_power": system["controlling_power"],
                        "powerplay_state": system["powerplay_state"],
                        "powers": system["powers"],
                        "conflict_progress": system["conflict_progress"],
                        "pp_activity": effect,
                        "rare_acquisition_power_present": presence,
                        "eligibility": eligible,
                    },
                )
            )

        if priority_order:
            ordered_buyers = []
            for buyer in buyers:
                try:
                    distance = math.dist(origin["coordinates"], buyer[1]["coordinates"])
                except (TypeError, ValueError, OverflowError, KeyError):
                    refuse("distance_invalid")
                    continue
                if not math.isfinite(distance):
                    refuse("distance_invalid")
                    continue
                ordered_buyers.append((distance, buyer))
            ordered_buyers.sort(
                key=lambda entry: (
                    entry[0],
                    entry[1][1]["system_address"],
                    entry[1][1]["market_id"],
                    entry[1][0]["obs_id"],
                )
            )
            buyers = [buyer for _, buyer in ordered_buyers]

        proofs = identifications.evidence
        origin_rarity = proofs.get((market, symbol), MarketRarityEvidence(market_id=market))
        identity = rare_identity.resolve(symbol, proofs, preferred_market=market)
        result["coverage"]["rarity_usage"] = asdict(identifications.usage)
        result["coverage"]["identity_search_limited"] = identifications.limited
        if identity is None:
            if origin_rarity.status == "conflict" or origin_rarity.value is False:
                reason = "purchase_rarity_conflict"
            elif identifications.limited or origin_rarity.status == "invalid":
                reason = "purchase_rarity_unverified"
            else:
                reason = "purchase_rarity_unknown"
            result["reasons"].append(reason)
            return result
        result["purchase"] = {
            "port": origin,
            "quote": quote,
            "rarity_source": "observed" if identity.status == "explicit" else "catalogue",
            "rarity": asdict(origin_rarity),
            "commodity_identity": asdict(identity),
            "identity_window": identifications.window_id,
        }
        if priority_order:
            result["coverage"]["buyer_budget_unverified"] = 0
        for item, port, candidate, eligible, reason, powerplay_guard in buyers:
            check()
            rarity = proofs.get((port["market_id"], symbol), MarketRarityEvidence(market_id=port["market_id"]))
            demand = item["demand"]
            if demand is not None and (type(demand) is not int or demand < 0):
                refuse("buyer_demand_invalid")
                continue
            if rules.state_prices.demand_limits_sale and (demand is None or demand == 0):
                refuse("buyer_demand_unavailable")
                continue
            distance = math.dist(origin["coordinates"], port["coordinates"])
            if not math.isfinite(distance):
                refuse("distance_invalid")
                continue
            packet = {
                "port": port,
                "quote": item,
                "candidate": candidate,
                "powerplay_guard": powerplay_guard,
                "rarity": asdict(rarity),
                "distance_ly": distance,
                "eligibility": eligible,
                "eligibility_reason": reason,
            }
            (result["offers"] if eligible == "eligible" else result["leads"]).append(packet)
        for group in (result["offers"], result["leads"]):
            group.sort(
                key=lambda item: (item["distance_ly"], item["port"]["system_address"], item["port"]["market_id"])
            )
        proposal_limit = MAX_BUYERS if include_all_admitted else MAX_PROPOSALS
        del result["offers"][proposal_limit:]
        del result["leads"][proposal_limit - len(result["offers"]) :]
        result["status"] = "conditional"
        return result
    finally:
        conn.execute("RELEASE rare_buyer_discovery")
