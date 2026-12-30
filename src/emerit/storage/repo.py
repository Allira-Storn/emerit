# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""SQLite repository access, including ordinary SQLite connections.

Most mutations participate in their caller's transaction. Candidate mutations
instead own or join candidate_write_transaction, which issues BEGIN IMMEDIATE;
they refuse an already open transaction without that scoped authority.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import sqlite3
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, nullcontext
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import cache
from itertools import chain
from typing import Any

from emerit import bgs_goals, fleet_history, ground, pledge, ranking_filters, ring_hotspots
from emerit.bgs import active_states_observed, bgs_state, bgs_states, faction_key
from emerit.catalog import mining_tool_signature, ship_name
from emerit.journal import power_goods
from emerit.powerplay import canonical_power, iso_utc, now_iso, parse_timestamp
from emerit.records import (
    ArchiveSampleNeighbors,
    EventRow,
    MarketItem,
    MarketSnapshot,
    PPObservation,
    SignalSighting,
    StationSighting,
)
from emerit.rules import (
    METHODS,
    SQUADRON_CHANGE_KEYS,
    SQUADRON_HISTORY_KEY,
    GameRules,
    SquadronChange,
    SquadronPeriod,
    squadron_at,
    squadron_history_with,
    squadron_periods,
)
from emerit.storage import faction_rosters, faction_states, ground_resumptions, market_regions
from emerit.storage.db import write_transaction
from emerit.storage.schema import STATS_COLUMNS

log = logging.getLogger(__name__)

Op = tuple[Callable[..., Any], tuple[Any, ...]]


def apply_many(conn: sqlite3.Connection, ops: Sequence[Op]) -> None:
    """Exécute une liste d'opérations comme une seule unité."""
    for fn, args in ops:
        fn(conn, *args)


def _json(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


# --- méta et exécutions ---------------------------------------------------------------------------


ARDENT_QUOTES_REVISION = "job:markets:range_revision"


_MARKET_FINISH = "job:markets:finished_at"
_MARKET_ACK = "job:markets:acknowledged_finish"


@contextmanager
def market_write(conn: sqlite3.Connection) -> Iterator[None]:
    """Keep a source receipt and its read revision together, including inside a larger pass."""
    if conn.in_transaction:
        conn.execute("SAVEPOINT market_receipt")
        try:
            yield
        except BaseException:
            conn.execute("ROLLBACK TO market_receipt")
            raise
        finally:
            conn.execute("RELEASE market_receipt")
    else:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise


_CELL_REVISION_SEPARATOR = ":cell-v1:"


def mark_range_prices_changed(conn: sqlite3.Connection, *, located: bool = False) -> None:
    """Inform old readers of every Ardent change and retain the last unlocated change for new readers."""
    token = uuid.uuid4().hex
    if located:
        previous = get_meta(conn, ARDENT_QUOTES_REVISION) or ""
        token = previous.partition(_CELL_REVISION_SEPARATOR)[0] + _CELL_REVISION_SEPARATOR + token
    set_meta(conn, ARDENT_QUOTES_REVISION, token)


def range_price_revision(conn: sqlite3.Connection, *, regional: bool = False) -> tuple[str, str]:
    """Legacy collectors record only their finish, even on a database with a new quote revision."""
    values = dict(
        conn.execute(
            "SELECT key, value FROM meta WHERE key IN (?, ?, ?)", (ARDENT_QUOTES_REVISION, _MARKET_FINISH, _MARKET_ACK)
        )
    )
    finished = values.get(_MARKET_FINISH, "")
    legacy = finished if finished != values.get(_MARKET_ACK, "") else ""
    token = values.get(ARDENT_QUOTES_REVISION, "")
    return (token.partition(_CELL_REVISION_SEPARATOR)[0] if regional else token), legacy


def record_job_finish(conn: sqlite3.Connection, name: str, stamp: str) -> None:
    """Keep the shared collection floor and acknowledge precisely tracked market passes."""
    if name == "markets":
        if range_price_revision(conn)[1]:
            # Preserve an intervening legacy write before replacing its only marker.
            mark_range_prices_changed(conn)
        previous = get_meta(conn, _MARKET_FINISH)
        if previous:
            try:
                if parse_timestamp(previous) > parse_timestamp(stamp):
                    stamp = previous
            except (ValueError, OverflowError):
                pass  # Replace an unreadable legacy stamp with the completed pass.
        set_meta(conn, _MARKET_ACK, stamp)
    set_meta(conn, f"job:{name}:finished_at", stamp)


def get_meta(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    if key == "ranking:head_revision:v1":
        raise CandidateWriteError("Candidate head revision is reserved for its native owner")
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def delete_meta(conn: sqlite3.Connection, key: str) -> None:
    if key == "ranking:head_revision:v1":
        raise CandidateWriteError("Candidate head revision cannot be reset through generic metadata")
    conn.execute("DELETE FROM meta WHERE key = ?", (key,))


class BgsGoalChanged(ValueError):
    """The expected faction goal revision is no longer current."""


def read_bgs_goal_document(conn: sqlite3.Connection, address: int) -> bgs_goals.GoalDocument:
    """Read one private goal envelope; malformed data is never treated as absence."""
    return bgs_goals.parse_document(get_meta(conn, f"bgs:goals:v1:{address}"), system_address=address)


def _bgs_revision(value: int) -> int:
    if type(value) is not int or not 0 <= value <= (1 << 63) - 1:
        raise bgs_goals.GoalDataError("Invalid goal revision")
    return value


def _bgs_next_revision(value: int) -> int:
    if _bgs_revision(value) == (1 << 63) - 1:
        raise bgs_goals.GoalDataError("revision_exhausted")
    return value + 1


def write_bgs_goal(
    conn: sqlite3.Connection,
    goal: bgs_goals.Goal,
    *,
    expected_pair_revision: int,
    chosen_at: str,
    request_id: str,
) -> bgs_goals.GoalWriteReceipt:
    """Merge a faction goal under the caller's write transaction, with pair CAS."""
    bgs_goals.validate_goal_structure(goal)
    document = read_bgs_goal_document(conn, goal.system_address)
    previous = document.entry(goal.faction)
    revision = previous.revision if previous is not None else 0
    if _bgs_revision(expected_pair_revision) != revision:
        raise BgsGoalChanged("Faction goal changed since editing began")
    present = conn.execute(
        "SELECT 1 FROM system_factions WHERE system_address = ? AND faction = ?",
        (goal.system_address, goal.faction),
    ).fetchone()
    if present is None and previous is None:
        raise bgs_goals.GoalDataError("faction_missing", faction=goal.faction)
    goal_changed = previous is None or previous.goal != goal
    selection_changed = document.selected_faction != goal.faction
    if goal_changed or selection_changed:
        replacement = (
            bgs_goals.GoalEntry(goal.faction, _bgs_next_revision(revision), chosen_at, goal)
            if goal_changed
            else previous
        )
        assert replacement is not None
        entries = tuple(entry for entry in document.entries if entry.faction != goal.faction) + (replacement,)
        document = replace(
            document,
            revision=_bgs_next_revision(document.revision),
            selected_faction=goal.faction,
            entries=tuple(sorted(entries, key=lambda entry: entry.faction)),
        )
        encoded = bgs_goals.dump_document(document)
        set_meta(conn, f"bgs:goals:v1:{goal.system_address}", encoded)
    return bgs_goals.GoalWriteReceipt(
        request_id,
        goal.system_address,
        goal.faction,
        expected_pair_revision,
        document.entry(goal.faction).revision,
        goal_changed or selection_changed,
        document,
        goal_changed,
        selection_changed,
    )


def remove_bgs_goal(
    conn: sqlite3.Connection,
    address: int,
    faction: str,
    *,
    expected_pair_revision: int,
    chosen_at: str,
    request_id: str,
) -> bgs_goals.GoalWriteReceipt:
    """Keep a monotone removal revision, preventing reuse of an older response."""
    bgs_goals.validate_goal_structure(bgs_goals.Goal(address, faction, "avoid_conflict"))
    document = read_bgs_goal_document(conn, address)
    previous = document.entry(faction)
    revision = previous.revision if previous is not None else 0
    if _bgs_revision(expected_pair_revision) != revision:
        raise BgsGoalChanged("Faction goal changed since editing began")
    changed = previous is not None and previous.goal is not None
    selection_changed = changed and document.selected_faction == faction
    if changed:
        replacement = bgs_goals.GoalEntry(faction, _bgs_next_revision(revision), chosen_at, None)
        document = replace(
            document,
            revision=_bgs_next_revision(document.revision),
            selected_faction=None if document.selected_faction == faction else document.selected_faction,
            entries=tuple(replacement if entry.faction == faction else entry for entry in document.entries),
        )
        set_meta(conn, f"bgs:goals:v1:{address}", bgs_goals.dump_document(document))
        revision = replacement.revision
    return bgs_goals.GoalWriteReceipt(
        request_id,
        address,
        faction,
        expected_pair_revision,
        revision,
        changed,
        document,
        changed,
        selection_changed,
    )


def journal_language(conn: sqlite3.Connection) -> str | None:
    """La langue de ton client de jeu telle que l'en-tête de ton journal le plus récent l'écrit (« French/FR ») ; None
    sans journal lu (D226)."""
    row = conn.execute(
        "SELECT language FROM journal_files WHERE language IS NOT NULL AND language != ''"
        " ORDER BY file_name DESC LIMIT 1"
    ).fetchone()
    return str(row[0]) if row else None


def begin_run(conn: sqlite3.Connection, version: str, settings: dict[str, str]) -> int:
    cur = conn.execute(
        "INSERT INTO collector_runs (started_at, version, settings) VALUES (?, ?, ?)",
        (now_iso(), version, _json(settings)),
    )
    return int(cur.lastrowid)


def end_run(conn: sqlite3.Connection, run_id: int, notes: str | None = None) -> None:
    conn.execute("UPDATE collector_runs SET stopped_at = ?, notes = ? WHERE run_id = ?", (now_iso(), notes, run_id))


# --- journaux --------------------------------------------------------------------------------------


def load_journal_files(conn: sqlite3.Connection) -> dict[str, tuple[int, int, int]]:
    """Renvoie {nom de fichier: (offset, taille, nombre de lignes)}."""
    rows = conn.execute("SELECT file_name, offset_bytes, size_bytes, line_count FROM journal_files").fetchall()
    return {row[0]: (row[1], row[2], row[3]) for row in rows}


def ensure_journal_file(conn: sqlite3.Connection, file_name: str) -> int:
    row = conn.execute("SELECT file_id FROM journal_files WHERE file_name = ?", (file_name,)).fetchone()
    if row:
        return int(row[0])
    cur = conn.execute("INSERT INTO journal_files (file_name, first_seen_at) VALUES (?, ?)", (file_name, now_iso()))
    return int(cur.lastrowid)


def ingest_journal_batch(
    conn: sqlite3.Connection,
    file_name: str,
    rows: Sequence[EventRow],
    new_offset: int,
    new_size: int,
    line_count: int,
    header: dict[str, Any] | None = None,
    commander_scope: str | None = None,
) -> int:
    """Insère les événements retenus d'un fichier et avance son offset dans la même transaction."""
    file_id = ensure_journal_file(conn, file_name)
    ingested_at = now_iso()
    conn.executemany(
        "INSERT OR IGNORE INTO journal_events (file_id, line_no, byte_offset, timestamp, event, system_address,"
        " star_system, market_id, body_id, payload, ingested_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                file_id,
                row.line_no,
                row.byte_offset,
                row.timestamp,
                row.event,
                row.system_address,
                row.star_system,
                row.market_id,
                row.body_id,
                row.payload,
                ingested_at,
            )
            for row in rows
        ],
    )
    _repair_fleet_fields(conn, file_id, rows)
    conn.execute(
        "UPDATE journal_files SET offset_bytes = ?, size_bytes = ?, line_count = ?, last_read_at = ?,"
        " commander_scope = ? WHERE file_id = ?",
        (new_offset, new_size, line_count, ingested_at, commander_scope, file_id),
    )
    if header:
        conn.execute(
            "UPDATE journal_files SET game_version = COALESCE(?, game_version), game_build = COALESCE(?, game_build),"
            " part = COALESCE(?, part), language = COALESCE(?, language) WHERE file_id = ?",
            (header.get("gameversion"), header.get("build"), header.get("part"), header.get("language"), file_id),
        )
    return len(rows)


def active_journal_scope(conn: sqlite3.Connection) -> str | None:
    """Use the last native event in each file at the latest login time."""
    # A separate maximum per kind uses the event/time index. Only the tied
    # events need ordering. Line numbers establish order within one file only.
    rows = conn.execute(
        """SELECT commander_scope, file_id FROM journal_events
           WHERE event IN ('LoadGame','NewCommander','ClearSavedGame')
             AND timestamp = (
                 SELECT max(stamp) FROM (
                     SELECT max(timestamp) AS stamp FROM journal_events WHERE event='LoadGame'
                     UNION ALL SELECT max(timestamp) FROM journal_events WHERE event='NewCommander'
                     UNION ALL SELECT max(timestamp) FROM journal_events WHERE event='ClearSavedGame'
                 )
             )
           ORDER BY file_id DESC,line_no DESC"""
    )
    latest: dict[int, str | None] = {}
    for scope, file_id in rows:
        latest.setdefault(file_id, scope)
    owners = set(latest.values())
    return owners.pop() if len(owners) == 1 else None


def load_journal_scopes(conn: sqlite3.Connection) -> dict[str, str | None]:
    """Read only committed per-file identity cursors."""
    return dict(conn.execute("SELECT file_name, commander_scope FROM journal_files"))


def restore_journal_scope(conn: sqlite3.Connection, file_name: str, offset: int, scope: str | None) -> None:
    """Repair a replayed cursor only at the same committed byte prefix."""
    conn.execute(
        "UPDATE journal_files SET commander_scope = ? WHERE file_name = ? AND offset_bytes = ?",
        (scope, file_name, offset),
    )


def _repair_fleet_fields(conn: sqlite3.Connection, file_id: int, rows: Sequence[EventRow]) -> None:
    """Enrich matching old rows without changing payloads or known conflicting identities."""
    conn.executemany(
        "UPDATE journal_events SET commander_scope=COALESCE(commander_scope, ?),"
        " fleet_ship_id=COALESCE(fleet_ship_id, ?) WHERE file_id=? AND line_no=?"
        " AND event=? AND timestamp=? AND payload=?"
        " AND (commander_scope IS NULL OR commander_scope=?)"
        " AND (fleet_ship_id IS NULL OR fleet_ship_id=?)",
        [
            (
                row.commander_scope,
                row.fleet_ship_id,
                file_id,
                row.line_no,
                row.event,
                row.timestamp,
                row.payload,
                row.commander_scope,
                row.fleet_ship_id,
            )
            for row in rows
            if row.commander_scope is not None or row.fleet_ship_id is not None
        ],
    )


# --- systèmes et Powerplay -------------------------------------------------------------------------


def upsert_system(
    conn: sqlite3.Connection,
    system_address: int,
    name: str | None,
    x: float | None,
    y: float | None,
    z: float | None,
    seen_at: str,
    population: int | None = None,
) -> None:
    conn.execute(
        "INSERT INTO systems (system_address, name, x, y, z, first_seen_at, last_seen_at, population)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(system_address) DO UPDATE SET"
        " name = COALESCE(excluded.name, systems.name),"
        " x = COALESCE(excluded.x, systems.x), y = COALESCE(excluded.y, systems.y),"
        " z = COALESCE(excluded.z, systems.z),"
        " first_seen_at = MIN(COALESCE(NULLIF(systems.first_seen_at, ''), excluded.first_seen_at),"
        " excluded.first_seen_at),"
        " last_seen_at = MAX(systems.last_seen_at, excluded.last_seen_at),"
        " population = COALESCE(excluded.population, systems.population)",
        (system_address, name, x, y, z, seen_at, seen_at, population),
    )


def _insert_pp_row(conn: sqlite3.Connection, obs: PPObservation, kind: str) -> None:
    conn.execute(
        "INSERT INTO pp_observations (system_address, observed_at, gateway_at, source, event, controlling_power,"
        " powerplay_state, powers, control_progress, reinforcement, undermining, conflict_progress, cycle_id,"
        " change_kind) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            obs.system_address,
            obs.observed_at,
            obs.gateway_at,
            obs.source,
            obs.event,
            obs.controlling_power,
            obs.powerplay_state,
            _json(sorted(obs.powers)),
            obs.control_progress,
            obs.reinforcement,
            obs.undermining,
            _json(obs.conflict_progress),
            obs.cycle_id,
            kind,
        ),
    )


def record_pp_observation(conn: sqlite3.Connection, obs: PPObservation, sample_interval_minutes: int = 60) -> str:
    """Enregistre une observation Powerplay.

    Renvoie 'first', 'change', 'sample', 'confirmed' ou 'late'. L'historique ne reçoit une ligne que
    lorsque contrôleur, état ou puissances présentes changent, ou comme échantillon périodique des
    compteurs ; l'état courant du système est toujours mis à jour.
    """
    upsert_system(conn, obs.system_address, obs.star_system, None, None, None, obs.observed_at)
    row = conn.execute(
        "SELECT controlling_power, powerplay_state, powers, pp_observed_at, pp_last_sample_at, cycle_id"
        " FROM systems WHERE system_address = ?",
        (obs.system_address,),
    ).fetchone()
    previous_identity = None
    if row is not None and row["pp_observed_at"]:
        if obs.observed_at < row["pp_observed_at"]:
            _insert_pp_row(conn, obs, "late")
            return "late"
        previous_identity = (
            row["controlling_power"],
            row["powerplay_state"],
            tuple(json.loads(row["powers"] or "[]")),
        )
    identity = obs.identity()
    changed = previous_identity != identity
    kind = "first" if previous_identity is None else ("change" if changed else "confirmed")
    sample_at = row["pp_last_sample_at"] if row is not None else None
    if kind == "confirmed":
        due = sample_at is None or row["cycle_id"] != obs.cycle_id
        if not due:
            elapsed = parse_timestamp(obs.observed_at) - parse_timestamp(sample_at)
            due = elapsed >= timedelta(minutes=sample_interval_minutes)
        if due:
            kind = "sample"
    if kind != "confirmed":
        _insert_pp_row(conn, obs, kind)
        sample_at = obs.observed_at
    conn.execute(
        "UPDATE systems SET controlling_power = ?, powerplay_state = ?, powers = ?, control_progress = ?,"
        " reinforcement = ?, undermining = ?, conflict_progress = ?, pp_observed_at = ?, pp_source = ?,"
        " pp_last_sample_at = ?, cycle_id = ?,"
        " pp_state_since = CASE WHEN ? THEN ? ELSE COALESCE(pp_state_since, ?) END,"
        " last_seen_at = MAX(last_seen_at, ?) WHERE system_address = ?",
        (
            obs.controlling_power,
            obs.powerplay_state,
            _json(sorted(obs.powers)),
            obs.control_progress,
            obs.reinforcement,
            obs.undermining,
            _json(obs.conflict_progress),
            obs.observed_at,
            obs.source,
            sample_at,
            obs.cycle_id,
            1 if changed or previous_identity is None else 0,
            obs.observed_at,
            obs.observed_at,
            obs.observed_at,
            obs.system_address,
        ),
    )
    return kind


# --- stations, signaux, anneaux --------------------------------------------------------------------


def upsert_station(conn: sqlite3.Connection, station: StationSighting) -> None:
    accept_services = (
        "excluded.services_at IS NOT NULL AND (stations.services IS NULL OR "
        "excluded.services_at >= COALESCE(stations.services_at, stations.last_seen_at))"
    )
    conn.execute(
        "INSERT INTO stations (market_id, system_address, star_system, station_name, station_type, landing_pads,"
        " dist_from_star_ls, station_economy, services, is_carrier, is_stronghold_carrier, first_seen_at,"
        " last_seen_at, last_source, max_pad, body_name, controlling_faction, services_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(market_id) DO UPDATE SET"
        " max_pad = COALESCE(excluded.max_pad, stations.max_pad),"
        " body_name = COALESCE(excluded.body_name, stations.body_name),"
        # une station change de mains après une guerre : le relevé le plus récent dit qui la tient
        " controlling_faction = CASE WHEN excluded.controlling_faction IS NOT NULL"
        " AND (stations.controlling_faction IS NULL OR excluded.last_seen_at >= stations.last_seen_at)"
        " THEN excluded.controlling_faction ELSE stations.controlling_faction END,"
        " system_address = COALESCE(excluded.system_address, stations.system_address),"
        " star_system = COALESCE(excluded.star_system, stations.star_system),"
        " station_name = COALESCE(excluded.station_name, stations.station_name),"
        " station_type = COALESCE(excluded.station_type, stations.station_type),"
        " landing_pads = COALESCE(excluded.landing_pads, stations.landing_pads),"
        " dist_from_star_ls = COALESCE(excluded.dist_from_star_ls, stations.dist_from_star_ls),"
        " station_economy = COALESCE(excluded.station_economy, stations.station_economy),"
        f" services = CASE WHEN {accept_services} THEN excluded.services ELSE stations.services END,"
        f" services_at = CASE WHEN {accept_services} THEN excluded.services_at ELSE stations.services_at END,"
        " is_carrier = MAX(stations.is_carrier, excluded.is_carrier),"
        " is_stronghold_carrier = MAX(stations.is_stronghold_carrier, excluded.is_stronghold_carrier),"
        " first_seen_at = MIN(stations.first_seen_at, excluded.first_seen_at),"
        " last_seen_at = MAX(stations.last_seen_at, excluded.last_seen_at),"
        " last_source = CASE WHEN excluded.last_seen_at >= stations.last_seen_at THEN excluded.last_source"
        " ELSE stations.last_source END",
        (
            station.market_id,
            station.system_address,
            station.star_system,
            station.station_name,
            station.station_type,
            _json(station.landing_pads),
            station.dist_from_star_ls,
            station.station_economy,
            _json(station.services),
            int(station.is_carrier),
            int(station.is_stronghold_carrier),
            station.seen_at,
            station.seen_at,
            station.source,
            station.max_pad,
            station.body_name,
            station.controlling_faction,
            station.seen_at if station.services is not None else None,
        ),
    )


def set_station_body(
    conn: sqlite3.Connection,
    market_id: int,
    system_address: int | None,
    station_name: str | None,
    body_name: str,
    seen_at: str,
    source: str,
) -> None:
    """Corps d'une station au sol, lu en approche (`ApproachSettlement`) : la ligne est créée au besoin, le reste
    (type, pads, marché) viendra de l'amarrage ou d'une autre source."""
    conn.execute(
        "INSERT INTO stations (market_id, system_address, station_name, is_carrier, is_stronghold_carrier,"
        " first_seen_at, last_seen_at, last_source, body_name) VALUES (?, ?, ?, 0, 0, ?, ?, ?, ?)"
        " ON CONFLICT(market_id) DO UPDATE SET body_name = excluded.body_name,"
        " system_address = COALESCE(stations.system_address, excluded.system_address),"
        " station_name = COALESCE(stations.station_name, excluded.station_name)",
        (market_id, system_address, station_name, seen_at, seen_at, source, body_name),
    )


def upsert_signal_sighting(conn: sqlite3.Connection, sighting: SignalSighting) -> None:
    conn.execute(
        "INSERT INTO signal_sightings (system_address, signal_name, signal_type, star_system, is_station,"
        " signal_class, first_seen_at, last_seen_at, sightings, last_source, threat_level, spawning_power,"
        " opposing_power) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)"
        " ON CONFLICT(system_address, signal_name, signal_type) DO UPDATE SET"
        " star_system = COALESCE(excluded.star_system, signal_sightings.star_system),"
        " is_station = COALESCE(excluded.is_station, signal_sightings.is_station),"
        " signal_class = excluded.signal_class,"
        " first_seen_at = MIN(signal_sightings.first_seen_at, excluded.first_seen_at),"
        " last_seen_at = MAX(signal_sightings.last_seen_at, excluded.last_seen_at),"
        " sightings = signal_sightings.sightings + 1,"
        " last_source = CASE WHEN excluded.last_seen_at >= signal_sightings.last_seen_at THEN excluded.last_source"
        " ELSE signal_sightings.last_source END,"
        " threat_level = COALESCE(excluded.threat_level, signal_sightings.threat_level),"
        " spawning_power = COALESCE(excluded.spawning_power, signal_sightings.spawning_power),"
        " opposing_power = COALESCE(excluded.opposing_power, signal_sightings.opposing_power)",
        (
            sighting.system_address,
            sighting.signal_name,
            sighting.signal_type or "",
            sighting.star_system,
            None if sighting.is_station is None else int(sighting.is_station),
            sighting.signal_class,
            sighting.seen_at,
            sighting.seen_at,
            sighting.source,
            sighting.threat_level,
            sighting.spawning_power,
            sighting.opposing_power,
        ),
    )


def upsert_ring_signals(
    conn: sqlite3.Connection,
    system_address: int,
    star_system: str | None,
    body_id: int,
    body_name: str | None,
    signals: dict[str, int],
    observed_at: str,
    source: str,
    complete: bool = False,
) -> None:
    ring_hotspots.store(
        conn,
        system_address,
        star_system,
        body_id,
        body_name,
        signals,
        observed_at,
        source,
        "complete"
        if complete
        and source in ("journal", "eddn")
        and ring_hotspots.exact_identity(system_address, body_id, body_name)
        else "partial",
    )


def drop_body_ring_signals(conn: sqlite3.Connection, system_address: int, body_id: int, source: str) -> None:
    """Retire le cumul des hotspots d'un corps écrit par cette source, quand ses anneaux sont relevés un par un
    (`sources.spansh`) : il ne servirait plus qu'à prêter à un anneau les hotspots de son voisin."""
    conn.execute(
        "DELETE FROM ring_signals WHERE system_address = ? AND body_id = ? AND source = ?",
        (system_address, body_id, source),
    )


def mark_ring_scanned(
    conn: sqlite3.Connection,
    system_address: int,
    star_system: str | None,
    body_id: int,
    body_name: str | None,
    observed_at: str,
    source: str,
) -> None:
    """Anneau cartographié (`SAAScanComplete`) : ligne de signaux vide, jamais écrasante.

    Une liste de signaux reçue séparément précise son contenu. La fin de cartographie reçue seule distingue
    un anneau cartographié d'un anneau jamais cartographié, sans certifier la liste de ses hotspots.
    """
    conn.execute(
        "INSERT OR IGNORE INTO ring_signals (system_address, body_id, star_system, body_name, signals,"
        " observed_at, source,coverage) VALUES (?, ?, ?, ?, '{}', ?, ?, ?)",
        (
            system_address,
            body_id,
            star_system,
            body_name,
            observed_at,
            source,
            "local_scan"
            if source == "journal" and ring_hotspots.exact_identity(system_address, body_id, body_name)
            else "partial",
        ),
    )


def upsert_body_rings(
    conn: sqlite3.Connection,
    system_address: int,
    star_system: str | None,
    body_id: int,
    body_name: str | None,
    reserve_level: str | None,
    rings: list[dict[str, Any]],
    distance_ls: float | None,
    observed_at: str,
    source: str,
) -> None:
    conn.execute(
        "INSERT INTO body_rings (system_address, body_id, star_system, body_name, reserve_level, rings, distance_ls,"
        " observed_at, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(system_address, body_id) DO UPDATE SET"
        " star_system = COALESCE(excluded.star_system, body_rings.star_system),"
        " body_name = COALESCE(excluded.body_name, body_rings.body_name),"
        " reserve_level = COALESCE(excluded.reserve_level, body_rings.reserve_level),"
        " rings = excluded.rings, distance_ls = COALESCE(excluded.distance_ls, body_rings.distance_ls),"
        " observed_at = excluded.observed_at, source = excluded.source"
        " WHERE excluded.observed_at >= body_rings.observed_at",
        (
            system_address,
            body_id,
            star_system,
            body_name,
            reserve_level,
            _json(rings),
            distance_ls,
            observed_at,
            source,
        ),
    )


# --- marchés ---------------------------------------------------------------------------------------


def upsert_market(
    conn: sqlite3.Connection,
    market_id: int,
    system_name: str | None,
    station_name: str | None,
    is_carrier: bool,
    seen_at: str,
    source: str,
) -> None:
    conn.execute(
        "INSERT INTO markets (market_id, system_name, station_name, is_carrier, first_seen_at, last_seen_at,"
        " last_source) VALUES (?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(market_id) DO UPDATE SET"
        " system_name = COALESCE(excluded.system_name, markets.system_name),"
        " station_name = COALESCE(excluded.station_name, markets.station_name),"
        " is_carrier = MAX(markets.is_carrier, excluded.is_carrier),"
        " first_seen_at = MIN(markets.first_seen_at, excluded.first_seen_at),"
        " last_seen_at = MAX(markets.last_seen_at, excluded.last_seen_at),"
        " last_source = CASE WHEN excluded.last_seen_at >= markets.last_seen_at THEN excluded.last_source"
        " ELSE markets.last_source END",
        (market_id, system_name, station_name, int(is_carrier), seen_at, seen_at, source),
    )


