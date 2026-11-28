# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Planetary task destinations survive folding and remain usable through native keyboard links."""

from __future__ import annotations

import copy
from dataclasses import FrozenInstanceError
from typing import Any

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtGui import QTextDocument
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QVBoxLayout, QWidget

from emerit import i18n, sheet
from emerit.app import present
from emerit.app.here_qt import TaskList

BODY = "Synthetic Support Sector AA-A a1-1 A 1 a"
SUPPORT = "Synthetic Support Sector AA-A a1-1"


def candidate(**extra: Any) -> dict[str, Any]:
    """A target evaluated from an external planetary mining alternative."""
    result = {
        "system_address": 101,
        "system_name": "Synthetic Target",
        "site_kind": "body",
        "best_commodity": "iridium",
        "evidence": {
            "acquisition_source": {"address": 202, "name": SUPPORT},
            "alternatives": [
                {"commodity": "iridium", "method": "laser", "body": {"name": "Wrong ring body"}},
                {"commodity": "lithium", "method": "planetary", "body": {"name": "Wrong ore body"}},
                {"commodity": "iridium", "method": "planetary", "body": {"name": BODY}},
            ],
        },
    }
    result.update(extra)
    return result


def test_the_task_and_destination_share_the_retained_option_without_mutation() -> None:
    data = candidate()
    original = copy.deepcopy(data)
    (action,) = present.ground_task_actions(data)
    assert action.system_address == 202 and action.system_name == SUPPORT and action.body_name == BODY
    assert BODY in sheet.ground_task(data)
    assert data == original
    with pytest.raises(FrozenInstanceError):
        action.system_address = 303
    data["evidence"]["acquisition_source"]["address"] = 303
    data["evidence"]["alternatives"][-1]["body"]["name"] = "Changed body"
    assert action.system_address == 202 and action.body_name == BODY


@pytest.mark.parametrize("address", [None, "invalid", "", 0, -1, True, 202.1])
def test_an_unusable_acquisition_address_never_opens_the_sale_target(address: Any) -> None:
    data = candidate()
    data["evidence"]["acquisition_source"]["address"] = address
    (action,) = present.ground_task_actions(data)
    assert action.system_address is None
    assert action.system_name == SUPPORT and action.body_name == BODY
    assert action.describe()["context"].endswith(i18n.tr("L'adresse du système d'appui n'est pas connue."))


@pytest.mark.parametrize("source", ["invalid source", [], False])
def test_a_present_invalid_source_is_not_treated_as_absent(source: Any) -> None:
    data = candidate()
    data["evidence"]["acquisition_source"] = source
    (action,) = present.ground_task_actions(data)
    assert action.system_address is None and action.system_name == ""


def test_local_task_uses_the_candidate_only_when_no_source_exists() -> None:
    data = candidate()
    del data["evidence"]["acquisition_source"]
    (action,) = present.ground_task_actions(data)
    assert action.system_address == 101 and action.system_name == "Synthetic Target" and not action.external
    data["evidence"]["alternatives"][-1]["body"] = {}
    (action,) = present.ground_task_actions(data)
    assert action.system_address == 101 and action.body_name is None


@pytest.mark.parametrize("proof", [{"refined": {"iridium": 1}}, {"noted": ["iridium"]}])
def test_observed_ore_does_not_reintroduce_a_task_to_host_the_link(proof: dict[str, Any]) -> None:
    data = candidate()
    data["evidence"]["alternatives"][-1]["body"].update(proof)
    assert sheet.ground_task(data) is None and not present.ground_task_actions(data)
    data["site_kind"] = "ring"
    assert not present.ground_task_actions(data)


def test_external_context_uses_full_names_and_the_displayed_system() -> None:
    data = candidate()
    (action,) = present.ground_task_actions(data, 202)
    assert not action.external and action.describe()["context"] == BODY
    (action,) = present.ground_task_actions(data, 101)
    view = action.describe()
    assert view["context"] == BODY + " · " + i18n.tr("Système d'appui : {0}").format(SUPPORT)
    assert view["text"] == i18n.tr("Au sol") + " ›" and view["body_name"] == BODY
    view["system_address"] = 999
    assert action.describe()["system_address"] == 202


def test_folding_keeps_the_navigation_without_changing_priority_or_task_count() -> None:
    action = present.GroundTaskAction(202, SUPPORT, BODY, True)
    duplicate = present.GroundTaskAction(202, "A different display name", BODY, False)
    check = present.HereTask(
        "Presence check", present.TODO, "Check the evidence", "todo", "prospect", 1, "Original reason", (duplicate,)
    )
    ground = present.HereTask(
        "Renamed planetary task", present.TODO, "Unrelated translated prose", "todo", "prospect", 5, actions=(action,)
    )
    (kept,) = present._fold([ground, check])
    assert kept.label == check.label and kept.detail == check.detail and kept.rank == 1
    assert kept.actions == (duplicate,)
    assert "Renamed planetary task" in kept.tip
    view = present.here_todo([kept], [])
    assert view["groups"][0]["count"] == 1
    assert view["groups"][0]["tasks"][0]["links"][0]["system_address"] == 202
    asteroid = present.HereTask("Asteroids", present.TODO, "Prospect", "todo", "prospect", 1)
    assert "links" not in present.here_todo([asteroid], [])["groups"][0]["tasks"][0]


