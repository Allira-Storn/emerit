# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Native session and range links consult captured local observations without changing guidance."""

from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QTextDocument
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import ground, i18n
from emerit.app import guide_qt, present
from emerit.journal.status import SurfaceStatus
from emerit.storage import db, repo
from tests import test_ground_navigation as navigation
from tests.test_ground_navigation import BODY, NAMES, OTHER, STAMP, A, B, move

window = navigation.window
LINE = {"text": "Synthetic range warning, 4.7 km", "tip": "Estimated distance", "tone": "danger"}


def range_context(window: Any, monkeypatch: pytest.MonkeyPatch) -> list[SurfaceStatus]:
    """Supply a coherent synthetic observation without loading a journal or Status file."""
    position = [SurfaceStatus(STAMP, BODY, 1.0, 2.0, 0.0, 90.0, 1_200_000.0, "srv")]
    vehicle = next(iter(window.engine.rules.rhino.vehicles))
    monkeypatch.setattr(
        window.engine.live,
        "sortie",
        lambda: {"vehicle": vehicle, "system_address": A, "body": BODY, "launched_at": STAMP},
    )
    monkeypatch.setattr(window.engine, "surface_status", lambda: position[0])
    monkeypatch.setattr(window.engine, "rigs_recovered", lambda: False)
    window.here._show_rigs(LINE)
    QApplication.processEvents()
    return position


