# SPDX-License-Identifier: GPL-3.0-or-later
"""The journals picker keeps one owned draft and one final effective result."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from emerit import i18n, profile, seed  # noqa: E402
from emerit.app import first_launch, welcome_qt  # noqa: E402
from emerit.journal import identity  # noqa: E402
from emerit.storage import db  # noqa: E402
from tests.test_first_launch_flow import NEVER, create  # noqa: E402
from tests.test_first_launch_flow_qt import NOW, drain, finish_ready_here  # noqa: E402

POWER_A, POWER_B = "Aisling Duval", "Zemina Torval"
NAME_A, NAME_B = "SYNTHETIC A <&é Ω>", "SYNTHETIC B <&é Ω>"


def write_game(folder, name, power):
    folder.mkdir(exist_ok=True)
    path = folder / "Journal.2026-10-24T16.00.00.01.log"
    path.write_text(
        "\n".join(
            json.dumps(event, ensure_ascii=False)
            for event in ({"event": "LoadGame", "Commander": name}, {"event": "Powerplay", "Power": power})
        ),
        encoding="utf-8",
    )
    return path


@pytest.fixture
def scenario(settings, request):
    app = QApplication.instance() or QApplication([])
    before = i18n.capture_interface()
    i18n.install("fr")
    cfg = replace(settings, seed_url="", power="", offline_mode=True, jobs_enabled=False, update_check=False)
    write_game(cfg.journal_dir, NAME_A, POWER_A)
    folder_b = cfg.journal_dir.with_name("journaux B é Ω &")
    write_game(folder_b, NAME_B, POWER_B)
    session = welcome_qt.FirstLaunchSession(cfg, journal_choice_allowed=getattr(request, "param", True))
    context = first_launch.capture_context(cfg, owner=id(session), serial=0)
    facts = first_launch.read_startup_facts(cfg, context, stopped=NEVER)
    dialog = welcome_qt.FirstLaunchDialog(session, facts, clock=lambda: NOW)
    session.dialog = dialog
    dialog._next()
    assert dialog.stack.currentIndex() == dialog.GAME
    yield SimpleNamespace(app=app, session=session, dialog=dialog, entry=cfg, folder_b=folder_b)
    if dialog._has_work():
        assert dialog._abort_before_engine()
    session.close()
    dialog.hide()
    dialog.deleteLater()
    app.processEvents()
    i18n.restore_interface(before)


def choose(scenario, monkeypatch, folder=None):
    dialog = scenario.dialog
    monkeypatch.setattr(dialog, "_pick_directory", lambda _start: str(folder or scenario.folder_b))
    dialog._choose_journal_dir()
    drain(scenario.app, dialog)
    assert not dialog._has_work()


def seed_step(scenario):
    dialog = scenario.dialog
    assert dialog.stack.currentIndex() == dialog.GAME
    dialog._next()
    assert dialog.stack.currentIndex() == dialog.CHOICES and not dialog._seed_checked
    dialog._next()
    assert dialog.stack.currentIndex() == dialog.ACTIVITIES and not dialog._seed_checked
    dialog._next()
    drain(scenario.app, dialog)
    assert dialog.stack.currentIndex() == dialog.SEED and dialog._seed_ready


def test_real_selection_receives_candidate_facts_and_preserves_entry_and_data_owners(scenario, monkeypatch):
    dialog, entry = scenario.dialog, scenario.entry
    data, document, page = dialog.data_value, dialog.data_value.document(), dialog.seed_page
    initial_facts, initial_baseline = dialog.facts, dialog._baseline
    selected_bytes = next(scenario.folder_b.glob("Journal.*.log")).read_bytes()
    seen, actual = [], first_launch.read_selected_journal_facts
    ui_thread = threading.get_ident()

    def observed(cfg, context, **kwargs):
        seen.append((cfg, context, threading.get_ident()))
        return actual(cfg, context, **kwargs)

    monkeypatch.setattr(first_launch, "read_selected_journal_facts", observed)
    dialog.faction_edit.setText("SYNTHETIC faction é Ω")
    choose(scenario, monkeypatch)
    assert len(seen) == 1 and seen[0][2] != ui_thread
    assert seen[0][0] is dialog._journal_settings and seen[0][0] is not entry
    assert seen[0][1].settings_identity == id(dialog._journal_settings)
    assert seen[0][1].owner == id(scenario.session)
    assert dialog._journal_choice == str(scenario.folder_b) and dialog._journal_refusal == ""
    assert dialog.journal_value.toPlainText() == str(scenario.folder_b)
    assert dialog.facts is not initial_facts and dialog.facts.game == first_launch.StartupGameFacts("accepted", NAME_B)
    assert NAME_B in dialog.commander_observation.text() and dialog.power_box.currentData() == POWER_B
    assert dialog._baseline is initial_baseline and dialog.settings is entry and scenario.session.settings is entry
    assert dialog.data_value is data and data.document() is document and dialog.seed_page is page
    assert data.toPlainText() == str(entry.data_dir) and dialog.faction_edit.text() == "SYNTHETIC faction é Ω"
    assert not entry.db_path.exists() and next(scenario.folder_b.glob("Journal.*.log")).read_bytes() == selected_bytes


@pytest.mark.parametrize("kind", ["missing", "data", "unknown", "cancel"])
def test_refused_or_cancelled_proposal_retains_last_folder_name_and_intention(scenario, monkeypatch, kind):
    choose(scenario, monkeypatch)
    dialog = scenario.dialog
    retained = dialog._journal_settings, dialog.facts, dialog._journal_choice, dialog._journal_generation
    if kind == "missing":
        proposed = scenario.folder_b.with_name("synthetic missing journals")
    elif kind == "data":
        scenario.entry.data_dir.mkdir()
        proposed = scenario.entry.data_dir.parent
    else:
        proposed = scenario.folder_b.with_name("synthetic unchecked journals")
    if kind == "unknown":
        monkeypatch.setattr(profile, "journal_dir_refusal", lambda *_: (_ for _ in ()).throw(RuntimeError("PRIVATE")))
    if kind == "cancel":
        dialog._journal_refusal = "missing"
        monkeypatch.setattr(dialog, "_pick_directory", lambda _start: "")
        monkeypatch.setattr(first_launch, "read_selected_journal_facts", lambda *_a, **_kw: pytest.fail("Cancel read"))
        dialog._choose_journal_dir()
    else:
        choose(scenario, monkeypatch, proposed)
    assert dialog._journal_settings is retained[0] and dialog.facts is retained[1]
    assert dialog._journal_choice == retained[2] and dialog.journal_value.toPlainText() == str(scenario.folder_b)
    assert NAME_B in dialog.commander_observation.text() and dialog.power_box.currentData() == POWER_B
    assert dialog._journal_refusal == ("missing" if kind == "cancel" else kind)
    assert dialog._journal_generation == retained[3] + (kind != "cancel")
    assert "PRIVATE" not in dialog.journal_note.text()


def test_returns_and_language_preview_perform_no_new_business_read_and_keep_both_documents(scenario, monkeypatch):
    choose(scenario, monkeypatch)
    dialog = scenario.dialog
    seed_step(scenario)
    retained = dialog.facts, dialog._journal_settings, dialog._baseline, dialog.seed_page
    documents = dialog.journal_value.document(), dialog.data_value.document()
    with monkeypatch.context() as guard:
        for module, name in (
            (first_launch, "capture_context"),
            (first_launch, "read_choice_snapshot"),
            (first_launch, "read_startup_facts"),
            (first_launch, "read_selected_journal_facts"),
            (profile, "journal_dir_refusal"),
            (identity, "pledged_power"),
            (identity, "commander_name"),
            (db, "connect"),
            (db, "connect_readonly"),
            (seed, "offer_wanted"),
            (seed, "automatic_offer_status"),
        ):
            guard.setattr(module, name, lambda *_a, **_kw: pytest.fail("Compatible navigation read business data"))
        for expected in (dialog.ACTIVITIES, dialog.CHOICES, dialog.GAME, dialog.WELCOME):
            dialog._back()
            assert dialog.stack.currentIndex() == expected
        for code in ("en", "fr"):
            dialog._choose_language(dialog.language_box.findData(code))
            assert i18n.current() == code
        for expected in (dialog.GAME, dialog.CHOICES, dialog.ACTIVITIES, dialog.SEED):
            dialog._next()
            assert dialog.stack.currentIndex() == expected
        dialog.resize(944, 640)
        scenario.app.processEvents()
    assert (dialog.facts, dialog._journal_settings, dialog._baseline, dialog.seed_page) == retained
    assert dialog.journal_value.document() is documents[0] and dialog.data_value.document() is documents[1]
    assert dialog._journal_choice == str(scenario.folder_b) and dialog._language_choice == "fr"


@pytest.mark.parametrize("mode", ["automatic", "manual_same_value", "baseline_changed"])
def test_candidate_presets_power_only_without_a_manual_activation_and_with_the_same_baseline(
    scenario, monkeypatch, mode
):
    dialog = scenario.dialog
    baseline = dialog._baseline
    assert dialog.power_box.currentData() == POWER_A and not dialog._power_manual
    dialog.power_box.setCurrentIndex(dialog.power_box.findData(POWER_A))
    assert not dialog._power_manual
    if mode == "manual_same_value":
        dialog.power_box.activated.emit(dialog.power_box.currentIndex())
        assert dialog._power_manual
    elif mode == "baseline_changed":
        create(scenario.entry, [(profile.JOURNAL_DIR_META_KEY, "concurrent synthetic preference")])
    choose(scenario, monkeypatch)
    expected = POWER_B if mode == "automatic" else POWER_A
    assert dialog.power_box.currentData() == expected and dialog._preselected_power == expected
    assert dialog._baseline is baseline and dialog.facts.game.commander_name == NAME_B
    assert dialog._journal_choice == str(scenario.folder_b)


@pytest.mark.parametrize("scenario", [False], indirect=True)
def test_cli_policy_disables_the_picker_and_refuses_a_direct_invocation(scenario, monkeypatch):
    dialog = scenario.dialog
    assert not scenario.session.journal_choice_allowed and not dialog.journal_button.isEnabled()
    assert "ligne de commande" in dialog.journal_note.text()
    monkeypatch.setattr(dialog, "_pick_directory", lambda *_: pytest.fail("CLI opened a picker"))
    monkeypatch.setattr(
        first_launch, "read_selected_journal_facts", lambda *_a, **_kw: pytest.fail("CLI read a folder")
    )
    dialog.journal_button.click()
    dialog._choose_journal_dir()
    assert dialog._journal_choice is None and dialog._journal_settings is scenario.entry
    assert dialog._journal_generation == 0 and not dialog._has_work()


def test_modal_picker_blocks_other_actions_and_all_forward_defaults_until_it_returns(scenario, monkeypatch):
    dialog = scenario.dialog
    calls = []

    def picker(start):
        calls.append(start)
        assert start == str(scenario.entry.journal_dir) and dialog._picker_active and dialog._has_work()
        assert not any(button.isDefault() for button in (dialog.next_button, dialog.start_button, dialog.close_button))
        assert not dialog.journal_button.isEnabled() and not dialog.language_box.isEnabled()
        dialog._next()
        dialog._back()
        dialog._save()
        dialog.reject()
        dialog._choose_language(dialog.language_box.findData("en"))
        dialog._choose_journal_dir()
        assert dialog.stack.currentIndex() == dialog.GAME and scenario.session.outcome is None
        assert dialog._language_choice is None and i18n.current() == "fr"
        return ""

    monkeypatch.setattr(dialog, "_pick_directory", picker)
    dialog.show()
    dialog.activateWindow()
    dialog.journal_button.setFocus()
    scenario.app.processEvents()
    assert dialog.journal_button.hasFocus()
    QTest.keyClick(dialog.journal_button, Qt.Key.Key_Space)
    assert calls == [str(scenario.entry.journal_dir)]
    assert not dialog._picker_active and not dialog._has_work() and dialog.journal_button.isEnabled()
    assert dialog.next_button.isDefault() and dialog._journal_generation == 0


def test_abort_during_a_modal_picker_cannot_claim_quiescence_before_the_picker_returns(scenario, monkeypatch):
    dialog = scenario.dialog
    observations = []

    def picker(_start):
        observations.append(dialog._abort_before_engine())
        assert dialog._picker_active and dialog._has_work()
        assert scenario.session.outcome.kind == "close" and scenario.session.outcome.reason == "interrupted"
        return str(scenario.folder_b)

    monkeypatch.setattr(dialog, "_pick_directory", picker)
    monkeypatch.setattr(
        first_launch, "read_selected_journal_facts", lambda *_a, **_kw: pytest.fail("Aborted picker read")
    )
    dialog._choose_journal_dir()
    assert observations == [False] and not dialog._picker_active and not dialog._has_work()
    assert dialog._journal_choice is None and dialog._journal_settings is scenario.entry
    assert dialog._abort_before_engine() is True and scenario.session.outcome.kind == "close"


def test_pending_and_dead_unreceived_workers_block_selection_until_their_real_terminal(scenario, monkeypatch):
    dialog = scenario.dialog
    entered, release = threading.Event(), threading.Event()
    actual, picks = first_launch.read_selected_journal_facts, []

    def reader(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return actual(*args, **kwargs)

    monkeypatch.setattr(first_launch, "read_selected_journal_facts", reader)
    monkeypatch.setattr(dialog, "_pick_directory", lambda start: picks.append(start) or str(scenario.folder_b))
    dialog._choose_journal_dir()
    dialog.poll_timer.setInterval(10_000)
    assert entered.wait(3)
    worker = dialog._worker
    try:
        dialog._choose_journal_dir()
        dialog.reject()
        assert len(picks) == 1 and dialog._journal_choice is None and scenario.session.outcome is None
        assert not dialog.journal_button.isEnabled() and not dialog.next_button.isDefault()
        release.set()
        worker.join(3)
        assert not worker.is_alive() and dialog._work_done is not None
        dialog._refresh_actions()
        dialog._choose_journal_dir()
        assert len(picks) == 1 and dialog._journal_choice is None and not dialog.journal_button.isEnabled()
        dialog._poll_work()
        assert not dialog._has_work() and dialog._journal_choice == str(scenario.folder_b)
        assert dialog.journal_button.isEnabled()
    finally:
        release.set()
        worker.join(3)


@pytest.mark.parametrize("payload", ["foreign_game", "foreign_snapshot_state", "foreign_owner"])
def test_invalid_selection_payloads_never_replace_the_last_received_facts(scenario, monkeypatch, payload):
    dialog, actual = scenario.dialog, first_launch.read_selected_journal_facts
    previous = dialog.facts

    def reader(*args, **kwargs):
        result = actual(*args, **kwargs)
        if payload == "foreign_game":
            return replace(result, game=SimpleNamespace(directory_state="accepted", commander_name="PRIVATE"))
        if payload == "foreign_snapshot_state":
            return replace(result, snapshot=replace(result.snapshot, state="foreign"))
        foreign = replace(result.context, owner=result.context.owner + 1)
        return replace(result, context=foreign, snapshot=replace(result.snapshot, context=foreign))

    monkeypatch.setattr(first_launch, "read_selected_journal_facts", reader)
    choose(scenario, monkeypatch)
    assert dialog.facts is previous and dialog._journal_settings is scenario.entry and dialog._journal_choice is None
    assert dialog._journal_refusal == "unknown" and NAME_A in dialog.commander_observation.text()
    assert "PRIVATE" not in dialog.commander_observation.text() and dialog._baseline == previous.snapshot.fields


def test_a_result_returned_after_the_session_stops_is_not_admitted(scenario, monkeypatch):
    dialog = scenario.dialog
    entered, release = threading.Event(), threading.Event()
    actual, previous = first_launch.read_selected_journal_facts, dialog.facts

    def reader(*args, **kwargs):
        result = actual(*args, **kwargs)
        entered.set()
        assert release.wait(3)
        return result

    monkeypatch.setattr(first_launch, "read_selected_journal_facts", reader)
    monkeypatch.setattr(dialog, "_pick_directory", lambda _start: str(scenario.folder_b))
    dialog._choose_journal_dir()
    assert entered.wait(3)
    worker = dialog._worker
    try:
        scenario.session.stopped.set()
        release.set()
        worker.join(3)
        drain(scenario.app, dialog)
        assert dialog.facts is previous and dialog._journal_choice is None
        assert dialog._journal_settings is scenario.entry and not dialog._journal_checking
        assert not dialog.journal_button.isEnabled()
    finally:
        release.set()
        worker.join(3)


def test_pre_save_folder_failure_preserves_the_explicit_draft_and_allows_one_real_retry(scenario, monkeypatch):
    choose(scenario, monkeypatch)
    dialog = scenario.dialog
    seed_step(scenario)
    actual, calls = first_launch.save_initial_choices, []

    def saving(cfg, choices, **kwargs):
        calls.append((cfg, choices, kwargs))
        if len(calls) == 1:
            return first_launch.InitialSaveResult(
                "safe_failure", "not_attempted", "not_needed", True, None, None, "journal_missing"
            )
        return actual(cfg, choices, **kwargs)

    monkeypatch.setattr(first_launch, "save_initial_choices", saving)
    dialog._save()
    drain(scenario.app, dialog)
    assert scenario.session.outcome is None and not dialog._fatal
    assert dialog._journal_choice == str(scenario.folder_b) and dialog.facts.game.commander_name == NAME_B
    assert "Le dossier choisi n'a pas pu être validé" in dialog.status.text()
    assert not scenario.entry.db_path.exists()
    dialog._save()
    drain(scenario.app, dialog)
    assert len(calls) == 2 and all(cfg is scenario.entry for cfg, _choices, _kwargs in calls)
    assert all(choices.journal_dir == str(scenario.folder_b) for _cfg, choices, _kwargs in calls)
    assert all(kwargs["journal_choice_allowed"] is True and kwargs["now"] == NOW for _cfg, _choices, kwargs in calls)
    finish_ready_here(dialog, scenario.session)
    assert scenario.session.outcome.kind == "saved"
    assert scenario.session.outcome.effective_settings.journal_dir == scenario.folder_b


@pytest.mark.parametrize("raw,explicit", [(None, False), ("", False), ("  C:\\synthetic & é Ω\\raw <path>  ", True)])
def test_reconfirmation_keeps_saved_raw_preference_separate_from_the_effective_folder(
    scenario, monkeypatch, raw, explicit
):
    dialog = scenario.dialog
    if explicit:
        choose(scenario, monkeypatch)
    values = [("ui:language", "en")]
    if raw is not None:
        values.append((profile.JOURNAL_DIR_META_KEY, raw))
    create(scenario.entry, values)
    seed_step(scenario)
    dialog._save()
    drain(scenario.app, dialog)
    assert dialog._changed_visible and not dialog.changed_scroll.isHidden() and scenario.session.outcome is None
    assert dialog._journal_choice == (str(scenario.folder_b) if explicit else None)
    assert dialog.journal_value.toPlainText() == str(scenario.folder_b if explicit else scenario.entry.journal_dir)
    if raw:
        assert dialog.journal_preference_value.toPlainText() == raw
        assert not dialog.journal_preference_value.isHidden()
        assert dialog.journal_preference_label.text() == "Préférence de dossier de journaux actuellement enregistrée"
    else:
        assert dialog.journal_preference_value.isHidden()
        expected = "aucune" if raw is None else "vide"
        assert dialog.journal_preference_label.text() == (
            f"Préférence de dossier de journaux actuellement enregistrée : {expected}."
        )
    assert dialog.journal_preference_note.isHidden() is explicit
    assert dialog.settings is scenario.entry and scenario.session.settings is scenario.entry


def test_saved_warning_retains_the_actual_effective_object_without_a_second_write(scenario, monkeypatch):
    choose(scenario, monkeypatch)
    dialog = scenario.dialog
    seed_step(scenario)
    actual, calls = first_launch.save_initial_choices, []

    def saving(*args, **kwargs):
        calls.append(args[1])
        result = actual(*args, **kwargs)
        assert result.state == "saved"
        return replace(result, warning_facts=("2026-10-20T10:00:00Z", "SYNTHETIC station <&>"))

    monkeypatch.setattr(first_launch, "save_initial_choices", saving)
    dialog._save()
    drain(scenario.app, dialog)
    effective = dialog._saved_effective_settings
    assert dialog._saved_pending and not dialog._fatal and scenario.session.outcome is None
    assert effective is not scenario.entry and effective.journal_dir == scenario.folder_b
    assert not dialog.journal_button.isEnabled() and not dialog.language_box.isEnabled()
    monkeypatch.setattr(dialog, "_pick_directory", lambda *_: pytest.fail("Saved warning opened picker"))
    dialog._choose_journal_dir()
    dialog.power_box.setCurrentIndex(dialog.power_box.findData(POWER_A))
    dialog.faction_edit.setText("PROGRAMMATIC change after saved result")
    dialog._save()
    finish_ready_here(dialog, scenario.session)
    assert len(calls) == 1 and scenario.session.outcome.kind == "saved"
    assert scenario.session.outcome.effective_settings is effective
    assert effective == replace(scenario.entry, journal_dir=scenario.folder_b)


@pytest.mark.parametrize("explicit", [False, True])
def test_saved_doubles_without_effective_settings_are_compatible_only_without_a_folder_intent(
    scenario, monkeypatch, explicit
):
    dialog = scenario.dialog
    if explicit:
        choose(scenario, monkeypatch)
    seed_step(scenario)
    calls = []

    def saved(*_args, **_kwargs):
        calls.append("saved")
        return first_launch.InitialSaveResult("saved", "confirmed", "not_needed", True, None, None)

    monkeypatch.setattr(first_launch, "save_initial_choices", saved)
    dialog._save()
    drain(scenario.app, dialog)
    assert calls == ["saved"]
    if explicit:
        assert dialog._fatal and dialog._saved_effective_settings is None and scenario.session.outcome is None
        dialog._close_fatal()
        assert scenario.session.outcome.kind == "close" and scenario.session.outcome.effective_settings is None
    else:
        finish_ready_here(dialog, scenario.session)
        assert not dialog._fatal and scenario.session.outcome.kind == "saved"
        assert scenario.session.outcome.effective_settings is scenario.entry
