# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""The post-commit choice cannot repeat a save or bypass the startup handover."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QTabWidget, QWidget  # noqa: E402

from emerit import i18n  # noqa: E402
from emerit.app import first_launch, qt  # noqa: E402
from tests.test_first_launch_flow_qt import dialog_for, drain  # noqa: E402
from tests.test_first_launch_journal_handoff_qt import launch  # noqa: E402


@pytest.fixture
def application():
    app = QApplication.instance() or QApplication([])
    yield app
    app.processEvents()


@pytest.fixture
def saved_dialog(settings, monkeypatch, application):
    settings = replace(settings, seed_url="", offline_mode=True)
    writes = []

    def save(*args, **kwargs):
        writes.append(kwargs)
        return first_launch.InitialSaveResult("saved", "confirmed", "not_needed", True, None, None)

    monkeypatch.setattr(first_launch, "save_initial_choices", save)
    session, dialog = dialog_for(settings)
    try:
        dialog.resize(944, 640)
        dialog.show()
        dialog._next()
        dialog._next()
        drain(application, dialog)
        dialog._save()
        drain(application, dialog)
        assert len(writes) == 1 and dialog._ready and session.outcome is None
        yield session, dialog, writes
    finally:
        session.close()
        dialog.deleteLater()
        i18n.install("fr")


@pytest.mark.parametrize("action", ["here", "destinations", "discord"])
@pytest.mark.parametrize("gesture", ["mouse", "space", "enter"])
def test_each_ready_button_keeps_its_own_keyboard_and_mouse_destination(saved_dialog, application, action, gesture):
    session, dialog, writes = saved_dialog
    button = dialog.ready_buttons[action]
    button.setFocus(Qt.FocusReason.TabFocusReason)
    application.processEvents()
    assert button.hasFocus()
    if gesture == "mouse":
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    else:
        QTest.keyClick(button, Qt.Key.Key_Space if gesture == "space" else Qt.Key.Key_Return)
    application.processEvents()
    assert session.outcome.kind == "saved" and session.outcome.opening == action
    assert session.outcome.effective_settings is dialog._saved_effective_settings
    assert not dialog.isVisible() and len(writes) == 1


@pytest.mark.parametrize("gesture", ["escape", "close", "accept"])
def test_closing_the_ready_state_keeps_the_commit_and_opens_here(saved_dialog, application, gesture):
    session, dialog, writes = saved_dialog
    if gesture == "escape":
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
    elif gesture == "close":
        dialog.close()
    else:
        dialog.accept()
    application.processEvents()
    assert session.outcome.kind == "saved" and session.outcome.opening == "here"
    assert len(writes) == 1 and not dialog.isVisible()


def test_first_destination_uses_the_visible_recommendation_only_when_ready(monkeypatch):
    from types import SimpleNamespace

    row = {"system_address": 101, "system_name": "Synthetic port"}
    host = SimpleNamespace(
        engine=SimpleNamespace(power=""), _ranking_display_state="current", _table_error=None, visible_rows=[row]
    )
    monkeypatch.setattr(qt.present, "_ranked_activity", lambda candidate: candidate is row)
    assert qt.MainWindow._first_destination(host) == ("profile", None)
    host.engine.power = "Test"
    assert qt.MainWindow._first_destination(host) == ("open", row)
    host._ranking_display_state = "historical"
    assert qt.MainWindow._first_destination(host) == ("collection", None)
    host._ranking_display_state, host.visible_rows = "current", []
    assert qt.MainWindow._first_destination(host) == ("collection", None)
    host._empty_inputs = {"total": 3, "filtered": 0}
    host.clear_button = SimpleNamespace(isEnabled=lambda: True)
    assert qt.MainWindow._first_destination(host) == ("filters", None)


