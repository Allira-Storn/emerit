# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Old readings stay visible without live instructions; two range distances remain distinct."""

from __future__ import annotations

import html
import re
from dataclasses import replace
from datetime import timedelta

import pytest
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication

from emerit import guide, i18n
from emerit.app import ground_qt, present, theme
from tests.test_ground_facet import DISTANCE, _location_row, _open, _sortie, _status, _survey
from tests.test_ground_survey import CENTER, RULES, SYSTEM, SYSTEM_NAME, _at, _offset
from tests.test_here_screen import window  # noqa: F401


@pytest.mark.parametrize("seconds, stale", [(0, False), (60, False), (61, True), (120, True)])
def test_position_age_uses_one_boundary(seconds, stale):
    reading = _status(CENTER)
    now = _at(14, 30) + timedelta(seconds=seconds)
    assert guide.position_age(reading, now) == seconds
    assert guide.position_stale(guide.position_age(reading, now)) is stale
    route, _ = guide.go_to(guide.Route(), guide.point(reading.body, *CENTER))
    shown = guide.view(route, reading, (), now)
    assert shown.age == seconds and shown.stale is stale
    assert shown.arrival_due is not stale


def test_undated_and_future_readings_do_not_invent_an_age():
    reading = _status(CENTER)
    assert guide.position_age(None, _at(14, 30)) is None
    assert guide.position_age(reading, None) is None
    assert guide.position_age(replace(reading, at="bad"), _at(14, 30)) is None
    assert guide.position_age(replace(reading, at="2026-07-06T14:30:00"), _at(14, 30)) is None
    assert guide.position_age(reading, _at(14, 29)) == 0
    assert present.position_age_text(None) == "Position non datée"


def test_unchanged_reading_ages_on_all_three_surfaces_and_fresh_reading_restores_them(window):  # noqa: F811
    _survey(window)
    _sortie(window)
    reading = _status(_offset(CENTER, -2300, 0))
    panel = _open(window, reading)
    window.resize(944, 800)
    window.show()
    QApplication.processEvents()
    row = _location_row(panel, 5)
    panel._cell_clicked(row, ground_qt.GO_COLUMN)
    window.guide.tick()
    assert "reviens" in window.guide.bar.rigs.text()
    assert panel.live.y() < panel.summary_scroll.mapTo(panel, QPoint()).y()
    live = html.unescape(re.sub(r"<[^>]+>", "", panel.live.text()))
    assert live.index("emplacement") < live.index("ton cap")
    assert "autodestruction" not in live
    assert not panel.rigs_recovered.isHidden()

    window.engine.clock = lambda: _at(14, 32)
    panel._tick()
    window.guide.tick()
    QApplication.processEvents()
    age = "Position lue il y a 2 min"
    assert age in panel.live.text() and "Tu es" not in panel.live.text()
    item = panel.table.item(_location_row(panel, 5), DISTANCE)
    assert item.foreground().color().name() == theme.color("muted") and age in item.toolTip()
    bar, mini = window.guide.bar, window.guide.mini
    assert bar.age.text() == mini.age.text() == age
    assert "reviens" not in bar.rigs.text() and "reviens" not in mini.rigs.text()
    assert "muted" == bar.text.rigs_tone
    assert theme.color("muted") in bar.distance.styleSheet() and theme.color("muted") in mini.big.styleSheet()
    assert not mini.age.isHidden() and not mini.age.is_elided()
    assert not bar.age.isHidden()
    old_height = mini.height()

    window.engine.clock = lambda: _at(14, 33)
    panel._tick()
    assert "Position lue il y a 3 min" in panel.live.text()
    window.engine.surface_status = lambda: replace(reading, at="2026-07-06T14:33:00Z")
    panel._tick()
    window.guide.tick()
    assert "Tu es" in panel.live.text() and bar.age.text() == "" and mini.age.isHidden()
    assert mini.height() < old_height and "reviens" in bar.rigs.text()
    window.guide.close_mini()


def test_out_of_range_cell_shows_both_distances_and_numeric_sort_key(window):  # noqa: F811
    _survey(window)
    _sortie(window)
    reading = _status(_offset(CENTER, -1600, 0))
    panel = _open(window, reading)
    row = _location_row(panel, 5)
    item = panel.table.item(row, DISTANCE)
    assert item.text() == "⚠ 3,4 km\n7,0 km des foreuses supposées"
    assert panel.table.rowHeight(row) >= item.font().pointSize() * 3
    entry, child = panel.lines[row]
    cell = panel._cells(entry, child, row, reading, True, guide.Route())["cells"][DISTANCE]
    assert isinstance(cell[1], float) and 3300 < cell[1] < 3500

    panel._rigs = None
    far_reading = _status(_offset(CENTER, 1000, 0))
    cell = panel._cells(entry, child, row, far_reading, True, guide.Route())["cells"][DISTANCE]
    assert "portée depuis la position lue" in cell[0] and "foreuse" not in cell[0]


@pytest.mark.parametrize("language", ["fr", "en"])
def test_unevaluated_banner_keeps_range_and_old_range_never_says_return(window, language):  # noqa: F811
    _survey(window)
    _sortie(window)
    _open(window, _status(_offset(CENTER, -2300, 0)))
    i18n.install(language)
    try:
        rigs = window.engine.rig_range()
        assert rigs is not None and rigs.level == "alert"
        live = {"star_system": SYSTEM_NAME, "system_address": SYSTEM}
        banner = present.here_banner({}, live, RULES, rigs=rigs, now=_at(14, 30))
        assert banner["rigs"]["tone"] == "danger"
        old = present.here_banner(None, live, RULES, rigs=rigs, now=_at(14, 32), position_age=120)
        line = old["rigs"]
        assert line["tone"] == "muted" and line["text"].startswith(i18n.tr(present.POSITION_READ_WORDS).format(""))
        for phrase in ("reviens", "return", "head back"):
            assert phrase not in line["text"] and phrase not in line["short"]
        # A consulted sheet must clear estimates when the live system changes.
        window.tabs.setCurrentWidget(window.here)
        window.here.guide_address = SYSTEM + 1
        window.here.here_banner_frame.show()
        window.show()
        QApplication.processEvents()
        window.here._show_rigs(line)
        window.here._refresh_rigs()
        assert window.here.verdict_rigs.isHidden()
    finally:
        i18n.install("fr")
