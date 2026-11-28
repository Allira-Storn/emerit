# SPDX-License-Identifier: GPL-3.0-or-later
"""Native detail focus owns its physical reading while an automatic rebind does not."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from tests.test_rare_role_native_qt import native as native
from tests.test_rare_role_native_qt import source_native as source_native


def _opened(source_native):
    _sheet, controller, main, engine = source_native
    engine.select_rare_plan_source("role")
    controller.sync()
    main.finish()
    panel = controller.panel
    panel.fold.setChecked(True)
    QApplication.instance().processEvents()
    assert panel.details_scroll.verticalScrollBar().maximum() > 100
    panel.restore((True, 35))
    return panel, controller, main


def _navigate_to_lower_action(panel, key):
    app, bar = QApplication.instance(), panel.details_scroll.verticalScrollBar()
    for _ in range(32):
        focused = app.focusWidget()
        assert focused is not None
        QTest.keyClick(focused, key)
        app.processEvents()
        if any(button.hasFocus() for button in panel.buttons) and bar.value() != 35:
            return bar.value()
    raise AssertionError("Native navigation did not focus and reveal a lower action")


def _preserved_after_range(panel, actual):
    bar = panel.details_scroll.verticalScrollBar()
    assert panel.reading()[1] == bar.value() == actual
    bar.setMaximum(bar.maximum() + 17)
    assert panel.reading()[1] == bar.value() == actual


@pytest.mark.parametrize("key", [Qt.Key.Key_Tab, Qt.Key.Key_Backtab])
def test_real_tab_or_backtab_into_an_action_retires_old_intention(source_native, key):
    panel, _controller, _main = _opened(source_native)
    (panel.fold if key == Qt.Key.Key_Tab else panel.source_box).setFocus()
    actual = _navigate_to_lower_action(panel, key)
    assert panel._pending_scroll is None
    _preserved_after_range(panel, actual)


def test_real_mouse_click_on_a_visible_copy_action_keeps_its_physical_reading(source_native):
    panel, _controller, main = _opened(source_native)
    button = panel.buttons[-1]
    panel.source_box.setFocus()
    panel.details_scroll.ensureWidgetVisible(button)
    QApplication.instance().processEvents()
    point = button.mapTo(panel.details_scroll.viewport(), button.rect().center())
    assert panel.details_scroll.viewport().rect().contains(point)
    assert panel._pending_scroll is not None
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    assert button.hasFocus() and main.copies == ["Target"]
    actual = panel.details_scroll.verticalScrollBar().value()
    assert actual != 35 and panel._pending_scroll is None
    _preserved_after_range(panel, actual)


def test_alternative_two_rebuilt_actions_receive_the_same_native_tab_guard(source_native):
    panel, _controller, _main = _opened(source_native)
    panel.choice_buttons[1].setFocus()
    QTest.keyClick(panel.choice_buttons[1], Qt.Key.Key_Space)
    QApplication.instance().processEvents()
    assert panel._proposal_index == 1 and panel.choice_buttons[1].isChecked()
    panel.restore((True, 35))
    panel.fold.setFocus()
    actual = _navigate_to_lower_action(panel, Qt.Key.Key_Tab)
    assert panel._proposal_index == 1 and panel._pending_scroll is None
    _preserved_after_range(panel, actual)


def test_other_reason_rebind_and_header_focus_preserve_legitimate_restore_before_real_tab(source_native):
    panel, controller, main = _opened(source_native)
    panel.source_box.setFocus(Qt.FocusReason.OtherFocusReason)
    assert panel._pending_scroll is not None
    panel.buttons[0].setFocus(Qt.FocusReason.OtherFocusReason)
    assert panel._pending_scroll is not None
    panel.restore((True, 35))
    old = panel.buttons[0]
    panel.render(controller._shown.packet, activation=panel.activation + 1, state="pending")
    QApplication.instance().processEvents()
    assert panel.buttons[0] is not old and not panel.buttons[0].isEnabled()
    assert panel.details_scroll.hasFocus()
    assert panel.details_scroll.accessibleName() == panel.fold.text()
    assert panel._pending_scroll is not None
    assert panel.details_scroll.verticalScrollBar().value() == 35
    QTest.keyClick(panel.details_scroll, Qt.Key.Key_PageDown)
    QApplication.instance().processEvents()
    assert panel._pending_scroll is None and main.opens == main.copies == []
    panel.render(controller._shown.packet, activation=panel.activation, state="received")
    panel.restore((True, 35))
    panel.fold.setFocus()
    actual = _navigate_to_lower_action(panel, Qt.Key.Key_Tab)
    assert panel._pending_scroll is None
    _preserved_after_range(panel, actual)


def test_pending_same_activation_moves_disabled_action_focus_to_reading(source_native):
    panel, controller, main = _opened(source_native)
    panel.buttons[0].setFocus(Qt.FocusReason.OtherFocusReason)
    assert panel.buttons[0].hasFocus()
    panel.restore((True, 35))
    panel.render(controller._shown.packet, activation=panel.activation, state="pending")
    QApplication.instance().processEvents()
    assert panel.details_scroll.hasFocus()
    assert all(not button.isEnabled() for button in panel.buttons)
    assert panel.details_scroll.verticalScrollBar().value() == 35
    QTest.keyClick(panel.details_scroll, Qt.Key.Key_PageDown)
    assert panel._pending_scroll is None and main.opens == main.copies == []


def test_received_incompatible_result_keeps_focus_with_the_readable_explanation(source_native):
    panel, controller, main = _opened(source_native)
    panel.buttons[0].setFocus(Qt.FocusReason.OtherFocusReason)
    assert panel.buttons[0].hasFocus()
    old = panel.buttons[0]
    packet = {"plan": {"status": "ineligible", "reasons": ["rare_activity_ineligible"], "proposals": []}}
    panel.render(packet, activation=panel.activation + 1, state="received")
    old.clicked.emit()
    QApplication.instance().processEvents()
    assert panel.details_scroll.hasFocus()
    assert not panel.buttons
    assert "incompatible" in panel.groups[0].text().lower()
    assert main.opens == main.copies == []
