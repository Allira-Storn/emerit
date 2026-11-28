# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Visible cancellation waits for the owned worker and preserves received success."""

from __future__ import annotations

import socket
import threading
from dataclasses import replace
from types import SimpleNamespace

import pytest


def test_transfer_and_failure_can_be_read_again_in_the_new_language(dialog, monkeypatch):
    from emerit import i18n, seed

    with monkeypatch.context() as transfer:
        transfer.setattr(dialog, "_thread", SimpleNamespace(is_alive=lambda: True))
        dialog._progress("download", 1_234_000_000, 2_000_000_000)
        dialog._poll()
        assert "1 234 Mo / 2 000 Mo" in dialog.status.text()
        i18n.install("en")
        transfer.setattr(i18n, "lang", lambda *_a, **_kw: pytest.fail("Reopened welcome catalogue"))
        dialog._render_status()
        assert "1,234 MB / 2,000 MB" in dialog.status.text()

    def unreadable(*args, **kwargs):
        from emerit.net import HttpClient
        from tests.test_seed import MANIFEST_URL, _Server

        client = HttpClient(replace(dialog.settings, offline_mode=False), opener=_Server({MANIFEST_URL: b"<html>"}))
        seed.read_manifest(client, MANIFEST_URL)

    monkeypatch.setattr(seed, "fetch", unreadable)
    dialog.start()
    dialog._thread.join(2)
    assert not dialog._thread.is_alive()
    dialog._poll()
    assert "The starter data manifest could not be read." in dialog.status.text()
    i18n.install("fr")
    dialog._render_status()
    assert "Le manifeste de la base de départ est illisible." in dialog.status.text()


@pytest.mark.parametrize("status", (404, 503, 0))
def test_server_failure_in_the_welcome_can_change_language(dialog, monkeypatch, status):
    from emerit import i18n, seed
    from emerit.net import HttpError

    def unavailable(*args, **kwargs):
        raise HttpError(status, "GET synthetic-address")

    monkeypatch.setattr(seed, "fetch", unavailable)
    dialog.start()
    dialog._thread.join(2)
    assert not dialog._thread.is_alive()
    dialog._poll()
    for code, expected in (
        ("en", "could not be found" if status == 404 else f"HTTP {status}" if status else "could not be reached"),
        ("fr", "introuvable" if status == 404 else f"HTTP {status}" if status else "Impossible de joindre"),
    ):
        i18n.install(code)
        dialog._render_status()
        assert expected in dialog.status.text() and "synthetic-address" not in dialog.status.text()
        assert dialog.download.isEnabled() and dialog.skip.isEnabled()
    assert dialog.result_manifest is None


def test_resumed_download_times_only_new_bytes_and_discards_stale_estimates(dialog, monkeypatch):
    from emerit.app import welcome_qt

    clock = [0.0]
    monkeypatch.setattr(welcome_qt, "monotonic", lambda: clock[0])
    with monkeypatch.context() as transfer:
        transfer.setattr(dialog, "_thread", SimpleNamespace(is_alive=lambda: True))

        def receive(seconds, completed, total, step="download"):
            clock[0] = seconds
            dialog._progress(step, completed * 1_000_000, total * 1_000_000 if total else None)
            dialog._poll()
            return dialog.status.text()

        assert "environ" not in receive(0, 80, 100)
        assert "environ 8 s" in receive(2, 84, 100)
        assert "environ" not in receive(14, 84, 100)
        assert "environ 2 min" in receive(16, 86, 100)
        assert "environ 12 s" in receive(18, 88, 100)
        assert "environ" not in receive(19, 2, 100)
        assert "environ" not in receive(20, 4, None)
        assert "environ" not in receive(22, 6, 120)
        assert "environ" not in receive(24, 120, 120)
        assert "installation" in receive(26, 3, 200, "install")


