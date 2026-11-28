# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Real SQLite transfer tests with invented settings, never a player's database."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from emerit import seed_preservation as preservation
from emerit.storage import schema


def _database(path: Path, rows=(), *, value_type="TEXT", factory=sqlite3.Connection, encoding="UTF-8"):
    conn = sqlite3.connect(path, isolation_level=None, factory=factory)
    assert encoding in {"UTF-8", "UTF-16le", "UTF-16be"}
    conn.execute(f"PRAGMA encoding='{encoding}'")
    conn.execute(f"CREATE TABLE meta (key TEXT PRIMARY KEY, value {value_type} NOT NULL)")
    conn.execute("BEGIN IMMEDIATE")
    conn.executemany("INSERT INTO meta VALUES (?, ?)", rows)
    conn.execute("COMMIT")
    return conn


def _raw(conn):
    return {
        (row[0], row[1]): (row[2], row[3])
        for row in conn.execute("SELECT typeof(key), key, typeof(value), value FROM meta")
    }


def test_alert_receipts_are_bounded_before_payload_read_and_restored_losslessly():
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as source:
        source.executescript(schema.DDL_V32)
        source.execute("PRAGMA user_version=32")
        source.execute("BEGIN IMMEDIATE")
        source.execute(
            "INSERT INTO share_alerts(kind,alert_key,label,headline,level,active,first_seen_at,last_seen_at,notified_at) "
            "VALUES (?,?,?,?,?,1,?,?,?)",
            ("defense", "1", "Synthetic", b"\xff\x00", 2, "first", "last", "sent"),
        )
        source.execute("COMMIT")
        statements = []
        source.set_trace_callback(statements.append)
        with pytest.raises(preservation.PreservationError, match="value exceeds"):
            preservation.capture_alert_receipts(source, limits=preservation.Limits(value_bytes=8))
        assert not any("SELECT kind, alert_key" in sql for sql in statements)
        rows = preservation.capture_alert_receipts(source)
        with closing(sqlite3.connect(":memory:", isolation_level=None)) as target:
            target.executescript(schema.DDL_V32)
            target.execute("PRAGMA user_version=32")
            target.execute("BEGIN IMMEDIATE")
            preservation.restore_alert_receipts(target, rows)
            target.execute("COMMIT")
            assert preservation.capture_alert_receipts(target) == rows
            assert target.execute("SELECT typeof(headline) FROM share_alerts").fetchone()[0] == "blob"


def test_alert_receipts_preserve_keys_when_database_encodings_sort_differently():
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as source:
        source.execute("PRAGMA encoding='UTF-16le'")
        source.executescript(schema.DDL_V32)
        source.execute("PRAGMA user_version=32")
        source.execute("BEGIN IMMEDIATE")
        source.executemany(
            "INSERT INTO share_alerts(kind,alert_key,label,first_seen_at,last_seen_at) VALUES ('defense',?,'s','a','b')",
            [("Ā",), ("z",)],
        )
        source.execute("COMMIT")
        rows = preservation.capture_alert_receipts(source)
        with closing(sqlite3.connect(":memory:", isolation_level=None)) as target:
            target.executescript(schema.DDL_V32)
            target.execute("PRAGMA user_version=32")
            target.execute("BEGIN IMMEDIATE")
            preservation.restore_alert_receipts(target, rows)
            target.execute("COMMIT")
            assert {row[1] for row in preservation.capture_alert_receipts(target)} == {"Ā", "z"}


def test_alert_receipt_limits_refuse_the_whole_capture():
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as source:
        source.executescript(schema.DDL_V32)
        source.execute("PRAGMA user_version=32")
        source.execute("BEGIN IMMEDIATE")
        source.execute(
            "INSERT INTO share_alerts(kind,alert_key,label,first_seen_at,last_seen_at) VALUES ('defense','1','s','a','b')"
        )
        source.execute("COMMIT")
        with pytest.raises(preservation.PreservationError, match="row budget"):
            preservation.capture_alert_receipts(source, limits=preservation.Limits(rows=0))
        with pytest.raises(preservation.PreservationError, match="byte budget"):
            preservation.capture_alert_receipts(source, limits=preservation.Limits(total_bytes=1))


def test_pre_alert_schema_has_no_receipts_to_preserve():
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as source:
        source.execute("PRAGMA user_version=31")
        assert preservation.capture_alert_receipts(source) == ()


