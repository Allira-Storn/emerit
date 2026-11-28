# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Context changes and delayed writes preserve only their own unsaved ground entry."""

from __future__ import annotations

import threading
from typing import Any

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from emerit import ground, i18n
from emerit.app import ground_qt
from emerit.journal.status import SurfaceStatus
from emerit.storage import db, repo
from tests.test_ground_entry import _line, _refresh
from tests.test_ground_same_location import ADDRESS, BODY, STAMP, _rows, survey  # noqa: F401

OTHER_BODY = "Synthetic 4"


def _body(main: Any, panel: Any) -> int:
    conn = db.connect(main.engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.upsert_body(
            conn, ADDRESS, "Synthetic", 4, OTHER_BODY, "Rocky body", "rocky", True, 1200, 0.12, STAMP, "journal"
        )
        repo.upsert_body_mining_locations(conn, ADDRESS, "Synthetic", 4, OTHER_BODY, 8, STAMP, "journal")
        conn.commit()
    finally:
        conn.close()
    _refresh(main, panel)
    return next(i for i in range(panel.bodies.count()) if panel.bodies.tabText(i).startswith(OTHER_BODY))


def _question(monkeypatch: pytest.MonkeyPatch, answer: Any) -> list[tuple[Any, ...]]:
    calls: list[tuple[Any, ...]] = []

    class Question(QMessageBox):
        @staticmethod
        def question(*args: Any) -> Any:
            calls.append(args)
            return answer

    monkeypatch.setattr(ground_qt, "QMessageBox", Question)
    return calls


def _draft(panel: Any) -> tuple[Any, ...]:
    return panel._draft_signature(), panel._form_baseline, panel.proposal, panel.other_ores.isChecked()


def _fill(panel: Any) -> None:
    panel.number.setValue(6)
    panel.coordinates.setText("1.02 / 2.03")
    panel.state.setCurrentIndex(panel.state.findData("exhausted"))
    panel.note.setText("An unsaved observation")
    panel.ore_checks["iridium"].setChecked(True)
    panel.commodity.setEditText("Custom mineral")


def _wait_entry(panel: Any) -> None:
    for _ in range(100):
        if not panel._pending_form:
            break
        QTest.qWait(20)
    assert not panel._pending_form


def test_folded_form_keeps_actions_and_opens_on_intent_or_rhino(survey: Any) -> None:  # noqa: F811
    main, panel, *_ = survey
    panel.form_toggle.setChecked(False)
    assert not panel.form_body.isVisible()
    assert panel.edit_button.isVisible() and panel.new_deposit_button.isVisible() and panel.new_button.isVisible()
    assert not panel.new_deposit_button.isEnabled()
    assert panel.here.text() == i18n.tr("Ma position")
    status = SurfaceStatus(STAMP, BODY, 1.0, 2.0, 0, 90, 1_200_000, "srv")
    main.engine.surface_status = lambda: status
    panel._render()
    assert not panel.form_toggle.isChecked()  # A tick respects an intentional fold.
    panel._form_override = None  # A new context follows the Rhino until the user makes a choice.
    panel._render()
    assert panel.form_toggle.isChecked() and panel.new_deposit_button.isEnabled()
    panel.form_toggle.setChecked(False)
    panel.table.selectRow(_line(panel, 17))
    panel.edit_button.click()
    assert panel.form_toggle.isChecked() and panel.editing.number == 17


def test_body_navigation_restores_raw_fields_baseline_and_fold_without_writing(
    survey: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    main, panel, *_ = survey
    other = _body(main, panel)
    before = _rows(main)
    calls = _question(monkeypatch, QMessageBox.StandardButton.No)
    _fill(panel)
    panel.form_toggle.setChecked(False)
    original = _draft(panel)
    panel.bodies.setCurrentIndex(other)
    assert panel.body == OTHER_BODY and not panel.note.text() and not calls
    panel.note.setText("Other body's draft")
    other_signature = _draft(panel)
    panel.bodies.setCurrentIndex(0)
    assert _draft(panel) == original and not panel.form_toggle.isChecked()
    panel._new_form()
    assert _draft(panel) == original and len(calls) == 1
    assert calls[0][-1] == QMessageBox.StandardButton.No
    panel.bodies.setCurrentIndex(other)
    assert _draft(panel) == other_signature and _rows(main) == before


def test_system_waiting_can_repeat_and_restores_the_same_draft(survey: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    main, panel, *_ = survey
    calls = _question(monkeypatch, QMessageBox.StandardButton.No)
    _fill(panel)
    before, original = _rows(main), _draft(panel)
    panel.show_waiting("Other system")
    panel.show_waiting("Other system")
    panel.show_system(9999, "Other system")
    panel.show_system(ADDRESS, "Synthetic")
    assert _draft(panel) == original and not calls and _rows(main) == before
    _refresh(main, panel)
    assert _draft(panel) == original and not calls


def test_replacement_declined_preserves_fields_and_proposed_number_only_retargets(
    survey: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    _, panel, *_ = survey
    calls = _question(monkeypatch, QMessageBox.StandardButton.No)
    _fill(panel)
    original = _draft(panel)
    panel.edit_line(_line(panel, 17))
    assert _draft(panel) == original and len(calls) == 1
    home = next(row for row in panel.rows if row.get("number") == 18)
    assert not panel.new_deposit(home)
    assert _draft(panel) == original and len(calls) == 2
    panel.new_button.click()
    assert _draft(panel) == original and len(calls) == 3
    panel.edit_line(_line(panel, 7))
    assert panel.number.value() == 7 and len(calls) == 3
    assert panel._draft_signature()[5:] == original[0][5:]
    calls = _question(monkeypatch, QMessageBox.StandardButton.Yes)
    panel.new_button.click()
    assert not panel._form_dirty() and not panel.note.text() and not panel.deposits and len(calls) == 1


def test_same_edited_object_keeps_its_modified_entry(survey: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    _, panel, parent, *_ = survey
    calls = _question(monkeypatch, QMessageBox.StandardButton.No)
    panel.edit_line(_line(panel, 17))
    panel.note.setText("Modified parent")
    original = _draft(panel)
    panel.edit_line(_line(panel, 17))
    assert _draft(panel) == original and not calls
    panel.clear_form()
    panel.unfolded.add(ground.spot_home(parent))
    panel._render()
    panel.edit_line(_line(panel, 17, "A"))
    panel.note.setText("Modified physical deposit")
    original = _draft(panel)
    panel.edit_line(_line(panel, 17, "A"))
    assert _draft(panel) == original and not calls


def test_my_position_replacement_is_explicit_and_keeps_other_fields(
    survey: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    main, panel, *_ = survey
    status = SurfaceStatus(STAMP, BODY, 1.4, 2.5, 0, 90, 1_200_000, "srv")
    main.engine.surface_status = lambda: status
    _fill(panel)
    original = _draft(panel)
    calls = _question(monkeypatch, QMessageBox.StandardButton.No)
    panel.take_here()
    assert _draft(panel) == original and len(calls) == 1
    assert calls[0][1] == i18n.tr(ground_qt.REPLACE_POSITION_TITLE)
    _question(monkeypatch, QMessageBox.StandardButton.Yes)
    panel.take_here()
    assert panel.coordinates.text() == ground_qt.coordinates_text(status.latitude, status.longitude)
    assert panel.number.value() == 6 and panel.note.text() == original[0][7]
    assert tuple(panel.deposits) == original[0][9]


@pytest.mark.parametrize("fail", [False, True])
@pytest.mark.parametrize("return_early", [False, True])
def test_pending_write_returns_only_to_its_own_suspended_draft(
    survey: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    fail: bool,
    return_early: bool,  # noqa: F811
) -> None:
    main, panel, *_ = survey
    other = _body(main, panel)
    main.engine.background_writes = True
    entered, release = threading.Event(), threading.Event()

    def barrier(conn: Any) -> None:
        entered.set()
        assert release.wait(10)

    main.engine._write("synthetic barrier", barrier)
    assert entered.wait(5)
    if fail:

        def reject(*args: Any) -> None:
            raise OSError("Synthetic entry failure")

        monkeypatch.setattr(repo, "save_ground_spot", reject)
    panel.number.setValue(6)
    panel.note.setText("First pending entry")
    original = _draft(panel)
    panel.save()
    assert panel._pending_form and not panel.save_button.isEnabled()
    panel.bodies.setCurrentIndex(other)
    panel.note.setText("Unrelated new entry")
    other_signature = _draft(panel)
    if return_early:
        panel.bodies.setCurrentIndex(0)
        assert _draft(panel) == original
    try:
        release.set()
        assert main.engine.flush_writes(10)
        _wait_entry(panel)
        assert not panel._pending_form and panel.save_button.isEnabled()
        if not return_early:
            assert _draft(panel) == other_signature and not panel.message.text()
            panel.bodies.setCurrentIndex(0)
        if fail:
            assert (
                _draft(panel) == original
                and i18n.tr("L'enregistrement n'a pas abouti.") in panel.message.text()
                and "Synthetic entry failure" not in panel.message.text()
            )
            assert panel.form_toggle.isChecked()
        else:
            assert not panel.note.text() and not panel.number.value() and not panel._form_dirty()
            assert (ADDRESS, BODY) not in panel._drafts
        panel.bodies.setCurrentIndex(other)
        assert _draft(panel) == other_signature
    finally:
        release.set()


def test_delete_another_row_never_clears_the_current_draft(survey: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    main, panel, *_ = survey
    _question(monkeypatch, QMessageBox.StandardButton.Yes)
    _fill(panel)
    original = _draft(panel)
    spot = next(row["spot"] for row in panel.rows if row.get("number") == 18)
    panel.delete_spot(spot)
    _refresh(main, panel)
    assert _draft(panel) == original and {row["number"] for row in _rows(main)[0]} == {17}


def test_failed_delete_keeps_edited_entry_and_reports_its_write_handle(
    survey: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    main, panel, *_ = survey
    panel.edit_line(_line(panel, 18))
    panel.note.setText("Keep edited object on failure")
    original, before = _draft(panel), _rows(main)
    _question(monkeypatch, QMessageBox.StandardButton.Yes)

    def reject(*args: Any) -> None:
        raise OSError("Synthetic deletion failure")

    monkeypatch.setattr(repo, "delete_ground_spot", reject)
    main.engine.background_writes = True
    panel.delete()
    assert main.engine.flush_writes(10)
    _wait_entry(panel)
    assert _draft(panel) == original and _rows(main) == before
    assert (
        i18n.tr("L'enregistrement n'a pas abouti.") in panel.message.text()
        and "Synthetic deletion failure" not in panel.message.text()
    )
    QApplication.processEvents()


@pytest.mark.parametrize("kind", ["parent", "child", "new_child"])
def test_removed_suspended_identity_cannot_succeed_and_erase_a_draft(
    survey: Any,  # noqa: F811
    kind: str,
) -> None:
    main, panel, parent, child, *_ = survey
    other = _body(main, panel)
    panel.unfolded.add(ground.spot_home(parent))
    panel._render()
    if kind == "parent":
        panel.edit_line(_line(panel, 17))
    elif kind == "child":
        panel.edit_line(_line(panel, 17, "A"))
    else:
        home = next(row for row in panel.rows if row.get("number") == 17)
        panel.new_deposit(home, (1.04, 2.05), "iridium")
    panel.note.setText("Preserve this draft after deletion elsewhere")
    original = _draft(panel)
    panel.bodies.setCurrentIndex(other)
    conn = db.connect(main.engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        if kind == "child":
            repo.delete_ground_deposit(conn, child)
        else:
            repo.delete_ground_spot(conn, parent)
        conn.commit()
    finally:
        conn.close()
    _refresh(main, panel)
    before = _rows(main)
    panel.bodies.setCurrentIndex(0)
    assert _draft(panel) == original
    panel.save()
    _refresh(main, panel)
    assert _draft(panel) == original and _rows(main) == before
    reason = (
        "Ce gisement ne figure pas dans les derniers relevés reçus pour ce corps."
        if kind == "child"
        else "Cet emplacement ne figure pas dans les derniers relevés reçus pour ce corps."
    )
    assert i18n.tr(reason) in panel.message.text() and panel.form_toggle.isChecked()


def test_foreign_parent_or_deposit_cannot_be_modified_or_used_as_a_parent(survey: Any) -> None:  # noqa: F811
    from emerit.i18n import Refusal

    main, panel, parent, child, *_ = survey
    _body(main, panel)
    before = _rows(main)
    with pytest.raises(Refusal):
        main.engine.save_ground_spot(ADDRESS, OTHER_BODY, parent, 17, 1, 2, [], None, "Wrong body")
    with pytest.raises(Refusal):
        main.engine.save_ground_deposit(ADDRESS, OTHER_BODY, child, None, 1, 2, "iridium", None, "Wrong body")
    with pytest.raises(Refusal):
        main.engine.save_ground_deposit(ADDRESS, OTHER_BODY, None, parent, 1, 2, "iridium", None, "Wrong parent")
    with pytest.raises(Refusal):
        main.engine.delete_ground_spot(9999, parent)
    with pytest.raises(Refusal):
        main.engine.delete_ground_deposit(9999, child)
    assert _rows(main) == before


def test_tab_reveals_every_ore_through_both_bounded_scroll_areas(survey: Any) -> None:  # noqa: F811
    """Keep every ore reachable through the form's single scrolling owner."""
    from PySide6.QtWidgets import QScrollArea

    main, panel, *_ = survey
    QApplication.setActiveWindow(main)
    panel._open_form()
    panel.form_scroll.setFixedHeight(panel.form_scroll.minimumHeight())
    panel.other_ores.setChecked(True)
    QApplication.processEvents()
    QApplication.processEvents()
    assert not panel.form_scroll.widget().findChildren(QScrollArea)
    checks = set(panel.ore_checks.values())
    first = next(iter(panel.ore_checks.values()))
    first.setFocus()
    seen = set()
    for _ in range(len(checks) + 40):
        QTest.qWait(10)
        focused = QApplication.focusWidget()
        assert focused is not None
        if focused in checks:
            seen.add(focused)
            point = focused.mapTo(panel.form_scroll.viewport(), QPoint(0, 0))
            assert 0 <= point.y() and point.y() + focused.height() <= panel.form_scroll.viewport().height()
            assert panel.save_button.isVisible()
        if seen == checks:
            break
        QTest.keyClick(focused, Qt.Key.Key_Tab)
    assert seen == checks


def test_harvest_updates_an_open_capture_suggestion_without_reloading_edited_fields(survey: Any) -> None:  # noqa: F811
    main, panel, *_ = survey
    other = _body(main, panel)
    conn = db.connect(main.engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.insert_ground_capture(conn, STAMP, ADDRESS, BODY, 3.002, 4.002, 1_200_000)
        conn.commit()
    finally:
        conn.close()
    _refresh(main, panel)
    entry, capture = next((entry, child) for entry, child in panel.lines if (child or {}).get("kind") == ground.CAPTURE)
    panel.qualify(entry, capture)
    assert panel.proposal is None
    panel.note.setText("Unfinished screenshot note")
    panel.commodity.setEditText("Custom mineral")
    signature, baseline = panel._draft_signature(), panel._form_baseline
    conn = db.connect(main.engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.insert_ground_sample(
            conn,
            "2026-10-07T12:03:00Z",
            "harvest",
            ADDRESS,
            BODY,
            3.001,
            4.001,
            0,
            90,
            1_200_000,
            "srv",
            "iridium",
            1,
        )
        conn.commit()
    finally:
        conn.close()
    _refresh(main, panel)
    assert panel.proposal["kind"] == ground.SAME and panel.proposal["commodity"] == "iridium"
    assert (panel._draft_signature(), panel._form_baseline) == (signature, baseline)
    panel.bodies.setCurrentIndex(other)
    panel.bodies.setCurrentIndex(0)
    assert panel.proposal["kind"] == ground.SAME
    assert (panel._draft_signature(), panel._form_baseline) == (signature, baseline)
    panel.add_apart()
    _refresh(main, panel)
    panel.bodies.setCurrentIndex(other)
    panel.bodies.setCurrentIndex(0)
    assert panel.proposal is None and panel._proposal_dismissed
    assert (panel._draft_signature(), panel._form_baseline) == (signature, baseline)