def record_market_observations(
    conn: sqlite3.Connection,
    market_id: int,
    observed_at: str,
    gateway_at: str | None,
    source: str,
    items: Iterable[MarketItem],
    watch: frozenset[str] | None,
    *,
    retain_initial_quotes: bool = False,
    _transaction_owned: bool = False,
) -> tuple[int, int]:
    """Enregistre les ordres d'un marché ; renvoie (lignes insérées, lignes confirmées sans changement).

    Le prix moyen galactique qu'un marché annonce (journal, EDDN, Ardent) tient à jour `commodity_means`.
    """
    if retain_initial_quotes and source != "local":
        raise ValueError("Initial no-demand quotes require a trusted local snapshot")
    with nullcontext() if _transaction_owned and conn.in_transaction else market_write(conn):
        return _record_market_observations(
            conn, market_id, observed_at, gateway_at, source, items, watch, retain_initial_quotes
        )


def record_public_market_observations(
    conn: sqlite3.Connection,
    market_id: int,
    observed_at: str,
    gateway_at: str | None,
    source: str,
    items: Iterable[MarketItem],
    watch: frozenset[str] | None,
    prohibited: tuple[str, ...] = (),
    *,
    _transaction_owned: bool = False,
) -> tuple[int, int]:
    """Receive dated commodity rows from their public normalizer, including explicit prohibitions."""
    if source not in {"eddn", "spansh", "ardent"} or (prohibited and source != "eddn"):
        raise ValueError("Unknown public market receipt")
    banned = frozenset(prohibited)
    if banned:
        items = chain(
            (item for item in items if item.commodity not in banned),
            (MarketItem(symbol, None, None, None, None) for symbol in sorted(banned)),
        )
    with nullcontext() if _transaction_owned and conn.in_transaction else market_write(conn):
        return _record_market_observations(conn, market_id, observed_at, gateway_at, source, items, watch, True, banned)


def _record_market_observations(
    conn: sqlite3.Connection,
    market_id: int,
    observed_at: str,
    gateway_at: str | None,
    source: str,
    items: Iterable[MarketItem],
    watch: frozenset[str] | None,
    retain_initial_quotes: bool,
    prohibited: frozenset[str] = frozenset(),
) -> tuple[int, int]:
    inserted = 0
    confirmed = 0
    fixed_market: bool | None = None
    current_quotes_changed = False
    for item in items:
        if watch is not None and item.commodity not in watch:
            continue
        if retain_initial_quotes and (
            type(item.sell_price) is bool or type(item.demand) is bool or type(item.supply) is bool
        ):
            continue
        if item.mean_price:
            conn.execute(
                "INSERT INTO commodity_means (commodity, mean_price, observed_at) VALUES (?, ?, ?)"
                " ON CONFLICT(commodity) DO UPDATE SET mean_price = excluded.mean_price,"
                " observed_at = excluded.observed_at WHERE excluded.observed_at > commodity_means.observed_at",
                (item.commodity, int(item.mean_price), observed_at),
            )
        latest = conn.execute(
            "SELECT obs_id, sell_price, buy_price, demand, supply, demand_bracket, observed_at, last_confirmed_at,"
            " change_kind"
            " FROM market_observations WHERE market_id = ? AND commodity = ? AND is_latest = 1",
            (market_id, item.commodity),
        ).fetchone()
        kind = "first"
        demand_bracket = item.demand_bracket
        if latest is None and not item.demand and not item.supply and item.commodity not in prohibited:
            if not (
                retain_initial_quotes
                and type(item.sell_price) is int
                and item.sell_price > 0
                and type(item.demand) is int
                and item.demand == 0
                and type(item.supply) is int
                and item.supply == 0
            ):
                continue
            if source != "local":
                if fixed_market is None:
                    # A prior carrier identification survives later messages that omit its type.
                    fixed_market = (
                        conn.execute(
                            "SELECT 1 FROM markets m LEFT JOIN stations s ON s.market_id=m.market_id"
                            " WHERE m.market_id=? AND m.market_id>0 AND m.is_carrier=0 AND COALESCE(s.is_carrier,0)=0"
                            " AND COALESCE(s.is_stronghold_carrier,0)=0 AND m.system_name<>'' AND m.station_name<>''",
                            (market_id,),
                        ).fetchone()
                        is not None
                    )
                if not fixed_market:
                    continue
        if latest is not None:
            same_order = (
                latest["sell_price"] == item.sell_price
                and latest["buy_price"] == item.buy_price
                and latest["demand"] == item.demand
                and latest["supply"] == item.supply
                and (demand_bracket is None or demand_bracket == latest["demand_bracket"])
            )
            banned_now = item.commodity in prohibited
            was_banned = latest["change_kind"] == "prohibited"
            if same_order and was_banned and not banned_now:
                # A line without prices or quantities says nothing about legality.
                continue
            if banned_now and not was_banned:
                same_order = False
            if same_order and observed_at >= latest["observed_at"]:
                if observed_at > latest["last_confirmed_at"]:
                    current_quotes_changed = True
                    conn.execute(
                        "UPDATE market_observations SET last_confirmed_at = ? WHERE obs_id = ?",
                        (observed_at, latest["obs_id"]),
                    )
                confirmed += 1
                continue
            latest_at = max(latest["observed_at"], latest["last_confirmed_at"])
            if observed_at < latest_at or (observed_at == latest_at and was_banned):
                if (
                    retain_initial_quotes
                    and source != "local"
                    and (not observed_at or (not item.demand and not item.supply))
                    and conn.execute(
                        "SELECT 1 FROM market_observations WHERE market_id=? AND commodity=? AND is_latest=0"
                        " AND observed_at=? AND source=? AND sell_price IS ? AND buy_price IS ?"
                        " AND demand IS ? AND supply IS ? AND demand_bracket IS ? AND supply_bracket IS ? LIMIT 1",
                        (
                            market_id,
                            item.commodity,
                            observed_at,
                            source,
                            item.sell_price,
                            item.buy_price,
                            item.demand,
                            item.supply,
                            demand_bracket,
                            item.supply_bracket,
                        ),
                    ).fetchone()
                    is not None
                ):
                    confirmed += 1
                    continue
                kind = "late"
            else:
                kind = "change"
                if demand_bracket is None and latest["demand"] == item.demand:
                    demand_bracket = latest["demand_bracket"]
                conn.execute("UPDATE market_observations SET is_latest = 0 WHERE obs_id = ?", (latest["obs_id"],))
        if item.commodity in prohibited and kind != "late":
            kind = "prohibited"
        conn.execute(
            "INSERT INTO market_observations (market_id, commodity, sell_price, buy_price, demand, supply,"
            " demand_bracket, supply_bracket, mean_price, observed_at, last_confirmed_at, gateway_at, source,"
            " is_latest, change_kind) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                market_id,
                item.commodity,
                item.sell_price,
                item.buy_price,
                item.demand,
                item.supply,
                demand_bracket,
                item.supply_bracket,
                item.mean_price,
                observed_at,
                observed_at,
                gateway_at,
                source,
                0 if kind == "late" else 1,
                kind,
            ),
        )
        inserted += 1
        current_quotes_changed |= kind != "late"
    if current_quotes_changed:
        market_regions.mark_quotes(conn, market_id)
        if source == "ardent":
            mark_range_prices_changed(conn, located=True)
    return inserted, confirmed


def record_local_market_observations(
    conn: sqlite3.Connection,
    market_id: int,
    observed_at: str,
    items: Iterable[MarketItem],
    *,
    _transaction_owned: bool = False,
) -> tuple[int, int]:
    """Keep positive first quotes from validated Market.json, even at explicit zero demand and stock."""
    return record_market_observations(
        conn,
        market_id,
        observed_at,
        None,
        "local",
        items,
        None,
        retain_initial_quotes=True,
        _transaction_owned=_transaction_owned,
    )


_MARKET_RECEIPTS = (record_market_observations, record_public_market_observations, record_local_market_observations)


def apply_owned_op(conn: sqlite3.Connection, fn: Callable[..., Any], args: tuple[Any, ...]) -> Any:
    """The caller rolls back the operation on failure. Other callbacks retain their own receipt boundaries."""
    if any(fn is receipt for receipt in _MARKET_RECEIPTS):
        return fn(conn, *args, _transaction_owned=True)
    return fn(conn, *args)


def apply_owned_batch(conn: sqlite3.Connection, ops: Sequence[Op]) -> None:
    """Apply one lot inside its collector's transaction or its writer's operation savepoint."""
    for fn, args in ops:
        apply_owned_op(conn, fn, args)


def insert_market_snapshot(conn: sqlite3.Connection, snapshot: MarketSnapshot) -> bool:
    cur = conn.execute(
        "INSERT OR IGNORE INTO market_snapshots (market_id, station_name, star_system, station_type, captured_at,"
        " file_mtime, sha256, item_count, payload_zlib, trigger, ingested_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            snapshot.market_id,
            snapshot.station_name,
            snapshot.star_system,
            snapshot.station_type,
            snapshot.captured_at,
            snapshot.file_mtime,
            snapshot.sha256,
            snapshot.item_count,
            snapshot.payload_zlib,
            snapshot.trigger,
            now_iso(),
        ),
    )
    return cur.rowcount > 0


def prune_market_observations(conn: sqlite3.Connection, older_than_days: int) -> int:
    """Supprime l'historique de marché non courant plus ancien que N jours ; la dernière ligne reste."""
    cutoff = iso_utc(datetime.now(UTC) - timedelta(days=older_than_days))
    cur = conn.execute(
        "DELETE FROM market_observations WHERE is_latest = 0 AND observed_at < ?",
        (cutoff,),
    )
    return cur.rowcount


# --- statistiques EDDN et état --------------------------------------------------------------------


def add_eddn_stats(conn: sqlite3.Connection, hour: str, schema_ref: str, counters: dict[str, int]) -> None:
    values = [int(counters.get(column, 0)) for column in STATS_COLUMNS]
    placeholders = ", ".join("?" for _ in STATS_COLUMNS)
    updates = ", ".join(f"{column} = eddn_stats.{column} + excluded.{column}" for column in STATS_COLUMNS)
    conn.execute(
        f"INSERT INTO eddn_stats (hour, schema_ref, {', '.join(STATS_COLUMNS)}) VALUES (?, ?, {placeholders})"
        f" ON CONFLICT(hour, schema_ref) DO UPDATE SET {updates}",
        (hour, schema_ref, *values),
    )


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone()
    return row is not None


def status_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    def scalar(sql: str, *params: Any) -> Any:
        row = conn.execute(sql, params).fetchone()
        return row[0] if row else None

    summary: dict[str, Any] = {
        "journal_files": scalar("SELECT COUNT(*) FROM journal_files"),
        "journal_events": scalar("SELECT COUNT(*) FROM journal_events"),
        "journal_last_event_at": scalar("SELECT MAX(timestamp) FROM journal_events"),
        "market_snapshots": scalar("SELECT COUNT(*) FROM market_snapshots"),
        "market_snapshot_last_at": scalar("SELECT MAX(captured_at) FROM market_snapshots"),
        "systems": scalar("SELECT COUNT(*) FROM systems"),
        "systems_with_powerplay": scalar("SELECT COUNT(*) FROM systems WHERE powerplay_state IS NOT NULL"),
        "pp_observations": scalar("SELECT COUNT(*) FROM pp_observations"),
        "pp_last_observed_at": scalar("SELECT MAX(pp_observed_at) FROM systems"),
        "stations": scalar("SELECT COUNT(*) FROM stations"),
        "stronghold_carriers": scalar("SELECT COUNT(*) FROM stations WHERE is_stronghold_carrier = 1"),
        "signal_sightings": scalar("SELECT COUNT(*) FROM signal_sightings"),
        "res_systems": scalar(
            "SELECT COUNT(DISTINCT system_address) FROM signal_sightings WHERE signal_class LIKE 'res%'"
        ),
        "ring_signals": scalar("SELECT COUNT(*) FROM ring_signals"),
        "body_rings": scalar("SELECT COUNT(*) FROM body_rings"),
        "markets": scalar("SELECT COUNT(*) FROM markets"),
        "market_observations": scalar("SELECT COUNT(*) FROM market_observations"),
        "market_last_observed_at": scalar("SELECT MAX(observed_at) FROM market_observations"),
        "collector_runs": scalar("SELECT COUNT(*) FROM collector_runs"),
        "last_run_started_at": scalar("SELECT MAX(started_at) FROM collector_runs"),
    }
    if _table_exists(conn, "sales"):
        summary["system_visits"] = scalar("SELECT COUNT(*) FROM system_visits")
        summary["mining_sessions"] = scalar("SELECT COUNT(*) FROM mining_sessions WHERE tons > 0")
        summary["mined_sales"] = scalar("SELECT COUNT(*) FROM sales WHERE mined = 1")
        summary["mined_sales_with_merits"] = scalar("SELECT COUNT(*) FROM sales WHERE mined = 1 AND merits IS NOT NULL")
    by_state = conn.execute(
        "SELECT powerplay_state, COUNT(*) FROM systems WHERE powerplay_state IS NOT NULL GROUP BY powerplay_state"
    ).fetchall()
    summary["systems_by_state"] = {row[0]: row[1] for row in by_state}
    last_day = iso_utc(datetime.now(UTC) - timedelta(hours=24))[:13]
    stats = conn.execute(
        f"SELECT schema_ref, {', '.join(f'SUM({c})' for c in STATS_COLUMNS)} FROM eddn_stats"
        " WHERE hour >= ? GROUP BY schema_ref ORDER BY schema_ref",
        (last_day,),
    ).fetchall()
    summary["eddn_last_24h"] = {row[0]: dict(zip(STATS_COLUMNS, row[1:], strict=True)) for row in stats}
    return summary


# --- phase B : requêtes sortantes, sites communautaires, candidats ---------------------------------


def record_source_request(
    conn: sqlite3.Connection,
    requested_at: str,
    method: str,
    host: str,
    path: str,
    status: int | None,
    nbytes: int,
    duration_ms: int,
    error: str | None = None,
) -> int:
    cursor = conn.execute(
        "INSERT INTO source_requests (requested_at, method, host, path, status, bytes, duration_ms, error)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (requested_at, method, host, path, status, nbytes, duration_ms, error),
    )
    return cursor.lastrowid


def upsert_site(
    conn: sqlite3.Connection,
    *,
    source: str,
    system_name: str,
    ring_name: str | None,
    material: str | None,
    res_level: str | None,
    overlap: str | None,
    note: str | None,
    source_url: str | None,
    fetched_at: str,
    system_address: int | None = None,
) -> None:
    conn.execute(
        "INSERT INTO site_catalog (source, system_name, ring_name, material, res_level, overlap, note, source_url,"
        " fetched_at, system_address) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(source, system_name, ring_name, material, res_level, overlap) DO UPDATE SET"
        " note = excluded.note, source_url = excluded.source_url, fetched_at = excluded.fetched_at,"
        " system_address = COALESCE(excluded.system_address, site_catalog.system_address)",
        (
            source,
            system_name.strip(),
            (ring_name or "").strip(),
            (material or "").strip(),
            (res_level or "").strip(),
            (overlap or "").strip(),
            note,
            source_url,
            fetched_at,
            system_address,
        ),
    )


def resolve_site_addresses(conn: sqlite3.Connection) -> int:
    """Renseigne l'adresse des sites dont le nom de système est déjà connu dans `systems`."""
    cur = conn.execute(
        "UPDATE site_catalog SET system_address = (SELECT s.system_address FROM systems s"
        " WHERE s.name = site_catalog.system_name COLLATE NOCASE LIMIT 1)"
        " WHERE system_address IS NULL AND EXISTS (SELECT 1 FROM systems s"
        " WHERE s.name = site_catalog.system_name COLLATE NOCASE)"
    )
    return cur.rowcount


def unresolved_site_systems(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT DISTINCT system_name FROM site_catalog WHERE system_address IS NULL ORDER BY system_name"
    ).fetchall()
    return [row[0] for row in rows]


def system_by_name(conn: sqlite3.Connection, name: str) -> sqlite3.Row | None:
    """Le système de ce nom (sans égard à la casse). Deux systèmes du même nom existent dans la galaxie : le préféré
    est celui dont l'état Powerplay est connu, puis le dernier vu, puis la plus petite adresse ; la recherche du
    bandeau de contexte range les homonymes dans le même ordre (`frame_view.SystemIndex`)."""
    return conn.execute(
        "SELECT * FROM systems WHERE name = ? COLLATE NOCASE"
        " ORDER BY powerplay_state IS NULL, last_seen_at DESC, system_address LIMIT 1",
        (name,),
    ).fetchone()


