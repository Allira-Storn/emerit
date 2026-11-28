# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise issued revisit tickets and the real writer's positive commit evidence."""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from emerit import candidates, profile
from emerit.app import first_launch as flow
from emerit.app import revisit_choices as revisit
from emerit.app.engine import AppEngine
from emerit.config import Settings
from emerit.storage import db, repo, schema

NOW = datetime(2026, 10, 25, 12, tzinfo=UTC)
POWER = "Aisling Duval"


def NEVER():
    return False


@pytest.fixture
def engine(tmp_path, monkeypatch):
    journal = tmp_path / "synthetic-journal-A"
    journal.mkdir()
    settings = Settings(
        power=POWER,
        journal_dir=journal,
        data_dir=tmp_path / "synthetic-data",
        offline_mode=True,
        jobs_enabled=False,
        update_check=False,
        eddn_enabled=False,
    )
    conn = db.connect(settings.db_path)
    schema.initialize(conn)
    conn.execute("BEGIN IMMEDIATE")
    for key, value in {
        "ui:welcomed": "synthetic-existing-welcome",
        "ui:power": POWER,
        "ui:language": "en",
        "squadron:name": "Synthetic retained squadron",
        "squadron:faction": "Synthetic old faction",
    }.items():
        repo.set_meta(conn, key, value)
    conn.execute("COMMIT")
    conn.close()
    result = AppEngine(settings, clock=lambda: NOW, enable_journal=False, enable_eddn=False)
    monkeypatch.setattr(result, "_request_safely", lambda *_a, **_k: None)
    try:
        yield result
    finally:
        result.stop()


def observed(engine, *, request=1, policy=True):
    result = engine.read_revisit_choices(owner=41, request=request, journal_choice_allowed=policy, stopped=NEVER)
    assert result.facts.snapshot.state == "received"
    return result


def attempt(engine, received, **changes):
    chosen = flow.InitialChoices(engine.power, "Synthetic new faction")
    chosen = revisit.normalize_choices(replace(chosen, **changes), rules=engine.rules)
    return revisit.RevisitAttempt(received.context, received.facts.snapshot.fields, chosen, NOW)


def finish(engine, candidate):
    handle = engine.save_revisited_choices(candidate, stopped=NEVER)
    assert handle.done.wait(5), "synthetic writer did not finish"
    return handle, engine.revisit_result(handle, candidate)


def metadata(engine):
    conn = engine._read()
    try:
        return dict(conn.execute("SELECT key,value FROM meta"))
    finally:
        conn.close()


def change_meta(engine, key, value):
    conn = db.connect(engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, key, value)
        conn.execute("COMMIT")
    finally:
        conn.close()


@pytest.mark.parametrize("key", [repo.SQUADRON_MEMBERSHIP_AT_META_KEY, repo.SQUADRON_STARTUP_META_KEY])
def test_a_newer_membership_receipt_prevents_a_stale_declaration(engine, key):
    received = observed(engine)
    candidate = attempt(engine, received, no_squadron=True)
    change_meta(engine, key, "2026-10-25T11:55:00Z")
    before = metadata(engine)
    _handle, result = finish(engine, candidate)
    assert result.state == "admission_refused" and result.receipt.reason == "changed"
    assert metadata(engine) == before


