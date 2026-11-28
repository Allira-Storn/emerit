# SPDX-License-Identifier: GPL-3.0-or-later
"""A journal source follows the actual applied folder, not a preference lookup."""

from __future__ import annotations

from dataclasses import replace

import pytest

from emerit import profile
from emerit.app import first_launch
from emerit.storage import repo
from tests import test_first_launch_journal_choice_qt as journal_cases
from tests.test_first_launch_journal_choice_qt import (
    choose,
    drain,
    finish_ready_here,
    seed_step,
)

scenario = journal_cases.scenario


def store_folder(conn, folder):
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, profile.JOURNAL_DIR_META_KEY, str(folder))
    conn.execute("COMMIT")


@pytest.mark.parametrize("case", ["absent", "equal", "missing", "different"])
def test_existing_folder_resolution_emits_only_an_applied_choice_with_one_read(settings, conn, tmp_path, case):
    selected = tmp_path / "selected synthetic journals"
    selected.mkdir()
    if case != "absent":
        store_folder(
            conn, {"equal": settings.journal_dir, "missing": tmp_path / "missing", "different": selected}[case]
        )
    statements, received = [], []
    conn.set_trace_callback(statements.append)
    try:
        effective = profile.with_journal_dir(settings, conn, received=received.append)
    finally:
        conn.set_trace_callback(None)
    reads = [sql for sql in statements if sql.lstrip().upper().startswith("SELECT")]
    assert len(reads) == 1
    if case == "different":
        assert effective.journal_dir == selected and effective is not settings
        assert len(received) == 1 and type(received[0]) is profile.JournalSelection
        assert received[0].settings is effective
    else:
        assert effective is settings and received == []


def test_optional_callback_failure_does_not_discard_the_valid_folder(settings, conn, tmp_path):
    selected = tmp_path / "selected"
    selected.mkdir()
    store_folder(conn, selected)

    def declined(_proof):
        raise RuntimeError("SYNTHETIC optional observer failed")

    effective = profile.with_journal_dir(settings, conn, received=declined)
    assert effective.journal_dir == selected and effective is not settings
    assert profile.with_journal_dir(settings, None, received=declined) is settings


def test_qt_folder_wrapper_transports_the_same_resolver_receipt_without_a_second_read(
    settings, conn, tmp_path, monkeypatch
):
    from emerit.app import qt

    selected = tmp_path / "selected"
    selected.mkdir()
    store_folder(conn, selected)
    actual, calls, received = profile.stored_journal_dir, [], []

    def counted(connection):
        calls.append(connection)
        return actual(connection)

    monkeypatch.setattr(profile, "stored_journal_dir", counted)
    effective = qt._with_chosen_journal_dir(settings, received=received.append)
    assert len(calls) == 1 and len(received) == 1
    assert effective.journal_dir == selected and received[0].settings is effective


def test_real_first_launch_save_transports_its_applied_folder_without_an_extra_save(scenario, monkeypatch):
    choose(scenario, monkeypatch)
    seed_step(scenario)
    actual, results = first_launch.save_initial_choices, []

    def observed(*args, **kwargs):
        result = actual(*args, **kwargs)
        results.append(result)
        return result

    monkeypatch.setattr(first_launch, "save_initial_choices", observed)
    scenario.dialog._save()
    drain(scenario.app, scenario.dialog)
    finish_ready_here(scenario.dialog, scenario.session)
    assert len(results) == 1 and results[0].commit_state == "confirmed" and results[0].cleanup_confirmed
    outcome = scenario.session.outcome
    assert type(outcome.journal_selection) is profile.JournalSelection
    assert outcome.journal_selection.settings is outcome.effective_settings is results[0].effective_settings
    assert outcome.effective_settings.journal_dir == scenario.folder_b


