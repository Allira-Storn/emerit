# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Direct mineral choices, numbered draft slots and per-deposit depletion stay local and lossless."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import ground, i18n
from emerit.app import ground_qt
from emerit.storage import db, repo
from tests.test_ground_same_location import ADDRESS, BODY, STAMP, _rows, survey  # noqa: F401


def _refresh(main: Any, panel: Any) -> None:
    assert main.engine.flush_writes(10)
    panel._apply(main.engine.ground_view(ADDRESS))
    QApplication.processEvents()


def _line(panel: Any, number: int, letter: str | None = None) -> int:
    return next(
        row
        for row, (entry, child) in enumerate(panel.lines)
        if entry.get("number") == number and (child or {}).get("letter") == letter
    )


def _selected(panel: Any) -> set[str]:
    return {deposit.commodity for deposit in panel.deposits}


def test_numbered_slots_are_drafts_and_do_not_claim_observations(survey: Any) -> None:  # noqa: F811
    main, panel, *_ = survey
    before = _rows(main)
    proposed = [row for row in panel.rows if row.get("proposed")]
    assert {row["number"] for row in proposed} == set(range(1, 20)) - {17, 18}
    assert all(not row.get("children") and row.get("latitude") is None and row.get("spot") is None for row in proposed)
    assert len([row for row in panel.rows if row.get("spot") is not None]) == 2
    first = _line(panel, 1)
    assert panel.table.item(first, ground_qt.STATE_COLUMN).text() == i18n.tr(ground_qt.PROPOSED_WORDS)
    assert panel.target(proposed[0]) is None and not panel.table.item(first, ground_qt.GO_COLUMN).text()
    panel.coordinates.setText("1.04 / 2.05")
    panel.note.setText("keep draft")
    panel.ore_checks["iridium"].setChecked(True)
    panel._cell_clicked(first, ground_qt.NUMBER_COLUMN)
    assert panel.number.value() == 1
    assert panel.coordinates.text() == "1.04 / 2.05" and panel.note.text() == "keep draft"
    assert _selected(panel) == {"iridium"} and _rows(main) == before
    panel.save()
    _refresh(main, panel)
    assert len(_rows(main)[0]) == 3 and len(_rows(main)[1]) == 1
    assert not next(row for row in panel.rows if row.get("number") == 1).get("proposed")


