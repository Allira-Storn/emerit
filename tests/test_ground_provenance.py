# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Recorded ores remain observations; local counters and details never change their sources."""

from __future__ import annotations

import html
from copy import deepcopy
from dataclasses import replace
from typing import Any

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import guide, i18n, sheet, terms
from emerit.app import ground_qt
from emerit.storage import db, repo
from tests.test_ground_facet import (
    CENTER,
    RULES,
    SYSTEM,
    SYSTEM_NAME,
    _location_row,
    _offset,
    _open,
    _sortie,
    _status,
    _survey,
)
from tests.test_ground_facet import window as window  # noqa: F401


@pytest.fixture(autouse=True)
def languages() -> Any:
    i18n.install("fr")
    terms.install("fr")
    yield
    i18n.install("fr")
    terms.install("fr")


def planetary(evidence: dict[str, Any], retained: dict[str, Any] | None = None, ore: str = "iridium") -> dict[str, Any]:
    return next(
        fact for fact in sheet._presence(evidence, RULES, "Synthetic", retained)[ore] if fact["kind"] == "planetary"
    )


@pytest.mark.parametrize("klass", [None, "synthetic-incompatible", "rocky"])
@pytest.mark.parametrize("source", ["noted", "refined"])
def test_observations_survive_missing_or_incompatible_body_classes(klass: str | None, source: str) -> None:
    body = {
        "name": "Synthetic 1",
        "class": klass,
        "mining_locations": 0,
        "noted": ["iridium"] if source == "noted" else [],
        "refined": {"iridium": 7} if source == "refined" else {},
    }
    evidence = {"bodies": [body]}
    before = deepcopy(evidence)
    fact = planetary(evidence)
    assert evidence == before
    assert fact["classes"] == (["rocky"] if klass == "rocky" else [])
    if source == "noted":
        assert fact["noted"] == [{"name": "Synthetic 1"}] and fact["seen"] == []
    else:
        assert fact["seen"] == [{"name": "Synthetic 1", "tons": 7}] and not fact.get("noted")
    text = sheet._ground_text(fact, "Synthetic")
    assert "possible" not in text and "sur 1" in text


def test_refined_recorded_and_theoretical_bodies_remain_separate() -> None:
    bodies = [
        {"name": "Synthetic A", "class": None, "refined": {"iridium": 11}},
        {"name": "Synthetic B", "class": "synthetic-incompatible", "noted": ["iridium"]},
        {"name": "Synthetic C", "class": "rocky", "mining_locations": 19},
    ]
    retained = {"method": "planetary", "commodity": "iridium", "body": bodies[2]}
    fact = planetary({"bodies": bodies}, retained)
    assert fact["seen"] == [{"name": "Synthetic A", "tons": 11}]
    assert fact["noted"] == [{"name": "Synthetic B"}] and fact["site"]["noted"] is False
    text = sheet._ground_text(fact, "Synthetic")
    assert "11 t raffinées au Rhino sur A" in text and "minerai noté sur B" in text
    assert "possible au sol sur C" in text and "19 emplacements" in text


def test_recorded_selected_site_does_not_become_possible_or_invent_tonnes() -> None:
    body = {"name": "Synthetic 1", "class": "rocky", "mining_locations": 19, "noted": ["iridium"]}
    retained = {"method": "planetary", "commodity": "iridium", "body": body, "ground_noted": True}
    fact = planetary({"bodies": [body]}, retained)
    assert fact["site"]["noted"] is True and fact["seen"] == []
    assert "minerai noté sur 1" in sheet._ground_text(fact, "Synthetic")
    assert "possible" not in sheet._ground_text(fact, "Synthetic")


def test_a_recorded_ore_is_not_transferred_to_another_body_or_commodity() -> None:
    other = next(ore for ore in RULES.planetary if ore != "iridium")
    bodies = [{"name": "Synthetic A", "noted": ["iridium"]}, {"name": "Synthetic B", "noted": [other]}]
    assert planetary({"bodies": bodies})["noted"] == [{"name": "Synthetic A"}]
    assert planetary({"bodies": bodies}, ore=other)["noted"] == [{"name": "Synthetic B"}]


def test_zero_refined_tonnes_and_no_record_are_not_observation_evidence() -> None:
    presence = sheet._presence({"bodies": [{"name": "Synthetic A", "refined": {"iridium": 0}}]}, RULES, "Synthetic")
    assert "iridium" not in presence


@pytest.mark.parametrize("language", ["fr", "en"])
def test_presence_is_localised_with_a_singular_reported_location(language: str) -> None:
    i18n.install(language)
    terms.install(language)
    fact = {"seen": [], "site": {"name": "Synthetic 1", "class": "rocky", "locations": 1}}
    text = sheet._ground_text(fact, "Synthetic")
    assert ("1 emplacement)" if language == "fr" else "1 location)") in text
    if language == "en":
        assert "possible on the surface of 1" in text and "au sol" not in text


