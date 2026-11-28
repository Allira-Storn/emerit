# SPDX-License-Identifier: GPL-3.0-or-later
"""Measure bids observed alongside a complete combination of faction states in public EDDN data."""

from __future__ import annotations

import argparse
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta
from itertools import groupby
from operator import itemgetter
from pathlib import Path
from statistics import median

from emerit.bgs import bgs_states
from emerit.rules import load_rules
from emerit.storage.faction_states import StateReading


def samples(conn, states, commodities, start, end):
    """Return the latest qualifying public bid per commodity and system in [start, end)."""
    readings = conn.execute(
        "SELECT system_address,faction,observed_at,state,active_states,active_states_observed FROM system_factions"
        " WHERE source IN ('eddn','archive') AND observed_at>=? AND observed_at<?"
        " UNION ALL SELECT system_address,faction,first_seen_at,state,active_states,active_states_observed"
        " FROM faction_history WHERE source IN ('eddn','archive') AND first_seen_at=last_seen_at"
        " AND first_seen_at>=? AND first_seen_at<? ORDER BY 1,2,3",
        (start, end, start, end),
    )
    result = defaultdict(dict)
    wanted = StateReading(frozenset(states), True)
    marks = ",".join("?" for _ in commodities)
    for (address, faction), group in groupby(readings, key=itemgetter(0, 1)):
        claims = {
            at: StateReading.merged(StateReading.stored(row[3], row[4], row[5]) for row in records)
            for at, records in groupby(group, key=itemgetter(2))
        }
        matching = [at for at, claim in claims.items() if claim == wanted]
        if not matching:
            continue
        ports = conn.execute(
            "SELECT s.market_id FROM stations s LEFT JOIN markets m ON m.market_id=s.market_id"
            " WHERE s.system_address=? AND s.controlling_faction=? AND s.is_carrier=0 AND s.is_stronghold_carrier=0"
            " AND COALESCE(m.is_carrier,0)=0",
            (address, faction),
        ).fetchall()
        # Compacted runs lack a public source for each endpoint. They supply no positive
        # samples, but a recorded incompatible state inside a price/state pair rules it out.
        conflicts = [
            (first, last)
            for first, last, display, active, marker in conn.execute(
                "SELECT first_seen_at,last_seen_at,state,active_states,active_states_observed FROM faction_history"
                " WHERE system_address=? AND faction=? AND first_seen_at<last_seen_at AND first_seen_at<?"
                " AND last_seen_at>=? AND source IN ('eddn','archive')",
                (address, faction, end, start),
            )
            if StateReading.merged((wanted, StateReading.stored(display, active, marker))) != wanted
        ]
        for at in matching:
            moment = datetime.fromisoformat(at)
            left = max(start, (moment - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"))
            right = min(end, (moment + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"))
            for (market,) in ports:
                for ore, bid, observed in conn.execute(
                    "SELECT commodity,MIN(sell_price),observed_at FROM market_observations"
                    " INDEXED BY ix_market_observations_latest WHERE market_id=?"
                    f" AND commodity IN ({marks}) AND source='eddn' AND observed_at>=?"
                    " AND observed_at<=? AND observed_at<? GROUP BY commodity,observed_at"
                    " HAVING COUNT(sell_price)=COUNT(*) AND MIN(sell_price)>0 AND MIN(sell_price)=MAX(sell_price)",
                    (market, *commodities, left, right, end),
                ):
                    first, last = sorted((at, observed))
                    if any(left <= last and right >= first for left, right in conflicts):
                        continue
                    if any(
                        first <= stamp <= last and StateReading.merged((wanted, reading)) != wanted
                        for stamp, reading in claims.items()
                    ):
                        continue
                    if conn.execute(
                        "SELECT 1 FROM station_owner_changes WHERE market_id=? AND observed_at>=? LIMIT 1",
                        (market, first),
                    ).fetchone():
                        continue
                    value = (observed, at, market, bid)
                    previous = result[ore].get(address)
                    if previous is None or previous < value:
                        result[ore][address] = value
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--states", required=True, nargs="+")
    parser.add_argument("--commodities", required=True, nargs="+")
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--end", required=True, type=date.fromisoformat, help="exclusive UTC date")
    parser.add_argument("--min-systems", type=int, default=30)
    args = parser.parse_args()
    states = sorted(set(bgs_states(args.states)))
    if len(states) < 2 or args.start >= args.end or args.min_systems <= 0:
        parser.error("provide at least two distinct states and an increasing date range")
    means = load_rules().state_prices.means
    if not all(means.get(ore) for ore in args.commodities):
        parser.error("unknown commodity reference mean")
    with closing(sqlite3.connect(args.db.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("SAVEPOINT combined_prices")
        group = samples(conn, states, args.commodities, f"{args.start}T00:00:00Z", f"{args.end}T00:00:00Z")
        conn.execute("RELEASE combined_prices")
    print(f'[market.combined_bids."{",".join(states)}"]')
    for ore, systems in sorted(group.items()):
        if len(systems) < args.min_systems:
            continue
        values = sorted(row[-1] for row in systems.values())
        upper = values[9 * len(values) // 10]
        print(f"{ore} = {{ mean = {means[ore]}, median = {median(values)}, p90 = {upper}, systems = {len(values)} }}")


if __name__ == "__main__":
    main()
