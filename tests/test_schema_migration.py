# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from emerit import alerts, share, strategy
from emerit.config import Settings
from emerit.storage import db, repo, schema
from tests.test_strategy import ALD, NOW, RULES, _history, _universe


def test_past_cycle_history_tracks_archives_in_the_readers_own_snapshot(tmp_path, monkeypatch):
    path = tmp_path / "strategy.sqlite3"
    history = strategy.PastCycleHistory()
    insert = (
        "INSERT INTO pp_observations (obs_id,system_address,cycle_id,observed_at,source,event,change_kind,reinforcement)"
        " VALUES(?,10,?,'2026-10-01','archive','Location','sample',?)"
    )
    with closing(db.connect(path)) as writer, closing(db.connect_readonly(path)) as reader:
        with monkeypatch.context() as previous:
            previous.setattr(schema, "SCHEMA_VERSION", 71)
            schema.initialize(writer)
        writer.executemany(insert, [(1, 1, 10), (2, 2, 20), (3, 3, 30), (4, 4, 40)])
        with repo.fleet_read_snapshot(reader):
            assert history.read(reader, 4, RULES.control)[10][1][1] == 10
        schema.apply_migration(writer, 72)
        with repo.fleet_read_snapshot(reader):
            first = history.read(reader, 4, RULES.control)
            schema.migrate_v72(writer)
            writer.execute("UPDATE pp_observations SET reinforcement=50 WHERE obs_id=4")
            writer.execute("UPDATE pp_observations SET gateway_at='later' WHERE obs_id=2")
        with repo.fleet_read_snapshot(reader):
            assert history.read(reader, 4, RULES.control) is first
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE pp_observations SET reinforcement=99 WHERE obs_id=2")
            writer.rollback()
            writer.execute("UPDATE pp_observations SET reinforcement=21 WHERE obs_id=2")
            with closing(db.connect_readonly(path)) as newer, repo.fleet_read_snapshot(newer):
                corrected = history.read(newer, 4, RULES.control)
                assert corrected[10][2][1] == 21
                assert corrected == strategy._load_past(newer, 4, RULES.control)
            assert history.read(reader, 4, RULES.control) == first
        writer.execute("PRAGMA recursive_triggers=OFF")
        writer.execute(insert.replace("INSERT INTO", "INSERT OR REPLACE INTO"), (3, 4, 77))
        writer.execute("UPDATE OR REPLACE pp_observations SET obs_id=1 WHERE obs_id=4")
        writer.execute("UPDATE pp_observations SET cycle_id=1 WHERE obs_id=2")
        with repo.fleet_read_snapshot(reader):
            moved = history.read(reader, 4, RULES.control)
            assert moved == strategy._load_past(reader, 4, RULES.control)
            assert list(moved[10]) == [1] and moved[10][1][1] == 21
            assert history.read(reader, 5, RULES.control) == strategy._load_past(reader, 5, RULES.control)
        writer.execute("DELETE FROM pp_observations WHERE cycle_id=1")
        with repo.fleet_read_snapshot(reader):
            assert not history.read(reader, 4, RULES.control)


def test_past_cycle_history_bounds_memory_and_separates_rules_and_database_copies(tmp_path):
    path = tmp_path / "strategy.sqlite3"
    other = tmp_path / "copied.sqlite3"
    with closing(db.connect(path)) as writer, closing(db.connect(other)) as copied:
        schema.initialize(writer)
        writer.executemany(
            "INSERT INTO pp_observations(system_address,cycle_id,observed_at,source,event,change_kind,powerplay_state,"
            " control_progress,reinforcement,undermining) VALUES(1,?,'2026-10-01','archive','Location','sample',"
            " 'Exploited',0.9,10,30000)",
            [(1,), (2,), (3,)],
        )
        writer.backup(copied)
        with closing(db.connect_readonly(path)) as reader, repo.fleet_read_snapshot(reader):
            history = strategy.PastCycleHistory()
            control = replace(RULES.control, tick_erosion=dict(RULES.control.tick_erosion))
            before = history.read(reader, 4, control)
            with pytest.raises(TypeError):
                before[1][1] = ()
            control.tick_erosion["Exploited"] = 0
            changed = history.read(reader, 4, control)
            assert changed != before and changed == strategy._load_past(reader, 4, control)
            with closing(db.connect_readonly(other)) as new, repo.fleet_read_snapshot(new):
                from_copy = history.read(new, 4, control)
                assert from_copy == changed and from_copy is not changed
            history.max_bytes = 1
            first = history.read(reader, 4, control)
            assert first == history.read(reader, 4, control) and history._past is None
        writer.execute("DELETE FROM pp_cycle_revisions WHERE cycle_id=1")
        with repo.fleet_read_snapshot(writer):
            assert history.read(writer, 4, control) == strategy._load_past(writer, 4, control)


def test_empty_history_is_reused_until_the_first_archive_arrives(tmp_path):
    path = tmp_path / "empty.sqlite3"
    history = strategy.PastCycleHistory()
    with closing(db.connect(path)) as writer, closing(db.connect_readonly(path)) as reader:
        schema.initialize(writer)
        with repo.fleet_read_snapshot(reader):
            empty = history.read(reader, 4, RULES.control)
        with repo.fleet_read_snapshot(reader):
            assert not empty and history.read(reader, 4, RULES.control) is empty
        writer.execute(
            "INSERT INTO pp_observations(system_address,cycle_id,observed_at,source,event,change_kind)"
            " VALUES(1,2,'2026-10-01','archive','Location','sample')"
        )
        with repo.fleet_read_snapshot(reader):
            assert 2 in history.read(reader, 4, RULES.control)[1]