def anchor_bounds(row: Any, tasks: TaskList, *, include_context: bool = False) -> tuple[float, float]:
    """Measure the first rendered anchor independently from TaskList's reveal routine."""
    document = QTextDocument()
    document.setDefaultFont(row.font())
    document.setDocumentMargin(row.margin())
    document.setHtml(row.text())
    document.setTextWidth(row.contentsRect().width())
    document.documentLayout().documentSize()
    block = document.begin()
    while block.isValid():
        fragments = block.begin()
        while not fragments.atEnd():
            fragment = fragments.fragment()
            if fragment.isValid() and fragment.charFormat().anchorHref():
                line = block.layout().lineForTextPosition(fragment.position() - block.position())
                bounds = document.documentLayout().blockBoundingRect(block)
                top = bounds.top() + line.y()
                height = bounds.bottom() - top if include_context else line.height()
                offset = row.mapTo(tasks.viewport(), QPoint()).y()
                return top + offset, top + offset + height
            fragments += 1
        block = block.next()
    raise AssertionError("No active anchor rendered")


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("width", [340, 620])
def test_native_keyboard_activation_reveals_the_anchor_and_preserves_it_after_resize(language: str, width: int) -> None:
    app = QApplication.instance() or QApplication([])
    i18n.install(language)
    host = QWidget()
    column = QVBoxLayout(host)
    before = QPushButton("Before")
    tasks = TaskList()
    tasks.setFixedSize(width, 80)
    column.addWidget(before)
    column.addWidget(tasks)
    column.addWidget(QPushButton("After"))
    activated: list[dict[str, Any]] = []
    tasks.on_link = activated.append
    (action,) = present.ground_task_actions(candidate())
    task = present.HereTask(
        "Long presence check",
        present.TODO,
        "Locate the deposits and record their locations. " * 5,
        "todo",
        actions=(action,),
    )
    try:
        tasks.show_todo(present.here_todo([task], []))
        host.show()
        host.activateWindow()
        before.setFocus()
        app.processEvents()
        row = tasks.rows[0]["widget"]
        for _ in range(8):
            QTest.keyClick(app.focusWidget(), Qt.Key.Key_Tab)
            app.processEvents()
            if row.hasFocus():
                break
        assert row.hasFocus()
        QTest.keyClick(row, Qt.Key.Key_Return)
        assert not activated
        QTest.keyClick(row, Qt.Key.Key_Tab)
        app.processEvents()
        top, bottom = anchor_bounds(row, tasks)
        assert 0 <= top < bottom <= tasks.viewport().height()
        context_top, context_bottom = anchor_bounds(row, tasks, include_context=True)
        if context_bottom - context_top + 4 <= tasks.viewport().height():
            assert 0 <= context_top < context_bottom <= tasks.viewport().height()
        QTest.keyClick(row, Qt.Key.Key_Return)
        app.processEvents()
        assert activated == [action.describe()]
        tasks.setFixedWidth(340 if width == 620 else 620)
        app.processEvents()
        top, bottom = anchor_bounds(row, tasks)
        assert row.hasFocus() and 0 <= top < bottom <= tasks.viewport().height()
        assert tasks.rows[0]["links"][0]["context"].startswith(BODY)
        tasks.show_todo(present.here_todo([task], []))
        assert tasks.rows[0]["widget"] is row
    finally:
        host.close()
        host.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        i18n.install("fr")


def test_an_unknown_address_renders_a_reason_without_an_active_anchor() -> None:
    app = QApplication.instance() or QApplication([])
    tasks = TaskList()
    action = present.GroundTaskAction(None, SUPPORT, BODY, True)
    task = present.HereTask("Missing identity", present.TODO, "Keep the task", "todo", actions=(action,))
    try:
        tasks.show_todo(present.here_todo([task], []))
        row = tasks.rows[0]["widget"]
        assert "<a " not in row.text()
        document = QTextDocument()
        document.setHtml(row.text())
        assert BODY in document.toPlainText()
        assert i18n.tr("L'adresse du système d'appui n'est pas connue.") in document.toPlainText()
        assert not row.textInteractionFlags() & Qt.TextInteractionFlag.LinksAccessibleByKeyboard
    finally:
        tasks.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