@pytest.mark.parametrize("interruption", ["declaration", "other_squadron"])
def test_pending_squadron_settings_cannot_write_over_a_membership_change(engine, monkeypatch, interruption):
    submit = engine._write
    changes = []
    engine.subscribe(lambda kind, data: changes.append(data) if kind == "squadron" else None)

    def change_membership_before_writer(label, write, after):
        conn = db.connect(engine.settings.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            if interruption == "declaration":
                repo.declare_no_squadron(conn, NOW)
            else:
                repo.observe_squadron_membership(conn, "startup", NOW, "Synthetic other team", "")
            conn.execute("COMMIT")
        finally:
            conn.close()
        return submit(label, write, after)

    monkeypatch.setattr(engine, "_write", change_membership_before_writer)
    engine.set_squadron({"principal": "mining", "faction": "Stale faction"})
    state = engine.squadron()
    if interruption == "declaration":
        assert state.get("declared_absent_at")
    else:
        assert state["name"] == "Synthetic other team"
    assert not state["principal"] and not state["faction"]
    assert changes == [{"membership": True}]


def test_transports_are_immutable_and_context_rejects_boolean_ids(engine):
    result = observed(engine)
    with pytest.raises(FrozenInstanceError):
        result.context.owner = 8
    assert not hasattr(result.context, "__dict__")
    assert revisit.valid_context(result.context)
    assert not revisit.valid_context(replace(result.context, owner=True))
    assert not revisit.valid_context(replace(result.context, journal_choice_allowed=1))
    assert revisit.valid_fields(result.facts.snapshot.fields)
    assert not revisit.valid_fields(tuple(reversed(result.facts.snapshot.fields)))


@pytest.mark.parametrize(
    "changes",
    [
        {"language": "en"},
        {"power": "synthetic unknown power"},
        {"activities": frozenset()},
        {"activities": frozenset({"unknown"})},
        {"methods": frozenset({"laser"})},
        {"activities": frozenset({"bounty_hunting"}), "methods": frozenset({"laser"})},
        {"activities": frozenset({"sell_mined_resources"})},
        {"activities": frozenset({"sell_mined_resources"}), "methods": frozenset({"unknown"})},
        {"journal_dir": ""},
    ],
)
def test_normalizer_refuses_non_intents_without_acquiring_data(engine, monkeypatch, changes):
    monkeypatch.setattr(flow, "capture_context", lambda *_a, **_k: pytest.fail("normalizer acquired context"))
    with pytest.raises(ValueError):
        revisit.normalize_choices(replace(flow.InitialChoices(POWER, ""), **changes), rules=engine.rules)


def test_normalizer_preserves_unspecified_preferences_and_normalizes_only_explicit_text(engine):
    result = revisit.normalize_choices(flow.InitialChoices(POWER, "  Synthetic faction  "), rules=engine.rules)
    assert result == flow.InitialChoices(POWER, "Synthetic faction")
    assert result.activities is result.methods is result.journal_dir is None


def test_revisit_after_welcome_reuses_observations_with_owned_rules_without_startup_mutations(engine, monkeypatch):
    calls = []
    monkeypatch.setattr(flow, "prepare_database", lambda *_a, **_k: pytest.fail("revisit prepared database"))
    monkeypatch.setattr(flow, "save_initial_choices", lambda *_a, **_k: pytest.fail("revisit used startup writer"))
    monkeypatch.setattr(flow, "load_rules", lambda *_a, **_k: pytest.fail("revisit reloaded rules"))
    original = flow._power_candidate

    def power(*args, **kwargs):
        assert kwargs["rules"] is engine.rules
        calls.append("power")
        return original(*args, **kwargs)

    monkeypatch.setattr(flow, "_power_candidate", power)
    monkeypatch.setattr(flow, "_directory_state", lambda *_a: calls.append("directory") or "accepted")
    monkeypatch.setattr(flow, "_commander_name", lambda *_a: calls.append("commander") or "Synthetic CMDR")
    monkeypatch.setattr(flow, "_squadron_observation", lambda *_a, **_k: calls.append("squadron") or None)
    before = metadata(engine)
    current = observed(engine)
    assert calls == ["power", "directory", "commander", "squadron"]
    assert current.facts.power_candidate == POWER
    assert metadata(engine) == before
    calls.clear()
    legacy = flow.read_startup_facts(engine.settings, current.context.startup, stopped=NEVER)
    assert legacy.game is None and calls == []


def test_detached_folder_reads_in_received_order_and_never_replaces_running_settings(engine, tmp_path, monkeypatch):
    current = observed(engine)
    settings = engine.settings
    folder = tmp_path / "synthetic-journal-B"
    folder.mkdir()
    calls = []
    original = flow._power_candidate
    monkeypatch.setattr(
        flow, "_directory_state", lambda cfg, path: calls.append(("directory", cfg.journal_dir)) or "accepted"
    )

    def power(*args, **kwargs):
        calls.append(("power", args[0].journal_dir))
        assert kwargs["rules"] is engine.rules
        return original(*args, **kwargs)

    monkeypatch.setattr(flow, "_power_candidate", power)
    monkeypatch.setattr(flow, "_commander_name", lambda ctx: calls.append(("commander", ctx.journal_path)) or None)
    chosen = engine.read_revisit_journal_choice(current, str(folder), request=2, stopped=NEVER)
    assert chosen.journal_choice == str(folder)
    assert calls == [("directory", folder), ("power", folder), ("commander", str(folder))]
    assert engine.settings is settings and engine.settings.journal_dir != folder
    assert chosen.context.startup.journal_path == str(settings.journal_dir)
    assert chosen.facts.context.journal_path == str(folder)


def test_rejected_folder_revokes_ticket_but_allows_previous_choice_with_new_actual_context(engine, tmp_path):
    first = observed(engine)
    folder = tmp_path / "synthetic-journal-B"
    folder.mkdir()
    accepted = engine.read_revisit_journal_choice(first, str(folder), request=2, stopped=NEVER)
    refused = engine.read_revisit_journal_choice(accepted, str(tmp_path / "missing"), request=3, stopped=NEVER)
    assert refused.journal_choice is None and refused.facts.game.directory_state == "missing"
    assert refused.context is not accepted.context
    with pytest.raises(ValueError):
        engine.read_revisit_journal_choice(accepted, str(folder), request=4, stopped=NEVER)
    retained = revisit.RevisitFacts(refused.context, first.facts, accepted.journal_choice)
    handle, result = finish(engine, attempt(engine, retained, journal_dir=retained.journal_choice))
    assert result.state == "saved" and handle.committed
    assert metadata(engine)[profile.JOURNAL_DIR_META_KEY] == str(folder)
    assert engine.settings.journal_dir == Path(first.context.startup.journal_path)


@pytest.mark.parametrize("policy", [False, None])
def test_cli_policy_never_becomes_picker_permission_and_direct_folder_write_is_refused(engine, tmp_path, policy):
    current = observed(engine, policy=policy)
    folder = tmp_path / "synthetic-journal-B"
    folder.mkdir()
    handle, result = finish(engine, attempt(engine, current, journal_dir=str(folder)))
    assert handle.committed and handle.error is None
    assert result.state == "admission_refused" and result.receipt.reason == "journal_policy"
    assert profile.JOURNAL_DIR_META_KEY not in metadata(engine)


@pytest.mark.parametrize("policy", [False, None])
def test_cli_policy_does_not_block_other_choices(engine, policy):
    current = observed(engine, policy=policy)
    _, result = finish(engine, attempt(engine, current))
    assert result.state == "saved"


def test_forged_equal_context_is_not_an_engine_issued_ticket(engine):
    current = observed(engine)
    forged = replace(current, context=replace(current.context))
    with pytest.raises(ValueError):
        engine.read_revisit_journal_choice(forged, str(engine.settings.journal_dir), request=2, stopped=NEVER)
    _, result = finish(engine, attempt(engine, forged))
    assert result.state == "admission_refused" and result.receipt.reason == "context"


def test_stop_during_optional_reader_returns_unknown_and_blocks_save(engine, monkeypatch):
    stop = threading.Event()

    def name(_context):
        stop.set()
        raise RuntimeError("synthetic private detail")

    monkeypatch.setattr(flow, "_commander_name", name)
    result = engine.read_revisit_choices(owner=41, request=1, journal_choice_allowed=True, stopped=stop.is_set)
    assert result.facts.snapshot.state == "unknown" and result.facts.game is None
    # The stopped request cannot be converted into a received baseline by the caller.
    assert not engine._revisit_facts_known


def test_changed_settings_during_optional_reader_is_not_received(engine, monkeypatch):
    def name(_context):
        engine.settings = replace(engine.settings)
        return "Synthetic CMDR"

    monkeypatch.setattr(flow, "_commander_name", name)
    result = engine.read_revisit_choices(owner=41, request=1, journal_choice_allowed=True, stopped=NEVER)
    assert result.facts.snapshot.state == "unknown" and not engine._revisit_facts_known


def test_cas_change_commits_only_a_controlled_refusal_and_requires_new_confirmation(engine):
    current = observed(engine)
    old = attempt(engine, current)
    change_meta(engine, "squadron:faction", "Synthetic concurrent faction")
    before = metadata(engine)
    handle, result = finish(engine, old)
    assert result.state == "admission_refused" and result.receipt.reason == "changed"
    assert handle.committed and handle.error is None and result.receipt.changed == ()
    assert metadata(engine) == before
    with pytest.raises(ValueError):
        engine.save_revisited_choices(old, stopped=NEVER)
    confirmed = replace(old, baseline=result.receipt.current_fields)
    _, saved = finish(engine, confirmed)
    assert saved.state == "saved"
    assert metadata(engine)["squadron:faction"] == old.choices.faction


def test_success_preserves_non_intents_and_never_changes_active_journal(engine, tmp_path):
    current = observed(engine)
    before = metadata(engine)
    active = engine.settings.journal_dir
    folder = tmp_path / "synthetic-journal-B"
    folder.mkdir()
    candidate = attempt(
        engine,
        current,
        journal_dir=str(folder),
        activities=frozenset({"sell_mined_resources"}),
        methods=frozenset({"laser"}),
    )
    handle, result = finish(engine, candidate)
    assert result.state == "saved" and handle.receipt is result.receipt
    after = metadata(engine)
    for key in ("ui:welcomed", "ui:language", "squadron:name"):
        assert after[key] == before[key]
    assert engine.settings.journal_dir == active and engine.journal_choice == str(folder)
    assert engine.activities == frozenset({"sell_mined_resources"})
    assert engine.mining_methods == frozenset({"laser"})
    with pytest.raises(ValueError):
        engine.save_revisited_choices(candidate, stopped=NEVER)


def test_background_false_still_submits_without_waiting_and_cannot_save_while_pending(engine, monkeypatch):
    current = observed(engine)
    candidate = attempt(engine, current, faction="Synthetic old faction", activities=frozenset({"bounty_hunting"}))
    entered, release = threading.Event(), threading.Event()
    original = repo.set_chosen_activities

    def held(conn, value):
        original(conn, value)
        entered.set()
        assert release.wait(5)

    monkeypatch.setattr(repo, "set_chosen_activities", held)
    before = engine.activities
    assert engine.background_writes is False
    handle = engine.save_revisited_choices(candidate, stopped=NEVER)
    try:
        assert entered.wait(5)
        assert not handle.done.is_set() and not handle.committed and handle.receipt is None
        assert engine.revisit_result(handle, candidate).state == "pending"
        assert engine.activities == before and repo.ACTIVITIES_META_KEY not in metadata(engine)
        with pytest.raises(ValueError):
            engine.save_revisited_choices(replace(candidate), stopped=NEVER)
    finally:
        release.set()
    assert handle.done.wait(5) and engine.revisit_result(handle, candidate).state == "saved"


def test_committed_receipt_remains_pending_until_after_returns(engine, monkeypatch):
    candidate = attempt(engine, observed(engine))
    entered, release = threading.Event(), threading.Event()

    def held(kind, _payload):
        if kind == "profile":
            entered.set()
            assert release.wait(5)

    monkeypatch.setattr(engine, "_emit", held)
    handle = engine.save_revisited_choices(candidate, stopped=NEVER)
    try:
        assert entered.wait(5)
        assert handle.committed and handle.receipt.state == "applied" and not handle.done.is_set()
        assert engine.revisit_result(handle, candidate).state == "pending"
    finally:
        release.set()
    assert handle.done.wait(5) and engine.revisit_result(handle, candidate).state == "saved"


def test_exception_after_commit_proves_storage_but_never_allows_a_second_save(engine, monkeypatch):
    candidate = attempt(engine, observed(engine))

    def broken(kind, _payload):
        if kind == "profile":
            raise RuntimeError("synthetic projection failure")

    monkeypatch.setattr(engine, "_emit", broken)
    handle, result = finish(engine, candidate)
    assert handle.committed and handle.error is None and isinstance(handle.callback_error, RuntimeError)
    assert result.state == "saved_projection_failed"
    assert metadata(engine)["squadron:faction"] == candidate.choices.faction
    with pytest.raises(ValueError):
        engine.save_revisited_choices(replace(candidate), stopped=NEVER)


def test_absent_after_ack_cannot_be_inferred_from_callback_error_none(engine, monkeypatch):
    candidate = attempt(engine, observed(engine))
    # The real writer commits normally; simulate the documented after-abort evidence
    # without killing its thread with an unhandled BaseException.
    original = engine._writes.submit

    def without_after(label, write, after=None):
        return original(label, write, None)

    monkeypatch.setattr(engine._writes, "submit", without_after)
    handle, result = finish(engine, candidate)
    assert handle.committed and handle.error is None and handle.callback_error is None
    assert result.state == "saved_projection_failed"
    assert metadata(engine)["squadron:faction"] == candidate.choices.faction


def test_exception_after_mutation_has_no_controlled_refusal_or_retry(engine, monkeypatch):
    candidate = attempt(engine, observed(engine), activities=frozenset({"bounty_hunting"}))
    original = repo.set_chosen_activities
    before = metadata(engine)

    def broken(conn, value):
        original(conn, value)
        raise sqlite3.OperationalError("synthetic failure after mutation")

    monkeypatch.setattr(repo, "set_chosen_activities", broken)
    handle, result = finish(engine, candidate)
    assert not handle.committed and handle.receipt is None and handle.error is not None
    assert result.state == "unknown_non_retryable" and result.receipt is None
    assert metadata(engine) == before
    with pytest.raises(ValueError):
        engine.save_revisited_choices(replace(candidate), stopped=NEVER)


def test_terminal_result_is_ram_only_and_rejects_foreign_handle_or_attempt(engine, monkeypatch):
    candidate = attempt(engine, observed(engine))
    handle, result = finish(engine, candidate)
    assert result.state == "saved"
    monkeypatch.setattr(flow, "capture_context", lambda *_a, **_k: pytest.fail("result read filesystem"))
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("result read database"))
    assert engine.revisit_result(handle, candidate).state == "saved"
    assert engine.revisit_result(handle, replace(candidate)).state == "unknown_non_retryable"
    assert engine.revisit_result(object(), candidate).state == "unknown_non_retryable"


