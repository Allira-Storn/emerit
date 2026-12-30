# SPDX-License-Identifier: GPL-3.0-or-later
"""Selected startup journals remain a guarded draft until one received commit."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from emerit import __version__, profile
from emerit.app import first_launch as flow
from emerit.journal import identity
from emerit.storage import db, repo
from tests.test_first_launch_flow import NEVER, NOW, POWER, ConnectionFault, context, create, read_meta


@pytest.fixture
def journal_cfg(settings):
    return replace(settings, power="", offline_mode=True, jobs_enabled=False, update_check=False, eddn_enabled=False)


def selected(cfg):
    folder = cfg.journal_dir.with_name("selected journals é Ω &")
    folder.mkdir(exist_ok=True)
    return replace(cfg, journal_dir=folder)


def receive(cfg, *, stopped=NEVER):
    return flow.read_selected_journal_facts(cfg, context(cfg), stopped=stopped)


def save(cfg, path=None, *, baseline=None, retry=None, allowed=True, stopped=NEVER):
    received = baseline or flow.read_choice_snapshot(cfg, context(cfg), stopped=NEVER)
    return flow.save_initial_choices(
        cfg,
        flow.InitialChoices(POWER, "SYNTHETIC faction", "en", path),
        now=NOW,
        expected_context=retry.context if retry else received.context,
        expected_fields=retry.baseline if retry else received.fields,
        stopped=stopped,
        retry_attempt=retry,
        journal_choice_allowed=allowed,
    )


@pytest.mark.parametrize("raw", [None, "", "unrecognised <&> path", "  exact é Ω\npath  "])
def test_none_preserves_the_exact_raw_preference_and_the_entry_settings(journal_cfg, monkeypatch, raw):
    create(journal_cfg, [] if raw is None else [(profile.JOURNAL_DIR_META_KEY, raw)])
    writes = []
    original = repo.set_meta

    def write(conn, key, value):
        writes.append(key)
        return original(conn, key, value)

    monkeypatch.setattr(repo, "set_meta", write)
    monkeypatch.setattr(profile, "journal_dir_refusal", lambda *_: pytest.fail("None adds no folder validation"))
    result = save(journal_cfg, allowed=False)
    assert result.state == "saved" and result.effective_settings is journal_cfg
    assert result.attempt.choices.journal_dir is None and result.attempt.journal_choice_allowed is False
    assert profile.JOURNAL_DIR_META_KEY not in writes
    values = read_meta(journal_cfg)
    assert (profile.JOURNAL_DIR_META_KEY in values) is (raw is not None)
    if raw is not None:
        assert values[profile.JOURNAL_DIR_META_KEY] == raw


@pytest.mark.parametrize("raw", [b"PRIVATE foreign", "x" * ((1 << 20) + 1)], ids=["blob", "oversized"])
def test_foreign_folder_values_make_the_whole_snapshot_unknown_without_coercion(journal_cfg, raw):
    create(journal_cfg, [(profile.JOURNAL_DIR_META_KEY, raw)])
    received = flow.read_choice_snapshot(journal_cfg, context(journal_cfg), stopped=NEVER)
    assert received.state == "unknown" and received.fields == ()
    assert read_meta(journal_cfg)[profile.JOURNAL_DIR_META_KEY] == raw


@pytest.mark.parametrize("value", [False, 7, [], Path("synthetic"), ""])
def test_nontext_or_empty_folder_intents_are_refused_before_database_creation(journal_cfg, value):
    result = save(journal_cfg, value)
    assert result.state == "safe_failure" and result.reason == "choices"
    assert result.commit_state == "not_attempted" and result.effective_settings is None
    assert result.attempt is None and not journal_cfg.data_dir.exists()


def test_explicit_cli_policy_refuses_even_the_same_folder_without_readers_or_writes(journal_cfg, monkeypatch):
    monkeypatch.setattr(profile, "journal_dir_refusal", lambda *_: pytest.fail("CLI policy precedes validation"))
    result = save(journal_cfg, str(journal_cfg.journal_dir), allowed=False)
    assert result.state == "safe_failure" and result.reason == "journal_policy"
    assert result.commit_state == "not_attempted" and result.effective_settings is None
    assert result.attempt is None and not journal_cfg.data_dir.exists()


@pytest.mark.parametrize("same", [False, True])
def test_explicit_folder_is_in_the_same_lot_and_only_changes_effective_journal_dir(journal_cfg, monkeypatch, same):
    candidate = journal_cfg if same else selected(journal_cfg)
    create(journal_cfg, [("seed:installed", "SYNTHETIC"), (profile.JOURNAL_DIR_META_KEY, "previous raw")])
    statements, writes = [], []
    original_connect, original_write = db.connect, repo.set_meta

    def connect(path, **kwargs):
        conn = original_connect(path, **kwargs)
        conn.set_trace_callback(statements.append)
        return conn

    def write(conn, key, value):
        writes.append((key, value))
        return original_write(conn, key, value)

    monkeypatch.setattr(db, "connect", connect)
    monkeypatch.setattr(repo, "set_meta", write)
    result = save(journal_cfg, str(candidate.journal_dir))
    assert result.state == "saved" and result.commit_state == "confirmed" and result.cleanup_confirmed
    assert result.effective_settings is not journal_cfg
    assert result.effective_settings == replace(journal_cfg, journal_dir=candidate.journal_dir)
    assert result.effective_settings.data_dir == journal_cfg.data_dir
    assert result.effective_settings.db_path == journal_cfg.db_path
    assert journal_cfg.journal_dir != candidate.journal_dir or same
    assert result.attempt.choices.journal_dir == str(candidate.journal_dir)
    values = read_meta(journal_cfg)
    assert values[profile.JOURNAL_DIR_META_KEY] == str(candidate.journal_dir)
    assert values["ui:language"] == "en" and values["ui:power"] == POWER
    assert values["ui:welcomed"] == __version__ and values["seed:installed"] == "SYNTHETIC"
    assert statements.count("BEGIN IMMEDIATE") == statements.count("COMMIT") == 1
    assert not any(sql == "BEGIN" for sql in statements)
    assert writes.index((profile.JOURNAL_DIR_META_KEY, str(candidate.journal_dir))) < writes.index(
        ("ui:welcomed", __version__)
    )


@pytest.mark.parametrize("phase", ["before_prepare", "before_begin"])
@pytest.mark.parametrize("refusal", ["missing", "data", "unknown"])
def test_final_revalidation_refuses_before_prepare_or_begin_without_choice_writes(
    journal_cfg, monkeypatch, phase, refusal
):
    candidate = selected(journal_cfg)
    create(journal_cfg, [(profile.JOURNAL_DIR_META_KEY, "previous raw")])
    before, events, statements = read_meta(journal_cfg), [], []
    original_prepare, original_connect = flow.prepare_database, db.connect

    def validate(folder, data):
        assert folder == candidate.journal_dir and data == journal_cfg.data_dir
        events.append("validate")
        if phase == "before_prepare" or events.count("validate") == 2:
            if refusal == "unknown":
                raise RuntimeError("PRIVATE validator failure")
            return refusal
        return None

    def prepare(cfg, **kwargs):
        events.append("prepare")
        assert cfg is journal_cfg
        return original_prepare(cfg, **kwargs)

    def connect(path, **kwargs):
        conn = original_connect(path, **kwargs)
        conn.set_trace_callback(statements.append)
        return conn

    monkeypatch.setattr(profile, "journal_dir_refusal", validate)
    monkeypatch.setattr(flow, "prepare_database", prepare)
    monkeypatch.setattr(db, "connect", connect)
    result = save(journal_cfg, str(candidate.journal_dir))
    assert result.state == "safe_failure" and result.reason == f"journal_{refusal}"
    assert result.commit_state == "not_attempted" and result.attempt is None
    assert result.effective_settings is None and result.cleanup_confirmed
    assert events == (["validate"] if phase == "before_prepare" else ["validate", "prepare", "validate"])
    assert "BEGIN IMMEDIATE" not in statements and read_meta(journal_cfg) == before


@pytest.mark.parametrize("explicit", [False, True])
def test_folder_only_concurrency_requires_a_new_baseline_and_none_keeps_the_entry_folder(journal_cfg, explicit):
    candidate = selected(journal_cfg)
    create(journal_cfg, [(profile.JOURNAL_DIR_META_KEY, "old raw")])
    baseline = flow.read_choice_snapshot(journal_cfg, context(journal_cfg), stopped=NEVER)
    with closing(db.connect(journal_cfg.db_path)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, profile.JOURNAL_DIR_META_KEY, "concurrent raw <&>")
        conn.execute("COMMIT")
    path = str(candidate.journal_dir) if explicit else None
    refused = save(journal_cfg, path, baseline=baseline)
    assert refused.state == "safe_failure" and refused.reason == "changed"
    assert refused.effective_settings is None
    assert read_meta(journal_cfg) == {profile.JOURNAL_DIR_META_KEY: "concurrent raw <&>"}
    received = save(journal_cfg, path)
    assert received.state == "saved"
    assert read_meta(journal_cfg)[profile.JOURNAL_DIR_META_KEY] == (path if explicit else "concurrent raw <&>")
    assert received.effective_settings.journal_dir == (candidate.journal_dir if explicit else journal_cfg.journal_dir)
    if not explicit:
        assert received.effective_settings is journal_cfg


def test_a_seed_replacement_requires_a_real_fresh_save_context_not_the_observation_context(journal_cfg):
    candidate = selected(journal_cfg)
    create(journal_cfg, [(profile.JOURNAL_DIR_META_KEY, "preserved raw")])
    observed = receive(candidate)
    assert observed.snapshot.state == "received"
    replacement = replace(journal_cfg, data_dir=journal_cfg.data_dir.with_name("seed source"))
    create(replacement, [(profile.JOURNAL_DIR_META_KEY, "preserved raw"), ("seed:installed", "SYNTHETIC seed")])
    replacement.db_path.replace(journal_cfg.db_path)
    refused = save(journal_cfg, str(candidate.journal_dir), baseline=observed.snapshot)
    assert refused.state == "safe_failure" and refused.reason == "changed" and refused.effective_settings is None
    accepted = save(journal_cfg, str(candidate.journal_dir))
    assert accepted.state == "saved"
    assert accepted.attempt.context.settings_identity == id(journal_cfg)
    assert accepted.attempt.context.db_identity == context(journal_cfg).db_identity
    assert accepted.effective_settings.journal_dir == candidate.journal_dir
    assert read_meta(journal_cfg)["seed:installed"] == "SYNTHETIC seed"


@pytest.mark.parametrize("fault", ["commit", "close", "rollback"])
def test_unconfirmed_commit_or_cleanup_never_transports_effective_settings(journal_cfg, monkeypatch, fault):
    candidate = selected(journal_cfg)
    create(journal_cfg)
    original = db.connect
    calls = []

    def connect(path, **kwargs):
        calls.append(path)
        conn = original(path, **kwargs)
        return conn if len(calls) == 1 else ConnectionFault(conn, **{fault: True})

    monkeypatch.setattr(db, "connect", connect)
    if fault == "rollback":
        monkeypatch.setattr(repo, "apply_squadron_change", lambda *_: (_ for _ in ()).throw(ValueError("PRIVATE")))
    result = save(journal_cfg, str(candidate.journal_dir))
    assert result.state == "fatal" and result.effective_settings is None
    assert "PRIVATE" not in result.reason
    if fault == "close":
        assert read_meta(journal_cfg)[profile.JOURNAL_DIR_META_KEY] == str(candidate.journal_dir)
    else:
        assert profile.JOURNAL_DIR_META_KEY not in read_meta(journal_cfg)


def test_retry_identity_includes_the_explicit_folder_and_the_policy(journal_cfg, monkeypatch):
    candidate = selected(journal_cfg)
    create(journal_cfg)
    original = repo.set_meta

    def fail_marker(conn, key, value):
        if key == "ui:welcomed":
            raise sqlite3.OperationalError("PRIVATE synthetic fault")
        return original(conn, key, value)

    monkeypatch.setattr(repo, "set_meta", fail_marker)
    path = str(candidate.journal_dir)
    failed = save(journal_cfg, path)
    assert failed.state == "safe_failure" and failed.rollback_state == "confirmed"
    assert failed.attempt.choices.journal_dir == path and failed.attempt.journal_choice_allowed is True
    assert failed.effective_settings is None and read_meta(journal_cfg) == {}
    monkeypatch.setattr(repo, "set_meta", original)
    changed_path = save(journal_cfg, str(journal_cfg.journal_dir), retry=failed.attempt)
    assert changed_path.state == "safe_failure" and changed_path.reason == "changed"
    changed_policy = save(journal_cfg, path, retry=replace(failed.attempt, journal_choice_allowed=False))
    assert changed_policy.state == "safe_failure" and changed_policy.reason == "changed"
    received = save(journal_cfg, path, retry=failed.attempt)
    assert received.state == "saved" and received.attempt.now == NOW
    assert received.effective_settings.journal_dir == candidate.journal_dir


@pytest.mark.parametrize("phase", ["validation", "power", "commander"])
@pytest.mark.parametrize("change", ["stop", "database"])
@pytest.mark.parametrize("raises", [False, True])
def test_selected_reader_exits_reject_changed_context_even_when_the_reader_raises(
    journal_cfg, monkeypatch, phase, change, raises, caplog
):
    candidate = selected(journal_cfg)
    owner = context(candidate)
    stopped, calls = threading.Event(), []

    def alter():
        if change == "stop":
            stopped.set()
        else:
            create(candidate, [("external:change", "SYNTHETIC")])
        if raises:
            raise RuntimeError("PRIVATE reader failure")

    def validate(folder, data):
        calls.append("validation")
        assert folder == candidate.journal_dir and data == candidate.data_dir
        if phase == "validation":
            alter()
        return None

    def power(folder):
        calls.append("power")
        assert folder == candidate.journal_dir
        if phase == "power":
            alter()
        return POWER

    def commander(folder):
        calls.append("commander")
        assert folder == candidate.journal_dir and phase == "commander"
        alter()
        return "PRIVATE unreceived Commander"

    monkeypatch.setattr(profile, "journal_dir_refusal", validate)
    monkeypatch.setattr(identity, "pledged_power", power)
    monkeypatch.setattr(identity, "commander_name", commander)
    result = flow.read_selected_journal_facts(candidate, owner, stopped=stopped.is_set)
    assert calls == ["validation", "power", "commander"][: ["validation", "power", "commander"].index(phase) + 1]
    assert result.snapshot.state == "unknown" and result.snapshot.fields == ()
    assert result.power_candidate is None and result.game is None and result.context == owner
    assert caplog.records == []


@pytest.mark.parametrize("result", ["missing", "data", "unknown", 7, RuntimeError("PRIVATE validation")])
def test_a_refused_selection_cannot_read_power_or_name_and_keeps_its_snapshot(journal_cfg, monkeypatch, result):
    candidate = selected(journal_cfg)
    create(candidate, [(profile.JOURNAL_DIR_META_KEY, "previous raw")])
    before = read_meta(candidate)

    def validate(*_args):
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(profile, "journal_dir_refusal", validate)
    monkeypatch.setattr(identity, "pledged_power", lambda *_: pytest.fail("Refused power reader"))
    monkeypatch.setattr(identity, "commander_name", lambda *_: pytest.fail("Refused name reader"))
    facts = receive(candidate)
    state = result if result in ("missing", "data") else "unknown"
    assert facts.snapshot.state == "received" and len(facts.snapshot.fields) == len(flow.CHOICE_KEYS)
    assert facts.game == flow.StartupGameFacts(state) and facts.power_candidate is None
    assert read_meta(candidate) == before


@pytest.mark.parametrize("source", ["stored", "configuration", "reader", "unknown"])
def test_selected_power_uses_the_same_priority_but_only_after_validation(journal_cfg, monkeypatch, source):
    candidate = selected(journal_cfg)
    if source == "stored":
        create(candidate, [("ui:power", POWER)])
    elif source == "configuration":
        candidate = replace(candidate, power=POWER)
    calls = []

    def validate(*_args):
        calls.append("validation")
        return None

    def power(folder):
        calls.append("power")
        assert folder == candidate.journal_dir
        return None if source == "unknown" else POWER

    def commander(folder):
        calls.append("commander")
        assert folder == candidate.journal_dir
        return "SYNTHETIC Commander"

    monkeypatch.setattr(profile, "journal_dir_refusal", validate)
    monkeypatch.setattr(identity, "pledged_power", power)
    monkeypatch.setattr(identity, "commander_name", commander)
    facts = receive(candidate)
    assert calls == (
        ["validation", "power", "commander"] if source in ("reader", "unknown") else ["validation", "commander"]
    )
    assert facts.power_candidate == (None if source == "unknown" else POWER)
    assert facts.game == flow.StartupGameFacts("accepted", "SYNTHETIC Commander")


def test_initial_acquisition_keeps_the_received_power_validation_name_order(journal_cfg, monkeypatch):
    calls = []
    monkeypatch.setattr(identity, "pledged_power", lambda *_: calls.append("power") or POWER)
    monkeypatch.setattr(profile, "journal_dir_refusal", lambda *_: calls.append("validation"))
    monkeypatch.setattr(identity, "commander_name", lambda *_: calls.append("commander") or "SYNTHETIC")
    facts = flow.read_startup_facts(journal_cfg, context(journal_cfg), stopped=NEVER)
    assert calls == ["power", "validation", "commander"]
    assert facts.power_candidate == POWER and facts.game == flow.StartupGameFacts("accepted", "SYNTHETIC")


@pytest.mark.parametrize("kind", ["welcomed", "unknown", "stopped"])
def test_selected_early_returns_run_no_optional_readers(journal_cfg, monkeypatch, kind):
    if kind == "welcomed":
        create(journal_cfg, [("ui:welcomed", "SYNTHETIC earlier version")])
    elif kind == "unknown":
        create(journal_cfg, [(profile.JOURNAL_DIR_META_KEY, b"PRIVATE foreign type")])
    monkeypatch.setattr(profile, "journal_dir_refusal", lambda *_: pytest.fail("Unexpected validation"))
    monkeypatch.setattr(identity, "pledged_power", lambda *_: pytest.fail("Unexpected power reader"))
    monkeypatch.setattr(identity, "commander_name", lambda *_: pytest.fail("Unexpected name reader"))
    facts = receive(journal_cfg, stopped=lambda: kind == "stopped")
    assert facts.game is None and facts.power_candidate is None
    assert facts.snapshot.state == ("received" if kind == "welcomed" else "unknown")


@pytest.mark.parametrize("name", [None, "", " \n\t", True, 3, b"PRIVATE", ["PRIVATE"], RuntimeError("PRIVATE")])
def test_selected_unknown_name_stays_optional_and_never_becomes_a_stored_fact(journal_cfg, monkeypatch, name, caplog):
    candidate = replace(selected(journal_cfg), power=POWER)

    def commander(_folder):
        if isinstance(name, Exception):
            raise name
        return name

    monkeypatch.setattr(identity, "commander_name", commander)
    facts = receive(candidate)
    assert facts.game == flow.StartupGameFacts("accepted") and facts.power_candidate == POWER
    assert facts.snapshot.state == "database_absent" and caplog.records == []
    assert not candidate.db_path.exists()


def test_selected_real_readers_use_only_the_candidate_and_keep_normalized_names_private(journal_cfg, monkeypatch):
    candidate = selected(journal_cfg)
    path = candidate.journal_dir / "Journal.2026-10-24T16.00.00.01.log"
    original = "\n".join(
        json.dumps(event, ensure_ascii=False)
        for event in [
            {"event": "LoadGame", "Commander": "  SYNTHETIC\t<&é Ω>   Commander "},
            {"event": "Powerplay", "Power": POWER},
        ]
    ).encode("utf-8")
    path.write_bytes(original)
    calls, results = [], []
    real_validator, real_power, real_name = profile.journal_dir_refusal, identity.pledged_power, identity.commander_name
    ui_thread = threading.get_ident()

    def observed(kind, function):
        def invoke(*args):
            calls.append((kind, args[0], threading.get_ident()))
            return function(*args)

        return invoke

    monkeypatch.setattr(profile, "journal_dir_refusal", observed("validation", real_validator))
    monkeypatch.setattr(identity, "pledged_power", observed("power", real_power))
    monkeypatch.setattr(identity, "commander_name", observed("commander", real_name))
    worker = threading.Thread(target=lambda: results.append(receive(candidate)))
    worker.start()
    worker.join(10)
    assert not worker.is_alive() and len(results) == 1
    assert results[0].game == flow.StartupGameFacts("accepted", "SYNTHETIC <&é Ω> Commander")
    assert results[0].power_candidate == POWER
    assert [kind for kind, _folder, _thread in calls] == ["validation", "power", "commander"]
    assert all(folder == candidate.journal_dir and thread != ui_thread for _kind, folder, thread in calls)
    assert path.read_bytes() == original and not journal_cfg.data_dir.exists()
