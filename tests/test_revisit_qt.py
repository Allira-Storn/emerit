# SPDX-License-Identifier: GPL-3.0-or-later
"""Post-engine choice gestures retain their draft and await real owned terminals."""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import i18n
from emerit.app import first_launch, qt, revisit_choices, revisit_qt, welcome_qt
from emerit.app.engine import _WriteHandle
from emerit.rules import load_rules
from emerit.storage import db, repo
from tests.test_revisit_choices_engine import engine as engine
from tests.test_revisit_choices_engine import metadata

NOW = datetime(2026, 10, 25, 12, tzinfo=UTC)
POWER = "Aisling Duval"


@pytest.fixture
def real_engine(engine):
    return engine


def fields(faction="SYNTHETIC old faction"):
    values = {
        "ui:welcomed": "SYNTHETIC retained",
        "ui:power": POWER,
        "squadron:faction": faction,
        "ui:activities": "bounty_hunting,sell_mined_resources",
        "ui:mining_methods": "laser,planetary",
    }
    return tuple(
        first_launch.MetaField(key, key in values, "text" if key in values else None, values.get(key))
        for key in first_launch.CHOICE_KEYS
    )


class Engine:
    def __init__(self, settings):
        self.settings = settings
        self.rules = load_rules()
        self.now = NOW
        self.reads = []
        self.saves = []
        self.results = {}
        self.unknown = False
        self.read_hold = None
        self.read_entered = threading.Event()
        self.folder_state = "accepted"
        self.current_fields = fields()
        self.stop_event = threading.Event()
        self._context = None

    def clock(self):
        return self.now

    def observed(self, owner, request, policy, *, folder=None):
        startup = first_launch.StartupContext(
            owner, request, id(self.settings), str(self.settings.db_path), str(self.settings.journal_dir), (7, 19)
        )
        context = revisit_choices.RevisitContext(id(self), owner, request, startup, policy)
        self._context = context
        snapshot = first_launch.StartupSnapshot("unknown" if self.unknown else "received", startup, self.current_fields)
        facts = first_launch.StartupFacts(
            snapshot,
            POWER,
            startup,
            first_launch.StartupGameFacts(self.folder_state, "SYNTHETIC Commander <b>opaque</b>"),
            activity_choices=first_launch.StartupActivityFacts(
                frozenset({"bounty_hunting", "sell_mined_resources"}), frozenset({"laser", "planetary"})
            ),
        )
        return revisit_choices.RevisitFacts(context, facts, folder if self.folder_state == "accepted" else None)

    def admit_revisit_read(self, value):
        return (
            value.context is self._context
            and value.context.startup.settings_identity == id(self.settings)
            and not self.stop_event.is_set()
        )

    def read_revisit_choices(self, *, owner, request, journal_choice_allowed, stopped):
        self.reads.append(("initial", owner, request, journal_choice_allowed, threading.get_ident()))
        self.read_entered.set()
        if self.read_hold is not None:
            self.read_hold.wait(5)
        return self.observed(owner, request, journal_choice_allowed)

    def read_revisit_journal_choice(self, current, folder, *, request, stopped):
        self.reads.append(("folder", current.context.owner, request, folder, threading.get_ident()))
        return self.observed(current.context.owner, request, current.context.journal_choice_allowed, folder=folder)

    def save_revisited_choices(self, attempt, *, stopped):
        handle = _WriteHandle()
        self.saves.append((handle, attempt))
        return handle

    def revisit_result(self, handle, attempt):
        assert any(handle is owned and attempt is submitted for owned, submitted in self.saves)
        return self.results[handle]

    def finish(self, state, *, reason="", current=None):
        handle, attempt = self.saves[-1]
        receipt = revisit_choices.RevisitReceipt(
            "admission_refused" if state == "admission_refused" else "applied",
            attempt,
            current or self.current_fields,
            reason=reason,
        )
        self.results[handle] = revisit_choices.RevisitResult(state, receipt)
        handle.done.set()