@pytest.mark.parametrize("missing", ["attempt", "commit", "cleanup", "choice"])
def test_saved_effective_settings_without_the_causal_proof_do_not_invent_an_origin(scenario, monkeypatch, missing):
    choose(scenario, monkeypatch)
    seed_step(scenario)
    actual = first_launch.save_initial_choices

    def unproven(*args, **kwargs):
        result = actual(*args, **kwargs)
        assert result.state == "saved" and result.attempt is not None
        if missing == "attempt":
            return replace(result, attempt=None)
        if missing == "commit":
            return replace(result, commit_state="unknown")
        if missing == "cleanup":
            return replace(result, cleanup_confirmed=False)
        return replace(
            result, attempt=replace(result.attempt, choices=replace(result.attempt.choices, journal_dir=None))
        )

    monkeypatch.setattr(first_launch, "save_initial_choices", unproven)
    scenario.dialog._save()
    drain(scenario.app, scenario.dialog)
    finish_ready_here(scenario.dialog, scenario.session)
    outcome = scenario.session.outcome
    assert outcome.kind == "saved" and outcome.effective_settings.journal_dir == scenario.folder_b
    assert outcome.journal_selection is None


def test_explicit_equal_folder_without_an_applied_surcharge_stays_unqualified(scenario, monkeypatch):
    choose(scenario, monkeypatch, scenario.entry.journal_dir)
    seed_step(scenario)
    scenario.dialog._save()
    drain(scenario.app, scenario.dialog)
    finish_ready_here(scenario.dialog, scenario.session)
    assert scenario.session.outcome.effective_settings.journal_dir == scenario.entry.journal_dir
    assert scenario.session.outcome.journal_selection is None


@pytest.mark.parametrize("proof", ["exact", "equal-foreign", "absent"])
def test_run_hands_only_the_exact_saved_journal_receipt_to_engine(settings, tmp_path, monkeypatch, proof):
    from emerit.app import qt
    from tests.test_first_launch_journal_handoff_qt import launch

    selected = tmp_path / "selected"
    selected.mkdir()
    effective = replace(settings, journal_dir=selected)
    selection = {
        "exact": profile.JournalSelection(effective),
        "equal-foreign": profile.JournalSelection(replace(effective)),
        "absent": None,
    }[proof]
    outcome = first_launch.FlowOutcome("saved", effective_settings=effective, journal_selection=selection)
    actual_run, received = qt.run_ui, []

    def instrumented(*args, **kwargs):
        actual_engine = qt.AppEngine

        class Engine(actual_engine):
            def __init__(self, value, **options):
                received.append(options.get("journal_selection"))
                super().__init__(value, **options)

        monkeypatch.setattr(qt, "AppEngine", Engine)
        return actual_run(*args, **kwargs)

    monkeypatch.setattr(qt, "run_ui", instrumented)
    seen = launch(settings, monkeypatch, outcome)
    assert seen["exit_code"] == 0 and seen["engine_settings"] is effective
    assert seen["preference_reads"] == 1
    assert received == ([selection] if proof == "exact" else [None])


@pytest.mark.parametrize("allowed", [True, False])
def test_run_transports_the_pre_engine_selection_only_when_cli_policy_allows_it(
    settings, conn, tmp_path, monkeypatch, allowed
):
    from emerit.app import qt

    selected = tmp_path / "selected before engine"
    selected.mkdir()
    store_folder(conn, selected)
    actual, reads, received = profile.stored_journal_dir, [], []

    def counted(connection):
        reads.append(connection)
        return actual(connection)

    class ConstructorReached(Exception):
        pass

    def engine(value, **options):
        assert options["clock"]().isoformat() == "2026-09-14T20:00:00+00:00"
        received.append((value, options.get("journal_selection")))
        raise ConstructorReached

    monkeypatch.setattr(profile, "stored_journal_dir", counted)
    monkeypatch.setattr(qt, "_stored_language", lambda _settings: "fr")
    monkeypatch.setattr(qt.lock, "other_app", lambda _path: None)
    monkeypatch.setattr(qt, "AppEngine", engine)
    with pytest.raises(ConstructorReached):
        qt.run_ui(settings, enable_journal=False, enable_eddn=False, chosen_journal_dir=allowed, smoke=0.001)
    assert len(reads) == int(allowed) and len(received) == 1
    current, proof = received[0]
    if allowed:
        assert current.journal_dir == selected and current is not settings
        assert type(proof) is profile.JournalSelection and proof.settings is current
    else:
        assert current is settings and proof is None
