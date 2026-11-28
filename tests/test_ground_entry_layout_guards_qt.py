# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""A single resizable entry viewport preserves drafts and native input ownership."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from emerit import ground
from tests.test_ground_entry import _line
from tests.test_ground_same_location import _rows, survey  # noqa: F401
from tests.test_ground_single_click_guards_qt import frozen_clocks  # noqa: F401


def _settle():
    for _ in range(6):
        QApplication.processEvents()


def _drag(panel, delta):
    handle = panel.entry_handle
    before = panel.form_scroll.viewport().height()
    point = handle.rect().center()
    assert handle.isVisible() and handle.visibleRegion().contains(point)
    QTest.mousePress(handle, Qt.MouseButton.LeftButton, pos=point)
    QTest.mouseMove(handle, point + QPoint(0, delta), delay=20)
    QTest.mouseRelease(handle, Qt.MouseButton.LeftButton, pos=point + QPoint(0, delta))
    _settle()
    return before, panel.form_scroll.viewport().height()


def _wheel(widget, delta):
    point = widget.rect().center()
    assert widget.isVisible() and widget.visibleRegion().contains(point)
    top, global_point = widget.window(), widget.mapToGlobal(point)
    window = top.windowHandle()
    assert window is not None
    hit = top.childAt(top.mapFromGlobal(global_point))
    assert hit is widget or (hit is not None and widget.isAncestorOf(hit))
    QTest.wheelEvent(window, window.mapFromGlobal(QPointF(global_point)), QPoint(0, delta))
    _settle()


def _tab_to_handle(panel):
    handle = panel.entry_handle
    previous = handle.previousInFocusChain()
    for _ in range(80):
        if previous.isVisible() and previous.isEnabled() and previous.focusPolicy() & Qt.FocusPolicy.TabFocus:
            break
        previous = previous.previousInFocusChain()
    else:
        raise AssertionError("The resize handle has no native Tab predecessor")
    previous.setFocus()  # Initial precondition only; Tab must reach the real handle.
    _settle()
    QTest.keyClick(previous, Qt.Key.Key_Tab)
    _settle()
    assert handle.hasFocus() and handle.accessibleName()
    return handle


@pytest.mark.parametrize("survey", [("fr", "light")], indirect=True)
def test_wheel_and_tab_use_the_only_entry_scroll_owner(survey):  # noqa: F811
    main, panel, *_ = survey
    main.resize(944, 900)
    panel.edit_line(_line(panel, 18))
    _settle()
    assert not hasattr(panel, "ore_scroll")
    _drag(panel, 80)  # Native reduction creates a real overflow even if the default fits.
    fields = panel.form_scroll
    first = next(check for check in panel.ore_checks.values() if check.isVisible())
    panel._reveal_field(first)
    _settle()
    bar = fields.verticalScrollBar()
    assert bar.maximum() > 0
    if bar.value() == bar.maximum():
        _wheel(first, 120)
        assert bar.value() < bar.maximum()
    else:
        before = bar.value()
        _wheel(first, -120)
        assert bar.value() > before
    visible_checks = [check for check in panel.ore_checks.values() if check.isVisible()]
    first.setFocus()  # Initial native-keyboard precondition.
    _settle()
    for _ in range(len(visible_checks) + 12):
        focused = QApplication.focusWidget()
        if focused is panel.save_button:
            break
        if focused in visible_checks:
            point = focused.mapTo(fields.viewport(), QPoint())
            assert fields.viewport().rect().contains(point)
            assert fields.viewport().rect().contains(point + QPoint(focused.width() - 1, focused.height() - 1))
        QTest.keyClick(focused or panel, Qt.Key.Key_Tab)
        _settle()
    else:
        raise AssertionError("The native entry Tab path did not reach Save")
    assert panel.save_button.hasFocus() and panel.save_button.isVisible()