def drain(app, dialog):
    deadline = time.monotonic() + 6
    while dialog._busy() and time.monotonic() < deadline:
        app.processEvents()
        dialog._poll()
        time.sleep(0.002)
    app.processEvents()
    assert not dialog._busy()


@pytest.fixture
def app():
    application = QApplication.instance() or QApplication([])
    yield application
    application.processEvents()


@pytest.fixture(autouse=True)
def language():
    before = i18n.capture_interface()
    i18n.install("fr")
    yield
    i18n.restore_interface(before)


@pytest.fixture
def make_dialog(settings, app):
    owned = []

    def make(policy=True, *, unknown=False, hold=None, wait=True):
        engine = Engine(replace(settings, offline_mode=True, jobs_enabled=False, update_check=False))
        engine.unknown, engine.read_hold = unknown, hold
        dialog = revisit_qt.RevisitDialog(engine, journal_choice_allowed=policy)
        owned.append((engine, dialog))
        dialog.show()
        app.processEvents()
        if wait:
            drain(app, dialog)
        return engine, dialog

    yield make
    for owned_engine, dialog in reversed(owned):
        if owned_engine.read_hold is not None:
            owned_engine.read_hold.set()
        if dialog._handle is not None and not dialog._terminal:
            owned_engine.finish("unknown_non_retryable")
        drain(app, dialog)
        dialog.reject()
        dialog.deleteLater()
    app.processEvents()


def move_to_save(dialog):
    dialog._next()
    dialog._next()
    assert dialog.stack.currentIndex() == dialog.ACTIVITIES and dialog.save_button.isEnabled()


@pytest.mark.parametrize("policy", [True, False, None])
def test_three_shared_pages_do_not_construct_or_run_startup(make_dialog, monkeypatch, policy):
    invoked = []
    for name in ("FirstLaunchSession", "FirstLaunchDialog", "_SeedPage", "offer_seed"):
        monkeypatch.setattr(welcome_qt, name, lambda *_a, **_kw: invoked.append("startup"))
    engine, dialog = make_dialog(policy)
    assert not invoked and dialog.stack.count() == 3
    assert not hasattr(dialog, "seed_page") and not hasattr(dialog, "language_box")
    assert not engine.saves and len(engine.reads) == 1
    assert engine.reads[0][3] is policy and engine.reads[0][4] != threading.get_ident()
    assert dialog.journal_button.isEnabled() is (policy is True)
    assert dialog.commander_observation.text().endswith("<b>opaque</b>")
    assert dialog.commander_observation.textFormat() == Qt.TextFormat.PlainText


def test_navigation_preserves_the_draft_without_any_new_reader_or_write(make_dialog, monkeypatch):
    engine, dialog = make_dialog()
    with monkeypatch.context() as patch:

        def forbidden(*_args, **_kwargs):
            raise RuntimeError("A compatible gesture acquired data")

        patch.setattr(db, "connect", forbidden)
        patch.setattr(db, "connect_readonly", forbidden)
        patch.setattr(engine, "read_revisit_choices", forbidden)
        dialog.faction_edit.setText("SYNTHETIC entered faction")
        dialog.power_box.setCurrentIndex(dialog.power_box.findData("Zemina Torval"))
        for _ in range(3):
            dialog._next()
            dialog._next()
            dialog._back()
            dialog._back()
        assert dialog.faction_edit.text() == "SYNTHETIC entered faction"
        assert dialog.power_box.currentData() == "Zemina Torval"
        assert dialog.activity_choices.values()["methods"] == frozenset({"laser", "planetary"})
        assert len(engine.reads) == 1 and not engine.saves