CANDIDATE_HEAD_REVISION_KEY = "ranking:head_revision:v1"
CANDIDATE_PROOF_PARAMETER = "ranking_provenance"
CANDIDATE_PROJECTION_PARAMETER = "ranking_projection"
CANDIDATE_PROJECTION_VERSION = 1
CANDIDATE_SALE_ALTERNATIVES = 6
_CANDIDATE_PENDING_PARAMETER = "_ranking_creation"
_CANDIDATE_PARAMETER_LIMIT = 262_144
_CANDIDATE_INTEGER_MAX = (1 << 63) - 1
_CANDIDATE_PAYLOAD_DOMAIN = b"emerit-ranking-sql-v1\x00"
_CANDIDATE_AUTHORITY = object()
_CANDIDATE_DATA_COLUMNS = (
    "system_address, system_name, status, score, controlling_power,"
    " powerplay_state, pp_observed_at, best_commodity, best_sell_price, best_demand, best_station,"
    " best_station_pad, best_price_observed_at, res_level, carrier_status, distance_ly, reasons, checklist,"
    " evidence"
)
_CANDIDATE_INSERT_SQL = (
    f"INSERT INTO candidates (run_id, rank, {_CANDIDATE_DATA_COLUMNS})"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def candidate_refresh_values(conn, run_id, address):
    """Fetch the same projected columns, in the same order used to seal the native row."""
    return conn.execute(
        f"SELECT {_CANDIDATE_DATA_COLUMNS} FROM candidates WHERE system_address=? AND run_id=?", (address, run_id)
    ).fetchone()


class CandidateWriteError(RuntimeError):
    """A candidate mutation cannot be admitted without altering its proof."""


class CandidateFrameError(CandidateWriteError):
    """A transported row no longer contains its original canonical bindings."""


def candidate_projection_version(value: Mapping[str, Any], *, key: str = CANDIDATE_PROJECTION_PARAMETER) -> int | None:
    """Absent means historical full evidence; every present marker is closed."""
    if key not in value:
        return None
    version = value[key]
    if type(version) is not int or version != CANDIDATE_PROJECTION_VERSION:
        raise CandidateWriteError("Unsupported candidate projection version")
    return version


def _candidate_projection_proof(parameters: Mapping[str, Any], proof: Mapping[str, Any]) -> int | None:
    version = candidate_projection_version(parameters)
    if version != candidate_projection_version(proof, key="projection_version"):
        raise CandidateWriteError("Candidate projection differs from its sealed provenance")
    return version


class CandidateCommitAmbiguous(CandidateWriteError):
    """A candidate COMMIT failed after SQLite closed its transaction."""


@dataclass(frozen=True)
class CandidateHeadToken:
    revision: int
    run_id: int | None
    digest: str


class CandidateWriteTransaction:
    """One owned immediate transaction, never a borrowed SQLite transaction."""

    def __init__(self, conn: sqlite3.Connection, key: object) -> None:
        if key is not _CANDIDATE_AUTHORITY:
            raise CandidateWriteError("Candidate transaction authority is unavailable")
        self.connection = conn
        self.active = True
        self.committed = False
        self.rolled_back = False
        self.committed_changes: int | None = None
        self.revision: int | None = None
        self.creation: CandidateCreation | None = None


class CandidateCreation:
    """Private authority for the exact new run within one owned transaction."""

    def __init__(
        self,
        scope: CandidateWriteTransaction,
        proof: dict[str, Any],
        digest: str,
        count: int,
        limits: tuple[int, int, int],
        key: object,
    ):
        if key is not _CANDIDATE_AUTHORITY:
            raise CandidateWriteError("Native candidate creation authority is unavailable")
        self.scope = scope
        self.run_id: int | None = None
        self.sealed = False
        self._proof = dict(proof)
        self._expected_digest, self._expected_count = digest, count
        self._parameter_limit, self._row_limit, self._payload_limit = limits
        self._digest = hashlib.sha256(_CANDIDATE_PAYLOAD_DOMAIN)
        self._count = 0
        self._bytes = 0
        self.pending_parameters: str | None = None


_CANDIDATE_WRITES: ContextVar[tuple[CandidateWriteTransaction, ...]] = ContextVar("candidate_writes", default=())


def _candidate_scope(conn: sqlite3.Connection) -> CandidateWriteTransaction | None:
    return next((scope for scope in _CANDIDATE_WRITES.get() if scope.connection is conn and scope.active), None)


@contextmanager
def candidate_write_transaction(conn: sqlite3.Connection) -> Iterator[CandidateWriteTransaction]:
    """Own BEGIN IMMEDIATE, or join only this owner's active candidate scope.

    Plain SQLite connections remain supported for unsealed legacy writes. An
    already open foreign transaction is refused before any candidate mutation.
    """
    previous = _candidate_scope(conn)
    if previous is not None:
        if not conn.in_transaction:
            raise CandidateWriteError("The candidate transaction was closed outside its owner")
        yield previous
        return
    if conn.in_transaction:
        raise CandidateWriteError("An existing transaction has no candidate write authority")
    conn.execute("BEGIN IMMEDIATE")
    scope = CandidateWriteTransaction(conn, _CANDIDATE_AUTHORITY)
    token = _CANDIDATE_WRITES.set((*_CANDIDATE_WRITES.get(), scope))
    try:
        yield scope
        if scope.creation is not None and not scope.creation.sealed:
            raise CandidateWriteError("The native candidate payload was not sealed")
        if not conn.in_transaction:
            raise CandidateWriteError("The candidate transaction was closed outside its owner")
        try:
            conn.execute("COMMIT")
        except BaseException as exc:
            if not conn.in_transaction:
                raise CandidateCommitAmbiguous("The candidate commit outcome is unknown") from exc
            raise
        scope.committed_changes = conn.total_changes
        scope.committed = True
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
            scope.rolled_back = True
        raise
    finally:
        scope.active = False
        _CANDIDATE_WRITES.reset(token)


def _candidate_json(value: Any) -> str:
    try:
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        encoded.encode("utf-8")
        return encoded
    except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
        raise CandidateWriteError("Invalid candidate JSON value") from exc


def pack_alternative_roles(options: list) -> list:
    """Keep the first complete role for each distinct JSON value within this row."""
    first = {}
    packed = []
    for index, option in enumerate(options):
        if isinstance(option, dict) and "role_context_ref" in option:
            raise CandidateWriteError("Unexpected alternative role reference in fresh evidence")
        role = option.get("role_context") if isinstance(option, dict) else None
        if isinstance(role, dict) and len(options) <= CANDIDATE_SALE_ALTERNATIVES:
            key = _candidate_json(role)
            if key in first:
                option = option.copy()
                del option["role_context"]
                option["role_context_ref"] = [first[key], hashlib.sha256(key.encode()).hexdigest()]
            else:
                first[key] = index
        packed.append(option)
    return packed


def receive_alternative_roles(evidence: dict, *, expand: bool) -> None:
    """Check each pointer against a preceding full role in this row before restoring it."""
    options = evidence.get("alternatives")
    if not isinstance(options, list):
        return
    anchors = {}
    restored = []
    for index, option in enumerate(options):
        if not isinstance(option, dict) or "role_context_ref" not in option:
            continue
        ref = option["role_context_ref"]
        if (
            evidence.get(CANDIDATE_PROJECTION_PARAMETER) != CANDIDATE_PROJECTION_VERSION
            or len(options) > CANDIDATE_SALE_ALTERNATIVES
            or "role_context" in option
            or type(ref) is not list
            or len(ref) != 2
            or type(ref[0]) is not int
            or not 0 <= ref[0] < index
        ):
            raise CandidateWriteError("Invalid alternative role reference")
        source, digest = ref
        if source not in anchors:
            anchor = options[source]
            if (
                not isinstance(anchor, dict)
                or "role_context_ref" in anchor
                or not isinstance(anchor.get("role_context"), dict)
            ):
                raise CandidateWriteError("Alternative role has no complete local source")
            key = _candidate_json(anchor["role_context"])
            if any(
                isinstance(previous, dict)
                and isinstance(previous.get("role_context"), dict)
                and _candidate_json(previous["role_context"]) == key
                for previous in options[:source]
            ):
                raise CandidateWriteError("Alternative role reference skips its first complete source")
            anchors[source] = hashlib.sha256(key.encode()).hexdigest()
        if anchors[source] != digest:
            raise CandidateWriteError("Alternative role differs from its source")
        if expand:
            restored.append((index, source))
    for index, source in restored:
        option = options[index]
        del option["role_context_ref"]
        option["role_context"] = deepcopy(options[source]["role_context"])


def _candidate_object_and_json(text: str) -> tuple[dict[str, Any], str]:
    def pairs(values):
        result = {}
        for key, value in values:
            if key in result:
                raise CandidateWriteError("Duplicate candidate parameter key")
            result[key] = value
        return result

    def constant(_value):
        raise CandidateWriteError("Non-finite candidate parameter")

    try:
        result = json.loads(text, object_pairs_hook=pairs, parse_constant=constant)
        if not isinstance(result, dict):
            raise CandidateWriteError("Candidate parameters must be an object")
        canonical = _candidate_json(result)
        return result, canonical
    except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
        raise CandidateWriteError("Invalid candidate parameters") from exc


def _candidate_object(text: str) -> dict[str, Any]:
    return _candidate_object_and_json(text)[0]


def _bounded_candidate_parameters(conn: sqlite3.Connection, run_id: int, limit: int) -> dict[str, Any]:
    row = conn.execute(
        "SELECT CASE WHEN length(CAST(parameters AS BLOB)) <= ? THEN parameters END"
        " FROM candidate_runs WHERE run_id = ?",
        (limit, run_id),
    ).fetchone()
    if row is None or type(row[0]) is not str:
        raise CandidateWriteError("Candidate parameters are absent or exceed their read limit")
    return _candidate_object(row[0])


def read_candidate_head_revision(conn: sqlite3.Connection) -> int | None:
    row = conn.execute(
        "SELECT CASE WHEN length(CAST(value AS BLOB)) <= 19 THEN value END FROM meta WHERE key = ?",
        (CANDIDATE_HEAD_REVISION_KEY,),
    ).fetchone()
    if row is None:
        return None
    text = row[0]
    if (
        type(text) is not str
        or not text
        or not text.isascii()
        or not text.isdecimal()
        or (len(text) > 1 and text[0] == "0")
        or int(text) > _CANDIDATE_INTEGER_MAX
    ):
        raise CandidateWriteError("Invalid candidate head revision")
    return int(text)


def initialize_candidate_head_revision(
    conn: sqlite3.Connection, *, max_runs: int, max_parameters_bytes: int, max_history_bytes: int
) -> int:
    """Explicitly activate the head revision after bounded legacy inspection."""
    if any(type(v) is not int or v < 1 for v in (max_runs, max_parameters_bytes, max_history_bytes)):
        raise CandidateWriteError("Invalid candidate history inspection limits")
    with candidate_write_transaction(conn):
        current = read_candidate_head_revision(conn)
        if current is not None:
            return current
        count = conn.execute("SELECT COUNT(*) FROM (SELECT 1 FROM candidate_runs LIMIT ?)", (max_runs + 1,)).fetchone()[
            0
        ]
        if count > max_runs:
            raise CandidateWriteError("Candidate history exceeds the initialization limit")
        total = 0
        for row in conn.execute(
            "SELECT length(CAST(parameters AS BLOB)),"
            " CASE WHEN length(CAST(parameters AS BLOB)) <= ? THEN parameters END FROM candidate_runs",
            (max_parameters_bytes,),
        ):
            if type(row[0]) is not int or type(row[1]) is not str:
                raise CandidateWriteError("Candidate history parameters exceed their read limit")
            total += row[0]
            if total > max_history_bytes:
                raise CandidateWriteError("Candidate history exceeds its byte limit")
            data = _candidate_object(row[1])
            if CANDIDATE_PROOF_PARAMETER in data or _CANDIDATE_PENDING_PARAMETER in data:
                raise CandidateWriteError("Candidate provenance exists without its head revision")
        conn.execute("INSERT INTO meta (key, value) VALUES (?, '0')", (CANDIDATE_HEAD_REVISION_KEY,))
        return 0


def advance_candidate_head_revision(conn: sqlite3.Connection) -> int:
    scope = _candidate_scope(conn)
    if scope is None or not conn.in_transaction:
        raise CandidateWriteError("Candidate head revision needs its owned transaction")
    if scope.revision is not None:
        return scope.revision
    current = read_candidate_head_revision(conn)
    if current is None or current == _CANDIDATE_INTEGER_MAX:
        raise CandidateWriteError("Candidate head revision is unavailable or exhausted")
    next_revision = current + 1
    changed = conn.execute(
        "UPDATE meta SET value = ? WHERE key = ? AND value = ?",
        (str(next_revision), CANDIDATE_HEAD_REVISION_KEY, str(current)),
    ).rowcount
    if changed != 1:
        raise CandidateWriteError("Candidate head revision changed")
    scope.revision = next_revision
    return next_revision


def _candidate_touch_head(conn: sqlite3.Connection) -> None:
    # Existing legacy-only stores need no implicit initialization or native stamp.
    if read_candidate_head_revision(conn) is not None:
        scope = _candidate_scope(conn)
        if scope is not None and scope.revision is None:
            candidate_head_token(conn, max_parameters_bytes=_CANDIDATE_PARAMETER_LIMIT)
        advance_candidate_head_revision(conn)


def candidate_head_token(conn: sqlite3.Connection, *, max_parameters_bytes: int) -> CandidateHeadToken:
    if type(max_parameters_bytes) is not int or not 1 <= max_parameters_bytes <= _CANDIDATE_PARAMETER_LIMIT:
        raise CandidateWriteError("Invalid candidate head parameter read limit")
    revision = read_candidate_head_revision(conn)
    if revision is None:
        raise CandidateWriteError("Candidate head revision has not been initialized")
    row = conn.execute(
        "SELECT run_id, generated_at, power, mode, reference_system, candidate_count,"
        " CASE WHEN length(CAST(parameters AS BLOB)) <= ? THEN parameters END"
        " FROM candidate_runs ORDER BY run_id DESC LIMIT 1",
        (max_parameters_bytes,),
    ).fetchone()
    if row is None:
        values, run_id = [], None
    else:
        if type(row[6]) is not str:
            raise CandidateWriteError("Candidate head parameters exceed their read limit")
        parameters = _candidate_object(row[6])
        projection_version = candidate_projection_version(parameters)
        if _CANDIDATE_PENDING_PARAMETER in parameters:
            raise CandidateWriteError("Candidate creation is incomplete")
        if CANDIDATE_PROOF_PARAMETER in parameters:
            proof = parameters[CANDIDATE_PROOF_PARAMETER]
            if (
                type(proof) is not dict
                or type(proof.get("head_revision")) is not int
                or proof["head_revision"] != revision
                or proof.get("run_id") != row[0]
                or proof.get("count") != row[5]
            ):
                raise CandidateWriteError("Candidate head revision conflicts with its sealed provenance")
            _candidate_projection_proof(parameters, proof)
        elif projection_version is not None:
            raise CandidateWriteError("A projected candidate head needs its sealed provenance")
        values, run_id = list(row), int(row[0])
    digest = hashlib.sha256(b"emerit-ranking-head-v1\x00" + _candidate_json(values).encode("utf-8")).hexdigest()
    return CandidateHeadToken(revision, run_id, digest)


def candidate_head_run(conn: sqlite3.Connection, *, max_parameters_bytes: int) -> dict[str, Any] | None:
    """Acquire the physical head with its byte guard before parameter transfer.

    This is acquisition, not admission of its rows, filters or aggregates.
    """
    if type(max_parameters_bytes) is not int or not 1 <= max_parameters_bytes <= _CANDIDATE_PARAMETER_LIMIT:
        raise CandidateWriteError("Invalid candidate head parameter read limit")
    row = conn.execute(
        "SELECT run_id, generated_at, power, mode, reference_system, candidate_count,"
        " CASE WHEN length(CAST(parameters AS BLOB)) <= ? THEN parameters END"
        " FROM candidate_runs ORDER BY run_id DESC LIMIT 1",
        (max_parameters_bytes,),
    ).fetchone()
    if row is None:
        return None
    if type(row[6]) is not str:
        raise CandidateWriteError("Candidate head parameters exceed their read limit")
    names = ("run_id", "generated_at", "power", "mode", "reference_system", "candidate_count", "parameters")
    result = dict(zip(names, row, strict=True))
    result["parameters"] = _candidate_object(row[6])
    return result


def _candidate_mutation_allowed(
    conn: sqlite3.Connection, run_id: int, creation: CandidateCreation | None = None
) -> dict[str, Any]:
    scope = _candidate_scope(conn)
    if scope is not None and scope.creation is not None and creation is not scope.creation:
        raise CandidateWriteError("This transaction belongs to one native candidate creation")
    data = _bounded_candidate_parameters(conn, run_id, _CANDIDATE_PARAMETER_LIMIT)
    if CANDIDATE_PROOF_PARAMETER in data:
        raise CandidateWriteError("Sealed candidate runs are immutable")
    if _CANDIDATE_PENDING_PARAMETER in data:
        scope = _candidate_scope(conn)
        if (
            creation is None
            or scope is None
            or scope.creation is not creation
            or creation.run_id != run_id
            or creation.sealed
        ):
            raise CandidateWriteError("The candidate creation authority does not own this run")
    return data


def _native_candidate_creation(
    conn: sqlite3.Connection,
    *,
    proof: dict[str, Any],
    payload_digest: str,
    count: int,
    limits: tuple[int, int, int],
) -> CandidateCreation:
    scope = _candidate_scope(conn)
    if scope is None or not conn.in_transaction or scope.creation is not None or scope.revision is not None:
        raise CandidateWriteError("Native creation needs an unused owned candidate transaction")
    creation = CandidateCreation(scope, proof, payload_digest, count, limits, _CANDIDATE_AUTHORITY)
    scope.creation = creation
    return creation


def _seal_candidate_creation(
    conn: sqlite3.Connection, creation: CandidateCreation, *, filter_text: str | None = None
) -> dict[str, Any]:
    scope = _candidate_scope(conn)
    if (
        scope is None
        or scope.creation is not creation
        or creation.sealed
        or creation.run_id is None
        or creation._count != creation._expected_count
        or creation._digest.hexdigest() != creation._expected_digest
        or scope.revision is None
    ):
        raise CandidateWriteError("The inserted candidate payload differs from its capture")
    head = candidate_head_run(conn, max_parameters_bytes=creation._parameter_limit)
    if (
        not conn.in_transaction
        or head is None
        or head["run_id"] != creation.run_id
        or head["candidate_count"] != creation._expected_count
        or read_candidate_head_revision(conn) != scope.revision
        or _candidate_json(head["parameters"]) != creation.pending_parameters
    ):
        raise CandidateWriteError("The pending candidate run changed before publication")
    data = head["parameters"]
    data.pop(_CANDIDATE_PENDING_PARAMETER, None)
    proof = {**creation._proof, "head_revision": scope.revision, "run_id": creation.run_id}
    data[CANDIDATE_PROOF_PARAMETER] = proof
    limit = min(_CANDIDATE_PARAMETER_LIMIT, creation._parameter_limit)
    encoded = _candidate_json(data)
    if len(encoded.encode("utf-8")) > limit:
        raise CandidateWriteError("Candidate parameters exceed their write limit")
    if filter_text is not None:
        packet = ranking_filters.pack(filter_text, creation._expected_digest)
        with_filters = _candidate_json({**data, ranking_filters.PARAMETER: packet})
        if len(with_filters.encode("utf-8")) <= limit:
            encoded = with_filters
    before = conn.total_changes
    changed = conn.execute(
        "UPDATE candidate_runs SET parameters = ? WHERE run_id = ?", (encoded, creation.run_id)
    ).rowcount
    if changed != 1 or conn.total_changes - before != 1:
        raise CandidateWriteError("The native candidate run is unavailable")
    creation.sealed = True
    return proof


def insert_candidate_run(
    conn: sqlite3.Connection,
    *,
    generated_at: str,
    power: str,
    mode: str,
    reference_system: str | None,
    parameters: dict[str, Any],
    candidate_count: int,
    creation: CandidateCreation | None = None,
) -> int:
    with candidate_write_transaction(conn) as scope:
        if scope.creation is not None and creation is not scope.creation:
            raise CandidateWriteError("This transaction belongs to one native candidate creation")
        if parameters.keys() & {CANDIDATE_PROOF_PARAMETER, _CANDIDATE_PENDING_PARAMETER, ranking_filters.PARAMETER}:
            raise CandidateWriteError("Candidate provenance is reserved for its native producer")
        stored = dict(parameters)
        candidate_projection_version(stored)
        if creation is not None:
            if (
                scope.creation is not creation
                or creation.run_id is not None
                or candidate_count != creation._expected_count
            ):
                raise CandidateWriteError("The native candidate creation does not match this run")
            _candidate_projection_proof(stored, creation._proof)
            stored[_CANDIDATE_PENDING_PARAMETER] = 1
        encoded = _candidate_json(stored)
        limit = (
            min(_CANDIDATE_PARAMETER_LIMIT, creation._parameter_limit)
            if creation is not None
            else _CANDIDATE_PARAMETER_LIMIT
        )
        if len(encoded.encode("utf-8")) > limit:
            raise CandidateWriteError("Candidate parameters exceed their write limit")
        _candidate_touch_head(conn)
        before = conn.total_changes
        cur = conn.execute(
            "INSERT INTO candidate_runs (generated_at, power, mode, reference_system, parameters, candidate_count)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (generated_at, power, mode, reference_system, encoded, candidate_count),
        )
        run_id = int(cur.lastrowid)
        if creation is not None:
            if cur.rowcount != 1 or conn.total_changes - before != 1:
                raise CandidateWriteError("The native candidate run was not inserted as received")
            creation.run_id = run_id
            creation.pending_parameters = encoded
        return run_id


def activity_estimates(conn: sqlite3.Connection, run_id: int) -> list[sqlite3.Row]:
    """Chaque estimation de mérites par heure de la dernière table, activité par activité.

    Les systèmes exclus n'en font pas partie : ils n'ont pas de score, et une fourchette qui les
    compterait dirait zéro partout."""
    return conn.execute(
        "SELECT json_extract(s.value, '$.key') AS activity,"
        " json_extract(s.value, '$.merits_per_hour') AS merits_per_hour"
        " FROM candidates c, json_each(json_extract(c.evidence, '$.activity_scores')) s"
        " WHERE c.run_id = ? AND c.status != 'exclu'"
        " AND json_extract(s.value, '$.merits_per_hour') IS NOT NULL",
        (run_id,),
    ).fetchall()


def candidates_to_rerank(conn: sqlite3.Connection, run_id: int) -> list[sqlite3.Row]:
    """De quoi reclasser une table sans rien réévaluer : le classement et ce qui le départage."""
    return conn.execute(
        "SELECT candidate_id, status, score, res_level, distance_ly, system_name, reasons, checklist,"
        " json_extract(evidence, '$.activity_scores') AS activity_scores,"
        " json_extract(evidence, '$.hotspot_best.price') AS hotspot_price,"
        " json_extract(evidence, '$.checklist_all') AS checklist_all,"
        " json_extract(evidence, '$.checklist_mining') AS checklist_mining,"
        " json_extract(evidence, '$.check_points_all') AS check_points_all,"
        " json_extract(evidence, '$.reason_points') AS reason_points"
        " FROM candidates WHERE run_id = ?",
        (run_id,),
    ).fetchall()


def station_free_rows(conn: sqlite3.Connection, run_id: int) -> list[sqlite3.Row]:
    """Les lignes d'une table sans station vendable : leur statut, leur cause d'exclusion et ce qui les garderait
    (`evidence.station_free`)."""
    return conn.execute(
        "SELECT status, json_extract(evidence, '$.exclusion') AS exclusion,"
        " json_extract(evidence, '$.station_free') AS station_free"
        " FROM candidates WHERE run_id = ? AND json_extract(evidence, '$.station_free') IS NOT NULL",
        (run_id,),
    ).fetchall()


def update_candidate_ranking(conn: sqlite3.Connection, rows: Sequence[tuple[Any, ...]]) -> None:
    """Écrit le nouveau rang et ce que le choix des activités change, sans relire l'évidence entière :
    (rang, activité retenue, libellé, mérites/h, confiance, activités cochées, points structurés, raisons structurées,
    raisons, statut, points à confirmer, identifiant)."""
    with candidate_write_transaction(conn):
        runs = set()
        for values in rows:
            row = conn.execute("SELECT run_id FROM candidates WHERE candidate_id = ?", (values[-1],)).fetchone()
            if row is not None:
                runs.add(int(row[0]))
        for run_id in runs:
            _candidate_mutation_allowed(conn, run_id)
        head = conn.execute("SELECT MAX(run_id) FROM candidate_runs").fetchone()[0]
        if head in runs:
            _candidate_touch_head(conn)
        conn.executemany(
            "UPDATE candidates SET rank = ?, evidence = json_set("
            " CASE WHEN json_type(evidence, '$.activity_ships') = 'object'"
            " THEN json_set(evidence, '$.best_ship_sort', json_extract(evidence, '$.activity_ships.' || ?2 || '.sort'))"
            " ELSE evidence END, '$.best_activity', ?2, '$.best_activity_label', ?, '$.merits_per_hour_est', ?,"
            " '$.score_confidence', ?, '$.chosen_activities', json(?), '$.check_points', json(?),"
            " '$.reason_points', json(?)), reasons = ?, status = ?, checklist = ?"
            " WHERE candidate_id = ?",
            rows,
        )


def update_candidate_run_parameters(conn: sqlite3.Connection, run_id: int, parameters: Any) -> None:
    """Met à jour les paramètres d'une exécution : le bandeau doit dire ce que la table évalue."""
    with candidate_write_transaction(conn):
        _candidate_mutation_allowed(conn, run_id)
        if not isinstance(parameters, dict) or parameters.keys() & {
            CANDIDATE_PROOF_PARAMETER,
            _CANDIDATE_PENDING_PARAMETER,
            ranking_filters.PARAMETER,
        }:
            raise CandidateWriteError("Candidate provenance is reserved for its native producer")
        encoded = _candidate_json(parameters)
        if len(encoded.encode("utf-8")) > _CANDIDATE_PARAMETER_LIMIT:
            raise CandidateWriteError("Candidate parameters exceed their write limit")
        if conn.execute("SELECT MAX(run_id) FROM candidate_runs").fetchone()[0] == run_id:
            _candidate_touch_head(conn)
        conn.execute("UPDATE candidate_runs SET parameters = ? WHERE run_id = ?", (encoded, run_id))


def encode_candidate_values(rank: int, values: Mapping[str, Any]) -> tuple[Any, ...]:
    """Encode one immutable ordered SQL tuple, excluding only its new run ID."""
    return encode_candidate_frame(rank, values)[0]


def encode_candidate_frame(rank: int, values: Mapping[str, Any]) -> tuple[tuple[Any, ...], bytes]:
    """Encode and validate the row once, returning its canonical digest frame too."""
    encoded = (
        rank,
        values.get("system_address"),
        values["system_name"],
        values["status"],
        _candidate_real(values.get("score")),
        values.get("controlling_power"),
        values.get("powerplay_state"),
        values.get("pp_observed_at"),
        values.get("best_commodity"),
        values.get("best_sell_price"),
        values.get("best_demand"),
        values.get("best_station"),
        values.get("best_station_pad"),
        values.get("best_price_observed_at"),
        values.get("res_level"),
        values.get("carrier_status"),
        _candidate_real(values.get("distance_ly")),
        _candidate_json(values.get("reasons") or []),
        _candidate_json(values.get("checklist") or []),
        _candidate_json(values.get("evidence") or {}),
    )
    return encoded, encoded_candidate_bytes(encoded)


def _candidate_real(value: Any) -> float | None:
    if value is None:
        return None
    if type(value) not in (int, float):
        raise CandidateWriteError("Invalid candidate real value")
    try:
        result = float(value)
    except (OverflowError, ValueError) as exc:
        raise CandidateWriteError("Invalid candidate real value") from exc
    if not math.isfinite(result):
        raise CandidateWriteError("Candidate real values must be finite")
    return result


def _check_candidate_bindings(values: tuple[Any, ...]) -> None:
    if type(values) is not tuple or len(values) != 20 or type(values[0]) is not int or values[0] < 1:
        raise CandidateWriteError("Invalid encoded candidate row")
    for value in values:
        if value is None or type(value) is str:
            continue
        if type(value) is int and -_CANDIDATE_INTEGER_MAX - 1 <= value <= _CANDIDATE_INTEGER_MAX:
            continue
        if type(value) is float and math.isfinite(value):
            continue
        raise CandidateWriteError("Invalid candidate SQL value")
    for index in (1, 9, 10):
        if values[index] is not None and type(values[index]) is not int:
            raise CandidateWriteError("Candidate integer columns require integers")
    for index in (4, 16):
        if values[index] is not None and type(values[index]) is not float:
            raise CandidateWriteError("Candidate real columns require encoded floats")
    for index in (2, 3, 5, 6, 7, 8, 11, 12, 13, 14, 15):
        if (index in (2, 3) or values[index] is not None) and type(values[index]) is not str:
            raise CandidateWriteError("Candidate text columns require strings")
    for index in (17, 18, 19):
        if type(values[index]) is not str:
            raise CandidateWriteError("Encoded candidate JSON columns require strings")


def encoded_candidate_bytes(values: tuple[Any, ...]) -> bytes:
    """Canonical digest frame for the exact bound SQL values, including rank."""
    return checked_candidate_frame(values)[0]


def checked_candidate_frame(values: tuple[Any, ...]) -> tuple[bytes, dict[str, Any]]:
    """Return the canonical frame and the evidence validated for these exact bindings."""
    _check_candidate_bindings(values)
    for index, expected in ((17, list), (18, list), (19, dict)):
        encoded_wrapper = '{"v":' + values[index] + "}"
        wrapper, canonical_wrapper = _candidate_object_and_json(encoded_wrapper)
        if set(wrapper) != {"v"} or type(wrapper["v"]) is not expected or canonical_wrapper != encoded_wrapper:
            raise CandidateWriteError("Encoded candidate JSON is not canonical")
        if index == 19:
            candidate_projection_version(wrapper["v"])
            receive_alternative_roles(wrapper["v"], expand=False)
    return _candidate_binding_frame(values), wrapper["v"]


def _candidate_binding_frame(values: tuple[Any, ...]) -> bytes:
    encoded = _candidate_json(values).encode("utf-8")
    return len(encoded).to_bytes(8, "big") + encoded


def candidate_payload_hasher():
    return hashlib.sha256(_CANDIDATE_PAYLOAD_DOMAIN)


def insert_encoded_candidate(
    conn: sqlite3.Connection, run_id: int, values: tuple[Any, ...], *, creation: CandidateCreation | None = None
) -> None:
    frame = encoded_candidate_bytes(values)
    with candidate_write_transaction(conn) as scope:
        parameters = _candidate_mutation_allowed(conn, run_id, creation)
        if candidate_projection_version(_candidate_object(values[-1])) != candidate_projection_version(parameters):
            raise CandidateWriteError("Candidate row projection differs from its run")
        if creation is not None and (scope.creation is not creation or creation.run_id != run_id or creation.sealed):
            raise CandidateWriteError("The candidate creation authority does not own this row")
        if creation is not None and (
            values[0] != creation._count + 1
            or creation._count >= creation._expected_count
            or len(frame) - 8 > creation._row_limit
            or creation._bytes + len(frame) > creation._payload_limit
        ):
            raise CandidateWriteError("The candidate row exceeds its captured order or limits")
        if conn.execute("SELECT MAX(run_id) FROM candidate_runs").fetchone()[0] == run_id:
            _candidate_touch_head(conn)
        before = conn.total_changes
        inserted = conn.execute(_CANDIDATE_INSERT_SQL, (run_id, *values))
        if creation is not None:
            if inserted.rowcount != 1 or conn.total_changes - before != 1:
                raise CandidateWriteError("The candidate row was not inserted as received")
            creation._digest.update(frame)
            creation._count += 1
            creation._bytes += len(frame)


def _check_candidate_batch_owner(conn: sqlite3.Connection, run_id: int, creation: CandidateCreation) -> None:
    scope = _candidate_scope(conn)
    if (
        scope is None
        or not conn.in_transaction
        or scope.creation is not creation
        or creation.scope is not scope
        or creation.run_id != run_id
        or creation.pending_parameters is None
        or creation.sealed
    ):
        raise CandidateWriteError("The candidate creation authority cannot receive this batch")


def matches_candidate_frame(frame: bytes, rank: int, hashes: bytes | None) -> bool:
    offset = (rank - 1) * 32
    return hashes is not None and hashlib.sha256(frame).digest() == hashes[offset : offset + 32]


def _candidate_frame_values(frame: bytes, rank: int, hashes: bytes | None) -> tuple[Any, ...]:
    verified = matches_candidate_frame(frame, rank, hashes)
    try:
        values = json.loads(frame[8:])
        if type(values) is not list:
            raise ValueError("The candidate frame does not contain a row")
        row = tuple(values)
        _check_candidate_bindings(row)
        if row[0] != rank or (not verified and _candidate_binding_frame(row) != frame):
            raise ValueError("The bound candidate values differ from their frame")
    except (ValueError, RecursionError, CandidateWriteError) as exc:
        raise CandidateFrameError("The transported candidate row is invalid") from exc
    if hashes is not None and not verified:
        raise CandidateWriteError("The transported candidate differs from its prepared frame")
    return row


def _decode_candidate_batches(batches, run_id, count, size, digest, limits, hashes):
    """Decode exact SQLite bindings. The worker receives no connection or write authority."""
    row_count, row_limit, payload_limit = limits
    for frames in batches:
        if type(frames) is not tuple or count + len(frames) > row_count:
            raise CandidateWriteError("The candidate creation authority cannot receive this batch")
        bound = []
        for frame in frames:
            if type(frame) is not bytes or len(frame) < 8 or len(frame) - 8 > row_limit:
                raise CandidateWriteError("The candidate frame exceeds its row limit")
            size += len(frame)
            if size > payload_limit:
                raise CandidateWriteError("The candidate payload exceeds its captured limit")
            count += 1
            bound.append((run_id, *_candidate_frame_values(frame, count, hashes)))
            digest.update(frame)
        yield bound, size, digest.copy()


def _candidate_write_batches(decoded, *, prefetch: bool):
    """Decode at most one batch ahead and join its worker before closing the iterator."""
    with closing(decoded):
        if not prefetch:
            yield from decoded
            return
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="ranking-frames") as worker:
            pending = worker.submit(next, decoded, None)
            while (batch := pending.result()) is not None:
                pending = worker.submit(next, decoded, None)
                yield batch


def insert_candidate_batches(
    conn: sqlite3.Connection,
    run_id: int,
    batches: Iterable[tuple[bytes, ...]],
    *,
    creation: CandidateCreation,
    frame_hashes: bytes | None = None,
) -> None:
    """Bind native frames and advance their captured digest only after each verified SQL insertion."""
    _check_candidate_batch_owner(conn, run_id, creation)
    if frame_hashes is not None and (
        type(frame_hashes) is not bytes or len(frame_hashes) != 32 * creation._expected_count
    ):
        raise CandidateWriteError("The prepared frame hashes differ from the captured row count")
    limits = creation._expected_count, creation._row_limit, creation._payload_limit
    decoded = _decode_candidate_batches(
        batches, run_id, creation._count, creation._bytes, creation._digest.copy(), limits, frame_hashes
    )
    with closing(_candidate_write_batches(decoded, prefetch=frame_hashes is not None)) as ready:
        for bound, size, digest in ready:
            _check_candidate_batch_owner(conn, run_id, creation)
            if bound and bound[0][1] != creation._count + 1:
                raise CandidateWriteError("The candidate batch no longer follows its preceding rows")
            before = conn.total_changes
            inserted = conn.executemany(_CANDIDATE_INSERT_SQL, bound)
            if inserted.rowcount != len(bound) or conn.total_changes - before != len(bound):
                raise CandidateWriteError("The candidate batch was not inserted as received")
            creation._digest = digest
            creation._count += len(bound)
            creation._bytes = size


def insert_candidate_frames(
    conn: sqlite3.Connection, run_id: int, frames: tuple[bytes, ...], *, creation: CandidateCreation
) -> None:
    """Bind one batch with a full canonical comparison on the calling thread."""
    insert_candidate_batches(conn, run_id, (frames,), creation=creation)


def insert_candidate(conn: sqlite3.Connection, run_id: int, rank: int, values: dict[str, Any]) -> None:
    insert_encoded_candidate(conn, run_id, encode_candidate_values(rank, values))


# --- phase C : relecture des journaux et tables dérivées des essais ---------------------------------


def insert_journal_rows(conn: sqlite3.Connection, file_name: str, rows: Sequence[EventRow]) -> int:
    """Insère des événements retenus sans toucher à l'offset du fichier (relecture) ; renvoie les nouveautés."""
    if not rows:
        return 0
    file_id = ensure_journal_file(conn, file_name)
    ingested_at = now_iso()
    inserted = conn.executemany(
        "INSERT OR IGNORE INTO journal_events (file_id, line_no, byte_offset, timestamp, event, system_address,"
        " star_system, market_id, body_id, payload, ingested_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                file_id,
                row.line_no,
                row.byte_offset,
                row.timestamp,
                row.event,
                row.system_address,
                row.star_system,
                row.market_id,
                row.body_id,
                row.payload,
                ingested_at,
            )
            for row in rows
        ],
    ).rowcount
    _repair_fleet_fields(conn, file_id, rows)
    return inserted


VISIT_COLUMNS: tuple[str, ...] = (
    "visit_id",
    "system_address",
    "star_system",
    "arrived_at",
    "left_at",
    "last_event_at",
    "arrival_event",
    "controlling_power",
    "powerplay_state",
    "cycle_id",
    "honk_at",
    "honk_progress",
    "non_body_count",
    "all_bodies_at",
    "carrier_seen_at",
    "carrier_name",
    "res_classes",
    "res_drops",
    "last_res_drop",
    "res_drop_list",
    "docked",
    "first_event_id",
    "last_event_id",
)
SESSION_COLUMNS: tuple[str, ...] = (
    "session_id",
    "visit_id",
    "system_address",
    "star_system",
    "body_id",
    "body_name",
    "res_class",
    "threat",
    "started_at",
    "ended_at",
    "end_reason",
    "duration_s",
    "tons",
    "refined",
    "prospected",
    "prospect_summary",
    "prospect_event_summary",
    "prospectors",
    "collectors",
    "tons_per_hour",
    "tools",
    "ship",
    "vehicle",
    "collections",
    "rigs",
    "ejected",
    "hold_full_at",
    "first_tonne_at",
    "last_tonne_at",
    "vehicle_launched_at",
)
SALE_COLUMNS: tuple[str, ...] = (
    "sale_id",
    "event_id",
    "session_id",
    "visit_id",
    "sold_at",
    "market_id",
    "station_name",
    "station_type",
    "system_address",
    "star_system",
    "controlling_power",
    "powerplay_state",
    "pp_activity",
    "commodity",
    "tons",
    "sell_price",
    "total_sale",
    "avg_price_paid",
    "mined",
    "from_carrier",
    "quay_tons",
    "backlog_tons",
    "merits",
    "merits_event_id",
    "merits_per_ton",
    "loop_s",
    "merits_per_hour",
    "mined_here",
    "mined_system_address",
    "expected_merits",
    "expected_focused",
    "rule_expects",
    "donation_overlap",
)

GOAL_COLUMNS: tuple[str, ...] = (
    "cgid",
    "title",
    "system_name",
    "market_name",
    "expiry",
    "is_complete",
    "tier_reached",
    "observed_at",
)

HANDIN_COLUMNS: tuple[str, ...] = (
    "handin_id",
    "event_id",
    "visit_id",
    "handed_at",
    "system_address",
    "star_system",
    "controlling_power",
    "powerplay_state",
    "pp_activity",
    "kind",
    "detail",
    "items",
    "credits",
    "merits",
)
BOUNTY_COLUMNS = (
    "bounty_id",
    "event_id",
    "visit_id",
    "killed_at",
    "system_address",
    "star_system",
    "controlling_power",
    "powerplay_state",
    "pp_activity",
    "victim_faction",
    "victim_rank",
    "target",
    "site",
    "amount",
    "merits",
    "merits_event_id",
)
DONATION_COLUMNS: tuple[str, ...] = (
    "donation_id",
    "event_id",
    "visit_id",
    "completed_at",
    "system_address",
    "star_system",
    "controlling_power",
    "powerplay_state",
    "pp_activity",
    "faction",
    "amount",
    "merits",
    "merits_event_id",
)


def _insert_rows(
    conn: sqlite3.Connection, table: str, columns: tuple[str, ...], rows: Sequence[dict[str, Any]]
) -> None:
    if not rows:
        return
    placeholders = ", ".join(":" + column for column in columns)
    conn.executemany(f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders})", rows)