def test_power_projection_keeps_canonical_recap_generation_and_settings_replacement(engine):
    current = observed(engine)
    other = next(key for key in engine.rules.headquarters if key != engine.power)
    original_settings, generation = engine.settings, engine.recap_generation()
    candidate = attempt(engine, current, power=other)
    _, result = finish(engine, candidate)
    assert result.state == "saved" and engine.power == other
    assert engine.settings is not original_settings
    assert engine.settings.journal_dir == original_settings.journal_dir
    # Canonical power, squadron and profile projections can each invalidate it.
    assert engine.recap_generation() > generation


def test_unspecified_preferences_preserve_existing_raw_values(engine):
    change_meta(engine, repo.ACTIVITIES_META_KEY, "bounty_hunting,bounty_hunting")
    change_meta(engine, repo.MINING_METHODS_META_KEY, "planetary,laser")
    candidate = attempt(engine, observed(engine))
    before = metadata(engine)
    _, result = finish(engine, candidate)
    assert result.state == "saved"
    after = metadata(engine)
    for key in (repo.ACTIVITIES_META_KEY, repo.MINING_METHODS_META_KEY):
        assert after[key] == before[key]
    assert set(engine.activities) <= set(candidates.SCOREABLE_ACTIVITIES)


@pytest.mark.parametrize("changed", ["settings", "stop", "ticket", "copied_ticket"])
def test_last_receipt_admission_is_ram_only_and_rejects_late_changes(engine, monkeypatch, changed):
    current = observed(engine)
    assert engine.admit_revisit_read(current)
    if changed == "settings":
        engine.settings = replace(engine.settings)
    elif changed == "stop":
        engine.stop_event.set()
    elif changed == "ticket":
        observed(engine, request=2)
    else:
        current = replace(current, context=replace(current.context))
    monkeypatch.setattr(flow, "capture_context", lambda *_a, **_k: pytest.fail("RAM admission read filesystem"))
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("RAM admission read database"))
    assert not engine.admit_revisit_read(current)