def test_unknown_total_and_out_of_range_notes_keep_manual_numbers(survey: Any) -> None:  # noqa: F811
    main, panel, *_ = survey
    main.engine.save_ground_spot(ADDRESS, BODY, None, 25, None, None, [], None, "beyond total")
    _refresh(main, panel)
    assert next(row for row in panel.rows if row.get("number") == 25)["spot"] is not None
    conn = db.connect(main.engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE bodies SET mining_locations = NULL WHERE system_address = ?", (ADDRESS,))
        conn.commit()
    finally:
        conn.close()
    _refresh(main, panel)
    assert not any(row.get("proposed") for row in panel.rows)
    assert panel.number_hint.isVisible() and panel.number_hint.text() == i18n.tr(ground_qt.UNKNOWN_NUMBERS_WORDS)
    panel.number.setValue(24)
    panel.save()
    _refresh(main, panel)
    assert {row["number"] for row in _rows(main)[0]} == {17, 18, 24, 25}


def test_checkboxes_are_multiple_for_locations_and_single_for_a_deposit(survey: Any) -> None:  # noqa: F811
    main, panel, *_ = survey
    panel.ore_checks["iridium"].setChecked(True)
    panel.ore_checks["monazite"].setChecked(True)
    assert _selected(panel) == {"iridium", "monazite"}
    panel.number.setValue(17)
    assert _selected(panel) == {"iridium", "monazite"}  # changing the parent cannot discard a draft
    panel.coordinates.setText("1.04 / 2.05")
    before = _rows(main)
    panel.save()
    assert panel.ore_validation.text() == i18n.tr(ground_qt.SINGLE_DEPOSIT_ORE_WORDS) and _rows(main) == before
    panel.ore_checks["alexandrite"].setChecked(True)
    assert _selected(panel) == {"alexandrite"}
    panel.ore_checks["iridium"].setChecked(True)
    assert _selected(panel) == {"iridium"}
    panel.save()
    _refresh(main, panel)
    children = next(row for row in panel.rows if row.get("number") == 17)["children"]
    assert [(child["letter"], child["commodity"]) for child in children] == [("A", "iridium"), ("B", "iridium")]


def test_custom_mineral_is_preserved_through_refresh_and_collapse(survey: Any) -> None:  # noqa: F811
    main, panel, *_ = survey
    panel.number.setValue(2)
    panel.ore_checks["iridium"].setChecked(True)
    panel.commodity.setEditText("Uncatalogued mineral")
    assert panel.other_ore_box.isVisible()
    panel.other_ores.setChecked(False)
    assert not panel.commodity.currentText() and _selected(panel) == {"iridium", "Uncatalogued mineral"}
    _refresh(main, panel)
    assert panel.ore_checks["Uncatalogued mineral"].isChecked()
    panel.save()
    _refresh(main, panel)
    noted = next(row for row in panel.rows if row.get("number") == 2)
    assert {deposit.commodity for deposit in noted["deposits"]} == {"iridium", "Uncatalogued mineral"}


def test_depletion_changes_only_one_noted_child_and_is_reversible(survey: Any) -> None:  # noqa: F811
    main, panel, parent, first, *_ = survey
    main.engine.save_ground_deposit(ADDRESS, BODY, None, parent, 1.04, 2.05, "iridium", "skip", "second unchanged")
    _refresh(main, panel)
    panel.unfolded.add(ground.spot_home(parent))
    panel._render()
    before_parents, before_children = _rows(main)
    for state in (Qt.CheckState.Checked, Qt.CheckState.Unchecked):
        row = _line(panel, 17, "A")
        panel.table.item(row, ground_qt.STATE_COLUMN).setCheckState(state)
        _refresh(main, panel)
        parents, children = _rows(main)
        assert parents == before_parents
        changed = next(child for child in children if child["id"] == first)
        original = next(child for child in before_children if child["id"] == first)
        assert {k: v for k, v in changed.items() if k != "state"} == {k: v for k, v in original.items() if k != "state"}
        assert changed["state"] == ("exhausted" if state == Qt.CheckState.Checked else None)
        assert next(child for child in children if child["id"] != first) == next(
            child for child in before_children if child["id"] != first
        )
        assert [(c["letter"], c["commodity"]) for e in panel.rows if e.get("number") == 17 for c in e["children"]] == [
            ("A", "iridium"),
            ("B", "iridium"),
        ]


def test_harvest_depletion_keeps_letter_and_history(survey: Any) -> None:  # noqa: F811
    main, panel, *_ = survey
    conn = db.connect(main.engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.insert_ground_sample(
            conn, STAMP, "harvest", ADDRESS, BODY, 3.0, 4.0, 0, 90, 620000.0, "srv", "iridium", 11
        )
        conn.commit()
    finally:
        conn.close()
    _refresh(main, panel)
    home = next(row for row in panel.rows if row.get("number") == 18)
    panel.unfolded.add(home["key"])
    panel._render()
    before = home["children"]
    assert len(before) == 1 and before[0]["letter"] == "A" and before[0]["deposit"] is None
    panel.table.item(_line(panel, 18, "A"), ground_qt.STATE_COLUMN).setCheckState(Qt.CheckState.Checked)
    _refresh(main, panel)
    after = next(row for row in panel.rows if row.get("number") == 18)["children"]
    assert len(after) == 1 and after[0]["letter"] == "A" and after[0]["state"] == "exhausted"
    assert after[0]["harvest"] == before[0]["harvest"] and after[0]["samples"] == before[0]["samples"]
    panel.table.item(_line(panel, 18, "A"), ground_qt.STATE_COLUMN).setCheckState(Qt.CheckState.Unchecked)
    _refresh(main, panel)
    after = next(row for row in panel.rows if row.get("number") == 18)["children"]
    assert len(after) == 1 and after[0]["letter"] == "A" and after[0]["state"] is None


def test_failed_depletion_keeps_saved_state_and_allows_retry(survey: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    main, panel, parent, *_ = survey
    panel.unfolded.add(ground.spot_home(parent))
    panel._render()
    before = _rows(main)
    main.engine.background_writes = True
    entered, release = threading.Event(), threading.Event()

    def reject(*args: Any) -> None:
        entered.set()
        assert release.wait(5)
        raise OSError("synthetic failure")

    monkeypatch.setattr(repo, "save_ground_deposit", reject)
    row = _line(panel, 17, "A")
    panel.table.item(row, ground_qt.STATE_COLUMN).setCheckState(Qt.CheckState.Checked)
    assert panel._pending_states and _rows(main) == before
    assert panel.table.item(row, ground_qt.STATE_COLUMN).checkState() == Qt.CheckState.Unchecked
    assert entered.wait(5)
    panel._apply(main.engine.ground_view(ADDRESS))  # another refresh cannot acknowledge this pending write
    assert panel._pending_states
    release.set()
    assert main.engine.flush_writes(10)
    assert main.engine.write_failure is None  # a later successful write cannot erase the handle's failure
    QTest.qWait(80)
    assert not panel._pending_states and _rows(main) == before
    assert (
        i18n.tr("La modification n'a pas abouti.") in panel.line_results.text()
        and "synthetic failure" not in panel.line_results.text()
    )
    assert panel.table.item(row, ground_qt.STATE_COLUMN).flags() & Qt.ItemFlag.ItemIsEnabled


@pytest.mark.parametrize("physical", [False, True])
def test_failed_form_write_keeps_the_draft(survey: Any, monkeypatch: pytest.MonkeyPatch, physical: bool) -> None:  # noqa: F811
    main, panel, *_ = survey
    main.engine.background_writes = True
    panel.number.setValue(17 if physical else 4)
    panel.coordinates.setText("1.06 / 2.07")
    panel.ore_checks["iridium"].setChecked(True)
    panel.note.setText("keep this note")
    signature = panel._draft_signature()
    before = _rows(main)

    def reject(*args: Any) -> None:
        raise OSError("synthetic failure")

    monkeypatch.setattr(repo, "save_ground_deposit" if physical else "save_ground_spot", reject)
    panel.save()
    assert main.engine.flush_writes(10)
    QTest.qWait(80)
    assert panel._draft_signature() == signature and _rows(main) == before
    assert (
        panel.save_button.isEnabled()
        and i18n.tr("L'enregistrement n'a pas abouti.") in panel.message.text()
        and "synthetic failure" not in panel.message.text()
    )


def test_late_success_cannot_clear_a_new_draft(survey: Any) -> None:  # noqa: F811
    main, panel, *_ = survey
    main.engine.background_writes = True
    entered, release = threading.Event(), threading.Event()

    def wait_for_release(conn: Any) -> None:
        entered.set()
        assert release.wait(5)

    main.engine._write("synthetic barrier", wait_for_release)
    assert entered.wait(5)
    panel.number.setValue(17)
    panel.coordinates.setText("1.06 / 2.07")
    panel.ore_checks["iridium"].setChecked(True)
    panel.save()
    assert panel._pending_form and _selected(panel) == {"iridium"}
    panel.clear_form()
    panel.number.setValue(6)
    panel.note.setText("new draft")
    panel.ore_checks["alexandrite"].setChecked(True)
    signature = panel._draft_signature()
    release.set()
    assert main.engine.flush_writes(10)
    QTest.qWait(80)
    assert panel._draft_signature() == signature and panel._focus is None
    assert len(_rows(main)[1]) == 2 and panel.save_button.isEnabled()


def test_custom_choice_and_checkbox_have_one_physical_mineral(survey: Any) -> None:  # noqa: F811
    main, panel, *_ = survey
    home = next(row for row in panel.rows if row.get("number") == 17)
    panel.new_deposit(home, (1.06, 2.07), "iridium")
    assert panel.ore_checks["iridium"].isChecked()
    panel.commodity.setEditText("Custom mineral")
    assert not _selected(panel) and not panel.ore_checks["iridium"].isChecked()
    panel.ore_checks["monazite"].setChecked(True)
    assert not panel.commodity.currentText() and _selected(panel) == {"monazite"}
    panel.save()
    _refresh(main, panel)
    assert _rows(main)[1][-1]["commodity"] == "monazite"


def test_two_state_writes_deliver_unique_views_and_release_their_callbacks(
    survey: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from emerit.app.qt import MainWindow

    main, panel, parent, *_ = survey
    main.engine.save_ground_deposit(ADDRESS, BODY, None, parent, 1.04, 2.05, "iridium", None, "second")
    _refresh(main, panel)
    panel.unfolded.add(ground.spot_home(parent))
    panel._render()
    main.engine.background_writes = True
    main._appliers = {}
    pending: dict[str, Any] = {}

    def request(name: str, compute: Any, apply: Any) -> None:
        main._appliers[name] = apply
        pending[name] = compute

    monkeypatch.setattr(main, "_request_view", request)
    monkeypatch.setattr(main, "_request_once", lambda *args: MainWindow._request_once(main, *args), raising=False)
    for letter in ("A", "B"):
        panel.table.item(_line(panel, 17, letter), ground_qt.STATE_COLUMN).setCheckState(Qt.CheckState.Checked)
    assert main.engine.flush_writes(10)
    for _ in range(100):
        if len(pending) == 2:
            break
        QTest.qWait(20)
    assert len(pending) == 2 and len(panel._pending_states) == 2
    for name, compute in pending.items():
        main._appliers[name](compute())
    assert not main._appliers and not panel._pending_states
    assert all(panel.lines[_line(panel, 17, letter)][1]["state"] == "exhausted" for letter in ("A", "B"))


def test_completed_state_from_previous_system_does_not_request_its_view(
    survey: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main, panel, parent, *_ = survey
    main.engine.background_writes = True
    entered, release = threading.Event(), threading.Event()

    def barrier(conn: Any) -> None:
        entered.set()
        assert release.wait(5)

    main.engine._write("synthetic barrier", barrier)
    assert entered.wait(5)
    panel.unfolded.add(ground.spot_home(parent))
    panel._render()
    panel.table.item(_line(panel, 17, "A"), ground_qt.STATE_COLUMN).setCheckState(Qt.CheckState.Checked)
    calls = []
    monkeypatch.setattr(main, "_request_view", lambda *args: calls.append(args))
    panel.show_waiting("Next system")
    release.set()
    assert main.engine.flush_writes(10)
    expected = {(ADDRESS, BODY, f"deposit:{survey[3]}")}
    for _ in range(100):
        if panel._awaiting_states == expected:
            break
        QTest.qWait(20)
    assert not calls and panel.address is None
    assert panel._pending_states == panel._awaiting_states == expected
    panel.show_system(ADDRESS, "Synthetic")
    assert len(calls) == 1
    _name, compute, apply = calls[0]
    apply(compute())
    assert not panel._pending_states and not panel._awaiting_states
    assert panel.lines[_line(panel, 17, "A")][1]["state"] == "exhausted"


def test_direct_choices_keyboard_and_three_widths(survey: Any, tmp_path: Path) -> None:  # noqa: F811
    main, panel, parent, _, language, mode = survey
    main.activateWindow()
    panel.table.setCurrentCell(_line(panel, 3), 0)
    panel.table.setFocus()
    QApplication.processEvents()
    QTest.keyClick(panel.table, Qt.Key.Key_Return)
    assert panel.number.value() == 3 and panel.number.hasFocus()
    checkbox = panel.ore_checks["iridium"]
    checkbox.setFocus()
    QTest.keyClick(checkbox, Qt.Key.Key_Space)
    assert checkbox.isChecked() and _selected(panel) == {"iridium"}
    panel.unfolded.add(ground.spot_home(parent))
    panel._render()
    for width in (1920, 1520, 944):
        main.resize(width, 750)
        QApplication.processEvents()
        assert main.width() == width
        for widget in (
            panel.number,
            panel.coordinates,
            panel.ore_checks["iridium"],
            panel.other_ores,
            panel.note,
            panel.save_button,
        ):
            assert widget.isVisible()
            point = widget.mapTo(panel, QPoint(0, 0))
            assert 0 <= point.x() and point.x() + widget.width() <= panel.width()
            assert 0 <= point.y() and point.y() + widget.height() <= panel.height()
        for symbol in panel._body_info()["possible"]:
            assert panel.ore_checks[symbol].isVisible()
        assert panel.table.height() >= 180
        assert main.grab().save(str(tmp_path / f"direct-entry-{language}-{mode}-{width}.png"))
    row = _line(panel, 17, "A")
    panel.table.setCurrentCell(row, ground_qt.STATE_COLUMN)
    panel.table.setFocus()
    QApplication.processEvents()
    QTest.keyClick(panel.table, Qt.Key.Key_Space)
    _refresh(main, panel)
    assert next(child for child in _rows(main)[1] if child["id"] == survey[3])["state"] == "exhausted"
