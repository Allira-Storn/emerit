# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Immediate welcome previews retain drafts, transaction facts and real workers."""

from __future__ import annotations

import threading
from contextlib import closing
from dataclasses import replace

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from emerit import i18n, seed  # noqa: E402
from emerit.app import first_launch, welcome_qt  # noqa: E402
from emerit.collector import prepare_database  # noqa: E402
from emerit.storage import db, repo  # noqa: E402
from tests.test_first_launch_flow_qt import NOW, drain, facts, finish_ready_here  # noqa: E402


@pytest.fixture
def setup(settings):
    app = QApplication.instance() or QApplication([])
    original = i18n.capture_interface()
    restore = i18n.restore_interface
    i18n.install("fr")
    session = welcome_qt.FirstLaunchSession(replace(settings, seed_url=""))
    dialog = welcome_qt.FirstLaunchDialog(session, facts(), clock=lambda: NOW)
    session.dialog = dialog
    yield app, session, dialog
    if dialog._has_work():
        dialog._abort_before_engine()
    session.close()
    dialog.deleteLater()
    app.processEvents()
    restore(original)


def activate(dialog, code):
    index = dialog.language_box.findData(code)
    dialog.language_box.setCurrentIndex(index)
    dialog.language_box.activated.emit(index)


def seed_step(app, dialog):
    dialog._next()
    assert dialog.stack.currentIndex() == dialog.GAME and not dialog._seed_checked
    dialog._next()
    assert dialog.stack.currentIndex() == dialog.CHOICES and not dialog._seed_checked
    dialog._next()
    assert dialog.stack.currentIndex() == dialog.ACTIVITIES and not dialog._seed_checked
    dialog._next()
    drain(app, dialog)
    assert dialog.stack.currentIndex() == dialog.SEED and dialog._seed_ready


def test_welcome_is_independent_of_power_or_seed_admission(setup, monkeypatch):
    _, session, dialog = setup
    monkeypatch.setattr(seed, "offer_wanted", lambda *_: pytest.fail("Welcome must not admit seed"))
    dialog.power_box.setCurrentIndex(0)
    assert dialog.stack.currentIndex() == dialog.WELCOME
    assert dialog.next_button.isEnabled() and not dialog.back_button.isVisible()
    dialog._next()
    assert dialog.stack.currentIndex() == dialog.GAME and not dialog._seed_checked
    assert not dialog.next_button.isEnabled() and session.lease is None
    dialog._back()
    assert dialog.stack.currentIndex() == dialog.WELCOME and dialog.next_button.isEnabled()


def test_programmatic_index_is_not_intent_but_same_language_activation_is(setup):
    _, _, dialog = setup
    assert dialog._language_choice is None
    dialog.language_box.setCurrentIndex(dialog.language_box.findData("en"))
    assert i18n.current() == "fr" and dialog._language_choice is None
    dialog._attempt = object()
    dialog._save_now = NOW
    activate(dialog, "fr")
    assert dialog._language_choice == "fr" and i18n.current() == "fr"
    assert dialog._attempt is dialog._save_now is None


def test_preview_round_trip_has_no_business_reads_and_retains_every_owner(setup, monkeypatch):
    app, _, dialog = setup
    seed_step(app, dialog)
    dialog.faction_edit.setText("SYNTHETIC <&é> faction")
    page, baseline = dialog.seed_page, dialog._baseline
    manifest = object()
    page.result_manifest = manifest
    page._seed_accept()
    dialog._back()
    dialog._back()
    dialog._back()
    dialog._back()
    assert dialog.stack.currentIndex() == dialog.WELCOME
    with monkeypatch.context() as guard:
        for module, name in (
            (db, "connect"),
            (db, "connect_readonly"),
            (first_launch, "capture_context"),
            (first_launch, "read_choice_snapshot"),
            (seed, "offer_wanted"),
            (seed, "automatic_offer_status"),
            (seed, "fetch"),
            (seed, "decline"),
        ):
            guard.setattr(module, name, lambda *_a, **_kw: pytest.fail("Preview performed a business read"))
        activate(dialog, "en")
        assert i18n.current() == "en" and dialog.next_button.text() == "Next"
        assert page.skip.text() == "Continue without"
        assert "Settings › Game profile ›" in dialog.later_button.toolTip()
        assert dialog.later_button.toolTip() in dialog.later_note.text()
        activate(dialog, "fr")
        assert dialog.next_button.text() == "Suivant"
        assert "Réglages › Profil de jeu › Revoir l'accueil" in dialog.later_note.text()
        dialog._next()
        dialog._next()
        dialog._next()
        dialog._next()
    assert dialog.seed_page is page and dialog._baseline is baseline
    assert page.result_manifest is manifest and dialog._seed_ready
    assert dialog.faction_edit.text() == "SYNTHETIC <&é> faction"
    assert dialog.stack.currentIndex() == dialog.SEED


