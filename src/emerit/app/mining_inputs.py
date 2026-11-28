# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Local observations that can change a dated remote mining estimate."""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime
from typing import Any

from emerit import candidates as candidate_engine
from emerit import market_selection, sheet, trials
from emerit.config import Settings
from emerit.loops import Place
from emerit.powerplay import activity_for, iso_utc, stored_powers
from emerit.rules import GameRules


def _mining_geography(conn: sqlite3.Connection, address: int, settings: Settings, rules: GameRules):
    """Use the same front line and eligible acquisition origins as the destination calculation."""
    system = conn.execute(
        "SELECT name,x,y,z,controlling_power,powerplay_state,powers,conflict_progress"
        " FROM systems WHERE system_address=?",
        (address,),
    ).fetchone()
    if system is None or None in (system["x"], system["y"], system["z"]):
        return (), ()
    position = system["x"], system["y"], system["z"]
    states = tuple(sorted(set(rules.frontline_states) | set(rules.mining_rules.acquisition_source_states)))
    placeholders = ",".join("?" for _ in states)
    rows = list(
        conn.execute(
            "SELECT system_address,name,x,y,z,powerplay_state FROM systems WHERE controlling_power=? "
            f"AND powerplay_state IN ({placeholders}) AND x IS NOT NULL AND y IS NOT NULL AND z IS NOT NULL LIMIT 4097",
            (settings.power, *states),
        )
    )
    if len(rows) > 4096:
        return None
    territory = [(name or "", x, y, z, state) for _, name, x, y, z, state in rows]
    front = candidate_engine.nearest_own_system(territory, position, rules.frontline_states)
    effect = activity_for(
        system["controlling_power"],
        system["powerplay_state"],
        settings.power,
        rules.hostile_states,
        stored_powers(system["powers"], system["conflict_progress"]),
    )
    penalties = ()
    if rules.penalties_apply(effect):
        # Other personal readings can change the estimate at this system.
        if conn.execute("SELECT count(*) FROM (SELECT 1 FROM system_penalties LIMIT 257)").fetchone()[0] > 256:
            return None
        penalties = candidate_engine._penalty_readings(conn, None, territory, rules)
    if effect != "acquisition":
        return (front, penalties), ()
    target = Place(address, system["name"] or str(address), position, system["powerplay_state"])
    own = (Place(key, name or str(key), (x, y, z), state) for key, name, x, y, z, state in rows)
    nearby = candidate_engine.acquisition_sources(target, own, rules)
    if len(nearby) > 64:
        return None
    return (front, penalties, tuple(nearby)), tuple(place.address for _distance, place in nearby)


def _market_estimates(
    conn: sqlite3.Connection,
    address: int,
    settings: Settings,
    rules: GameRules,
    minerals: tuple[str, ...],
    now: datetime,
):
    """Keep effective prices, demand and provenance while a dated reading remains open."""
    excluded = market_selection.load(conn).excluded(address)
    stations = candidate_engine._fixed_markets(candidate_engine._stations(conn, address), excluded)
    offers = candidate_engine._DestinationMarkets(conn, stations, rules, settings, now, None, commodities=minerals)
    for row in sorted(offers.rows(stations), key=lambda row: (row["market_id"], row["commodity"])):
        if not row.get("direct_price"):
            continue
        age = sheet.quote_age_band(
            now, candidate_engine.confirmed_at(row), settings.market_fresh_hours, settings.market_max_age_hours
        )
        # The date in the open sheet already identifies the quote. Age alone is not a price change.
        yield (
            row["market_id"],
            row["commodity"],
            row["sell_price"],
            row["demand"],
            age,
            row.get("demand_consumed"),
            row.get("state_price"),
            (row.get("station_now") or {}).get("state_conflict"),
            _price_proof(row.get("sibling_price")),
            _price_proof(row.get("price_decay")),
        )


def _price_proof(value: Any) -> Any:
    if not isinstance(value, dict):
        return value
    return {key: _price_proof(item) for key, item in value.items() if key != "age_hours"}