@pytest.mark.parametrize("survey", [("fr", "light")], indirect=True)
def test_late_personal_ore_tabs_to_save_without_leaving_the_entry_or_writing(survey, monkeypatch):  # noqa: F811
    main, panel, *_ = survey
    main.resize(944, 900)
    panel.edit_line(_line(panel, 18))
    _settle()
    symbol = "SYNTHETIC Late Personal Ore"
    assert symbol not in panel.ore_checks
    panel.deposits.append(ground.Deposit(symbol))
    panel._show_deposits()
    _settle()
    late = panel.ore_checks[symbol]
    assert any(panel.ore_flow.itemAt(index).widget() is late for index in range(panel.ore_flow.count()))
    draft, identity, rows = panel._draft_signature(), panel.editing.id, _rows(main)
    calls = []
    for name in ("_read", "_write"):
        original = getattr(main.engine, name)

        def observed(*args, _original=original, _name=name, **kwargs):
            calls.append(_name)
            return _original(*args, **kwargs)

        monkeypatch.setattr(main.engine, name, observed)
    late.setFocus()  # Initial precondition; every subsequent focus change is a real Tab.
    _settle()
    assert late.hasFocus()
    visible_steps = sum(
        widget.isVisible() and widget.isEnabled() and bool(widget.focusPolicy() & Qt.FocusPolicy.TabFocus)
        for widget in panel.form_body.findChildren(QWidget)
    )
    reached_note = False
    # A local path visits each currently focusable entry control at most once.
    for _ in range(visible_steps + 1):
        focused = QApplication.focusWidget()
        assert focused is not None and panel.form_body.isAncestorOf(focused)
        reached_note |= focused is panel.note
        if focused is panel.save_button:
            break
        QTest.keyClick(focused, Qt.Key.Key_Tab)
        _settle()
    else:
        raise AssertionError("The late personal ore did not retain a local native Tab path to Save")
    assert reached_note and panel.save_button.hasFocus()
    assert panel._draft_signature() == draft and panel.editing.id == identity
    assert calls == []
    assert _rows(main) == rows


@pytest.mark.parametrize("survey", [("fr", "light")], indirect=True)
def test_drag_and_fold_preserve_the_draft_and_local_height_without_business_io(survey, monkeypatch):  # noqa: F811
    main, panel, *_ = survey
    main.resize(1520, 900)
    panel.edit_line(_line(panel, 18))
    panel.note.setText("Unsaved note retained while resizing this form")
    draft, identity, rows = panel._draft_signature(), panel.editing.id, _rows(main)
    calls = []
    for name in ("_read", "_write"):
        original = getattr(main.engine, name)

        def observed(*args, _original=original, _name=name, **kwargs):
            calls.append(_name)
            return _original(*args, **kwargs)

        monkeypatch.setattr(main.engine, name, observed)
    _settle()
    before, enlarged = _drag(panel, -72)
    assert enlarged > before + 20
    height = panel.form_scroll.viewport().height()
    QTest.mouseClick(panel.form_toggle, Qt.MouseButton.LeftButton)
    _settle()
    assert not panel.form_body.isVisible()
    QTest.mouseClick(panel.form_toggle, Qt.MouseButton.LeftButton)
    _settle()
    assert panel.form_body.isVisible() and abs(panel.form_scroll.viewport().height() - height) <= 2
    assert panel._draft_signature() == draft and panel.editing.id == identity
    assert calls == []
    assert _rows(main) == rows


@pytest.mark.parametrize("survey", [("fr", "light")], indirect=True)
def test_short_window_clamps_the_form_and_the_handle_remains_keyboard_operable(survey):  # noqa: F811
    main, panel, *_ = survey
    main.resize(944, 700)
    panel.edit_line(_line(panel, 18))
    _settle()
    handle = _tab_to_handle(panel)
    initial = panel.form_scroll.viewport().height()
    QTest.keyClick(handle, Qt.Key.Key_Down)
    _settle()
    assert panel.form_scroll.viewport().height() < initial
    QTest.keyClick(handle, Qt.Key.Key_Up)
    _settle()
    assert abs(panel.form_scroll.viewport().height() - initial) <= 2
    QTest.keyClick(handle, Qt.Key.Key_Home)
    _settle()
    assert panel.form_scroll.viewport().height() > 0 and panel.table.viewport().height() > 0
    _drag(panel, -500)
    assert panel.table.viewport().height() > 0
    for widget in (panel.note, panel.save_button):
        rect = widget.rect()
        top = widget.mapTo(main, rect.topLeft())
        bottom = widget.mapTo(main, rect.bottomRight())
        assert main.rect().contains(top) and main.rect().contains(bottom)
        assert widget.visibleRegion().contains(rect.center())