def test_refused_preview_retains_catalogue_code_and_last_intent(setup, monkeypatch):
    _, _, dialog = setup
    activate(dialog, "fr")
    original = i18n.capture_interface()
    monkeypatch.setattr(i18n, "_catalogue", lambda _: None)
    activate(dialog, "en")
    after = i18n.capture_interface()
    assert after.code == original.code and after.catalogue is original.catalogue
    assert dialog._language_choice == "fr" and dialog.language_box.currentData() == "fr"
    assert dialog._language_refused and "conservée" in dialog.language_error.text()


@pytest.mark.parametrize("raw", [None, "", "unrecognised-exact"])
def test_no_language_intent_preserves_exact_sql_value(setup, raw):
    app, session, dialog = setup
    settings = session.settings
    prepare_database(settings)
    if raw is not None:
        with closing(db.connect(settings.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            repo.set_meta(conn, "ui:language", raw)
            conn.execute("COMMIT")
    seed_step(app, dialog)
    dialog._save()
    drain(app, dialog)
    if raw is not None:
        assert session.outcome is None and dialog._changed_visible
        dialog._save()
        drain(app, dialog)
    finish_ready_here(dialog, session)
    assert session.outcome.kind == "saved" and dialog._language_choice is None
    with closing(db.connect_readonly(settings.db_path)) as conn:
        assert repo.get_meta(conn, "ui:language") == raw
    assert i18n.current() == "fr"


def test_language_only_concurrency_needs_confirmation_without_switching_display(setup):
    app, session, dialog = setup
    seed_step(app, dialog)
    prepare_database(session.settings)
    with closing(db.connect(session.settings.db_path)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, "ui:language", "en")
        conn.execute("COMMIT")
    dialog._save()
    drain(app, dialog)
    assert session.outcome is None and "English" in dialog.changed_facts.text()
    assert "Français" in dialog.changed_facts.text() and "conservée" in dialog.changed_facts.text()
    assert i18n.current() == "fr" and dialog._language_choice is None
    dialog._save()
    drain(app, dialog)
    finish_ready_here(dialog, session)
    assert session.outcome.kind == "saved" and i18n.current() == "fr"
    with closing(db.connect_readonly(session.settings.db_path)) as conn:
        assert repo.get_meta(conn, "ui:language") == "en"


def test_same_active_choice_is_persisted_with_power_and_faction(setup):
    app, session, dialog = setup
    activate(dialog, "fr")
    seed_step(app, dialog)
    dialog._save()
    drain(app, dialog)
    finish_ready_here(dialog, session)
    assert session.outcome.kind == "saved"
    with closing(db.connect_readonly(session.settings.db_path)) as conn:
        assert repo.get_meta(conn, "ui:language") == "fr"
        assert repo.get_meta(conn, "ui:power") == "Aisling Duval"
        assert repo.get_meta(conn, "ui:welcomed")


def test_dead_initial_worker_with_terminal_owed_still_refuses_preview(setup):
    _, _, dialog = setup
    received = []
    dialog._run_work(lambda: "real terminal", lambda result, _: received.append(result))
    dialog._worker.join(3)
    assert not dialog._worker.is_alive() and dialog._work_done is not None
    activate(dialog, "en")
    assert i18n.current() == "fr" and dialog._language_choice is None
    dialog._poll_work()
    assert received == ["real terminal"] and not dialog._has_work()
    activate(dialog, "en")
    assert i18n.current() == "en"


def test_seed_cancel_receives_an_already_dead_error_before_any_new_action(setup, monkeypatch):
    _, session, dialog = setup
    calls = []
    monkeypatch.setattr(seed, "decline", lambda *_: calls.append("decline"))

    def failed_fetch(*_args, **_kwargs):
        raise seed.SeedError("SYNTHETIC refused download")

    monkeypatch.setattr(seed, "fetch", failed_fetch)
    dialog._seed_checked = dialog._seed_admitted = True
    dialog.stack.setCurrentIndex(dialog.SEED)
    dialog.seed_page.start()
    worker = dialog.seed_page._thread
    worker.join(3)
    assert not worker.is_alive() and dialog.seed_page._terminal_due and dialog.seed_page.timer.isActive()
    activate(dialog, "en")
    assert i18n.current() == "fr"
    dialog.seed_page.reject()
    assert not dialog._has_work() and not dialog.seed_page._terminal_due
    assert "SYNTHETIC refused download" in dialog.seed_page.status.text()
    assert dialog.seed_page.download.isEnabled() and dialog.seed_page.skip.isEnabled()
    assert dialog.seed_page.skip.text() == "Continuer sans"
    assert not calls and not dialog._seed_ready and session.outcome is None


def test_unqualified_seed_start_stays_pending_and_forbids_restore_or_lease_close(setup, monkeypatch):
    _, session, dialog = setup
    activate(dialog, "en")
    original_start = threading.Thread.start
    restored = []

    def start(worker):
        if worker.name == "emerit-seed":
            raise ValueError("SYNTHETIC unqualified start interruption")
        return original_start(worker)

    monkeypatch.setattr(threading.Thread, "start", start)
    monkeypatch.setattr(i18n, "restore_interface", lambda token: restored.append(token))
    dialog._seed_checked = dialog._seed_admitted = True
    dialog.stack.setCurrentIndex(dialog.SEED)
    try:
        with pytest.raises(ValueError, match="unqualified start"):
            dialog.seed_page.start()
        assert dialog.seed_page._terminal_due and dialog._has_work()
        monkeypatch.setattr(session, "_run", lambda: first_launch.FlowOutcome("close"))
        outcome = session.run()
        assert outcome.kind == "close" and outcome.reason == "cleanup_pending"
        assert not restored and i18n.current() == "en"
        with pytest.raises(RuntimeError, match="terminal result"):
            session.close()
    finally:
        # This fake start is known by the test to have created no child. The
        # product deliberately cannot infer that fact from an unqualified error.
        assert dialog.seed_page._thread.ident is None
        dialog.seed_page._thread = None
        dialog.seed_page._terminal_due = False


@pytest.mark.parametrize("owner", ["initial", "seed"])
def test_refused_thread_start_restores_preview_without_joining_an_unstarted_thread(settings, monkeypatch, owner):
    app = QApplication.instance() or QApplication([])
    original = i18n.capture_interface()
    i18n.install("fr")
    captured = i18n.capture_interface()
    session = welcome_qt.FirstLaunchSession(settings)
    monkeypatch.setattr(first_launch, "read_startup_facts", lambda *_a, **_kw: facts())
    original_start = threading.Thread.start
    refused = []

    def start(worker):
        if worker.name == ("emerit-initial-choice" if owner == "initial" else "emerit-seed"):
            refused.append(worker)
            raise OSError("SYNTHETIC thread start refused")
        return original_start(worker)

    monkeypatch.setattr(threading.Thread, "start", start)

    def exec_dialog(dialog):
        activate(dialog, "en")
        if owner == "initial":
            dialog._run_work(
                lambda: pytest.fail("No child was launched"), lambda *_: pytest.fail("No terminal is owed")
            )
        else:
            dialog._seed_checked = dialog._seed_admitted = True
            dialog.stack.setCurrentIndex(dialog.SEED)
            dialog.seed_page.start()
        pytest.fail("The start refusal must be propagated")

    monkeypatch.setattr(welcome_qt.FirstLaunchDialog, "exec", exec_dialog)
    try:
        with pytest.raises(OSError, match="thread start refused"):
            session.run()
        assert len(refused) == 1 and refused[0].ident is None and not refused[0].is_alive()
        final = i18n.capture_interface()
        assert final.code == captured.code and final.catalogue is captured.catalogue
        assert not session.dialog._has_work() and session.outcome.kind == "close"
    finally:
        session.close()
        session.dialog.deleteLater()
        app.processEvents()
        i18n.restore_interface(original)


@pytest.mark.parametrize("kind", ["later", "close", "saved"])
def test_session_restores_original_pair_only_for_non_saved_outcomes(settings, monkeypatch, kind):
    app = QApplication.instance() or QApplication([])
    original = i18n.capture_interface()
    i18n.install("fr")
    captured = i18n.capture_interface()
    session = welcome_qt.FirstLaunchSession(settings)
    monkeypatch.setattr(first_launch, "read_startup_facts", lambda *_a, **_kw: facts())

    def exec_dialog(dialog):
        activate(dialog, "en")
        session.outcome = first_launch.FlowOutcome(kind)
        return 0

    monkeypatch.setattr(welcome_qt.FirstLaunchDialog, "exec", exec_dialog)
    try:
        assert session.run().kind == kind
        final = i18n.capture_interface()
        assert final.code == ("en" if kind == "saved" else "fr")
        if kind != "saved":
            assert final.catalogue is captured.catalogue
        session.close()
        assert i18n.current() == final.code
    finally:
        session.close()
        if session.dialog:
            session.dialog.deleteLater()
        app.processEvents()
        i18n.restore_interface(original)


@pytest.mark.parametrize("owner", ["initial", "seed"])
def test_exception_waits_for_real_worker_terminal_and_join_before_restoring(settings, monkeypatch, owner):
    app = QApplication.instance() or QApplication([])
    original = i18n.capture_interface()
    i18n.install("fr")
    captured = i18n.capture_interface()
    session = welcome_qt.FirstLaunchSession(settings)
    release, entered = threading.Event(), threading.Event()
    terminals, observations, restores = [], [], []
    manifest = object()
    monkeypatch.setattr(first_launch, "read_startup_facts", lambda *_a, **_kw: facts())
    monkeypatch.setattr(seed, "decline", lambda *_: pytest.fail("Aborting must not decline"))
    monkeypatch.setattr(first_launch, "save_initial_choices", lambda *_a, **_kw: pytest.fail("Aborting must not save"))
    restore = i18n.restore_interface

    def receive_restore(state):
        dialog = session.dialog
        worker = dialog._worker if owner == "initial" else dialog.seed_page._thread
        assert release.is_set() and not worker.is_alive() and not dialog._has_work()
        restores.append(state)
        restore(state)

    monkeypatch.setattr(i18n, "restore_interface", receive_restore)

    def held_work(*_args, **_kwargs):
        entered.set()
        assert release.wait(4)
        terminals.append("real worker returned")
        return manifest

    def exec_dialog(dialog):
        activate(dialog, "en")
        if owner == "initial":
            dialog._run_work(held_work, lambda result, error: terminals.append((result is manifest, error)))
        else:
            dialog._seed_admitted = dialog._seed_checked = True
            dialog.stack.setCurrentIndex(dialog.SEED)
            monkeypatch.setattr(seed, "fetch", held_work)
            dialog.seed_page.start()
        assert entered.wait(3)

        def before_release():
            observations.append((i18n.current(), len(restores), session.stopped.is_set()))
            release.set()

        QTimer.singleShot(70, before_release)
        raise RuntimeError("synthetic exception after presentation")

    monkeypatch.setattr(welcome_qt.FirstLaunchDialog, "exec", exec_dialog)
    try:
        with pytest.raises(RuntimeError, match="synthetic exception"):
            session.run()
        assert observations == [("en", 0, True)] and len(restores) == 1
        assert restores[0].code == captured.code and restores[0].catalogue is captured.catalogue
        assert terminals[0] == "real worker returned"
        assert session.outcome.kind == "close" and session.dialog._aborting
        if owner == "initial":
            assert terminals[1] == (True, False)
        else:
            assert session.seed_effect == "installed" and session.dialog.seed_page.result_manifest is manifest
    finally:
        release.set()
        session.close()
        if session.dialog:
            session.dialog.deleteLater()
        app.processEvents()
        restore(original)
