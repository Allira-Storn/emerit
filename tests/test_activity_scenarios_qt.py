# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Exercise real native scenario actions offscreen with invented inputs."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

from emerit.app.activity_scenarios_qt import ScenarioBar, ScenarioDialog
from emerit.app.system_sheet import SystemSheet
from tests.test_activity_scenarios import AT, CONTEXT, evaluation, packet


@pytest.fixture
def app():
    application = QApplication.instance()
    assert application is not None and application.platformName() == "offscreen"
    return application


@pytest.mark.parametrize("family", ["sell_rare_goods", "powerplay_cz", "power_kills"])
def test_real_button_is_keyboard_actionable_for_each_distinct_family(app, family):
    selected = []
    bar = ScenarioBar(selected.append)
    bar.receive(packet(), visible=True)
    bar.resize(480, 120)
    bar.show()
    app.processEvents()
    assert not bar.buttons[family].isVisible()
    bar.explore.setFocus()
    QTest.keyClick(bar.explore, Qt.Key.Key_Space)
    app.processEvents()
    button = bar.buttons[family]
    button.setFocus()
    app.processEvents()
    assert button.hasFocus() and button.isEnabled()
    QTest.keyClick(button, Qt.Key.Key_Space)
    assert selected == [family]
    bar.close()


def test_real_dialog_keyboard_inputs_and_enter_submit_explicit_hypotheses(app):
    received = []
    dialog = ScenarioDialog(
        evaluation(),
        system_name="Synthetic System",
        entered_at=AT,
        admit=lambda result: received.append(result) or True,
    )
    assert all(edit.text() == "" for edit in (dialog.quantity, dialog.gain, dialog.duration))
    dialog.open()
    app.processEvents()
    dialog.quantity.setFocus()
    QTest.keyClicks(dialog.quantity, "20")
    QTest.keyClick(dialog.quantity, Qt.Key.Key_Tab)
    assert dialog.gain.hasFocus()
    QTest.keyClicks(dialog.gain, "90")
    QTest.keyClick(dialog.gain, Qt.Key.Key_Tab)
    assert dialog.duration.hasFocus()
    QTest.keyClicks(dialog.duration, "15")
    QTest.keyClick(dialog.duration, Qt.Key.Key_Return)
    app.processEvents()
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert len(received) == 1 and received[0]["proposed_merits_per_hour"] == 360
    assert received[0]["context"] == CONTEXT
    dialog.close()


@pytest.mark.parametrize("gain,expected", [("", None), ("0", 0)])
def test_gain_blank_and_zero_are_distinct_in_actual_entry(app, gain, expected):
    received = []
    dialog = ScenarioDialog(
        evaluation("power_kills"),
        system_name="Synthetic",
        entered_at=AT,
        admit=lambda result: received.append(result) or True,
    )
    dialog.quantity.setText("10")
    dialog.gain.setText(gain)
    dialog.duration.setText("15")
    dialog.open()
    app.processEvents()
    dialog.calculate_button.setFocus()
    QTest.keyClick(dialog.calculate_button, Qt.Key.Key_Space)
    assert received[0]["proposed_merits_per_hour"] == expected
    assert received[0]["effort_per_hour"] == 40
    dialog.close()


@pytest.mark.parametrize("field,value", [("quantity", "-1"), ("gain", "1.5"), ("duration", "0"), ("duration", "nan")])
def test_invalid_input_stays_open_and_shows_a_visible_reason(app, field, value):
    received = []
    dialog = ScenarioDialog(
        evaluation(), system_name="Synthetic", entered_at=AT, admit=lambda result: received.append(result) or True
    )
    dialog.quantity.setText("20")
    dialog.gain.setText("90")
    dialog.duration.setText("15")
    getattr(dialog, field).setText(value)
    dialog.open()
    app.processEvents()
    dialog.calculate_button.setFocus()
    QTest.keyClick(dialog.calculate_button, Qt.Key.Key_Space)
    assert dialog.isVisible() and dialog.error.isVisible() and dialog.error.text()
    assert not received and dialog.result_data is None
    dialog.close()


def test_changed_context_refuses_admission_and_offers_closing(app):
    attempts = []
    dialog = ScenarioDialog(
        evaluation(), system_name="Synthetic", entered_at=AT, admit=lambda result: attempts.append(result) or False
    )
    dialog.quantity.setText("20")
    dialog.gain.setText("90")
    dialog.duration.setText("15")
    dialog.open()
    app.processEvents()
    dialog.calculate_button.setFocus()
    QTest.keyClick(dialog.calculate_button, Qt.Key.Key_Space)
    assert len(attempts) == 1 and dialog.result_data is None
    assert "contexte a changé" in dialog.error.text()
    assert not dialog.calculate_button.isEnabled() and dialog.close_button.hasFocus()
    QTest.keyClick(dialog.close_button, Qt.Key.Key_Space)
    assert not dialog.isVisible()


def test_loading_disables_all_three_real_actions_without_changing_their_family(app):
    bar = ScenarioBar(lambda _family: pytest.fail("disabled action executed"))
    bar.receive(packet(), visible=True, loading=True)
    bar.show()
    app.processEvents()
    assert all(not button.isEnabled() for button in bar.buttons.values())
    assert "Attends la fiche" in bar.notice.text()
    bar.receive(packet(), visible=False)
    assert not bar.isVisible()
    bar.close()


def test_live_context_reads_one_clock_snapshot_and_keeps_consulted_address_distinct():
    moment = datetime(2026, 10, 11, 10, tzinfo=UTC)
    clocks, reads = [], []
    state = {
        "system_address": 100,
        "ship": "Synthetic Ship",
        "activity_context_revision": 1,
        "hold_known": True,
        "cargo_count": 0,
        "hold": {},
    }
    engine = SimpleNamespace(
        power="Synthetic Power",
        clock=lambda: clocks.append(moment) or moment,
        live=SimpleNamespace(snapshot=lambda now: reads.append(now) or state),
    )
    owner = SimpleNamespace(engine=engine, follow_current=True, guide_address=100, _loading=None)
    assert SystemSheet._scenario_live_context(owner) == CONTEXT
    assert clocks == reads == [moment]
    owner.follow_current = False
    owner.followed = (101, "Synthetic consulted")
    owner.guide_address = 101
    assert SystemSheet._scenario_live_context(owner) == (101, *CONTEXT[1:])
    owner._loading = (102, "Pending")
    assert SystemSheet._scenario_live_context(owner) is None
