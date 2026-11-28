# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""A new deposit may share its parent's number and commodity without overwriting either existing row."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from emerit import i18n, terms
from emerit.config import Settings
from emerit.storage import db, repo, schema
from tests.conftest import ensure_windows_fonts

ADDRESS, BODY = 4242, "Synthetic 3"
STAMP = "2026-10-07T12:00:00Z"


@pytest.fixture(params=[("fr", "light"), ("en", "light"), ("fr", "dark"), ("en", "dark")])
def survey(settings: Settings, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtGui import QColor, QFont, QPalette
    from PySide6.QtWidgets import QApplication, QMainWindow

    from emerit.app.engine import AppEngine
    from emerit.app.ground_qt import GroundPanel

    language, mode = request.param
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    assert app.platformName() == "offscreen"
    old_font, old_palette = app.font(), app.palette()
    if os.name == "nt":
        ensure_windows_fonts()
        app.setFont(QFont("Segoe UI", 9))
    palette = QPalette(old_palette)
    background, foreground = ("#202124", "#e6e8eb") if mode == "dark" else ("#f6f7f9", "#1b1f24")
    for role in (QPalette.ColorRole.Window, QPalette.ColorRole.Base, QPalette.ColorRole.Button):
        palette.setColor(role, QColor(background))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        palette.setColor(role, QColor(foreground))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor("#2b313a" if mode == "dark" else "#ffffff"))
    app.setPalette(palette)
    i18n.install(language)
    terms.install(language)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(settings.db_path)
    schema.initialize(conn)
    conn.execute("BEGIN IMMEDIATE")
    repo.upsert_body(conn, ADDRESS, "Synthetic", 3, BODY, "Rocky body", "rocky", True, 1200, 0.12, STAMP, "journal")
    repo.upsert_body_mining_locations(conn, ADDRESS, "Synthetic", 3, BODY, 19, STAMP, "journal")
    parent = repo.save_ground_spot(conn, None, ADDRESS, BODY, 17, 1.0, 2.0, "[]", "skip", "parent untouched", STAMP)
    repo.save_ground_spot(conn, None, ADDRESS, BODY, 18, 3.0, 4.0, "[]", None, "another location", STAMP)
    first = repo.save_ground_deposit(conn, None, ADDRESS, BODY, parent, 1.001, 2.001, "iridium", None, "first", STAMP)
    conn.commit()
    conn.close()
    engine = AppEngine(
        settings, enable_journal=False, enable_eddn=False, clock=lambda: datetime(2026, 10, 7, 12, tzinfo=UTC)
    )
    main = QMainWindow()
    main.engine = engine
    main._request_view = lambda name, build, apply: apply(build())
    panel = GroundPanel(main, lambda name: name)
    main.setCentralWidget(panel)
    main.resize(944, 750)
    main.show()
    panel.show_system(ADDRESS, "Synthetic")
    panel._open_form()  # These tests exercise visible entry fields; the initial empty section now starts folded.
    panel.timer.stop()
    app.processEvents()
    try:
        yield main, panel, parent, first, language, mode
    finally:
        panel.timer.stop()
        main.close()
        engine.stop()
        app.processEvents()
        main.deleteLater()
        QCoreApplication.sendPostedEvents(main, QEvent.Type.DeferredDelete)
        app.processEvents()
        i18n.install("fr")
        terms.install("fr")
        app.setFont(old_font)
        app.setPalette(old_palette)


