# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Write results and local survey reads remain scoped, accessible and independent of editable values."""

from __future__ import annotations

from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from emerit import ground, i18n
from emerit.app import ground_feedback as feedback
from emerit.app import ground_qt
from tests.test_ground_capture_matching import _fixture_capture
from tests.test_ground_drafts import OTHER_BODY, _body, _question
from tests.test_ground_entry import _line
from tests.test_ground_same_location import ADDRESS, BODY, _rows, survey  # noqa: F401


def intent(serial: int, key: str, channel: str = "line") -> feedback.Intent:
    return feedback.Intent(serial, ADDRESS, "Synthetic", BODY, "state", key, channel, (), "exhausted", key)


def test_results_keep_other_failures_and_pending_writes_and_only_the_latest_success() -> None:
    ledger = feedback.Ledger()
    failed = ledger.start(intent(1, "A"), "Saved A")
    ledger.finish(failed, OSError("Private synthetic detail"))
    pending = ledger.start(intent(2, "B"), "Saved B")
    late = ledger.start(intent(3, "C"), "Saved C")
    recent = ledger.start(intent(4, "D"), "Saved D")
    ledger.finish(recent, None)
    ledger.finish(late, None)
    assert ledger.for_context((ADDRESS, BODY), "line") == [failed, pending, recent]
    assert "Private" not in failed.text()
    other = ledger.start(replace(intent(5, "A"), body=OTHER_BODY), "Other saved")
    ledger.finish(other, None)
    assert failed in ledger.for_context((ADDRESS, BODY), "line")


def test_an_explicit_new_attempt_replaces_its_failure_but_not_another_failure() -> None:
    ledger = feedback.Ledger()
    first = ledger.start(intent(1, "A"), "Saved")
    ledger.finish(first, i18n.Refusal(ground_qt.NO_BODY_WORDS))
    second = ledger.start(intent(2, "B"), "Saved")
    ledger.finish(second, OSError("Hidden"))
    retry = ledger.start(intent(3, "A"), "Saved A")
    ledger.finish(retry, None)
    assert ledger.for_context((ADDRESS, BODY), "line") == [second, retry]


def test_typed_refusal_is_localised_and_technical_details_are_not_rendered() -> None:
    result = feedback.Result(intent(1, "A"), "Saved", "error", i18n.Refusal(ground_qt.NO_BODY_WORDS))
    assert i18n.tr(ground_qt.NO_BODY_WORDS) in result.text()
    result.refusal = None
    assert i18n.tr(feedback.LINE_FAILED) in result.text()


def handle() -> Any:
    return SimpleNamespace(done=Event(), error=None)


def finish(result: Any, error: Exception | None = None) -> None:
    result.error = error
    result.done.set()
    QTest.qWait(50)
    QApplication.processEvents()