def test_ready_replaces_the_form_without_a_sixth_page_and_tabs_only_through_actions(saved_dialog, application):
    session, dialog, writes = saved_dialog
    assert dialog.stack.count() == 5 and dialog.stack.currentIndex() == dialog.SEED
    assert dialog.stack.isHidden() and dialog.ready_widget.isVisible()
    assert all(
        button.isHidden() and not button.isEnabled() and not button.isDefault()
        for button in (
            dialog.back_button,
            dialog.next_button,
            dialog.start_button,
            dialog.later_button,
            dialog.close_button,
        )
    )
    here, destinations, discord = dialog.ready_buttons.values()
    here.setFocus(Qt.FocusReason.TabFocusReason)
    application.processEvents()
    for expected in (destinations, discord, here):
        QTest.keyClick(application.focusWidget(), Qt.Key.Key_Tab)
        assert expected.hasFocus()
    QTest.keyClick(here, Qt.Key.Key_Backtab)
    assert discord.hasFocus()
    assert session.outcome is None and len(writes) == 1


def test_saved_state_rejects_every_old_edit_or_save_gesture_without_io(saved_dialog, monkeypatch):
    session, dialog, writes = saved_dialog
    before = (dialog._activity_intent, dialog._language_choice, dialog._journal_choice, i18n.current())

    def forbidden(*args, **kwargs):
        pytest.fail("A terminal welcome gesture tried to read or write")

    with monkeypatch.context() as guard:
        for name in ("save_initial_choices", "capture_context", "read_choice_snapshot"):
            guard.setattr(first_launch, name, forbidden)
        dialog._save()
        dialog._next()
        dialog._back()
        dialog._activity_changed()
        dialog._choose_language(dialog.language_box.findData("en"))
        dialog._choose_journal_dir()
        dialog._continue_without()
        dialog.seed_page.start()
        dialog.seed_page._seed_accept()
        dialog.seed_page._seed_reject(cancelled=True)
        dialog._run_work(forbidden, forbidden)
    assert (dialog._activity_intent, dialog._language_choice, dialog._journal_choice, i18n.current()) == before
    assert dialog._ready and session.outcome is None and len(writes) == 1 and not dialog._has_work()


@pytest.mark.parametrize("state", ["safe_failure", "fatal"])
def test_an_unconfirmed_or_failed_save_has_no_ready_actions(settings, monkeypatch, application, state):
    settings = replace(settings, seed_url="", offline_mode=True)
    result = first_launch.InitialSaveResult(
        state, "not_started" if state == "safe_failure" else "unknown", "not_needed", True, None, None
    )
    monkeypatch.setattr(first_launch, "save_initial_choices", lambda *args, **kwargs: result)
    session, dialog = dialog_for(settings)
    try:
        dialog.show()
        dialog._next()
        dialog._next()
        drain(application, dialog)
        dialog._save()
        drain(application, dialog)
        assert not dialog._ready and dialog.ready_widget.isHidden() and session.outcome is None
    finally:
        session.close()
        dialog.deleteLater()


@pytest.mark.parametrize("pending", ["busy", "terminal", "timer"])
def test_pending_work_cannot_present_a_received_commit_as_ready(settings, application, pending):
    session, dialog = dialog_for(replace(settings, seed_url=""))
    try:
        dialog._saved_effective_settings = dialog.settings
        if pending == "busy":
            dialog._busy = True
        elif pending == "terminal":
            dialog._work_done = lambda *_args: None
        else:
            dialog.poll_timer.start()
        dialog._show_ready()
        assert not dialog._ready and dialog.ready_widget.isHidden() and session.outcome is None
    finally:
        dialog._busy = False
        dialog._work_done = None
        dialog.poll_timer.stop()
        session.close()
        dialog.deleteLater()


@pytest.mark.parametrize("action", ["here", "destinations", "discord"])
def test_the_action_reaches_main_only_after_the_same_settings_handover(settings, monkeypatch, action):
    outcome = first_launch.FlowOutcome("saved", effective_settings=settings, opening=action)
    seen = launch(settings, monkeypatch, outcome)
    assert seen["exit_code"] == 0 and not seen["messages"]
    assert seen["engine_settings"] is seen["window_settings"] is settings
    assert seen["events"] == ["session", "engine", "start", "handoff", "window", "stop"]
    assert seen["opening"] is True and seen["opening_action"] == action


