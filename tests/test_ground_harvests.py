# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic migration and projection witnesses for native surface harvests."""

import gzip
import os
import sqlite3
from contextlib import closing

import pytest

from emerit import ground, seed
from emerit.storage import db, ground_harvests, ranking_revisions, repo, schema, usage

STAMP = "2026-10-15T12:00:00Z"


@pytest.fixture
def old(monkeypatch):
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as conn:
        conn.row_factory = sqlite3.Row
        with monkeypatch.context() as patch:
            patch.setattr(schema, "SCHEMA_VERSION", 81)
            schema.initialize(conn)
        with db.write_transaction(conn):
            repo.ingest_journal_batch(conn, "synthetic", [], 50, 50, 3)
            for reason in ("harvest", "note"):
                repo.insert_ground_sample(
                    conn, STAMP, reason, 7, "Center 1", 1, 2, 3, 4, 1000000, "srv", "iridium", 5, (STAMP, STAMP)
                )
            repo.freeze_ground_letters(conn, 7, "Center 1", 150, 500, STAMP)
        yield conn


@pytest.fixture
def legacy_profile(old, settings):
    with closing(db.connect(settings.db_path)) as target:
        old.backup(target)
    return settings


@pytest.mark.parametrize("entry", ["prepare", "cli", "decline", "writer"])
def test_a_live_v81_connection_blocks_migration_without_a_heartbeat(legacy_profile, entry):
    from emerit import cli, collector
    from emerit.storage.writer import Writer

    settings = legacy_profile
    path = settings.db_path
    with closing(db.connect(path)) as previous:
        assert previous.execute("PRAGMA user_version").fetchone()[0] == 81
        if entry == "writer":
            writer = Writer(path)
            writer.start()
            try:
                assert writer.wait_ready(10)
                assert isinstance(writer.startup_error, usage.LeaseBusy)
            finally:
                writer.stop()
        else:
            with pytest.raises(usage.LeaseBusy):
                if entry == "prepare":
                    collector.prepare_database(settings)
                elif entry == "cli":
                    with closing(cli._open_database(settings)):
                        pass
                else:
                    seed.decline(settings)
        assert previous.execute("PRAGMA user_version").fetchone()[0] == 81
        assert "ordinal" not in {row[1] for row in previous.execute("PRAGMA table_info(ground_samples)")}
        assert repo.get_meta(previous, seed.DECLINED_META_KEY) is None
    collector.prepare_database(settings)
    with closing(db.connect_readonly(path)) as current:
        assert current.execute("PRAGMA user_version").fetchone()[0] == 82
        collector.prepare_database(settings)
        assert current.execute("SELECT COUNT(*) FROM ground_samples").fetchone()[0] == 2


@pytest.mark.skipif(os.name != "nt", reason="Windows handle sharing")
@pytest.mark.parametrize("mode", ["ro", "rw"])
def test_open_sqlite_client_outside_emerit_also_blocks_windows_upgrade(legacy_profile, mode):
    path = legacy_profile.db_path
    with closing(sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True)) as other:
        assert other.execute("PRAGMA user_version").fetchone()[0] == 81
        with pytest.raises(db.MigrationBusy):
            seed.decline(legacy_profile)
        assert other.execute("PRAGMA user_version").fetchone()[0] == 81
    seed.decline(legacy_profile)
    with closing(db.connect_readonly(path)) as current:
        assert current.execute("PRAGMA user_version").fetchone()[0] == 82
        assert repo.get_meta(current, seed.DECLINED_META_KEY)


def test_cli_refusal_explains_how_to_free_the_database(legacy_profile, capsys):
    from emerit import cli

    path = legacy_profile.db_path
    with closing(db.connect_readonly(path)) as previous:
        args = ["--no-env-file", "--data-dir", str(path.parent), "prune"]
        assert cli.main(args) == 4
        assert capsys.readouterr().out.strip() == db.MigrationBusy.template
        assert previous.execute("PRAGMA user_version").fetchone()[0] == 81