def remote_mining_inputs(
    conn: sqlite3.Connection, address: int, rules: GameRules, now: datetime, settings: Settings
) -> str | None:
    """Fingerprint facts that can change a mining estimate between collector notifications.

    The caller owns a read snapshot. Only the digest crosses to the window. A very
    large or unreadable system falls back to an ordinary dated guide refresh.
    """
    minerals = tuple(sorted(rules.asteroid.keys() | rules.planetary.keys()))
    placeholders = ",".join("?" for _ in minerals)
    ports = (
        "SELECT market_id FROM stations WHERE system_address=? UNION SELECT market_id FROM markets "
        "WHERE system_name=(SELECT name FROM systems WHERE system_address=?)"
    )
    try:
        geography = _mining_geography(conn, address, settings, rules)
        sampled = tuple(
            row[0]
            for row in conn.execute(
                "SELECT system_address FROM mining_sessions WHERE system_address IS NOT NULL "
                "UNION SELECT system_address FROM sales WHERE mined=1 AND system_address IS NOT NULL LIMIT 257"
            )
        )
    except (sqlite3.Error, ValueError, TypeError, OverflowError):
        return None
    if geography is None or len(sampled) > 256:
        return None
    location, supports = geography
    sites = (address, *supports)
    site_ids = ",".join("?" for _ in sites)
    site_tables = (
        "stations",
        "system_factions",
        "bodies",
        "res_notes",
        "body_rings",
        "ring_signals",
        "site_catalog",
        "signal_sightings",
        "ground_spots",
        "ground_deposits",
    )
    queries = [
        (f"SELECT * FROM {table} WHERE system_address IN ({site_ids}) ORDER BY system_address,rowid", sites)
        for table in site_tables
    ]
    queries.extend(
        (f"SELECT * FROM {table} WHERE system_address=? ORDER BY rowid", (address,))
        for table in ("system_focus", "system_penalties")
    )
    if sampled:
        sample_ids = ",".join("?" for _ in sampled)
        # Community corrections at a previously mined site can reclassify a personal yield sample.
        queries.extend(
            (
                (
                    f"SELECT system_address,powerplay_state,controlling_faction FROM systems "
                    f"WHERE system_address IN ({sample_ids}) ORDER BY system_address",
                    sampled,
                ),
                (
                    f"SELECT system_address,faction,first_seen_at FROM faction_history WHERE controlling=1 "
                    f"AND system_address IN ({sample_ids}) ORDER BY system_address,first_seen_at,history_id",
                    sampled,
                ),
                (
                    f"SELECT system_address,body_name,rings FROM body_rings WHERE system_address IN ({sample_ids}) "
                    "ORDER BY system_address,body_id",
                    sampled,
                ),
                (
                    f"SELECT system_address,body_name,signals FROM ring_signals WHERE system_address IN ({sample_ids}) "
                    "ORDER BY system_address,body_id",
                    sampled,
                ),
            )
        )
    if supports:
        queries.append(
            (
                "SELECT system_address,controlling_faction FROM systems"
                f" WHERE system_address IN ({site_ids}) ORDER BY system_address",
                sites,
            )
        )
    queries.extend(
        (
            (
                "SELECT g.*,julianday(expiry)>julianday(?) FROM community_goals g WHERE system_name="
                "(SELECT name FROM systems WHERE system_address=?) COLLATE NOCASE ORDER BY rowid",
                (iso_utc(now), address),
            ),
            (
                "SELECT name,x,y,z,controlling_power,powerplay_state,powers,conflict_progress,pp_state_since,"
                "pp_observed_at,population,controlling_faction,faction_state,faction_states,faction_pending_states,"
                "economy,security,allegiance,government,secondary_economy,body_count"
                " FROM systems WHERE system_address=?",
                (address,),
            ),
            (f"SELECT * FROM markets WHERE market_id IN ({ports}) ORDER BY market_id", (address, address)),
            (
                "SELECT market_id,commodity,obs_id,sell_price,buy_price,demand,supply,demand_bracket,supply_bracket,"
                "mean_price,observed_at,last_confirmed_at,source,"
                " (julianday(?) - julianday(max(observed_at,coalesce(last_confirmed_at,observed_at)))) * 24 "
                f"BETWEEN 0 AND ? FROM market_observations WHERE market_id IN ({ports}) "
                f"AND commodity IN ({placeholders}) AND is_latest=1 ORDER BY market_id,commodity,obs_id",
                (iso_utc(now), settings.market_max_age_hours, address, address, *minerals),
            ),
            (
                f"SELECT commodity,mean_price FROM commodity_means"
                f" WHERE commodity IN ({placeholders}) ORDER BY commodity",
                minerals,
            ),
            (
                "SELECT f.revision,j.token FROM fleet_input_revision f, journal_event_revision j"
                " WHERE f.id=1 AND j.id=1",
                (),
            ),
            (
                "SELECT key,value FROM meta WHERE key IN (?,?,?) ORDER BY key",
                (market_selection.META_KEY, market_selection.REVISION_KEY, trials.META_KEY),
            ),
        )
    )
    digest = hashlib.blake2s()
    digest.update(repr(location).encode("utf-8"))
    remaining_rows, remaining_bytes = 4096, 2 * 1024 * 1024
    try:
        for query, params in queries:
            digest.update(b"|")
            for row in conn.execute(query, params):
                encoded = repr(tuple(row)).encode("utf-8")
                remaining_rows -= 1
                remaining_bytes -= len(encoded)
                if remaining_rows < 0 or remaining_bytes < 0:
                    return None
                digest.update(encoded)
                digest.update(b"\n")
        for estimate in _market_estimates(conn, address, settings, rules, minerals, now):
            digest.update(repr(estimate).encode("utf-8"))
            digest.update(b"\n")
        for site in sites:
            drop = trials.res_verification(conn, site, rules, now)
            digest.update(repr(drop and (drop.get("at"), drop.get("valid"))).encode("utf-8"))
    except (sqlite3.Error, ValueError, TypeError, OverflowError):
        return None
    return digest.hexdigest()
