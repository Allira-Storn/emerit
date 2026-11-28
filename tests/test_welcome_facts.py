# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Welcome receives one owned status and describes the real initial selection."""

from __future__ import annotations

import copy
import threading
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)
POWER = "Aisling Duval"
OTHER_POWER = "Zemina Torval"
MODES = [
    (True, None, "Lecture activée pour cette session", "Journal reading enabled for this session"),
    (False, "off", "Lecture désactivée pour cette session", "Journal reading disabled for this session"),
    (False, "missing", "Dossier des journaux introuvable", "Journal folder not found"),
    (
        False,
        "other",
        "Un autre Emerit collecte déjà : cette fenêtre ne lit pas les journaux",
        "Another Emerit is already collecting: this window does not read journals",
    ),
    (False, "unclassified", "État de lecture inconnu", "Journal reading status unknown"),
]


class FactsEngine:
    def __init__(self, settings):
        self.settings = settings
        self.rules = SimpleNamespace(headquarters={POWER: None, OTHER_POWER: None})
        self.stop_event = threading.Event()
        self.raw = {"reading": True, "why": None, "path": str(settings.journal_dir)}
        self.calls = 0
        self.on_read = None
        self.receiver = None
        self.writes = []
        self.squad = {"name": "SYNTHETIC", "faction": "ORIGINAL"}

    @property
    def power(self):
        return self.settings.power

    def journal_status(self):
        self.calls += 1
        if self.on_read is not None:
            self.on_read()
        if isinstance(self.raw, Exception):
            raise self.raw
        return self.raw

    def health(self):
        raise AssertionError("Welcome's status does not request health")

    def squadron(self):
        return dict(self.squad)

    def set_power(self, value):
        self.writes.append(("power", value))
        self.settings = replace(self.settings, power=value)

    def set_squadron(self, value):
        self.writes.append(("squadron", value))
        self.squad = dict(value)

    def set_ui_state(self, key, value):
        self.writes.append(("ui", key, value))