def test_submitted_save_blocks_all_abandonment_and_second_submission_until_terminal(make_dialog, app):
    engine, dialog = make_dialog()
    move_to_save(dialog)
    dialog.faction_edit.setText("SYNTHETIC submitted")
    QTest.mouseClick(dialog.save_button, Qt.MouseButton.LeftButton)
    assert len(engine.saves) == 1 and dialog._busy()
    original_page = dialog.stack.currentIndex()
    dialog._save()
    dialog.reject()
    dialog._back()
    dialog.accept()
    dialog.close()
    app.processEvents()
    assert dialog.isVisible() and dialog.stack.currentIndex() == original_page
    assert len(engine.saves) == 1 and not dialog.cancel_button.isEnabled()
    engine.finish("saved")
    drain(app, dialog)
    assert dialog._terminal and not dialog._busy()
    dialog._save()
    dialog.read_button.click()
    assert len(engine.saves) == 1 and len(engine.reads) == 1
    dialog.reject()
    assert not dialog.isVisible()


@pytest.mark.parametrize("state", ["saved", "saved_projection_failed", "unknown_non_retryable"])
def test_terminal_results_never_offer_another_save_or_reread(make_dialog, app, state):
    engine, dialog = make_dialog()
    move_to_save(dialog)
    dialog._save()
    engine.finish(state)
    drain(app, dialog)
    assert dialog._terminal and dialog.cancel_button.isEnabled()
    assert dialog.save_button.isHidden() and dialog.read_button.isHidden()
    assert not dialog.power_box.isEnabled() and not dialog.faction_edit.isEnabled()
    assert not dialog.activity_choices.isEnabled()
    dialog._save()
    dialog._load()
    assert len(engine.saves) == 1 and len(engine.reads) == 1


def test_known_concurrency_preserves_draft_and_requires_another_explicit_confirmation(make_dialog, app):
    engine, dialog = make_dialog()
    dialog.faction_edit.setText("SYNTHETIC entered faction")
    move_to_save(dialog)
    dialog._save()
    first = engine.saves[-1][1]
    current = fields("SYNTHETIC current faction")
    engine.finish("admission_refused", reason="changed", current=current)
    drain(app, dialog)
    assert not dialog._terminal and dialog._baseline == current
    assert dialog.faction_edit.text() == "SYNTHETIC entered faction"
    assert "SYNTHETIC current faction" in dialog.current_values.toPlainText()
    assert "SYNTHETIC entered faction" not in dialog.current_values.toPlainText()
    assert len(engine.saves) == 1 and dialog.save_button.isEnabled()
    engine.now += timedelta(seconds=1)
    dialog._save()
    assert len(engine.saves) == 2
    second = engine.saves[-1][1]
    assert second is not first and second.now > first.now and second.baseline == current
    assert second.choices.faction == "SYNTHETIC entered faction"


def test_unknown_read_can_be_explicitly_read_again_without_writing(make_dialog, app):
    engine, dialog = make_dialog(unknown=True)
    assert not dialog._readable and not dialog._built and dialog.read_button.isVisible()
    engine.unknown = False
    dialog.read_button.click()
    drain(app, dialog)
    assert dialog._built and dialog._readable and not engine.saves
    assert len(engine.reads) == 2 and engine.reads[1][2] > engine.reads[0][2]


def test_reread_after_controlled_refusal_keeps_all_entered_choices(make_dialog, app):
    engine, dialog = make_dialog()
    move_to_save(dialog)
    dialog.faction_edit.setText("SYNTHETIC draft")
    dialog.activity_choices.method_boxes["planetary"].setChecked(False)
    dialog._save()
    engine.finish("admission_refused", reason="facts_unknown")
    drain(app, dialog)
    assert not dialog._readable and dialog.read_button.isVisible()
    engine.current_fields = fields("SYNTHETIC current")
    dialog.read_button.click()
    drain(app, dialog)
    assert dialog.faction_edit.text() == "SYNTHETIC draft"
    assert dialog.activity_choices.values()["methods"] == frozenset({"laser"})
    assert dialog._baseline == engine.current_fields and dialog._readable
    assert len(engine.saves) == 1 and "SYNTHETIC current" in dialog.current_values.toPlainText()