@pytest.fixture
def application(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from emerit import i18n, seed
    from emerit.storage import db

    def forbidden(*_args, **_kwargs):
        raise AssertionError("Dialog behaviour uses no database or network")

    monkeypatch.setattr(db, "connect", forbidden)
    monkeypatch.setattr(db, "connect_readonly", forbidden)
    monkeypatch.setattr(seed, "HttpClient", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    language = i18n.current()
    i18n.install("fr")
    app = QApplication.instance() or QApplication([])
    try:
        yield app
    finally:
        i18n.install(language)
        app.processEvents()


@pytest.fixture
def dialog(application, settings):
    from PySide6.QtCore import QCoreApplication, QEvent

    from emerit.app import welcome_qt

    value = welcome_qt.SeedDialog(replace(settings, seed_url="https://allira.space/synthetic/seed.json"))
    value.show()
    value.activateWindow()
    for _ in range(4):
        application.processEvents()
    try:
        yield value
    finally:
        value.timer.stop()
        if value._thread is not None:
            value._thread.join(2)
            assert not value._thread.is_alive(), "The test must release its owned worker"
        value.close()
        value.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        application.processEvents()


def finish(dialog, release):
    release.set()
    if dialog._thread is not None:
        dialog._thread.join(2)
        assert not dialog._thread.is_alive()


@pytest.mark.parametrize("activation", ["mouse", "keyboard"])
def test_cancel_is_reachable_and_stays_visible_until_the_real_worker_ends(application, dialog, monkeypatch, activation):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QDialog

    from emerit import seed

    entered, release = threading.Event(), threading.Event()
    calls, completed = [], []
    ui_thread = threading.get_ident()

    def fetch(_settings, _url, *, progress, force, automatic_offer):
        calls.append((threading.get_ident(), force, automatic_offer))
        progress("download", 2_000_000, 5_000_000)
        entered.set()
        assert release.wait(10), "The test must release the synthetic download"
        progress("download", 3_000_000, 5_000_000)
        raise AssertionError("The real progress callback must receive cancellation")

    def activate(button):
        if activation == "mouse":
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        else:
            QTest.keyClick(button, Qt.Key.Key_Space)

    monkeypatch.setattr(seed, "fetch", fetch)
    dialog.finished.connect(completed.append)
    dialog.download.setFocus()
    application.processEvents()
    assert dialog.download.hasFocus()
    try:
        activate(dialog.download)
        assert entered.wait(1)
        owned = dialog._thread
        assert owned is not None and owned.is_alive()
        assert dialog.skip.text() == "Annuler" and dialog.skip.isEnabled() and dialog.skip.hasFocus()
        assert not dialog.download.isEnabled()
        activate(dialog.skip)
        assert dialog.cancelled and not dialog.skip.isEnabled()
        assert dialog.status.text() == "annulation…" and dialog.isVisible() and not completed
        application.processEvents()
        pending_focus = application.focusWidget()
        for _ in range(3):
            dialog.start()
            dialog.reject()
            dialog._poll()
            application.processEvents()
            assert dialog._thread is owned and owned.is_alive() and dialog.cancelled
            assert dialog.status.text() == "annulation…" and dialog.isVisible() and not completed
            assert not dialog.download.isEnabled() and not dialog.skip.isEnabled()
            assert application.focusWidget() is pending_focus
        assert len(calls) == 1 and calls[0][0] != ui_thread and calls[0][1:] == (True, True)
        finish(dialog, release)
        dialog._poll()
        assert not dialog.isVisible() and dialog.result() == QDialog.DialogCode.Rejected
        assert completed == [QDialog.DialogCode.Rejected] and not dialog.timer.isActive()
        assert dialog.result_manifest is None
    finally:
        finish(dialog, release)


def test_start_after_a_received_manifest_cannot_reset_or_replace_any_state(application, dialog):
    from PySide6.QtCore import Qt

    received = object()
    owned = threading.Thread(target=lambda: None, name="synthetic-completed-seed")
    owned.start()
    owned.join(1)
    assert not owned.is_alive()
    dialog._thread = owned
    dialog.result_manifest = received
    dialog.cancelled = True
    dialog.error = "SYNTHETIC_LATE_CLEANUP"
    dialog._state = ("install", 7_000_000, 8_000_000)
    dialog.status.setText("RECEIVED")
    dialog.bar.setRange(0, 0)
    dialog.skip.setText("RECEIVED_ACTION")
    dialog.download.setEnabled(True)
    dialog.skip.setFocus(Qt.FocusReason.OtherFocusReason)
    application.processEvents()
    focus = application.focusWidget()
    dialog.start()
    assert dialog._thread is owned and dialog.result_manifest is received
    assert dialog.cancelled and dialog.error == "SYNTHETIC_LATE_CLEANUP"
    assert dialog._state == ("install", 7_000_000, 8_000_000)
    assert dialog.status.text() == "RECEIVED" and dialog.skip.text() == "RECEIVED_ACTION"
    assert (dialog.bar.minimum(), dialog.bar.maximum()) == (0, 0)
    assert dialog.download.isEnabled() and application.focusWidget() is focus
    assert not dialog.timer.isActive()


def test_retry_starts_with_fresh_state_and_keeps_the_automatic_fetch_contract(application, dialog, monkeypatch):
    from emerit import seed

    entered, release = threading.Event(), threading.Event()
    calls, fresh = [], []

    def fetch(_settings, _url, *, progress, force, automatic_offer):
        calls.append((force, automatic_offer))
        if len(calls) == 1:
            progress("install", 9_000_000, 10_000_000)
            raise seed.SeedError("SYNTHETIC_FIRST_FAILURE")
        fresh.append((dialog.error, dialog.cancelled, dialog._state))
        entered.set()
        assert release.wait(10), "The test must release the retry"
        raise seed.SeedError("SYNTHETIC_SECOND_FAILURE")

    monkeypatch.setattr(seed, "fetch", fetch)
    try:
        dialog.start()
        first = dialog._thread
        assert first is not None
        first.join(1)
        assert not first.is_alive()
        dialog._poll()
        assert dialog.error == "SYNTHETIC_FIRST_FAILURE"
        assert dialog.skip.text() == "Continuer sans" and dialog.skip.isEnabled()
        assert dialog.download.isEnabled() and not dialog.bar.isVisible()
        assert dialog._state == ("install", 9_000_000, 10_000_000)
        dialog.start()
        assert entered.wait(1)
        second = dialog._thread
        assert second is not None and second is not first and second.is_alive()
        assert fresh == [(None, False, ("", 0, None))]
        assert dialog.status.text() == "lecture du manifeste…"
        assert dialog.skip.text() == "Annuler" and dialog.skip.isEnabled()
        assert not dialog.download.isEnabled() and dialog.bar.isVisible()
        assert (dialog.bar.minimum(), dialog.bar.maximum(), dialog.bar.value()) == (0, 100, 0)
        assert calls == [(True, True), (True, True)]
        finish(dialog, release)
        dialog._poll()
        assert dialog.error == "SYNTHETIC_SECOND_FAILURE"
        assert dialog.status.text() == "échec : SYNTHETIC_SECOND_FAILURE"
        assert dialog.download.isEnabled() and dialog.skip.isEnabled() and dialog.skip.text() == "Continuer sans"
    finally:
        finish(dialog, release)


@pytest.mark.parametrize("outcome", ["untouched", "failure", "cancellation"])
def test_only_an_untouched_offer_records_a_decline(application, settings, monkeypatch, outcome):
    from PySide6.QtWidgets import QDialog

    from emerit import seed
    from emerit.app import welcome_qt

    entered, release = threading.Event(), threading.Event()
    declines, dialogs = [], []
    original = welcome_qt.SeedDialog

    def fetch(_settings, _url, *, progress, force, automatic_offer):
        assert force is True and automatic_offer is True
        if outcome == "failure":
            raise seed.SeedError("SYNTHETIC_FAILURE")
        progress("download", 1_000_000, None)
        entered.set()
        assert release.wait(10), "The test must release cancellation before returning from exec"
        progress("download", 2_000_000, None)
        raise AssertionError("Cancellation must be received before completion")

    class Exercise(original):
        def exec(self):
            dialogs.append(self)
            self.show()
            application.processEvents()
            if outcome == "untouched":
                self.reject()
            else:
                self.start()
                if outcome == "cancellation":
                    assert entered.wait(1)
                    self.reject()
                    assert self.isVisible() and self._thread is not None and self._thread.is_alive()
                    finish(self, release)
                else:
                    self._thread.join(1)
                    assert not self._thread.is_alive()
                self._poll()
                if outcome == "failure":
                    assert self.skip.text() == "Continuer sans"
                    self.skip.click()
            assert self.result() == QDialog.DialogCode.Rejected
            return self.result()

    monkeypatch.setattr(welcome_qt, "SeedDialog", Exercise)
    monkeypatch.setattr(seed, "fetch", fetch)
    monkeypatch.setattr(seed, "decline", lambda received: declines.append(received))
    configured = replace(settings, seed_url="https://allira.space/synthetic/seed.json", offline_mode=False)
    try:
        assert welcome_qt.offer_seed(configured) is False
        assert len(dialogs) == 1 and not configured.db_path.exists()
        assert declines == ([configured] if outcome == "untouched" else [])
    finally:
        for value in dialogs:
            finish(value, release)
            value.timer.stop()
            value.close()
            value.deleteLater()
        application.processEvents()