def test_a_future_version_is_still_refused_without_changing_it(legacy_profile):
    path = legacy_profile.db_path
    with closing(db.connect(path)) as other:
        other.execute("PRAGMA user_version=9999")
        with pytest.raises(RuntimeError, match="9999"):
            db.connect_initialized(path)
        assert other.execute("PRAGMA user_version").fetchone()[0] == 9999
    with usage.Lease(path, exclusive=True, timeout=0):
        pass


def test_failed_engine_start_does_not_keep_the_job_connection(legacy_profile, monkeypatch):
    from emerit.app.engine import AppEngine

    path = legacy_profile.db_path
    engine = AppEngine(legacy_profile, enable_journal=False, enable_eddn=False)
    error = RuntimeError("synthetic application failure")

    def fail(conn):
        assert conn is engine._job_conn
        raise error

    monkeypatch.setattr(engine, "_capture_starter_data", fail)
    with pytest.raises(RuntimeError) as caught:
        engine.start()
    assert caught.value is error and error.__traceback__ is not None
    with usage.Lease(path, exclusive=True, timeout=0):
        assert engine._job_conn is None


@pytest.mark.parametrize("stage", ["before_exclusive", "before_shared"])
@pytest.mark.parametrize("change", ["missing", "replacement", "version"])
def test_profile_handoff_refuses_a_changed_database(legacy_profile, monkeypatch, stage, change):
    path = legacy_profile.db_path
    alternate = path.with_name("replacement.sqlite")
    with closing(db.connect(alternate)) as conn:
        with closing(db.connect_readonly(path)) as original:
            original.backup(conn)
        if stage == "before_shared":
            schema.initialize(conn)
    new_version = 80 if stage == "before_exclusive" else 81
    transitions = []

    def lease(target, **kwargs):
        exclusive = kwargs.get("exclusive", False)
        if exclusive:
            transitions.append("before_exclusive")
        elif transitions == ["before_exclusive"]:
            transitions.append("before_shared")
        else:
            return usage.Lease(target, **kwargs)
        if transitions[-1] == stage:
            if change == "replacement":
                alternate.replace(path)
            elif change == "missing":
                path.unlink()
            else:
                with closing(sqlite3.connect(path)) as other:
                    other.execute(f"PRAGMA user_version={new_version}")
        return usage.Lease(target, **kwargs)

    monkeypatch.setattr(db, "Lease", lease)
    with pytest.raises(usage.DatabaseChanged):
        seed.decline(legacy_profile)
    assert transitions[-1] == stage
    if change == "missing":
        assert not path.exists()
    else:
        expected = 81 if stage == "before_exclusive" else 82
        with closing(db.connect_readonly(path)) as conn:
            expected_version = new_version if change == "version" else expected
            assert conn.execute("PRAGMA user_version").fetchone()[0] == expected_version
            assert repo.get_meta(conn, seed.DECLINED_META_KEY) is None


@pytest.mark.parametrize("failure", ["migration", "validation", "dataset"])
def test_writer_startup_error_releases_its_lease_with_the_traceback_alive(legacy_profile, monkeypatch, failure):
    from emerit import fleet
    from emerit.storage.writer import Writer

    path = legacy_profile.db_path
    if failure != "migration":
        with closing(db.connect_initialized(path)):
            pass
    error = RuntimeError("synthetic startup failure")

    def refuse(conn):
        if failure == "dataset":
            assert conn.in_transaction
        raise error

    if failure == "dataset":
        monkeypatch.setattr(fleet, "initialize_dataset", refuse)
    else:
        monkeypatch.setattr(schema, "initialize", refuse)
    writer = Writer(path)
    writer.start()
    try:
        assert writer.wait_ready(10)
        assert writer.startup_error is error and error.__traceback__ is not None
        with usage.Lease(path, exclusive=True, timeout=0) as lease:
            with closing(db.connect(path, _lease=lease)) as reopened:
                with db.write_transaction(reopened):
                    expected = 81 if failure == "migration" else 82
                    assert reopened.execute("PRAGMA user_version").fetchone()[0] == expected
    finally:
        writer.stop()