@pytest.fixture
def survey(window: Any) -> Any:  # noqa: F811
    _survey(window)
    window.timer.stop()
    window.engine.clock = lambda: guide.moment(_status(CENTER).at)
    return window, _open(window, _status(CENTER))


def counts(window: Any) -> dict[str, int]:
    conn = db.connect_readonly(window.engine.settings.db_path)
    try:
        return {
            name: conn.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
            for name in ("ground_spots", "ground_deposits", "ground_samples", "journal_events", "source_requests")
        }
    finally:
        conn.close()


@pytest.mark.parametrize("total", [None, 0, 1, 19])
def test_tab_counts_explain_notes_and_announcements_without_clamping(survey: Any, total: int | None) -> None:
    _window, panel = survey
    body = panel.data["bodies"][0]
    body["locations"] = total or 0
    if total is None:
        body.pop("signals")
    panel._show_bodies()
    text = panel.bodies.tabText(0)
    assert "2 notés" in text and "/" not in text
    if total is not None:
        assert f"{total} annoncé" in text and "Emplacements annoncés par le corps" in panel.bodies.tabToolTip(0)
    else:
        assert "annoncé" not in text and "Total annoncé inconnu" in panel.bodies.tabToolTip(0)


def test_other_bodies_counts_only_the_remaining_menu_choices(survey: Any) -> None:
    window, panel = survey
    conn = db.connect(window.engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        for identity in (80, 81):
            repo.upsert_body(
                conn,
                SYSTEM,
                SYSTEM_NAME,
                identity,
                f"{SYSTEM_NAME} {identity}",
                "Rocky body",
                "rocky",
                True,
                10.0,
                0.1,
                "2026-10-06T14:00:00Z",
                "journal",
            )
        conn.commit()
    finally:
        conn.close()
    panel._apply(window.engine.ground_view(SYSTEM))
    assert panel.other_bodies.text() == "Autres corps (2) ▾"
    panel.open_body(f"{SYSTEM_NAME} 80")
    assert panel.other_bodies.text() == "Autres corps (1) ▾"
    panel.open_body(f"{SYSTEM_NAME} 81")
    assert panel.other_bodies.text() == "Autres corps (0) ▾" and not panel.other_bodies.isVisible()


def test_expanding_the_possible_list_preserves_the_draft_route_and_sources(survey: Any) -> None:
    window, panel = survey
    panel.note.setText("Synthetic unsaved draft")
    before = counts(window)
    route = window.engine.route()
    collapsed = panel.summary.text()
    assert 'href="possible"' in collapsed and "autres\xa0▸" in html.unescape(collapsed)
    panel.summary.linkActivated.emit("possible")
    assert "Réduire\xa0▴" in html.unescape(panel.summary.text()) and len(panel.summary.text()) > len(collapsed)
    panel.summary.linkActivated.emit("possible")
    assert panel.summary.text() == collapsed
    assert (
        panel.note.text() == "Synthetic unsaved draft" and window.engine.route() == route and counts(window) == before
    )


def test_the_possible_list_can_be_expanded_and_collapsed_by_keyboard(survey: Any) -> None:
    window, panel = survey
    window.show()
    window.activateWindow()
    for label in ("Réduire\xa0▴", "autres\xa0▸"):
        panel.route_toggle.setFocus(Qt.FocusReason.OtherFocusReason)
        QApplication.processEvents()
        QTest.keyClick(panel.route_toggle, Qt.Key.Key_Tab)
        assert panel.summary.hasFocus()
        QTest.keyClick(panel.summary, Qt.Key.Key_Tab)
        QTest.keyClick(panel.summary, Qt.Key.Key_Return)
        QApplication.processEvents()
        assert label in html.unescape(panel.summary.text())


def test_generic_surface_status_does_not_claim_a_vehicle_model(survey: Any) -> None:
    _window, panel = survey
    panel._show_live(_status(CENTER))
    assert "en véhicule de surface" in panel.live.text() and "dans le Rhino" not in panel.live.text()
    panel._show_live(None)
    assert "pas encore lue" in panel.live.text() and "introuvable" not in panel.live.text()
    assert "Status.json" not in panel.here.toolTip()
    assert ground_qt.SOURCE_WORDS["scanner"] == "saisi"


def _visible_link(label: Any) -> str | None:
    """Hit-test the visible part of the actual label without moving the desktop pointer."""
    hovered: list[str] = []
    connection = label.linkHovered.connect(hovered.append)
    try:
        rect = label.visibleRegion().boundingRect()
        step = max(1, label.fontMetrics().height() // 2)
        for y in range(rect.top() + step // 2, rect.bottom() + 1, step):
            for x in range(rect.left() + step // 2, rect.right() + 1, step):
                point = QPointF(x, y)
                event = QMouseEvent(
                    QEvent.Type.MouseMove,
                    point,
                    label.mapToGlobal(point),
                    Qt.MouseButton.NoButton,
                    Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier,
                )
                QApplication.sendEvent(label, event)
                if hovered and hovered[-1]:
                    return hovered[-1]
        return None
    finally:
        label.linkHovered.disconnect(connection)


@pytest.mark.parametrize("language", ["fr", "en"])
def test_keyboard_focus_reveals_the_link_before_a_long_market_exclusion_suffix(survey: Any, language: str) -> None:
    window, panel = survey
    i18n.install(language)
    panel.data["excluded_markets"] = [
        f"Synthetic excluded market {index} ABCDEFGHIJKLMNOPQRSTUVWXYZ" for index in range(24)
    ]
    panel._toggle_possible("possible")
    window.show()
    window.resize(944, 800)
    window.activateWindow()
    for _ in range(10):
        QApplication.processEvents()
    before = counts(window)
    panel.route_toggle.setFocus(Qt.FocusReason.OtherFocusReason)
    QTest.keyClick(panel.route_toggle, Qt.Key.Key_Tab)
    assert panel.summary.hasFocus()
    QTest.keyClick(panel.summary, Qt.Key.Key_Tab)
    for _ in range(10):
        QApplication.processEvents()
    bar = panel.summary_scroll.verticalScrollBar()
    assert 0 < bar.value() < bar.maximum()
    assert _visible_link(panel.summary) == "possible"
    QTest.keyClick(panel.summary, Qt.Key.Key_Return)
    assert (panel.address, str(panel.body)) not in panel._expanded_possible
    assert counts(window) == before


@pytest.mark.parametrize("language", ["fr", "en"])
def test_the_complete_summary_can_be_scrolled_by_keyboard(survey: Any, language: str) -> None:
    window, panel = survey
    i18n.install(language)
    excluded = [(f"Synthetic excluded market {index} " + "ABCDEFGHIJ " * 20).rstrip() for index in range(4)]
    panel.data["excluded_markets"] = excluded
    panel._toggle_possible("possible")
    window.show()
    window.resize(944, 800)
    window.activateWindow()
    panel.summary.setFocus(Qt.FocusReason.OtherFocusReason)
    for _ in range(10):
        QApplication.processEvents()
    assert panel.data["excluded_markets"] == excluded
    before, text, route = counts(window), panel.summary.text(), window.engine.route()
    bar = panel.summary_scroll.verticalScrollBar()
    assert bar.maximum() > bar.pageStep() > 0
    QTest.keyClick(panel.summary, Qt.Key.Key_Home)
    assert bar.value() == 0
    QTest.keyClick(panel.summary, Qt.Key.Key_PageDown)
    assert 0 < bar.value() < bar.maximum()
    QTest.keyClick(panel.summary, Qt.Key.Key_PageUp)
    assert bar.value() == 0
    QTest.keyClick(panel.summary, Qt.Key.Key_End)
    assert bar.value() == bar.maximum() > 0
    assert counts(window) == before and window.engine.route() == route and panel.summary.text() == text


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("route_open", [False, True])
@pytest.mark.parametrize("rigs", [False, True])
def test_expanded_possible_ores_keep_the_entry_footer_inside_a_half_screen(
    survey: Any, language: str, route_open: bool, rigs: bool
) -> None:
    window, panel = survey
    i18n.install(language)
    terms.install(language)
    panel._apply(window.engine.ground_view(SYSTEM))
    panel.note.setText("Synthetic unsaved draft")
    if route_open:
        panel._cell_clicked(_location_row(panel, 5), ground_qt.GO_COLUMN)
        window.guide.tick()
        window.guide.timer.stop()
    panel.route_toggle.setChecked(route_open)
    if rigs:
        _sortie(window)
        point = _offset(CENTER, -2300.0, 0.0)
        status = replace(_status(CENTER), latitude=point[0], longitude=point[1])
        window.engine.surface_status = lambda: status
        panel._render()
        window.consulted._refresh_rigs()
        window.guide.tick()
        window.guide.timer.stop()
    window.show()
    for width, expanded in ((944, True), (1920, True), (944, False), (944, True)):
        window.resize(width, 800)
        key = panel.address, str(panel.body)
        if (key in panel._expanded_possible) != expanded:
            panel._toggle_possible("possible")
        for _ in range(10):
            QApplication.processEvents()
        assert window.width() == width and window.height() == 800
        assert panel.summary.heightForWidth(panel.summary.width()) <= panel.summary.height()
        for control in (panel.note, panel.save_button, panel.delete_button):
            position = control.mapTo(panel, QPoint(0, 0))
            assert control.isVisible() and position.y() + control.height() <= panel.height()
        assert panel.note.text() == "Synthetic unsaved draft"
        assert panel.summary_scroll.horizontalScrollBar().maximum() == 0