def test_cycle_revision_migration_preserves_out_of_domain_legacy_observations(tmp_path, monkeypatch):
    path = tmp_path / "legacy.sqlite3"
    with closing(db.connect(path)) as writer:
        with monkeypatch.context() as previous:
            previous.setattr(schema, "SCHEMA_VERSION", 71)
            schema.initialize(writer)
        writer.executemany(
            "INSERT INTO pp_observations(system_address,cycle_id,observed_at,source,event,change_kind)"
            " VALUES(1,?,'2026-10-01','archive','Location','sample')",
            [(1,), (2,), (2.5,), (3,), ("unavailable",)],
        )
        baseline = strategy._load_past(writer, 4, RULES.control)
        schema.migrate_v72(writer)
        with closing(db.connect_readonly(path)) as reader, repo.fleet_read_snapshot(reader):
            history = strategy.PastCycleHistory()
            assert history.read(reader, 4, RULES.control) == baseline and history._past is None


def test_journal_revision_follows_edits_and_replacements_in_their_transaction(tmp_path, monkeypatch):
    from tests.test_fleet import add, base

    def token(conn):
        return conn.execute("SELECT token FROM journal_event_revision WHERE id=1").fetchone()[0]

    path = tmp_path / "history.sqlite3"
    with closing(db.connect(path)) as writer:
        with monkeypatch.context() as previous:
            previous.setattr(schema, "SCHEMA_VERSION", 64)
            schema.initialize(writer)
        add(writer, base())
        from emerit import mining_loops

        with closing(db.connect_readonly(path)) as old:
            old.execute("SAVEPOINT legacy")
            history = mining_loops.JournalHistory()
            original = history.read(old)
            assert original and history.read(old) == original and history._events is None
            old.execute("RELEASE legacy")
        schema.apply_migration(writer, 65)
        initial = token(writer)
        assert len(initial) == 16
        schema.migrate_v65(writer)
        assert token(writer) == initial
        with closing(db.connect_readonly(path)) as reader:
            reader.execute("SAVEPOINT old_snapshot")
            assert token(reader) == initial
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE journal_events SET commander_scope=NULL, line_no=9 WHERE line_no=3")
            correction = token(writer)
            assert correction != initial
            writer.rollback()
            assert token(writer) == initial
            writer.execute(
                "INSERT OR REPLACE INTO journal_events(file_id,line_no,byte_offset,timestamp,event,payload,ingested_at)"
                " VALUES(1,1,0,'2026-10-02','Other','{}','2026-10-02')"
            )
            replacement = token(writer)
            assert replacement != initial
            writer.execute("DELETE FROM journal_events WHERE event='Other'")
            assert token(writer) != replacement
            assert token(reader) == initial
            reader.execute("RELEASE old_snapshot")
            assert token(reader) == token(writer)
        with closing(db.connect(tmp_path / "copy.sqlite3")) as copied:
            writer.backup(copied)
            assert token(copied) == token(writer)
            for conn in (writer, copied):
                conn.execute("UPDATE journal_events SET payload='{}' WHERE line_no=2")
            assert token(writer) != token(copied)


def test_fleet_input_revision_follows_committed_role_changes_across_migration(tmp_path, monkeypatch):
    from emerit import fleet, ship_role_reader
    from tests.test_fleet import add, base

    with closing(db.connect(tmp_path / "fleet.sqlite3")) as conn:
        with monkeypatch.context() as previous:
            previous.setattr(schema, "SCHEMA_VERSION", 62)
            schema.initialize(conn)
        add(conn, base())
        schema.migrate_v63(conn)
        read = ship_role_reader.input_revision
        assert read(conn) == 0
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, repo.MINING_CAPACITY_META_KEY, "240")
        assert read(conn) == 1
        conn.rollback()
        assert read(conn) == 0
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, repo.CARGO_CAPACITY_META_KEY, "320")
        repo.set_meta(conn, repo.CARGO_CAPACITY_META_KEY, "320")
        conn.execute("UPDATE journal_files SET line_count=line_count+1")
        assert read(conn) == 1
        conn.execute("UPDATE journal_files SET file_name='Journal.renamed.log'")
        outfit_id = conn.execute("SELECT event_id FROM journal_events WHERE event='Loadout'").fetchone()[0]
        conn.execute("UPDATE journal_events SET event='Docked' WHERE event_id=?", (outfit_id,))
        assert read(conn) == 3
        for event in sorted(fleet.FLEET_EVENTS | {"PowerplayDeliver", "LaunchSRV", "SRVDestroyed"}):
            before = read(conn)
            conn.execute("UPDATE journal_events SET event=? WHERE event='Docked'", (event,))
            conn.execute("UPDATE journal_events SET event='Docked' WHERE event_id=?", (outfit_id,))
            assert read(conn) == before + 2
        conn.commit()
        before = read(conn)
        schema.migrate_v63(conn)
        assert read(conn) == before