def capture_reads(main: Any, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    requests: list[Any] = []
    monkeypatch.setattr(
        main, "_request_once", lambda name, build, apply: requests.append((name, build, apply)), raising=False
    )
    return requests


@pytest.mark.parametrize("text", ["not a coordinate", "12,5,13"])
def test_coordinate_validation_has_one_owner_and_focuses_the_field(survey: Any, text: str) -> None:  # noqa: F811
    main, panel, *_ = survey
    before = _rows(main)
    panel.coordinates.setText(text)
    panel.save()
    QApplication.processEvents()
    assert panel.coordinates_field.readout.text() and not panel.message.text()
    assert panel.coordinates.hasFocus() and _rows(main) == before
    panel.coordinates.setText("1.2 / 2.3")
    assert "1" in panel.coordinates_field.readout.text()


def test_blank_spot_coordinates_save_and_confirmation_survives_clear_and_fold(survey: Any) -> None:  # noqa: F811
    main, panel, *_ = survey
    panel.number.setValue(6)
    panel.note.setText("No point required")
    panel.save()
    assert not panel.number.value() and not panel.note.text()
    assert i18n.tr("emplacement enregistré sur {0}").format(BODY) in panel.message.text()
    assert "6" in panel.message.text() and "Synthetic" in panel.message.text()
    panel.form_toggle.setChecked(False)
    assert not panel.form_body.isVisible() and "1" in panel.form_toggle.text()
    panel.form_toggle.click()
    assert panel.message.isVisible() and "6" in panel.message.text()
    assert any(row["number"] == 6 and row["latitude"] is None for row in _rows(main)[0])


def test_required_point_and_ore_have_separate_field_owned_errors(survey: Any) -> None:  # noqa: F811
    _, panel, *_ = survey
    home = next(row for row in panel.rows if row.get("number") == 17)
    panel.new_deposit(home, (1.04, 2.05))
    panel.coordinates_field.clear()
    panel.save()
    assert panel.coordinates_field.readout.text() == i18n.tr(ground_qt.NO_POSITION_WORDS)
    assert not panel.message.text() and not panel.ore_validation.text()
    panel.coordinates.setText("1.04 / 2.05")
    panel.save()
    assert panel.ore_validation.text() == i18n.tr(ground_qt.NO_ORE_WORDS) and not panel.message.text()
    panel.ore_checks["iridium"].setChecked(True)
    assert not panel.ore_validation.text()
    panel.clear_form()
    assert not panel.coordinates_field.readout.text()


def test_number_refusal_focuses_its_control_and_correction_clears_only_that_refusal(survey: Any) -> None:  # noqa: F811
    _, panel, *_ = survey
    panel.edit_line(_line(panel, 17))
    panel.number.setValue(18)
    panel.coordinates.setText("not a point")
    panel.save()
    assert "18" in panel.number_validation.text() and not panel.message.text()
    assert panel.number.hasFocus()
    panel.number.setValue(19)
    assert not panel.number_validation.text() and panel.coordinates_field.readout.text()


def test_a_late_failure_preserves_a_fold_and_a_new_draft_until_explicit_result_access(
    survey: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    main, panel, *_ = survey
    result = handle()
    monkeypatch.setattr(main.engine, "save_ground_spot", lambda *args: result)
    panel.number.setValue(6)
    panel.note.setText("Original")
    panel.save()
    panel.clear_form()
    panel.number.setValue(6)
    panel.note.setText("Original")
    signature = panel._draft_signature()
    panel.form_toggle.setChecked(False)
    finish(result, OSError("Private failure detail"))
    assert not panel.form_toggle.isChecked() and panel._draft_signature() == signature
    assert not panel.message.text() and "1" in panel.form_toggle.text()
    panel.form_toggle.click()
    assert i18n.tr(feedback.FAILED) in panel.message.text() and "Private" not in panel.message.text()
    assert panel._draft_signature() == signature


def test_an_edited_deposit_disables_its_checkbox_until_its_read_is_confirmed(
    survey: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main, panel, parent, *_ = survey
    pending = handle()
    calls: list[Any] = []

    def save(*args: Any) -> Any:
        calls.append(args)
        return pending

    monkeypatch.setattr(main.engine, "save_ground_deposit", save)
    requests = capture_reads(main, monkeypatch)
    panel.unfolded.add(ground.spot_home(parent))
    panel._render()
    panel.edit_line(_line(panel, 17, "A"))
    panel.note.setText("Edited object")
    panel.save()
    row = _line(panel, 17, "A")
    item = panel.table.item(row, ground_qt.STATE_COLUMN)
    assert not item.flags() & Qt.ItemFlag.ItemIsEnabled
    assert item.toolTip() == i18n.tr(feedback.PENDING)
    panel.table.setCurrentCell(row, ground_qt.STATE_COLUMN)
    panel.toggle_current()
    assert len(calls) == 1 and panel.table.item(row, ground_qt.STATE_COLUMN).checkState() == Qt.CheckState.Unchecked
    finish(pending)
    requests[-1][2](OSError("Read not confirmed"))
    item = panel.table.item(_line(panel, 17, "A"), ground_qt.STATE_COLUMN)
    assert not item.flags() & Qt.ItemFlag.ItemIsEnabled
    assert item.toolTip() == i18n.tr(feedback.DISPLAY_PENDING)
    item.setCheckState(Qt.CheckState.Checked)  # An already queued event must be restored, too.
    assert len(calls) == 1
    assert panel.table.item(_line(panel, 17, "A"), ground_qt.STATE_COLUMN).checkState() == Qt.CheckState.Unchecked
    panel.retry_read.click()
    requests[-1][2](main.engine.ground_view(ADDRESS))
    assert panel.table.item(_line(panel, 17, "A"), ground_qt.STATE_COLUMN).flags() & Qt.ItemFlag.ItemIsEnabled


def test_line_deletion_keeps_its_object_label_and_guard_after_another_success(
    survey: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main, panel, parent, *_ = survey
    _question(monkeypatch, QMessageBox.StandardButton.Yes)
    pending = handle()
    calls: list[Any] = []

    def delete(*args: Any) -> Any:
        calls.append(args)
        return pending

    monkeypatch.setattr(main.engine, "delete_ground_deposit", delete)
    requests = capture_reads(main, monkeypatch)
    panel.number.setValue(5)
    panel.note.setText("Unrelated entry")
    signature = panel._draft_signature()
    panel.unfolded.add(ground.spot_home(parent))
    panel._render()
    child = panel._line(_line(panel, 17, "A"))[1]
    panel._delete_deposit(child)
    assert i18n.tr(ground_qt.RESULT_DEPOSIT_WORDS).format("A", 17) in panel.line_results.text()
    finish(pending)
    requests[-1][2](OSError("First read failed"))
    second = handle()
    second.done.set()
    other = panel._intent("delete", channel="line", object_key="another object", object_label="Other location")
    panel._finish_form_write(second, "Other deletion saved", clear=False, intent=other)
    requests[-1][2](OSError("Second read failed"))
    assert len(panel._feedback.for_context(panel._form_key(), "line")) == 1
    panel._delete_deposit(child)
    assert len(calls) == 1 and panel._draft_signature() == signature
    assert not panel.table.item(_line(panel, 17, "A"), ground_qt.STATE_COLUMN).flags() & Qt.ItemFlag.ItemIsEnabled
    assert not panel.message.text() and "1" in panel.results_button.text()


def test_a_late_success_does_not_clear_identical_values_in_a_new_generation(
    survey: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    main, panel, *_ = survey
    result = handle()
    monkeypatch.setattr(main.engine, "save_ground_spot", lambda *args: result)
    panel.number.setValue(6)
    panel.note.setText("Repeated values")
    panel.save()
    panel.clear_form()
    panel.number.setValue(6)
    panel.note.setText("Repeated values")
    signature = panel._draft_signature()
    finish(result)
    assert panel._draft_signature() == signature and panel._form_dirty()
    assert not panel.message.text() and "1" in panel.form_toggle.text()


def test_a_suspended_result_returns_without_opening_the_folded_form(
    survey: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    main, panel, *_ = survey
    other = _body(main, panel)
    result = handle()
    monkeypatch.setattr(main.engine, "save_ground_spot", lambda *args: result)
    panel.note.setText("Suspended")
    panel.save()
    panel.form_toggle.setChecked(False)
    panel.bodies.setCurrentIndex(other)
    panel.note.setText("Other body")
    finish(result, OSError("Hidden technical detail"))
    assert panel.body == OTHER_BODY and not panel.message.text()
    panel.bodies.setCurrentIndex(0)
    assert panel.note.text() == "Suspended" and not panel.form_toggle.isChecked()
    assert i18n.tr(feedback.FAILED) in panel.message.text()


def test_out_of_order_reads_and_errors_are_filtered_by_request_token_and_system(
    survey: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    main, panel, *_ = survey
    data = main.engine.ground_view(ADDRESS)
    requests = capture_reads(main, monkeypatch)
    panel._load_survey(force=True)
    panel._load_survey(force=True)
    assert requests[0][0] != requests[1][0]
    requests[1][2](data)
    requests[0][2](OSError("Old error"))
    assert panel._read_status == "ready" and not panel.read_message.text()
    panel._load_survey(force=True)
    old = requests[-1]
    panel.show_system(9999, "Other system")
    requests[-1][2]({"address": 9999, "bodies": [], "others": []})
    old[2](data)
    old[2](OSError("Old system error"))
    assert panel.address == 9999 and panel.data["address"] == 9999 and panel._read_status == "ready"


def test_read_error_is_persistent_and_retry_only_reads_locally(
    survey: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    main, panel, *_ = survey
    before = _rows(main)
    requests = capture_reads(main, monkeypatch)
    panel._load_survey(force=True)
    requests[-1][2](OSError("Private read detail"))
    message = panel.read_message.text()
    assert i18n.tr(ground_qt.READ_OLD_WORDS).format("Synthetic") in message and "Private" not in message
    panel._tick()
    panel.show_system(ADDRESS, "Synthetic")
    assert panel.read_message.text() == message and len(requests) == 1
    panel.retry_read.click()
    panel.retry_read.click()
    assert len(requests) == 2 and not panel.retry_read.isEnabled()
    requests[-1][2](main.engine.ground_view(ADDRESS))
    assert not panel.read_message.text() and not panel.retry_read.isVisible() and _rows(main) == before


def test_committed_depletion_and_failed_reread_remain_two_distinct_states(
    survey: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    main, panel, parent, *_ = survey
    original_read = main.engine.ground_view
    calls: list[Any] = []
    original_save = main.engine.save_ground_deposit

    def save(*args: Any) -> Any:
        calls.append(args)
        return original_save(*args)

    def failed_read(*args: Any) -> Any:
        raise OSError("Private post-commit error")

    monkeypatch.setattr(main.engine, "save_ground_deposit", save)
    monkeypatch.setattr(main.engine, "ground_view", failed_read)
    panel.form_toggle.setChecked(False)
    panel.unfolded.add(ground.spot_home(parent))
    panel._render()
    panel.table.item(_line(panel, 17, "A"), ground_qt.STATE_COLUMN).setCheckState(Qt.CheckState.Checked)
    assert len(calls) == 1 and _rows(main)[1][0]["state"] == "exhausted"
    assert panel._read_status == "error" and panel._awaiting_states
    assert i18n.tr(feedback.DISPLAY_PENDING) in panel.line_results.text()
    assert not panel.form_toggle.isChecked() and panel.save_button.isEnabled()
    item = panel.table.item(_line(panel, 17, "A"), ground_qt.STATE_COLUMN)
    assert not item.flags() & Qt.ItemFlag.ItemIsEnabled
    monkeypatch.setattr(main.engine, "ground_view", original_read)
    panel.retry_read.click()
    assert len(calls) == 1 and not panel._pending_states and not panel._awaiting_states
    assert panel.table.item(_line(panel, 17, "A"), ground_qt.STATE_COLUMN).checkState() == Qt.CheckState.Checked
    assert i18n.tr(feedback.DISPLAY_PENDING) not in panel.line_results.text()


def test_line_failure_does_not_open_or_change_an_unrelated_entry(
    survey: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    main, panel, parent, *_ = survey
    result = handle()
    monkeypatch.setattr(main.engine, "save_ground_deposit", lambda *args: result)
    panel.note.setText("Unrelated entry")
    signature = panel._draft_signature()
    panel.form_toggle.setChecked(False)
    panel.unfolded.add(ground.spot_home(parent))
    panel._render()
    panel.table.item(_line(panel, 17, "A"), ground_qt.STATE_COLUMN).setCheckState(Qt.CheckState.Checked)
    finish(result, OSError("Hidden failure"))
    assert panel._draft_signature() == signature and not panel.form_toggle.isChecked()
    assert i18n.tr(feedback.LINE_FAILED) in panel.line_results.text() and not panel.message.text()
    assert panel.results_button.isVisible() and "1" in panel.results_button.text()
    panel.results_button.setFocus()
    QTest.keyClick(panel.results_button, Qt.Key.Key_Space)
    assert not panel.form_toggle.isChecked() and panel._draft_signature() == signature


@pytest.mark.parametrize("phase", ["pending", "read_error", "error"])
def test_f10_update_guards_both_capture_and_target_until_confirmation(
    survey: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
) -> None:
    main, panel, parent, target_id, *_ = survey
    capture_id = _fixture_capture(main, panel, harvest=False)
    child = next(
        child
        for row in panel.rows
        for child in row.get("children") or []
        if getattr(child.get("deposit"), "id", None) == capture_id
    )
    child = {**child, "proposal": {"kind": ground.UPDATE, "deposit_id": target_id, "letter": "A"}}
    pending = handle()
    merged: list[Any] = []
    saved: list[Any] = []
    monkeypatch.setattr(main.engine, "merge_ground_capture", lambda *args: merged.append(args) or pending)
    monkeypatch.setattr(main.engine, "save_ground_deposit", lambda *args: saved.append(args) or handle())
    requests = capture_reads(main, monkeypatch)
    panel.unfolded.add(ground.spot_home(parent))
    panel._render()
    panel._apply_proposal(child)
    if phase == "read_error":
        finish(pending)
        requests[-1][2](OSError("Display not confirmed"))
    elif phase == "error":
        finish(pending, OSError("Merge refused"))
    row = _line(panel, 17, "A")
    item = panel.table.item(row, ground_qt.STATE_COLUMN)
    if phase == "error":
        assert item.flags() & Qt.ItemFlag.ItemIsEnabled
        assert not panel._object_pending(f"deposit:{capture_id}")
        assert not panel._object_pending(f"deposit:{target_id}")
    else:
        assert not item.flags() & Qt.ItemFlag.ItemIsEnabled
        item.setCheckState(Qt.CheckState.Checked)
        panel._apply_proposal(child)
        assert merged == [(ADDRESS, capture_id, target_id)] and not saved
        assert panel.table.item(_line(panel, 17, "A"), ground_qt.STATE_COLUMN).checkState() == Qt.CheckState.Unchecked
        if phase == "read_error":
            panel.retry_read.click()
            requests[-1][2](main.engine.ground_view(ADDRESS))
            assert not panel._object_pending(f"deposit:{capture_id}")
            assert not panel._object_pending(f"deposit:{target_id}")


def test_f10_update_waits_when_its_target_already_has_a_pending_write(
    survey: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main, panel, parent, target_id, *_ = survey
    capture_id = _fixture_capture(main, panel, harvest=False)
    child = next(
        child
        for row in panel.rows
        for child in row.get("children") or []
        if getattr(child.get("deposit"), "id", None) == capture_id
    )
    child = {**child, "proposal": {"kind": ground.UPDATE, "deposit_id": target_id, "letter": "A"}}
    merged: list[Any] = []
    monkeypatch.setattr(main.engine, "merge_ground_capture", lambda *args: merged.append(args) or handle())
    monkeypatch.setattr(main.engine, "save_ground_deposit", lambda *args: handle())
    panel.unfolded.add(ground.spot_home(parent))
    panel._render()
    panel.table.item(_line(panel, 17, "A"), ground_qt.STATE_COLUMN).setCheckState(Qt.CheckState.Checked)
    panel._apply_proposal(child)
    assert not merged and not panel._object_pending(f"deposit:{capture_id}")