@pytest.mark.parametrize("state", ["accepted", "missing", "data", "unknown"])
def test_folder_proposal_retains_active_folder_and_receives_the_new_ticket(make_dialog, app, monkeypatch, state):
    engine, dialog = make_dialog()
    old_context, old_baseline = dialog._current.context, dialog._baseline
    active = engine.settings.journal_dir
    folder = str(active.parent / "SYNTHETIC proposed journals")
    engine.folder_state = state
    dialog.faction_edit.setText("SYNTHETIC retained draft")
    monkeypatch.setattr(dialog, "_pick_directory", lambda _start: folder)
    dialog.journal_button.click()
    drain(app, dialog)
    assert dialog._current.context is not old_context
    assert dialog._current.context.request > old_context.request
    assert dialog._baseline == old_baseline and engine.settings.journal_dir == active
    assert dialog.faction_edit.text() == "SYNTHETIC retained draft" and not engine.saves
    assert dialog._journal_choice == (folder if state == "accepted" else None)
    assert len(engine.reads) == 2 and engine.reads[-1][4] != threading.get_ident()


def test_cancel_during_observation_waits_for_the_actual_thread_terminal(make_dialog, app):
    hold = threading.Event()
    engine, dialog = make_dialog(hold=hold, wait=False)
    assert engine.read_entered.wait(1)
    dialog.reject()
    assert dialog._closing and dialog._stopped.is_set() and dialog.isVisible()
    app.processEvents()
    assert dialog.isVisible()
    hold.set()
    drain(app, dialog)
    assert not dialog.isVisible() and not dialog._built and not engine.saves


@pytest.mark.parametrize("policy", [False, None])
def test_direct_folder_action_cannot_bypass_the_received_policy(make_dialog, monkeypatch, policy):
    engine, dialog = make_dialog(policy)
    picked = []
    monkeypatch.setattr(dialog, "_pick_directory", lambda *_: picked.append(True) or "SYNTHETIC folder")
    dialog._choose_journal_dir()
    assert not picked and len(engine.reads) == 1 and dialog._journal_choice is None


@pytest.mark.parametrize("changed", ["settings", "stop", "ticket"])
def test_receipt_rechecks_ram_after_the_reader_has_returned(make_dialog, app, monkeypatch, changed):
    engine, dialog = make_dialog()
    dialog.faction_edit.setText("SYNTHETIC retained draft")
    dialog._load()
    assert dialog._read_done.wait(1)
    dialog._worker.join(1)
    assert not dialog._worker.is_alive()
    if changed == "settings":
        engine.settings = replace(engine.settings, power="Zemina Torval")
    elif changed == "stop":
        engine.stop_event.set()
    else:
        engine.observed(id(dialog) + 1, dialog._request + 1, True)
    with monkeypatch.context() as patch:

        def forbidden(*_args, **_kwargs):
            raise RuntimeError("Receiving a result must not read the database")

        patch.setattr(db, "connect", forbidden)
        patch.setattr(db, "connect_readonly", forbidden)
        dialog._poll()
    assert not dialog._readable and dialog.read_button.isVisible()
    assert not dialog.save_button.isEnabled()
    assert dialog.faction_edit.text() == "SYNTHETIC retained draft" and not engine.saves


def test_reopen_preserves_the_absence_date_until_an_explicit_correction(real_engine, app):
    def opened():
        value = revisit_qt.RevisitDialog(real_engine, journal_choice_allowed=True)
        value.show()
        app.processEvents()
        drain(app, value)
        value._next()
        assert value.stack.currentIndex() == value.CHOICES
        return value

    def save(dialog):
        dialog._next()
        dialog._save()
        drain(app, dialog)
        assert dialog._terminal and dialog._handle.committed

    dialog = opened()
    try:
        assert not dialog.no_squadron.isChecked() and dialog.no_squadron.intent is None
        dialog.no_squadron.click()
        save(dialog)
    finally:
        dialog.close()
    declared = metadata(real_engine)[repo.SQUADRON_ABSENT_META_KEY]
    history = real_engine.squadron()["history"]
    real_engine.clock = lambda: NOW + timedelta(days=1)
    for action in ("preserve", "cancel", "correct"):
        dialog = opened()
        try:
            assert dialog.no_squadron.isChecked() and dialog.no_squadron.intent is None
            assert not dialog.faction_edit.isEnabled() and "25/10" in dialog.no_squadron_help.text()
            if action != "preserve":
                dialog.no_squadron.click()
                assert dialog.faction_edit.isEnabled() and not dialog.faction_edit.text()
            if action == "cancel":
                dialog.reject()
            else:
                save(dialog)
            state = real_engine.squadron()
            assert state.get("declared_absent_at") == (None if action == "correct" else declared)
            assert not state["name"] and not state["joined_at"] and state["history"] == history
        finally:
            dialog.close()