@pytest.fixture
def application(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from emerit import i18n
    from emerit.app import welcome_qt

    def forbidden(*_args, **_kwargs):
        raise AssertionError("The legacy journal scan is not a Welcome UI status")

    monkeypatch.setattr(welcome_qt, "journal_status", forbidden)
    previous = i18n.current()
    app = QApplication.instance() or QApplication([])
    try:
        yield app
    finally:
        i18n.install(previous)
        app.processEvents()


@pytest.fixture
def receive(application):
    from PySide6.QtCore import QCoreApplication, QEvent

    from emerit.app import welcome_qt

    dialogs = []

    class OwnedWelcome(welcome_qt.WelcomeDialog):
        def __setattr__(self, name, value):
            super().__setattr__(name, value)
            if name == "engine" and isinstance(value, FactsEngine):
                value.receiver = self

    def create(engine):
        dialog = OwnedWelcome(engine)
        dialogs.append(dialog)
        return dialog

    try:
        yield create
    finally:
        for dialog in reversed(dialogs):
            dialog.close()
            dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        application.processEvents()


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize(("reading", "why", "french", "english"), MODES)
def test_one_admitted_envelope_projects_the_existing_whole_status(
    settings, receive, monkeypatch, language, reading, why, french, english
):
    from emerit import i18n
    from emerit.app import frame_view

    i18n.install(language)
    engine = FactsEngine(replace(settings, power=POWER))
    engine.raw.update(reading=reading, why=why, private="SYNTHETIC_PRIVATE", last_journal_at="HISTORICAL")
    original, envelopes = frame_view.journal_details_view, []
    raw = copy.deepcopy(engine.raw)

    def project(value):
        envelopes.append(copy.deepcopy(value))
        return original(value)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("The new Welcome status must not traverse a directory")

    monkeypatch.setattr(frame_view, "journal_details_view", project)
    monkeypatch.setattr(Path, "glob", forbidden)
    monkeypatch.setattr(Path, "iterdir", forbidden)
    dialog = receive(engine)
    assert engine.calls == 1 and engine.raw == raw
    assert envelopes == [{"journal": {"reading": reading, "why": why, "path": str(settings.journal_dir)}}]
    assert dialog.journal_status_label.text() == (french if language == "fr" else english)
    assert dialog.journal_status_label.styleSheet() == ""


@pytest.mark.parametrize(
    ("raw", "include_path"),
    [
        (None, False),
        ([], False),
        ({"reading": 1, "why": None}, True),
        ({"reading": 0, "why": "off"}, True),
        ({"reading": "true", "why": None}, True),
        ({"reading": True}, True),
        ({"reading": True, "why": "off"}, True),
        ({"reading": False, "why": None}, True),
        ({"reading": False, "why": 1}, True),
        ({"why": None}, True),
        ({"reading": True, "why": None}, False),
        ({"reading": True, "why": None, "path": None}, False),
        ({"reading": True, "why": None, "path": 7}, False),
        ({"reading": True, "why": None, "path": "FOREIGN"}, False),
        (RuntimeError("SYNTHETIC_PRIVATE_FAILURE"), False),
    ],
)
def test_unqualified_raw_facts_remain_unknown_without_exception_text(settings, receive, caplog, raw, include_path):
    engine = FactsEngine(settings)
    engine.raw = copy.deepcopy(raw)
    if include_path:
        engine.raw["path"] = str(settings.journal_dir)
    dialog = receive(engine)
    assert engine.calls == 1 and dialog.journal_status_label.text() == "État de lecture inconnu"
    assert caplog.records == []


@pytest.mark.parametrize("mutation", ["owner", "settings", "path", "stop"])
def test_a_changed_caller_context_cannot_admit_the_returned_status(settings, receive, mutation):
    engine = FactsEngine(settings)

    def change():
        if mutation == "owner":
            engine.receiver.engine = FactsEngine(settings)
        elif mutation == "settings":
            engine.settings = replace(settings)
        elif mutation == "path":
            engine.settings = replace(settings, journal_dir=settings.journal_dir / "FOREIGN")
        else:
            engine.stop_event.set()

    engine.on_read = change
    dialog = receive(engine)
    assert engine.calls == 1 and dialog.journal_status_label.text() == "État de lecture inconnu"


def test_an_already_stopped_owner_is_not_queried(settings, receive):
    engine = FactsEngine(settings)
    engine.stop_event.set()
    dialog = receive(engine)
    assert engine.calls == 0 and dialog.journal_status_label.text() == "État de lecture inconnu"


@pytest.mark.parametrize("language", ["fr", "en"])
def test_the_long_data_path_stays_plain_read_only_and_outside_the_tab_chain(settings, receive, application, language):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QTextOption
    from PySide6.QtTest import QTest

    from emerit import i18n

    i18n.install(language)
    whole_path = Path("D:/SYNTHETIC") / ("Long opaque <&é> segment" * 18) / "data &é"
    engine = FactsEngine(replace(settings, power=POWER, data_dir=whole_path))
    dialog = receive(engine)
    dialog.resize(640, 600)
    dialog.show()
    for _ in range(4):
        application.processEvents()
    value = dialog.data_value
    assert value.toPlainText() == str(whole_path)
    assert value.isReadOnly() and value.focusPolicy() == Qt.FocusPolicy.NoFocus and value.tabChangesFocus()
    assert value.wordWrapMode() == QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere
    assert value.accessibleName() == ("Données" if language == "fr" else "Data")
    assert value.document().size().height() <= value.viewport().height() + 2
    assert value.horizontalScrollBar().maximum() == value.verticalScrollBar().maximum() == 0
    value.selectAll()
    value.copy()
    assert application.clipboard().text() == str(whole_path)
    QTest.keyClicks(value, "must not be written")
    assert value.toPlainText() == str(whole_path) and engine.settings.data_dir == whole_path
    assert engine.writes == []


@pytest.mark.parametrize("power", [POWER, "", None, "SYNTHETIC_POWER_NOT_IN_OPTIONS"])
def test_the_hint_describes_the_real_initial_combo_instead_of_engine_truthiness(settings, receive, power):
    from PySide6.QtWidgets import QDialogButtonBox

    engine = FactsEngine(replace(settings, power=power))
    dialog = receive(engine)
    selected = POWER if power == POWER else ""
    assert dialog.power_box.currentData() == selected
    assert dialog.power_hint_label.text() == (
        f"Puissance présélectionnée : {POWER}" if selected else "Aucune puissance présélectionnée : choisis-la"
    )
    assert dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled() is bool(selected)
    before = dialog.power_hint_label.text()
    dialog.power_box.setCurrentIndex(dialog.power_box.findData(OTHER_POWER))
    assert dialog.power_hint_label.text() == before and engine.writes == []


@pytest.mark.parametrize("accept", [False, True])
def test_the_existing_commands_keep_their_exact_write_boundary(settings, receive, accept):
    from PySide6.QtWidgets import QDialogButtonBox

    from emerit import __version__
    from emerit.app import welcome_qt

    engine = FactsEngine(replace(settings, power=POWER))
    dialog = receive(engine)
    dialog.power_box.setCurrentIndex(dialog.power_box.findData(OTHER_POWER))
    dialog.faction_edit.setText("  SYNTHETIC_FACTION  ")
    button = QDialogButtonBox.StandardButton.Ok if accept else QDialogButtonBox.StandardButton.Cancel
    dialog.buttons.button(button).click()
    assert engine.writes == (
        [
            ("power", OTHER_POWER),
            ("squadron", {"name": "SYNTHETIC", "faction": "SYNTHETIC_FACTION"}),
            ("ui", welcome_qt.WELCOMED_KEY, __version__),
        ]
        if accept
        else []
    )


@pytest.mark.parametrize("source", ["settings", "meta"])
def test_real_engine_configuration_and_saved_choice_are_not_called_journal_detection(
    application, settings, monkeypatch, source
):
    from emerit.app import welcome_qt
    from emerit.app.engine import AppEngine
    from emerit.storage import db, repo, schema

    monkeypatch.setattr(repo, "now_iso", lambda: "2026-09-14T20:00:00Z")
    quiet = replace(
        settings,
        power=POWER if source == "settings" else OTHER_POWER,
        jobs_enabled=False,
        offline_mode=True,
        update_check=False,
    )
    if source == "meta":
        conn = db.connect(quiet.db_path)
        try:
            schema.initialize(conn)
            conn.execute("BEGIN IMMEDIATE")
            repo.set_meta(conn, "ui:power", POWER)
            conn.execute("COMMIT")
        finally:
            conn.close()
    engine = AppEngine(quiet, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    dialog = None
    try:
        engine.start()
        dialog = welcome_qt.WelcomeDialog(engine)
        assert engine.power == POWER and dialog.power_box.currentData() == POWER
        assert dialog.power_hint_label.text() == f"Puissance présélectionnée : {POWER}"
    finally:
        if dialog is not None:
            dialog.close()
            dialog.deleteLater()
        engine.stop()
        application.processEvents()
