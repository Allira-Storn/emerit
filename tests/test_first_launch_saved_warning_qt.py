# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""A received squadron warning remains visible without repeating the saved lot."""

from __future__ import annotations

from dataclasses import replace

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from emerit import i18n  # noqa: E402
from emerit.app import first_launch  # noqa: E402
from tests.test_first_launch_flow_qt import dialog_for, drain, finish_ready_here  # noqa: E402


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("exit_action", ["start", "escape", "close"])
def test_saved_warning_is_acknowledged_without_another_write(settings, monkeypatch, language, exit_action):
    app = QApplication.instance() or QApplication([])
    settings = replace(settings, seed_url="")
    writes = []

    def saved(*args, **kwargs):
        writes.append(kwargs)
        return first_launch.InitialSaveResult(
            "saved",
            "confirmed",
            "not_needed",
            True,
            None,
            ("2026-10-20T10:00:00Z", "SYNTHETIC <b>station</b>"),
        )

    monkeypatch.setattr(first_launch, "save_initial_choices", saved)
    i18n.install(language)
    session, dialog = dialog_for(settings)
    try:
        dialog.show()
        dialog._next()
        assert dialog.stack.currentIndex() == dialog.ACTIVITIES and not dialog._seed_checked
        dialog._next()
        drain(app, dialog)
        dialog._save()
        drain(app, dialog)
        assert dialog.isVisible() and dialog._saved_pending and not dialog._fatal
        assert session.outcome is None and len(writes) == 1
        assert dialog.start_button.isEnabled() and not dialog.start_button.isHidden()
        assert dialog.later_button.isHidden() and dialog.back_button.isHidden()
        assert not dialog.power_box.isEnabled() and not dialog.faction_edit.isEnabled()
        assert not dialog.language_box.isEnabled()
        dialog._choose_language(dialog.language_box.findData("en" if language == "fr" else "fr"))
        assert i18n.current() == language and dialog._language_choice is None and len(writes) == 1
        assert "SYNTHETIC <b>station</b>" in dialog.status.text()
        assert ("20/10 10:00:00 UTC" if language == "fr" else "20 Oct 10:00:00 UTC") in dialog.status.text()
        expected = "Tes choix sont enregistrés." if language == "fr" else "Your choices have been saved."
        assert dialog.status.text().startswith(expected)
        if exit_action == "start":
            QTest.mouseClick(dialog.start_button, Qt.MouseButton.LeftButton)
            finish_ready_here(dialog, session)
        elif exit_action == "escape":
            QTest.keyClick(dialog, Qt.Key.Key_Escape)
        else:
            dialog.close()
        app.processEvents()
        assert session.outcome.kind == "saved" and not dialog.isVisible() and len(writes) == 1
    finally:
        session.close()
        dialog.deleteLater()
        i18n.install("fr")
