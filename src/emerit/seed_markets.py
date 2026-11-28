# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Build a current public price snapshot on the independently imported station map."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import NamedTuple

from emerit.catalog import MINEABLE_COMMODITIES, is_orbital_port
from emerit.powerplay import iso_utc, parse_timestamp
from emerit.storage import repo

# The dump and the game use different spellings for the same stationary facilities.
_SURFACE_AND_SMALL_PORTS = frozenset(
    {
        "asteroidbase",
        "outpost",
        "settlement",
        "onfootsettlement",
        "surfacesettlement",
        "crateroutpost",
        "craterport",
        "planetaryoutpost",
        "planetaryport",
        "surfacestation",
        "spaceconstructiondepot",
        "planetaryconstructiondepot",
    }
)


def fixed_station(kind: str | None) -> bool:
    return bool(kind and (is_orbital_port(kind) or "".join(kind.casefold().split()) in _SURFACE_AND_SMALL_PORTS))


def _dated(value: str) -> datetime | None:
    try:
        return parse_timestamp(value) if isinstance(value, str) and len(value) >= 19 else None
    except (ValueError, OverflowError):
        return None


type _Number = int | None
type _Order = tuple[_Number, _Number, _Number, _Number, _Number, bool]


class _Quote(NamedTuple):
    market_id: int
    commodity: str
    sell_price: _Number
    buy_price: _Number
    demand: _Number
    supply: _Number
    mean_price: _Number
    observed_at: str
    source: str
    change_kind: str


def _prices(source: sqlite3.Connection, market: int, cutoff: datetime) -> dict[str, tuple[datetime, _Order | None]]:
    # Only the original public receipt owns these fields. A private observation can
    # advance last_confirmed_at, displace is_latest, or supply a retained bracket.
    latest: dict[str, tuple[datetime, _Order | None]] = {}
    for symbol, at, sell, buy, demand, supply, mean, banned in source.execute(
        "SELECT commodity,observed_at,sell_price,buy_price,demand,supply,mean_price,change_kind='prohibited'"
        " FROM main.market_observations WHERE market_id=? AND source='eddn'",
        (market,),
    ):
        if symbol not in MINEABLE_COMMODITIES:
            continue
        observed = _dated(at)
        if observed is None or observed > cutoff:
            continue
        values = (sell, buy, demand, supply, mean)
        if any(v is not None and (type(v) is not int or v < 0) for v in values):
            continue
        # A late prohibition loses its explicit marker when the live writer has
        # already received a newer (possibly private) quote. It still ends the
        # earlier public order; it cannot establish the reason for withdrawal.
        empty = all(v is None for v in values[:4])
        payload = None if empty and not banned else (*values, bool(banned))
        previous = latest.get(symbol)
        if previous is None or observed > previous[0]:
            latest[symbol] = observed, payload
        elif observed == previous[0] and previous[1] != payload:
            latest[symbol] = observed, None
    return latest


def supplement(
    conn: sqlite3.Connection, source: sqlite3.Connection, cutoff: datetime, excluded_markets: set[int]
) -> tuple[int, str]:
    """Keep the newest public quotes at independently identified fixed stations."""
    count = 0
    last = ""
    conn.execute(
        "CREATE TEMP TABLE seed_prices AS SELECT market_id,commodity,sell_price,buy_price,demand,supply,"
        "mean_price,observed_at,source,change_kind FROM market_observations WHERE 0"
    )
    conn.execute("DELETE FROM markets")
    stations = conn.execute(
        "SELECT market_id,star_system,station_name,station_type FROM stations WHERE market_id>0 AND is_carrier=0"
        " AND is_stronghold_carrier=0 AND star_system<>'' AND station_name<>''"
    )
    for market, system, station, kind in stations:
        if market in excluded_markets or not fixed_station(kind):
            continue
        incoming = _prices(source, market, cutoff)
        if not incoming:
            continue
        catalog = conn.execute(
            "SELECT market_id,commodity,sell_price,buy_price,demand,supply,mean_price,observed_at,source,"
            " CASE WHEN change_kind='prohibited' THEN 'prohibited' ELSE 'first' END"
            " FROM market_observations WHERE market_id=? AND is_latest=1 AND source='spansh'",
            (market,),
        )
        baseline = {quote.commodity: quote for quote in map(_Quote._make, catalog)}
        rows: list[_Quote] = []
        for symbol, (date, values) in incoming.items():
            old = baseline.get(symbol)
            catalog_date = _dated(old.observed_at) if old else None
            if old and catalog_date and catalog_date <= cutoff and (values is None or catalog_date >= date):
                rows.append(old)
            elif values is not None:
                sell, buy, demand, supply, mean, banned = values
                stamp = iso_utc(date)
                rows.append(
                    _Quote(
                        market,
                        symbol,
                        sell,
                        buy,
                        demand,
                        supply,
                        mean,
                        stamp,
                        "eddn",
                        "prohibited" if banned else "first",
                    )
                )
                count += 1
                last = max(last, stamp)
        if rows:
            conn.executemany("INSERT INTO temp.seed_prices VALUES(?,?,?,?,?,?,?,?,?,?)", rows)
            dates = [(quote.observed_at, quote.source) for quote in rows]
            for stamp, owner in sorted({min(dates), max(dates)}):
                repo.upsert_market(conn, market, system, station, False, stamp, owner)
    # All catalog-only quotes stay out of a community snapshot. Station identities,
    # geology and the location of markets still come from the whole independent map.
    conn.execute("DELETE FROM market_observations")
    conn.execute(
        "INSERT INTO market_observations (market_id,commodity,sell_price,buy_price,demand,supply,mean_price,"
        " observed_at,last_confirmed_at,source,change_kind)"
        " SELECT market_id,commodity,sell_price,buy_price,demand,supply,mean_price,observed_at,observed_at,"
        "source,change_kind FROM temp.seed_prices"
    )
    # Only current exported observations contribute a mean. Ignore contradictory
    # values at the same public instant instead of depending on station order.
    conn.execute("DELETE FROM commodity_means")
    conn.execute(
        "WITH dates AS (SELECT commodity,MAX(observed_at) AS at FROM market_observations"
        " WHERE mean_price>0 GROUP BY commodity)"
        " INSERT INTO commodity_means(commodity, mean_price, observed_at)"
        " SELECT q.commodity,MIN(q.mean_price),d.at FROM dates d JOIN market_observations q"
        " ON q.commodity=d.commodity AND q.observed_at=d.at WHERE q.mean_price>0"
        " GROUP BY q.commodity,d.at HAVING MIN(q.mean_price)=MAX(q.mean_price)"
    )
    conn.execute("DROP TABLE temp.seed_prices")
    return count, last
