# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Source revisions for reusing a destination calculation across SQLite snapshots."""

import sqlite3

_TABLE = (
    "CREATE TABLE ranking_input_changes (domain TEXT NOT NULL, owner INTEGER NOT NULL,"
    " revision INTEGER PRIMARY KEY, UNIQUE(domain,owner))"
)
_MAX_REVISION = 2**63 - 1

# A local revision also invalidates destinations using the system as an external source.
# The reader independently compares territory, prices, personal calibrations and other shared facts.
_SYSTEM_TABLES = (
    "systems pp_observations signal_sightings ring_signals body_rings bodies system_factions"
    " faction_history conflict_history superseded_faction_presences current_faction_state_evidence"
    " system_faction_rosters partial_faction_reports"
).split()
_PORT_TABLES = ("market_observations", "markets", "stations", "station_owner_changes")
_SHARED_TABLES = (
    "journal_events journal_files site_catalog system_visits mining_sessions sales community_goals"
    " system_penalties res_notes donations bounties handins system_focus penalty_readings"
    " ground_samples ground_spots ground_deposits ground_sorties ground_letters"
    " ground_sortie_resumptions strategy_targets"
).split()

# Candidate inputs are pinned to this migration's schema. Ordinary ingestion also updates
# timestamps and collection cursors that none of the ranking calculations read.
_UPDATE_FIELDS = {
    "systems": (
        "system_address name x y z controlling_power powerplay_state powers conflict_progress pp_observed_at"
        " population controlling_faction faction_state faction_states economy faction_state_at"
        " security allegiance government secondary_economy body_count faction_pending_states"
    ),
    "markets": "market_id is_carrier",
    "journal_files": "file_id file_name game_version commander_scope",
}

# These tables have both a rowid and a different ranking owner. All other unique keys on
# them include that owner. SQLite can silently evict a rowid conflict under OR REPLACE.
_ROWID_COLLISIONS = {
    "market_observations",
    "pp_observations",
    "signal_sightings",
    "ring_signals",
    "body_rings",
    "bodies",
    "system_factions",
    "faction_history",
    "conflict_history",
    "superseded_faction_presences",
}


def _record(domain, owner, source=""):
    # SQLite assigns max(rowid)+1 before resolving the owner conflict. Moving the old
    # row to that revision leaves one row per owner and an indexed transaction cursor.
    # Retain the maximum forever if SQLite ever exhausts its sequential rowids.
    return (
        f"INSERT INTO ranking_input_changes(domain,owner) SELECT '{domain}',{owner} {source}"
        " ON CONFLICT(domain,owner) DO UPDATE SET revision=max(revision,excluded.revision);"
    )


def _trigger(table, name, event, condition, body):
    name = f"ranking_inputs_{table}_{name}"
    when = f" WHEN {condition}" if condition else ""
    return name, f"CREATE TRIGGER {name} {event} ON {table}{when} BEGIN {body} END"


def _triggers():
    for table in (*_SYSTEM_TABLES, *_PORT_TABLES, *_SHARED_TABLES):
        if table in _SYSTEM_TABLES:
            domain, column = "system", "system_address"
        elif table in _PORT_TABLES:
            domain, column = "port", "market_id"
        else:
            domain, column = "shared", None
        before = f"OLD.{column}" if column else "0"
        after = f"NEW.{column}" if column else "0"
        updates = _UPDATE_FIELDS.get(table, "").split()
        changed = " OR ".join(f"OLD.{key} IS NOT NEW.{key}" for key in updates)
        yield _trigger(table, "insert", "AFTER INSERT", "", _record(domain, after))
        yield _trigger(table, "delete", "AFTER DELETE", "", _record(domain, before))
        update = _record(domain, after)
        if column:
            update += _record(domain, before, f"WHERE {before} IS NOT {after}")
        yield _trigger(table, "update", "AFTER UPDATE", changed, update)
        if table in _ROWID_COLLISIONS:
            displaced = _record(domain, column, f"FROM {table} WHERE rowid=NEW.rowid AND {column} IS NOT {after}")
            yield _trigger(table, "replace_insert", "BEFORE INSERT", "", displaced)
            yield _trigger(table, "replace_update", "BEFORE UPDATE", "OLD.rowid IS NOT NEW.rowid", displaced)

    # After an ordinary move or REPLACE, joining a market ID to stations only finds its latest
    # address. Preserve both systems even when the previous row was never touched since migration.
    for event in ("INSERT", "UPDATE"):
        displaced = _record(
            "system",
            "system_address",
            "FROM stations WHERE market_id=NEW.market_id AND system_address IS NOT NULL"
            " AND system_address IS NOT NEW.system_address",
        )
        when = "" if event == "INSERT" else "OLD.market_id IS NOT NEW.market_id"
        yield _trigger("stations", f"displaced_{event.lower()}", f"BEFORE {event}", when, displaced)
    yield _trigger(
        "stations",
        "old_address",
        "AFTER UPDATE",
        "OLD.system_address IS NOT NEW.system_address",
        _record("system", "OLD.system_address", "WHERE OLD.system_address IS NOT NULL")
        + _record("system", "NEW.system_address", "WHERE NEW.system_address IS NOT NULL"),
    )
    yield _trigger(
        "stations",
        "removed_address",
        "AFTER DELETE",
        "OLD.system_address IS NOT NULL",
        _record("system", "OLD.system_address"),
    )


_SCHEMA = {"ranking_input_changes": _TABLE, **dict(_triggers())}


def install(conn: sqlite3.Connection) -> None:
    """Install the revision table and triggers in the caller's migration transaction."""
    for sql in _SCHEMA.values():
        conn.execute(sql.replace(" ranking_input", " IF NOT EXISTS ranking_input", 1))


def available(conn: sqlite3.Connection) -> bool:
    """Require the original revision schema and an unshadowed reader before accepting reuse."""
    try:
        temporary = conn.execute(
            "SELECT 1 FROM sqlite_temp_master WHERE type IN ('table','view','trigger') LIMIT 1"
        ).fetchone()
        if temporary is not None:
            return False
        actual = dict(
            conn.execute(
                "SELECT name,sql FROM main.sqlite_master"
                " WHERE name='ranking_input_changes' OR name GLOB 'ranking_inputs_*'"
            )
        )
        return (
            actual == _SCHEMA
            and conn.execute("SELECT 1 FROM main.ranking_input_changes WHERE revision=?", (_MAX_REVISION,)).fetchone()
            is None
        )
    except sqlite3.Error:
        return False