def test_startup_reopens_an_existing_v82_profile_without_losing_simultaneous_harvests(old, settings):
    from emerit.collector import prepare_database

    schema.migrate_v82(old)
    with db.write_transaction(old):
        old.execute(
            "INSERT INTO ground_samples(at,reason,body_name,latitude,longitude,ordinal,commander_scope,tonnes,mineral_tonnes)"
            " VALUES(?,'harvest','Center 1',1,2,1,'synthetic',2,?)",
            (STAMP, '{"iridium":1,"platinum":1}'),
        )
    expected = [tuple(row) for row in old.execute("SELECT * FROM ground_samples ORDER BY reason,ordinal")]
    settings.data_dir.mkdir()
    with closing(db.connect(settings.db_path)) as target:
        old.backup(target)
    prepare_database(settings)
    with closing(db.connect_readonly(settings.db_path)) as reader:
        assert reader.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION
        assert reader.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert reader.execute("SELECT ground_line FROM journal_files").fetchone()[0] == 3
        assert [
            tuple(row) for row in reader.execute("SELECT * FROM ground_samples ORDER BY reason,ordinal")
        ] == expected


def test_v82_keeps_legacy_values_letters_and_file_progress_and_restores_triggers(old):
    before = [dict(row) for row in repo.ground_samples(old, 7)]
    letters = [tuple(row) for row in repo.ground_letters(old, 7)]
    assert len(before) == 2 and letters
    schema.initialize(old)
    schema.initialize(old)
    schema.migrate_v82(old)
    assert old.execute("PRAGMA user_version").fetchone()[0] == 82
    assert old.execute("SELECT ground_line FROM journal_files").fetchone()[0] == 3
    assert [tuple(row) for row in repo.ground_letters(old, 7)] == letters
    for previous, row in zip(before, repo.ground_samples(old, 7), strict=True):
        assert dict(row) == dict(previous, ordinal=0, commander_scope=None, body_id=None, mineral_tonnes=None)
        sample = ground.sample_from_row(dict(row))
        assert sample.key == STAMP and sample.minerals == (("iridium", 5),)
    assert ranking_revisions.available(old)
    assert [r[2] for r in old.execute("PRAGMA index_info(idx_ground_samples_body)")] == [
        "system_address",
        "body_name",
        "at",
    ]

    def revision():
        return old.execute("SELECT revision FROM ranking_input_changes WHERE domain='shared' AND owner=0").fetchone()[0]

    with db.write_transaction(old):
        previous = revision()
        for sql in (
            "INSERT INTO ground_samples(at,reason,body_name,latitude,longitude,ordinal)"
            " SELECT at,reason,body_name,latitude,longitude,1 FROM ground_samples WHERE reason='harvest'",
            "UPDATE ground_samples SET mineral_tonnes='{}' WHERE ordinal=1",
            "DELETE FROM ground_samples WHERE ordinal=1",
        ):
            old.execute(sql)
            assert revision() > previous
            previous = revision()


def test_v82_rolls_back_table_replacement_and_trigger_loss(old, monkeypatch):
    before = [tuple(row) for row in old.execute("SELECT * FROM ground_samples")]

    def interrupted(conn):
        assert "ordinal" in {r[1] for r in conn.execute("PRAGMA table_info(ground_samples)")}
        raise sqlite3.OperationalError("synthetic interrupt")

    with monkeypatch.context() as patch:
        patch.setattr(ranking_revisions, "install", interrupted)
        with pytest.raises(sqlite3.OperationalError, match="synthetic interrupt"):
            schema.initialize(old)
    assert old.execute("PRAGMA user_version").fetchone()[0] == 81
    assert not old.in_transaction and ranking_revisions.available(old)
    assert [tuple(row) for row in old.execute("SELECT * FROM ground_samples")] == before
    schema.initialize(old)
    assert ranking_revisions.available(old)


