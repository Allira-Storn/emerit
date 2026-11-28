# SPDX-License-Identifier: GPL-3.0-or-later
"""Local welcome observations remain plain, optional and owned across five pages."""

from __future__ import annotations

import threading
from dataclasses import replace
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QTextCursor  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from emerit import i18n, profile, seed  # noqa: E402
from emerit.app import first_launch, welcome_qt  # noqa: E402
from emerit.journal import identity  # noqa: E402
from emerit.storage import db  # noqa: E402
from tests.test_first_launch_flow_qt import NOW, drain, facts, finish_ready_here  # noqa: E402

NAME = "SYNTHETIC <b>é & Ω</b>"


@pytest.fixture
def scenario(settings):
    app = QApplication.instance() or QApplication([])
    original = i18n.capture_interface()
    i18n.install("fr")
    session = welcome_qt.FirstLaunchSession(replace(settings, seed_url=""))
    received = facts()
    received.game = first_launch.StartupGameFacts("accepted", NAME)
    dialog = welcome_qt.FirstLaunchDialog(session, received, clock=lambda: NOW)
    session.dialog = dialog
    yield app, session, dialog
    if dialog._has_work():
        dialog._abort_before_engine()
    session.close()
    dialog.deleteLater()
    app.processEvents()
    i18n.restore_interface(original)


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize(
    ("state", "name", "expected_fr", "expected_en"),
    [
        ("accepted", NAME, "Dossier de journaux trouvé", "Journals folder found"),
        ("accepted", None, "Dossier de journaux trouvé", "Journals folder found"),
        ("missing", None, "Dossier de journaux introuvable", "Journals folder not found"),
        (
            "data",
            None,
            "Dossier de journaux refusé : il contient des données Emerit",
            "Journals folder rejected: it contains Emerit data",
        ),
        ("unknown", None, "État du dossier de journaux inconnu", "Journals folder status unknown"),
        (None, None, "État du dossier de journaux inconnu", "Journals folder status unknown"),
    ],
)
def test_received_observations_are_honest_plain_text(scenario, language, state, name, expected_fr, expected_en):
    _, _, dialog = scenario
    dialog.facts.game = first_launch.StartupGameFacts(state, name) if state is not None else None
    i18n.install(language)
    dialog._retranslate()
    assert dialog.stack.count() == 5
    assert dialog.journal_observation.text() == (expected_fr if language == "fr" else expected_en)
    assert dialog.journal_observation.textFormat() == Qt.TextFormat.PlainText
    assert dialog.commander_observation.textFormat() == Qt.TextFormat.PlainText
    if name is not None:
        assert dialog.commander_observation.text() == (
            f"Nom de commandant reconnu : {NAME}" if language == "fr" else f"Recognised commander name: {NAME}"
        )
    else:
        assert dialog.commander_observation.text() == (
            "Nom de commandant non reconnu" if language == "fr" else "Commander name not recognised"
        )
    assert dialog.game_title.text() == ("Ton jeu" if language == "fr" else "Your game")
    assert dialog.choice_title.text() == ("Ton escadron" if language == "fr" else "Your squadron")
    assert dialog.game_scope.text() == (
        "Un dossier trouvé ne signifie pas que la collecte des journaux est active."
        " Un nom reconnu ne confirme pas que ce commandant est en jeu."
        if language == "fr"
        else "Finding the folder does not mean journal collection is active."
        " A recognised name does not confirm that the commander is in game."
    )


def test_enter_visits_each_page_and_requires_power_before_squadron(scenario):
    app, session, dialog = scenario
    dialog.power_box.setCurrentIndex(0)
    dialog.show()
    app.processEvents()
    assert dialog.stack.currentIndex() == dialog.WELCOME and dialog.next_button.isEnabled()
    QTest.keyClick(dialog, Qt.Key.Key_Return)
    assert dialog.stack.currentIndex() == dialog.GAME and not dialog.next_button.isEnabled()
    QTest.keyClick(dialog, Qt.Key.Key_Return)
    assert dialog.stack.currentIndex() == dialog.GAME and not dialog._seed_checked
    dialog.power_box.setCurrentIndex(dialog.power_box.findData("Zemina Torval"))
    QTest.keyClick(dialog, Qt.Key.Key_Return)
    assert dialog.stack.currentIndex() == dialog.CHOICES and not dialog._seed_checked
    assert dialog.faction_edit.text() == "" and dialog.next_button.isEnabled()
    QTest.keyClick(dialog, Qt.Key.Key_Return)
    assert dialog.stack.currentIndex() == dialog.ACTIVITIES and not dialog._seed_checked
    QTest.keyClick(dialog, Qt.Key.Key_Return)
    drain(app, dialog)
    assert dialog.stack.currentIndex() == dialog.SEED and dialog._seed_ready
    assert session.outcome is None and not session.settings.db_path.exists()
    for expected in (dialog.ACTIVITIES, dialog.CHOICES, dialog.GAME, dialog.WELCOME):
        dialog._back()
        assert dialog.stack.currentIndex() == expected
    assert not dialog.back_button.isVisible()


