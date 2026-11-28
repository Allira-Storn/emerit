# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""One native outer-reading transaction ends without overriding later input."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QScrollArea, QVBoxLayout, QWidget

from emerit.app.system_sheet import _OuterReadingRestore


def settle() -> None:
    for _ in range(6):
        QApplication.processEvents()


@pytest.fixture
def window() -> Iterator[Any]:
    """Use only shown native widgets; no engine, document, cache or business clock."""
    app = QApplication.instance() or QApplication([])
    main = QWidget()
    main.resize(420, 360)
    owner = QWidget(main)
    owner.main = main
    owner._cache_outer_restore = None
    main_layout = QVBoxLayout(main)
    main_layout.addWidget(owner)
    area = QScrollArea(owner)
    area.setWidgetResizable(False)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    layout = QVBoxLayout(owner)
    layout.addWidget(area)
    content = QWidget()
    content.setFixedSize(200, 700)
    area.setWidget(content)
    owner._guide_scroll = area
    main.show()
    settle()
    assert main.isVisible() and area.viewport().height() > 100
    state = SimpleNamespace(app=app, main=main, owner=owner, area=area, content=content)
    yield state
    pending = owner._cache_outer_restore
    if pending is not None:
        pending.cancel()
    main.close()
    settle()
    main.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    settle()


def resize_content(window: Any, maximum: int) -> None:
    """Produce scrollbar range changes through the actual scroll-area geometry."""
    window.content.setFixedHeight(window.area.viewport().height() + maximum)
    settle()
    assert window.area.verticalScrollBar().maximum() == maximum


def new_plan(window: Any, goal: int, compatible: Any = lambda: True) -> _OuterReadingRestore:
    plan = _OuterReadingRestore(window.owner, goal, compatible)
    window.owner._cache_outer_restore = plan
    return plan


def assert_closed(window: Any, plan: _OuterReadingRestore) -> None:
    assert not plan.active
    assert plan._connection is None
    assert window.owner._cache_outer_restore is None


def test_real_range_growth_restores_the_goal_then_closes_without_late_reapplication(window: Any) -> None:
    resize_content(window, 270)
    bar = window.area.verticalScrollBar()
    ranges: list[int] = []
    bar.rangeChanged.connect(lambda _minimum, maximum: ranges.append(maximum))
    plan = new_plan(window, 565)
    plan.apply()
    assert bar.value() == 270 and plan.active
    resize_content(window, 401)
    assert bar.value() == 401 and plan.active
    resize_content(window, 565)
    assert bar.value() == 565 and plan.active
    assert ranges == [401, 565]
    plan.finish_layout()
    assert plan.active, "The final marker must be posted, not applied synchronously"
    settle()
    assert_closed(window, plan)
    bar.setValue(91)
    resize_content(window, 700)
    assert bar.value() == 91


def test_a_final_shorter_page_clamps_and_closes_before_any_later_range_growth(window: Any) -> None:
    resize_content(window, 120)
    bar = window.area.verticalScrollBar()
    plan = new_plan(window, 565)
    plan.apply()
    assert bar.value() == 120
    resize_content(window, 230)
    assert bar.value() == 230
    plan.finish_layout()
    settle()
    assert_closed(window, plan)
    assert bar.value() == 230
    bar.setValue(37)
    resize_content(window, 700)
    assert bar.value() == 37, "A completed shorter-page clamp must not revive at a later layout"


@pytest.mark.parametrize("gesture", ["wheel", "key", "mouse"])
def test_native_input_cancels_before_the_existing_deferred_callback(window: Any, gesture: str) -> None:
    resize_content(window, 700)
    bar = window.area.verticalScrollBar()
    bar.setValue(300)
    plan = new_plan(window, 565)

    def deferred() -> None:
        plan.apply()
        plan.finish_layout()

    QTimer.singleShot(0, window.owner, deferred)
    if gesture == "wheel":
        view = window.content
        point = view.visibleRegion().boundingRect().center()
        assert view.visibleRegion().contains(point)
        global_point = view.mapToGlobal(point)
        hit = window.main.childAt(window.main.mapFromGlobal(global_point))
        assert hit is view or (hit is not None and view.isAncestorOf(hit))
        handle = window.main.windowHandle()
        assert handle is not None
        QTest.wheelEvent(handle, handle.mapFromGlobal(QPointF(global_point)), QPoint(0, -120))
        assert bar.value() > 300, "The native wheel must reach the actual scroll owner"
    elif gesture == "key":
        QTest.keyPress(window.area, Qt.Key.Key_Down, delay=0)
        assert bar.value() > 300, "The native key must retain its normal scroll action"
    else:
        view = window.area.viewport()
        QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=view.rect().center(), delay=0)
    assert_closed(window, plan)
    received = bar.value()
    settle()
    assert bar.value() == received
    plan.apply()
    plan.finish_layout()
    assert bar.value() == received
    if gesture == "mouse":
        QTest.mouseRelease(window.area.viewport(), Qt.MouseButton.LeftButton, delay=0)
    elif gesture == "key":
        QTest.keyRelease(window.area, Qt.Key.Key_Down, delay=0)


def test_a_false_context_guard_cancels_both_apply_and_the_posted_finish(window: Any) -> None:
    resize_content(window, 700)
    guard = {"current": True}
    plan = new_plan(window, 565, lambda: guard["current"])
    plan.apply()
    plan.finish_layout()
    guard["current"] = False
    bar = window.area.verticalScrollBar()
    bar.setValue(73)
    settle()
    assert_closed(window, plan)
    assert bar.value() == 73
    plan.apply()
    plan.finish_layout()
    assert bar.value() == 73


def test_an_old_plan_cannot_apply_finish_or_clear_its_replacement(window: Any) -> None:
    resize_content(window, 700)
    old = new_plan(window, 565)
    old.finish_layout()
    replacement = new_plan(window, 123)
    old.apply()
    assert not old.active and window.owner._cache_outer_restore is replacement
    replacement.apply()
    settle()
    assert window.area.verticalScrollBar().value() == 123
    assert replacement.current()
    old.finish_layout()
    assert window.owner._cache_outer_restore is replacement
    replacement.finish_layout()
    settle()
    assert_closed(window, replacement)


@pytest.mark.parametrize("change", ["owner_hide", "owner_close", "main_resize"])
def test_native_lifecycle_changes_cancel_the_pending_layout_transaction(window: Any, change: str) -> None:
    resize_content(window, 700)
    plan = new_plan(window, 565)
    plan.finish_layout()
    if change == "owner_hide":
        window.owner.hide()
    elif change == "owner_close":
        window.owner.close()
    else:
        window.main.resize(window.main.width() + 20, window.main.height())
    assert_closed(window, plan)
    bar = window.area.verticalScrollBar()
    bar.setValue(41)
    settle()
    plan.apply()
    plan.finish_layout()
    assert bar.value() == 41