def test_seed_removes_untrusted_harvest_cursor_and_rows_and_protects_local_history(settings, tmp_path):
    source = tmp_path / "synthetic.sqlite"
    with closing(db.connect(source)) as conn:
        schema.initialize(conn)
        with db.write_transaction(conn):
            repo.set_meta(conn, ground_harvests.CURSOR, "private")
        with closing(db.connect_readonly(source)) as reader:
            assert seed.automatic_offer_admission(reader) == seed.AutomaticOfferAdmission(
                "protected", "personal_history"
            )
        with db.write_transaction(conn):
            repo.ingest_journal_batch(conn, "synthetic", [], 40, 40, 2)
            conn.execute("UPDATE journal_files SET ground_line=2")
            conn.execute(
                "INSERT INTO ground_samples(at,reason,body_name,latitude,longitude,ordinal,commander_scope,tonnes,mineral_tonnes)"
                " VALUES(?,'harvest','Center 1',1,2,1,'synthetic',2,?)",
                (STAMP, '{"iridium":1,"platinum":1}'),
            )
        seed._standalone(conn)
    archive = tmp_path / "synthetic.gz"
    archive.write_bytes(gzip.compress(source.read_bytes()))
    seed.install_file(settings, archive)
    with closing(db.connect_readonly(settings.db_path)) as installed:
        assert not installed.execute("SELECT 1 FROM journal_files").fetchall()
        assert not installed.execute("SELECT 1 FROM ground_samples").fetchall()
        assert repo.get_meta(installed, ground_harvests.CURSOR) is None
        assert ranking_revisions.available(installed)


@pytest.mark.parametrize("invalid", ['{"iridium":3}', '{"iridium":-1}', '{"iridium":true}', "[]", "broken"])
def test_invalid_split_never_attributes_a_mineral(invalid):
    sample = ground.sample_from_row(
        dict(at=STAMP, body_name="Center 1", latitude=0, longitude=0, tonnes=2, mineral_tonnes=invalid)
    )
    assert not sample.minerals
    assert ground.harvest_summary([sample], None)["tonnes"] == 2


def test_harvest_identity_does_not_rescan_every_sample_per_row(conn):
    with db.write_transaction(conn):
        conn.executemany(
            "INSERT INTO ground_samples(at,reason,system_address,body_name,body_id,latitude,longitude,tonnes,ordinal)"
            " VALUES(?,'harvest',7,'Center 1',?,1,2,1,?)",
            ((STAMP, 1 if i % 2 else None, i) for i in range(1000)),
        )
    # Bound SQLite work, independent of host load. A pairwise comparison of
    # these 1,000 observations takes several million VM instructions.
    steps = 0

    def progress():
        nonlocal steps
        steps += 1
        return steps > 1000

    conn.set_progress_handler(progress, 1000)
    try:
        assert len(repo.ground_samples(conn, 7)) == 1000
    finally:
        conn.set_progress_handler(None, 0)


def test_two_separate_harvests_at_one_time_select_only_their_own_rig():
    first = ground.Sample(STAMP, "Center 1", 0, 0, "iridium", 1, 1000000)
    second = ground.Sample(STAMP, "Center 1", 0, 0.02, "platinum", 1, 1000000, ordinal=1)
    rows = ground.body_rows([ground.Spot(1, "Center 1", 3, 0, 0)], [first, second])
    assert len(rows) == 1 and rows[0]["harvest"]["drills"] == 2
    assert ground.working_rigs_by_commodity(rows, None, 4) == {"iridium": 1, "platinum": 1}
    assert [child["harvest"]["drills"] for child in rows[0]["children"]] == [1, 1]


@pytest.mark.parametrize("tonnes", [1, 3])
def test_distinct_ores_at_one_deposit_keep_their_tonnage_without_a_primary_ore(tonnes):
    samples = [
        ground.Sample(STAMP, "Center 1", 0, 0, "iridium", tonnes, 1000000),
        ground.Sample("2026-10-15T12:01:00Z", "Center 1", 0, 0, "monazite", 1, 1000000),
    ]
    (row,) = ground.body_rows([], samples)
    (child,) = row["children"]
    assert child["harvest"]["harvests"] == 2
    assert dict(child["harvest"]["commodities"]) == {"iridium": tonnes, "monazite": 1}
    assert child["commodity"] is None


def test_same_second_interleaved_ores_never_count_the_same_rig_twice():
    samples = [
        ground.Sample(STAMP, "Center 1", 0, 0, ore, 1, 1000000, ordinal=i)
        for i, ore in enumerate(("iridium", "monazite", "iridium"))
    ]
    rows = ground.body_rows([], samples)
    assert rows[0]["harvest"]["drills"] == 1
    assert ground.working_rigs_by_commodity(rows, None, 4) == {"iridium": 1, "monazite": 1}
