# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Premier lancement sans `.env` (décision D163) : l'accueil confirme la puissance lue dans les journaux, prend la
faction de l'escadron, et ne revient plus une fois passé."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from emerit import __version__
from emerit.config import Settings
from tests.conftest import write_journal


def _ev(stamp: str, event: str, **fields: Any) -> dict[str, Any]:
    return {"timestamp": f"2026-09-20T{stamp}Z", "event": event, **fields}


def test_the_welcome_dialog_confirms_the_detected_power_and_takes_the_faction(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtWidgets import QApplication

    from emerit.app import welcome_qt
    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    write_journal(
        settings.journal_dir,
        "Journal.2026-09-20T100000.01.log",
        [
            _ev("10:00:00", "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="r1"),
            _ev("10:00:05", "LoadGame", Commander="Secret", FID="F1", Ship="Anaconda", Credits=1, Loan=0),
            _ev("10:00:06", "Powerplay", Power="Aisling Duval", Rank=10, Merits=1, TimePledged=1),
        ],
    )
    bare = replace(settings, power="", reference_system="")  # ni `.env` ni choix mémorisé
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(bare, enable_journal=False, enable_eddn=False)
    engine.start()
    window = MainWindow(engine, bare)
    try:
        assert engine.power == "Aisling Duval" and engine.reference_system == "Cubeo"  # lus et déduits au démarrage
        assert welcome_qt.should_welcome(engine)
        found, text = welcome_qt.journal_status(engine)
        assert found and "1 journaux" in text
        dialog = welcome_qt.WelcomeDialog(engine, window)
        assert dialog.power_box.currentData() == "Aisling Duval" and dialog.faction_edit.text() == ""
        dialog.power_box.setCurrentIndex(dialog.power_box.findData("Zemina Torval"))
        dialog.faction_edit.setText("M.A. Faction Corp.")
        dialog.accept()
        assert engine.power == "Zemina Torval" and engine.squadron()["faction"] == "M.A. Faction Corp."
        assert engine.ui_state(welcome_qt.WELCOMED_KEY) == __version__
        assert not welcome_qt.should_welcome(engine)
        # la fenêtre suit : « Ce que j'évalue » des Destinations et réglages de l'escadron
        monkeypatch.setattr(welcome_qt.WelcomeDialog, "exec", lambda self: 1)
        window.welcome()
        assert "Pour Zemina Torval · " in window.profile_summary.text()
        assert window.squadron_faction.text() == "M.A. Faction Corp."
        window.open_profile_editor()
        assert window.profile_editor.power_box.currentText() == "Zemina Torval"
        window.profile_editor.hide()
        # sans puissance choisie, « Commencer » reste inactif
        blank = welcome_qt.WelcomeDialog(engine, window)
        blank.power_box.setCurrentIndex(0)
        assert not blank.buttons.button(blank.buttons.StandardButton.Ok).isEnabled()
    finally:
        window.timer.stop()
        engine.unsubscribe(window.listener)
        window.close()
        engine.stop()
        app.processEvents()


def test_the_seed_dialog_cancels_cleanly_and_remembers_a_plain_decline(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D169 : Échap pendant le téléchargement l'arrête avant tout échange de base et ne compte pas comme un refus ;
    « Sans » sans tentative est mémorisé, et le seed n'est plus proposé."""
    import time

    from PySide6.QtWidgets import QApplication, QDialog

    from emerit import seed
    from emerit.app import welcome_qt

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    seeded = replace(settings, seed_url="https://allira.space/emerit/seed/seed.json")
    steps: list[int] = []

    def slow_fetch(_settings, _url, *, progress=None, force=False, automatic_offer=False):  # noqa: ANN001
        assert force is True and automatic_offer is True
        for done in range(1, 500):
            steps.append(done)
            progress("download", done * 1000, 500_000)  # lève une fois annulé
            time.sleep(0.005)
        raise AssertionError("le téléchargement aurait dû être annulé")

    monkeypatch.setattr(seed, "fetch", slow_fetch)
    dialog = welcome_qt.SeedDialog(seeded)
    dialog.start()
    deadline = time.monotonic() + 5
    while len(steps) < 3 and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    dialog.reject()  # Échap, la croix ou « Sans » pendant le téléchargement
    assert dialog.cancelled and dialog.isVisible() is False or dialog.result() != QDialog.DialogCode.Rejected
    deadline = time.monotonic() + 5
    while dialog._thread is not None and dialog._thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert dialog._thread is not None and not dialog._thread.is_alive() and "annulé" in (dialog.error or "")
    dialog._poll()
    assert dialog.result() == QDialog.DialogCode.Rejected
    assert not seeded.db_path.exists() and seed.offer_wanted(seeded.db_path)  # rien d'échangé, proposé de nouveau
    # « Sans » d'emblée : mémorisé ; l'offre ne revient pas
    monkeypatch.setattr(welcome_qt.SeedDialog, "exec", lambda self: QDialog.DialogCode.Rejected)
    assert welcome_qt.offer_seed(seeded) is False
    assert not seed.offer_wanted(seeded.db_path)
    assert welcome_qt.offer_seed(seeded) is False  # sans même ouvrir la boîte


def test_without_journals_the_dialog_asks_for_everything(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtWidgets import QApplication

    from emerit.app import welcome_qt
    from emerit.app.engine import AppEngine

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    bare = replace(settings, power="", reference_system="", journal_dir=settings.journal_dir / "absent")
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(bare, enable_journal=False, enable_eddn=False)
    engine.start()
    try:
        assert engine.power == "" and engine.reference_system == ""
        found, text = welcome_qt.journal_status(engine)
        assert not found and "introuvable" in text
        dialog = welcome_qt.WelcomeDialog(engine)
        assert dialog.power_box.currentData() == ""
        assert not dialog.buttons.button(dialog.buttons.StandardButton.Ok).isEnabled()
        dialog.power_box.setCurrentIndex(dialog.power_box.findData("Edmund Mahon"))
        assert dialog.buttons.button(dialog.buttons.StandardButton.Ok).isEnabled()
        dialog.accept()
        assert engine.power == "Edmund Mahon" and engine.reference_system == "Gateway"
    finally:
        engine.stop()
        app.processEvents()