def test_named_choices_survive_without_decoding_and_absence_never_uses_the_seed(tmp_path):
    rows = [
        ("ui:ship_roles", '{"version":999,"unknown":true}'),
        ("ui:broken", "{bad json"),
        ("ui:empty", ""),
        ("bgs:goals:v1:7", '{"deleted":true,"revision":12}'),
        ("squadron:history", "invalid but retained"),
        ("share:webhook:activity", b"\x00\xffsynthetic ciphertext"),
        ("share:language:activity", "en"),
        ("share:auto", b"opaque"),
        ("share:activity:signature", "signature"),
        ("share:report:powerplay", "old report"),
        ("fleet:dataset_id", "invalid UUID retained exactly"),
        *((key, f"synthetic:{index}") for index, key in enumerate(sorted(preservation.PRESERVED_KEYS))),
    ]
    rows = list(dict(rows).items())
    excluded = [
        ("fleet:other", "private projection"),
        ("journal_context", "private context"),
        ("retention_signature", "old replay"),
        ("ground:route", "outside the transfer contract"),
        ("share:other", "outside the transfer contract"),
        ("job:unrelated:finished_at", "outside the transfer contract"),
        ("UI:upper", "case sensitive"),
    ]
    with closing(_database(tmp_path / "old.sqlite", rows + excluded)) as source:
        before = _raw(source)
        snapshot = preservation.capture(source)
        with closing(
            _database(
                tmp_path / "stage.sqlite",
                [(key, "seed must not win") for key, _ in rows]
                + [
                    ("ui:absent", "seed must not supply this choice"),
                    ("public:catalogue", "kept"),
                ],
            )
        ) as target:
            target.execute("BEGIN IMMEDIATE")
            preservation.restore(target, snapshot)
            target.execute("COMMIT")
            actual = _raw(target)
            assert actual.pop(("text", "public:catalogue")) == ("text", "kept")
            assert actual == {key: value for key, value in before.items() if key[1] in dict(rows)}
            assert _raw(source) == before


@pytest.mark.parametrize("uuid", [None, "not-a-uuid", "01f3e488-25c3-4572-916f-ea24df981d49"])
def test_uuid_absent_invalid_or_valid_is_never_invented(tmp_path, uuid):
    with closing(_database(tmp_path / "old.sqlite", [] if uuid is None else [("fleet:dataset_id", uuid)])) as source:
        snapshot = preservation.capture(source)
        with closing(_database(tmp_path / "stage.sqlite", [("fleet:dataset_id", "foreign")])) as target:
            target.execute("BEGIN IMMEDIATE")
            preservation.restore(target, snapshot)
            target.execute("COMMIT")
            row = target.execute("SELECT value FROM meta WHERE key='fleet:dataset_id'").fetchone()
            assert row == (uuid,) if uuid is not None else row is None


def test_incoming_private_metadata_is_expunged_separately_from_public_neighbours(tmp_path):
    private = [
        *[(prefix + "example", "foreign") for prefix in preservation.PRIVATE_PREFIXES],
        *[(key, "foreign") for key in preservation.PRIVATE_KEYS],
        (b"opaque binary key", "unadmitted"),
    ]
    public = [("bgs:goals:other", "public"), ("public:import", "catalogue"), ("uiish", "public")]
    with closing(_database(tmp_path / "stage.sqlite", list(dict(private + public).items()))) as conn:
        conn.execute("BEGIN IMMEDIATE")
        preservation.purge_private_meta(conn)
        conn.execute("COMMIT")
        assert dict(conn.execute("SELECT key, value FROM meta")) == dict(public)


def test_raw_binary_key_and_value_keep_their_sqlite_types(tmp_path):
    rows = [(b"ui:binary-key", b"\xff\x00"), ("ui:texte-é", "déclaré")]
    with closing(_database(tmp_path / "old.sqlite", rows)) as source:
        snapshot = preservation.capture(source)
        with closing(_database(tmp_path / "stage.sqlite")) as target:
            target.execute("BEGIN IMMEDIATE")
            preservation.restore(target, snapshot)
            target.execute("COMMIT")
            assert _raw(target) == _raw(source)