def test_membership_restored_while_the_form_is_open_survives_reconfirmation(real_engine, app):
    conn = db.connect(real_engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.declare_no_squadron(conn, NOW - timedelta(days=1))
        conn.execute("COMMIT")
        dialog = revisit_qt.RevisitDialog(real_engine, journal_choice_allowed=True)
        try:
            dialog.show()
            app.processEvents()
            drain(app, dialog)
            assert dialog.no_squadron.isChecked() and not dialog.faction_edit.text()
            move_to_save(dialog)
            conn.execute("BEGIN IMMEDIATE")
            repo.observe_squadron_membership(conn, "joined", NOW, "Synthetic retained squadron", "")
            conn.execute("COMMIT")
            dialog._save()
            drain(app, dialog)
            assert not dialog._terminal and not dialog.no_squadron.isChecked()
            assert dialog.faction_edit.text() == "Synthetic old faction" and dialog.no_squadron.intent is None
            dialog._save()
            drain(app, dialog)
            assert dialog._terminal and real_engine.squadron()["faction"] == "Synthetic old faction"
        finally:
            dialog.close()
    finally:
        conn.close()


def test_real_writer_receives_the_three_page_draft_without_restarting_the_engine(real_engine, app, monkeypatch):
    before = metadata(real_engine)
    original_settings, original_writes = real_engine.settings, real_engine._writes
    with monkeypatch.context() as patch:

        def forbidden(*_args, **_kwargs):
            raise RuntimeError("Revisit must not run the startup flow")

        patch.setattr(first_launch, "prepare_database", forbidden)
        patch.setattr(first_launch, "save_initial_choices", forbidden)
        patch.setattr(first_launch, "load_rules", forbidden)
        patch.setattr(welcome_qt, "FirstLaunchSession", forbidden)
        patch.setattr(welcome_qt, "_SeedPage", forbidden)
        dialog = revisit_qt.RevisitDialog(real_engine, journal_choice_allowed=True)
        try:
            dialog.show()
            app.processEvents()
            drain(app, dialog)
            assert dialog._readable and dialog.stack.count() == 3
            dialog.faction_edit.setText("Synthetic UI faction")
            dialog.activity_choices.load({"bounty_hunting"}, {"laser"})
            move_to_save(dialog)
            dialog._save()
            drain(app, dialog)
            assert dialog._terminal and dialog._handle.committed is True
            assert real_engine.revisit_result(dialog._handle, dialog._attempt).state == "saved"
            after = metadata(real_engine)
            assert after["squadron:faction"] == "Synthetic UI faction"
            assert after["ui:activities"] == "bounty_hunting"
            assert after["ui:language"] == before["ui:language"]
            assert after["ui:welcomed"] == before["ui:welcomed"]
            assert after["squadron:name"] == before["squadron:name"]
            assert real_engine._writes is original_writes
            assert real_engine.settings.journal_dir == original_settings.journal_dir
            dialog._save()
            assert metadata(real_engine) == after
        finally:
            dialog.reject()
            dialog.deleteLater()
            app.processEvents()


def test_real_post_commit_failure_keeps_saved_choices_and_prohibits_a_second_save(real_engine, app, monkeypatch):
    dialog = revisit_qt.RevisitDialog(real_engine, journal_choice_allowed=False)
    try:
        dialog.show()
        app.processEvents()
        drain(app, dialog)
        dialog.power_box.setCurrentIndex(dialog.power_box.findData("Zemina Torval"))
        dialog.activity_choices.load({"bounty_hunting"}, {"laser"})
        move_to_save(dialog)
        with monkeypatch.context() as patch:

            def failed_projection(_power):
                raise RuntimeError("Synthetic application failure after commit")

            patch.setattr(real_engine, "_apply_power", failed_projection)
            dialog._save()
            drain(app, dialog)
        assert dialog._handle.done.is_set() and dialog._handle.committed is True
        assert dialog._handle.callback_error is not None
        assert real_engine.revisit_result(dialog._handle, dialog._attempt).state == "saved_projection_failed"
        assert metadata(real_engine)["ui:power"] == "Zemina Torval"
        assert dialog._terminal and dialog.save_button.isHidden() and dialog.read_button.isHidden()
        original_handle = dialog._handle
        dialog._save()
        dialog._load()
        assert dialog._handle is original_handle
    finally:
        dialog.reject()
        dialog.deleteLater()
        app.processEvents()


def test_reject_before_initial_timer_does_not_start_an_observation(settings, app):
    owner = Engine(settings)
    dialog = revisit_qt.RevisitDialog(owner, journal_choice_allowed=True)
    dialog.reject()
    app.processEvents()
    try:
        assert dialog._closing and dialog._stopped.is_set()
        assert not owner.reads and dialog._worker is None and dialog._read_done is None
    finally:
        dialog.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("work", ["read", "save"])
@pytest.mark.parametrize("gesture", ["quit", "close"])
def test_main_quit_waits_for_the_owned_terminal_and_continues_only_once(make_dialog, app, work, gesture):
    hold = threading.Event() if work == "read" else None
    owner, dialog = make_dialog(hold=hold, wait=work != "read")
    if work == "read":
        assert owner.read_entered.wait(1)
    else:
        move_to_save(dialog)
        dialog._save()
    finalized = []
    host = SimpleNamespace(_revisit_dialog=dialog, _revisit_quit_waiting=False, quitting=False)
    host._quit_now = lambda: finalized.append((dialog._worker, dialog._busy()))
    host._quit_after_revisit = lambda: qt.MainWindow._quit_after_revisit(host)
    host.quit = lambda: qt.MainWindow.quit(host)
    for name in (
        "_sync_rules_interest",
        "_sync_faction_preview",
        "_sync_database_file_size_visibility",
        "_sync_journal_file_count_visibility",
        "_sync_recognised_commander_visibility",
        "_close_opening",
        "save_window_state",
    ):
        setattr(host, name, lambda **_kwargs: None)
    if gesture == "close":
        event = SimpleNamespace(ignore=lambda: finalized.append("ignored"))
        qt.MainWindow.closeEvent(host, event)
        assert finalized.pop() == "ignored"
    else:
        host.quit()
    qt.MainWindow.quit(host)
    assert host.quitting and not finalized and dialog.isVisible()
    assert dialog._stopped.is_set() is (work == "read")
    if hold is not None:
        hold.set()
    else:
        owner.finish("saved")
    drain(app, dialog)
    app.processEvents()
    assert finalized == [(None, False)] and host._revisit_dialog is None
    assert not dialog.isVisible() and not owner.stop_event.is_set()
    assert len(owner.saves) == (0 if work == "read" else 1)


@pytest.mark.parametrize("work", ["read", "save"])
def test_exit_fallback_does_not_call_a_timeout_a_received_terminal(make_dialog, app, work):
    hold = threading.Event() if work == "read" else None
    owner, dialog = make_dialog(hold=hold, wait=work != "read")
    if work == "read":
        assert owner.read_entered.wait(1)
    else:
        move_to_save(dialog)
        dialog._save()
    assert not dialog.finish_owned_work(0)
    assert dialog._busy()
    if hold is not None:
        hold.set()
    else:
        owner.finish("saved")
    assert dialog.finish_owned_work(2)
    assert not dialog._busy() and dialog._worker is None and not dialog.poll_timer.isActive()
    assert not owner.stop_event.is_set()


def test_application_quit_cancels_only_its_owned_picker(make_dialog, app, monkeypatch):
    owner, dialog = make_dialog()
    original_picker = revisit_qt.QFileDialog
    finalized, pickers = [], []

    class Picker(revisit_qt.QDialog):
        FileMode, Option = original_picker.FileMode, original_picker.Option

        def __init__(self, parent, _title, _start):
            super().__init__(parent)
            pickers.append(self)
            QTimer.singleShot(0, lambda: dialog.request_app_quit(lambda: finalized.append(True)))
            self.safety = QTimer(self)
            self.safety.setSingleShot(True)
            self.safety.timeout.connect(self.reject)
            self.safety.start(1000)

        def setFileMode(self, _mode):
            pass

        def setOption(self, _option, _enabled):
            pass

    monkeypatch.setattr(revisit_qt, "QFileDialog", Picker)
    dialog._choose_journal_dir()
    app.processEvents()
    assert len(pickers) == 1 and finalized == [True]
    assert not dialog._picker_active and dialog._picker is None and not dialog.isVisible()
    assert len(owner.reads) == 1 and not owner.saves and not owner.stop_event.is_set()


@pytest.mark.parametrize("closing", ["reject", "close"])
def test_late_accept_or_save_after_cancel_cannot_submit_a_draft(make_dialog, app, closing):
    owner, dialog = make_dialog()
    move_to_save(dialog)
    dialog.faction_edit.setText("SYNTHETIC cancelled draft")
    getattr(dialog, closing)()
    app.processEvents()
    assert dialog._closing and not dialog.isVisible()
    dialog.accept()
    dialog._save()
    dialog._next()
    dialog._back()
    assert not owner.saves and len(owner.reads) == 1


@pytest.mark.parametrize("closing", ["reject", "close"])
def test_late_picker_gesture_after_cancel_cannot_acquire_another_folder(make_dialog, app, monkeypatch, closing):
    owner, dialog = make_dialog()
    picked = []
    monkeypatch.setattr(dialog, "_pick_directory", lambda *_: picked.append(True) or "SYNTHETIC proposed folder")
    getattr(dialog, closing)()
    app.processEvents()
    dialog._choose_journal_dir()
    assert not picked and len(owner.reads) == 1 and not owner.saves


@pytest.mark.parametrize("state", ["saved", "saved_projection_failed", "unknown_non_retryable"])
def test_terminal_results_do_not_present_pre_save_values_as_current(make_dialog, app, state):
    owner, dialog = make_dialog()
    move_to_save(dialog)
    dialog.faction_edit.setText("SYNTHETIC entered faction")
    dialog._save()
    owner.finish("admission_refused", reason="changed", current=fields("SYNTHETIC previous values"))
    drain(app, dialog)
    assert dialog.current_box.isVisible()
    dialog._save()
    owner.finish(state)
    drain(app, dialog)
    assert dialog._terminal and dialog.current_box.isHidden()
    assert dialog.faction_edit.text() == "SYNTHETIC entered faction"
    assert not dialog.faction_edit.isEnabled() and dialog.cancel_button.isEnabled()


def test_unknown_reread_does_not_present_previous_values_as_current(make_dialog, app):
    owner, dialog = make_dialog()
    move_to_save(dialog)
    dialog.faction_edit.setText("SYNTHETIC preserved draft")
    dialog._save()
    owner.finish("admission_refused", reason="changed", current=fields("SYNTHETIC previous values"))
    drain(app, dialog)
    assert dialog.current_box.isVisible()
    owner.unknown = True
    dialog.read_button.click()
    assert dialog.current_box.isHidden()
    drain(app, dialog)
    assert not dialog._readable and dialog.current_box.isHidden()
    owner.unknown = False
    owner.current_fields = fields("SYNTHETIC latest received values")
    dialog.read_button.click()
    drain(app, dialog)
    assert dialog._readable and dialog.current_box.isVisible()
    assert "SYNTHETIC latest received values" in dialog.current_values.toPlainText()
    assert "SYNTHETIC previous values" not in dialog.current_values.toPlainText()
    assert dialog.faction_edit.text() == "SYNTHETIC preserved draft" and len(owner.saves) == 1
