# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Rig estimates remain conditional and can be corrected, undone and renewed from the keyboard."""

from __future__ import annotations

import html
from typing import Any

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import ground, i18n
from emerit.app import ground_qt, guide_qt, present
from emerit.app.engine import AppEngine
from emerit.app.qt import MainWindow
from emerit.storage import db, repo, schema
from tests.test_ground_facet import NUMBER, _open, _sortie, _status, _survey, _written
from tests.test_ground_survey import BODY, CENTER, RADIUS, SYSTEM, _at, _offset, _stamp


@pytest.fixture(params=["fr", "en"])
def recovery_window(settings, request) -> Any:
    """Create only an offscreen window with a fixed clock and synthetic data."""
    app = QApplication.instance() or QApplication([])
    i18n.install(request.param)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(settings.db_path)
    schema.initialize(conn)
    conn.close()
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: _at(14, 30))
    engine._job_role_context()
    assert engine.role_snapshot() is not None
    main = MainWindow(engine, settings)
    main.timer.stop()
    main.resize(944, 900)
    main.show()
    try:
        yield main
    finally:
        main.timer.stop()
        main.stop_views()
        engine.unsubscribe(main.listener)
        main.quitting = True
        main.close()
        main.coalesce.stop()
        main.guide.timer.stop()
        main.guide.close_mini()
        if main.guide.mini is not None:
            main.guide.mini.deleteLater()
        engine.stop()
        main.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        i18n.install("fr")


def _start(window: Any) -> Any:
    _survey(window)
    _sortie(window)
    panel = _open(window, _status(_offset(CENTER, -2700.0, 0.0)))
    five = next(row for row in range(panel.table.rowCount()) if panel.table.item(row, NUMBER).text() == "5")
    panel._cell_clicked(five, ground_qt.GO_COLUMN)
    window.guide.tick()
    QApplication.processEvents()
    return panel


def _press(button: Any) -> None:
    QTest.qWait(450)  # let the window's bounded event coalescer finish before moving keyboard focus
    assert button.isVisible() and button.isEnabled()
    button.window().activateWindow()
    QApplication.processEvents()
    button.setFocus(Qt.FocusReason.TabFocusReason)
    assert button.hasFocus()
    QTest.keyClick(button, Qt.Key.Key_Space)


def _sample_count(window: Any) -> int:
    conn = db.connect_readonly(window.engine.settings.db_path)
    try:
        return int(conn.execute("SELECT count(*) FROM ground_samples").fetchone()[0])
    finally:
        conn.close()


def test_recovery_and_undo_are_visible_keyboard_actions_on_both_surfaces(recovery_window) -> None:
    window = recovery_window
    panel = _start(window)
    count = _sample_count(window)
    assert window.width() == 944
    assert panel.rigs_recovered.text() == i18n.tr(guide_qt.RIGS_RECOVERED_WORDS)
    assert panel.rigs_recovered.width() >= panel.rigs_recovered.sizeHint().width()
    assert not window.guide.mini.rigs.is_elided()
    assert window.guide.bar.rigs.text() == window.guide.mini.rigs.text()
    _press(panel.rigs_recovered)
    _written(window)
    assert window.engine.rigs_recovered() and window.engine.rig_range() is None
    assert panel.rigs_recovered.text() == i18n.interface().pgettext("défaire", "Annuler")
    assert i18n.tr(guide_qt.RIGS_RECOVERED_STATUS) in html.unescape(panel.live.text())
    assert window.guide.bar.rigs.isHidden() and window.guide.mini.rigs.isHidden()
    assert _sample_count(window) == count

    # The Here banner exposes the same inverse action after the committed change.
    window.tabs.setCurrentWidget(window.here)
    window.here.guide_address = SYSTEM
    window.here.here_banner_frame.show()
    window.here._show_rigs(None)
    QApplication.processEvents()
    assert window.here.rigs_recovered.text() == i18n.interface().pgettext("défaire", "Annuler")
    assert window.here.verdict_rigs.text() == i18n.tr(guide_qt.RIGS_RECOVERED_STATUS)
    _press(window.here.rigs_recovered)
    _written(window)
    assert not window.engine.rigs_recovered() and window.engine.rig_range() is not None
    assert window.here.rigs_recovered.text() == i18n.tr(guide_qt.RIGS_RECOVERED_WORDS)
    assert not window.guide.mini.rigs.isHidden() and not window.guide.mini.rigs.is_elided()
    assert _sample_count(window) == count

    _press(window.here.rigs_recovered)
    _written(window)
    assert window.engine.rigs_recovered()
    # A new harvest restores only the newly located rig, without deleting any old harvest.
    conn = db.connect(window.engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.insert_ground_sample(
            conn, _stamp(_at(14, 31)), "harvest", SYSTEM, BODY, *CENTER, 0.0, 90.0, RADIUS, "srv", "iridium", 11
        )
        conn.commit()
    finally:
        conn.close()
    window.engine.clock = lambda: _at(14, 32)
    window.engine._rigs = None
    window.guide.tick()
    window.here._refresh_rigs()
    assert not window.engine.rigs_recovered()
    assert window.here.rigs_recovered.text() == i18n.tr(guide_qt.RIGS_RECOVERED_WORDS)
    assert window.engine.rig_range().rigs == 1 and _sample_count(window) == count + 1


@pytest.mark.parametrize("language", ["fr", "en"])
def test_rig_warnings_are_conditional_and_stop_directing_a_return_beyond_range(language) -> None:
    i18n.install(language)
    try:
        alert = present.rig_range_line(ground.RigRange(2, 4300, "alert", 4500, 3500, 4200))
        beyond = present.rig_range_line(ground.RigRange(2, 4700, "alert", 4500, 3500, 4200))
        assert alert is not None and beyond is not None
        assert ("Si elle est encore posée" if language == "fr" else "If still deployed") in alert["text"]
        assert ("si posée" if language == "fr" else "if deployed") in alert["short"]
        for text in (beyond["text"], beyond["short"]):
            assert "reviens" not in text and "head back" not in text
            assert (
                "hors de portée"
                if language == "fr" and text == beyond["text"]
                else "hors portée"
                if language == "fr"
                else "out of range"
            ) in text
        assert beyond["tone"] == "danger"
    finally:
        i18n.install("fr")


def test_all_rig_levels_fit_the_mini_compass(recovery_window) -> None:
    window = recovery_window
    _start(window)
    mini = window.guide.mini
    assert mini is not None
    for distance, level in ((1200, None), (3800, "warn"), (4300, "alert"), (4500, "alert"), (4700, "alert")):
        line = present.rig_range_line(ground.RigRange(2, distance, level, 4500, 3500, 4200))
        mini._show_rigs(line)
        QApplication.processEvents()
        assert not mini.rigs.is_elided(), line
        assert mini.width() == 240
