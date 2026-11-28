# SPDX-License-Identifier: GPL-3.0-or-later
"""Explicit language intent and RAM confirmation never imply a second write."""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from emerit.app.interface_language import Receipt, Refused


class Handle:
    def __init__(self):
        self.done = threading.Event()
        self.committed = False
        self.error = None
        self.callback_error = None
        self.receipt = None

    def result(self, *_args):
        pytest.fail("The UI must not wait for its writer")

    def complete(self, receipt=None, *, committed=True, error=None, callback_error=None):
        self.receipt, self.committed = receipt, committed
        self.error, self.callback_error = error, callback_error
        self.done.set()


@pytest.fixture
def ui(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtGui import QFont
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QComboBox, QMainWindow, QVBoxLayout, QWidget

    from emerit import i18n
    from emerit.app import interface_language_qt
    from emerit.app.interface_language_qt import InterfaceLanguageMixin

    app = QApplication.instance() or QApplication([])
    font = QFont(app.font())
    app.setFont(QFont("Segoe UI", 9))
    moments = [0.0]
    monkeypatch.setattr(interface_language_qt, "time", SimpleNamespace(monotonic=lambda: moments[0]))
    hosts = []

    class Engine:
        def __init__(self):
            self.settings = SimpleNamespace(db_path=Path("SYNTHETIC-NOT-OPENED.sqlite3"))
            self._writes = SimpleNamespace(db_path=self.settings.db_path)
            self.stop_event = threading.Event()
            self.requests = []
            self.failure = None

        def save_interface_language(self, code, *, expected_settings, token):
            assert expected_settings is self.settings
            handle = Handle()
            self.requests.append((code, token, handle))
            if self.failure is not None:
                raise self.failure
            return handle

        def ui_state(self, *_args):
            pytest.fail("Language confirmation must not read preferences")

    class Host(InterfaceLanguageMixin, QMainWindow):
        def __init__(self, *, startup_distinct=False):
            super().__init__()
            self.engine = Engine()
            self.settings = (
                SimpleNamespace(db_path=self.engine.settings.db_path) if startup_distinct else self.engine.settings
            )
            self.quitting = False
            box = QWidget()
            layout = QVBoxLayout(box)
            self.language_box = QComboBox()
            for code, name in i18n.LANGUAGES.items():
                self.language_box.addItem(name, code)
            self.language_box.setCurrentIndex(self.language_box.findData(i18n.current()))
            layout.addWidget(self.language_box)
            self.confirmation = self._build_language_confirmation()
            layout.addWidget(self.confirmation)
            self.language_box.activated.connect(self.on_language_changed)
            self.setCentralWidget(box)
            self.resize(760, 350)
            self.show()
            app.processEvents()

        def _persist(self, *_args):
            pytest.fail("Language must not use the optimistic preference cache")

    def make(*, startup_distinct=False):
        i18n.install("fr")
        host = Host(startup_distinct=startup_distinct)
        hosts.append(host)
        return host

    def activate(host, code):
        index = host.language_box.findData(code)
        host.language_box.setCurrentIndex(index)
        host.language_box.activated.emit(index)

    def commit(host, *, callback_error=None):
        code, token, handle = host.engine.requests[-1]
        handle.complete(Receipt(token, code), callback_error=callback_error)
        host._poll_language_confirmation()
        return handle

    yield SimpleNamespace(
        make=make,
        activate=activate,
        commit=commit,
        app=app,
        QTest=QTest,
        Qt=Qt,
        moments=moments,
        module=interface_language_qt,
        i18n=i18n,
    )
    for host in hosts:
        host._stop_language_confirmation()
        host.hide()
        host.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    app.setFont(font)
    i18n.install("fr")


def test_initial_active_only_and_programmatic_index_changes_never_submit(ui):
    host = ui.make()
    assert host._language_status == "initial" and host._language_pending is None
    assert "Français" in host.language_current_label.text()
    assert host.engine.requests == [] and not host._language_timer.isActive()
    host.language_box.setCurrentIndex(host.language_box.findData("en"))
    host._sync_language_confirmation()
    assert host.engine.requests == [] and host._language_status == "initial"
    assert ui.i18n.current() == "fr"


def test_explicit_same_code_activation_is_an_intent_and_commits_without_switching_catalogue(ui):
    host = ui.make()
    ui.activate(host, "fr")
    assert host._language_status == "saving" and not host.language_box.isEnabled()
    assert host._language_timer.isActive() and len(host.engine.requests) == 1
    ui.commit(host)
    assert host._language_status == "saved" and host.language_box.isEnabled()
    assert not host._language_timer.isActive() and ui.i18n.current() == "fr"


def test_native_keyboard_choice_waits_for_commit_then_return_to_active_is_a_new_commit(ui):
    host = ui.make()
    host.language_box.setFocus()
    ui.QTest.keyClick(host.language_box, ui.Qt.Key.Key_Down)
    assert host._language_requested == "en" and len(host.engine.requests) == 1
    assert host._language_status == "saving" and ui.i18n.current() == "fr"
    ui.commit(host, callback_error=RuntimeError("Synthetic callback error"))
    assert host._language_status == "saved" and "English" in host.language_confirmation_label.text()
    ui.activate(host, "fr")
    assert host._language_status == "saving" and len(host.engine.requests) == 2
    ui.commit(host)
    assert host._language_status == "saved" and host._language_requested == "fr"
    assert ui.i18n.current() == "fr"


def test_no_second_intent_is_queued_while_pending_or_ambiguous(ui):
    host = ui.make()
    ui.activate(host, "en")
    ui.activate(host, "fr")
    assert len(host.engine.requests) == 1 and host.language_box.currentData() == "en"
    code, token, handle = host.engine.requests[0]
    handle.complete(Receipt(token, code), committed=False, error=RuntimeError("Synthetic commit uncertainty"))
    host._poll_language_confirmation()
    assert host._language_status == "unconfirmed" and not host.language_box.isEnabled()
    assert not host._language_timer.isActive()
    ui.activate(host, "fr")
    assert len(host.engine.requests) == 1 and host.language_box.currentData() == "en"


def test_deadline_keeps_the_same_handle_for_a_late_terminal_without_a_retry(ui):
    host = ui.make()
    ui.activate(host, "en")
    handle = host._language_pending
    ui.moments[0] = ui.module.WINDOW_WRITE_TIMEOUT + 1
    host._poll_language_confirmation()
    assert host._language_status == "unconfirmed" and host._language_pending is handle
    assert host._language_timer.isActive() and len(host.engine.requests) == 1
    ui.commit(host)
    assert host._language_status == "saved" and host._language_pending is None
    assert host.language_box.isEnabled() and len(host.engine.requests) == 1


@pytest.mark.parametrize(
    "failure,status,enabled",
    [
        (Refused("Synthetic pre-submit refusal"), "refused", True),
        (RuntimeError("Synthetic ambiguous submit"), "unconfirmed", False),
    ],
)
def test_only_a_pre_submission_refusal_can_be_called_refused(ui, failure, status, enabled):
    host = ui.make()
    host.engine.failure = failure
    ui.activate(host, "en")
    assert host._language_status == status and host.language_box.isEnabled() is enabled
    assert host._language_pending is None and not host._language_timer.isActive()
    assert ui.i18n.current() == "fr" and len(host.engine.requests) == 1


@pytest.mark.parametrize(
    "receipt", [Receipt(999, "en"), Receipt(True, "en"), Receipt(1, "fr"), Receipt(1, "en", True), None]
)
def test_wrong_or_malformed_terminal_never_confirms_the_selected_language(ui, receipt):
    host = ui.make()
    ui.activate(host, "en")
    host._language_pending.complete(receipt)
    host._poll_language_confirmation()
    assert host._language_status == "unconfirmed" and not host.language_box.isEnabled()
    assert not host._language_timer.isActive() and len(host.engine.requests) == 1


@pytest.mark.parametrize("change", ["engine", "settings", "path", "writer", "stopped"])
def test_old_context_or_stopped_engine_cannot_receive_a_late_positive(ui, change):
    host = ui.make()
    ui.activate(host, "en")
    old_engine = host.engine
    code, token, handle = old_engine.requests[-1]
    if change == "engine":
        host.engine = type(old_engine)()
    elif change == "settings":
        host.settings = SimpleNamespace(db_path=host.settings.db_path)
        host.engine.settings = host.settings
    elif change == "path":
        host.settings.db_path = Path("SYNTHETIC-OTHER.sqlite3")
    elif change == "writer":
        host.engine._writes = SimpleNamespace(db_path=host.settings.db_path)
    else:
        host.engine.stop_event.set()
    handle.complete(Receipt(token, code))
    host._poll_language_confirmation()
    assert host._language_status == "unconfirmed" and host._language_pending is None
    assert not host._language_timer.isActive() and not host.language_box.isEnabled()
    assert len(old_engine.requests) == 1


def test_new_owner_rejects_the_old_timer_and_return_sync_does_not_read_or_write(ui):
    host = ui.make()
    ui.activate(host, "en")
    owner = host._language_owner
    code, token, old = host.engine.requests[-1]
    host._stop_language_confirmation()
    layout = host.centralWidget().layout()
    previous = host.confirmation
    layout.removeWidget(previous)
    previous.hide()
    previous.deleteLater()
    host.confirmation = host._build_language_confirmation()
    layout.addWidget(host.confirmation)
    ui.app.processEvents()
    old.complete(Receipt(token, code))
    host._poll_language_confirmation(owner=owner)
    assert host._language_status == "initial" and host._language_pending is None
    host._sync_language_confirmation()
    assert len(host.engine.requests) == 1 and not host._language_timer.isActive()


def test_distinct_startup_settings_use_the_current_engine_settings_from_initial_intent(ui):
    host = ui.make(startup_distinct=True)
    startup_settings, current_settings = host.settings, host.engine.settings
    assert startup_settings is not current_settings
    assert startup_settings.db_path == current_settings.db_path
    assert host._language_status == "initial" and host.language_box.isEnabled()
    assert host._language_settings is current_settings
    assert host.engine.requests == [] and not host._language_timer.isActive()
    ui.activate(host, "en")
    assert host._language_status == "saving" and len(host.engine.requests) == 1
    assert host._language_settings is current_settings and host.settings is startup_settings
    ui.commit(host)
    assert host._language_status == "saved" and host.language_box.isEnabled()
    assert host.settings is startup_settings and host.engine.settings is current_settings
    assert ui.i18n.current() == "fr"


def test_idle_settings_replacement_readmits_only_the_explicit_next_intent_without_promoting_a_receipt(ui):
    host = ui.make(startup_distinct=True)
    startup_settings = host.settings
    ui.activate(host, "en")
    ui.commit(host)
    assert host._language_status == "saved"
    current_settings = SimpleNamespace(db_path=host.engine.settings.db_path)
    host.engine.settings = current_settings
    host._sync_language_confirmation()
    assert host._language_settings is current_settings and host.settings is startup_settings
    assert host._language_status == "initial" and host.language_box.isEnabled()
    assert host._language_requested == "en" and host.language_box.currentData() == "en"
    assert host.language_confirmation_label.text() == ""
    assert len(host.engine.requests) == 1 and not host._language_timer.isActive()
    ui.activate(host, "en")
    assert host._language_status == "saving" and len(host.engine.requests) == 2
    assert host._language_settings is current_settings and host.settings is startup_settings
    ui.commit(host)
    assert host._language_status == "saved" and ui.i18n.current() == "fr"


def test_pending_engine_settings_replacement_rejects_the_old_positive_without_readmission(ui):
    host = ui.make(startup_distinct=True)
    startup_settings, admitted_settings = host.settings, host.engine.settings
    ui.activate(host, "en")
    code, token, handle = host.engine.requests[-1]
    host.engine.settings = SimpleNamespace(db_path=admitted_settings.db_path)
    handle.complete(Receipt(token, code))
    host._poll_language_confirmation()
    assert host._language_settings is admitted_settings and host.settings is startup_settings
    assert host._language_status == "unconfirmed" and host._language_pending is None
    assert not host.language_box.isEnabled() and not host._language_timer.isActive()
    host._sync_language_confirmation()
    ui.activate(host, "fr")
    assert host._language_status == "unconfirmed" and not host.language_box.isEnabled()
    assert host.language_box.currentData() == "en" and len(host.engine.requests) == 1


@pytest.mark.parametrize("origin", ["submit", "terminal"])
def test_ambiguous_choice_without_a_handle_is_not_unlocked_by_settings_replacement(ui, origin):
    host = ui.make(startup_distinct=True)
    startup_settings, admitted_settings = host.settings, host.engine.settings
    if origin == "submit":
        host.engine.failure = RuntimeError("Synthetic ambiguous submission")
    ui.activate(host, "en")
    if origin == "terminal":
        host._language_pending.complete(None, committed=False, error=RuntimeError("Synthetic unknown commit"))
        host._poll_language_confirmation()
    assert host._language_status == "unconfirmed" and host._language_pending is None
    host.engine.settings = SimpleNamespace(db_path=admitted_settings.db_path)
    host._sync_language_confirmation()
    ui.activate(host, "fr")
    assert host._language_settings is admitted_settings and host.settings is startup_settings
    assert host._language_status == "unconfirmed" and not host.language_box.isEnabled()
    assert not host._language_timer.isActive() and len(host.engine.requests) == 1
    assert host.language_box.currentData() == "en"
