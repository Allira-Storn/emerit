# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Ranking source coverage for collection, historical corrections and SQLite replacement."""

import pytest

from emerit.records import MarketItem
from emerit.storage import ranking_revisions, repo


def revisions(conn, domain):
    return dict(conn.execute("SELECT owner,revision FROM ranking_input_changes WHERE domain=?", (domain,)))


def station(conn, market, address):
    conn.execute(
        "INSERT OR REPLACE INTO stations(market_id,system_address,first_seen_at,last_seen_at,last_source)"
        " VALUES(?,?,'2026-01-01','2026-01-01','synthetic')",
        (market, address),
    )


def quote(conn, obs, market):
    conn.execute(
        "INSERT OR REPLACE INTO market_observations(obs_id,market_id,commodity,observed_at,last_confirmed_at,"
        "source,change_kind) VALUES(?,?,'platinum','2026-01-01','2026-01-01','synthetic','first')",
        (obs, market),
    )


def test_ordinary_market_collection_preserves_other_sources(conn):
    repo.upsert_system(conn, 11, "Synthetic", 1, 2, 3, "2026-01-01")
    repo.upsert_market(conn, 101, "Synthetic", "Port", False, "2026-01-01", "eddn")
    shared, systems, ports = (revisions(conn, key) for key in ("shared", "system", "port"))
    repo.upsert_system(conn, 11, "Synthetic", 1, 2, 3, "2026-01-02")
    repo.upsert_market(conn, 101, "Synthetic", "Port", False, "2026-01-02", "eddn")
    assert revisions(conn, "system") == systems
    assert revisions(conn, "port") == ports
    repo.record_market_observations(
        conn, 101, "2026-01-02", None, "eddn", [MarketItem("platinum", 200000, 0, 100, 0)], None
    )
    assert revisions(conn, "port")[101] != ports[101]
    assert revisions(conn, "shared") == shared


def test_collecting_faction_details_for_strategy_does_not_invalidate_destinations(conn):
    before = revisions(conn, "shared")
    conn.execute(
        "INSERT INTO factions(name,government,observed_at,source) VALUES('Synthetic','Corporate','2026-01-02','eddn')"
    )
    assert revisions(conn, "shared") == before


@pytest.mark.parametrize("operation", ["move", "replace", "delete"])
def test_station_old_address_survives_without_deletion_triggers(conn, operation):
    conn.execute("PRAGMA recursive_triggers=OFF")
    station(conn, 5, 33)
    ports = revisions(conn, "port")
    if operation == "replace":
        station(conn, 5, 44)
    elif operation == "move":
        conn.execute("UPDATE stations SET system_address=44 WHERE market_id=5")
    else:
        conn.execute("DELETE FROM stations WHERE market_id=5")
    assert 33 in revisions(conn, "system")
    assert revisions(conn, "port")[5] != ports[5]
    if operation != "delete":
        assert conn.execute("SELECT system_address FROM stations WHERE market_id=5").fetchone()[0] == 44


@pytest.mark.parametrize("operation", ["insert", "update"])
def test_replace_conflict_keeps_previous_quote_owner(conn, operation):
    conn.execute("PRAGMA recursive_triggers=OFF")
    quote(conn, 71, 5)
    before = revisions(conn, "port")[5]
    if operation == "insert":
        quote(conn, 71, 10)
    else:
        quote(conn, 72, 10)
        conn.execute("UPDATE OR REPLACE market_observations SET obs_id=71 WHERE obs_id=72")
    assert revisions(conn, "port")[5] != before
    assert 10 in revisions(conn, "port")


def test_geology_and_commander_file_version_have_distinct_scopes(conn):
    conn.execute(
        "INSERT INTO body_rings(system_address,body_id,rings,observed_at,source)"
        " VALUES(33,2,'[]','2026-01-01','synthetic')"
    )
    before = revisions(conn, "system")
    conn.execute("UPDATE body_rings SET system_address=44 WHERE system_address=33")
    after = revisions(conn, "system")
    assert after[33] != before[33] and 44 in after
    conn.execute(
        "INSERT INTO journal_files(file_name,first_seen_at,game_version) VALUES('Synthetic','2026-01-01','4.4')"
    )
    before = revisions(conn, "shared")
    conn.execute("UPDATE journal_files SET offset_bytes=1")
    assert revisions(conn, "shared") == before
    conn.execute("UPDATE journal_files SET game_version='4.5'")
    assert revisions(conn, "shared") != before


def test_revisions_rollback_with_source_data(conn):
    conn.execute("SAVEPOINT change")
    quote(conn, 71, 5)
    assert 5 in revisions(conn, "port")
    conn.execute("ROLLBACK TO change")
    conn.execute("RELEASE change")
    assert 5 not in revisions(conn, "port")


def test_changed_owners_can_be_read_from_a_single_indexed_watermark(conn):
    quote(conn, 71, 5)
    first = revisions(conn, "port")[5]
    quote(conn, 72, 10)
    quote(conn, 73, 10)
    second = revisions(conn, "port")[10]
    station(conn, 11, 33)
    quote(conn, 74, 5)
    rows = conn.execute(
        "SELECT domain,owner,revision FROM ranking_input_changes WHERE revision>? ORDER BY revision", (first,)
    )
    assert [(row[0], row[1]) for row in rows] == [("port", 10), ("port", 11), ("port", 5)]
    assert second > first and revisions(conn, "port")[5] > second


def test_exhausted_revision_space_preserves_collection_and_refuses_reuse(conn):
    quote(conn, 71, 5)
    conn.execute("UPDATE ranking_input_changes SET revision=9223372036854775807 WHERE domain='port' AND owner=5")
    quote(conn, 72, 5)
    quote(conn, 73, 10)
    assert revisions(conn, "port")[5] == 2**63 - 1
    assert not ranking_revisions.available(conn)


def test_reuse_requires_the_original_unshadowed_schema(conn):
    assert ranking_revisions.available(conn)
    ranking_revisions.install(conn)
    assert ranking_revisions.available(conn)
    conn.execute("CREATE TEMP VIEW stations AS SELECT * FROM main.stations")
    assert not ranking_revisions.available(conn)
    conn.execute("DROP VIEW temp.stations")
    conn.execute("DROP TRIGGER ranking_inputs_stations_update")
    assert not ranking_revisions.available(conn)
    conn.execute("CREATE TRIGGER ranking_inputs_stations_update AFTER UPDATE ON stations BEGIN SELECT 1; END")
    assert not ranking_revisions.available(conn)