def test_enter_waits_for_owned_work_and_its_unreceived_terminal(scenario):
    app, _, dialog = scenario
    entered, release = threading.Event(), threading.Event()
    received = []

    def work():
        entered.set()
        assert release.wait(3)
        return "SYNTHETIC terminal"

    dialog.show()
    app.processEvents()
    dialog._run_work(work, lambda value, error: received.append((value, error)))
    dialog.poll_timer.setInterval(10_000)
    assert entered.wait(3)
    worker = dialog._worker
    try:
        assert not dialog.next_button.isDefault() and not dialog.next_button.isEnabled()
        QTest.keyClick(dialog, Qt.Key.Key_Return)
        assert dialog.stack.currentIndex() == dialog.WELCOME and received == []
        release.set()
        worker.join(3)
        assert not worker.is_alive() and dialog._work_done is not None
        dialog._refresh_actions()
        assert not dialog.next_button.isDefault() and not dialog.next_button.isEnabled()
        QTest.keyClick(dialog, Qt.Key.Key_Return)
        assert dialog.stack.currentIndex() == dialog.WELCOME and received == []
        dialog._poll_work()
        assert received == [("SYNTHETIC terminal", False)] and not dialog._has_work()
        assert dialog.next_button.isDefault() and dialog.next_button.isEnabled()
        QTest.keyClick(dialog, Qt.Key.Key_Return)
        assert dialog.stack.currentIndex() == dialog.GAME
    finally:
        release.set()
        worker.join(3)


@pytest.mark.parametrize("state", ["saved", "fatal"])
def test_enter_acknowledges_only_the_received_save_outcome(scenario, monkeypatch, state):
    app, session, dialog = scenario
    calls = []

    def save(*_args, **_kwargs):
        calls.append(state)
        if state == "fatal":
            return SimpleNamespace(state="fatal", commit_state="unknown")
        return first_launch.InitialSaveResult(
            "saved",
            "confirmed",
            "not_needed",
            True,
            None,
            ("2026-10-20T10:00:00Z", "SYNTHETIC station"),
        )

    monkeypatch.setattr(first_launch, "save_initial_choices", save)
    dialog.show()
    for expected in (dialog.GAME, dialog.CHOICES, dialog.ACTIVITIES, dialog.SEED):
        dialog._next()
        assert dialog.stack.currentIndex() == expected
    drain(app, dialog)
    QTest.keyClick(dialog, Qt.Key.Key_Return)
    drain(app, dialog)
    assert calls == [state] and session.outcome is None
    action = dialog.start_button if state == "saved" else dialog.close_button
    assert action.isDefault() and action.isEnabled() and not action.isHidden()
    assert dialog._saved_pending if state == "saved" else dialog._fatal
    QTest.keyClick(dialog, Qt.Key.Key_Return)
    if state == "saved":
        finish_ready_here(dialog, session)
    assert session.outcome.kind == ("saved" if state == "saved" else "close")
    assert calls == [state]


def test_return_and_translation_preserve_received_owners_without_readers(scenario, monkeypatch):
    app, _, dialog = scenario
    owners = dialog.power_box, dialog.faction_edit, dialog.data_value, dialog.seed_page
    document = dialog.data_value.document()
    game = dialog.facts.game
    baseline = dialog._baseline
    dialog.faction_edit.setText("SYNTHETIC faction é Ω")
    for expected in (dialog.GAME, dialog.CHOICES, dialog.ACTIVITIES, dialog.SEED):
        dialog._next()
        assert dialog.stack.currentIndex() == expected
    drain(app, dialog)
    manifest = object()
    dialog.seed_page.result_manifest = manifest
    dialog.seed_page._seed_accept()
    with monkeypatch.context() as guard:
        for module, name in (
            (first_launch, "capture_context"),
            (first_launch, "read_choice_snapshot"),
            (first_launch, "read_startup_facts"),
            (profile, "resolve_power"),
            (profile, "journal_dir_refusal"),
            (identity, "commander_name"),
            (db, "connect"),
            (db, "connect_readonly"),
            (seed, "offer_wanted"),
            (seed, "automatic_offer_status"),
            (seed, "fetch"),
            (seed, "decline"),
        ):
            guard.setattr(module, name, lambda *_a, **_kw: pytest.fail("Navigation acquired business data"))
        for language in ("en", "fr"):
            for expected in (dialog.ACTIVITIES, dialog.CHOICES, dialog.GAME, dialog.WELCOME):
                dialog._back()
                assert dialog.stack.currentIndex() == expected
            index = dialog.language_box.findData(language)
            dialog.language_box.setCurrentIndex(index)
            dialog.language_box.activated.emit(index)
            for expected in (dialog.GAME, dialog.CHOICES, dialog.ACTIVITIES, dialog.SEED):
                dialog._next()
                assert dialog.stack.currentIndex() == expected
        assert (dialog.power_box, dialog.faction_edit, dialog.data_value, dialog.seed_page) == owners
        assert dialog.data_value.document() is document
        assert dialog.facts.game is game and dialog._baseline is baseline
        assert dialog.seed_page.result_manifest is manifest and dialog._seed_ready
        assert dialog.faction_edit.text() == "SYNTHETIC faction é Ω"
        assert dialog.commander_observation.text() == f"Nom de commandant reconnu : {NAME}"
    dialog._back()
    dialog._back()
    dialog._back()
    assert dialog.stack.currentIndex() == dialog.GAME
    cursor = dialog.data_value.textCursor()
    cursor.select(QTextCursor.SelectionType.Document)
    dialog.data_value.setTextCursor(cursor)
    dialog.data_value.copy()
    assert QApplication.clipboard().text() == str(dialog.settings.data_dir)
    assert dialog.data_value.isReadOnly() and dialog.data_value.focusPolicy() == Qt.FocusPolicy.NoFocus
    assert dialog.data_value.tabChangesFocus() and dialog.data_value.accessibleName() == "Données"
    QTest.keyClicks(dialog.data_value, "must-not-write")
    assert dialog.data_value.toPlainText() == str(dialog.settings.data_dir)