def replace_derived(
    conn: sqlite3.Connection,
    visits: Sequence[dict[str, Any]],
    sessions: Sequence[dict[str, Any]],
    sales: Sequence[dict[str, Any]],
    goals: Sequence[dict[str, Any]] = (),
    donations: Sequence[dict[str, Any]] = (),
    bounties: Sequence[dict[str, Any]] = (),
    handins: Sequence[dict[str, Any]] = (),
) -> None:
    """Remplace intégralement les tables dérivées des essais, dans la transaction de l'appelant."""
    conn.execute("DELETE FROM community_goals")
    conn.execute("DELETE FROM bounties")
    conn.execute("DELETE FROM handins")
    conn.execute("DELETE FROM donations")
    conn.execute("DELETE FROM sales")
    conn.execute("DELETE FROM mining_sessions")
    conn.execute("DELETE FROM system_visits")
    _insert_rows(conn, "system_visits", VISIT_COLUMNS, visits)
    _insert_rows(
        conn,
        "mining_sessions",
        SESSION_COLUMNS,
        [
            dict(
                row,
                prospect_event_summary=row.get("prospect_event_summary"),
                vehicle_launched_at=row.get("vehicle_launched_at"),
            )
            for row in sessions
        ],
    )
    _insert_rows(
        conn, "sales", SALE_COLUMNS, [dict(row, donation_overlap=row.get("donation_overlap")) for row in sales]
    )
    _insert_rows(conn, "community_goals", GOAL_COLUMNS, goals)
    _insert_rows(conn, "donations", DONATION_COLUMNS, donations)
    _insert_rows(conn, "bounties", BOUNTY_COLUMNS, bounties)
    _insert_rows(conn, "handins", HANDIN_COLUMNS, handins)


def handin_details(conn: sqlite3.Connection, kinds: Sequence[str]) -> list[sqlite3.Row]:
    """Chaque action payée de ces genres, la plus récente d'abord : de quoi montrer les observations
    une à une quand elles sont trop peu nombreuses pour une moyenne."""
    places = ", ".join("?" * len(kinds))
    return conn.execute(
        f"SELECT kind, pp_activity, star_system, detail, items, merits, handed_at FROM handins"
        f" WHERE kind IN ({places}) AND merits IS NOT NULL AND merits > 0 ORDER BY handed_at DESC",
        tuple(kinds),
    ).fetchall()


# les affectations Powerplay rangées dans `handins` (`trials.ASSIGNMENT_KIND`) : sans action ni activité, elles
# n'entrent dans aucun rendement ni aucune cadence (D195)
ASSIGNMENT_KIND = "assignment"


