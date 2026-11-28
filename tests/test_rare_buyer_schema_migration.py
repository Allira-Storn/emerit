# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
import gzip
import sqlite3

import pytest

from emerit import seed
from emerit.config import Settings
from emerit.storage import schema


@pytest.fixture
def connection(monkeypatch):
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    with monkeypatch.context() as old:
        old.setattr(schema, "SCHEMA_VERSION", 52)
        schema.initialize(conn)
    yield conn
    conn.close()


def version(conn):
    return conn.execute("PRAGMA user_version").fetchone()[0]


def index_sql(conn):
    row = conn.execute("SELECT sql FROM sqlite_master WHERE name = ?", (schema.BUYER_INDEX,)).fetchone()
    return None if row is None else row[0]


def test_migration_and_seed_schema_are_idempotent(connection, monkeypatch):
    assert seed._schema_objects(connection) == seed._trusted_schema(52)
    with monkeypatch.context() as previous:
        previous.setattr(schema, "SCHEMA_VERSION", 53)
        schema.initialize(connection)
        assert version(connection) == 53
        assert index_sql(connection) == schema.BUYER_INDEX_SQL
        schema.initialize(connection)
        schema.migrate_v53(connection)
    assert version(connection) == 53
    seed._admit_schema(connection)
    assert seed._schema_objects(connection) == seed._trusted_schema(53)
    assert seed._trusted_schema(52) != seed._trusted_schema(53)


def test_canonical_index_left_at_v52_is_admitted(connection, monkeypatch):
    connection.execute(schema.BUYER_INDEX_SQL)
    with monkeypatch.context() as previous:
        previous.setattr(schema, "SCHEMA_VERSION", 53)
        schema.initialize(connection)
    assert version(connection) == 53
    assert index_sql(connection) == schema.BUYER_INDEX_SQL
    seed._admit_schema(connection)


def test_install_v52_seed_migrates_and_preserves_market_observation(tmp_path, monkeypatch):
    journal = tmp_path / "synthetic_journal"
    journal.mkdir()
    settings = Settings(
        journal_dir=journal,
        data_dir=tmp_path / "target",
        jobs_enabled=False,
        offline_mode=True,
        eddn_enabled=False,
    )
    old_path = tmp_path / "synthetic_v52.sqlite3"
    old = sqlite3.connect(old_path, isolation_level=None)
    try:
        with monkeypatch.context() as previous:
            previous.setattr(schema, "SCHEMA_VERSION", 52)
            schema.initialize(old)
        old.execute("BEGIN IMMEDIATE")
        old.execute(
            "INSERT INTO systems (system_address, name, first_seen_at, last_seen_at) VALUES (1, 'Synthetic', 'a', 'a')"
        )
        old.execute(
            "INSERT INTO market_observations "
            "(market_id, commodity, sell_price, buy_price, supply, observed_at, last_confirmed_at, source, is_latest, "
            "change_kind) VALUES (42, 'synthetic_rare', 750, 0, 0, 'a', 'a', 'synthetic', 1, 'first')"
        )
        old.execute("COMMIT")
        assert version(old) == 52
    finally:
        old.close()
    archive = tmp_path / "synthetic_seed.sqlite3.gz"
    archive.write_bytes(gzip.compress(old_path.read_bytes()))

    seed.install_file(settings, archive)
    installed = sqlite3.connect(settings.db_path, isolation_level=None)
    try:
        assert version(installed) == schema.SCHEMA_VERSION
        assert index_sql(installed) == schema.BUYER_INDEX_SQL
        assert installed.execute("SELECT name FROM systems WHERE system_address = 1").fetchone()[0] == "Synthetic"
        assert installed.execute(
            "SELECT market_id, commodity, sell_price, buy_price, supply FROM market_observations"
        ).fetchone() == (42, "synthetic_rare", 750, 0, 0)
        seed._admit_schema(installed)
    finally:
        installed.close()


@pytest.mark.parametrize("version_already_set", [False, True])
def test_noncanonical_existing_index_refused_without_modification(connection, version_already_set):
    connection.execute(
        "CREATE INDEX ix_market_latest_buyer_commodity_date ON market_observations (commodity) "
        "WHERE is_latest = 1 AND sell_price > 0"
    )
    before = index_sql(connection)
    if version_already_set:
        connection.execute("PRAGMA user_version = 53")
    with pytest.raises(RuntimeError, match="noncanonical rare buyer index"):
        schema.initialize(connection)
    assert version(connection) == (53 if version_already_set else 52)
    assert index_sql(connection) == before
    assert not connection.in_transaction


def test_claimed_version_with_missing_index_is_not_silently_repaired(connection):
    connection.execute("PRAGMA user_version = 53")
    with pytest.raises(RuntimeError, match="rare buyer index"):
        schema.initialize(connection)
    assert version(connection) == 53 and index_sql(connection) is None


def test_error_after_create_rolls_back_index_and_version(connection, monkeypatch):
    def fail(_conn):
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(schema, "_assert_buyer_index", fail)
    with pytest.raises(RuntimeError, match="synthetic failure"):
        schema.migrate_v53(connection)
    assert version(connection) == 52 and index_sql(connection) is None
    assert not connection.in_transaction


def test_concurrent_writer_refuses_before_mutation(tmp_path, monkeypatch):
    path = tmp_path / "synthetic.sqlite3"
    first = sqlite3.connect(path, isolation_level=None, timeout=0)
    second = sqlite3.connect(path, isolation_level=None, timeout=0)
    try:
        with monkeypatch.context() as old:
            old.setattr(schema, "SCHEMA_VERSION", 52)
            schema.initialize(first)
        first.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            schema.migrate_v53(second)
        assert version(second) == 52 and index_sql(second) is None
        assert not second.in_transaction
        first.execute("ROLLBACK")
        schema.migrate_v53(second)
        assert version(second) == 53
    finally:
        first.close()
        second.close()


def test_buyer_query_excludes_history_and_accepts_buyers_without_stock(connection):
    schema.initialize(connection)
    insert = (
        "INSERT INTO market_observations "
        "(obs_id, market_id, commodity, sell_price, buy_price, demand, supply, observed_at, "
        "last_confirmed_at, source, is_latest, change_kind) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'synthetic', ?, 'first')"
    )
    connection.execute("BEGIN IMMEDIATE")
    connection.executemany(
        insert,
        ((i, i, "rare", 100, 0, 5, 0, "2026-11-07T20:00:00Z", "2026-11-07T20:00:00Z", 0) for i in range(1, 50_001)),
    )
    connection.executemany(
        insert,
        (
            (50_000 + i, i, "rare", 100, 0, 5, 0, "2026-11-07T18:00:00Z", "2026-11-07T18:00:00Z", 1)
            for i in range(1, 65)
        ),
    )
    connection.execute("COMMIT")
    query = (
        "SELECT obs_id, market_id FROM market_observations INDEXED BY ix_market_latest_buyer_commodity_date "
        "WHERE commodity = ? AND is_latest = 1 AND sell_price > 0 "
        "ORDER BY observed_at DESC, market_id ASC, obs_id DESC LIMIT 33"
    )
    plan = [row[3] for row in connection.execute("EXPLAIN QUERY PLAN " + query, ("rare",))]
    assert any("SEARCH market_observations USING INDEX ix_market_latest_buyer_commodity_date" in p for p in plan)
    assert not any("TEMP B-TREE" in p for p in plan)
    assert [tuple(row) for row in connection.execute(query, ("rare",))] == [(50_000 + i, i) for i in range(1, 34)]