@pytest.mark.parametrize("kind", ["saved", "later", "not_presented", "close"])
@pytest.mark.parametrize("action", [True, "unknown", ["here"]])
def test_an_untrusted_opening_is_refused_before_any_engine_or_main(settings, monkeypatch, kind, action):
    outcome = SimpleNamespace(kind=kind, effective_settings=settings, opening=action)
    seen = launch(settings, monkeypatch, outcome)
    assert seen["exit_code"] == 1 and len(seen["messages"]) == 1
    assert seen["events"] == ["session", "handoff"] and "opening_action" not in seen


@pytest.mark.parametrize("kind", ["later", "not_presented", "close"])
def test_a_known_action_in_an_unsaved_double_is_also_refused(settings, monkeypatch, kind):
    seen = launch(settings, monkeypatch, SimpleNamespace(kind=kind, effective_settings=settings, opening="here"))
    assert seen["exit_code"] == 1 and len(seen["messages"]) == 1
    assert seen["events"] == ["session", "handoff"] and "window_settings" not in seen


def test_an_old_double_without_the_new_field_keeps_the_previous_opening(settings, monkeypatch):
    seen = launch(settings, monkeypatch, SimpleNamespace(kind="saved", effective_settings=settings))
    assert seen["exit_code"] == 0 and seen["opening"] is True and seen["opening_action"] is None


@pytest.mark.parametrize("failure", ["start", "handoff"])
def test_a_failed_handover_never_delivers_the_action_to_main(settings, monkeypatch, failure):
    outcome = first_launch.FlowOutcome("saved", effective_settings=settings, opening="destinations")
    seen = launch(settings, monkeypatch, outcome, failure=failure)
    assert seen["exit_code"] == 1 and len(seen["messages"]) == 1
    assert "window_settings" not in seen and "opening_action" not in seen


@pytest.mark.parametrize("action", ["here", "destinations", "discord"])
def test_the_real_opening_method_has_priority_and_disarms_automatic_rechecks(application, action):
    tabs = QTabWidget()
    guide, candidates, settings_page = QWidget(), QWidget(), QWidget()
    for page in (guide, candidates, settings_page):
        tabs.addTab(page, "synthetic")
    seen = []
    window = SimpleNamespace(
        tabs=tabs,
        guide_page=guide,
        candidates_page=candidates,
        _opening_open=True,
        _opening_at=None,
        _opening_deadline=qt.QTimer(),
        _opening_settle=qt.QTimer(),
        engine=SimpleNamespace(clock=lambda: pytest.fail("Explicit navigation read the game clock")),
    )

    # The genuine close owner also removes the actual event filter. A QWidget
    # receiver supplies QObject identity without constructing Engine or Main.
    class Host(QWidget):
        pass

    host = Host()
    for name, value in vars(window).items():
        setattr(host, name, value)
    host._close_opening = lambda: qt.MainWindow._close_opening(host)
    host.show_settings = lambda section: (seen.append(section), tabs.setCurrentWidget(settings_page))
    host._opening_deadline.start(10_000)
    host._opening_settle.start(10_000)
    try:
        qt.MainWindow.start_opening(host, first_launch=True, opening=action)
        assert tabs.currentWidget() is {"here": guide, "destinations": candidates, "discord": settings_page}[action]
        assert seen == (["discord"] if action == "discord" else [])
        assert not host._opening_open and not host._opening_deadline.isActive() and not host._opening_settle.isActive()
        qt.MainWindow._recheck_opening(host, final=True)
        assert tabs.currentWidget() is {"here": guide, "destinations": candidates, "discord": settings_page}[action]
    finally:
        host._opening_deadline.stop()
        host._opening_settle.stop()
        tabs.deleteLater()
        host.deleteLater()