def handin_units(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Chaque action rendue, payée ou non, avec son genre, son effet, son système, ses unités et ses mérites : de quoi
    lire un rendement à l'action en moyenne ou, quand un gain isolé l'écrase, en médiane (`score.action_yield`)."""
    return conn.execute(
        "SELECT kind, pp_activity, system_address, items, COALESCE(merits, 0) merits FROM handins WHERE kind != ?",
        (ASSIGNMENT_KIND,),
    ).fetchall()


def handin_times(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Quand chaque action a eu lieu, par genre : de quoi mesurer ta cadence en sessions."""
    return conn.execute(
        "SELECT kind, handed_at, merits FROM handins WHERE kind IS NOT NULL AND kind != ? ORDER BY kind, handed_at",
        (ASSIGNMENT_KIND,),
    ).fetchall()


def power_kills(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Kills payés, primes et meurtres d'agents : `victim_power` dit pour qui volait la victime.

    Deux écritures pour une même activité. Chez toi, l'agent qui déstabilise ton système porte une prime, et le journal
    écrit un `Bounty` dont la `VictimFaction` est sa puissance ; chez l'ennemi, l'abattre est un meurtre
    (`handins` de genre `power_kill`, la puissance visée est celle qui tient le système). `murder` les distingue :
    un meurtre paie le crime en plus du rang. Un `Bounty` de pirate sort aussi : l'appelant garde les puissances."""
    return conn.execute(
        "SELECT b.victim_faction AS victim_power, b.victim_rank, b.pp_activity,"
        " b.system_address, b.star_system, b.amount,"
        " b.merits, b.killed_at, 0 AS murder, f.game_version, b.controlling_power FROM bounties b"
        " LEFT JOIN journal_events j ON j.event_id=b.event_id LEFT JOIN journal_files f ON f.file_id=j.file_id"
        " WHERE b.merits IS NOT NULL AND b.merits > 0"
        " UNION ALL SELECT h.controlling_power, h.detail, h.pp_activity, h.system_address, h.star_system, 0, h.merits,"
        " h.handed_at, 1, f.game_version, h.controlling_power FROM handins h LEFT JOIN"
        " journal_events j ON j.event_id=h.event_id"
        " LEFT JOIN journal_files f ON f.file_id=j.file_id WHERE h.kind = 'power_kill' AND"
        " h.merits IS NOT NULL AND h.merits > 0"
        " ORDER BY killed_at DESC"
    ).fetchall()


def market_sales(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Reventes de marchandises achetées, les plus récentes d'abord : ni minerai ni remise, elles
    portent les activités de marché (forte marge, marchandises rares, inondation), et une revente au marché inondé ses
    mérites attendus (D239)."""
    return conn.execute(
        "SELECT sold_at, commodity, star_system, pp_activity, tons, total_sale, avg_price_paid, merits, expected_merits"
        ", event_id, market_id, system_address, merits_event_id"
        " FROM sales WHERE mined = 0 AND avg_price_paid > 0 AND total_sale > 0 ORDER BY sold_at DESC"
    ).fetchall()


MARKET_SNAPSHOT_BEFORE = (
    "SELECT captured_at FROM market_snapshots WHERE market_id = ? AND captured_at <= ?"
    " ORDER BY captured_at DESC LIMIT 1"
)
MARKET_SNAPSHOT_AFTER = (
    "SELECT captured_at FROM market_snapshots WHERE market_id = ? AND captured_at > ? ORDER BY captured_at ASC LIMIT 1"
)
MARKET_SNAPSHOT_GROUP = (
    "SELECT snapshot_id, market_id, captured_at, sha256, length(payload_zlib) AS compressed_bytes"
    " FROM market_snapshots WHERE market_id = ? AND captured_at = ? ORDER BY snapshot_id LIMIT 5"
)


class MarketSnapshotSource:
    """Indexed metadata neighbours and incremental read-only payload access.

    There are at most four SELECTs per anchor. A fifth group row is a sentinel,
    not permission to choose four arbitrary captures from an ambiguous instant.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def neighbors(self, market_id: int, sold_at: str):
        from emerit.market_facts import SnapshotReference

        # The capture owner stores canonical seconds; full payload instants are
        # checked by the reader before the metadata relation becomes evidence.
        anchor = iso_utc(parse_timestamp(sold_at))
        dates = [
            self.conn.execute(sql, (market_id, anchor)).fetchone()
            for sql in (MARKET_SNAPSHOT_BEFORE, MARKET_SNAPSHOT_AFTER)
        ]
        return tuple(
            tuple(
                SnapshotReference(int(row[0]), int(row[1]), str(row[2]), str(row[3]), int(row[4]))
                for row in self.conn.execute(MARKET_SNAPSHOT_GROUP, (market_id, date[0])).fetchall()
            )
            if date is not None
            else ()
            for date in dates
        )

    def open_payload(self, snapshot_id: int):
        try:
            return _ReadonlyMarketPayload(
                self.conn.blobopen("market_snapshots", "payload_zlib", snapshot_id, readonly=True)
            )
        except sqlite3.Error as exc:
            raise ValueError("snapshot payload unavailable") from exc


class _ReadonlyMarketPayload:
    """Keep all SQLite BLOB failures behind the reader's uncertainty boundary."""

    def __init__(self, blob: sqlite3.Blob) -> None:
        self.blob = blob

    def __enter__(self):
        return self

    def __exit__(self, *_):
        try:
            self.blob.close()
        except sqlite3.Error as exc:
            raise ValueError("snapshot payload close failed") from exc

    def __len__(self) -> int:
        try:
            return len(self.blob)
        except sqlite3.Error as exc:
            raise ValueError("snapshot payload length unavailable") from exc

    def read(self, length: int) -> bytes:
        try:
            return self.blob.read(length)
        except sqlite3.Error as exc:
            raise ValueError("snapshot payload read failed") from exc


def power_deliveries(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Livraisons de marchandises Powerplay payées, une à une, les plus anciennes d'abord : la valeur d'une unité se
    lit livraison par livraison, pour écarter celle qui porte une prime d'assignation tombée au même instant ; l'état
    Powerplay du système à la livraison dit les pénalités qui y pesaient."""
    return conn.execute(
        "SELECT system_address, star_system, pp_activity, powerplay_state, items, merits, handed_at FROM handins"
        " WHERE kind = 'power_delivery' AND merits > 0 AND items > 0 AND system_address IS NOT NULL"
        " ORDER BY handed_at"
    ).fetchall()


def flood_sales(conn: sqlite3.Connection, ceiling: int) -> list[sqlite3.Row]:
    """Reventes payées d'une marchandise achetée, à `ceiling` crédits la tonne au plus (« Inonder le marché »),
    jamais à un porte-vaisseaux."""
    return conn.execute(
        "SELECT system_address, star_system, pp_activity, powerplay_state, controlling_power, commodity, tons,"
        " total_sale, merits, sold_at FROM sales"
        " WHERE mined = 0 AND avg_price_paid > 0 AND merits > 0 AND tons > 0 AND total_sale > 0"
        " AND total_sale <= tons * ? AND system_address IS NOT NULL"
        " AND (station_type IS NULL OR station_type != 'FleetCarrier') ORDER BY sold_at",
        (int(ceiling),),
    ).fetchall()


LOOP_EVENTS = (
    "LoadGame",
    "Loadout",
    "Shutdown",
    "Died",
    "Location",
    "FSDJump",
    "Docked",
    "Powerplay",
    "PowerplayRank",
    "PowerplayCollect",
    "PowerplayDeliver",
    "MarketBuy",
    "MarketSell",
)


def loop_events(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Ce qui décrit une boucle de puissance, dans l'ordre du temps : amarrages, sauts, rang, collectes, livraisons,
    achats et reventes (l'index `event, timestamp` sert la sélection). Les champs utiles sont lus par SQLite : un
    journal d'explorateur compte des dizaines de milliers de sauts, qu'il ne faut pas décoder un à un en Python."""
    places = ", ".join("?" for _ in LOOP_EVENTS)
    rows = conn.execute(
        "SELECT event, timestamp, system_address, star_system,"
        " CASE WHEN event='PowerplayDeliver' THEN json_extract(payload,'$.Type') END AS delivered,"
        " json_extract(payload, '$.SystemAddress') AS address, json_extract(payload, '$.StarSystem') AS name,"
        " json_extract(payload, '$.Count') AS count, json_extract(payload, '$.Rank') AS rank,"
        " json_extract(payload, '$.JumpDist') AS jump_dist, json_extract(payload, '$.TotalSale') AS total_sale,"
        " json_extract(payload, '$.AvgPricePaid') AS avg_paid, json_extract(payload, '$.Ship') AS ship,"
        " json_extract(payload, '$.Ship_Localised') AS ship_name"
        f" FROM journal_events WHERE event IN ({places})"
        " AND (event != 'Location' OR json_extract(payload, '$.Docked') = 1) ORDER BY timestamp, event_id",
        LOOP_EVENTS,
    )
    return [
        row for row in rows if row["event"] != "PowerplayDeliver" or not power_goods.delivery_symbol(row["delivered"])
    ]


# Ce qui décrit une boucle de minage (2 octobre 2026) : chargements et arrêts du jeu, sauts, supercroisière, amarrages,
# marchés consultés, ventes, drones achetés, revendus, synthétisés, lancés et largués, soute relevée par le jeu
MINING_LOOP_EVENTS = (
    "GameModeChange",
    "ShipyardSwap",
    "ShipyardNew",
    "ClearSavedGame",
    "NewCommander",
    "LoadGame",
    "Loadout",
    "Shutdown",
    "Died",
    "Location",
    "FSDJump",
    "CarrierJump",
    "SupercruiseEntry",
    "SupercruiseExit",
    "Docked",
    "Undocked",
    "Market",
    "MarketSell",
    "BuyDrones",
    "SellDrones",
    "Synthesis",
    "LaunchDrone",
    "EjectCargo",
    "CargoTransfer",
    "Cargo",
    "Disembark",
    "Embark",
)


def mining_loop_events(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Les événements d'une boucle de minage, dans l'ordre des journaux, champs utiles lus par SQLite : le nombre de
    drones de la soute (`Cargo` avec inventaire), les services d'une station (réarmement), le type d'un drone lancé ou
    d'une cargaison larguée, la recette d'une synthèse, le corps d'une sortie de supercroisière."""
    places = ", ".join("?" for _ in MINING_LOOP_EVENTS)
    return conn.execute(
        "SELECT event_id, file_id, commander_scope, event, timestamp, system_address, star_system, market_id,"
        " CASE WHEN event = 'GameModeChange' THEN json_extract(payload, '$.GameMode') END AS game_mode,"
        " json_extract(payload, '$.Type') AS type, json_extract(payload, '$.Count') AS count,"
        " json_extract(payload, '$.Name') AS name, json_extract(payload, '$.BodyType') AS body_type,"
        " json_extract(payload, '$.Body') AS body, json_extract(payload, '$.StationName') AS station_name,"
        " json_extract(payload, '$.Docked') AS docked, json_extract(payload, '$.Vessel') AS vessel,"
        " json_extract(payload, '$.CargoCapacity') AS capacity, json_extract(payload, '$.Ship') AS ship,"
        " json_extract(payload, '$.ShipID') AS ship_id, json_extract(payload, '$.OnStation') AS on_station,"
        " CASE WHEN event = 'Docked' THEN json_extract(payload, '$.StationServices') END AS services,"
        " CASE WHEN event = 'Cargo' THEN json_type(payload, '$.Inventory') END AS inventory,"
        " CASE WHEN event='Cargo' AND json_type(payload,'$.Count')='integer' AND json_extract(payload,'$.Count')=0"
        " AND (json_type(payload,'$.Inventory') IS NULL OR (json_type(payload,'$.Inventory')='array'"
        " AND json_array_length(payload,'$.Inventory')=0)) THEN 1 ELSE 0 END AS empty_ship_hold,"
        " CASE WHEN event = 'Cargo' AND json_type(payload, '$.Inventory') = 'array' THEN"
        " (SELECT SUM(json_extract(item.value, '$.Count')) FROM json_each(payload, '$.Inventory') AS item"
        " WHERE lower(json_extract(item.value, '$.Name')) = 'drones') END AS hold_drones,"
        " CASE WHEN event = 'CargoTransfer' THEN (SELECT SUM(CASE json_extract(t.value, '$.Direction')"
        " WHEN 'toship' THEN json_extract(t.value, '$.Count') ELSE -json_extract(t.value, '$.Count') END)"
        " FROM json_each(payload, '$.Transfers') AS t WHERE lower(json_extract(t.value, '$.Type')) = 'drones')"
        " END AS drones_moved"
        f" FROM journal_events WHERE event IN ({places})"
        " AND (event != 'Cargo' OR COALESCE(json_extract(payload, '$.Vessel'), 'Ship') = 'Ship')"
        " ORDER BY timestamp, file_id, line_no",
        MINING_LOOP_EVENTS,
    ).fetchall()


def mining_session_timings(
    conn: sqlite3.Connection, clause: str, params: Sequence[Any], *, ring_signals: bool = False
) -> sqlite3.Cursor:
    """Read mining measurements and native launch evidence, including from a read-only pre-59 database."""
    columns = (
        "s.session_id, s.tons, s.duration_s, s.ship, s.tools, s.refined, s.system_address, s.body_name, s.started_at,"
        " s.ended_at, s.end_reason, s.vehicle, s.rigs, s.first_tonne_at, s.last_tonne_at"
    )
    admitted, owners = ground_evidence_filter(conn, sessions=True)
    source = f" FROM (SELECT * FROM mining_sessions WHERE vehicle IS NULL OR ({admitted})) s"
    params = (*owners, *params)
    if ring_signals:
        columns += ", r.signals"
        source += " LEFT JOIN ring_signals r ON r.system_address=s.system_address AND r.body_name=s.body_name"
    # A migrated database can still hold the preceding derivation until the journal replay commits.
    launch = (
        "CASE WHEN s.vehicle IS NULL OR s.vehicle_launched_at IS NOT NULL THEN s.vehicle_launched_at"
        " WHEN (SELECT CAST(substr(value, 1, instr(value, '|') - 1) AS INTEGER) FROM meta"
        " WHERE key='trials_state') BETWEEN 1 AND 39 THEN s.started_at END AS vehicle_launched_at"
    )
    try:
        return conn.execute(f"SELECT {columns}, {launch}{source}{clause}", params)
    except sqlite3.OperationalError as exc:
        if str(exc) != "no such column: s.vehicle_launched_at":
            raise
    # In schema 58 only a native LaunchSRV could open a vehicle mining session.
    prior_launch = "CASE WHEN s.vehicle IS NOT NULL THEN s.started_at END AS vehicle_launched_at"
    return conn.execute(f"SELECT {columns}, {prior_launch}{source}{clause}", params)


def mining_loop_sessions(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Toutes tes sessions de minage, les plus anciennes d'abord : de quoi grouper les boucles."""
    return conn.execute(
        "SELECT session_id, system_address, star_system, body_name, res_class, started_at, ended_at, end_reason,"
        " duration_s, tons, refined, prospected, prospectors, collectors, ship, tools, vehicle, ejected, hold_full_at"
        " FROM mining_sessions"
        " ORDER BY started_at, session_id"
    ).fetchall()


def mined_sales(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Tes ventes de minerai raffiné, les plus anciennes d'abord, avec la faction qui tient le système de la vente
    (l'avantage d'escadron de faction s'y juge)."""
    return conn.execute(
        "SELECT s.sale_id, s.sold_at, s.session_id, s.market_id, s.station_name, s.system_address, s.star_system,"
        " s.pp_activity, s.commodity, s.tons, s.sell_price, s.merits, s.mined_system_address,"
        " y.controlling_faction FROM sales s LEFT JOIN systems y ON y.system_address = s.system_address"
        " WHERE s.mined = 1 ORDER BY s.sold_at, s.sale_id"
    ).fetchall()


def market_price_between(
    conn: sqlite3.Connection, market_id: int, commodity: str, since: str, until: str
) -> int | None:
    """Le prix (cr/t) auquel ce marché achetait `commodity` entre `since` et `until` : l'ordre relevé le plus récent
    avant `until` et encore confirmé après `since` ; None sans relevé. De quoi dire, après une boucle de minage, si la
    station principale aurait payé autant ce qu'une autre escale a vendu (`mining_loops`)."""
    row = conn.execute(
        "SELECT sell_price FROM market_observations INDEXED BY ix_market_observations_latest"
        " WHERE market_id = ? AND commodity = ? AND observed_at <= ? AND last_confirmed_at >= ? AND sell_price > 0"
        " ORDER BY observed_at DESC, obs_id DESC LIMIT 1",
        (market_id, commodity, until, since),
    ).fetchone()
    return int(row[0]) if row is not None else None


def paid_handins(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Remises payées en mérites : de quoi mesurer ce que vaut une donnée, système par système."""
    return conn.execute(
        "SELECT system_address, star_system, pp_activity, kind, detail, items, credits, merits, handed_at"
        " FROM handins WHERE merits IS NOT NULL AND merits > 0 AND kind != ?"
        " AND system_address IS NOT NULL ORDER BY handed_at",
        (ASSIGNMENT_KIND,),
    ).fetchall()


def paid_bounties(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Primes payées en mérites, les plus anciennes d'abord : de quoi mesurer ton taux par système."""
    return conn.execute(
        "SELECT system_address, star_system, controlling_power, powerplay_state, pp_activity,"
        " site, amount, merits, killed_at, victim_faction FROM bounties"
        " WHERE merits IS NOT NULL AND merits > 0 AND amount > 0 AND system_address IS NOT NULL"
        " ORDER BY killed_at"
    ).fetchall()


def bounty_kills(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Tous les kills primés, payés ou non : leur cadence donne ton débit de crédits par heure."""
    return conn.execute(
        "SELECT event_id, system_address, star_system, site, amount, killed_at FROM bounties ORDER BY killed_at"
    ).fetchall()


def beacon_hunt_events(conn: sqlite3.Connection) -> sqlite3.Cursor:
    """Read only movement boundaries and bounty IDs in files with a compromised-beacon hunt."""
    return conn.execute(
        "SELECT e.file_id, e.line_no, e.timestamp, e.event, e.event_id"
        " FROM (SELECT DISTINCT j.file_id FROM bounties b JOIN journal_events j ON j.event_id=b.event_id"
        " WHERE b.site='compromised_nav_beacon' AND b.amount>0) files"
        " CROSS JOIN journal_events e ON e.file_id=files.file_id"
        " WHERE e.event IN ('SupercruiseDestinationDrop','SupercruiseEntry','Bounty','Docked','Location',"
        " 'FSDJump','CarrierJump','LoadGame','GameModeChange','Died','Shutdown')"
        " ORDER BY e.file_id, e.line_no"
    )


def paid_donations(conn: sqlite3.Connection, activity: str | None = "undermining") -> list[sqlite3.Row]:
    """Dons de crédits payés en mérites, pour cette activité Powerplay, les plus anciens d'abord."""
    condition = " AND pp_activity = ?" if activity is not None else ""
    return conn.execute(
        "SELECT d.system_address, d.star_system, d.amount, d.merits, d.completed_at, d.powerplay_state,"
        " d.controlling_power, d.pp_activity, j.event_id AS reward_id,"
        " j.timestamp AS reward_at, j.payload AS reward_payload FROM donations AS d"
        " LEFT JOIN journal_events AS j ON j.event_id = d.merits_event_id AND j.event = 'PowerplayMerits'"
        " WHERE d.merits > 0 AND d.amount > 0 AND d.system_address IS NOT NULL"
        + condition
        + " ORDER BY d.completed_at",
        (activity,) if activity is not None else (),
    ).fetchall()


# --- phase D : tâches de l'application, dernière table de candidats -------------------------------------


def record_job_run(
    conn: sqlite3.Connection,
    job: str,
    trigger: str,
    started_at: str,
    finished_at: str,
    status: str,
    summary: str | None,
) -> None:
    conn.execute(
        "INSERT INTO job_runs (job, trigger, started_at, finished_at, status, summary) VALUES (?, ?, ?, ?, ?, ?)",
        (job, trigger, started_at, finished_at, status, summary),
    )


# These jobs shared a CLI timestamp before their application outcomes were restored.
COMMUNITY_COLLECTIONS = ("markets", "sites", "enrich", "history", "powerplay")
POWERPLAY_GENERAL_META_KEY = "job:powerplay:general_finished_at"
POWERPLAY_GENERAL_STATUS_META_KEY = "job:powerplay:general_status"
POWERPLAY_GENERAL_OK_META_KEY = "job:powerplay:general_ok_at"
_POWERPLAY_LAST_OK_KEY = "job:powerplay:last_ok_at"
_POWERPLAY_LAST_ERROR_KEY = "job:powerplay:last_error_at"


@dataclass(frozen=True)
class CollectionResult:
    finished: datetime | None
    status: str | None
    succeeded: datetime | None


def collection_result(conn: sqlite3.Connection, name: str) -> CollectionResult:
    """Read completed attempts and the CLI marker from one SQLite snapshot.

    Older candidates --enrich builds dated a CLI pass even on failure. Only
    the application's explicit outcome proves that such a pass succeeded.
    """
    if name not in COMMUNITY_COLLECTIONS:
        raise ValueError("Unsupported community collection")
    finished = succeeded = status = legacy = None
    latest_id = -1
    failed = set()
    sql = (
        "SELECT 0, 'legacy', value FROM meta WHERE key=? UNION ALL"
        " SELECT run_id,status,finished_at FROM job_runs WHERE job=? AND status IN ('ok','erreur')"
    )
    params = (f"job:{name}:finished_at", name)
    if name == "powerplay":
        # Local seed installation preserves the two dates even when job history is unavailable.
        sql += (
            " UNION ALL SELECT -1, 'ok', value FROM meta WHERE key=?"
            " UNION ALL SELECT 0, 'erreur', value FROM meta WHERE key=?"
        )
        params += (_POWERPLAY_LAST_OK_KEY, _POWERPLAY_LAST_ERROR_KEY)
    for run_id, outcome, value in conn.execute(sql, params):
        try:
            moment = parse_timestamp(value)
        except (ValueError, TypeError, AttributeError, OverflowError):
            continue
        if outcome == "legacy":
            legacy = moment
            continue
        if name == "powerplay" and outcome == "erreur":
            failed.add(moment)
        if outcome == "ok" and (succeeded is None or moment > succeeded):
            succeeded = moment
        if finished is None or (moment, run_id) > (finished, latest_id):
            finished, latest_id, status = moment, run_id, outcome
    if legacy is not None:
        # Old Powerplay windows dated failures too; old Powerplay commands only dated successes.
        known_success = name != "enrich" and legacy not in failed
        if known_success and (succeeded is None or legacy > succeeded):
            succeeded = legacy
        if finished is None or legacy > finished:
            finished, status = legacy, "ok" if known_success else None
    return CollectionResult(finished, status, succeeded)


def powerplay_site_rows(conn: sqlite3.Connection, address: int | None = None) -> list[sqlite3.Row]:
    """Find systems nominated by a resource extraction site, or recheck one nomination."""
    within = " AND system_address=?" if address is not None else ""
    return conn.execute(
        "SELECT s.system_address, s.pp_observed_at FROM systems s WHERE s.system_address IN ("
        f"SELECT system_address FROM signal_sightings WHERE signal_class LIKE 'res%'{within} UNION ALL "
        f"SELECT system_address FROM site_catalog WHERE system_address IS NOT NULL{within})"
        " ORDER BY s.pp_observed_at IS NOT NULL, s.pp_observed_at",
        (address, address) if address is not None else (),
    ).fetchall()


def preserve_general_powerplay_time(conn: sqlite3.Connection) -> None:
    """Protect the general sweep's deadline before an active lookup advances its shared floor."""
    conn.execute(
        "INSERT OR IGNORE INTO meta(key, value) VALUES (?, COALESCE((SELECT value FROM meta WHERE key=?), ''))",
        (POWERPLAY_GENERAL_META_KEY, "job:powerplay:finished_at"),
    )


def record_general_powerplay_check(conn: sqlite3.Connection, finished: str, status: str) -> None:
    set_meta(conn, POWERPLAY_GENERAL_META_KEY, finished)
    set_meta(conn, POWERPLAY_GENERAL_STATUS_META_KEY, status)
    if status == "ok":
        set_meta(conn, POWERPLAY_GENERAL_OK_META_KEY, finished)


def finish_collection(conn, name, trigger, started, finished, status, summary, *, general_powerplay=False):
    """Write the attempt and its matching deadlines inside the caller's transaction."""
    if name == "powerplay":
        if status == "ok":
            set_meta(conn, _POWERPLAY_LAST_OK_KEY, finished)
        else:
            if (previous := collection_result(conn, name).succeeded) is not None:
                set_meta(conn, _POWERPLAY_LAST_OK_KEY, previous.isoformat())
            set_meta(conn, _POWERPLAY_LAST_ERROR_KEY, finished)
        if general_powerplay:
            record_general_powerplay_check(conn, finished, status)
        else:
            preserve_general_powerplay_time(conn)
    record_job_run(conn, name, trigger, started, finished, status, summary)
    if status == "ok" or name in ("enrich", "powerplay"):
        record_job_finish(conn, name, finished)


def recent_job_runs(conn: sqlite3.Connection, limit: int = 20) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM job_runs ORDER BY run_id DESC LIMIT ?", (limit,)).fetchall()


def latest_candidate_run(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM candidate_runs ORDER BY run_id DESC LIMIT 1").fetchone()


def latest_candidates(conn: sqlite3.Connection, run_id: int) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM candidates WHERE run_id = ? ORDER BY rank", (run_id,)).fetchall()


def prune_candidate_runs(conn: sqlite3.Connection, keep: int) -> int:
    """Supprime les exécutions de candidats au-delà des `keep` plus récentes ; renvoie le nombre supprimé."""
    with candidate_write_transaction(conn) as scope:
        if scope.creation is not None and not scope.creation.sealed:
            raise CandidateWriteError("Retention cannot run during native candidate creation")
        if type(keep) is not int or keep < 0:
            raise CandidateWriteError("Invalid candidate retention count")
        rows = conn.execute(
            "SELECT run_id FROM candidate_runs ORDER BY run_id DESC LIMIT -1 OFFSET ?", (keep,)
        ).fetchall()
        ids = [int(r[0]) for r in rows]
        head = conn.execute("SELECT MAX(run_id) FROM candidate_runs").fetchone()[0]
        if head in ids:
            if scope.creation is not None:
                raise CandidateWriteError("Retention cannot remove the new native candidate head")
            _candidate_touch_head(conn)
        for run_id in ids:
            before = conn.total_changes
            removed = conn.execute("DELETE FROM candidates WHERE run_id = ?", (run_id,)).rowcount
            runs = conn.execute("DELETE FROM candidate_runs WHERE run_id = ?", (run_id,)).rowcount
            if scope.creation is not None and (runs != 1 or conn.total_changes - before != removed + 1):
                raise CandidateWriteError("Retention changed rows outside the old candidate run")
        return len(ids)


# --- phase E : corps planétaires ------------------------------------------------------------------------------


def upsert_body(
    conn: sqlite3.Connection,
    system_address: int,
    star_system: str | None,
    body_id: int,
    body_name: str | None,
    planet_class: str | None,
    body_class: str | None,
    landable: bool | None,
    distance_ls: float | None,
    gravity: float | None,
    observed_at: str,
    source: str,
    volcanism: tuple[str, str | None, str | None] | None = None,
    dated: bool = True,
) -> None:
    """Corps planétaire vu par un scan (journal) ou une fiche Spansh ; les valeurs connues ne sont jamais effacées."""
    conn.execute(
        "INSERT INTO bodies (system_address, body_id, star_system, body_name, planet_class, body_class, landable,"
        " distance_ls, gravity, mining_locations, observed_at, source, body_description_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)"
        " ON CONFLICT(system_address, body_id) DO UPDATE SET"
        " star_system = COALESCE(excluded.star_system, bodies.star_system),"
        " body_name = COALESCE(excluded.body_name, bodies.body_name),"
        " planet_class = COALESCE(excluded.planet_class, bodies.planet_class),"
        " body_class = COALESCE(excluded.body_class, bodies.body_class),"
        " landable = COALESCE(excluded.landable, bodies.landable),"
        " distance_ls = COALESCE(excluded.distance_ls, bodies.distance_ls),"
        " gravity = COALESCE(excluded.gravity, bodies.gravity),"
        " observed_at = MAX(bodies.observed_at, excluded.observed_at),"
        " source = excluded.source, body_description_at = excluded.body_description_at"
        " WHERE bodies.body_description_at IS NULL OR excluded.body_description_at > bodies.body_description_at"
        " OR (excluded.body_description_at = bodies.body_description_at AND excluded.source='journal')",
        (
            system_address,
            body_id,
            star_system,
            body_name,
            planet_class,
            body_class,
            None if landable is None else int(landable),
            distance_ls,
            gravity,
            observed_at,
            source,
            observed_at if dated else None,
        ),
    )

    if volcanism is not None:
        kind, intensity, at = volcanism
        # A signal, an incomplete scan or a download date cannot refresh the geological observation.
        conn.execute(
            "INSERT INTO body_volcanism(system_address,body_id,kind,intensity,observed_at,source)"
            " VALUES (?,?,?,?,?,?) ON CONFLICT(system_address,body_id) DO UPDATE SET"
            " kind=excluded.kind, intensity=excluded.intensity, observed_at=excluded.observed_at,"
            " source=excluded.source"
            " WHERE excluded.observed_at IS NOT NULL AND (body_volcanism.observed_at IS NULL"
            " OR excluded.observed_at > body_volcanism.observed_at"
            " OR (excluded.observed_at = body_volcanism.observed_at AND excluded.source='journal'"
            " AND body_volcanism.source!='journal'))",
            (system_address, body_id, kind, intensity, at, source),
        )


def upsert_body_mining_locations(
    conn: sqlite3.Connection,
    system_address: int,
    star_system: str | None,
    body_id: int,
    body_name: str | None,
    count: int,
    observed_at: str,
    source: str,
    dated: bool = True,
) -> None:
    """Nombre d'emplacements d'extraction planétaire d'un corps (signaux FSS ou cartographie DSS)."""
    conn.execute(
        "INSERT INTO bodies (system_address, body_id, star_system, body_name, mining_locations, observed_at, source,"
        " mining_locations_at, mining_locations_source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(system_address, body_id) DO UPDATE SET"
        " star_system = COALESCE(excluded.star_system, bodies.star_system),"
        " body_name = COALESCE(excluded.body_name, bodies.body_name),"
        " mining_locations = excluded.mining_locations,"
        " mining_locations_at = excluded.mining_locations_at,"
        " mining_locations_source = excluded.mining_locations_source,"
        " observed_at = MAX(bodies.observed_at, excluded.observed_at)"
        " WHERE bodies.mining_locations IS NULL OR (excluded.mining_locations_at IS NOT NULL AND"
        " (bodies.mining_locations_at IS NULL OR excluded.mining_locations_at > bodies.mining_locations_at"
        " OR (excluded.mining_locations_at = bodies.mining_locations_at AND excluded.mining_locations_source='journal'"
        " AND bodies.mining_locations_source!='journal')))",
        (
            system_address,
            body_id,
            star_system,
            body_name,
            count,
            observed_at,
            source,
            observed_at if dated else None,
            source,
        ),
    )


# --- emplacements d'extraction au sol (D215) ------------------------------------------------------------------------


def insert_ground_sample(
    conn: sqlite3.Connection,
    at: str,
    reason: str,
    system_address: int | None,
    body_name: str,
    latitude: float,
    longitude: float,
    altitude: float | None,
    heading: float | None,
    radius: float | None,
    vehicle: str | None,
    commodity: str | None,
    tonnes: int = 0,
    sortie_interval: tuple[str, ...] | None = None,
) -> None:
    """Une position notée sur un corps : la première tonne d'une récolte (« harvest »), un « Noter ici » (« note »).
    Une seconde fois au même instant et pour la même raison : ignorée (une relecture du journal)."""
    _insert_ground_reading(
        conn,
        "ground_samples",
        "at,reason,system_address,body_name,latitude,longitude,altitude,heading,radius,vehicle,commodity,tonnes",
        (
            at,
            reason,
            system_address,
            body_name,
            latitude,
            longitude,
            altitude,
            heading,
            radius,
            vehicle,
            commodity,
            int(tonnes),
        ),
        sortie_interval,
    )


def _insert_ground_reading(
    conn: sqlite3.Connection, table: str, columns: str, values: tuple[Any, ...], interval: tuple[str, ...] | None
) -> None:
    if interval is not None:
        columns += ",sortie_interval"
        values += (json.dumps(interval),)
    placeholders = ",".join("?" for _ in values)
    conn.execute(f"INSERT OR IGNORE INTO {table} ({columns}) VALUES ({placeholders})", values)


def ground_evidence_filter(conn: sqlite3.Connection, *, sessions: bool) -> tuple[str, tuple[Any, ...]]:
    """SQL shared by the survey, destination discovery and the bounded mineral search.

    A name alone is useful until contradicted by a known body ID. Derived sessions have no
    commander column. Check the owners of the native tonnes in their time window, not the
    current owner of the file or the last event of the visit (which may be the next login).
    Conflicting owners in the same second cannot establish a personal measurement.
    """
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version < 50 or (not sessions and version < 82):
        return "1", ()
    table = "mining_sessions" if sessions else "ground_samples"
    # If two identifiers share a name before the first scan, keep the raw
    # observations separate. A catalogue match can resolve the ambiguity later.
    same_kind = (
        "other.vehicle IS NOT NULL AND other.tons>0"
        if sessions
        else "other.reason='harvest' AND other.commander_scope IS ground_samples.commander_scope"
    )
    # Only the endpoints of the indexed range are needed to detect conflicting IDs.
    # A pair of lookups avoids re-reading every sample for every other sample.
    limits = f"""FROM {table} other WHERE other.system_address={table}.system_address
        AND other.body_name={table}.body_name COLLATE NOCASE
        AND other.body_id IS NOT NULL AND {same_kind}"""
    same_body = f"""((SELECT min(other.body_id) {limits}) IS (SELECT max(other.body_id) {limits}))"""
    body = f"""(
        NOT EXISTS (
            SELECT 1 FROM bodies b WHERE b.system_address={table}.system_address
            AND {table}.body_id IS NOT NULL AND b.body_name IS NOT NULL AND b.body_name!=''
            AND ((b.body_name={table}.body_name COLLATE NOCASE AND b.body_id!={table}.body_id)
              OR (b.body_id={table}.body_id AND b.body_name!={table}.body_name COLLATE NOCASE))
        )
        AND (EXISTS (
            SELECT 1 FROM bodies b WHERE b.system_address={table}.system_address
            AND b.body_id={table}.body_id AND b.body_name={table}.body_name COLLATE NOCASE
        ) OR {same_body})
    )"""
    owner = active_journal_scope(conn)
    if not sessions:
        return f"{body} AND (commander_scope IS NULL OR commander_scope=?)", (owner or "",)
    # Native timestamps may have fractions. Prefix bounds keep the event/time index usable.
    # An explicit body in a refinement can contradict the session's inherited
    # location even when one side has no identifier. Keep the unassigned totals.
    launch = "vehicle_launched_at" if version >= 59 else "started_at"
    owned = f"""COALESCE((
        SELECT min(e.commander_scope IS ? AND
            (e.body_id IS NULL OR mining_sessions.body_id IS NULL OR e.body_id=mining_sessions.body_id)
            AND (e.body_id IS NULL OR mining_sessions.body_id IS NOT NULL OR NOT EXISTS (
                SELECT 1 FROM bodies b WHERE b.system_address=e.system_address AND b.body_name!=''
                AND ((b.body_name=mining_sessions.body_name COLLATE NOCASE AND b.body_id!=e.body_id)
                  OR (b.body_id=e.body_id AND b.body_name!=mining_sessions.body_name COLLATE NOCASE))
            ))
            AND CASE WHEN json_valid(e.payload) THEN
                (json_extract(e.payload,'$.Body') IS NULL OR
                 json_extract(e.payload,'$.Body') IS mining_sessions.body_name COLLATE NOCASE)
            AND (json_extract(e.payload,'$.BodyName') IS NULL OR
                 json_extract(e.payload,'$.BodyName') IS mining_sessions.body_name COLLATE NOCASE)
            ELSE 0 END
        ) AND count(DISTINCT e.body_id)<=1
        FROM (
            SELECT commander_scope,body_id,payload,system_address FROM journal_events INDEXED BY ix_journal_events_event
             WHERE event='MiningRefined' AND system_address=mining_sessions.system_address
             AND timestamp>=substr(mining_sessions.first_tonne_at,1,19)
             AND timestamp<substr(mining_sessions.last_tonne_at,1,19)||'~'
            UNION ALL
            SELECT commander_scope,body_id,payload,system_address FROM journal_events INDEXED BY ix_journal_events_event
             WHERE event='LaunchSRV' AND system_address=mining_sessions.system_address
             AND timestamp=mining_sessions.{launch}
        ) e
    ), ? IS NULL)"""
    return f"{body} AND {owned}", (owner, owner)


def ground_samples(
    conn: sqlite3.Connection, system_address: int, body_name: str | None = None, *, all_scopes: bool = False
) -> list[sqlite3.Row]:
    """Read legacy positions and the current commander's harvests. Letter allocation spans the whole archive."""
    query = "SELECT * FROM ground_samples WHERE system_address = ?"
    args: tuple[Any, ...] = (system_address,)
    if body_name is not None:
        query += " AND body_name = ?"
        args += (body_name,)
    # Old snapshots still have a unique (at, reason) key.
    scoped = conn.execute("PRAGMA user_version").fetchone()[0] >= 82
    order = "at,ordinal" if scoped else "at"
    if not all_scopes and scoped:
        admitted, parameters = ground_evidence_filter(conn, sessions=False)
        query += f" AND {admitted}"
        args += parameters
    return conn.execute(f"{query} ORDER BY {order}", args).fetchall()


def ground_spots(conn: sqlite3.Connection, system_address: int, body_name: str | None = None) -> list[sqlite3.Row]:
    """Les emplacements notés d'un système (d'un corps), numérotés d'abord, dans l'ordre des numéros."""
    query = "SELECT * FROM ground_spots WHERE system_address = ?"
    args: tuple[Any, ...] = (system_address,)
    if body_name is not None:
        query += " AND body_name = ?"
        args = (system_address, body_name)
    return conn.execute(query + " ORDER BY body_name, number IS NULL, number, id", args).fetchall()


def save_ground_spot(
    conn: sqlite3.Connection,
    spot_id: int | None,
    system_address: int,
    body_name: str,
    number: int | None,
    latitude: float | None,
    longitude: float | None,
    deposits: str,
    state: str | None,
    note: str | None,
    now: str,
    source: str = "manual",
) -> int:
    """Enregistre un emplacement (nouveau si `spot_id` est None) ; renvoie son identifiant. Un numéro déjà pris sur ce
    corps par un autre emplacement est refusé (contrainte d'unicité : `sqlite3.IntegrityError`)."""
    if spot_id is None:
        cursor = conn.execute(
            "INSERT INTO ground_spots (system_address, body_name, number, latitude, longitude, deposits, state, note,"
            " created_at, updated_at, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (system_address, body_name, number, latitude, longitude, deposits, state, note, now, now, source),
        )
        return int(cursor.lastrowid or 0)
    conn.execute(
        "UPDATE ground_spots SET number = ?, latitude = ?, longitude = ?, deposits = ?, state = ?, note = ?,"
        " updated_at = ? WHERE id = ?",
        (number, latitude, longitude, deposits, state, note, now, spot_id),
    )
    return int(spot_id)


def delete_ground_spot(conn: sqlite3.Connection, spot_id: int) -> None:
    """Retire un emplacement ; ses gisements notés restent, rattachés de nouveau par leur position (D229). Une sortie
    numérotée garde son identifiant : l'emplacement retiré ne revient pas à sa récolte suivante."""
    conn.execute("DELETE FROM ground_spots WHERE id = ?", (spot_id,))
    if _table_exists(conn, "ground_deposits"):
        conn.execute("UPDATE ground_deposits SET spot_id = NULL WHERE spot_id = ?", (spot_id,))


# --- le relevé au sol, du corps au gisement (D229) -------------------------------------------------------------------

GROUND_TARGET_META_KEY = "ground:last_target"


def set_ground_target(
    conn: sqlite3.Connection,
    at: str,
    system_address: int | None,
    body_id: int | None,
    body_hint: str | None,
    number: int,
) -> None:
    """Le dernier emplacement d'extraction ciblé depuis le vaisseau (`Status.json`, D229) : la méta
    `ground:last_target` (système, corps, son identifiant, numéro, instant). Le corps se nomme par la table `bodies`
    (son identifiant dans le système), sinon par celui près duquel tu es (`body_hint`) ; sans système ni corps, rien
    n'est gardé."""
    name: str | None = None
    if system_address is not None and body_id is not None:
        row = conn.execute(
            "SELECT body_name FROM bodies WHERE system_address = ? AND body_id = ?", (system_address, body_id)
        ).fetchone()
        name = str(row[0]) if row is not None and row[0] else None
    name = name or body_hint
    if system_address is None or not name:
        return
    value = {"at": at, "system_address": system_address, "body_id": body_id, "body": name, "number": int(number)}
    set_meta(conn, GROUND_TARGET_META_KEY, json.dumps(value, ensure_ascii=False))


def ground_target(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """Le dernier emplacement ciblé (`set_ground_target`), None sans cible gardée ou illisible."""
    try:
        data = json.loads(get_meta(conn, GROUND_TARGET_META_KEY) or "null")
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def open_ground_sortie(
    conn: sqlite3.Connection,
    launched_at: str,
    system_address: int | None,
    body_name: str | None,
    window_minutes: float,
) -> int | None:
    """Une sortie du Rhino lancée (`LaunchSRV`) : une sortie numérotée restée ouverte s'arrête là ; celle-ci prend le
    numéro du dernier emplacement ciblé sur ce corps dans les `window_minutes` qui précèdent (D229), une ligne
    `ground_sorties`. Renvoie le numéro ; None sans cible qui vaille (ou sans le corps : ta position n'était pas
    lue)."""
    previous = conn.execute(
        "SELECT system_address,body_name,number FROM ground_sorties WHERE launched_at=?", (launched_at,)
    ).fetchone()
    if previous:
        return int(previous[2]) if previous[0] == system_address and previous[1] == body_name else None
    close_ground_sortie(conn, launched_at)
    if system_address is None or not body_name:
        return None
    number = ground.sortie_number(ground_target(conn), launched_at, system_address, body_name, window_minutes)
    if number is None:
        return None
    conn.execute(
        "INSERT OR IGNORE INTO ground_sorties (launched_at, system_address, body_name, number) VALUES (?, ?, ?, ?)",
        (launched_at, system_address, body_name, number),
    )
    return number


def close_ground_sortie(conn: sqlite3.Connection, ended_at: str, launched_at: str | None = None) -> None:
    """La sortie numérotée en cours s'achève (retour à bord, Rhino perdu, nouvelle sortie, session de jeu finie)."""
    conn.execute(
        "UPDATE ground_sorties SET ended_at=? WHERE ended_at IS NULL AND launched_at<=?"
        " AND (? IS NULL OR launched_at=?)",
        (ended_at, ended_at, launched_at, launched_at),
    )
    ground_resumptions.close(conn, ended_at, launched_at)


def ensure_sortie_spot(
    conn: sqlite3.Connection,
    at: str,
    system_address: int | None,
    body_name: str,
    latitude: float,
    longitude: float,
    launched_at: str | None = None,
) -> int | None:
    """La première récolte (ou capture) d'une sortie numérotée : son emplacement, celui de ce numéro sur le corps (noté
    sans position, il prend celle-ci, D232), sinon créé à cette position (`source = "auto"`, D229) ; gardé sur la sortie
    (`spot_id`) une fois pour toutes, si bien qu'un emplacement que tu retires ensuite ne revient pas. Renvoie son
    identifiant ; None hors sortie numérotée."""
    if system_address is None:
        return None
    row = conn.execute(
        "SELECT g.launched_at,g.number,g.spot_id FROM ground_sorties g WHERE system_address=? AND body_name=?"
        " AND (? IS NULL OR g.launched_at=?) AND g.launched_at<=? AND (g.ended_at IS NULL OR g.ended_at>? OR EXISTS ("
        " SELECT 1 FROM ground_sortie_resumptions r WHERE r.launched_at=g.launched_at AND r.resumed_at<=?"
        " AND (r.ended_at IS NULL OR r.ended_at>?))) ORDER BY g.launched_at DESC LIMIT 1",
        (system_address, body_name, launched_at, launched_at, at, at, at, at),
    ).fetchone()
    if row is None:
        return None
    if row["spot_id"] is not None:
        return int(row["spot_id"])
    found = conn.execute(
        "SELECT id FROM ground_spots WHERE system_address = ? AND body_name = ? AND number = ?",
        (system_address, body_name, int(row["number"])),
    ).fetchone()
    if found is not None:
        spot_id = int(found[0])
        # noté sans position (son numéro et ses minerais, vus depuis le vaisseau) : il prend celle de cette première
        # récolte, ce qui borne sa sortie à la portée des foreuses (D232) ; une position notée ne bouge jamais
        conn.execute(
            "UPDATE ground_spots SET latitude = ?, longitude = ? WHERE id = ?"
            " AND (latitude IS NULL OR longitude IS NULL)",
            (latitude, longitude, spot_id),
        )
    else:
        spot_id = save_ground_spot(
            conn, None, system_address, body_name, int(row["number"]), latitude, longitude, "[]", None, None, at, "auto"
        )
    conn.execute("UPDATE ground_sorties SET spot_id = ? WHERE launched_at = ?", (spot_id, row["launched_at"]))
    return spot_id


def ground_sorties(conn: sqlite3.Connection, system_address: int) -> list[sqlite3.Row]:
    """Les sorties numérotées d'un système, de la plus ancienne à la plus récente ; aucune sur une base d'avant le
    schéma 47 ouverte en lecture seule."""
    if not _table_exists(conn, "ground_sorties"):
        return []
    if _table_exists(conn, "ground_sortie_resumptions"):
        return conn.execute(
            "SELECT g.*,(SELECT json_group_array(json_array(resumed_at,ended_at)) FROM "
            "(SELECT resumed_at,ended_at FROM ground_sortie_resumptions r"
            " WHERE r.launched_at=g.launched_at ORDER BY resumed_at))"
            " AS resumptions FROM ground_sorties g WHERE g.system_address=? ORDER BY g.launched_at",
            (system_address,),
        ).fetchall()
    return conn.execute(
        "SELECT * FROM ground_sorties WHERE system_address = ? ORDER BY launched_at", (system_address,)
    ).fetchall()


def insert_ground_capture(
    conn: sqlite3.Connection,
    at: str,
    system_address: int | None,
    body_name: str,
    latitude: float,
    longitude: float,
    radius: float | None,
    sortie_interval: tuple[str, ...] | None = None,
) -> None:
    """Une capture d'écran (F10) prise sur un corps pendant une sortie du Rhino : le point GPS d'un gisement à qualifier
    (son minerai vide, `source = "screenshot"`, D229). Une seconde fois au même instant : ignorée (une relecture du
    journal)."""
    if system_address is None:
        return
    _insert_ground_reading(
        conn,
        "ground_deposits",
        "system_address,body_name,latitude,longitude,radius,source,created_at,updated_at",
        (system_address, body_name, latitude, longitude, radius, "screenshot", at, at),
        sortie_interval,
    )


def ground_deposits(conn: sqlite3.Connection, system_address: int, body_name: str | None = None) -> list[sqlite3.Row]:
    """Les gisements notés d'un système (d'un corps), dans l'ordre où ils l'ont été ; aucun sur une base d'avant le
    schéma 47 ouverte en lecture seule."""
    if not _table_exists(conn, "ground_deposits"):
        return []
    query = "SELECT * FROM ground_deposits WHERE system_address = ?"
    args: tuple[Any, ...] = (system_address,)
    if body_name is not None:
        query += " AND body_name = ?"
        args = (system_address, body_name)
    return conn.execute(query + " ORDER BY created_at, id", args).fetchall()


def save_ground_deposit(
    conn: sqlite3.Connection,
    deposit_id: int | None,
    system_address: int,
    body_name: str,
    spot_id: int | None,
    latitude: float,
    longitude: float,
    commodity: str | None,
    state: str | None,
    note: str | None,
    now: str,
    source: str = "scanner",
) -> int:
    """Enregistre un gisement noté (nouveau si `deposit_id` est None, `source` « scanner ») ; une capture qualifiée
    garde sa source (« screenshot ») et son instant. Renvoie son identifiant. Les colonnes `size` (D242) et `count`
    (décision 52) ne sont plus écrites : celles d'un gisement noté avant restent, jamais lues."""
    if deposit_id is None:
        cursor = conn.execute(
            "INSERT INTO ground_deposits (system_address, body_name, spot_id, latitude, longitude, commodity,"
            " source, state, note, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (system_address, body_name, spot_id, latitude, longitude, commodity, source, state, note, now, now),
        )
        return int(cursor.lastrowid or 0)
    conn.execute(
        "UPDATE ground_deposits SET spot_id = ?, latitude = ?, longitude = ?, commodity = ?, state = ?, note = ?,"
        " updated_at = ? WHERE id = ?",
        (spot_id, latitude, longitude, commodity, state, note, now, deposit_id),
    )
    return int(deposit_id)


def delete_ground_deposit(conn: sqlite3.Connection, deposit_id: int) -> None:
    conn.execute("DELETE FROM ground_deposits WHERE id = ?", (deposit_id,))


def set_ground_capture_separate(conn: sqlite3.Connection, capture_id: int, separate: bool) -> None:
    """Persist only an explicit screenshot matching choice; retain its source, position and timestamp."""
    conn.execute("UPDATE ground_deposits SET capture_separate = ? WHERE id = ?", (int(separate), capture_id))


def merge_ground_capture(conn: sqlite3.Connection, capture_id: int, into_id: int, now: str) -> None:
    """« Mettre à jour » (D229) : le gisement noté à 150 m au plus d'une capture prend sa position, et la capture
    s'efface."""
    row = conn.execute("SELECT latitude, longitude FROM ground_deposits WHERE id = ?", (capture_id,)).fetchone()
    if row is None:
        return
    conn.execute(
        "UPDATE ground_deposits SET latitude = ?, longitude = ?, updated_at = ? WHERE id = ?",
        (row["latitude"], row["longitude"], now, into_id),
    )
    conn.execute("DELETE FROM ground_deposits WHERE id = ?", (capture_id,))


def ground_letters(conn: sqlite3.Connection, system_address: int, body_name: str | None = None) -> list[sqlite3.Row]:
    """Les lettres données aux gisements d'un système (d'un corps, D232), dans l'ordre où elles l'ont été ; aucune sur
    une base d'avant le schéma 48 ouverte en lecture seule."""
    if not _table_exists(conn, "ground_letters"):
        return []
    query = "SELECT * FROM ground_letters WHERE system_address = ?"
    args: tuple[Any, ...] = (system_address,)
    if body_name is not None:
        query += " AND body_name = ?"
        args = (system_address, body_name)
    return conn.execute(query + " ORDER BY given_at, home, letter", args).fetchall()


def _ground_bodies(conn: sqlite3.Connection, system_address: int | None = None) -> list[tuple[int, str]]:
    """Les corps où le sol a quelque chose (récoltes, emplacements, gisements notés), d'un système ou de tous."""
    found: set[tuple[int, str]] = set()
    for table in ("ground_samples", "ground_spots", "ground_deposits"):
        if not _table_exists(conn, table):
            continue
        query = f"SELECT DISTINCT system_address, body_name FROM {table} WHERE system_address IS NOT NULL"
        args: tuple[Any, ...] = ()
        if system_address is not None:
            query += " AND system_address = ?"
            args = (system_address,)
        found.update((int(row[0]), str(row[1])) for row in conn.execute(query, args) if row[1])
    return sorted(found)


def freeze_ground_letters(
    conn: sqlite3.Connection,
    system_address: int | None,
    body_name: str | None,
    deposit_reach: float,
    sortie_reach: float,
    now: str | None = None,
) -> int:
    """Les lettres des gisements d'un corps (de tous ceux du système sans `body_name`), gardées pour ne plus changer
    (D232) : celles que la facette « Au sol » montre et que la base n'a pas encore (un gisement de tes récoltes à sa
    première récolte, un gisement noté à son enregistrement, une capture quand tu la qualifies, et à la première
    écriture d'une base du schéma 47 toutes celles qu'elle montrait) s'écrivent dans `ground_letters`, calculées comme
    la facette les calcule (`ground.body_rows`, les mêmes règles : `deposit_reach`, `sortie_reach`). Une saisie
    l'appelle avant et après son écriture, le lecteur des journaux après chaque lot qui touche le sol. Renvoie le
    nombre de lettres données. Une erreur de calcul ne fait jamais échouer le lot qui l'appelle (ses récoltes avec) :
    elle va au journal d'Emerit, et la facette continue de montrer les lettres qu'elle calcule."""
    if system_address is None or not _table_exists(conn, "ground_letters"):
        return 0
    bodies = [body_name] if body_name else [body for _address, body in _ground_bodies(conn, int(system_address))]
    stamp = now or now_iso()
    given = 0
    for body in bodies:
        try:
            rows = ground.body_rows(
                [ground.spot_from_row(dict(row)) for row in ground_spots(conn, int(system_address), body)],
                [
                    ground.sample_from_row(dict(row))
                    for row in ground_samples(conn, int(system_address), body, all_scopes=True)
                ],
                deposits=[
                    ground.ground_deposit_from_row(dict(row))
                    for row in ground_deposits(conn, int(system_address), body)
                ],
                sorties=[ground.sortie_from_row(dict(row)) for row in ground_sorties(conn, int(system_address))],
                deposit_reach=float(deposit_reach),
                sortie_reach=float(sortie_reach),
                letters=[ground.letter_from_row(dict(row)) for row in ground_letters(conn, int(system_address), body)],
            )
            fresh = [
                (str(row["home"]), str(child["letter"]), str(child["anchors"][0]))
                for row in rows
                if row.get("home")
                for child in row["children"]
                if child.get("fresh") and child.get("anchors")
            ]
            for home, letter, anchor in fresh:
                cursor = conn.execute(
                    "INSERT OR IGNORE INTO ground_letters (system_address, body_name, home, letter, anchor, given_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (int(system_address), body, home, letter, anchor, stamp),
                )
                given += cursor.rowcount
        except Exception:  # noqa: BLE001 - les lettres attendent la prochaine écriture ; le lot, lui, passe
            log.warning("lettres des gisements de %s non gardées", body, exc_info=True)
    return given


def freeze_all_ground_letters(
    conn: sqlite3.Connection, deposit_reach: float, sortie_reach: float, now: str | None = None
) -> int:
    """`freeze_ground_letters` sur chaque corps où le sol a quelque chose : au lancement de la collecte, les lettres
    d'une base qui n'en gardait pas encore (schéma 47) s'y gardent telles que la facette les montrait."""
    given = 0
    for address, body in _ground_bodies(conn):
        given += freeze_ground_letters(conn, address, body, deposit_reach, sortie_reach, now)
    return given


def landable_bodies(conn: sqlite3.Connection, system_address: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM bodies WHERE system_address = ? AND (landable = 1 OR mining_locations > 0)"
        " ORDER BY mining_locations DESC, distance_ls",
        (system_address,),
    ).fetchall()


# --- phase G : territoire de ta puissance, pénalités affichées --------------------------------------------------


def power_territory(conn: sqlite3.Connection, power: str) -> list[tuple[str, float, float, float, str | None]]:
    """Systèmes contrôlés par `power` avec leurs coordonnées : (nom, x, y, z, état), tout état confondu."""
    return [
        (str(row[0] or ""), float(row[1]), float(row[2]), float(row[3]), row[4])
        for row in conn.execute(
            "SELECT name, x, y, z, powerplay_state FROM systems WHERE controlling_power = ?"
            " AND x IS NOT NULL AND y IS NOT NULL AND z IS NOT NULL",
            (power,),
        )
    ]


def power_systems(conn: sqlite3.Connection, power: str) -> list[tuple[int, str, float, float, float, str | None]]:
    """Les mêmes systèmes avec leur adresse : (adresse, nom, x, y, z, état), départs des boucles de puissance."""
    return [
        (int(row[0]), str(row[1] or row[0]), float(row[2]), float(row[3]), float(row[4]), row[5])
        for row in conn.execute(
            "SELECT system_address, name, x, y, z, powerplay_state FROM systems WHERE controlling_power = ?"
            " AND x IS NOT NULL AND y IS NOT NULL AND z IS NOT NULL",
            (power,),
        )
    ]


def station_offers(conn: sqlite3.Connection, address: int) -> list[sqlite3.Row]:
    """Derniers prix relevés aux stations d'un système, avec ce qui dit si l'on peut y commercer (porte-vaisseaux,
    pad, état de la station) : ce que la cible cote, ce que le départ vend, pour les boucles de puissance."""
    return conn.execute(
        "SELECT o.market_id, o.commodity, o.sell_price, o.buy_price, o.demand, o.supply, o.observed_at,"
        " o.last_confirmed_at, s.station_name, s.is_carrier, s.is_stronghold_carrier, s.status, COALESCE(s.max_pad,"
        " CASE WHEN json_valid(s.landing_pads) AND json_extract(s.landing_pads, '$.Large') > 0 THEN 'L'"
        " WHEN json_valid(s.landing_pads) AND json_extract(s.landing_pads, '$.Medium') > 0 THEN 'M'"
        " WHEN json_valid(s.landing_pads) AND json_extract(s.landing_pads, '$.Small') > 0 THEN 'S' END) AS max_pad"
        " FROM stations s JOIN market_observations o ON o.market_id = s.market_id AND o.is_latest = 1"
        " WHERE s.system_address = ?",
        (address,),
    ).fetchall()


def stronghold_carrier_positions(conn: sqlite3.Connection) -> dict[str, list[tuple[float, float, float]]]:
    """Positions des carriers forteresses connus, par puissance : station relevée ou signal vu.

    Sert à la règle d'espacement : un carrier n'est normalement pas placé à moins de trente années-lumière d'un
    autre carrier de la même puissance, donc un Stronghold voisin d'un carrier connu n'en porte probablement pas.
    On part des quelques centaines de carriers (index partiel du schéma 21, index de classe des signaux) plutôt
    que de tester chaque système : 6 ms au lieu de 1,9 s sur une base réelle, résultat identique.
    """
    rows = conn.execute(
        "SELECT s.controlling_power, s.x, s.y, s.z FROM systems s WHERE s.system_address IN ("
        "  SELECT system_address FROM stations WHERE is_stronghold_carrier = 1"
        "  UNION SELECT system_address FROM signal_sightings WHERE signal_class = 'stronghold_carrier')"
        " AND s.x IS NOT NULL AND s.controlling_power IS NOT NULL"
    ).fetchall()
    out: dict[str, list[tuple[float, float, float]]] = {}
    for row in rows:
        out.setdefault(str(row[0]), []).append((float(row[1]), float(row[2]), float(row[3])))
    return out


FOCUS_NOTED, FOCUS_CONFIRMED, FOCUS_REFUSED = "noted", "confirmed", "refused"  # d'où vient un relevé de ciblage
FOCUS_ORIGINS = (FOCUS_NOTED, FOCUS_CONFIRMED, FOCUS_REFUSED)


def set_system_focus(
    conn: sqlite3.Connection,
    system_address: int,
    star_system: str | None,
    focus_day: str,
    focused: bool | None,
    observed_at: str,
    *,
    origin: str = FOCUS_NOTED,
    evidence: str | None = None,
    power: str | None = None,
) -> None:
    """Mémorise si ta puissance ciblait ce système ce jour du jeu (« 2026-09-23 », `FocusRules.day`) ; None efface le
    relevé. `origin` : ta case (« noted »), une proposition des compteurs confirmée (« confirmed ») ou refusée
    (« refused », la valeur que tu gardes) ; `evidence` : la preuve montrée quand tu as décidé.

    Le ciblage vaut pour un jour : le bonus « Focused Undermining » de ta puissance s'y ajoute au bonus général, ne
    compte pas dans les points de déstabilisation, et une vente faite ce jour-là ne sert à calibrer la loi des mérites
    que ce bonus retiré.
    """
    if origin not in FOCUS_ORIGINS:
        raise ValueError(f"origine de ciblage inconnue : {origin!r}")
    if focused is None:
        conn.execute(
            "DELETE FROM system_focus WHERE system_address = ? AND focus_day = ?", (system_address, str(focus_day))
        )
        return
    conn.execute(
        "INSERT INTO system_focus"
        " (system_address, focus_day, star_system, focused, observed_at, origin, evidence, power)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(system_address, focus_day) DO UPDATE SET"
        " star_system = excluded.star_system, focused = excluded.focused, observed_at = excluded.observed_at,"
        " origin = excluded.origin, evidence = excluded.evidence, power = excluded.power",
        (
            system_address,
            str(focus_day),
            star_system,
            1 if focused else 0,
            observed_at,
            origin,
            evidence,
            canonical_power(power),
        ),
    )


def _focus_rows(
    conn: sqlite3.Connection, system_address: int | None = None, focus_day: str | None = None
) -> list[Mapping[str, Any]]:
    """Les relevés de ciblage (d'un système, d'un jour), lus même sur une base d'avant le schéma 35 ouverte en lecture
    seule : chaque relevé d'un cycle y vaut pour le jour du jeu de son `observed_at`, comme le fera la migration."""
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(system_focus)").fetchall()}
    if not columns:
        return []  # base antérieure au schéma 16
    clauses, args = [], []
    if system_address is not None:
        clauses.append("system_address = ?")
        args.append(int(system_address))
    if "focus_day" in columns:
        if focus_day is not None:
            clauses.append("focus_day = ?")
            args.append(str(focus_day))
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return list(conn.execute(f"SELECT * FROM system_focus{where}", args).fetchall())
    from emerit.rules import load_rules  # import local : les règles ne dépendent pas du dépôt

    days = load_rules().focus
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    kept: dict[tuple[int, str], Mapping[str, Any]] = {}
    for row in conn.execute(
        f"SELECT system_address, star_system, focused, observed_at FROM system_focus{where} ORDER BY observed_at", args
    ).fetchall():
        try:
            day = days.day(str(row["observed_at"]))
        except ValueError:
            continue
        if focus_day is None or day == str(focus_day):  # deux cycles le même jour : le plus récent, comme la migration
            kept[(int(row["system_address"]), day)] = {
                **dict(row),
                "focus_day": day,
                "origin": FOCUS_NOTED,
                "evidence": None,
            }
    return list(kept.values())


def system_focus(conn: sqlite3.Connection, system_address: int, focus_day: str) -> Mapping[str, Any] | None:
    """Relevé de ciblage d'un système pour un jour du jeu, ou None."""
    rows = _focus_rows(conn, system_address, focus_day)
    return rows[0] if rows else None


@cache
def _default_focus_rules() -> Any:
    from emerit.rules import load_rules

    return load_rules().focus


def focus_owner(conn: sqlite3.Connection, row: Mapping[str, Any], rules: pledge.FocusRules | None = None) -> str | None:
    """Use the recorded owner, or the dated allegiance for an older system/day note."""
    if "power" in row.keys() and row["power"]:
        return str(row["power"])
    return pledge.noted_power(conn, rules or _default_focus_rules(), str(row["focus_day"]), str(row["observed_at"]))


def system_focus_days(
    conn: sqlite3.Connection, system_address: int, *, rules: pledge.FocusRules | None = None
) -> dict[str, dict[str, Any]]:
    """Les relevés de ciblage d'un système, jour par jour : jour -> {focused, origin, observed_at, evidence}."""
    return {
        str(row["focus_day"]): {
            "focused": bool(row["focused"]),
            "origin": str(row["origin"] or FOCUS_NOTED),
            "observed_at": str(row["observed_at"]),
            "evidence": row["evidence"],
            "power": focus_owner(conn, row, rules),
        }
        for row in _focus_rows(conn, system_address)
    }


def focus_decisions(
    conn: sqlite3.Connection, rules: pledge.FocusRules | None = None
) -> dict[tuple[int, str], tuple[bool, str | None]]:
    """Read focus decisions with the beneficiaries to which their bonuses apply."""
    return {
        (int(r["system_address"]), str(r["focus_day"])): (bool(r["focused"]), focus_owner(conn, r, rules))
        for r in _focus_rows(conn)
    }


def focus_for_power(decision: tuple[bool, str | None] | bool | None, power: str | None) -> bool | None:
    """Return the matching decision, distinguishing a negative observation from a missing one."""
    if not isinstance(decision, tuple):
        return decision
    marked, owner = decision
    return marked if owner is None or owner == canonical_power(power) else None


def all_system_focus(
    conn: sqlite3.Connection, *, power: str | None = None, rules: pledge.FocusRules | None = None
) -> dict[tuple[int, str], bool]:
    """Tous tes relevés de ciblage : (système, jour du jeu) -> ciblé. Une proposition refusée garde la valeur que tu
    as gardée ; une proposition en attente n'y est pas (rien ne s'applique sans ta confirmation)."""
    if power is None:
        return {(int(r["system_address"]), str(r["focus_day"])): bool(r["focused"]) for r in _focus_rows(conn)}
    chosen = canonical_power(power)
    return {
        key: focused
        for key, (focused, owner) in focus_decisions(conn, rules).items()
        if owner is None or (chosen and chosen == owner)
    }


def _state_at(conn: sqlite3.Connection, system_address: int, moment: str) -> str | None:
    """État Powerplay d'un système à cet instant : le dernier relevé d'état qui le précède, à défaut l'état connu
    aujourd'hui. La SSP suit l'état (un Exploité promu Consolidé au tick change de SSP) : c'est lui qui date un relevé
    de pénalités."""
    seen = conn.execute(
        "SELECT powerplay_state FROM pp_observations WHERE system_address = ? AND observed_at <= ?"
        " AND powerplay_state IS NOT NULL ORDER BY observed_at DESC LIMIT 1",
        (int(system_address), str(moment)),
    ).fetchone()
    if seen is not None:
        return str(seen[0])
    row = conn.execute(
        "SELECT powerplay_state FROM systems WHERE system_address = ?", (int(system_address),)
    ).fetchone()
    return str(row[0]) if row is not None and row[0] else None


def _has_penalty_readings(conn: sqlite3.Connection) -> bool:
    """La table d'historique des relevés existe-t-elle ? Non sur une base d'avant le schéma 36 ouverte en lecture
    seule."""
    found = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'penalty_readings'").fetchone()
    return found is not None


def set_system_penalties(
    conn: sqlite3.Connection,
    system_address: int,
    star_system: str | None,
    ssp: str | None,
    bfp: str | None,
    cycle_id: int | None,
    observed_at: str,
    note: str | None = None,
) -> None:
    """Record a system's current penalty reading and keep it by cycle and contemporaneous Powerplay state for
    historical sales. Clearing a reading removes the current record and its historical entry, preserving
    previous cycles.
    """
    history = _has_penalty_readings(conn)
    if ssp is None and bfp is None:
        current = conn.execute(
            "SELECT cycle_id, observed_at FROM system_penalties WHERE system_address = ?", (system_address,)
        ).fetchone()
        if history and current is not None:
            conn.execute(
                "DELETE FROM penalty_readings WHERE system_address = ? AND observed_at = ?",
                (system_address, current[1]),
            )
        conn.execute("DELETE FROM system_penalties WHERE system_address = ?", (system_address,))
        return
    conn.execute(
        "INSERT INTO system_penalties (system_address, star_system, ssp, bfp, cycle_id, observed_at, note)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(system_address) DO UPDATE SET star_system = COALESCE(excluded.star_system,"
        " system_penalties.star_system), ssp = excluded.ssp, bfp = excluded.bfp, cycle_id = excluded.cycle_id,"
        " observed_at = excluded.observed_at, note = excluded.note",
        (system_address, star_system, ssp, bfp, cycle_id, observed_at, note),
    )
    if history:
        conn.execute(
            "INSERT INTO penalty_readings (system_address, cycle_id, star_system, ssp, bfp, powerplay_state,"
            " observed_at, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(system_address, cycle_id) DO UPDATE SET star_system = COALESCE(excluded.star_system,"
            " penalty_readings.star_system), ssp = excluded.ssp, bfp = excluded.bfp,"
            " powerplay_state = excluded.powerplay_state, observed_at = excluded.observed_at, note = excluded.note",
            (
                system_address,
                int(cycle_id) if cycle_id is not None else 0,
                star_system,
                ssp,
                bfp,
                _state_at(conn, system_address, observed_at),
                observed_at,
                note,
            ),
        )


def reading_state(conn: sqlite3.Connection, system_address: int, observed_at: str) -> str | None:
    """État Powerplay du système au moment d'un relevé de pénalités : celui gardé avec le relevé (`penalty_readings`),
    à défaut (base d'avant le schéma 36, relevé sans état) le dernier état vu avant lui (`_state_at`). None quand rien
    ne le dit : le relevé vaut alors pour tous les états."""
    if _has_penalty_readings(conn):
        row = conn.execute(
            "SELECT powerplay_state FROM penalty_readings WHERE system_address = ? AND observed_at = ?",
            (int(system_address), str(observed_at)),
        ).fetchone()
        if row is not None and row[0]:
            return str(row[0])
    return _state_at(conn, int(system_address), str(observed_at))


def system_penalties(conn: sqlite3.Connection, system_address: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM system_penalties WHERE system_address = ?", (system_address,)).fetchone()


def all_system_penalties(conn: sqlite3.Connection) -> dict[int, sqlite3.Row]:
    return {int(row["system_address"]): row for row in conn.execute("SELECT * FROM system_penalties")}


def penalty_readings(conn: sqlite3.Connection) -> dict[int, list[dict[str, Any]]]:
    """Tous tes relevés de pénalités, système par système, du plus ancien au plus récent : {ssp, bfp, cycle_id,
    observed_at, powerplay_state}, l'état étant celui du système au moment du relevé. Sur une base d'avant le schéma
    36 ouverte en lecture seule, le seul relevé courant de chaque système, daté de même."""
    out: dict[int, list[dict[str, Any]]] = {}
    if _has_penalty_readings(conn):
        rows = conn.execute(
            "SELECT system_address, ssp, bfp, cycle_id, observed_at, powerplay_state FROM penalty_readings"
            " ORDER BY system_address, observed_at"
        ).fetchall()
        for row in rows:
            out.setdefault(int(row["system_address"]), []).append(dict(row))
        return out
    for row in conn.execute("SELECT system_address, ssp, bfp, cycle_id, observed_at FROM system_penalties").fetchall():
        state = _state_at(conn, int(row["system_address"]), str(row["observed_at"]))
        out.setdefault(int(row["system_address"]), []).append({**dict(row), "powerplay_state": state})
    return out


def set_res_note(
    conn: sqlite3.Connection,
    system_address: int,
    star_system: str | None,
    body_name: str,
    res_class: str,
    noted_at: str,
    note: str | None = None,
    material: str = "",
) -> None:
    """RES vu dans la carte du système, noté par toi pour un anneau : un niveau (`res_hazardous`, `res_high`,
    `res`, `res_low`) ou `none` (aucun RES sur cet anneau). `none` remplace les niveaux notés de l'anneau, et un
    niveau retire `none`. `material` nomme le hotspot qui porte ce RES, ce qui en fait un recoupement certain ;
    vide, la note ne dit que le niveau du RES de l'anneau."""
    if res_class == "none":
        conn.execute("DELETE FROM res_notes WHERE system_address = ? AND body_name = ?", (system_address, body_name))
        material = ""  # « aucun RES » ne peut pas nommer de hotspot
    else:
        conn.execute(
            "DELETE FROM res_notes WHERE system_address = ? AND body_name = ? AND res_class = 'none'",
            (system_address, body_name),
        )
    conn.execute(
        "INSERT INTO res_notes (system_address, star_system, body_name, res_class, material, noted_at, note)"
        " VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(system_address, body_name, res_class, material)"
        " DO UPDATE SET star_system = COALESCE(excluded.star_system, res_notes.star_system),"
        " noted_at = excluded.noted_at, note = excluded.note",
        (system_address, star_system, body_name, res_class, material, noted_at, note),
    )


def clear_res_notes(conn: sqlite3.Connection, system_address: int, body_name: str | None = None) -> None:
    """Efface tes notes de RES d'un anneau, ou de tout le système."""
    if body_name is None:
        conn.execute("DELETE FROM res_notes WHERE system_address = ?", (system_address,))
    else:
        conn.execute("DELETE FROM res_notes WHERE system_address = ? AND body_name = ?", (system_address, body_name))


def res_notes(conn: sqlite3.Connection, system_address: int) -> list[sqlite3.Row]:
    """Tes notes de RES d'un système ; vide sur une base en lecture seule pas encore migrée (table absente)."""
    try:
        return conn.execute(
            "SELECT * FROM res_notes WHERE system_address = ? ORDER BY body_name, noted_at", (system_address,)
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return []
        raise


# --- phase H : enrichissement daté ------------------------------------------------------------------------------


def mark_enriched(conn: sqlite3.Connection, system_address: int, at: str) -> None:
    """Date du dernier enrichissement Spansh (fiche `/dump` ou dump galactique) d'un système connu."""
    conn.execute(
        "UPDATE systems SET enriched_at=? WHERE system_address=? AND (enriched_at IS NULL OR enriched_at<?)",
        (at, system_address, at),
    )


def enriched_recently(conn: sqlite3.Connection, system_address: int, now: datetime, days: int) -> bool:
    row = conn.execute("SELECT enriched_at FROM systems WHERE system_address = ?", (system_address,)).fetchone()
    if row is None or not row[0]:
        return False
    try:
        return now - parse_timestamp(str(row[0])) <= timedelta(days=days)
    except ValueError:
        return False


def mark_empty_dump(conn: sqlite3.Connection, system_address: int, at: str) -> None:
    """Remember a completed lookup with no dump, separately from any observed system data."""
    set_meta(conn, f"job:enrich:empty_dump:{system_address}", at)


def empty_dump_recently(conn: sqlite3.Connection, system_address: int, now: datetime, days: int) -> bool:
    """A recent absence postpones automatic requests. An opened sheet can still ask explicitly."""
    stamp = get_meta(conn, f"job:enrich:empty_dump:{system_address}")
    if not stamp:
        return False
    try:
        age = now - parse_timestamp(stamp)
        return timedelta(0) <= age < timedelta(days=days)
    except (ValueError, OverflowError):
        return False


# --- phase I : état BGS et économie ------------------------------------------------------------------------------


def _set_dated_economy(conn, address, economy, at):
    conn.execute(
        "UPDATE systems SET economy=? WHERE system_address=?"
        " AND (julianday(faction_state_at) IS NULL OR julianday(faction_state_at)<=julianday(?))",
        (economy, address, at),
    )


def set_system_faction(
    conn: sqlite3.Connection,
    system_address: int,
    faction: str | None,
    state: str | None,
    states: Sequence[str],
    economy: str | None,
    observed_at: str,
    pending: Sequence[str] = (),
    partial: bool = False,
) -> None:
    """Faction contrôlante, état BGS (Boom, Bust…), états actifs et en attente, économie ; le plus récent gagne."""
    if partial and _table_exists(conn, "system_faction_rosters"):
        packet = conn.execute(
            "SELECT controller,economy,members FROM system_faction_rosters WHERE system_address=?"
            " AND julianday(observed_at)>=julianday(?)",
            (system_address, observed_at),
        ).fetchone()
        if packet:
            members = json.loads(packet[2])
            member = next((name for name in members if faction and name.casefold() == faction.casefold()), None)
            if packet[0] or not member:
                if economy is not None and packet[1] is None:
                    _set_dated_economy(conn, system_address, economy, observed_at)
                return
            faction = member
            if packet[1] is not None:
                economy = None
    conn.execute(
        "UPDATE systems SET controlling_faction = COALESCE(?, controlling_faction), faction_state = ?,"
        " faction_states = ?, faction_pending_states = ?, economy = COALESCE(?, economy), faction_state_at = ?"
        " WHERE system_address = ? AND (julianday(faction_state_at) IS NULL"
        " OR julianday(faction_state_at)<=julianday(?))",
        (
            faction,
            bgs_state(state),
            _json(bgs_states(states)),
            _json(bgs_states(pending)),
            economy,
            observed_at,
            system_address,
            observed_at,
        ),
    )


def set_station_faction(
    conn: sqlite3.Connection,
    market_id: int,
    state: str | None,
    economy: str | None,
    observed_at: str,
    owner: Mapping[str, Any] | None = None,
) -> None:
    """État BGS de la faction qui contrôle la station (c'est lui qui joue sur les prix) et son économie."""
    previous = conn.execute(
        "SELECT system_address,controlling_faction,faction_state_at,faction_state,faction_state_observed"
        " FROM stations WHERE market_id=?",
        (market_id,),
    ).fetchone()
    if previous is None or previous[2] is not None and previous[2] > observed_at:
        return
    state = bgs_state(state)
    proof = faction_states.StateReading.from_owner(owner) if owner is not None else None
    if state is None and proof is not None and proof.complete:
        state = min(proof.states, default="None")
    different_owner = owner is not None and (not owner.get("Name") or previous[1] and owner["Name"] != previous[1])
    if state is None or different_owner:
        # An economy-only observation cannot confirm, retire or redate the owner's state.
        if economy is not None:
            conn.execute("UPDATE stations SET economy=? WHERE market_id=?", (economy, market_id))
        return
    marker = int(owner is None or owner.get("ActiveStates") is None or proof is not None and proof.complete)
    conn.execute(
        "UPDATE stations SET faction_state = ?, economy = COALESCE(?, economy), faction_state_at = ?,"
        " faction_state_observed = ? WHERE market_id = ?",
        (state, economy, observed_at, marker, market_id),
    )
    if previous[0] is None or not previous[1] or type(market_id) is not int or market_id <= 0:
        return

    def displayed(word, known):
        normalized = bgs_state(word)
        states = frozenset([normalized]) if normalized and normalized != "None" else frozenset()
        return faction_states.StateReading(states, normalized == "None" and known == 1)

    readings = {displayed(state, marker)}
    if previous[2] == observed_at:
        readings.add(displayed(previous[3], previous[4]))
    if proof is not None:
        readings.add(proof)
    if len(readings) > 1:
        faction_states.retain(conn, previous[0], previous[1], market_id, observed_at, readings)


def _active_observed(entry: Mapping[str, Any]) -> int:
    if "active_observed" in entry:
        return int(entry["active_observed"] is True)
    return int(active_states_observed(entry.get("state"), entry.get("active")))


def set_system_factions(
    conn: sqlite3.Connection,
    system_address: int,
    factions: Sequence[Mapping[str, Any]],
    observed_at: str,
    source: str,
    complete: bool | None = None,
    owner_reading: tuple | None = None,
) -> None:
    """Update current membership and faction states atomically from one observation."""
    valid = [entry for entry in factions if isinstance(entry.get("name"), str) and entry["name"].strip()]
    if not isinstance(observed_at, str):
        return
    try:
        moment = parse_timestamp(observed_at)
    except (ValueError, OverflowError):
        return
    if not valid:
        return
    with nullcontext() if conn.in_transaction else write_transaction(conn):
        if complete is not None or conn.execute("SELECT julianday(?)", (observed_at,)).fetchone()[0] is None:
            observed_at = iso_utc(moment)
        _write_system_factions(conn, system_address, valid, observed_at, source, complete, owner_reading)


def _write_system_factions(conn, system_address, factions, observed_at, source, complete, owner_reading):
    controller = owner_reading[0] if owner_reading else None
    economy = owner_reading[3] if owner_reading else None
    admission = faction_rosters.admit(
        conn, system_address, factions, observed_at, source, complete, controller, economy
    )
    if admission.current:
        _project_members(conn, system_address, factions, observed_at, source, admission)
    if controller and admission.selected:
        name, state, states, economy, pending = owner_reading
        set_system_faction(conn, system_address, name, state, states, economy, observed_at, pending)
    elif complete and admission.selected:
        # A complete packet can establish the old controller's departure without
        # naming its successor. A separately confirmed newer controller keeps its date.
        conn.execute(
            "UPDATE systems SET controlling_faction=NULL,faction_state=NULL,faction_states=NULL,"
            " faction_pending_states=NULL,faction_state_at=? WHERE system_address=? AND controlling_faction IS NOT NULL"
            " AND (faction_state_at IS NULL OR julianday(faction_state_at)<=julianday(?)) AND NOT EXISTS"
            " (SELECT 1 FROM system_factions f WHERE f.system_address=systems.system_address"
            " AND f.faction=systems.controlling_faction)",
            (observed_at, system_address, observed_at),
        )
        if economy:
            _set_dated_economy(conn, system_address, economy, observed_at)
    elif economy and admission.supplement_economy:
        _set_dated_economy(conn, system_address, economy, observed_at)
    for entry in factions:
        name = entry["name"]
        allegiance, government = entry.get("allegiance"), entry.get("government")
        if allegiance or government:
            conn.execute(
                "INSERT INTO factions (name, allegiance, government, observed_at, source) VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(name) DO UPDATE SET allegiance = COALESCE(excluded.allegiance, factions.allegiance),"
                " government = COALESCE(excluded.government, factions.government),"
                " observed_at = excluded.observed_at, source = excluded.source"
                " WHERE excluded.observed_at >= factions.observed_at",
                (name, allegiance, government, observed_at, source),
            )


def _project_members(conn, system_address, factions, observed_at, source, admission):
    contemporaries = {
        row[0]: tuple(row)[1:]
        for row in conn.execute(
            "SELECT faction,state,active_states,active_states_observed FROM system_factions"
            " WHERE system_address=? AND julianday(observed_at)=julianday(?)",
            (system_address, observed_at),
        )
    }
    readings = {}
    retained = faction_states.retained(conn, system_address) if admission.retain_states else {}
    incoming = ((entry, source, entry["name"] not in admission.protected) for entry in factions)
    restored = ((entry, origin, True) for entry, origin in admission.restored)
    for entry, origin, write in chain(incoming, restored):
        name = entry["name"]
        influence = entry.get("influence")
        state = bgs_state(entry.get("state")) or "None"
        active = _json(bgs_states(entry.get("active")))
        marker = _active_observed(entry)
        earlier = contemporaries.get(name)
        if admission.retain_states or earlier is not None and earlier != (state, active, marker):
            claims = {faction_states.StateReading.stored(state, active, marker)}
            if earlier is not None:
                claims.add(faction_states.StateReading.stored(*earlier))
            if admission.retain_states or len(claims) > 1:
                readings.setdefault(name, set()).update(claims)
        if not write:
            continue
        if earlier is None or origin != "archive" or admission.replace_equal:
            contemporaries[name] = (state, active, marker)
        conn.execute(
            "INSERT INTO system_factions (system_address, faction, influence, state, active_states, pending_states,"
            " recovering_states, observed_at, source, active_states_observed, faction_key)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(system_address, faction) DO UPDATE SET influence = excluded.influence,"
            " faction_key = excluded.faction_key,"
            " state = excluded.state, active_states = excluded.active_states,"
            " active_states_observed = excluded.active_states_observed,"
            " pending_states = excluded.pending_states, recovering_states = excluded.recovering_states,"
            " observed_at = excluded.observed_at, source = excluded.source"
            " WHERE julianday(system_factions.observed_at) IS NULL OR"
            " julianday(excluded.observed_at) > julianday(system_factions.observed_at) OR ("
            " julianday(excluded.observed_at) = julianday(system_factions.observed_at)"
            " AND (excluded.source IS NOT 'archive' OR ?))",
            (
                system_address,
                name,
                float(influence) if isinstance(influence, int | float) and not isinstance(influence, bool) else None,
                state,
                active,
                _json(bgs_states(entry.get("pending"))),
                _json(bgs_states(entry.get("recovering"))),
                observed_at,
                origin,
                marker,
                faction_key(name),
                admission.replace_equal,
            ),
        )
    for name, claims in readings.items():
        if prior := retained.get((name, 0, observed_at)):
            claims.add(prior)
        faction_states.retain(conn, system_address, name, 0, observed_at, claims)


def faction_details(conn: sqlite3.Connection, names: Iterable[str]) -> dict[str, tuple[str | None, str | None]]:
    """(allégeance, gouvernement) des factions demandées, telles que le jeu les écrit ; vide sur une base d'avant le
    schéma 31 ouverte en lecture seule."""
    wanted = sorted({name for name in names if name})
    if not wanted or not _table_exists(conn, "factions"):
        return {}
    out: dict[str, tuple[str | None, str | None]] = {}
    for start in range(0, len(wanted), 500):
        chunk = wanted[start : start + 500]
        marks = ", ".join("?" for _ in chunk)
        for row in conn.execute(
            f"SELECT name, allegiance, government FROM factions WHERE name IN ({marks})", tuple(chunk)
        ):
            out[str(row[0])] = (row[1], row[2])
    return out


# --- historique des factions, zone suivie, archives EDDN ---------------------------------------------------

FACTION_HISTORY_COLUMNS = (
    "influence",
    "state",
    "active_states",
    "pending_states",
    "recovering_states",
    "controlling",
    "active_states_observed",
)
CONFLICT_HISTORY_COLUMNS = ("war_type", "status", "stake1", "won_days1", "stake2", "won_days2")


def controlling_faction_at(conn: sqlite3.Connection, system_address: int, moment: str) -> str | None:
    """La faction qui tenait le système à cet instant : la dernière relevée « contrôlante » de son historique
    (`faction_history`) avant lui, sinon celle d'aujourd'hui (`systems`), faute de relevé assez ancien. C'est là que
    l'avantage de faction d'un escadron valait (2 octobre 2026)."""
    found = conn.execute(
        "SELECT faction FROM faction_history WHERE system_address = ? AND controlling = 1 AND first_seen_at <= ?"
        " ORDER BY first_seen_at DESC LIMIT 1",
        (system_address, moment),
    ).fetchone()
    if found is not None and found[0]:
        return str(found[0])
    current = conn.execute(
        "SELECT controlling_faction FROM systems WHERE system_address = ?", (system_address,)
    ).fetchone()
    return str(current[0]) if current is not None and current[0] else None


def state_since(conn: sqlite3.Connection, system_address: int, faction: str, states: Sequence[str]) -> str | None:
    """Return the first observation in the latest uninterrupted run of the given faction states in this system.
    Return None when history is missing or its newest observation has different states.
    """
    return state_periods(conn, system_address, faction, states)[0]


def local_faction_state_witness(conn: sqlite3.Connection, address: int) -> faction_states.LocalWitness:
    """Check old ambiguous readings against bounded raw local events at their exact timestamp."""

    @cache
    def visited():
        return conn.execute("SELECT 1 FROM journal_events WHERE system_address=? LIMIT 1", (address,)).fetchone()

    @cache
    def observed(at: str):
        proofs = {}
        if not visited():
            return proofs
        rows = conn.execute(
            "SELECT event, market_id, CASE WHEN length(CAST(payload AS BLOB)) <= 1048576 THEN payload END"
            " FROM journal_events INDEXED BY ix_journal_events_event"
            " WHERE event IN ('FSDJump','Location','CarrierJump','Docked')"
            " AND timestamp=? AND system_address=? LIMIT 9",
            (at, address),
        ).fetchall()
        if len(rows) > 8:
            return proofs
        for kind, market, payload in rows:
            try:
                data = json.loads(payload)
            except (TypeError, ValueError, RecursionError):
                continue
            if not isinstance(data, dict):
                continue
            if data.get("SystemAddress", address) != address:
                continue
            owners = []
            if kind != "Docked" and isinstance(data.get("Factions"), list):
                owners.extend((None, member) for member in data["Factions"])
            if kind == "Docked" or kind == "Location" and data.get("Docked") is True:
                raw_market = data.get("MarketID", market)
                if type(raw_market) is int and raw_market > 0 and (market is None or market == raw_market):
                    owners.append((raw_market, data.get("StationFaction")))
            for port, owner in owners:
                if not isinstance(owner, dict) or not isinstance(owner.get("Name"), str):
                    continue
                display, active = owner.get("FactionState"), owner.get("ActiveStates")
                if not active_states_observed(display, active, "State"):
                    continue
                states = bgs_states(row["State"] for row in (active or []))
                proofs.setdefault((owner["Name"], port), set()).add(frozenset(states) - {"None"})
        return proofs

    return faction_states.LocalWitness(observed)


def state_periods(
    conn: sqlite3.Connection, system_address: int, faction: str, states: Sequence[str], *, witness=None
) -> tuple[str | None, dict[str, Any] | None]:
    """Return the current state's first observation and the preceding state's observed bounds."""
    if witness is None:
        witness = local_faction_state_witness(conn, system_address)
    return faction_states.periods(conn, system_address, faction, states, witness)


def in_tracked_zone(conn: sqlite3.Connection, system_address: int) -> bool:
    """Le système est-il dans la zone d'une puissance suivie ? Hors zone, rien n'entre dans l'historique."""
    found = conn.execute("SELECT 1 FROM tracked_zone WHERE system_address = ? LIMIT 1", (system_address,))
    return found.fetchone() is not None


def record_faction_history(
    conn: sqlite3.Connection,
    system_address: int,
    factions: Sequence[Mapping[str, Any]],
    controlling: str | None,
    conflicts: Sequence[Mapping[str, Any]],
    observed_at: str,
    source: str,
    zone_checked: bool = False,
    *,
    changed: Callable[[tuple[int, str]], None] | None = None,
) -> None:
    """Ajoute un relevé complet d'un système (ses factions, ses conflits) à l'historique, dans la zone suivie.

    Chaque faction garde une ligne par suite de relevés identiques ; un relevé qui change quelque chose (influence,
    états, contrôle) en ouvre une nouvelle. Le tick BGS du système tombe donc entre deux lignes consécutives."""
    if not zone_checked and not in_tracked_zone(conn, system_address):
        return
    for entry in factions:
        name = entry.get("name")
        if not isinstance(name, str) or not name:
            continue
        influence = entry.get("influence")
        values = (
            round(float(influence), 6)
            if isinstance(influence, int | float) and not isinstance(influence, bool)
            else None,
            bgs_state(entry.get("state")) or "None",
            _json(sorted(bgs_states(entry.get("active")))),
            _json(sorted(bgs_states(entry.get("pending")))),
            _json(sorted(bgs_states(entry.get("recovering")))),
            int(name == controlling),
            _active_observed(entry),
        )
        before = conn.total_changes if changed is not None else 0
        _record_run(
            conn,
            "faction_history",
            ("system_address", "faction"),
            (system_address, name),
            FACTION_HISTORY_COLUMNS,
            values,
            observed_at,
            source,
        )
        if changed is not None and conn.total_changes != before:
            changed((system_address, name))
    for conflict in conflicts:
        first, second = conflict.get("faction1"), conflict.get("faction2")
        if not isinstance(first, str) or not isinstance(second, str):
            continue
        _record_run(
            conn,
            "conflict_history",
            ("system_address", "faction1", "faction2"),
            (system_address, first, second),
            CONFLICT_HISTORY_COLUMNS,
            tuple(conflict.get(column) for column in CONFLICT_HISTORY_COLUMNS),
            observed_at,
            source,
        )


def _disputed_faction_run(
    conn: sqlite3.Connection, address: int, faction: str, run: sqlite3.Row, *, extend_to: str | None = None
) -> bool:
    """Never move an endpoint past competing observations, including overlaps left by old writers."""
    first, last = run["first_seen_at"], run["last_seen_at"]
    if extend_to is not None:
        first, last = min(first, extend_to), max(last, extend_to)
    rows = conn.execute(
        "SELECT influence,state,active_states,active_states_observed,pending_states,recovering_states,controlling"
        " FROM faction_history"
        " WHERE system_address=? AND faction=? AND first_seen_at<=? AND last_seen_at>=? AND history_id!=?",
        (address, faction, last, first, run["history_id"]),
    )
    original = None
    try:
        for amount, display, active, marker, pending, recovering, controlling in rows:
            if extend_to is not None and (
                amount != run["influence"]
                or pending != run["pending_states"]
                or recovering != run["recovering_states"]
                or controlling != run["controlling"]
            ):
                return True
            if amount is not None and run["influence"] is not None and abs(amount - run["influence"]) > 1e-6:
                return True
            if original is None:
                original = faction_states.StateReading.stored(
                    run["state"], run["active_states"], run["active_states_observed"]
                )
            other = faction_states.StateReading.stored(display, active, marker)
            if faction_states.StateReading.merged((original, other)).contested:
                return True
    finally:
        rows.close()
    return False


def has_archive_faction_rechecks(conn: sqlite3.Connection) -> bool:
    return (
        conn.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='archive_faction_rechecks'").fetchone()
        is not None
    )


def disputed_faction_intervals(conn: sqlite3.Connection, address: int, faction: str) -> list[tuple[str, str]]:
    """Return the ranges in which compressed endpoints may have hidden a dated observation."""
    spans: list[tuple[str, str]] = []
    for row in conn.execute(
        "SELECT history_id,influence,state,active_states,active_states_observed,first_seen_at,last_seen_at"
        " FROM faction_history h WHERE system_address=? AND faction=? AND first_seen_at<last_seen_at AND EXISTS"
        " (SELECT 1 FROM faction_history k WHERE k.system_address=h.system_address AND k.faction=h.faction"
        " AND k.history_id!=h.history_id AND k.first_seen_at<=h.last_seen_at AND k.last_seen_at>=h.first_seen_at)"
        " ORDER BY first_seen_at",
        (address, faction),
    ):
        if _disputed_faction_run(conn, address, faction, row):
            first, last = row["first_seen_at"], row["last_seen_at"]
            if spans and first <= spans[-1][1]:
                spans[-1] = (spans[-1][0], max(last, spans[-1][1]))
            else:
                spans.append((first, last))
    return spans


def _covered_faction_reading(
    conn: sqlite3.Connection, address: int, faction: str, values: tuple[Any, ...], at: str, covering: list[sqlite3.Row]
) -> bool:
    """A more precise state list may add dated evidence inside an otherwise identical historical run."""
    rows = conn.execute(
        f"SELECT history_id,{', '.join(FACTION_HISTORY_COLUMNS)},first_seen_at,last_seen_at FROM faction_history"
        " WHERE system_address=? AND faction=? AND first_seen_at<=? AND last_seen_at>=?",
        (address, faction, at, at),
    )
    incoming = None
    stale_interior = False
    needs_dated_state = False
    try:
        for row in rows:
            existing = tuple(row)[1:-2]
            interior = row[-2] < at < row[-1]
            if row[-2] < row[-1]:
                covering.append(row)
            if interior and _disputed_faction_run(conn, address, faction, row):
                continue
            if existing == values:
                return True
            if existing[0] != values[0] or existing[3:6] != values[3:6]:
                stale_interior |= interior
                continue
            if incoming is None:
                incoming = faction_states.StateReading.stored(values[1], values[2], values[-1])
            old = faction_states.StateReading.stored(existing[1], existing[2], existing[-1])
            if old.complete and not incoming.complete and incoming.states <= old.states:
                return True
            # A partial interval only establishes its endpoints. A dated full
            # list inside it can both add an active state and rule one out.
            if interior:
                if incoming.complete and not old.complete:
                    needs_dated_state = True
                else:
                    stale_interior = True
    finally:
        rows.close()
    return stale_interior and not needs_dated_state


def _record_run(
    conn: sqlite3.Connection,
    table: str,
    keys: tuple[str, ...],
    key_values: tuple[Any, ...],
    columns: tuple[str, ...],
    values: tuple[Any, ...],
    observed_at: str,
    source: str,
) -> None:
    """Range un relevé dans la suite de relevés identiques qui l'entoure, ou en ouvre une nouvelle.

    Les relevés arrivent dans le désordre (archive rejouée après le direct) : un relevé plus ancien identique à la
    suite qui le suit la fait commencer plus tôt. Un relevé qui contredit la suite au milieu de laquelle il tombe
    vient d'un client au cache périmé : il est ignoré plutôt que de couper la suite en deux."""
    where = " AND ".join(f"{key} = ?" for key in keys)
    selected = ", ".join(columns)
    covering: list[sqlite3.Row] = []
    previous = conn.execute(
        f"SELECT history_id, {selected}, first_seen_at, last_seen_at FROM {table} WHERE {where} AND first_seen_at <= ?"
        " ORDER BY first_seen_at DESC LIMIT 1",
        (*key_values, observed_at),
    ).fetchone()
    if previous is not None:
        same = tuple(previous[column] for column in columns) == values
        if same and (
            observed_at in (previous["first_seen_at"], previous["last_seen_at"])
            or table != "faction_history"
            and observed_at < previous["last_seen_at"]
        ):
            return
        if table == "faction_history":
            if _covered_faction_reading(conn, *key_values, values, observed_at, covering):
                return
        else:
            if previous["first_seen_at"] < observed_at < previous["last_seen_at"]:
                return
            # Conflicting observations can share a boundary. A replay may encounter a
            # different run first, including when an older file extended that run.
            matches = " AND ".join(f"{column} IS (?)" for column in columns)
            covered = conn.execute(
                f"SELECT 1 FROM {table} WHERE {where} AND first_seen_at <= ? AND last_seen_at >= ?"
                f" AND ((first_seen_at < ? AND last_seen_at > ?) OR ({matches})) LIMIT 1",
                (*key_values, observed_at, observed_at, observed_at, observed_at, *values),
            ).fetchone()
            if covered is not None:
                return
        if (
            same
            and observed_at > previous["last_seen_at"]
            and (
                table != "faction_history"
                or not _disputed_faction_run(conn, *key_values, previous, extend_to=observed_at)
            )
        ):
            conn.execute(
                f"UPDATE {table} SET last_seen_at = ? WHERE history_id = ?", (observed_at, previous["history_id"])
            )
            return
    following = conn.execute(
        f"SELECT history_id, {selected}, first_seen_at, last_seen_at FROM {table} WHERE {where} AND first_seen_at > ?"
        " ORDER BY first_seen_at LIMIT 1",
        (*key_values, observed_at),
    ).fetchone()
    if (
        following is not None
        and tuple(following[column] for column in columns) == values
        and (
            table != "faction_history" or not _disputed_faction_run(conn, *key_values, following, extend_to=observed_at)
        )
    ):
        conn.execute(
            f"UPDATE {table} SET first_seen_at = ? WHERE history_id = ?", (observed_at, following["history_id"])
        )
        return
    if covering:
        incoming = faction_states.StateReading.stored(values[1], values[2], values[-1])
        for row in covering:
            other = faction_states.StateReading.stored(
                row["state"], row["active_states"], row["active_states_observed"]
            )
            amount = row["influence"]
            if (
                amount is not None
                and values[0] is not None
                and abs(amount - values[0]) > 1e-6
                or faction_states.StateReading.merged((incoming, other)).contested
            ) and not _disputed_faction_run(conn, *key_values, row):
                # An earlier job may have compressed a reading before this
                # conflict arrived. Retrieve its date from retained local sources.
                if has_archive_faction_rechecks(conn):
                    conn.execute("INSERT OR IGNORE INTO archive_faction_rechecks VALUES (?)", (key_values[0],))
                break
    names = (*keys, *columns, "first_seen_at", "last_seen_at", "source")
    conn.execute(
        f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
        (*key_values, *values, observed_at, observed_at, source),
    )


def record_pp_archive(
    conn: sqlite3.Connection,
    obs: PPObservation,
    sample_interval_minutes: int = 60,
    neighbors: ArchiveSampleNeighbors | None = None,
) -> str:
    """Record an archived EDDN Powerplay observation. A newer report updates the current state through
    record_pp_observation. Older reports fill history at most once per system and sampling interval.
    """
    row = conn.execute("SELECT pp_observed_at FROM systems WHERE system_address = ?", (obs.system_address,)).fetchone()
    latest = row["pp_observed_at"] if row else None
    forward = not latest or obs.observed_at > latest
    if forward:
        result = record_pp_observation(conn, obs, sample_interval_minutes)
        if result != "confirmed":
            return result
    unchanged = "confirmed" if forward else "known"
    moment = parse_timestamp(obs.observed_at)
    # Stored times have one-second resolution. A sample exactly one interval away
    # is admissible. Another observed power, state or cycle has its own evidence.
    span = max(timedelta(), timedelta(minutes=sample_interval_minutes) - timedelta(seconds=1))
    lower, upper = iso_utc(moment - span), iso_utc(moment + span)
    nearby = conn.execute(
        "SELECT observed_at, (controlling_power IS ? AND powerplay_state IS ?"
        " AND COALESCE(powers, '[]') = ? AND cycle_id = ?) FROM pp_observations"
        " WHERE system_address = ? AND observed_at BETWEEN ? AND ? ORDER BY observed_at",
        (
            obs.controlling_power,
            obs.powerplay_state,
            _json(sorted(obs.powers)),
            obs.cycle_id,
            obs.system_address,
            lower,
            upper,
        ),
    ).fetchall()
    simultaneous = [same for at, same in nearby if at == obs.observed_at]
    if any(simultaneous):
        return unchanged
    if not simultaneous and not (neighbors and neighbors.conflict) and any(same for _, same in nearby):
        # The files can span a return to an earlier state. Their neighboring
        # game-time observations remain evidence even when an ordinary reading
        # did not itself qualify for an hourly sample.
        evidence = [(at, same) for at, same in nearby]
        if neighbors is not None:
            evidence.extend(hint for hint in (neighbors.before, neighbors.after) if hint and lower <= hint[0] <= upper)
        previous = max((at for at, _ in evidence if at < obs.observed_at), default=None)
        stamp = previous or min(at for at, _ in evidence)
        if all(same for at, same in evidence if at == stamp):
            return unchanged
    _insert_pp_row(conn, obs, "archive")
    if forward:
        conn.execute(
            "UPDATE systems SET pp_last_sample_at=? WHERE system_address=?", (obs.observed_at, obs.system_address)
        )
    return "archive"


def tracked_powers(conn: sqlite3.Connection, *, active_only: bool = True) -> list[sqlite3.Row]:
    """Puissances dont la zone est suivie (la tienne d'office, les autres sur confirmation)."""
    query = "SELECT power, origin, active, tracked_since, zone_computed_at, zone_systems FROM tracked_powers"
    if active_only:
        query += " WHERE active = 1"
    return conn.execute(query + " ORDER BY tracked_since").fetchall()


def set_tracked_power(conn: sqlite3.Connection, power: str, origin: str, active: bool, since: str) -> None:
    """Suit (ou ne suit plus) une puissance ; son historique reste en place dans les deux cas."""
    previous = conn.execute("SELECT active FROM tracked_powers WHERE power=?", (power,)).fetchone()
    if previous is not None and bool(previous[0]) != active:
        conn.execute("DELETE FROM archive_zone_replays WHERE power=?", (power,))
        conn.execute("DELETE FROM tracked_zone WHERE power=?", (power,))
        if active:
            conn.execute("UPDATE tracked_powers SET zone_computed_at=NULL, zone_systems=NULL WHERE power=?", (power,))
    conn.execute(
        "INSERT INTO tracked_powers (power, origin, active, tracked_since) VALUES (?, ?, ?, ?)"
        " ON CONFLICT(power) DO UPDATE SET origin = excluded.origin, active = excluded.active,"
        " zone_revision = tracked_powers.zone_revision + (tracked_powers.active <> excluded.active),"
        " tracked_since = CASE WHEN tracked_powers.active = 1 THEN tracked_powers.tracked_since"
        " ELSE excluded.tracked_since END",
        (power, origin, int(active), since),
    )


def replace_tracked_zone(conn: sqlite3.Connection, power: str, zone: Mapping[int, float], computed_at: str) -> None:
    """Zone d'une puissance : ses systèmes (distance 0) et leurs voisins à portée d'acquisition."""
    conn.execute("DELETE FROM tracked_zone WHERE power = ?", (power,))
    apply_zone_changes(
        conn, power, len(zone), (), ((address, round(value, 2)) for address, value in zone.items()), computed_at
    )


def apply_zone_changes(conn, power, size, removed, changed, computed_at):
    """Store only changed memberships after the caller verifies the previous zone revision."""
    conn.executemany(
        "DELETE FROM tracked_zone WHERE power=? AND system_address=?", ((power, address) for address in removed)
    )
    conn.executemany(
        "INSERT INTO tracked_zone (power,system_address,distance_ly) VALUES (?,?,?)"
        " ON CONFLICT(power,system_address) DO UPDATE SET distance_ly=excluded.distance_ly",
        ((power, address, distance) for address, distance in changed),
    )
    conn.execute(
        "UPDATE tracked_powers SET zone_computed_at=?,zone_systems=?,zone_revision=zone_revision+1 WHERE power=?",
        (computed_at, size, power),
    )


def zone_addresses(conn: sqlite3.Connection, powers: Sequence[str]) -> set[int]:
    """Systèmes de la zone de ces puissances, réunies."""
    if not powers:
        return set()
    marks = ", ".join("?" for _ in powers)
    rows = conn.execute(f"SELECT DISTINCT system_address FROM tracked_zone WHERE power IN ({marks})", tuple(powers))
    return {int(row[0]) for row in rows}


def archive_days_done(conn: sqlite3.Connection, power: str) -> set[str]:
    """Journées d'archive déjà rejouées pour cette puissance."""
    return {str(row[0]) for row in conn.execute("SELECT day FROM archive_days WHERE power = ?", (power,))}


def record_archive_day(
    conn: sqlite3.Connection, day: str, power: str, ingested_at: str, messages: int, kept: int
) -> None:
    conn.execute(
        "INSERT INTO archive_days (day, power, ingested_at, messages, kept) VALUES (?, ?, ?, ?, ?)"
        " ON CONFLICT(day, power) DO UPDATE SET ingested_at = excluded.ingested_at,"
        " messages = excluded.messages, kept = excluded.kept",
        (day, power, ingested_at, messages, kept),
    )


def prune_history(conn: sqlite3.Connection, older_than_days: int, now: datetime | None = None) -> int:
    """Retire l'historique des factions et des conflits plus ancien que N jours ; renvoie le nombre de lignes."""
    limit = iso_utc((now or datetime.now(UTC)) - timedelta(days=older_than_days))
    removed = 0
    for table in ("faction_history", "conflict_history"):
        removed += conn.execute(f"DELETE FROM {table} WHERE last_seen_at < ?", (limit,)).rowcount
    conn.execute("DELETE FROM archive_days WHERE day < ?", (limit[:10],))
    return removed


# --- onglet Stratégie : cibles choisies dans la fenêtre ------------------------------------------------------

STRATEGY_TARGET_KINDS = ("squad", "perso", "power")
# cibles système (D157) : d'escadron, partagée dans les messages Discord Powerplay ; perso, jamais partagée
SYSTEM_TARGET_KINDS = ("squad", "perso")


def strategy_targets(conn: sqlite3.Connection, kind: str | None = None) -> list[sqlite3.Row]:
    """Cibles de l'onglet Stratégie (cibles système d'escadron ou perso, puissances ciblées), dans l'ordre où tu les as
    ajoutées.

    Vide sur une base d'avant le schéma 30 ouverte en lecture seule : l'onglet s'y affiche sans cibles."""
    if not _table_exists(conn, "strategy_targets"):
        return []
    query = "SELECT kind, target_key, label, system_address, added_at FROM strategy_targets"
    params: tuple[Any, ...] = ()
    if kind is not None:
        query += " WHERE kind = ?"
        params = (kind,)
    return conn.execute(query + " ORDER BY added_at, label", params).fetchall()


def discord_alert_intents(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Read unresolved automatic alert attempts without webhook tokens."""
    return conn.execute(
        "SELECT attempt_id, channel, webhook_id, kind, alert_key, system_address, label, headline, "
        "level, cycle_id, reason, attempted_at FROM discord_alert_intents "
        "ORDER BY attempted_at, attempt_id, kind, alert_key"
    ).fetchall()


def reserve_discord_alert(
    conn: sqlite3.Connection,
    *,
    attempt_id: str,
    channel: str,
    webhook_id: str,
    kind: str,
    key: str,
    address: int | None,
    label: str,
    headline: str,
    level: int,
    cycle: int | None,
    reason: str,
    attempted_at: str,
) -> None:
    """Reserve one member inside the caller's immediate batch transaction."""
    conn.execute(
        "INSERT INTO discord_alert_intents (attempt_id, channel, webhook_id, kind, alert_key, system_address, "
        "label, headline, level, cycle_id, reason, attempted_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (attempt_id, channel, webhook_id, kind, key, address, label, headline, level, cycle, reason, attempted_at),
    )


def clear_discord_alert_intent(conn: sqlite3.Connection, attempt_id: str) -> int:
    """Clear exactly one resolved batch inside the caller's transaction."""
    return conn.execute("DELETE FROM discord_alert_intents WHERE attempt_id = ?", (attempt_id,)).rowcount


def share_alerts(conn: sqlite3.Connection, kind: str | None = None) -> list[sqlite3.Row]:
    """Alertes Discord suivies (D154), les plus récemment vues d'abord ; vide sur une base d'avant le schéma 32."""
    if not _table_exists(conn, "share_alerts"):
        return []
    query = (
        "SELECT kind, alert_key, system_address, label, headline, level, cycle_id, active, first_seen_at,"
        " last_seen_at, notified_at, cleared_at FROM share_alerts"
    )
    params: tuple[Any, ...] = ()
    if kind is not None:
        query += " WHERE kind = ?"
        params = (kind,)
    return conn.execute(query + " ORDER BY last_seen_at DESC, alert_key", params).fetchall()


def upsert_share_alert(
    conn: sqlite3.Connection,
    kind: str,
    key: str,
    *,
    system_address: int | None,
    label: str,
    headline: str | None,
    seen_at: str,
    level: int | None = None,
    cycle: int | None = None,
) -> None:
    """Alerte vue à ce passage, donc active ; avec `level`, un message vient de partir à ce niveau (et ce cycle)."""
    found = conn.execute("SELECT 1 FROM share_alerts WHERE kind = ? AND alert_key = ?", (kind, key)).fetchone()
    if found is None:
        conn.execute(
            "INSERT INTO share_alerts (kind, alert_key, system_address, label, headline, level, cycle_id, active,"
            " first_seen_at, last_seen_at, notified_at) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)",
            (
                kind,
                key,
                system_address,
                label,
                headline,
                level or 0,
                cycle,
                seen_at,
                seen_at,
                seen_at if level is not None else None,
            ),
        )
        return
    # une alerte éteinte qui revient recommence : sa première vue est celle-ci
    conn.execute(
        "UPDATE share_alerts SET system_address = ?, label = ?, headline = ?, last_seen_at = ?,"
        " first_seen_at = CASE WHEN active = 1 THEN first_seen_at ELSE ? END, active = 1"
        " WHERE kind = ? AND alert_key = ?",
        (system_address, label, headline, seen_at, seen_at, kind, key),
    )
    if level is not None:
        conn.execute(
            "UPDATE share_alerts SET level = ?, cycle_id = ?, notified_at = ? WHERE kind = ? AND alert_key = ?",
            (level, cycle, seen_at, kind, key),
        )


def clear_share_alerts(conn: sqlite3.Connection, kind: str, keep: set[str], cleared_at: str) -> int:
    """Éteint les alertes actives de `kind` qui ne tiennent plus (absentes de `keep`) ; renvoie leur nombre."""
    gone = [
        str(row[0])
        for row in conn.execute("SELECT alert_key FROM share_alerts WHERE kind = ? AND active = 1", (kind,))
        if str(row[0]) not in keep
    ]
    conn.executemany(
        "UPDATE share_alerts SET active = 0, cleared_at = ? WHERE kind = ? AND alert_key = ?",
        [(cleared_at, kind, key) for key in gone],
    )
    return len(gone)


def target_systems(conn: sqlite3.Connection) -> dict[int, str]:
    """Systèmes ciblés et leur sorte (« squad », « perso »)."""
    return {
        int(row["system_address"]): str(row["kind"])
        for row in strategy_targets(conn)
        if row["kind"] in SYSTEM_TARGET_KINDS and row["system_address"] is not None
    }


def set_strategy_target(
    conn: sqlite3.Connection,
    kind: str,
    key: str,
    label: str,
    added_at: str,
    *,
    active: bool = True,
    system_address: int | None = None,
) -> None:
    """Ajoute (ou retire, `active=False`) une cible : un système par son adresse, une puissance par son nom. Un
    système n'a qu'une sorte de cible : le passer en cible d'escadron le retire des cibles perso, et l'inverse."""
    if kind not in STRATEGY_TARGET_KINDS:
        raise ValueError(f"type de cible inconnu : {kind}")
    if not active:
        conn.execute("DELETE FROM strategy_targets WHERE kind = ? AND target_key = ?", (kind, key))
        return
    if kind in SYSTEM_TARGET_KINDS:
        conn.execute(
            "DELETE FROM strategy_targets WHERE kind IN ('squad', 'perso') AND kind != ? AND target_key = ?",
            (kind, key),
        )
    conn.execute(
        "INSERT INTO strategy_targets (kind, target_key, label, system_address, added_at) VALUES (?, ?, ?, ?, ?)"
        " ON CONFLICT(kind, target_key) DO UPDATE SET label = excluded.label,"
        " system_address = excluded.system_address",
        (kind, key, label, system_address, added_at),
    )


def set_station_owner(conn: sqlite3.Connection, market_id: int, faction: str) -> None:
    """Faction d'une station lue d'une source d'appoint (dump galactique) : ne remplace jamais une faction connue."""
    conn.execute(
        "UPDATE stations SET controlling_faction = ? WHERE market_id = ? AND controlling_faction IS NULL",
        (faction, market_id),
    )


def commodity_means(conn: sqlite3.Connection) -> dict[str, int]:
    """Dernier prix moyen galactique connu de chaque marchandise ; vide sur une base pas encore migrée."""
    try:
        return {str(row[0]): int(row[1]) for row in conn.execute("SELECT commodity, mean_price FROM commodity_means")}
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return {}
        raise


# --- phase J : détails de système, état opérationnel des stations --------------------------------------------------


def set_system_security(conn: sqlite3.Connection, address: int, security: str, seen_at: str) -> None:
    """Keep the latest security measurement, including across journal replays."""
    conn.execute(
        "UPDATE systems SET security=?, security_at=? WHERE system_address=? AND (security IS"
        " NULL OR COALESCE(security_at,last_seen_at)<=?)",
        (security, seen_at, address, seen_at),
    )


def set_system_government(conn: sqlite3.Connection, address: int, government: str, seen_at: str) -> None:
    conn.execute(
        "UPDATE systems SET government=?, government_at=? WHERE system_address=? "
        "AND (government IS NULL OR COALESCE(government_at,last_seen_at)<=?)",
        (government, seen_at, address, seen_at),
    )


def set_system_details(
    conn: sqlite3.Connection,
    system_address: int,
    security: str | None,
    allegiance: str | None,
    government: str | None,
    secondary_economy: str | None,
    body_count: int | None,
) -> None:
    """Sécurité, allégeance, gouvernement, économie secondaire et nombre de corps ; une valeur donnée remplace."""
    conn.execute(
        "UPDATE systems SET security = COALESCE(?, security), allegiance = COALESCE(?, allegiance),"
        " government = COALESCE(?, government), secondary_economy = COALESCE(?, secondary_economy),"
        " body_count = COALESCE(?, body_count) WHERE system_address = ?",
        (security, allegiance, government, secondary_economy, body_count, system_address),
    )


def set_station_status(conn: sqlite3.Connection, market_id: int, status: str | None, observed_at: str) -> None:
    """État opérationnel d'une station (Construction, DamagedHuman, UnderRepairs, UnderAttack) ; None = normal."""
    conn.execute(
        "UPDATE stations SET status = ?, status_at = ? WHERE market_id = ? AND (status_at IS NULL OR status_at <= ?)",
        (status, observed_at, market_id, observed_at),
    )


# --- vaisseau : capacité de soute, lue dans le dernier `Loadout` ----------------------------------------------

CARGO_CAPACITY_META_KEY = "ship:cargo_capacity"
SHIP_META_KEY = "ship:type"
TOOLS_META_KEY = "ship:tools"  # outillage de coupe du dernier Loadout


def cargo_capacity(conn: sqlite3.Connection) -> int | None:
    """Capacité de soute du vaisseau courant : méta posée à chaque `Loadout`, sinon le dernier `Loadout` retenu, par son
    horodatage : une relecture des journaux ajoute d'anciens événements aux plus grands numéros (D196)."""
    value = get_meta(conn, CARGO_CAPACITY_META_KEY)
    if value:
        try:
            return int(value)
        except ValueError:
            pass
    row = conn.execute(
        "SELECT payload FROM journal_events WHERE event = 'Loadout' ORDER BY timestamp DESC, event_id DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return None
    try:
        capacity = json.loads(row[0]).get("CargoCapacity")
    except (ValueError, AttributeError):
        return None
    return int(capacity) if isinstance(capacity, int) and not isinstance(capacity, bool) else None


MINING_CAPACITY_META_KEY = "ui:mining_capacity"


@dataclass(frozen=True, slots=True)
class Ship:
    """Un vaisseau tel que le décrit un `Loadout` : sa clé (« lakonminer »), son numéro, son nom tel que le client
    l'écrit (« Type-11 Prospector », `Ship_Localised` du chargement ; sans lui, celui de `catalog.SHIP_NAMES`, jamais la
    clé brute du journal), sa soute, son outillage de coupe (`catalog.mining_tool_signature`) et l'instant du
    `Loadout`."""

    key: str
    ship_id: int | None
    name: str
    capacity: int | None
    tools: str
    at: str


@dataclass(frozen=True, slots=True)
class Fleet:
    """Ships used in evaluation, read once for a ranking.

    Use the most recent loadout for the current ship and the latest equipped mining loadout for mining.
    For transport, prefer the last delivery ship with a hold, then the current ship, then the last ship with a hold.
    """

    current: Ship | None = None
    mining: Ship | None = None
    transport: Ship | None = None
    transport_rule: str = ""


# l'outillage d'un `Loadout`, lu par SQLite : un `Loadout` porte des dizaines de modules qu'il ne faut pas décoder un à
# un en Python
_LOADOUT_FIELDS = (
    "SELECT timestamp, event_id, json_extract(payload, '$.Ship') AS ship, json_extract(payload, '$.ShipID') AS ship_id,"
    " json_extract(payload, '$.CargoCapacity') AS capacity,"
)
_LOADOUT_FROM = " FROM journal_events WHERE event = 'Loadout'"
_LOADOUT_ORDER = " ORDER BY timestamp DESC, event_id DESC"
_LOADOUT_SELECT = (
    _LOADOUT_FIELDS
    + " (SELECT group_concat(json_extract(m.value, '$.Item'), ' ') FROM json_each(payload, '$.Modules') AS m) AS items"
    + _LOADOUT_FROM
)
_LOADOUT_HISTORY = (
    _LOADOUT_FIELDS + " CAST(payload AS BLOB) AS raw, typeof(payload) AS storage,"
    " EXISTS(SELECT 1 FROM json_each(payload, '$.Modules') AS m WHERE m.type != 'object') AS nonobjects" + _LOADOUT_FROM
)


@contextmanager
def fleet_read_snapshot(reader: sqlite3.Connection) -> Iterator[None]:
    """Read the names, loadouts and delivery from one snapshot without reserving the writer."""
    if reader.in_transaction:
        yield
        return
    reader.execute("SAVEPOINT fleet_read")
    try:
        yield
    finally:
        reader.execute("RELEASE fleet_read")


def _loadout_identity(row: sqlite3.Row) -> int | str | None:
    key = str(row["ship"] or "").lower()
    if not key:
        return None
    return row["ship_id"] if type(row["ship_id"]) is int else key


def _needs_native_items(row: sqlite3.Row) -> bool:
    # Preserve SQLite's item extraction and text decoding for unusual historical payloads.
    if row["nonobjects"] or row["storage"] != "text":
        return True
    raw = row["raw"]
    if b"\\" in raw or b"\0" in raw:
        return True
    if not raw.isascii():
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            return True
    return False


def _fleet_loadouts(
    conn: sqlite3.Connection, names: Mapping[str, str], latest: Mapping[int | str, Ship]
) -> Iterator[tuple[str, int | str, Ship | None]]:
    """Yield each flown identity and the equipment still needed for fleet selection."""
    with closing(conn.execute(_LOADOUT_SELECT + _LOADOUT_ORDER)) as cursor:
        for row in cursor:
            identity = _loadout_identity(row)
            if identity is None:
                continue
            ship = _ship(row, names)
            assert ship is not None
            yield str(row["timestamp"]), identity, ship
            if ship.tools:
                last = row["timestamp"], row["event_id"]
                break
        else:
            return
    # Older rows establish the ship flown at a delivery. Only a previously unseen hull needs its equipment.
    history = _LOADOUT_HISTORY + " AND (timestamp, event_id) < (?, ?)" + _LOADOUT_ORDER
    for row in conn.execute(history, last):
        identity = _loadout_identity(row)
        first_for_hull = identity is not None and identity not in latest
        ship = None
        if first_for_hull or _needs_native_items(row):
            full = conn.execute(_LOADOUT_SELECT + " AND event_id = ?", (row["event_id"],)).fetchone()
            if first_for_hull:
                ship = _ship(full, names)
        if identity is not None:
            yield str(row["timestamp"]), identity, ship


def _ship(row: sqlite3.Row, names: Mapping[str, str]) -> Ship | None:
    key = str(row["ship"] or "").lower()
    if not key:
        return None
    capacity = row["capacity"]
    ship_id = row["ship_id"]
    return Ship(
        key=key,
        ship_id=int(ship_id) if isinstance(ship_id, int) and not isinstance(ship_id, bool) else None,
        name=names.get(key) or ship_name(key) or key,
        capacity=int(capacity) if isinstance(capacity, int) and not isinstance(capacity, bool) else None,
        tools=mining_tool_signature(str(row["items"] or "").split()),
        at=str(row["timestamp"]),
    )


def fleet(conn: sqlite3.Connection) -> Fleet:
    """Le vaisseau courant, le dernier vaisseau de minage et celui du transport (voir `Fleet`), d'après tes journaux."""
    with fleet_read_snapshot(conn):
        if history := fleet_history.for_reader(conn):
            return history.legacy(conn, _read_fleet)
        return _read_fleet(conn)


def _read_fleet(conn: sqlite3.Connection) -> Fleet:
    names: dict[str, str] = {}
    for key, local in conn.execute(
        "SELECT COALESCE(json_extract(payload, '$.Ship'), json_extract(payload, '$.ShipType')),"
        " COALESCE(json_extract(payload, '$.Ship_Localised'), json_extract(payload, '$.ShipType_Localised'))"
        " FROM journal_events WHERE event IN ('LoadGame', 'ShipyardSwap', 'ShipyardBuy') ORDER BY timestamp, event_id"
    ):
        if not isinstance(key, str) or not key:
            continue
        if isinstance(local, str) and local and not local.startswith("$"):
            names[key.lower()] = local  # le nom du client, quand il l'écrit (« Type-11 Prospector »)
    current: Ship | None = None
    mining: Ship | None = None
    history: list[tuple[str, int | str]] = []
    latest: dict[int | str, Ship] = {}
    for at, identity, ship in _fleet_loadouts(conn, names, latest):
        history.append((at, identity))
        if ship is not None:
            if current is None:
                current = ship
            latest.setdefault(identity, ship)
            if mining is None and ship.tools:
                mining = ship
    if current is None:
        return Fleet()
    transport: Ship | None = None
    rule = ""
    deliveries = conn.execute(
        "SELECT timestamp, CASE WHEN json_valid(payload) THEN json_extract(payload,'$.Type') END"
        " FROM journal_events WHERE event='PowerplayDeliver' ORDER BY timestamp DESC"
    )
    delivered = next((row for row in deliveries if not power_goods.delivery_symbol(row[1])), None)
    before_key = next((key for at, key in history if at <= str(delivered[0])), None) if delivered else None
    if before_key is not None:
        found = latest.get(before_key)
        if found is not None and found.capacity:
            transport, rule = found, "delivery"
    if transport is None and current.capacity:
        transport, rule = current, "current"
    if transport is None:
        transport = next((ship for ship in latest.values() if ship.capacity), None)
        rule = "hold" if transport is not None else ""
    return Fleet(current=current, mining=mining, transport=transport, transport_rule=rule)


# Escadron : nom, faction mineure soutenue, avantage principal, avantage de faction, date du choix.
SQUADRON_META_KEYS = {
    "name": "squadron:name",
    "faction": "squadron:faction",
    "principal": "squadron:principal",
    "faction_advantage": "squadron:faction_advantage",
    "changed_at": "squadron:changed_at",
    # relevés dans tes journaux : identifiant, date d'entrée (plancher des avantages) et origine du nom
    "id": "squadron:id",
    "joined_at": "squadron:joined_at",
    "source": "squadron:source",
}


ACTIVITIES_META_KEY = "ui:activities"
MINING_METHODS_META_KEY = "ui:mining_methods"


def parse_activities(raw: str | None, default: frozenset[str]) -> frozenset[str]:
    """Parse the existing comma-separated preference without changing empty choices."""
    if raw is None:
        return default
    keys = frozenset(part for part in raw.split(",") if part)
    return keys or frozenset()


def chosen_activities(conn: sqlite3.Connection, default: frozenset[str]) -> frozenset[str]:
    """Activités cochées dans la fenêtre ; celles par défaut tant que rien n'est choisi."""
    return parse_activities(get_meta(conn, ACTIVITIES_META_KEY), default)


def set_chosen_activities(conn: sqlite3.Connection, activities: Iterable[str]) -> None:
    """Mémorise les activités cochées, dans l'ordre alphabétique."""
    set_meta(conn, ACTIVITIES_META_KEY, ",".join(sorted({str(a) for a in activities if a})))


def set_mining_methods(conn: sqlite3.Connection, methods: Iterable[str]) -> None:
    """Persist methods in their existing canonical order inside the caller's transaction."""
    chosen = frozenset(methods)
    set_meta(conn, MINING_METHODS_META_KEY, ",".join(method for method in METHODS if method in chosen))


# L'historique des avantages d'escadron (2 octobre 2026) : une période par changement saisi, chacune avec ses
# avantages, sa faction et sa date (`rules.SquadronPeriod`), en JSON. Hors de `SQUADRON_META_KEYS` : quitter l'escadron
# efface la configuration du moment, jamais le passé (`close_squadron_period`). Les gains passés se jugent sur la
# période qui valait alors (`GameRules.merit_advantage`).
SQUADRON_HISTORY_META_KEY = "squadron:history"
SQUADRON_ABSENT_META_KEY = "squadron:declared_absent_at"
SQUADRON_MEMBERSHIP_AT_META_KEY = "squadron:membership_at"
SQUADRON_STARTUP_META_KEY = "squadron:last_startup_at"
_SQUADRON_SWITCH_META_KEY = "squadron:observed_switch_at"
SQUADRON_PREVIOUS_META_KEY = "squadron:previous_membership"


def squadron_state(conn: sqlite3.Connection) -> dict[str, str]:
    """Escadron : nom et date d'entrée relevés dans tes journaux, faction et avantages déclarés dans la
    fenêtre, date depuis laquelle ces avantages valent ; `history`, l'historique des périodes (JSON, vide sans
    historique : la configuration du moment vaut alors depuis ton entrée)."""
    keys = {**SQUADRON_META_KEYS, SQUADRON_HISTORY_KEY: SQUADRON_HISTORY_META_KEY}
    stored = dict(
        conn.execute(
            f"SELECT key,value FROM meta WHERE key IN ({','.join('?' for _ in range(len(keys) + 1))})",
            (*keys.values(), SQUADRON_ABSENT_META_KEY),
        )
    )
    state = {key: stored.get(meta) or "" for key, meta in keys.items()}
    if absent := stored.get(SQUADRON_ABSENT_META_KEY):
        state["declared_absent_at"] = absent
    return state


def _membership_stamp(moment: datetime) -> str:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("Squadron membership requires a dated UTC instant")
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _membership_time(value: str | None) -> datetime | None:
    if isinstance(value, str) and value:
        try:
            return parse_timestamp(value)
        except (ValueError, OverflowError):
            pass
    return None


def _membership_boundary(
    conn: sqlite3.Connection, current: Mapping[str, str], *, include_startup: bool = True
) -> datetime | None:
    dates = (
        _membership_time(get_meta(conn, SQUADRON_MEMBERSHIP_AT_META_KEY)),
        _membership_time(current.get("declared_absent_at")),
        _membership_time(current.get("joined_at")),
        _membership_time(get_meta(conn, SQUADRON_STARTUP_META_KEY)) if include_startup else None,
    )
    return max((date for date in dates if date is not None), default=None)


def declare_no_squadron(conn: sqlite3.Connection, now: datetime) -> None:
    """Record a private choice in the caller's write transaction, preserving earlier earnings."""
    stamp = _membership_stamp(now)
    current = squadron_state(conn)
    latest = _membership_boundary(conn, current)
    if current.get("declared_absent_at") or latest and latest > now:
        return
    remembered = {key: current[key] for key in ("id", "name", *SQUADRON_CHANGE_KEYS)}
    periods = squadron_periods(current)
    if periods:
        active = squadron_at(current, now)
        remembered.update({key: getattr(active, key, "") for key in SQUADRON_CHANGE_KEYS})
    if remembered["id"] or remembered["name"].strip():
        set_meta(conn, SQUADRON_PREVIOUS_META_KEY, json.dumps(remembered, ensure_ascii=False))
    else:
        delete_meta(conn, SQUADRON_PREVIOUS_META_KEY)
    if periods:
        record_squadron_period(conn, stamp, "", "", "")
    set_squadron_state(conn, dict.fromkeys(SQUADRON_META_KEYS, ""))
    delete_meta(conn, _SQUADRON_SWITCH_META_KEY)
    set_meta(conn, SQUADRON_ABSENT_META_KEY, stamp)
    set_meta(conn, SQUADRON_MEMBERSHIP_AT_META_KEY, stamp)


def clear_declared_squadron_absence(conn: sqlite3.Connection, now: datetime) -> None:
    """Withdraw the declaration without claiming a membership or restoring old perks."""
    stamp = _membership_stamp(now)
    current = squadron_state(conn)
    latest = _membership_boundary(conn, current)
    if not current.get("declared_absent_at") or latest and now < latest:
        return
    delete_meta(conn, SQUADRON_ABSENT_META_KEY)
    delete_meta(conn, SQUADRON_PREVIOUS_META_KEY)
    set_meta(conn, SQUADRON_MEMBERSHIP_AT_META_KEY, stamp)


def _same_squadron(previous: Mapping[str, str], name: str, identifier: str) -> bool:
    if previous.get("id") and identifier:
        return previous["id"].strip().lstrip("0") == identifier
    return bool(name.strip() and name.strip().casefold() == previous.get("name", "").strip().casefold())


def _previous_squadron_perks(conn: sqlite3.Connection, name: str, identifier: str) -> dict[str, str]:
    raw = get_meta(conn, SQUADRON_PREVIOUS_META_KEY)
    if not raw:
        return {}
    try:
        previous = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return {}
    keys = ("id", "name", *SQUADRON_CHANGE_KEYS)
    if not isinstance(previous, dict) or any(type(previous.get(key)) is not str for key in keys):
        return {}
    return {key: previous[key] for key in SQUADRON_CHANGE_KEYS} if _same_squadron(previous, name, identifier) else {}


def observe_squadron_membership(
    conn: sqlite3.Connection, event: str, when: datetime, name: str, identifier: str
) -> None:
    """Apply a dated local journal fact against the current membership inside the writer."""
    stamp = _membership_stamp(when)
    current = squadron_state(conn)
    latest = _membership_boundary(conn, current, include_startup=False)
    ended = event == "ended"
    if latest and (when < latest or when == latest and not ended):
        return
    startup = _membership_time(get_meta(conn, SQUADRON_STARTUP_META_KEY))
    same = _same_squadron(current, name, identifier)
    if startup and when <= startup and event != "ended":
        # A matching join can supply the date without replacing a later name or ID.
        if event != "joined" or not same or current.get("declared_absent_at"):
            return
        if (switched := _membership_time(get_meta(conn, _SQUADRON_SWITCH_META_KEY))) and when < switched:
            close_squadron_period(conn, stamp, observed_switch=switched)
        values = {"joined_at": stamp}
        if identifier and not current["id"]:
            values["id"] = identifier
        set_squadron_state(conn, values)
        set_meta(conn, SQUADRON_MEMBERSHIP_AT_META_KEY, stamp)
        delete_meta(conn, _SQUADRON_SWITCH_META_KEY)
        return
    if ended:
        if startup and when < startup:
            return
        if (
            (when == latest or when == startup)
            and current["name"]
            and (name.strip() or identifier and current["id"])
            and not same
        ):
            return
        close_squadron_period(conn, stamp)
        set_squadron_state(conn, dict.fromkeys(SQUADRON_META_KEYS, ""))
        delete_meta(conn, _SQUADRON_SWITCH_META_KEY)
        set_meta(conn, SQUADRON_MEMBERSHIP_AT_META_KEY, stamp)
        return
    if event not in {"joined", "startup"} or not name.strip():
        return
    absent = current.get("declared_absent_at")
    if absent and (event != "joined" or latest is None):
        return
    values = {"name": name, "source": "journal"}
    if identifier:
        values["id"] = identifier
    if current["name"] and not same:
        # A different affiliation is observed. Startup supplies no joining date
        # or advantages for the new squadron, even when its displayed name matches.
        close_squadron_period(conn, stamp)
        set_squadron_state(conn, dict.fromkeys(SQUADRON_META_KEYS, ""))
        if event == "startup":
            set_meta(conn, _SQUADRON_SWITCH_META_KEY, stamp)
            if (floor := _membership_boundary(conn, current)) is not None:
                set_meta(conn, SQUADRON_MEMBERSHIP_AT_META_KEY, _membership_stamp(floor))
    if event == "startup":
        set_meta(conn, SQUADRON_STARTUP_META_KEY, stamp)
    if event == "joined":
        if absent:
            perks = _previous_squadron_perks(conn, name, identifier)
            if any(perks.values()):
                record_squadron_period(conn, stamp, **perks)
                values.update(perks, changed_at=stamp)
            delete_meta(conn, SQUADRON_ABSENT_META_KEY)
            delete_meta(conn, SQUADRON_PREVIOUS_META_KEY)
        values["joined_at"] = stamp
        delete_meta(conn, _SQUADRON_SWITCH_META_KEY)
        set_meta(conn, SQUADRON_MEMBERSHIP_AT_META_KEY, stamp)
    set_squadron_state(conn, values)


def set_squadron_state(conn: sqlite3.Connection, values: Mapping[str, str]) -> None:
    """Écrit les champs fournis de l'escadron ; les autres restent en place. L'historique ne s'écrit pas ici
    (`record_squadron_period`)."""
    for key, value in values.items():
        meta = SQUADRON_META_KEYS.get(key)
        if meta is not None:
            set_meta(conn, meta, str(value or ""))


def apply_squadron_change(conn: sqlite3.Connection, plan: SquadronChange) -> None:
    """Apply the shared plan inside the caller's already-owned transaction."""
    current = squadron_state(conn)
    if current.get("declared_absent_at"):
        return
    payload, merged = dict(plan.payload), dict(plan.merged)
    # A settings writer may have queued the plan before a journal event admitted
    # another membership. Do not apply that plan to the newly joined squadron.
    if any(key not in payload and merged.get(key, "") != current[key] for key in ("id", "joined_at")):
        return
    if plan.changed and plan.since:
        record_squadron_period(
            conn,
            plan.since,
            merged.get("principal", ""),
            merged.get("faction_advantage", ""),
            merged.get("faction", ""),
        )
    elif plan.redate:
        redate_squadron_period(conn, plan.since)
    set_squadron_state(conn, payload)


def squadron_change_warning(
    conn: sqlite3.Connection, current: Mapping[str, str], plan: SquadronChange, rules: GameRules
) -> tuple[str, str] | None:
    """Return the existing contradictory-sale facts without composing interface prose."""
    if not plan.since:
        return None
    rows = conn.execute(
        "SELECT s.sold_at, s.station_name, s.merits, s.expected_merits, y.controlling_faction FROM sales s"
        " LEFT JOIN systems y ON y.system_address = s.system_address WHERE s.sold_at >= ?"
        " AND s.merits IS NOT NULL AND s.expected_merits IS NOT NULL ORDER BY s.sold_at",
        (plan.since,),
    ).fetchall()
    if not rows:
        return None
    merged = dict(plan.merged)
    history = squadron_history_with(
        current,
        plan.since,
        str(merged.get("principal") or ""),
        str(merged.get("faction_advantage") or ""),
        str(merged.get("faction") or ""),
    )
    after = {**merged, SQUADRON_HISTORY_KEY: json.dumps(history, ensure_ascii=False, sort_keys=True)}
    for row in rows:
        faction = row["controlling_faction"]
        old = rules.merit_advantage(current, row["sold_at"], system_faction=faction)
        new = rules.merit_advantage(after, row["sold_at"], system_faction=faction)
        if abs(old - new) < 1e-9 or abs(float(row["merits"]) - float(row["expected_merits"])) > 1.0:
            continue
        return str(row["sold_at"]), str(row["station_name"] or "?")
    return None


def record_squadron_period(
    conn: sqlite3.Connection, since: str, principal: str, faction_advantage: str, faction: str
) -> None:
    """Ajoute à l'historique une période d'avantages qui commence à `since` (horodatage ISO UTC) : elle remplace les
    périodes qui commençaient à partir de là, les précédentes ne bougent pas (`rules.squadron_history_with`). Sans
    historique, la configuration d'avant y entre d'abord, depuis ton entrée : rien de ce qui précède ne change."""
    history = squadron_history_with(squadron_state(conn), since, principal, faction_advantage, faction)
    set_meta(conn, SQUADRON_HISTORY_META_KEY, json.dumps(history, ensure_ascii=False, sort_keys=True))


def redate_squadron_period(conn: sqlite3.Connection, since: str) -> None:
    """Fait commencer la période en cours à `since` (tu as corrigé sa date, mêmes avantages) : les périodes qui
    commençaient à partir de là disparaissent, celles d'avant ne bougent pas. Sans aucune période, rien à corriger."""
    periods = squadron_periods(squadron_state(conn))
    if not periods:
        return
    last = periods[-1]
    start = parse_timestamp(since)
    kept = [p for p in periods[:-1] if parse_timestamp(p.since) < start]
    kept.append(SquadronPeriod(since, last.principal, last.faction_advantage, last.faction))
    history = [
        {"since": p.since, "principal": p.principal, "faction_advantage": p.faction_advantage, "faction": p.faction}
        for p in kept
    ]
    set_meta(conn, SQUADRON_HISTORY_META_KEY, json.dumps(history, ensure_ascii=False, sort_keys=True))


def close_squadron_period(conn: sqlite3.Connection, since: str, *, observed_switch: datetime | None = None) -> None:
    """Ferme à `since` la période qui court alors (tu as quitté l'escadron, en as été exclu, ou il est dissous) : une
    période sans avantage s'y ouvre, les gains d'avant gardent les leurs, et les périodes saisies après ne bougent pas
    (un escadron rejoint plus tard, ses avantages). Idempotente : un rejeu des journaux la réécrit à la même date. Sans
    aucune période connue, rien à fermer."""
    periods = squadron_periods(squadron_state(conn))
    start = parse_timestamp(since)
    active = next((p for p in reversed(periods) if parse_timestamp(p.since) <= start), None)
    if not periods or (
        observed_switch is None and not (active and (active.principal or active.faction_advantage or active.faction))
    ):
        return
    # An earlier join discovered on replay moves a previously observed switch back. Perks entered for the
    # former team before that observation cannot apply to the new team, but changes from the observation onward can.
    closed = [
        p
        for p in periods
        if (at := parse_timestamp(p.since)) != start and not (observed_switch and start < at < observed_switch)
    ]
    closed.append(SquadronPeriod(since))
    closed.sort(key=lambda p: parse_timestamp(p.since))
    history = [
        {"since": p.since, "principal": p.principal, "faction_advantage": p.faction_advantage, "faction": p.faction}
        for p in closed
    ]
    set_meta(conn, SQUADRON_HISTORY_META_KEY, json.dumps(history, ensure_ascii=False, sort_keys=True))


def mining_capacity(conn: sqlite3.Connection, ships: Fleet | None = None) -> tuple[int | None, str]:
    """Return the cargo capacity used for mining estimates and its source. Prefer an explicit setting, then the
    last mining ship, then the current ship. Preserve an explicit override when it differs from the recorded
    ship. In ring mining the demand cap applies only when configured. Surface mining uses the hold to amortize
    setup and travel over a Rhino cycle.
    """
    value = get_meta(conn, MINING_CAPACITY_META_KEY)
    if value:
        try:
            chosen = int(value)
        except ValueError:
            chosen = 0
        if chosen > 0:
            return chosen, "réglage"
    miner = (ships if ships is not None else fleet(conn)).mining
    if miner is not None and miner.capacity:
        return miner.capacity, "minage"
    return cargo_capacity(conn), "vaisseau"


# --- Powerplay : engagement, rang et mérites lus dans l'événement `Powerplay` -------------------------------------

PLEDGED_AT_META_KEY = "powerplay:pledged_at"
POWERPLAY_RANK_META_KEY = "powerplay:rank"
POWERPLAY_MERITS_META_KEY = "powerplay:merits"


def own_sales_since(
    conn: sqlite3.Connection, market_ids: Sequence[int], since: str
) -> dict[tuple[int, str], list[tuple[str, int]]]:
    """Tes ventes depuis `since` par (marché, marchandise) : (date, tonnes) ; à retrancher des demandes
    relevées avant elles."""
    if not market_ids:
        return {}
    placeholders = ", ".join("?" for _ in market_ids)
    out: dict[tuple[int, str], list[tuple[str, int]]] = {}
    for row in conn.execute(
        f"SELECT market_id, commodity, sold_at, tons FROM sales WHERE market_id IN ({placeholders}) AND sold_at >= ?",
        (*market_ids, since),
    ):
        out.setdefault((int(row[0]), str(row[1])), []).append((str(row[2]), int(row[3] or 0)))
    return out