def test_faction_lookup_migration_preserves_spellings_and_indexes_existing_presences(tmp_path, monkeypatch):
    from emerit.bgs import faction_key

    with closing(db.connect(tmp_path / "spellings.sqlite3")) as conn:
        with monkeypatch.context() as previous:
            previous.setattr(schema, "SCHEMA_VERSION", 63)
            schema.initialize(conn)
        conn.executemany(
            "INSERT INTO system_factions(system_address,faction,observed_at) VALUES(?,?, '2026-01-02')",
            enumerate(("Ma", "M A", "M.A.", "Weiß", "!!"), start=1),
        )
        queries = ("ma", "M A", "WEISS", "!!", "--", "Unknown")
        expected = ["Ma", "M A", "Weiß", "!!", None, None]
        assert [strategy.resolve_faction(conn, value) for value in queries] == expected
        schema.apply_migration(conn, 64)
        assert all(
            key == faction_key(name) for name, key in conn.execute("SELECT faction,faction_key FROM system_factions")
        )
        assert [strategy.resolve_faction(conn, value) for value in queries] == expected
        changes = conn.total_changes
        schema.migrate_v64(conn)
        assert conn.total_changes == changes
        conn.execute("UPDATE system_factions SET faction='Mß' WHERE system_address=4")
        assert strategy.resolve_faction(conn, "mss") == "Mß"
        assert strategy.resolve_faction(conn, "WEISS") is None
        assert conn.execute("SELECT faction_key FROM system_factions WHERE system_address=4").fetchone()[0] is None
        schema.migrate_v64(conn)
        assert conn.execute("SELECT faction_key FROM system_factions WHERE system_address=4").fetchone()[0] == "mss"


def test_fleet_revision_catches_replacements_and_ignores_identical_journal_replay(tmp_path):
    from emerit import ship_role_reader
    from tests.test_fleet import add, base

    with closing(db.connect(tmp_path / "replay.sqlite3")) as conn:
        schema.initialize(conn)
        rows = add(conn, base())
        before = ship_role_reader.input_revision(conn)
        conn.execute("BEGIN IMMEDIATE")
        assert repo.insert_journal_rows(conn, "Journal.synthetic.01.log", rows) == 0
        assert ship_role_reader.input_revision(conn) == before
        outfit = rows[-1]
        conn.execute(
            "INSERT OR REPLACE INTO journal_events(file_id,line_no,byte_offset,timestamp,event,payload,ingested_at)"
            " VALUES(1,?,0,?,'Docked','{}',?)",
            (outfit.line_no, outfit.timestamp, outfit.timestamp),
        )
        assert ship_role_reader.input_revision(conn) > before
        before = ship_role_reader.input_revision(conn)
        conn.execute("UPDATE OR REPLACE journal_events SET line_no=1 WHERE event='Docked'")
        assert ship_role_reader.input_revision(conn) > before
        assert repo.insert_journal_rows(conn, "Journal.synthetic.01.log", [outfit]) == 1
        conn.commit()


def _database_at_candidate_sort_parent(path: Path, monkeypatch: pytest.MonkeyPatch):
    conn = db.connect(path)
    with monkeypatch.context() as previous:
        previous.setattr(schema, "SCHEMA_VERSION", 53)
        schema.initialize(conn)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "INSERT INTO candidate_runs (run_id, generated_at, power, mode, parameters, candidate_count)"
        " VALUES (1, '2026-11-17T00:00:00Z', 'Synthetic', 'test', '{}', 1)"
    )
    conn.execute(
        "INSERT INTO candidates (candidate_id, run_id, rank, system_name, status, reasons, checklist, evidence)"
        " VALUES (1, 1, 1, 'Synthetic', 'à vérifier', '[]', '[]', '{')"
    )
    conn.execute("COMMIT")
    return conn


