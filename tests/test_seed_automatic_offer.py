# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Automatic offers require fresh local proof, independently of explicit CLI force."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import socket
import sqlite3
from contextlib import closing
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from emerit import seed, seed_preservation
from emerit.app import lock
from emerit.config import Settings
from emerit.storage import db, repo, schema, usage

NOW = datetime(2026, 10, 23, 15, tzinfo=UTC)
STAMP = "2026-10-23T15:00:00Z"
URL = "https://allira.space/synthetic-seed.json"

# Independent contract witnesses, including choices outside seed.PRIVATE_TABLES.
PROTECTED = [
    *[
        (name, "personal_history")
        for name in (
            "journal_files",
            "journal_events",
            "market_snapshots",
            "system_visits",
            "mining_sessions",
            "sales",
            "handins",
            "bounties",
            "donations",
            "res_notes",
            "system_penalties",
            "penalty_readings",
            "system_focus",
            "ground_samples",
            "ground_spots",
            "ground_deposits",
            "ground_sortie_resumptions",
            "ground_sorties",
            "ground_letters",
        )
    ],
    *[
        (name, "local_choices")
        for name in (
            "strategy_targets",
            "tracked_powers",
            "tracked_zone",
            "archive_days",
            "archive_zone_replays",
            "share_alerts",
            "discord_alert_intents",
        )
    ],
    *[
        (name, "local_history")
        for name in (
            "collector_runs",
            "superseded_faction_presences",
            "current_faction_state_evidence",
            "station_owner_changes",
            "source_requests",
            "job_runs",
            "candidate_runs",
            "candidates",
        )
    ],
]
MIXED = [
    "systems",
    "pp_observations",
    "stations",
    "signal_sightings",
    "ring_signals",
    "body_rings",
    "markets",
    "market_observations",
    "eddn_stats",
    "site_catalog",
    "community_goals",
    "bodies",
    "system_factions",
    "system_faction_rosters",
    "partial_faction_reports",
    "commodity_means",
    "faction_history",
    "conflict_history",
    "factions",
]


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

    def no_network(*_args, **_kwargs):
        raise AssertionError("Synthetic automatic-offer tests never use the network")

    monkeypatch.setattr(seed, "datetime", Frozen)
    monkeypatch.setattr(lock, "datetime", Frozen)
    monkeypatch.setattr(repo, "now_iso", lambda: STAMP)
    monkeypatch.setattr(socket, "socket", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)


def local(settings: Settings, rows=(), *, table: str | None = None) -> None:
    """Create only a synthetic canonical source; orphan witnesses remain protected."""
    conn = db.connect(settings.db_path)
    try:
        schema.initialize(conn)
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("BEGIN IMMEDIATE")
        conn.executemany("INSERT INTO meta(key,value) VALUES(?,?)", rows)
        if table is not None:
            columns = conn.execute(f"PRAGMA table_info({table})").fetchall()
            names, values = [], []
            for column in columns:
                _, name, kind, required, default, _ = tuple(column)
                if required and default is None:
                    names.append(name)
                    values.append(1 if "INT" in kind.upper() else 1.0 if "REAL" in kind.upper() else "SYNTHETIC")
            if names:
                conn.execute(f"INSERT INTO {table} ({','.join(names)}) VALUES ({','.join('?' for _ in names)})", values)
            else:
                conn.execute(f"INSERT INTO {table} DEFAULT VALUES")
        conn.execute("COMMIT")
        seed._standalone(conn)
    finally:
        conn.close()


def read(settings: Settings) -> seed.AutomaticOfferAdmission:
    conn = db.connect_readonly(settings.db_path)
    try:
        return seed.automatic_offer_admission(conn)
    finally:
        conn.close()


def meta(settings: Settings) -> dict[Any, Any]:
    conn = db.connect_readonly(settings.db_path)
    try:
        return dict(conn.execute("SELECT key,value FROM meta").fetchall())
    finally:
        conn.close()


def published(settings: Settings, tmp_path: Path):
    incoming = replace(settings, data_dir=tmp_path / "published")
    local(incoming, table="systems")
    raw = incoming.db_path.read_bytes()
    payload = gzip.compress(raw)
    manifest = seed.Manifest(
        schema.SCHEMA_VERSION,
        "0.0.0",
        STAMP,
        STAMP,
        (0.0, 0.0, 0.0),
        1.0,
        1,
        0,
        0,
        len(raw),
        len(payload),
        hashlib.sha256(payload).hexdigest(),
    )

    class Client:
        def __init__(self):
            self.calls = []
            self.after_download = None

        def get_json(self, _url):
            self.calls.append("manifest")
            return json.loads(manifest.to_json())

        def download(self, _url, path, *, progress=None):
            self.calls.append("download")
            path.write_bytes(payload)
            if self.after_download is not None:
                self.after_download()
            if progress is not None:
                progress(len(payload), len(payload))

    return manifest, Client()