def test_last_receipt_admission_allows_actual_unknown_read_without_reclassifying_storage(engine, monkeypatch):
    monkeypatch.setattr(flow, "read_choice_snapshot", lambda *_a, **_k: (_ for _ in ()).throw(ValueError("synthetic")))
    current = engine.read_revisit_choices(owner=41, request=1, journal_choice_allowed=None, stopped=NEVER)
    assert current.facts.snapshot.state == "unknown"
    monkeypatch.setattr(flow, "capture_context", lambda *_a, **_k: pytest.fail("RAM admission read filesystem"))
    assert engine.admit_revisit_read(current)


def test_result_never_applies_read_admission_to_a_saved_power_change(engine):
    current = observed(engine)
    other = next(key for key in engine.rules.headquarters if key != engine.power)
    candidate = attempt(engine, current, power=other)
    handle, result = finish(engine, candidate)
    assert not engine.admit_revisit_read(current)
    assert result.state == engine.revisit_result(handle, candidate).state == "saved"


@pytest.mark.parametrize("background", [False, True])
def test_admission_is_reserved_before_submit_returns(engine, monkeypatch, background):
    candidate = attempt(engine, observed(engine))
    engine.background_writes = background
    entered, release = threading.Event(), threading.Event()
    submitted, returned, errors = [], [], []
    original = engine._writes.submit

    def held(label, write, after=None):
        submitted.append(label)
        entered.set()
        assert release.wait(5)
        return original(label, write, after)

    def first_save():
        try:
            returned.append(engine.save_revisited_choices(candidate, stopped=NEVER))
        except BaseException as error:
            errors.append(error)

    monkeypatch.setattr(engine._writes, "submit", held)
    first = threading.Thread(target=first_save)
    first.start()
    try:
        assert entered.wait(5)
        assert engine._revisit_admission.handle is None
        with pytest.raises(ValueError, match="reserved"):
            engine.save_revisited_choices(replace(candidate), stopped=NEVER)
        assert submitted == ["revisit choices"]
        assert metadata(engine)["squadron:faction"] != candidate.choices.faction
    finally:
        release.set()
        first.join(5)
    assert not first.is_alive() and errors == [] and len(returned) == 1
    assert returned[0].done.wait(5)
    assert engine.revisit_result(returned[0], candidate).state == "saved"


