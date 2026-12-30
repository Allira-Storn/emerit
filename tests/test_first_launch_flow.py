# SPDX-License-Identifier: GPL-3.0-or-later
"""First-launch facts and commits use only owned, synthetic local databases."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from emerit import __version__
from emerit.app import first_launch as flow
from emerit.config import Settings
from emerit.journal import identity
from emerit.rules import load_rules
from emerit.storage import db, repo, schema

NOW = datetime(2026, 10, 23, 18, tzinfo=UTC)
POWER = "Aisling Duval"


def NEVER():
    return False


@pytest.fixture
def cfg(tmp_path):
    return Settings(
        journal_dir=tmp_path / "synthetic journals",
        data_dir=tmp_path / "data &é",
        power="",
        offline_mode=True,
        jobs_enabled=False,
        update_check=False,
        eddn_enabled=False,
    )


def create(cfg, values=()):
    with closing(db.connect(cfg.db_path)) as conn:
        schema.initialize(conn)
        conn.execute("BEGIN IMMEDIATE")
        for key, value in values:
            repo.set_meta(conn, key, value)
        conn.execute("COMMIT")


def context(cfg):
    return flow.capture_context(cfg, owner=123, serial=1)


def snapshot(cfg):
    return flow.read_choice_snapshot(cfg, context(cfg), stopped=NEVER)


def read_meta(cfg):
    with closing(db.connect_readonly(cfg.db_path)) as conn:
        return {row[0]: row[1] for row in conn.execute("SELECT key,value FROM meta")}


def save(cfg, choices=None, *, now=NOW, stopped=NEVER, retry=None):
    received = snapshot(cfg)
    assert received.state != "unknown"
    return flow.save_initial_choices(
        cfg,
        choices or flow.InitialChoices(POWER, "NEW"),
        now=now,
        expected_context=retry.context if retry else received.context,
        expected_fields=retry.baseline if retry else received.fields,
        stopped=stopped,
        retry_attempt=retry,
    )


def test_a_missing_database_probe_creates_neither_database_nor_directory(cfg, monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("An absent probe never opens a connection")

    monkeypatch.setattr(db, "connect", forbidden)
    monkeypatch.setattr(db, "connect_readonly", forbidden)
    received = snapshot(cfg)
    assert received.state == "database_absent"
    assert received.fields == tuple(flow.MetaField(key, False, None, None) for key in flow.CHOICE_KEYS)
    assert not cfg.data_dir.exists()


def test_empty_and_absent_choices_are_separate_in_one_readonly_snapshot(cfg, monkeypatch):
    create(cfg, [("ui:power", ""), ("squadron:faction", "Exact <&é> faction")])
    statements, calls = [], []
    original = db.connect_readonly

    def readonly(path):
        calls.append(path)
        conn = original(path)
        conn.set_trace_callback(statements.append)
        return conn

    monkeypatch.setattr(db, "connect_readonly", readonly)
    monkeypatch.setattr(identity, "pledged_power", lambda *_: pytest.fail("Snapshot has no identity reader"))
    received = snapshot(cfg)
    assert received.state == "received" and calls == [cfg.db_path]
    assert received.fields == (
        flow.MetaField("ui:welcomed", False, None, None),
        flow.MetaField("ui:power", True, "text", ""),
        flow.MetaField("squadron:faction", True, "text", "Exact <&é> faction"),
        flow.MetaField("ui:language", False, None, None),
        flow.MetaField("ui:journal_dir", False, None, None),
        flow.MetaField("ui:activities", False, None, None),
        flow.MetaField("ui:mining_methods", False, None, None),
        flow.MetaField("squadron:declared_absent_at", False, None, None),
        flow.MetaField("squadron:membership_at", False, None, None),
        flow.MetaField("squadron:previous_membership", False, None, None),
        flow.MetaField("squadron:last_startup_at", False, None, None),
    )
    assert "SAVEPOINT startup_choices_read" in statements and "RELEASE startup_choices_read" in statements
    assert not any(statement.startswith(("BEGIN", "INSERT", "UPDATE", "DELETE")) for statement in statements)
    assert cfg.db_path.with_name("emerit.sqlite3.usage.lock").exists()


def _assert_foreign_choice_is_unknown(cfg, key, value):
    create(cfg, [(key, value)])
    assert snapshot(cfg).state == "unknown"
    assert read_meta(cfg)[key] == value


@pytest.mark.parametrize("value", [b"foreign", "x" * ((1 << 20) + 1)], ids=["blob", "oversized"])
def test_foreign_type_or_oversized_value_is_unknown_not_an_absent_marker(cfg, value):
    _assert_foreign_choice_is_unknown(cfg, "ui:welcomed", value)


@pytest.mark.parametrize("value", [b"foreign", "x" * ((1 << 20) + 1)], ids=["blob", "oversized"])
def test_foreign_language_type_or_oversized_value_is_unknown_not_an_absent_marker(cfg, value):
    _assert_foreign_choice_is_unknown(cfg, "ui:language", value)


@pytest.mark.parametrize("value,expected", [(42, "42"), (1.5, "1.5")])
def test_real_sqlite_text_affinity_is_not_confused_with_a_simulated_numeric_type(cfg, value, expected):
    create(cfg, [("ui:power", value)])
    assert snapshot(cfg).fields[1] == flow.MetaField("ui:power", True, "text", expected)


def test_foreign_schema_and_read_error_never_create_a_replacement(cfg, monkeypatch):
    cfg.data_dir.mkdir()
    with closing(sqlite3.connect(cfg.db_path)) as conn:
        conn.execute("CREATE TABLE meta(key,value)")
    before = cfg.db_path.read_bytes()
    assert snapshot(cfg).state == "unknown" and cfg.db_path.read_bytes() == before
    monkeypatch.setattr(db, "connect_readonly", lambda *_: (_ for _ in ()).throw(sqlite3.OperationalError("PRIVATE")))
    assert snapshot(cfg).state == "unknown" and cfg.db_path.read_bytes() == before


def test_a_directory_is_not_database_absence(cfg):
    cfg.db_path.mkdir(parents=True)
    with pytest.raises(RuntimeError):
        context(cfg)


@pytest.mark.parametrize("source", ["stored", "configuration", "reader", "welcomed"])
def test_power_precedence_uses_only_one_owned_fallback_and_no_writes(cfg, monkeypatch, source):
    calls = []
    values = [("ui:power", POWER)] if source == "stored" else []
    if source == "welcomed":
        values.append(("ui:welcomed", "older-version"))
    create(cfg, values)
    configured = replace(cfg, power=POWER) if source == "configuration" else cfg
    main_thread = threading.get_ident()

    def reader(path):
        calls.append((path, threading.get_ident()))
        return POWER

    monkeypatch.setattr(identity, "pledged_power", reader)
    before = read_meta(configured)
    results = []
    worker = threading.Thread(
        target=lambda: results.append(flow.read_startup_facts(configured, context(configured), stopped=NEVER))
    )
    worker.start()
    worker.join(10)
    assert not worker.is_alive() and len(results) == 1
    assert results[0].power_candidate == (None if source == "welcomed" else POWER)
    assert len(calls) == (1 if source == "reader" else 0)
    assert all(path == configured.journal_dir and thread != main_thread for path, thread in calls)
    assert read_meta(configured) == before


@pytest.mark.parametrize("raw", [None, 7, "FOREIGN", RuntimeError("PRIVATE")])
def test_unavailable_identity_is_not_a_negative_journal_or_personal_data_fact(cfg, monkeypatch, raw, caplog):
    def reader(_path):
        if isinstance(raw, Exception):
            raise raw
        return raw

    monkeypatch.setattr(identity, "pledged_power", reader)
    facts = flow.read_startup_facts(cfg, context(cfg), stopped=NEVER)
    assert facts.snapshot.state == "database_absent" and facts.power_candidate is None
    assert caplog.records == [] and not cfg.db_path.exists()


def test_stop_and_source_change_reject_an_identity_return_without_reopening(cfg, monkeypatch):
    monkeypatch.setattr(identity, "pledged_power", lambda *_: pytest.fail("Stopped reader"))
    assert flow.read_startup_facts(cfg, context(cfg), stopped=lambda: True).snapshot.state == "unknown"

    def changed(_path):
        create(cfg)
        return POWER

    monkeypatch.setattr(identity, "pledged_power", changed)
    facts = flow.read_startup_facts(cfg, context(cfg), stopped=NEVER)
    assert facts.snapshot.state == "unknown" and facts.power_candidate is None


def _assert_initial_choice_lot(cfg, monkeypatch, language):
    create(cfg, [("seed:installed", "BUILD"), ("seed:declined", "DECLINE")])
    statements = []
    original = db.connect

    def connect(path, **kwargs):
        conn = original(path, **kwargs)
        conn.set_trace_callback(statements.append)
        return conn

    monkeypatch.setattr(db, "connect", connect)
    result = save(cfg, flow.InitialChoices(POWER, " NEW ", language))
    assert result.state == "saved" and result.commit_state == "confirmed" and result.cleanup_confirmed
    values = read_meta(cfg)
    assert values["ui:power"] == POWER and values["ui:welcomed"] == __version__
    assert values["squadron:faction"] == "NEW"
    assert result.attempt.choices == flow.InitialChoices(POWER, "NEW", language)
    if language is None:
        assert "ui:language" not in values
    else:
        assert values["ui:language"] == language
    assert values["seed:installed"] == "BUILD" and values["seed:declined"] == "DECLINE"
    assert statements.count("BEGIN IMMEDIATE") == statements.count("COMMIT") == 1
    assert not any(statement == "BEGIN" for statement in statements)


def test_saving_initial_choices_commits_one_lot_and_preserves_seed_traces(cfg, monkeypatch):
    _assert_initial_choice_lot(cfg, monkeypatch, None)


@pytest.mark.parametrize("language", ["fr", "en"])
def test_saving_explicit_language_commits_in_the_initial_lot_and_preserves_seed_traces(cfg, monkeypatch, language):
    _assert_initial_choice_lot(cfg, monkeypatch, language)


@pytest.mark.parametrize("raw", [None, "", "fr", "en", "English", "unknown preference"])
def test_no_language_intent_preserves_the_exact_existing_preference(cfg, raw, monkeypatch):
    create(cfg, [] if raw is None else [("ui:language", raw)])
    writes = []
    original = repo.set_meta

    def write(conn, key, value):
        writes.append(key)
        original(conn, key, value)

    monkeypatch.setattr(repo, "set_meta", write)
    result = save(cfg)
    assert result.state == "saved" and result.attempt.choices.language is None
    assert "ui:language" not in writes
    values = read_meta(cfg)
    if raw is None:
        assert "ui:language" not in values
    else:
        assert values["ui:language"] == raw


@pytest.mark.parametrize("language", ["", "English", "en_GB", "de", 1, False, []])
def test_a_noncanonical_language_intent_is_refused_before_creating_a_database(cfg, language):
    result = save(cfg, flow.InitialChoices(POWER, "NEW", language))
    assert result.state == "safe_failure" and result.reason == "choices"
    assert result.commit_state == "not_attempted" and result.attempt is None
    assert not cfg.data_dir.exists()


@pytest.mark.parametrize("language", [None, "fr"])
def test_a_concurrent_language_only_change_requires_a_new_exact_baseline(cfg, language):
    create(cfg, [("ui:language", "fr")])
    received = snapshot(cfg)
    with closing(db.connect(cfg.db_path)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, "ui:language", "en")
        conn.execute("COMMIT")
    choices = flow.InitialChoices(POWER, "NEW", language)
    refused = flow.save_initial_choices(
        cfg,
        choices,
        now=NOW,
        expected_context=received.context,
        expected_fields=received.fields,
        stopped=NEVER,
    )
    assert refused.state == "safe_failure" and refused.reason == "changed"
    assert read_meta(cfg) == {"ui:language": "en"}
    confirmed = save(cfg, choices)
    assert confirmed.state == "saved"
    assert read_meta(cfg)["ui:language"] == ("en" if language is None else language)


def test_own_initial_creation_is_after_the_probe_and_bound_to_its_real_identity(cfg):
    assert snapshot(cfg).state == "database_absent" and not cfg.db_path.exists()
    result = save(cfg)
    assert result.state == "saved" and result.attempt.context.db_identity == context(cfg).db_identity
    assert result.attempt.context.db_identity is not None


@pytest.mark.parametrize("replace_file", [False, True])
def test_initial_creation_refuses_a_lost_file_before_writing_choices(cfg, monkeypatch, replace_file):
    other = replace(cfg, data_dir=cfg.data_dir.with_name("another profile"))
    create(other)
    original = flow.prepare_database

    def prepare(settings, **kwargs):
        prepared = original(settings, **kwargs)
        if replace_file:
            other.db_path.replace(settings.db_path)
        else:
            settings.db_path.unlink()
        return prepared

    monkeypatch.setattr(flow, "prepare_database", prepare)
    result = save(cfg)
    assert result.state == "safe_failure" and result.reason == "changed"
    assert result.commit_state == "not_attempted" and result.attempt is None
    if replace_file:
        assert "ui:welcomed" not in read_meta(cfg)
    else:
        assert not cfg.db_path.exists()


def test_initial_creation_never_adopts_another_journal_context_during_maintenance(cfg, monkeypatch):
    original = flow.prepare_database
    journal = cfg.journal_dir

    def prepare(settings, **kwargs):
        prepared = original(settings, **kwargs)
        object.__setattr__(settings, "journal_dir", journal.with_name("changed synthetic journals"))
        return prepared

    monkeypatch.setattr(flow, "prepare_database", prepare)
    try:
        result = save(cfg)
        assert result.state == "safe_failure" and result.reason == "changed"
        assert "ui:welcomed" not in read_meta(cfg)
    finally:
        object.__setattr__(cfg, "journal_dir", journal)


def test_a_stale_baseline_or_foreign_settings_cannot_write(cfg):
    create(cfg)
    received = snapshot(cfg)
    with closing(db.connect(cfg.db_path)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, "squadron:faction", "CHANGED ELSEWHERE")
        conn.execute("COMMIT")
    result = flow.save_initial_choices(
        cfg,
        flow.InitialChoices(POWER, "NEW"),
        now=NOW,
        expected_context=received.context,
        expected_fields=received.fields,
        stopped=NEVER,
    )
    assert result.state == "safe_failure" and result.reason == "changed"
    assert "ui:power" not in read_meta(cfg) and read_meta(cfg)["squadron:faction"] == "CHANGED ELSEWHERE"
    changed_settings = replace(cfg)
    result = flow.save_initial_choices(
        changed_settings,
        flow.InitialChoices(POWER, "NEW"),
        now=NOW,
        expected_context=received.context,
        expected_fields=received.fields,
        stopped=NEVER,
    )
    assert result.state == "safe_failure" and result.commit_state == "not_attempted"


class ConnectionFault:
    def __init__(self, conn, *, commit=False, rollback=False, close=False):
        self.conn, self.commit, self.rollback, self.close_fault = conn, commit, rollback, close

    def __getattr__(self, name):
        return getattr(self.conn, name)

    def execute(self, sql, *args):
        if sql == "COMMIT" and self.commit:
            raise sqlite3.OperationalError("PRIVATE COMMIT")
        result = self.conn.execute(sql, *args)
        if sql == "ROLLBACK" and self.rollback:
            raise sqlite3.OperationalError("PRIVATE ROLLBACK")
        return result

    def close(self):
        self.conn.close()
        if self.close_fault:
            raise sqlite3.OperationalError("PRIVATE CLOSE")


@pytest.mark.parametrize("fault", ["commit", "close", "rollback"])
def test_commit_or_cleanup_uncertainty_is_fatal_and_never_claims_an_unsaved_success(cfg, monkeypatch, fault):
    create(cfg)
    original = db.connect
    calls = []

    def connect(path, **kwargs):
        calls.append(path)
        conn = original(path, **kwargs)
        return conn if len(calls) == 1 else ConnectionFault(conn, **{fault: True})

    monkeypatch.setattr(db, "connect", connect)
    if fault == "rollback":
        monkeypatch.setattr(repo, "apply_squadron_change", lambda *_: (_ for _ in ()).throw(ValueError("PRIVATE")))
    result = save(cfg, flow.InitialChoices(POWER, "NEW", "en"))
    assert result.state == "fatal" and "PRIVATE" not in result.reason
    assert result.commit_state == {"commit": "unknown", "close": "confirmed", "rollback": "not_attempted"}[fault]
    assert result.cleanup_confirmed is (fault != "close")
    if fault == "close":
        assert read_meta(cfg)["ui:welcomed"] == __version__
        assert read_meta(cfg)["ui:language"] == "en"
    else:
        assert "ui:welcomed" not in read_meta(cfg)
        assert "ui:language" not in read_meta(cfg)


def test_maintenance_cleanup_uncertainty_is_fatal_before_the_choice_connection(cfg, monkeypatch):
    create(cfg)
    original = db.connect
    calls = []

    def connect(path, **kwargs):
        calls.append(path)
        return ConnectionFault(original(path, **kwargs), close=True)

    monkeypatch.setattr(db, "connect", connect)
    result = save(cfg)
    assert calls == [cfg.db_path]
    assert result.state == "fatal" and not result.cleanup_confirmed
    assert result.commit_state == "not_attempted" and result.attempt is None
    assert "ui:welcomed" not in read_meta(cfg)


def test_failed_first_launch_does_not_persist_a_partial_squadron_declaration(cfg, monkeypatch):
    create(cfg, [("squadron:name", "Synthetic old squadron"), ("squadron:faction", "OLD")])
    choices = flow.InitialChoices(POWER, "unused", no_squadron=True)
    before = read_meta(cfg)
    set_meta = repo.set_meta

    def fail_welcome(conn, key, value):
        if key == "ui:welcomed":
            assert repo.squadron_state(conn).get("declared_absent_at")
            raise sqlite3.OperationalError("synthetic rollback")
        set_meta(conn, key, value)

    with monkeypatch.context() as patch:
        patch.setattr(repo, "set_meta", fail_welcome)
        refused = save(cfg, choices)
    assert refused.state == "safe_failure" and read_meta(cfg) == before
    received = save(cfg, choices, retry=refused.attempt)
    assert received.state == "saved" and received.attempt.now == NOW
    assert read_meta(cfg)[repo.SQUADRON_ABSENT_META_KEY] == NOW.isoformat().replace("+00:00", "Z")


def test_an_error_after_a_period_write_rolls_back_and_retry_keeps_the_same_date(cfg, monkeypatch):
    create(
        cfg,
        [
            ("squadron:principal", "powerplay_merits"),
            ("squadron:faction", "OLD"),
            ("squadron:joined_at", "2026-09-21T15:25:00Z"),
        ],
    )
    original = repo.set_meta

    def fail_marker(conn, key, value):
        if key == "ui:welcomed":
            raise sqlite3.OperationalError("PRIVATE")
        original(conn, key, value)

    before = read_meta(cfg)
    monkeypatch.setattr(repo, "set_meta", fail_marker)
    choices = flow.InitialChoices(POWER, "NEW", "en")
    failed = save(cfg, choices)
    assert failed.state == "safe_failure" and failed.rollback_state == "confirmed" and failed.cleanup_confirmed
    assert read_meta(cfg) == before
    monkeypatch.setattr(repo, "set_meta", original)
    refused = save(cfg, choices, now=NOW + timedelta(seconds=1), retry=failed.attempt)
    assert refused.state == "safe_failure" and read_meta(cfg) == before
    changed_language = save(cfg, flow.InitialChoices(POWER, "NEW", "fr"), retry=failed.attempt)
    assert changed_language.state == "safe_failure" and read_meta(cfg) == before
    received = save(cfg, choices, retry=failed.attempt)
    assert received.state == "saved" and received.attempt.now == NOW
    assert read_meta(cfg)["ui:language"] == "en"
    periods = json.loads(read_meta(cfg)["squadron:history"])
    assert [period["since"] for period in periods] == ["2026-09-21T15:25:00Z", "2026-10-23T18:00:00Z"]


@pytest.mark.parametrize("raw", ["not-json", "{}", '[{"since":"invalid"}]'])
def test_unknown_history_is_never_normalized_to_an_empty_period_list(cfg, raw):
    create(cfg, [("squadron:history", raw)])
    result = save(cfg)
    assert result.state == "safe_failure" and result.commit_state == "not_attempted"
    assert read_meta(cfg)["squadron:history"] == raw and "ui:welcomed" not in read_meta(cfg)


def test_the_existing_engine_setter_and_initial_lot_share_exact_period_semantics(cfg, tmp_path, monkeypatch):
    from emerit.app.engine import AppEngine

    initial = [
        ("squadron:principal", "powerplay_merits"),
        ("squadron:faction_advantage", "mining"),
        ("squadron:faction", "OLD"),
        ("squadron:joined_at", "2026-09-21T15:25:00Z"),
    ]
    create(cfg, initial)
    second = replace(cfg, data_dir=tmp_path / "second synthetic")
    create(second, initial)
    monkeypatch.setattr(repo, "now_iso", lambda: "2026-10-23T18:00:00Z")
    engine = AppEngine(second, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    try:
        engine.set_squadron({"faction": "NEW"})
        assert save(cfg).state == "saved"
        with closing(db.connect_readonly(cfg.db_path)) as conn:
            state = repo.squadron_state(conn)
        assert state == engine.squadron()
        rules = load_rules(cfg.rules_file)
        assert rules.merit_advantage(state, "2026-09-22T00:00:00Z", system_faction="OLD") == pytest.approx(0.10)
        assert rules.merit_advantage(state, "2026-10-24T00:00:00Z", system_faction="NEW") == pytest.approx(0.10)
    finally:
        engine.stop()