def _rows(main: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    conn = db.connect_readonly(main.engine.settings.db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM source_requests").fetchone()[0] == 0
        return [dict(row) for row in repo.ground_spots(conn, ADDRESS)], [
            dict(row) for row in repo.ground_deposits(conn, ADDRESS)
        ]
    finally:
        conn.close()


def _draft(panel: Any) -> tuple[Any, ...]:
    return (
        panel.coordinates.text(),
        panel.commodity.currentText(),
        panel.state.currentData(),
        panel.note.text(),
        list(panel.deposits),
    )


def test_same_number_adds_second_iridium_with_click_or_keyboard(survey: Any, tmp_path: Path) -> None:
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from emerit.app.ground_qt import ADD_DEPOSIT_WORDS, EXISTING_LOCATION_WORDS, NEW_DEPOSIT_WORDS

    main, panel, parent, first, language, mode = survey
    before_parents, before_children = _rows(main)
    panel.number.setValue(17)
    panel.coordinates.setText("1.0200 / 2.0300")
    panel.commodity.setEditText("Iridium")
    panel.state.setCurrentIndex(panel.state.findData("exhausted"))
    panel.note.setText("second deposit")
    assert panel.title.text() == i18n.tr(NEW_DEPOSIT_WORDS).format(17)
    assert panel.save_button.text() == i18n.tr(ADD_DEPOSIT_WORDS)
    assert panel.existing_location_hint.text() == i18n.tr(EXISTING_LOCATION_WORDS).format(17)
    assert not panel.number_pair.isHidden()
    assert panel.new_deposit_button.isVisible()  # The unified row/position action stays outside the folded fields.
    for width in (1920, 1520, 944):
        main.resize(width, 750)
        QApplication.processEvents()
        for widget in (panel.number, panel.coordinates, panel.commodity, panel.note, panel.save_button):
            if panel.form_scroll.widget().isAncestorOf(widget):
                panel.form_scroll.ensureWidgetVisible(widget)
                QApplication.processEvents()
                QApplication.processEvents()
                visible = widget.mapTo(panel.form_scroll.viewport(), QPoint(0, 0))
                assert visible.y() >= 0 and visible.y() + widget.height() <= panel.form_scroll.viewport().height()
            point = widget.mapTo(panel, QPoint(0, 0))
            assert point.x() >= 0 and point.x() + widget.width() <= panel.width()
            assert point.y() >= 0 and point.y() + widget.height() <= panel.height()
        assert main.grab().save(str(tmp_path / f"same-location-{language}-{mode}-{width}.png"))
    if language == "fr":
        QTest.mouseClick(panel.save_button, Qt.MouseButton.LeftButton)
    else:
        panel.commodity.setFocus()
        QTest.keyClick(panel.commodity.lineEdit(), Qt.Key.Key_Return)
    assert main.engine.flush_writes(10)
    after_parents, after_children = _rows(main)
    assert after_parents == before_parents
    assert next(child for child in after_children if child["id"] == first) == before_children[0]
    assert len(after_children) == 2
    added = next(child for child in after_children if child["id"] != first)
    assert (
        added["spot_id"],
        added["commodity"],
        added["latitude"],
        added["longitude"],
        added["state"],
        added["note"],
    ) == (
        parent,
        "iridium",
        1.02,
        2.03,
        "exhausted",
        "second deposit",
    )
    panel._apply(main.engine.ground_view(ADDRESS))
    children = next(entry for entry in panel.rows if entry.get("number") == 17)["children"]
    assert [(child["letter"], child["commodity"]) for child in children] == [("A", "iridium"), ("B", "iridium")]


def test_changing_number_preserves_every_draft_field_and_ore_list(survey: Any) -> None:
    main, panel, *_ = survey
    before = _rows(main)
    panel.coordinates.setText("1.0200 / 2.0300")
    panel.commodity.setEditText("Iridium")
    panel.add_deposit()
    panel.commodity.setEditText("Monazite")
    panel.state.setCurrentIndex(panel.state.findData("exhausted"))
    panel.note.setText("keep this draft")
    draft = _draft(panel)
    panel.number.setValue(17)
    assert _draft(panel) == draft and panel.existing_location_hint.isVisible()
    panel.save()
    assert _draft(panel) == draft and panel.ore_validation.isVisible() and not panel.message.text()
    assert _rows(main) == before
    panel.number.setValue(19)
    assert _draft(panel) == draft and panel.existing_location_hint.isHidden()
    assert panel.add_button.isVisible() and panel.deposits_label.isVisible()
    panel.number.setValue(17)
    panel.commodity.setEditText("")
    panel.save()
    assert main.engine.flush_writes(10)
    assert len(_rows(main)[1]) == 2


def test_invalid_coordinates_are_preserved_until_corrected(survey: Any) -> None:
    main, panel, *_ = survey
    before = _rows(main)
    panel.number.setValue(17)
    panel.coordinates.setText("bad coordinates")
    panel.commodity.setEditText("Iridium")
    panel.note.setText("keep note")
    panel.state.setCurrentIndex(panel.state.findData("exhausted"))
    draft = _draft(panel)
    panel.save()
    assert _draft(panel) == draft and _rows(main) == before
    panel.coordinates.setText("1.04 / 2.05")
    panel.save()
    assert main.engine.flush_writes(10)
    children = _rows(main)[1]
    assert len(children) == 2 and children[-1]["note"] == "keep note" and children[-1]["state"] == "exhausted"


def test_editing_a_different_parent_still_refuses_number_collision(survey: Any) -> None:
    main, panel, *_ = survey
    row = next(index for index, (entry, child) in enumerate(panel.lines) if entry.get("number") == 18 and child is None)
    panel._edit_row(row, 0)
    assert panel.editing is not None
    before = _rows(main)
    panel.number.setValue(17)
    panel.note.setText("unsaved edit")
    draft = _draft(panel)
    panel.save()
    assert panel.number_validation.isVisible() and _draft(panel) == draft and _rows(main) == before
    assert panel.existing_location_hint.isHidden()


def test_here_keeps_the_existing_target_number(survey: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from emerit.journal.status import SurfaceStatus

    main, panel, *_ = survey
    status = SurfaceStatus(
        STAMP,
        BODY,
        1.02,
        2.03,
        0.0,
        0.0,
        551_352.5,
        "srv",
        destination="Planetary Mining Location (17)",
    )
    monkeypatch.setattr(main.engine, "surface_status", lambda: status)
    panel.take_here()
    assert panel.number.value() == 17 and panel.existing_location_hint.isVisible()
