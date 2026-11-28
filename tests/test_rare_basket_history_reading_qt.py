# SPDX-License-Identifier: GPL-3.0-or-later
"""Real Browser reading survives no-op reflow; revoked closures cannot restore over a gesture."""

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from emerit.app import system_sheet
from tests.test_rare_basket_history_native_qt import native as native
from tests.test_rare_basket_history_native_qt import settle


def hold_restores(monkeypatch, panel):
    callbacks = []
    real = system_sheet.QTimer

    class Timer:
        @staticmethod
        def singleShot(*args):
            if len(args) == 3 and args[1] is panel.facet_texts["todo"]:
                callbacks.append(args[2])
            else:
                real.singleShot(*args)

    monkeypatch.setattr(system_sheet, "QTimer", Timer)
    return callbacks


def constrained_reflow(panel, monkeypatch):
    view = panel.facet_texts["todo"]
    view.setFixedHeight(2000)
    large = "".join(f"<p>Long received reading {index}</p>" for index in range(500))
    panel._show_facet("todo", large)
    settle()
    view.verticalScrollBar().setValue(70)
    assert view.verticalScrollBar().value() == 70
    callbacks = hold_restores(monkeypatch, panel)
    small = "".join(f"<p>Received reading {index}</p>" for index in range(20))
    panel._show_facet("todo", small)
    assert len(callbacks) == 1
    plan = panel._local_basket_plan
    assert plan.pending and plan.position == 70
    settle()
    assert view.verticalScrollBar().value() == 0
    view.setFixedHeight(150)
    settle()
    assert view.verticalScrollBar().maximum() >= 70
    return view, small, callbacks, plan


def test_passive_identical_html_keeps_the_pending_preclamp_target(native, monkeypatch):
    _app, _engine, _main, panel, _packets, _requests = native
    view, html, callbacks, plan = constrained_reflow(panel, monkeypatch)
    epoch, serial = panel._local_basket_epoch, panel._local_basket_render
    panel._show_facet("todo", html)
    assert panel._local_basket_plan is plan and len(callbacks) == 1
    assert (panel._local_basket_epoch, panel._local_basket_render) == (epoch, serial)
    callbacks[0]()
    assert view.verticalScrollBar().value() == 70 and not plan.pending


def test_same_html_real_rebind_replaces_restore_without_rearming_old_closure(native, monkeypatch):
    _app, _engine, _main, panel, _packets, _requests = native
    view, html, callbacks, old = constrained_reflow(panel, monkeypatch)
    old_callback = callbacks[0]
    panel._retire_local_basket()
    panel._show_facet("todo", html)
    current = panel._local_basket_plan
    assert current is not old and current.position == 70 and current.pending
    assert len(callbacks) == 2
    view.verticalScrollBar().setValue(17)
    old_callback()
    assert view.verticalScrollBar().value() == 17 and current.pending
    callbacks[1]()
    assert view.verticalScrollBar().value() == 70 and not current.pending


def test_actual_page_down_revokes_a_pending_restore_without_source_change(native, monkeypatch):
    _app, _engine, _main, panel, _packets, _requests = native
    view, _html, callbacks, plan = constrained_reflow(panel, monkeypatch)
    view.setFocus()
    before = panel._local_basket_read
    QTest.keyClick(view, Qt.Key.Key_PageDown)
    position = view.verticalScrollBar().value()
    assert panel._local_basket_read > before and position != 70
    callbacks[0]()
    assert view.verticalScrollBar().value() == position
    assert panel._local_basket_plan is plan


def test_new_choice_and_navigation_make_retained_restore_inert(native, monkeypatch):
    _app, _engine, _main, panel, _packets, _requests = native
    view, _html, callbacks, _old = constrained_reflow(panel, monkeypatch)
    old_callback = callbacks[0]
    panel._local_basket_combo.activated.emit(0)
    chosen = panel._local_basket_id
    selection = view.textCursor().selectedText()
    position = view.verticalScrollBar().value()
    old_callback()
    assert panel._local_basket_id == chosen
    assert view.verticalScrollBar().value() == position and view.textCursor().selectedText() == selection
    current_callback = callbacks[-1]
    panel._document_navigation += 1
    view.verticalScrollBar().setValue(13)
    current_callback()
    assert view.verticalScrollBar().value() == 13


def test_programmatic_layout_changes_are_not_misclassified_as_user_input(native):
    _app, _engine, _main, panel, _packets, _requests = native
    view = panel.facet_texts["todo"]
    before = panel._local_basket_read
    view.setFixedHeight(160)
    view.verticalScrollBar().setValue(20)
    cursor = view.textCursor()
    cursor.setPosition(2)
    view.setTextCursor(cursor)
    settle()
    assert panel._local_basket_read == before