def test_absence_is_observed_without_a_database_or_reader(settings, monkeypatch):
    calls = []
    monkeypatch.setattr(db, "connect_readonly", lambda *_args, **_kwargs: calls.append(True))
    assert seed.automatic_offer_status(settings) == seed.AutomaticOfferAdmission("eligible", "database_absent")
    assert not settings.db_path.exists() and not calls


def test_empty_canonical_source_is_not_described_as_absent(settings):
    local(settings)
    result = seed.automatic_offer_status(settings)
    assert result == seed.AutomaticOfferAdmission("eligible", "only_preserved_choices")
    with pytest.raises(FrozenInstanceError):
        result.state = "protected"


def test_removed_observations_leave_only_a_derived_cycle_revision(settings):
    local(settings, table="pp_observations")
    conn = db.connect(settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM pp_observations")
        conn.commit()
        assert conn.execute("SELECT 1 FROM pp_cycle_revisions LIMIT 1").fetchone()
    finally:
        conn.close()
    assert read(settings) == seed.AutomaticOfferAdmission("eligible", "only_preserved_choices")

    conn = db.connect(settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE pp_cycle_revisions SET cycle_id='unknown'")
        conn.commit()
    finally:
        conn.close()
    assert read(settings).state == "unknown"


def test_removed_system_leaves_only_a_derived_ranking_revision(settings):
    local(settings, table="systems")
    conn = db.connect(settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM systems")
        conn.commit()
        assert conn.execute("SELECT 1 FROM ranking_input_changes WHERE domain='system' LIMIT 1").fetchone()
        assert read(settings) == seed.AutomaticOfferAdmission("eligible", "only_preserved_choices")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE ranking_input_changes SET domain='unexpected'")
        conn.commit()
    finally:
        conn.close()
    assert read(settings) == seed.AutomaticOfferAdmission("unknown", "schema")


@pytest.mark.parametrize(("table", "reason"), PROTECTED)
def test_every_protected_category_has_a_real_row_even_without_systems(settings, table, reason):
    local(settings, table=table)
    assert read(settings) == seed.AutomaticOfferAdmission("protected", reason)


@pytest.mark.parametrize("table", MIXED)
def test_mixed_reference_rows_are_unknown_not_an_absence_of_personal_data(settings, table):
    local(settings, table=table)
    assert read(settings) == seed.AutomaticOfferAdmission("unknown", "mixed_content")


@pytest.mark.parametrize(
    "key",
    [
        "ui:profile",
        b"ui:binary",
        "bgs:goals:v1:42",
        "squadron:history",
        "share:webhook:activity",
        "share:language:activity",
        "share:report:cycle",
        "share:auto",
        "share:activity:signature",
        "fleet:dataset_id",
        "job:markets:finished_at",
        "job:powerplay:finished_at",
        "job:powerplay:last_ok_at",
        "job:powerplay:last_error_at",
        "job:sites:finished_at",
        "job:enrich:finished_at",
        "job:history:finished_at",
        "job:update:finished_at",
        "job:powerplay:general_finished_at",
        "job:powerplay:general_status",
        "job:powerplay:general_ok_at",
    ],
)
def test_named_choices_remain_personal_but_are_received_losslessly(settings, key):
    value = b"\xffopaque\x00choice"
    local(settings, [(key, value)])
    assert read(settings) == seed.AutomaticOfferAdmission("eligible", "only_preserved_choices")
    assert meta(settings) == {key: value}


@pytest.mark.parametrize(
    "key",
    [
        "journal_context",
        "trials_state",
        "trials_quay_cargo",
        "trials_backlog_cargo",
        "powerplay:pledged_at",
        "powerplay:rank",
        "powerplay:merits",
        "ground:target",
        "ship:type",
        "fleet:future",
        "share:weekly:message",
    ],
)
def test_unpreserved_personal_metadata_is_protected(settings, key):
    local(settings, [(key, "")])
    assert read(settings) == seed.AutomaticOfferAdmission("protected", "personal_history")


@pytest.mark.parametrize(
    "key",
    [
        None,
        "mystery",
        "retention_signature",
        "job:unknown:finished_at",
        "import:public",
        b"seed:installed",
        "UI:profile",
    ],
)
def test_unclassified_or_wrongly_typed_keys_are_not_assumed_harmless(settings, key):
    local(settings, [(key, "")])
    assert read(settings) == seed.AutomaticOfferAdmission("unknown", "unclassified_meta")


@pytest.mark.parametrize("key", ["seed:installed", "seed:declined"])
@pytest.mark.parametrize("value", ["", "not-a-date"])
def test_settled_records_need_no_truthy_or_parseable_value(settings, key, value):
    local(settings, [(key, value)])
    assert read(settings) == seed.AutomaticOfferAdmission("protected", "settled_choice")
    assert meta(settings) == {key: value}


@pytest.mark.parametrize("change", ["older", "newer", "table", "trigger", "column", "missing_journal_revision"])
def test_foreign_schema_is_refused_before_private_capture(settings, monkeypatch, change):
    local(settings)
    conn = db.connect(settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        if change in {"older", "newer"}:
            conn.execute(f"PRAGMA user_version={49 if change == 'older' else schema.SCHEMA_VERSION + 1}")
        elif change == "missing_journal_revision":
            conn.execute("DELETE FROM journal_event_revision")
        elif change == "table":
            conn.execute("CREATE TABLE foreign_data(value TEXT)")
        elif change == "trigger":
            conn.execute("CREATE TRIGGER foreign_trigger AFTER INSERT ON meta BEGIN SELECT 1; END")
        else:
            conn.execute("ALTER TABLE systems ADD COLUMN foreign_column TEXT")
        conn.execute("COMMIT")
    finally:
        conn.close()
    attempts = []
    monkeypatch.setattr(seed_preservation, "capture", lambda *_args, **_kwargs: attempts.append(True))
    assert read(settings) == seed.AutomaticOfferAdmission("unknown", "schema")
    assert attempts == []


def test_wrapper_uses_real_readonly_provenance_named_snapshot_and_closes(settings, monkeypatch):
    local(settings)
    original, opened, statements = db.connect_readonly, [], []

    def observe(path, **kwargs):
        conn = original(path, **kwargs)
        opened.append((path, conn))
        conn.set_trace_callback(statements.append)
        return conn

    monkeypatch.setattr(db, "connect_readonly", observe)
    assert seed.automatic_offer_status(settings).state == "eligible"
    assert len(opened) == 1 and opened[0][0] == usage.canonical(settings.db_path)
    assert "SAVEPOINT seed_automatic_offer_read" in statements and "RELEASE seed_automatic_offer_read" in statements
    assert not any(row.strip().upper().startswith("BEGIN") for row in statements)
    assert not any("COUNT(" in row.upper() for row in statements)
    assert any("sqlite_master" in row and "LIMIT " in row for row in statements)
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        opened[0][1].execute("SELECT 1")


def test_foreign_reader_owner_is_rejected_without_relabelling(settings, tmp_path, monkeypatch):
    local(settings)
    other = replace(settings, data_dir=tmp_path / "foreign")
    local(other)
    original = db.connect_readonly
    foreign = original(other.db_path)
    monkeypatch.setattr(db, "connect_readonly", lambda *_args, **_kwargs: foreign)
    assert seed.automatic_offer_status(settings) == seed.AutomaticOfferAdmission("unknown", "changed")
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        foreign.execute("SELECT 1")


def test_existing_transaction_is_not_reused_or_committed(settings):
    local(settings)
    conn = db.connect_readonly(settings.db_path)
    try:
        conn.execute("SAVEPOINT foreign_reader")
        assert seed.automatic_offer_admission(conn) == seed.AutomaticOfferAdmission("unknown", "changed")
        assert conn.in_transaction
        conn.execute("RELEASE foreign_reader")
    finally:
        conn.close()


@pytest.mark.parametrize("phase", ["snapshot", "released"])
def test_external_commit_is_detected_on_the_same_reader_after_release(settings, monkeypatch, phase):
    local(settings)
    writer = db.connect(settings.db_path)
    reader = db.connect_readonly(settings.db_path)
    original_snapshot, original_rows = seed._automatic_offer_snapshot, seed._offer_rows

    def commit():
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("INSERT INTO journal_files(file_name,first_seen_at) VALUES('SYNTHETIC',?)", (STAMP,))
        writer.execute("COMMIT")

    def snapshot(conn):
        result = original_snapshot(conn)
        if phase == "snapshot":
            commit()
        return result

    def rows(conn, sql, params=()):
        result = original_rows(conn, sql, params)
        if phase == "released" and sql == "RELEASE seed_automatic_offer_read":
            commit()
        return result

    monkeypatch.setattr(seed, "_automatic_offer_snapshot", snapshot)
    monkeypatch.setattr(seed, "_offer_rows", rows)
    try:
        assert seed.automatic_offer_admission(reader) == seed.AutomaticOfferAdmission("unknown", "changed")
    finally:
        reader.close()
        writer.close()


@pytest.mark.parametrize("phase", ["SAVEPOINT", "SELECT", "RELEASE"])
def test_snapshot_failures_never_return_eligible_or_private_exception(settings, monkeypatch, caplog, phase):
    local(settings)
    original = seed._offer_rows

    def fail(conn, sql, params=()):
        if sql.startswith(phase):
            raise sqlite3.OperationalError("SYNTHETIC_PRIVATE_READ_FAILURE")
        return original(conn, sql, params)

    monkeypatch.setattr(seed, "_offer_rows", fail)
    assert read(settings).state == "unknown"
    assert caplog.records == []


@pytest.mark.parametrize("token", [True, "1", None, 1.0])
def test_malformed_data_version_cannot_authorize_replacement(settings, monkeypatch, token):
    local(settings)
    original = seed._offer_rows
    monkeypatch.setattr(
        seed,
        "_offer_rows",
        lambda conn, sql, params=(): [(token,)] if sql == "PRAGMA data_version" else original(conn, sql, params),
    )
    assert read(settings) == seed.AutomaticOfferAdmission("unknown", "unreadable")


def test_preservation_failure_is_unknown_and_does_not_touch_local_values(settings, monkeypatch):
    local(settings, [("ui:profile", b"\xffLOCAL")])

    def refuse(*_args, **_kwargs):
        raise seed_preservation.PreservationError("SYNTHETIC_PRIVATE_BUDGET")

    monkeypatch.setattr(seed_preservation, "capture", refuse)
    assert read(settings) == seed.AutomaticOfferAdmission("unknown", "preservation")
    assert meta(settings) == {"ui:profile": b"\xffLOCAL"}


def test_directory_at_database_path_is_unknown_without_a_reader(settings, monkeypatch):
    settings.db_path.mkdir(parents=True)
    calls = []
    monkeypatch.setattr(db, "connect_readonly", lambda *_args, **_kwargs: calls.append(True))
    assert seed.automatic_offer_status(settings).state == "unknown"
    assert calls == []


def test_helper_file_not_found_after_a_regular_file_is_not_absence(settings, monkeypatch):
    local(settings)

    def fail(*_args, **_kwargs):
        raise FileNotFoundError("SYNTHETIC_AMBIGUOUS_HELPER")

    monkeypatch.setattr(db, "connect_readonly", fail)
    assert seed.automatic_offer_status(settings).state == "unknown"


@pytest.mark.parametrize("replace_file", [False, True])
def test_close_failure_or_source_replacement_after_close_discards_the_result(
    settings, tmp_path, monkeypatch, replace_file
):
    local(settings)
    replacement = replace(settings, data_dir=tmp_path / "replacement")
    local(replacement)
    original = db.connect_readonly

    class Reader:
        def __init__(self, conn):
            self.conn = conn

        def __getattr__(self, name):
            return getattr(self.conn, name)

        def close(self):
            self.conn.close()
            if replace_file:
                os.replace(replacement.db_path, settings.db_path)
            else:
                raise RuntimeError("SYNTHETIC_PRIVATE_CLOSE_FAILURE")

    monkeypatch.setattr(db, "connect_readonly", lambda *args, **kwargs: Reader(original(*args, **kwargs)))
    assert seed.automatic_offer_status(settings).state == "unknown"


@pytest.mark.parametrize("flag", [0, 1, None, "true"])
def test_automatic_provenance_requires_an_actual_bool_before_any_resource(settings, monkeypatch, flag):
    calls = []
    monkeypatch.setattr(seed, "automatic_offer_status", lambda *_args: calls.append(True))
    with pytest.raises(TypeError, match="automatic_offer"):
        seed.fetch(settings, URL, force=True, automatic_offer=flag)
    assert not calls and not settings.db_path.exists()


@pytest.mark.parametrize(
    ("rows", "table", "message"),
    [
        ((), "journal_files", "Des données locales doivent être conservées."),
        ((), "systems", "La conservation des données locales n'a pas pu être vérifiée."),
        ((("seed:declined", ""),), None, "Une trace d'installation ou de refus existe déjà."),
    ],
)
def test_force_true_automatic_offer_is_refused_before_client_or_manifest(settings, monkeypatch, rows, table, message):
    local(settings, rows, table=table)
    calls = []
    monkeypatch.setattr(seed, "HttpClient", lambda *_args, **_kwargs: calls.append("client"))
    monkeypatch.setattr(seed, "read_manifest", lambda *_args, **_kwargs: calls.append("manifest"))
    with pytest.raises(seed.SeedError, match=message):
        seed.fetch(settings, URL, force=True, automatic_offer=True)
    assert calls == []


@pytest.mark.skipif(os.name != "nt", reason="Existing database exchange is deliberately Windows-only")
def test_three_gates_use_actual_readers_and_the_final_capture_stays_guarded(settings, tmp_path, monkeypatch):
    local(settings, [("ui:profile", b"\xffLOCAL"), ("bgs:goals:v1:7", "LOCAL_DRAFT")])
    manifest, client = published(settings, tmp_path)
    admissions, guards = [], []
    original_admission, original_guard = seed.automatic_offer_admission, usage.NativeGuard
    original_restore = seed_preservation.restore

    def admit(conn):
        admissions.append(conn)
        assert conn._lease.path == usage.canonical(settings.db_path)
        if len(admissions) == 3:
            assert any(guard.path == conn._lease.path and guard.handle is not None for guard in guards)
        return original_admission(conn)

    def guard(path, **kwargs):
        result = original_guard(path, **kwargs)
        guards.append(result)
        return result

    def restore(conn, snapshot):
        assert any(item.path == usage.canonical(settings.db_path) and item.handle is not None for item in guards)
        assert conn.in_transaction
        original_restore(conn, snapshot)

    monkeypatch.setattr(seed, "automatic_offer_admission", admit)
    monkeypatch.setattr(usage, "NativeGuard", guard)
    monkeypatch.setattr(seed_preservation, "restore", restore)
    assert seed.automatic_offer_status(settings).state == "eligible"
    assert seed.fetch(settings, URL, client=client, force=True, automatic_offer=True) == manifest
    assert len(admissions) == 3 and len({id(conn) for conn in admissions}) == 3
    for conn in admissions:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            conn.execute("SELECT 1")
    actual = meta(settings)
    assert actual["ui:profile"] == b"\xffLOCAL" and actual["bgs:goals:v1:7"] == "LOCAL_DRAFT"
    assert actual["seed:installed"] == STAMP and "seed:declined" not in actual


@pytest.mark.skipif(os.name != "nt", reason="Existing database exchange is deliberately Windows-only")
def test_personal_data_added_during_download_prevents_final_force_exchange(settings, tmp_path):
    local(settings, [("ui:profile", "LOCAL")])
    _, client = published(settings, tmp_path)

    def add_personal():
        conn = db.connect(settings.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("INSERT INTO journal_files(file_name,first_seen_at) VALUES('SYNTHETIC_LATE',?)", (STAMP,))
            conn.execute("COMMIT")
        finally:
            conn.close()

    client.after_download = add_personal
    with pytest.raises(seed.SeedError, match="données locales doivent être conservées"):
        seed.fetch(settings, URL, client=client, force=True, automatic_offer=True)
    assert client.calls == ["manifest", "download"]
    assert meta(settings) == {"ui:profile": "LOCAL"}
    conn = db.connect_readonly(settings.db_path)
    try:
        assert conn.execute("SELECT file_name FROM journal_files").fetchone()[0] == "SYNTHETIC_LATE"
    finally:
        conn.close()
    leftovers = list(settings.data_dir.glob("*.seed-*"))
    usage_lock = rf"{re.escape(settings.db_path.name)}\.seed-[0-9a-f]{{32}}\.usage\.lock"
    assert all(re.fullmatch(usage_lock, path.name) is not None for path in leftovers)


@pytest.mark.skipif(os.name != "nt", reason="Existing database exchange is deliberately Windows-only")
def test_explicit_force_fetch_does_not_enter_the_automatic_policy(settings, tmp_path, monkeypatch):
    local(settings, [("ui:profile", "LOCAL")], table="journal_files")
    manifest, client = published(settings, tmp_path)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("Explicit force is not an automatic offer")

    monkeypatch.setattr(seed, "automatic_offer_status", forbidden)
    monkeypatch.setattr(seed, "automatic_offer_admission", forbidden)
    assert seed.fetch(settings, URL, client=client, force=True) == manifest
    assert meta(settings)["ui:profile"] == "LOCAL"


def test_database_appearing_during_download_is_kept_without_an_exchange(settings, tmp_path, monkeypatch):
    _, client = published(settings, tmp_path)
    assert not settings.db_path.exists()
    observed, exchanges = {}, []
    values = {"ui:profile": b"\xffAPPEARED\x00", "unknown:synthetic": "DO_NOT_REPLACE"}

    def appear():
        local(settings, tuple(values.items()))
        observed["bytes"] = settings.db_path.read_bytes()

    def forbidden_exchange(*_args, **_kwargs):
        exchanges.append(True)
        raise AssertionError("An observed absence never authorises replacing an appeared database")

    client.after_download = appear
    monkeypatch.setattr(usage, "install", forbidden_exchange)
    with pytest.raises(seed.SeedError, match="conservation des données locales n'a pas pu être vérifiée"):
        seed.fetch(settings, URL, client=client, force=True, automatic_offer=True)
    assert client.calls == ["manifest", "download"] and exchanges == []
    assert settings.db_path.read_bytes() == observed["bytes"]
    assert meta(settings) == values
    leftovers = list(settings.data_dir.glob("*.seed-*"))
    usage_lock = rf"{re.escape(settings.db_path.name)}\.seed-[0-9a-f]{{32}}\.usage\.lock"
    assert all(re.fullmatch(usage_lock, path.name) is not None for path in leftovers)


@pytest.mark.parametrize("when", ["before", "during"])
def test_the_local_welcome_install_retains_personal_data_even_if_it_arrives_late(settings, tmp_path, when):
    from tests.test_seed import _published

    _published(settings, tmp_path)
    if when == "before":
        local(settings, table="journal_files")

    def progress(_step, _done, _size):
        if when == "during" and not settings.db_path.exists():
            local(settings, table="journal_files")

    with pytest.raises(seed.SeedError):
        seed.install_offered_file(settings, tmp_path / "out" / seed.MANIFEST_FILE, progress=progress)
    with closing(db.connect_readonly(settings.db_path)) as conn:
        assert conn.execute("SELECT count(*) FROM journal_files").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM systems").fetchone()[0] == 0


def test_local_welcome_uses_the_manifest_that_was_opened_and_keeps_profile_preferences(settings, tmp_path):
    from tests.test_seed import _published

    manifest, _ = _published(settings, tmp_path)
    folder = tmp_path / "out"
    source = folder / seed.MANIFEST_FILE
    local(settings, [("ui:profile", "SYNTHETIC_CHOICE")])
    stages = set()

    def progress(step, _done, _total):
        if not stages:
            assert step == "copy"
            source.rename(folder / "old-manifest.json")
        stages.add(step)

    assert seed.install_offered_file(settings, source, progress=progress) == manifest
    assert stages == {"copy", "install"}
    assert meta(settings)["ui:profile"] == "SYNTHETIC_CHOICE"
    assert meta(settings)[seed.INSTALLED_META_KEY] == manifest.built_at


@pytest.mark.parametrize("damage", ["renamed", "missing", "invalid_json", "archive_name", "checksum"])
def test_local_welcome_requires_a_valid_manifest_and_matching_archive(settings, tmp_path, damage):
    import json

    from tests.test_seed import _published

    _published(settings, tmp_path)
    supplied = tmp_path / "out" / seed.MANIFEST_FILE
    if damage == "renamed":
        supplied = supplied.rename(supplied.with_name("renamed-manifest.json"))
    elif damage == "missing":
        supplied.rename(supplied.with_name("original.json"))
    elif damage == "invalid_json":
        supplied.write_text("{", encoding="utf-8")
    elif damage == "archive_name":
        data = json.loads(supplied.read_text("utf-8"))
        data["file"] = "unrelated.gz"
        supplied.write_text(json.dumps(data), encoding="utf-8")
    else:
        (supplied.parent / seed.SEED_FILE).write_bytes(b"synthetic incomplete archive")
    with pytest.raises(seed.SeedError) as problem:
        seed.install_offered_file(settings, supplied)
    assert isinstance(problem.value.message, seed.Msg)
    if damage == "archive_name":
        assert "nom d’archive" in str(problem.value)
    assert not settings.db_path.exists()