def test_size_check_precedes_any_payload_read_and_counts_utf8_bytes(tmp_path):
    with closing(_database(tmp_path / "old.sqlite", [("ui:a", "éé")])) as source:
        statements = []
        source.set_trace_callback(statements.append)
        assert (
            preservation.capture(source, limits=preservation.Limits(value_bytes=4, total_bytes=8)).values[0].value
            == "éé"
        )
        statements.clear()
        with pytest.raises(preservation.PreservationError, match="value budget"):
            preservation.capture(source, limits=preservation.Limits(value_bytes=3))
        assert not any("WITH admitted" in sql for sql in statements)
        with pytest.raises(preservation.PreservationError, match="byte budget"):
            preservation.capture(source, limits=preservation.Limits(value_bytes=4, total_bytes=7))


def test_row_sentinel_refuses_the_entire_capture(tmp_path):
    with closing(_database(tmp_path / "old.sqlite", [(f"ui:{index}", "") for index in range(10_001)])) as source:
        with pytest.raises(preservation.PreservationError, match="row budget"):
            preservation.capture(source)
        source.execute("DELETE FROM meta WHERE key='ui:10000'")
        assert len(preservation.capture(source).values) == 10_000


def test_total_budget_includes_keys_and_exact_value_limit(tmp_path):
    size = 1 << 20
    with closing(_database(tmp_path / "old.sqlite", [("ui:a", b"x" * size)])) as source:
        assert (
            preservation.capture(source, limits=preservation.Limits(total_bytes=size + 4)).values[0].value_bytes == size
        )
        with pytest.raises(preservation.PreservationError, match="byte budget"):
            preservation.capture(source, limits=preservation.Limits(total_bytes=size + 3))
        source.execute("UPDATE meta SET value=?", (b"x" * (size + 1),))
        with pytest.raises(preservation.PreservationError, match="value budget"):
            preservation.capture(source)


def test_restore_refuses_type_coercion_and_the_caller_can_roll_back(tmp_path):
    with closing(_database(tmp_path / "old.sqlite", [("ui:number", 17)], value_type="")) as source:
        snapshot = preservation.capture(source)
        with closing(_database(tmp_path / "stage.sqlite", [("ui:original", "retained on rollback")])) as target:
            before = _raw(target)
            target.execute("BEGIN IMMEDIATE")
            with pytest.raises(preservation.PreservationError, match="restored losslessly"):
                preservation.restore(target, snapshot)
            target.execute("ROLLBACK")
            assert _raw(target) == before


def test_restore_and_purge_require_the_installers_transaction(tmp_path):
    with closing(_database(tmp_path / "stage.sqlite")) as conn:
        with pytest.raises(preservation.PreservationError, match="transaction"):
            preservation.restore(conn, preservation.Snapshot((), preservation.Limits()))
        with pytest.raises(preservation.PreservationError, match="transaction"):
            preservation.purge_private_meta(conn)


def test_concurrent_growth_is_refused_before_receiving_the_larger_payload(tmp_path):
    class Interleaved(sqlite3.Connection):
        writer = None
        payload_reads = 0

        def execute(self, sql, parameters=()):
            if sql.startswith("WITH admitted"):
                self.payload_reads += 1
                self.writer.execute("UPDATE meta SET value=?", (b"x" * (2 << 20),))
            return super().execute(sql, parameters)

    path = tmp_path / "old.sqlite"
    with closing(_database(path, [("ui:a", "small")], factory=Interleaved)) as source:
        source.execute("PRAGMA journal_mode=WAL")
        with closing(sqlite3.connect(path, isolation_level=None)) as writer:
            source.writer = writer
            with pytest.raises(preservation.PreservationError, match="changed during capture"):
                preservation.capture(source)
            assert source.payload_reads == 1
            assert writer.execute("SELECT length(value) FROM meta").fetchone()[0] == 2 << 20


@pytest.mark.parametrize(
    ("source_encoding", "target_encoding"),
    [("UTF-16le", "UTF-8"), ("UTF-16be", "UTF-8"), ("UTF-8", "UTF-16le"), ("UTF-8", "UTF-16be")],
)
def test_text_survives_a_database_encoding_change_with_its_raw_value_and_type(
    tmp_path, source_encoding, target_encoding
):
    rows = [("ui:équipement", "déclaré\x00日本語 🚀"), (b"ui:binary", b"\x00\xff")]
    with closing(_database(tmp_path / "old.sqlite", rows, encoding=source_encoding)) as source:
        snapshot = preservation.capture(source)
        with closing(_database(tmp_path / "stage.sqlite", encoding=target_encoding)) as target:
            target.execute("BEGIN IMMEDIATE")
            preservation.restore(target, snapshot)
            target.execute("COMMIT")
            assert _raw(target) == _raw(source)