def test_candidate_sort_migration_keeps_malformed_data_and_accepts_later_writes(tmp_path, monkeypatch):
    from emerit import seed

    conn = _database_at_candidate_sort_parent(tmp_path / "sort.sqlite3", monkeypatch)
    try:
        with monkeypatch.context() as previous:
            previous.setattr(schema, "SCHEMA_VERSION", 54)
            schema.initialize(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 54
        assert conn.execute("SELECT evidence FROM candidates WHERE candidate_id=1").fetchone()[0] == "{"
        assert (
            conn.execute(
                "SELECT candidate_id FROM candidates WHERE run_id=1 AND json_valid(evidence) IS NOT 1"
            ).fetchone()[0]
            == 1
        )
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE candidates SET evidence = ? WHERE candidate_id = 1", ('{"system_factor":2}',))
        conn.execute("UPDATE candidates SET evidence = ? WHERE candidate_id = 1", ("{",))
        conn.execute("COMMIT")
        schema.migrate_v54(conn)
        schema.initialize(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION
        seed._admit_schema(conn)
        assert not conn.in_transaction
    finally:
        conn.close()


def test_discord_alert_intents_migrate_from_54_without_losing_alerts(tmp_path, monkeypatch):
    conn = _database_at_candidate_sort_parent(tmp_path / "discord.sqlite3", monkeypatch)
    try:
        with monkeypatch.context() as previous:
            previous.setattr(schema, "SCHEMA_VERSION", 54)
            schema.initialize(conn)
        conn.execute("BEGIN IMMEDIATE")
        repo.upsert_share_alert(
            conn,
            "defense",
            "1",
            system_address=1,
            label="System",
            headline="",
            seen_at="2026-11-17T00:00:00Z",
            level=1,
            cycle=1,
        )
        conn.execute("COMMIT")
        schema.initialize(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION
        assert repo.share_alerts(conn, "defense")[0]["level"] == 1
        assert repo.discord_alert_intents(conn) == []
        conn.executescript(schema.DDL_V55)
        assert repo.share_alerts(conn, "defense")[0]["level"] == 1
    finally:
        conn.close()


def test_candidate_sort_migration_rejects_conflicting_index_atomically(tmp_path, monkeypatch):
    conn = _database_at_candidate_sort_parent(tmp_path / "conflict.sqlite3", monkeypatch)
    try:
        conn.execute("CREATE INDEX ix_candidates_score_desc ON candidates(rank)")
        with pytest.raises(RuntimeError, match="noncanonical candidate sort index"):
            schema.migrate_v54(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 53
        indexes = {row[1] for row in conn.execute("PRAGMA index_list(candidates)")}
        assert indexes & set(schema.CANDIDATE_SORT_INDEX_SQL) == {"ix_candidates_score_desc"}
        assert conn.execute("SELECT evidence FROM candidates WHERE candidate_id=1").fetchone()[0] == "{"
        assert not conn.in_transaction
    finally:
        conn.close()


def test_candidate_sort_migration_refuses_locked_writer_without_partial_changes(tmp_path, monkeypatch):
    path = tmp_path / "locked.sqlite3"
    owner = _database_at_candidate_sort_parent(path, monkeypatch)
    contender = sqlite3.connect(path, isolation_level=None, timeout=0)
    try:
        owner.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            schema.migrate_v54(contender)
        assert contender.execute("PRAGMA user_version").fetchone()[0] == 53
        assert not contender.in_transaction
        owner.execute("ROLLBACK")
        schema.migrate_v54(contender)
        assert contender.execute("PRAGMA user_version").fetchone()[0] == 54
    finally:
        if owner.in_transaction:
            owner.execute("ROLLBACK")
        contender.close()
        owner.close()


def test_ship_sort_indexes_upgrade_old_rows_and_cover_both_directions(tmp_path, monkeypatch):
    conn = _database_at_candidate_sort_parent(tmp_path / "ships.sqlite3", monkeypatch)
    try:
        with monkeypatch.context() as previous:
            previous.setattr(schema, "SCHEMA_VERSION", 55)
            schema.initialize(conn)
        schema.migrate_v56(conn)
        assert conn.execute("SELECT evidence FROM candidates WHERE candidate_id=1").fetchone()[0] == "{"
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE candidates SET evidence=? WHERE candidate_id=1", ('{"best_ship_sort":"type-11"}',))
        conn.execute("COMMIT")
        for ordering in ("asc", "desc"):
            plan = conn.execute(
                "EXPLAIN QUERY PLAN SELECT candidate_id FROM candidates WHERE run_id=1 AND json_valid(evidence)"
                " ORDER BY (json_extract(evidence, '$.best_ship_sort')) IS NULL, "
                f"json_extract(evidence, '$.best_ship_sort') {ordering}, rank, candidate_id LIMIT 50"
            ).fetchall()
            assert any(f"ix_candidates_ship_{ordering}" in step[3] for step in plan)
            assert not any("TEMP B-TREE" in step[3] for step in plan)
        schema.migrate_v56(conn)
        schema.initialize(conn)
    finally:
        conn.close()


def test_faction_state_witness_migration_keeps_historical_states_unqualified(tmp_path, monkeypatch):
    with closing(db.connect(tmp_path / "regimes.sqlite3")) as conn:
        with monkeypatch.context() as before:
            before.setattr(schema, "SCHEMA_VERSION", 56)
            schema.initialize(conn)
        conn.execute(
            "INSERT INTO system_factions(system_address,faction,state,active_states,observed_at) VALUES(1,'F','None','[]','2026-06-01')"
        )
        mutations = conn.total_changes
        with monkeypatch.context() as target:
            target.setattr(schema, "SCHEMA_VERSION", 57)
            schema.initialize(conn)
        schema.migrate_v57(conn)
        assert conn.total_changes == mutations
        assert tuple(
            conn.execute("SELECT state,active_states,active_states_observed FROM system_factions").fetchone()
        ) == ("None", "[]", None)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 57


def test_migration_from_v1_adds_max_pad_and_new_tables(tmp_path: Path) -> None:
    path = tmp_path / "v1.sqlite3"
    conn = db.connect(path)
    conn.executescript(schema.DDL_V1)
    conn.execute("PRAGMA user_version = 1")
    for market_id, name, pads in (
        (1, "A", '{"Small": 2, "Medium": 1, "Large": 0}'),
        (2, "B", '{"Large": 9}'),
        (3, "C", None),
    ):
        conn.execute(
            "INSERT INTO stations (market_id, station_name, landing_pads, first_seen_at, last_seen_at, last_source)"
            " VALUES (?, ?, ?, 'x', 'x', 'journal')",
            (market_id, name, pads),
        )
    schema.initialize(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION
    rows = conn.execute("SELECT market_id, max_pad FROM stations ORDER BY market_id").fetchall()
    assert [tuple(r) for r in rows] == [(1, "M"), (2, "L"), (3, None)]
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}
    assert {"site_catalog", "candidates", "candidate_runs", "source_requests"} <= tables
    assert {"system_visits", "mining_sessions", "sales"} <= tables
    schema.initialize(conn)  # idempotent
    assert conn.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION
    conn.close()


def test_fresh_database_is_at_latest_version(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "fresh.sqlite3")
    schema.initialize(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION
    columns = {r[1] for r in conn.execute("PRAGMA table_info(stations)").fetchall()}
    assert "max_pad" in columns
    conn.close()


def test_migration_repairs_the_first_layout_of_schema_3(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "old3.sqlite3")
    conn.executescript(schema.DDL_V1)
    conn.executescript(schema.DDL_V2)
    first_v3 = schema.DDL_V3.replace("    res_drop_list TEXT NOT NULL DEFAULT '[]',\n", "")
    first_v3 = first_v3[: first_v3.index("CREATE TABLE IF NOT EXISTS community_goals")]
    conn.executescript(first_v3)
    conn.execute("PRAGMA user_version = 3")
    conn.execute("INSERT INTO meta (key, value) VALUES ('trials_state', 'ancien')")
    columns = {r[1] for r in conn.execute("PRAGMA table_info(system_visits)").fetchall()}
    assert "res_drop_list" not in columns
    schema.initialize(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION
    columns = {r[1] for r in conn.execute("PRAGMA table_info(system_visits)").fetchall()}
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}
    assert "res_drop_list" in columns and {"community_goals", "job_runs"} <= tables
    assert conn.execute("SELECT COUNT(*) FROM meta WHERE key = 'trials_state'").fetchone()[0] == 0
    from emerit.storage import repo

    repo.replace_derived(conn, [], [], [], [])  # la dérivation a tout ce qu'il lui faut
    schema.initialize(conn)  # idempotent
    conn.close()


def test_migration_34_forgets_carriers_taken_for_stronghold_carriers(tmp_path: Path) -> None:
    """D179 : l'ancienne reconnaissance cherchait « forteresse » ou « stronghold carrier » dans le nom ; la
    migration retire les porte-vaisseaux de joueurs et les vraies stations qu'elle avait marqués, rien d'autre."""
    conn = db.connect(tmp_path / "v33.sqlite3")
    for version in range(1, 34):
        step = schema.MIGRATIONS[version]
        step(conn) if callable(step) else conn.executescript(step)
    conn.execute("PRAGMA user_version = 33")
    stations = [
        (1, "Forteresse", "Orbis"),
        (2, "Stronghold Carrier", "SurfaceStation"),
        (3, "Hochburg-Carrier", "SurfaceStation"),
        (4, "Festungsträger", "SurfaceStation"),  # nom ajouté par configuration : gardé
        (5, "Stronghold Carrier", "Planetary Outpost"),
    ]
    for market_id, name, kind in stations:
        conn.execute(
            "INSERT INTO stations (market_id, station_name, station_type, is_carrier, is_stronghold_carrier,"
            " first_seen_at, last_seen_at, last_source) VALUES (?, ?, ?, 0, 1, 'x', 'x', 'eddn')",
            (market_id, name, kind),
        )
    for name, kind in (
        ("Stronghold Carrier VFW-N9Y", "FleetCarrier"),
        ("COCHISE STRONGHOLD | AVG1", "SquadronCarrier"),
        ("Stronghold Carrier", "StationMegaShip"),
        ("Porte-vaisseaux de forteresse", ""),
    ):
        conn.execute(
            "INSERT INTO signal_sightings (system_address, signal_name, signal_type, is_station, signal_class,"
            " first_seen_at, last_seen_at, sightings, last_source) VALUES (7, ?, ?, 1, 'stronghold_carrier',"
            " 'x', 'x', 1, 'eddn')",
            (name, kind),
        )
    schema.initialize(conn)
    kept = conn.execute("SELECT market_id FROM stations WHERE is_stronghold_carrier = 1 ORDER BY market_id")
    assert [r[0] for r in kept.fetchall()] == [2, 3, 4, 5]
    signals = conn.execute("SELECT signal_name FROM signal_sightings ORDER BY signal_name").fetchall()
    assert [r[0] for r in signals] == ["Porte-vaisseaux de forteresse", "Stronghold Carrier"]
    conn.close()


def test_migration_36_keeps_each_penalty_reading_with_the_state_it_was_made_in(tmp_path: Path) -> None:
    """Les relevés de pénalités se gardent par cycle, avec l'état Powerplay du système à leur date (30/09/2026) :
    chaque relevé courant entre dans l'historique, l'état lu dans les relevés d'état qui le précèdent, à défaut celui du
    système ; une base d'avant, ouverte en lecture seule, se lit de même sans la table."""
    from emerit.storage import repo

    conn = db.connect(tmp_path / "v35.sqlite3")
    for version in range(1, 36):
        step = schema.MIGRATIONS[version]
        step(conn) if callable(step) else conn.executescript(step)
        conn.execute(f"PRAGMA user_version = {version}")
    for address, name, state in ((1, "Promu", "Fortified"), (2, "Stable", "Exploited")):
        conn.execute(
            "INSERT INTO systems (system_address, name, first_seen_at, last_seen_at, powerplay_state)"
            " VALUES (?, ?, 'x', 'x', ?)",
            (address, name, state),
        )
    # « Promu » était Exploité quand il a été relevé, et a été promu au tick suivant
    for at, state in (("2026-09-14T10:00:00Z", "Exploited"), ("2026-09-18T10:00:00Z", "Fortified")):
        conn.execute(
            "INSERT INTO pp_observations (system_address, observed_at, source, event, powerplay_state, cycle_id,"
            " change_kind) VALUES (1, ?, 'journal', 'FSDJump', ?, 2958, 'state')",
            (at, state),
        )
    conn.execute(
        "INSERT INTO system_penalties (system_address, star_system, ssp, bfp, cycle_id, observed_at, note)"
        " VALUES (1, 'Promu', 'standard', 'very_high', 2958, '2026-09-16T15:16:00Z', 'vu au panneau')"
    )
    conn.execute(
        "INSERT INTO system_penalties (system_address, star_system, ssp, bfp, cycle_id, observed_at)"
        " VALUES (2, 'Stable', 'moderate', 'standard', NULL, '2026-09-17T17:56:00Z')"
    )
    # la base d'avant se lit déjà : le relevé courant, daté de l'état d'alors
    before = repo.penalty_readings(conn)
    assert [(r["ssp"], r["powerplay_state"]) for r in before[1]] == [("standard", "Exploited")]
    assert [(r["ssp"], r["powerplay_state"]) for r in before[2]] == [("moderate", "Exploited")]
    schema.initialize(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION >= 36
    rows = conn.execute(
        "SELECT system_address, cycle_id, ssp, bfp, powerplay_state, note FROM penalty_readings ORDER BY system_address"
    ).fetchall()
    assert [tuple(r) for r in rows] == [
        (1, 2958, "standard", "very_high", "Exploited", "vu au panneau"),
        (2, 2959, "moderate", "standard", "Exploited", None),  # cycle retrouvé d'après la date du relevé
    ]
    after = repo.penalty_readings(conn)  # la même lecture, par la table cette fois
    assert {a: [(r["ssp"], r["bfp"], r["powerplay_state"]) for r in rows] for a, rows in after.items()} == {
        a: [(r["ssp"], r["bfp"], r["powerplay_state"]) for r in rows] for a, rows in before.items()
    }
    # le relevé courant reste où il était, et un nouveau relevé s'ajoute à l'historique sans écraser l'ancien
    assert repo.system_penalties(conn, 1)["bfp"] == "very_high"
    repo.set_system_penalties(conn, 1, "Promu", "moderate", "very_high", 2959, "2026-09-20T08:07:00Z")
    assert [(r["ssp"], r["powerplay_state"]) for r in repo.penalty_readings(conn)[1]] == [
        ("standard", "Exploited"),
        ("moderate", "Fortified"),
    ]
    schema.initialize(conn)  # idempotent
    conn.close()


# --- migration 38 : le périmètre propre des envois Discord (décision 8) -------------------------------------------

SAMPLE_ALERT_SETTINGS = (
    '{"bgs": {"alerts": true, "gap_points": 10, "quiet_hours": 48, "recap": true, "report": true, "report_hours": 6,'
    ' "trend_days": 3, "where": "lead"}, "powerplay": {"alerts": true, "min_severity": "élevée", "powers":'
    ' ["Li Yong-Rui"], "reach": "all", "recap": true, "remind_hours": 0, "report": true, "report_hours": 3,'
    ' "squad_section": true}}'
)


def _at_v37(path: Path, meta: dict[str, str]) -> Any:
    """Une base au schéma 37 avec ces méta ; `initialize` la migre ensuite."""
    conn = db.connect(path)
    schema.initialize(conn)
    conn.execute("PRAGMA user_version = 37")
    for key, value in meta.items():
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))
    return conn


def _auto(conn: Any) -> Any:
    row = conn.execute("SELECT value FROM meta WHERE key = 'share:auto'").fetchone()
    return json.loads(row[0]) if row is not None else None


def test_migration_38_moves_the_reach_to_the_discord_radius(tmp_path: Path) -> None:
    """Portée « radius » (ou absente, le défaut) : le rayon de l'écran Stratégie, sa fenêtre et sa faction passent aux
    réglages Discord ; portée « all » : aucun rayon ; `reach` est retiré, le centre est ton point de départ."""
    radius_case = _at_v37(
        tmp_path / "radius.sqlite3",
        {
            "share:auto": json.dumps({"powerplay": {"alerts": True, "reach": "radius"}, "bgs": {"alerts": True}}),
            "ui:strategy_filters": json.dumps({"radius_ly": 50.0, "window_hours": 6}),
            "ui:strategy_faction": "  Rivale ",
        },
    )
    schema.initialize(radius_case)
    assert radius_case.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION >= 38
    data = _auto(radius_case)
    assert data["powerplay"] == {"alerts": True, "radius_ly": 50.0, "center": "departure", "window_hours": 6}
    assert data["bgs"] == {"alerts": True, "faction": "Rivale"}
    migrated = alerts.read_settings(radius_case)["powerplay"]
    assert isinstance(migrated, alerts.PowerplayAuto) and (migrated.radius_ly, migrated.window_hours) == (50.0, 6)
    radius_case.close()
    # la portée absente vaut « radius » ; un rayon que la fenêtre ne propose pas prend le plus petit qui le contient
    default_case = _at_v37(
        tmp_path / "default.sqlite3",
        {"share:auto": json.dumps({"powerplay": {}}), "ui:strategy_filters": json.dumps({"radius_ly": 150})},
    )
    schema.initialize(default_case)
    assert _auto(default_case)["powerplay"] == {"radius_ly": 200.0, "center": "departure"}
    default_case.close()
    everywhere = _at_v37(
        tmp_path / "all.sqlite3",
        {
            "share:auto": json.dumps({"powerplay": {"reach": "all", "report": True}}),
            "ui:strategy_filters": json.dumps({"radius_ly": 50.0, "window_hours": 72}),
        },
    )
    schema.initialize(everywhere)
    assert _auto(everywhere)["powerplay"] == {
        "report": True,
        "radius_ly": None,
        "center": "departure",
        "window_hours": 72,
    }
    everywhere.close()


def test_migration_38_writes_only_what_it_moves(tmp_path: Path) -> None:
    """Sans `share:auto` : seules les valeurs recopiées s'écrivent, tout reste décoché ; base vide ou sans rien de
    tout cela : rien n'est écrit ; un `share:auto` illisible, vide ou qui n'est pas un objet se traite comme absent
    (l'ancien code le lisait comme les défauts, portée « radius » comprise) et ne bouge que s'il y a quelque chose à
    recopier ; un second passage ne change rien."""
    filters_only = _at_v37(
        tmp_path / "filters.sqlite3", {"ui:strategy_filters": json.dumps({"radius_ly": 200.0, "window_hours": 24})}
    )
    schema.initialize(filters_only)
    assert _auto(filters_only) == {"powerplay": {"radius_ly": 200.0, "center": "departure", "window_hours": 24}}
    unchecked = alerts.read_settings(filters_only)
    assert not any(value.alerts or value.report for value in unchecked.values())
    filters_only.close()
    faction_only = _at_v37(tmp_path / "faction.sqlite3", {"ui:strategy_faction": "Survey Union"})
    schema.initialize(faction_only)
    assert _auto(faction_only) == {
        "bgs": {"faction": "Survey Union"},
        "powerplay": {"radius_ly": None, "center": "departure"},
    }
    faction_only.close()
    empty = db.connect(tmp_path / "empty.sqlite3")
    schema.initialize(empty)  # base vide : toutes les migrations, 38 comprise
    assert _auto(empty) is None
    empty.close()
    nothing = _at_v37(tmp_path / "nothing.sqlite3", {"ui:strategy_filters": "pas du json", "ui:strategy_faction": " "})
    schema.initialize(nothing)
    assert _auto(nothing) is None
    nothing.close()
    for index, raw in enumerate(("pas du json", "[1, 2]", "", "{}", "null")):
        unreadable = _at_v37(
            tmp_path / f"unreadable{index}.sqlite3",
            {"share:auto": raw, "ui:strategy_filters": json.dumps({"radius_ly": 50.0}), "ui:strategy_faction": "X"},
        )
        schema.initialize(unreadable)
        assert _auto(unreadable) == {
            "bgs": {"faction": "X"},
            "powerplay": {"radius_ly": 50.0, "center": "departure"},
        }, raw
        settled = alerts.read_settings(unreadable)
        assert not any(value.alerts or value.report for value in settled.values())  # tout reste décoché
        unreadable.close()
    # rien à recopier : il reste tel quel, et se lit toujours comme les défauts
    alone = _at_v37(tmp_path / "alone.sqlite3", {"share:auto": "pas du json"})
    schema.initialize(alone)
    assert alone.execute("SELECT value FROM meta WHERE key = 'share:auto'").fetchone()[0] == "pas du json"
    assert alerts.read_settings(alone) == alerts.load_settings(None)
    alone.close()
    twice = _at_v37(
        tmp_path / "twice.sqlite3",
        {
            "share:auto": SAMPLE_ALERT_SETTINGS,
            "ui:strategy_filters": json.dumps({"radius_ly": 100.0, "window_hours": 6}),
        },
    )
    schema.initialize(twice)
    first = twice.execute("SELECT value FROM meta WHERE key = 'share:auto'").fetchone()[0]
    twice.execute(
        "INSERT OR REPLACE INTO meta (key, value) VALUES ('ui:strategy_filters', ?)", (json.dumps({"radius_ly": 50}),)
    )
    schema.migrate_v38(twice)  # rejouée : déjà migrée, rien ne bouge
    schema.initialize(twice)
    assert twice.execute("SELECT value FROM meta WHERE key = 'share:auto'").fetchone()[0] == first
    twice.close()


def _old_scope(conn: Any, raw: str) -> alerts.Scope:
    """Le périmètre d'avant la migration 38, tel que `alerts.snapshot` le tirait des préférences de l'écran Stratégie
    (`public_prefs`, retirée) : sans cibles ni rayon dans les préférences, les puissances visées des réglages ; le
    rayon de l'écran quand la portée valait « radius » ; la fenêtre et la faction de l'écran. Un `share:auto` illisible
    se lisait comme les défauts : portée « radius »."""
    try:
        loaded = json.loads(raw)
    except ValueError:
        loaded = None
    powerplay = (loaded.get("powerplay") if isinstance(loaded, dict) else None) or {}
    prefs = strategy.load_prefs(conn, RULES, ALD, "Maison")
    base = replace(
        prefs,
        target_systems=frozenset(),
        squad_systems=frozenset(),
        radius_ly=None,
        target_powers=frozenset(powerplay.get("powers") or ()),
    )
    radius = prefs.radius_ly if powerplay.get("reach", "radius") == "radius" else None
    return alerts.Scope(prefs=base, radius=radius, squad=prefs.squad_systems)


def _outgoing(conn: Any, scope: alerts.Scope, config: Any) -> str:
    out = []
    for kind in share.KINDS:
        preview = alerts.preview(conn, RULES, scope, config, kind, NOW)
        preview.pop("scope")
        out.append([preview, alerts.digest_payload(conn, RULES, scope, config, kind, NOW)])
    return json.dumps(out, ensure_ascii=False, sort_keys=True)


@pytest.mark.parametrize(
    ("raw", "filters", "faction"),
    [
        (SAMPLE_ALERT_SETTINGS, None, None),  # sample configuration
        (SAMPLE_ALERT_SETTINGS.replace('"reach": "all", ', ""), '{"radius_ly": 50.0, "window_hours": 6}', "Rivale"),
        (SAMPLE_ALERT_SETTINGS.replace('"all"', '"radius"'), '{"radius_ly": 200.0, "window_hours": 72}', None),
        ("pas du json", '{"radius_ly": 50.0, "window_hours": 6}', "Rivale"),  # illisible : lu comme les défauts
    ],
)
def test_migration_38_keeps_what_goes_out(
    settings: Settings, raw: str, filters: str | None, faction: str | None
) -> None:
    """Au premier lancement, ce qui part est ce qui partait : alertes, rapports et synthèses calculés sur les
    réglages migrés égalent ceux que les préférences de l'écran donnaient, pour des préférences de test (tout le
    territoire, Li Yong-Rui, la faction de l'escadron, son départ) comme pour un rayon, une fenêtre et une faction
    choisis dans l'écran ; l'écran change ensuite ses filtres, ce qui part ne bouge plus."""
    conn = _universe(settings)
    _history(conn)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_squadron_state(conn, {"name": "VALE SURVEY", "source": "journal"})
    for key, value in (("share:auto", raw), ("ui:strategy_filters", filters), ("ui:strategy_faction", faction)):
        if value is not None:
            repo.set_meta(conn, key, value)
    conn.execute("COMMIT")
    # Version 37 had no territory restriction, even when it fell back to the screen's settings.
    legacy = {kind: replace(bot, controlled_only=False) for kind, bot in alerts.load_settings(raw).items()}
    before = _outgoing(conn, _old_scope(conn, raw), legacy)
    conn.execute("PRAGMA user_version = 37")
    schema.initialize(conn)
    config = alerts.read_settings(conn)
    assert all(not bot.controlled_only for bot in config.values())
    scope = alerts.discord_scope(conn, RULES, ALD, config, departure=("Maison", "choisi"))
    assert _outgoing(conn, scope, config) == before
    assert "reach" not in _auto(conn)["powerplay"] and _auto(conn)["powerplay"]["center"] == "departure"
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, "ui:strategy_filters", '{"radius_ly": 100.0, "window_hours": 24}')
    repo.set_meta(conn, "ui:strategy_faction", "Tierce")
    conn.execute("COMMIT")
    again = alerts.discord_scope(conn, RULES, ALD, alerts.read_settings(conn), departure=("Maison", "choisi"))
    assert _outgoing(conn, again, config) == before
    conn.close()


def test_v44_adds_the_jettisoned_ore_and_the_full_ship_moment_to_the_sessions(tmp_path: Path) -> None:
    """Schéma 44 (D216) : une base au schéma 43 reçoit les deux colonnes de la session (minerai largué, instant où le
    vaisseau et le Rhino portaient ensemble ce que la soute du vaisseau peut prendre), sans toucher aux lignes ; la
    dérivation les refait. Deux fois de suite : rien ne change."""
    conn = db.connect(tmp_path / "v43.sqlite3")
    try:
        # Build the actual historical schema, rather than relabelling a newer
        # database that already contains columns from later migrations.
        for version in range(1, 44):
            step = schema.MIGRATIONS[version]
            step(conn) if callable(step) else conn.executescript(step)
            conn.execute(f"PRAGMA user_version = {version}")
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 43
        columns_before = {row[1] for row in conn.execute("PRAGMA table_info(mining_sessions)")}
        assert {"ejected", "hold_full_at", "prospect_event_summary"}.isdisjoint(columns_before)

        conn.execute("PRAGMA foreign_keys = OFF")  # une session seule, sans sa visite
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO mining_sessions (session_id, visit_id, started_at, ended_at, end_reason, duration_s, tons,"
            " refined, prospect_summary) VALUES (1, 1, '2026-10-05T19:00:44Z', '2026-10-05T20:30:30Z',"
            " 'retour à bord', 5386, 287, '{\"iridium\": 287}', '{}')"
        )
        conn.commit()
        original = dict(conn.execute("SELECT * FROM mining_sessions WHERE session_id = 1").fetchone())

        schema.initialize(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION >= 51
        migrated = dict(conn.execute("SELECT * FROM mining_sessions WHERE session_id = 1").fetchone())
        assert {key: migrated[key] for key in original} == original
        assert (
            migrated["tons"],
            migrated["ejected"],
            migrated["hold_full_at"],
            migrated["prospect_event_summary"],
        ) == (
            287,
            "{}",
            None,
            None,
        )
        first_schema = [tuple(row) for row in conn.execute("PRAGMA table_xinfo(mining_sessions)")]

        schema.initialize(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION
        assert dict(conn.execute("SELECT * FROM mining_sessions WHERE session_id = 1").fetchone()) == migrated
        assert [tuple(row) for row in conn.execute("PRAGMA table_xinfo(mining_sessions)")] == first_schema
    finally:
        conn.close()