@pytest.mark.parametrize("original_policy,new_policy", [(False, True), (None, True), (True, False)])
def test_same_owner_cannot_replace_received_cli_policy(engine, original_policy, new_policy):
    current = observed(engine, policy=original_policy)
    with pytest.raises(ValueError, match="policy cannot change"):
        observed(engine, request=2, policy=new_policy)
    assert engine.admit_revisit_read(current)
    assert current.context.journal_choice_allowed is original_policy


@pytest.mark.parametrize("policy", [True, False, None])
def test_new_owner_keeps_session_cli_policy_and_cannot_reset_its_origin(engine, policy):
    current = observed(engine, policy=policy)
    reopened = engine.read_revisit_choices(owner=42, request=1, journal_choice_allowed=policy, stopped=NEVER)
    assert reopened.context.owner == 42 and reopened.context.journal_choice_allowed is policy
    assert not engine.admit_revisit_read(current) and engine.admit_revisit_read(reopened)
    with pytest.raises(ValueError, match="policy cannot change"):
        engine.read_revisit_choices(
            owner=43, request=1, journal_choice_allowed=False if policy is True else True, stopped=NEVER
        )
    assert engine.admit_revisit_read(reopened)


@pytest.mark.parametrize(
    "reader", [flow.read_startup_facts, flow.read_selected_journal_facts], ids=["startup", "selected"]
)
@pytest.mark.parametrize("candidate", [None, object()], ids=["none", "foreign"])
def test_legacy_readers_do_not_load_rules_without_a_text_power_candidate(engine, monkeypatch, reader, candidate):
    change_meta(engine, "ui:welcomed", "")
    change_meta(engine, "ui:power", "")
    settings = replace(engine.settings, power="")
    context = flow.capture_context(settings, owner=43, serial=1)
    acquired = []
    monkeypatch.setattr(profile, "resolve_power", lambda *_a, **_k: candidate)
    monkeypatch.setattr(flow, "load_rules", lambda *_a, **_k: acquired.append("rules") or engine.rules)
    before = metadata(engine)
    received = reader(settings, context, stopped=NEVER)
    assert received.snapshot.state == "received" and received.power_candidate is None
    assert received.game.directory_state == "accepted"
    assert acquired == [] and metadata(engine) == before