@pytest.mark.parametrize("language", ["fr", "en"])
def test_range_native_anchor_opens_its_captured_body_locally(
    window: Any, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    i18n.install(language)
    range_context(window, monkeypatch)
    calls: list[Any] = []
    monkeypatch.setattr(window.guide, "go_to", calls.append)
    label = window.here.rigs_ground_link
    assert label.isVisible() and BODY in label.toolTip() and NAMES[A] in label.accessibleName()
    assert window.here.verdict_rigs.text() == LINE["text"]
    label.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(label, Qt.Key.Key_Tab)
    QApplication.processEvents()
    assert label.hasFocus()
    # Moving after rendering cannot lend the captured action another system.
    move(window, B)
    QTest.keyClick(label, Qt.Key.Key_Return)
    QApplication.processEvents()
    assert window.tabs.currentWidget() is window.consulted
    assert window.consulted.guide_address == A and window.consulted.ground_panel.body == BODY
    assert not window.consulted.guide_allows_enrichment()
    assert calls == window.enrichment_calls == []


def test_unchanged_timer_updates_preserve_the_selected_native_anchor(
    window: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    range_context(window, monkeypatch)
    label = window.here.rigs_ground_link
    activated: list[str] = []
    label.linkActivated.disconnect()
    label.linkActivated.connect(activated.append)
    label.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(label, Qt.Key.Key_Tab)
    QApplication.processEvents()
    text = label.text()
    monkeypatch.setattr(window.engine, "rig_range", lambda status=None: object())
    monkeypatch.setattr(present, "rig_range_line", lambda *args, **kwargs: dict(LINE))
    for _ in range(3):
        window.here._refresh_rigs()
        QApplication.processEvents()
        assert label is window.here.rigs_ground_link and label.text() == text and label.hasFocus()
    QTest.keyClick(label, Qt.Key.Key_Return)
    assert activated == ["open_ground"]


@pytest.mark.parametrize("body", [None, OTHER])
def test_missing_or_contradictory_range_body_has_a_visible_reason_without_an_anchor(
    window: Any, monkeypatch: pytest.MonkeyPatch, body: str | None
) -> None:
    position = range_context(window, monkeypatch)
    position[0] = replace(position[0], body=body)
    window.here._show_rigs(LINE)
    label = window.here.rigs_ground_link
    assert label.isVisible() and i18n.tr("Au sol indisponible : corps incertain") in label.text()
    assert "<a " not in label.text() and label.focusPolicy() == Qt.FocusPolicy.NoFocus
    assert window.here._rigs_ground_action is None and window.here.verdict_rigs.text() == LINE["text"]
    window.here._follow_rigs_ground("open_ground")
    assert window.here.facet() != "ground" and not window.enrichment_calls


@pytest.mark.parametrize("vehicle", [None, "test_scarab", "test_scorpion"])
def test_other_vehicles_or_no_sortie_do_not_gain_a_range_access(
    window: Any, monkeypatch: pytest.MonkeyPatch, vehicle: str | None
) -> None:
    range_context(window, monkeypatch)
    monkeypatch.setattr(
        window.engine.live,
        "sortie",
        lambda: {"vehicle": vehicle, "system_address": A, "body": BODY} if vehicle else None,
    )
    window.here._show_rigs(LINE)
    assert window.here.rigs_ground_link.isHidden() and window.here._rigs_ground_action is None
    assert window.here.verdict_rigs.text() == LINE["text"]


def test_recovered_range_keeps_its_consultation_and_undo_control(window: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    range_context(window, monkeypatch)
    original_tip = window.here.rigs_recovered.toolTip()
    monkeypatch.setattr(window.engine, "rigs_recovered", lambda: True)
    window.here._show_rigs(None)
    assert window.here.verdict_rigs_row.isVisible() and window.here.rigs_ground_link.isVisible()
    assert window.here._rigs_ground_action.body_name == BODY
    assert window.here.rigs_recovered.isVisible() and window.here.rigs_recovered.toolTip() != original_tip
    monkeypatch.setattr(window.engine, "rigs_recovered", lambda: False)
    window.here._show_rigs(None)
    assert window.here.verdict_rigs_row.isHidden() and window.here.rigs_ground_link.isHidden()
    assert window.here._rigs_ground_action is None and not window.here._rigs_timer.isActive()


@pytest.mark.parametrize("language", ["fr", "en"])
def test_session_keeps_two_distinct_native_actions_in_the_same_task(window: Any, language: str) -> None:
    i18n.install(language)
    tasks = window.here.here_tasks
    action = present.GroundTaskAction(A, NAMES[A], BODY)
    spot = SimpleNamespace(body=OTHER, latitude=1.0, longitude=2.0, id=11, number=2, deposits=())
    view = present.here_todo(
        [present.HereTask("Synthetic mining session", present.INFO, "36 t", "done", "session", actions=(action,))],
        [],
    )
    group = next(group for group in view["groups"] if group["tasks"])
    guide_qt.mining_link(
        view, SimpleNamespace(nearest_workable_spot=lambda address: {"spot": spot, "radius": 1200.0}), A, NAMES[A]
    )
    legacy = group["tasks"][0]["link"]
    assert legacy["context"] == OTHER and legacy["step"].body == OTHER
    tasks.show_todo(view)
    activated: list[dict[str, Any]] = []
    tasks.on_link = activated.append
    QApplication.processEvents()
    row = tasks.rows[0]["widget"]
    assert group["count"] == 1 and tasks.rows[0]["detail"] == "36 t"
    row.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(row, Qt.Key.Key_Tab)
    QTest.keyClick(row, Qt.Key.Key_Return)
    QTest.keyClick(row, Qt.Key.Key_Tab)
    QTest.keyClick(row, Qt.Key.Key_Return)
    QTest.keyClick(row, Qt.Key.Key_Backtab)
    QTest.keyClick(row, Qt.Key.Key_Return)
    assert activated == [action.describe(), legacy, action.describe()]
    document = QTextDocument()
    document.setHtml(row.text())
    assert BODY in document.toPlainText() and OTHER in document.toPlainText()


def test_unavailable_session_reason_is_visible_escaped_and_not_focusable(window: Any) -> None:
    tasks = window.here.here_tasks
    reason = "Au sol indisponible : corps incertain <synthetic>"
    tasks.show_todo(
        present.here_todo(
            [present.HereTask("Synthetic session", present.INFO, "36 t", "done", "session", notice=reason)], []
        )
    )
    row = tasks.rows[0]["widget"]
    document = QTextDocument()
    document.setHtml(row.text())
    assert reason in document.toPlainText() and "&lt;synthetic&gt;" in row.text()
    assert "<a " not in row.text() and not row.textInteractionFlags() & Qt.TextInteractionFlag.LinksAccessibleByKeyboard


def test_range_and_access_use_the_same_position_even_if_status_changes_during_calculation(
    window: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    position = range_context(window, monkeypatch)
    original = position[0]
    observed: list[SurfaceStatus] = []

    def calculate(status: SurfaceStatus | None = None) -> Any:
        observed.append(status)
        position[0] = replace(original, body=OTHER)
        return object()

    monkeypatch.setattr(window.engine, "rig_range", calculate)
    rigs, access, status = window.here._rig_reading(A, NAMES[A])
    assert rigs is not None and observed == [original] and status is original
    assert access.action.body_name == BODY
    window.here._show_rigs(LINE, access=access, captured=True)
    assert window.here._rigs_ground_action.body_name == BODY


@pytest.mark.parametrize("changed_system", [False, True])
def test_a_sortie_or_visit_change_during_range_calculation_cannot_create_a_mismatched_link(
    window: Any, monkeypatch: pytest.MonkeyPatch, changed_system: bool
) -> None:
    range_context(window, monkeypatch)
    active = window.engine.live.sortie()
    monkeypatch.setattr(window.engine.live, "sortie", lambda: dict(active))

    def calculate(status: SurfaceStatus | None = None) -> Any:
        if changed_system:
            move(window, B)
        else:
            active["body"] = OTHER
        return object()

    monkeypatch.setattr(window.engine, "rig_range", calculate)
    rigs, access, _status = window.here._rig_reading(A, NAMES[A])
    assert rigs is not None and access is not None and access.action is None
    reason = "Au sol indisponible : système inconnu" if changed_system else "Au sol indisponible : corps incertain"
    assert access.reason == i18n.tr(reason)
    window.here._show_rigs(LINE, access=access, captured=True)
    assert window.here._rigs_ground_action is None and "<a " not in window.here.rigs_ground_link.text()
    assert window.here.verdict_rigs.text() == LINE["text"]


def test_worker_and_timer_keep_the_same_frozen_position_age(window: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    position = range_context(window, monkeypatch)
    position[0] = replace(position[0], at="2026-10-08T09:58:00Z")
    rigs = ground.RigRange(1, 4700.0, "alert", 4500.0, 3500.0, 4200.0)
    monkeypatch.setattr(window.engine, "rig_range", lambda status=None: rigs)
    payload = window.here._compute_guide(window.here._guide_key())
    expected = present.rig_range_line(rigs, window.engine.clock(), position_age=120.0)
    assert payload["banner"]["rigs"] == expected
    window.here._apply_banner(payload["banner"])
    worker_text = window.here.verdict_rigs.text()
    window.here._refresh_rigs()
    assert window.here.verdict_rigs.text() == worker_text == expected["text"]


def test_later_recovery_on_another_body_cannot_reuse_an_old_worker_destination(
    window: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_recovery = window.engine.rigs_recovered
    position = range_context(window, monkeypatch)
    monkeypatch.setattr(window.engine, "rigs_recovered", original_recovery)
    active = window.engine.live.sortie()
    monkeypatch.setattr(window.engine.live, "sortie", lambda: dict(active))
    vehicle = next(iter(window.engine.rules.rhino.vehicles))
    window.engine.live.feed_events([{"timestamp": STAMP, "event": "LaunchSRV", "SRVType": vehicle, "Body": BODY}])
    conn = db.connect(window.engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(
            conn,
            ground.RIG_RECOVERY_META_KEY,
            json.dumps({"system_address": A, "body": OTHER, "launched_at": STAMP, "cutoff_at": STAMP}),
        )
        conn.commit()
    finally:
        conn.close()
    rigs, access, _status = window.here._rig_reading(A, NAMES[A])
    assert rigs is None and access.action.body_name == BODY and not original_recovery()
    active["body"] = OTHER
    position[0] = replace(position[0], body=OTHER)
    assert original_recovery()
    window.here._show_rigs(None, access=access, captured=True)
    assert window.here.rigs_recovered.isVisible() and window.here._rigs_ground_action is None
    assert "<a " not in window.here.rigs_ground_link.text()
    assert window.here.verdict_rigs.text() == i18n.tr(guide_qt.RIGS_RECOVERED_STATUS)
