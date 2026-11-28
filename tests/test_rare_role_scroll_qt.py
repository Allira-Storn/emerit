# SPDX-License-Identifier: GPL-3.0-or-later
"""Scroll restoration stays physical and yields to actual local user gestures."""

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QStyle, QStyleOptionSlider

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
    return panel, controller, main, engine


@pytest.mark.parametrize("target", [0, 35])
def test_physical_scroll_survives_transient_and_insufficient_ranges_without_a_virtual_reading(source_native, target):
    panel, controller, main, engine = _opened(source_native)
    bar = panel.details_scroll.verticalScrollBar()
    maximum = bar.maximum()
    panel.restore((True, target))
    assert bar.value() == target
    bar.setMaximum(10)
    assert bar.value() == min(target, 10) and panel.reading()[1] == bar.value()
    engine.role_pending = True
    engine.epoch += 1
    controller.sync()
    assert "Ancien résultat" in panel.notice.text() and main.pending == []
    assert controller._shown.scroll == target
    bar.setMaximum(maximum)
    assert bar.value() == target and panel.reading()[1] == target
    assert len(engine.calls) == 1


@pytest.mark.parametrize("gesture", ["wheel", "keyboard", "drag"])
def test_native_wheel_keyboard_and_drag_cancel_intention_before_a_later_range_change(source_native, gesture):
    panel, _controller, _main, _engine = _opened(source_native)
    area, bar = panel.details_scroll, panel.details_scroll.verticalScrollBar()
    panel.restore((True, 35))
    assert bar.value() == 35
    if gesture == "wheel":
        point = area.viewport().rect().center()
        event = QWheelEvent(
            QPointF(point),
            QPointF(area.viewport().mapToGlobal(point)),
            QPoint(),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        QApplication.sendEvent(area.viewport(), event)
    elif gesture == "keyboard":
        area.setFocus()
        QTest.keyClick(area, Qt.Key.Key_PageDown)
    else:
        option = QStyleOptionSlider()
        bar.initStyleOption(option)
        handle = bar.style().subControlRect(
            QStyle.ComplexControl.CC_ScrollBar, option, QStyle.SubControl.SC_ScrollBarSlider, bar
        )
        QTest.mousePress(bar, Qt.MouseButton.LeftButton, pos=handle.center())
        QTest.mouseMove(bar, handle.center() + QPoint(0, 45))
        QTest.mouseRelease(bar, Qt.MouseButton.LeftButton, pos=handle.center() + QPoint(0, 45))
    assert panel._pending_scroll is None
    actual = bar.value()
    assert actual != 35, gesture
    bar.setMaximum(bar.maximum() + 17)
    assert bar.value() == actual and panel.reading()[1] == actual


def test_alternative_two_stays_native_visible_and_clears_only_the_old_scroll_intention(source_native):
    panel, controller, main, engine = _opened(source_native)
    panel.restore((True, 35))
    panel.choice_buttons[1].setFocus()
    QTest.keyClick(panel.choice_buttons[1], Qt.Key.Key_Space)
    assert panel._proposal_index == 1 and panel._pending_scroll is None
    QApplication.instance().processEvents()
    assert panel.choice_buttons[1].hasFocus() and panel.choice_buttons[1].isVisible()
    panel.restore((True, 35))
    reading = controller._shown
    engine.select_rare_plan_source("session")
    controller.sync()
    main.finish()
    engine.select_rare_plan_source("role")
    controller.sync()
    QApplication.instance().processEvents()
    assert controller._shown is reading and panel._proposal_index == 1
    assert panel.choice_buttons[1].isVisible() and panel.choice_buttons[1].isChecked()
    assert panel.details_scroll.verticalScrollBar().value() == 35
    assert len(engine.calls) == 2 and main.pending == []
