# SPDX-License-Identifier: GPL-3.0-or-later
"""Real compressed synthetic seed replacements and their non-loss boundaries."""

from __future__ import annotations

import gzip
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from emerit import alerts, seed
from emerit.app import lock
from emerit.storage import db, repo, schema, usage
from tests.test_database_usage import _external

NOW = datetime(2026, 10, 15, 12, tzinfo=UTC)
STAMP = "2026-10-15T12:00:00Z"


@pytest.fixture(autouse=True)
def frozen(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

    monkeypatch.setattr(seed, "datetime", Clock)
    monkeypatch.setattr(lock, "datetime", Clock)
    monkeypatch.setattr(repo, "now_iso", lambda: STAMP)


def _old(settings, rows=(), *, populated=False):
    conn = db.connect(settings.db_path)
    schema.initialize(conn)
    conn.execute("BEGIN IMMEDIATE")
    for key, value in rows:
        repo.set_meta(conn, key, value)
    if populated:
        repo.upsert_system(conn, 99, "OLD", 0.0, 0.0, 0.0, STAMP)
    conn.execute("CREATE TABLE marker(value TEXT)")
    conn.execute("INSERT INTO marker VALUES('OLD')")
    conn.execute("COMMIT")
    conn.close()


def _incoming(tmp_path, monkeypatch, *, old_schema=False):
    path = tmp_path / "incoming.sqlite"
    conn = db.connect(path)
    with monkeypatch.context() as scope:
        if old_schema:
            scope.setattr(schema, "SCHEMA_VERSION", 49)
        schema.initialize(conn)
    conn.execute("BEGIN IMMEDIATE")
    repo.upsert_system(conn, 7, "NEW", 1.0, 2.0, 3.0, STAMP)
    for key in (
        "ui:absent",
        "ui:roles",
        "fleet:dataset_id",
        "fleet:future",
        "journal_context",
        "retention_signature",
        "ship:type",
        "job:derive:finished_at",
        "seed:declined",
        "seed:installed",
    ):
        repo.set_meta(conn, key, "FOREIGN_PRIVATE")
    repo.set_meta(conn, "import:public-marker", "PUBLIC")
    conn.execute("INSERT INTO journal_files(file_name,first_seen_at) VALUES('SYNTHETIC_PRIVATE',?)", (STAMP,))
    conn.execute(
        "INSERT INTO journal_events(file_id,line_no,byte_offset,timestamp,event,payload,ingested_at)"
        " VALUES(1,1,0,?,'Loadout','{}',?)",
        (STAMP, STAMP),
    )
    conn.execute("COMMIT")
    seed._standalone(conn)
    conn.close()
    received = tmp_path / "incoming.gz"
    received.write_bytes(gzip.compress(path.read_bytes()))
    return received


def _meta(settings):
    conn = db.connect_readonly(settings.db_path)
    try:
        return {
            (row[0], row[1]): (row[2], row[3])
            for row in conn.execute("SELECT typeof(key),key,typeof(value),value FROM meta")
        }
    finally:
        conn.close()


@pytest.mark.skipif(os.name != "nt", reason="Existing replacement is deliberately Windows-only")
def test_actual_replacement_migrates_expunges_and_preserves_raw_local_choices(settings, tmp_path, monkeypatch):
    incoming = _incoming(tmp_path, monkeypatch, old_schema=True)
    original = incoming.read_bytes()
    local = [
        ("ui:roles", b"\xffopaque\x00"),
        ("bgs:goals:v1:99", "{broken document"),
        ("fleet:dataset_id", "invalid UUID retained"),
        ("job:powerplay:finished_at", "ACTIVE"),
        ("job:powerplay:last_ok_at", "PREVIOUS SUCCESS"),
        ("job:powerplay:last_error_at", "RECENT FAILURE"),
        ("job:powerplay:general_finished_at", "GENERAL"),
        ("share:auto", "unknown version"),
    ]
    _old(settings, local, populated=True)
    seed.install_file(settings, incoming, force=True)
    actual = _meta(settings)
    for key, value in local:
        assert actual[("text", key)] == ("blob" if isinstance(value, bytes) else "text", value)
    assert ("text", "ui:absent") not in actual
    assert ("text", "fleet:future") not in actual
    assert ("text", "seed:declined") not in actual
    assert ("text", "seed:installed") not in actual  # No manifest supplied a receipt date.
    assert actual[("text", "import:public-marker")] == ("text", "PUBLIC")
    conn = db.connect_readonly(settings.db_path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION
    assert conn.execute("SELECT name FROM systems").fetchone()[0] == "NEW"
    assert conn.execute("SELECT count(*) FROM journal_events").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM journal_files").fetchone()[0] == 0
    assert "commander_scope" in {row[1] for row in conn.execute("PRAGMA table_info(journal_files)")}
    conn.close()
    assert incoming.read_bytes() == original


@pytest.mark.skipif(os.name != "nt", reason="Existing replacement is deliberately Windows-only")
def test_uncertain_alert_blocks_forced_replacement_and_remains_local(settings, tmp_path, monkeypatch):
    incoming = _incoming(tmp_path, monkeypatch)
    _old(settings, [("ui:roles", "LOCAL")], populated=True)
    conn = db.connect(settings.db_path)
    conn.execute("BEGIN IMMEDIATE")
    repo.reserve_discord_alert(
        conn,
        attempt_id="attempt",
        channel="powerplay",
        webhook_id="123",
        kind="defense",
        key="1",
        address=1,
        label="Synthetic",
        headline="",
        level=1,
        cycle=1,
        reason="nouvelle",
        attempted_at=STAMP,
    )
    conn.execute("COMMIT")
    conn.close()
    with pytest.raises(seed.SeedError, match="alertes Discord"):
        seed.install_file(settings, incoming, force=True)
    conn = db.connect_readonly(settings.db_path)
    try:
        assert repo.discord_alert_intents(conn)[0]["attempt_id"] == "attempt"
        assert conn.execute("SELECT name FROM systems").fetchone()[0] == "OLD"
    finally:
        conn.close()
    assert _meta(settings)[("text", "ui:roles")] == ("text", "LOCAL")


@pytest.mark.skipif(os.name != "nt", reason="Existing replacement is deliberately Windows-only")
@pytest.mark.parametrize("creation", [False, True])
def test_uncertain_final_report_survives_database_replacement(settings, tmp_path, monkeypatch, creation):
    incoming = _incoming(tmp_path, monkeypatch)
    _old(settings, populated=True)
    attempt = {"id": "a" * 32, "at": STAMP, "cycle": 123, "webhook_id": "123"}
    state = alerts.ReportState(message_id="42", cycle=123, last={"content": "Synthetic"}, final_attempt=attempt)
    if creation:
        state.creation_attempt = {
            **attempt,
            "language": "fr",
            "payload": {"content": "Synthetic"},
            "decision": "seen",
        }
        state.creation_attempt["payload_digest"] = alerts._report_creation_digest(state.creation_attempt)
    conn = db.connect(settings.db_path)
    conn.execute("BEGIN IMMEDIATE")
    alerts.save_report(conn, "powerplay", state)
    conn.execute("COMMIT")
    conn.close()
    seed.install_file(settings, incoming, force=True)
    conn = db.connect_readonly(settings.db_path)
    try:
        assert alerts.load_report(conn, "powerplay") == state
        assert conn.execute("SELECT name FROM systems").fetchone()[0] == "NEW"
    finally:
        conn.close()


@pytest.mark.skipif(os.name != "nt", reason="Existing replacement is deliberately Windows-only")
def test_seen_alert_receipt_survives_forced_replacement_without_resending(settings, tmp_path, monkeypatch):
    incoming = _incoming(tmp_path, monkeypatch)
    _old(settings, [("ui:roles", "LOCAL")], populated=True)
    conn = db.connect(settings.db_path)
    conn.execute("BEGIN IMMEDIATE")
    repo.reserve_discord_alert(
        conn,
        attempt_id="attempt",
        channel="powerplay",
        webhook_id="123",
        kind="defense",
        key="1",
        address=1,
        label="Synthetic",
        headline="",
        level=1,
        cycle=1,
        reason="nouvelle",
        attempted_at=STAMP,
    )
    assert alerts.resolve_uncertain_alert(conn, "attempt", seen=True)
    conn.execute("COMMIT")
    original = tuple(repo.share_alerts(conn, "defense")[0])
    conn.close()
    seed.install_file(settings, incoming, force=True)
    conn = db.connect_readonly(settings.db_path)
    try:
        row = repo.share_alerts(conn, "defense")[0]
        assert tuple(row) == original
        current = alerts.Alert(key="1", address=1, label="Synthetic", headline="", level=1, cycle=1)
        assert alerts.decide(row, current, alerts.policy("powerplay", alerts.PowerplayAuto()), NOW) is None
        assert not repo.discord_alert_intents(conn)
    finally:
        conn.close()


@pytest.mark.skipif(os.name != "nt", reason="Existing replacement is deliberately Windows-only")
def test_alert_receipt_restore_failure_never_replaces_original(settings, tmp_path, monkeypatch):
    incoming = _incoming(tmp_path, monkeypatch)
    _old(settings, [("ui:roles", "LOCAL")], populated=True)
    conn = db.connect(settings.db_path)
    conn.execute("BEGIN IMMEDIATE")
    repo.upsert_share_alert(
        conn, "defense", "1", system_address=1, label="Synthetic", headline="", seen_at=STAMP, level=1, cycle=1
    )
    conn.execute("COMMIT")
    conn.close()

    def fail_after_restore(conn, rows):
        original(conn, rows)
        raise seed.seed_preservation.PreservationError("synthetic refusal")

    original = seed.seed_preservation.restore_alert_receipts
    monkeypatch.setattr(seed.seed_preservation, "restore_alert_receipts", fail_after_restore)
    with pytest.raises(seed.SeedError):
        seed.install_file(settings, incoming, force=True)
    conn = db.connect_readonly(settings.db_path)
    try:
        assert repo.share_alerts(conn, "defense")[0]["notified_at"] == STAMP
        assert conn.execute("SELECT name FROM systems").fetchone()[0] == "OLD"
    finally:
        conn.close()


@pytest.mark.parametrize("revision", [None, 2**63 - 1])
def test_installed_seed_starts_its_own_input_revisions(settings, tmp_path, monkeypatch, revision):
    from emerit import ship_role_reader

    incoming = _incoming(tmp_path, monkeypatch)
    path = tmp_path / "incoming.sqlite"
    conn = db.connect(path)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("INSERT INTO ranking_input_changes(domain,owner) VALUES('port',752681)")
    if revision is None:
        conn.execute("DELETE FROM fleet_input_revision")
        conn.execute("DELETE FROM journal_event_revision")
    else:
        conn.execute("UPDATE fleet_input_revision SET revision=?", (revision,))
        conn.execute("UPDATE journal_event_revision SET token=zeroblob(16)")
    conn.commit()
    seed._standalone(conn)
    conn.close()
    incoming.write_bytes(gzip.compress(path.read_bytes()))
    seed.install_file(settings, incoming, force=True)
    conn = db.connect(settings.db_path)
    try:
        before = ship_role_reader.input_revision(conn)
        token = conn.execute("SELECT token FROM journal_event_revision WHERE id=1").fetchone()[0]
        assert len(token) == 16 and token != bytes(16)
        assert conn.execute("SELECT 1 FROM ranking_input_changes LIMIT 1").fetchone() is None
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE systems SET population=7654321 WHERE name='NEW'")
        repo.set_meta(conn, repo.MINING_CAPACITY_META_KEY, "240")
        conn.commit()
        assert ship_role_reader.input_revision(conn) == before + 1
        assert {row[0] for row in conn.execute("SELECT domain FROM ranking_input_changes")} == {"system"}
    finally:
        conn.close()


def test_seed_install_drops_incoming_uncertain_alerts(settings, tmp_path, monkeypatch):
    incoming = _incoming(tmp_path, monkeypatch)
    path = tmp_path / "incoming-with-intent.sqlite"
    path.write_bytes(gzip.decompress(incoming.read_bytes()))
    conn = db.connect(path)
    conn.execute("BEGIN IMMEDIATE")
    repo.reserve_discord_alert(
        conn,
        attempt_id="foreign",
        channel="bgs",
        webhook_id="123",
        kind="approach",
        key="1",
        address=1,
        label="Synthetic",
        headline="",
        level=1,
        cycle=None,
        reason="nouvelle",
        attempted_at=STAMP,
    )
    conn.execute("COMMIT")
    seed._standalone(conn)
    conn.close()
    incoming.write_bytes(gzip.compress(path.read_bytes()))
    seed.install_file(settings, incoming, force=True)
    conn = db.connect_readonly(settings.db_path)
    try:
        assert not repo.discord_alert_intents(conn)
        assert conn.execute("SELECT name FROM systems").fetchone()[0] == "NEW"
    finally:
        conn.close()


@pytest.mark.skipif(os.name != "nt", reason="Existing replacement is deliberately Windows-only")
def test_final_force_check_refuses_a_database_populated_after_the_precheck(settings, tmp_path, monkeypatch):
    incoming = _incoming(tmp_path, monkeypatch)
    _old(settings, [("ui:roles", "LOCAL")])
    monkeypatch.setattr(seed, "database_is_empty", lambda _path: True)
    real = seed._install_gz

    def interleave(*args, **kwargs):
        conn = db.connect(settings.db_path)
        conn.execute("BEGIN IMMEDIATE")
        repo.upsert_system(conn, 99, "LATE_COMMITTED", 0.0, 0.0, 0.0, STAMP)
        conn.execute("COMMIT")
        conn.close()
        return real(*args, **kwargs)

    monkeypatch.setattr(seed, "_install_gz", interleave)
    with pytest.raises(seed.SeedError, match="contient déjà"):
        seed.install_file(settings, incoming)
    assert _meta(settings)[("text", "ui:roles")] == ("text", "LOCAL")


@pytest.mark.skipif(os.name != "nt", reason="Existing replacement is deliberately Windows-only")
def test_external_reader_without_heartbeat_refuses_exchange_and_preserves_settings(settings, tmp_path, monkeypatch):
    incoming = _incoming(tmp_path, monkeypatch)
    _old(settings, [("ui:roles", "LOCAL")])
    with _external(settings.db_path, readonly=True):
        with pytest.raises(seed.SeedError):
            seed.install_file(settings, incoming, force=True)
    assert _meta(settings)[("text", "ui:roles")] == ("text", "LOCAL")


@pytest.mark.skipif(os.name != "nt", reason="Existing replacement is deliberately Windows-only")
@pytest.mark.parametrize("failure", ["migration", "restoration", "rename"])
def test_failures_before_exchange_keep_the_original_settings(settings, tmp_path, monkeypatch, failure):
    incoming = _incoming(tmp_path, monkeypatch)
    _old(settings, [("ui:roles", "LOCAL")], populated=True)
    before = _meta(settings)

    def refuse(*args, **kwargs):
        raise RuntimeError("SYNTHETIC_FAILURE")

    if failure == "migration":
        monkeypatch.setattr(seed.schema, "initialize", refuse)
    elif failure == "restoration":
        monkeypatch.setattr(seed.seed_preservation, "restore", refuse)
    else:
        monkeypatch.setattr(usage, "_rename", refuse)
    with pytest.raises(RuntimeError, match="SYNTHETIC_FAILURE"):
        seed.install_file(settings, incoming, force=True)
    assert _meta(settings) == before
    conn = db.connect_readonly(settings.db_path)
    assert conn.execute("SELECT name FROM systems").fetchone()[0] == "OLD"
    conn.close()


def test_cancel_during_decompression_never_changes_the_old_database(settings, tmp_path, monkeypatch):
    incoming = _incoming(tmp_path, monkeypatch)
    _old(settings, [("ui:roles", "LOCAL")])
    before = settings.db_path.read_bytes()

    def cancel(*args):
        raise seed.SeedError("SYNTHETIC_CANCEL")

    with pytest.raises(seed.SeedError, match="SYNTHETIC_CANCEL"):
        seed.install_file(settings, incoming, force=True, progress=cancel)
    assert settings.db_path.read_bytes() == before


@pytest.mark.skipif(os.name != "nt", reason="Existing replacement is deliberately Windows-only")
def test_cleanup_failure_after_a_received_exchange_cannot_reverse_success(settings, tmp_path, monkeypatch):
    incoming = _incoming(tmp_path, monkeypatch)
    _old(settings, [("ui:roles", "LOCAL")])
    real = Path.unlink

    def cleanup(path, *args, **kwargs):
        if path.name.startswith("seed-input-"):
            raise PermissionError("SYNTHETIC_CLEANUP_FAILURE")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", cleanup)
    assert seed.install_file(settings, incoming, force=True) == ""
    assert _meta(settings)[("text", "ui:roles")] == ("text", "LOCAL")


def test_received_dialog_result_takes_priority_over_late_cancel_without_constructing_qt():
    from emerit.app.welcome_qt import SeedDialog

    outcomes = []
    manifest = seed.Manifest(
        schema_version=schema.SCHEMA_VERSION,
        emerit_version="synthetic",
        built_at=STAMP,
        dump_modified=STAMP,
        center=(0.0, 0.0, 0.0),
        radius_ly=1.0,
        systems=0,
        stations=0,
        markets=0,
        size=0,
        size_gz=0,
        sha256="0" * 64,
    )

    def rejected(*, cancelled=False):
        pytest.fail("A received manifest must win over late cancellation and cleanup error")

    view = SimpleNamespace(
        _state=("", 0, None),
        _thread=None,
        timer=SimpleNamespace(stop=lambda: None),
        result_manifest=manifest,
        cancelled=True,
        error="late cleanup",
        accept=lambda: outcomes.append("installed"),
        _seed_reject=rejected,
    )
    view._seed_accept = lambda: SeedDialog._seed_accept(view)
    SeedDialog._poll(view)
    assert outcomes == ["installed"]
    assert view.result_manifest is manifest and view.cancelled


def test_fetch_resume_belongs_to_one_manifest_and_is_not_cleaned_after_cancel(settings, tmp_path, monkeypatch):
    import hashlib

    incoming = _incoming(tmp_path, monkeypatch)
    body = incoming.read_bytes()
    manifest = {
        "schema_version": schema.SCHEMA_VERSION,
        "sha256": hashlib.sha256(body).hexdigest(),
        "built_at": STAMP,
        "size_gz": len(body),
        "size": len(gzip.decompress(body)),
        "file": seed.SEED_FILE,
    }

    class Client:
        sizes = []

        def get_json(self, url):
            return manifest

        def download(self, url, path, progress):
            existing = path.read_bytes() if path.exists() else b""
            self.sizes.append(len(existing))
            assert body.startswith(existing)
            if len(self.sizes) == 1:
                path.write_bytes(body[:17])
                progress(17, len(body))
            else:
                path.write_bytes(body)
                progress(len(body), len(body))

    def cancel(*args):
        raise seed.SeedError("SYNTHETIC_CANCEL")

    client = Client()
    with pytest.raises(seed.SeedError, match="SYNTHETIC_CANCEL"):
        seed.fetch(settings, "https://allira.space/seed.json", client=client, progress=cancel)
    assert (settings.data_dir / seed.SEED_FILE).read_bytes() == body[:17]
    assert not settings.db_path.exists()
    assert seed.fetch(settings, "https://allira.space/seed.json", client=client).built_at == STAMP
    assert client.sizes == [0, 17]
    assert not (settings.data_dir / seed.SEED_FILE).exists()


def test_install_cannot_read_the_fetch_spool_while_another_fetch_owns_it(settings, tmp_path, monkeypatch):
    incoming = _incoming(tmp_path, monkeypatch)
    settings.data_dir.mkdir()
    spool = settings.data_dir / seed.SEED_FILE
    spool.write_bytes(incoming.read_bytes())
    before = spool.read_bytes()
    with usage.Lease(spool, exclusive=True, timeout=0):
        with pytest.raises(seed.SeedError):
            seed.install_file(settings, spool)
    assert not settings.db_path.exists() and spool.read_bytes() == before


@pytest.mark.skipif(os.name != "nt", reason="Existing replacement is deliberately Windows-only")
def test_preservation_budget_refusal_leaves_the_entire_local_value(settings, tmp_path, monkeypatch):
    incoming = _incoming(tmp_path, monkeypatch)
    raw = b"x" * ((1 << 20) + 1)
    _old(settings, [("ui:large", raw)])
    with pytest.raises(seed.SeedError, match="intégralement"):
        seed.install_file(settings, incoming, force=True)
    assert _meta(settings)[("text", "ui:large")] == ("blob", raw)


def test_actual_incoming_schema_is_checked_even_without_a_manifest(settings, tmp_path, monkeypatch):
    incoming = _incoming(tmp_path, monkeypatch)
    path = tmp_path / "newer.sqlite"
    path.write_bytes(gzip.decompress(incoming.read_bytes()))
    conn = sqlite3.connect(path)
    conn.execute(f"PRAGMA user_version={schema.SCHEMA_VERSION + 1}")
    conn.close()
    incoming.write_bytes(gzip.compress(path.read_bytes()))
    with pytest.raises(seed.SeedError, match="plus récente"):
        seed.install_file(settings, incoming)
    assert not settings.db_path.exists()


@pytest.mark.parametrize("version", [1, 50, 52, 81, schema.SCHEMA_VERSION])
def test_canonical_old_and_current_schema_install_and_keep_sqlite_autoindices(settings, tmp_path, monkeypatch, version):
    path = tmp_path / "canonical.sqlite"
    conn = sqlite3.connect(path, isolation_level=None)
    for target in range(1, version + 1):
        step = schema.MIGRATIONS[target]
        step(conn) if callable(step) else conn.executescript(step)
        conn.execute(f"PRAGMA user_version={target}")
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "INSERT INTO systems(system_address,name,first_seen_at,last_seen_at) VALUES(7,'CANONICAL',?,?)",
        (STAMP, STAMP),
    )
    conn.execute("COMMIT")
    assert any(row[1] == "sqlite_autoindex_meta_1" for row in conn.execute("SELECT * FROM sqlite_master"))
    conn.close()
    incoming = tmp_path / "canonical.gz"
    incoming.write_bytes(gzip.compress(path.read_bytes()))
    seed.install_file(settings, incoming)
    result = db.connect_readonly(settings.db_path)
    assert result.execute("SELECT name FROM systems").fetchone()[0] == "CANONICAL"
    assert result.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION
    assert seed._schema_objects(result) == seed._trusted_schema(schema.SCHEMA_VERSION)
    result.close()


@pytest.mark.parametrize(
    "attack",
    [
        "trigger",
        "view",
        "virtual",
        "check",
        "foreign_key",
        "generated",
        "expression_index",
        "statistics",
        "sequence",
        "equivalent_sql",
    ],
)
def test_noncanonical_schema_is_refused_before_any_private_capture_or_incoming_write(
    settings, tmp_path, monkeypatch, attack
):
    incoming = _incoming(tmp_path, monkeypatch)
    malicious = tmp_path / "malicious.sqlite"
    malicious.write_bytes(gzip.decompress(incoming.read_bytes()))
    conn = sqlite3.connect(malicious, isolation_level=None)
    if attack == "trigger":
        conn.execute(
            "CREATE TRIGGER untrusted AFTER INSERT ON meta WHEN NEW.key='ui:roles'"
            " BEGIN UPDATE systems SET name=NEW.value WHERE system_address=7; END"
        )
    elif attack == "view":
        conn.execute("CREATE VIEW untrusted AS SELECT value FROM meta")
    elif attack == "virtual":
        conn.execute("CREATE VIRTUAL TABLE untrusted USING fts5(value)")
    elif attack in {"check", "foreign_key", "generated"}:
        conn.execute("ALTER TABLE meta RENAME TO replaced_meta")
        if attack == "check":
            conn.execute(
                "CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT NOT NULL"
                " CHECK(value <> 'LOCAL_PRIVATE_ROLE_SENTINEL'))"
            )
        elif attack == "foreign_key":
            conn.execute(
                "CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT NOT NULL REFERENCES systems(name) ON UPDATE CASCADE)"
            )
        else:
            conn.execute(
                "CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT NOT NULL,"
                " untrusted TEXT GENERATED ALWAYS AS(value) STORED)"
            )
        conn.execute("INSERT INTO meta(key,value) SELECT key,value FROM replaced_meta")
        conn.execute("DROP TABLE replaced_meta")
    elif attack == "expression_index":
        conn.execute("CREATE INDEX untrusted ON meta(length(value))")
    elif attack == "statistics":
        conn.execute("ANALYZE")
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='sqlite_stat1'").fetchone()
    elif attack == "sequence":
        conn.execute("CREATE TABLE untrusted(id INTEGER PRIMARY KEY AUTOINCREMENT)")
        conn.execute("DROP TABLE untrusted")
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='sqlite_sequence'").fetchone()
    else:
        conn.execute("PRAGMA writable_schema=ON")
        conn.execute("UPDATE sqlite_master SET sql=replace(sql,'CREATE TABLE','CREATE TABLE ') WHERE name='meta'")
        conn.execute("PRAGMA writable_schema=OFF")
    conn.close()
    incoming.write_bytes(gzip.compress(malicious.read_bytes()))
    _old(settings, [("ui:roles", "LOCAL_PRIVATE_ROLE_SENTINEL")], populated=True)
    before = settings.db_path.read_bytes()
    calls = []

    def private(*args, **kwargs):
        calls.append(True)
        raise AssertionError("Private data must not be read or restored before schema admission")

    monkeypatch.setattr(seed.seed_preservation, "capture", private)
    monkeypatch.setattr(seed.seed_preservation, "restore", private)
    real_connect = db.connect

    def writable(path, *args, **kwargs):
        assert ".seed-" not in path.name, "Incoming writable connection preceded schema admission"
        return real_connect(path, *args, **kwargs)

    monkeypatch.setattr(db, "connect", writable)
    with pytest.raises(seed.SeedError, match="format de la base"):
        seed.install_file(settings, incoming, force=True)
    assert calls == [] and settings.db_path.read_bytes() == before
    assert _meta(settings)[("text", "ui:roles")] == ("text", "LOCAL_PRIVATE_ROLE_SENTINEL")


def test_schema_is_readmitted_after_migration_before_private_data(settings, tmp_path, monkeypatch):
    incoming = _incoming(tmp_path, monkeypatch, old_schema=True)
    _old(settings, [("ui:roles", "LOCAL_PRIVATE_ROLE_SENTINEL")], populated=True)
    before = settings.db_path.read_bytes()
    initialize = schema.initialize

    def altered(conn):
        initialize(conn)
        conn.execute("CREATE VIEW unexpected_after_migration AS SELECT value FROM meta")

    monkeypatch.setattr(schema, "initialize", altered)
    with pytest.raises(seed.SeedError, match="format de la base"):
        seed.install_file(settings, incoming, force=True)
    assert settings.db_path.read_bytes() == before
