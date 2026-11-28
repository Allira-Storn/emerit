# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Screenshots are recognised from unique positioned harvests without changing source observations."""

from __future__ import annotations

import math
import threading
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import ground, i18n
from emerit.app import ground_qt
from emerit.storage import db, repo, schema
from tests.test_ground_drafts import _body
from tests.test_ground_entry import _refresh
from tests.test_ground_same_location import ADDRESS, BODY, STAMP, _rows, survey  # noqa: F401

RADIUS = 1_200_000.0
ORE_AT = "2026-07-07T12:01:00Z"


def _point(east: float) -> tuple[float, float]:
    return 0.0, math.degrees(east / RADIUS)


def _capture(east: float = 40, **kwargs: Any) -> ground.GroundDeposit:
    return ground.GroundDeposit(11, BODY, *_point(east), source=ground.SCREENSHOT, radius=RADIUS, **kwargs)


def _sample(ore: str | None = "iridium", east: float = 0) -> ground.Sample:
    return ground.Sample(ORE_AT, BODY, *_point(east), ore, 7, RADIUS)


@pytest.mark.parametrize("capture_at", ["2026-07-07T12:00:00Z", "2026-07-07T12:02:00Z"])
def test_before_and_after_harvest_link_without_changing_sources_or_letters(capture_at: str) -> None:
    samples = [_sample()]
    capture = _capture(created_at=capture_at, note="Screenshot observation", state="skip")
    letters = [ground.Letter("spot:17", "D", f"harvest:{ORE_AT}", ORE_AT)]
    before = asdict(capture)
    children = ground.deposit_children(samples, [capture], RADIUS, letters=letters)
    observed, harvested = children
    assert observed["kind"] == ground.MATCHED_CAPTURE
    assert observed["association"]["letter"] == harvested["letter"] == "D"
    assert observed["commodity"] == "iridium" and observed["letter"] is None
    assert observed["harvest"] is None and not observed["samples"] and not observed["fresh"]
    assert observed["anchors"] == [ground.deposit_anchor(capture)]
    assert (observed["latitude"], observed["longitude"]) == _point(40)
    assert harvested["harvest"]["tonnes"] == 7 and harvested["samples"] == samples
    assert observed["note"] == capture.note and observed["state"] == "skip"
    assert asdict(capture) == before and capture.commodity is None
    assert ground_qt.children_deposits({"children": children}) == ([ground.Deposit("iridium")], 1)


@pytest.mark.parametrize("distance,matched", [(149.999, True), (150.0, True), (150.001, False)])
def test_matching_uses_the_existing_inclusive_deposit_radius(distance: float, matched: bool) -> None:
    child = ground.deposit_children([_sample()], [_capture(distance)], RADIUS)[0]
    assert (child["kind"] == ground.MATCHED_CAPTURE) is matched


@pytest.mark.parametrize("second_ore", ["lithium", None, ""])
def test_mixed_or_unknown_ores_cannot_be_identified_from_the_majority(second_ore: str | None) -> None:
    samples = [_sample(), replace(_sample(second_ore, 10), at="2026-07-07T12:02:00Z")]
    child = ground.deposit_children(samples, [_capture()], RADIUS)[0]
    assert child["kind"] == ground.CAPTURE and child["association"] is None
    assert child["proposal"] is not None


def test_competing_noted_deposits_require_confirmation_even_with_the_same_ore() -> None:
    noted = [ground.GroundDeposit(i, BODY, *_point(east), commodity="iridium") for i, east in [(1, -30), (2, 30)]]
    child = ground.deposit_children([_sample()], [_capture(), *noted], RADIUS)[0]
    assert child["kind"] == ground.CAPTURE and child["association"] is None
    assert child["proposal"]["kind"] == ground.UPDATE


def test_noted_deposit_with_harvests_keeps_position_letter_note_and_depletion() -> None:
    noted = ground.GroundDeposit(4, BODY, *_point(20), commodity="iridium", note="Known rigs", state="exhausted")
    original = asdict(noted)
    child, harvested = ground.deposit_children([_sample()], [_capture(), noted], RADIUS)
    assert child["kind"] == ground.MATCHED_CAPTURE
    assert child["proposal"]["kind"] == ground.UPDATE
    assert child["association"]["letter"] == harvested["letter"]
    assert harvested["note"] == "Known rigs" and harvested["state"] == "exhausted"
    assert asdict(noted) == original


def test_noted_deposit_without_harvests_only_proposes_a_move() -> None:
    noted = ground.GroundDeposit(4, BODY, *_point(20), commodity="iridium")
    child = ground.deposit_children([], [_capture(), noted], RADIUS)[0]
    assert child["kind"] == ground.CAPTURE and child["association"] is None
    assert child["proposal"]["kind"] == ground.UPDATE


@pytest.mark.parametrize("radius", [None, 0, -1, math.nan, math.inf])
def test_missing_or_invalid_radius_cannot_authorise_a_match(radius: float | None) -> None:
    capture = _capture()
    observed = {"deposit": capture, "latitude": capture.latitude, "longitude": capture.longitude}
    assert ground.capture_association(observed, [], radius, 150) is None
    assert ground.capture_proposal(observed, [], radius, 150) is None


@pytest.mark.parametrize("latitude,longitude", [(math.nan, 0), (0, math.inf), (91, 0), (0, 181)])
def test_invalid_capture_position_remains_unresolved_without_crashing(latitude: float, longitude: float) -> None:
    capture = replace(_capture(), latitude=latitude, longitude=longitude)
    child = ground.deposit_children([_sample()], [capture], RADIUS)[0]
    assert child["kind"] == ground.CAPTURE and child["proposal"] is None and child["association"] is None


def test_captures_in_other_parent_locations_do_not_match_harvests_here() -> None:
    spots = [ground.Spot(1, BODY, 17, *_point(0)), ground.Spot(2, BODY, 18, *_point(20))]
    capture = _capture(20, spot_id=2)
    rows = ground.body_rows(spots, [_sample()], radius=RADIUS, deposits=[capture])
    child = next(child for row in rows for child in row["children"] if ground.is_capture(child))
    assert child["kind"] == ground.CAPTURE and child["association"] is None


def test_migration_keeps_all_capture_data_and_is_idempotent(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "migration.sqlite3")
    try:
        schema.initialize(conn)
        conn.execute("BEGIN IMMEDIATE")
        repo.insert_ground_capture(conn, STAMP, ADDRESS, BODY, 1, 2, RADIUS)
        conn.execute("ALTER TABLE ground_deposits DROP COLUMN capture_separate")
        conn.execute("PRAGMA user_version = 48")
        conn.commit()
        before = dict(repo.ground_deposits(conn, ADDRESS)[0])
        assert not ground.ground_deposit_from_row(before).capture_separate
        schema.initialize(conn)
        schema.migrate_v49(conn)
        after = dict(repo.ground_deposits(conn, ADDRESS)[0])
        assert after.pop("capture_separate") == 0 and after == before
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 49
        schema.initialize(conn)
        schema.initialize(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION
        assert dict(repo.ground_deposits(conn, ADDRESS)[0]) == {**before, "capture_separate": 0}
    finally:
        conn.close()


def _fixture_capture(main: Any, panel: Any, *, harvest: bool) -> int:
    conn = db.connect(main.engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.insert_ground_capture(conn, STAMP, ADDRESS, BODY, 3.002, 4.002, RADIUS)
        capture_id = int(repo.ground_deposits(conn, ADDRESS)[-1]["id"])
        if harvest:
            _insert_harvest(conn)
        conn.commit()
    finally:
        conn.close()
    _refresh(main, panel)
    return capture_id


def _insert_harvest(conn: Any, ore: str = "iridium") -> None:
    repo.insert_ground_sample(conn, ORE_AT, "harvest", ADDRESS, BODY, 3.001, 4.001, 0, 90, RADIUS, "srv", ore, 7)


def _observation(panel: Any) -> tuple[Any, Any]:
    return next((entry, child) for entry, child in panel.lines if child is not None and ground.is_capture(child))


def _wait(main: Any, panel: Any) -> None:
    assert main.engine.flush_writes(10)
    for _ in range(50):
        if not panel._pending_form:
            break
        QTest.qWait(20)
    assert not panel._pending_form
    _refresh(main, panel)


def test_matching_is_visible_without_writes_and_prefills_only_when_opened(survey: Any) -> None:  # noqa: F811
    main, panel, *_ = survey
    _fixture_capture(main, panel, harvest=True)
    before = _rows(main)
    entry, child = _observation(panel)
    assert child["kind"] == ground.MATCHED_CAPTURE
    row = panel.lines.index((entry, child))
    label = panel.table.item(row, ground_qt.DEPOSITS_COLUMN).text()
    assert label == i18n.tr(ground_qt.MATCHED_CAPTURE_WORDS).format(child["association"]["letter"], "Iridium")
    assert not panel.table.item(row, ground_qt.STATE_COLUMN).flags() & ground_qt.Qt.ItemFlag.ItemIsUserCheckable
    panel.qualify(entry, child)
    assert {deposit.commodity for deposit in panel.deposits} == {"iridium"}
    assert not panel._form_dirty() and panel.proposal_apply.isHidden() and not panel.proposal_apart.isHidden()
    panel.note.setText("Keep this draft")
    signature = panel._draft_signature()
    _refresh(main, panel)
    assert panel._draft_signature() == signature and _rows(main) == before


def test_harvest_arriving_after_capture_opening_never_overwrites_a_draft(survey: Any) -> None:  # noqa: F811
    main, panel, *_ = survey
    _fixture_capture(main, panel, harvest=False)
    panel.qualify(*_observation(panel))
    panel.commodity.setEditText("Custom ore")
    panel.note.setText("Unsaved capture")
    signature, baseline = panel._draft_signature(), panel._form_baseline
    conn = db.connect(main.engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _insert_harvest(conn)
        conn.commit()
    finally:
        conn.close()
    _refresh(main, panel)
    assert _observation(panel)[1]["kind"] == ground.MATCHED_CAPTURE
    assert (panel._draft_signature(), panel._form_baseline) == (signature, baseline)
    assert panel.title.text() == i18n.tr(ground_qt.MATCHED_CAPTURE_TITLE).format(18)
    assert panel.proposal_apply.isHidden()


def test_focused_matching_action_keeps_its_context_visible_in_the_bounded_scroll(survey: Any) -> None:  # noqa: F811
    main, panel, *_ = survey
    _fixture_capture(main, panel, harvest=True)
    entry, child = _observation(panel)
    panel.qualify(entry, child)
    ambiguous = {**child, "association": None, "proposal": {**child["proposal"], "ambiguous": True}}
    panel._show_proposal(ambiguous)
    panel.form_scroll.setMaximumHeight(panel.form_scroll.minimumHeight())
    main.resize(944, 800)
    main.show()
    QApplication.setActiveWindow(main)
    panel.proposal_apart.setFocus()
    QTest.qWait(40)
    box = panel.proposal_box
    viewport = panel.form_scroll.viewport()
    assert panel.proposal_apart.hasFocus() and box.height() <= viewport.height()
    top = box.mapTo(viewport, box.rect().topLeft()).y()
    assert 0 <= top and top + box.height() <= viewport.height()
    viewport_end = viewport.mapTo(panel.form_body, viewport.rect().bottomLeft()).y() + 1
    assert viewport_end <= panel.note.mapTo(panel.form_body, panel.note.rect().topLeft()).y()


def test_adding_apart_persists_and_qualification_keeps_two_deposits(survey: Any) -> None:  # noqa: F811
    main, panel, *_ = survey
    capture_id = _fixture_capture(main, panel, harvest=True)
    panel.qualify(*_observation(panel))
    panel.note.setText("Separate ore body")
    signature = panel._draft_signature()
    panel.add_apart()
    _wait(main, panel)
    assert panel._draft_signature() == signature
    assert panel.proposal is None and panel._proposal_dismissed
    assert panel.proposal_apart.text() == i18n.tr(ground_qt.ALLOW_CAPTURE_MATCH_WORDS)
    record = next(row for row in _rows(main)[1] if row["id"] == capture_id)
    assert record["capture_separate"] == 1 and record["commodity"] is None
    # Reload source rows as after a restart: the exclusion belongs to the observation, not the form's RAM.
    panel.clear_form()
    _refresh(main, panel)
    assert _observation(panel)[1]["kind"] == ground.CAPTURE
    panel.qualify(*_observation(panel))
    assert panel._proposal_dismissed and {deposit.commodity for deposit in panel.deposits} == {"iridium"}
    panel.save()
    _wait(main, panel)
    entry = next(row for row in panel.rows if row.get("number") == 18)
    physical = [child for child in entry["children"] if not ground.is_capture(child)]
    assert len(physical) == 2 and len({child["letter"] for child in physical}) == 2
    assert sum((child.get("harvest") or {}).get("tonnes", 0) for child in physical) == 7
    assert next(row for row in _rows(main)[1] if row["id"] == capture_id)["capture_separate"] == 1


def test_allowing_matching_again_keeps_the_editable_fields(survey: Any) -> None:  # noqa: F811
    main, panel, *_ = survey
    _fixture_capture(main, panel, harvest=True)
    panel.qualify(*_observation(panel))
    panel.note.setText("Keep the fields")
    signature = panel._draft_signature()
    panel.add_apart()
    _wait(main, panel)
    panel.add_apart()
    _wait(main, panel)
    assert panel._draft_signature() == signature
    assert not panel._proposal_dismissed and _observation(panel)[1]["kind"] == ground.MATCHED_CAPTURE


@pytest.mark.parametrize("fail", [False, True])
@pytest.mark.parametrize("return_early", [False, True])
def test_delayed_matching_choice_stays_with_its_draft_after_navigation(
    survey: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    fail: bool,
    return_early: bool,
) -> None:
    main, panel, *_ = survey
    _fixture_capture(main, panel, harvest=True)
    other = _body(main, panel)
    panel.qualify(*_observation(panel))
    panel.note.setText("Unsaved source observation")
    source = panel._draft_signature(), panel._form_baseline
    main.engine.background_writes = True
    entered, release = threading.Event(), threading.Event()

    def barrier(conn: Any) -> None:
        entered.set()
        assert release.wait(10)

    if fail:

        def reject(*args: Any) -> None:
            raise OSError("Synthetic matching failure")

        monkeypatch.setattr(repo, "set_ground_capture_separate", reject)
    main.engine._write("synthetic barrier", barrier)
    assert entered.wait(5)
    try:
        panel.add_apart()
        assert panel._pending_form
        panel.bodies.setCurrentIndex(other)
        panel.note.setText("Other body's entry")
        unrelated = panel._draft_signature(), panel._form_baseline
        if return_early:
            panel.bodies.setCurrentIndex(0)
        release.set()
        _wait(main, panel)
        if not return_early:
            assert (panel._draft_signature(), panel._form_baseline) == unrelated and not panel.message.text()
            panel.bodies.setCurrentIndex(0)
        assert (panel._draft_signature(), panel._form_baseline) == source
        assert panel._proposal_dismissed is not fail
        if fail:
            assert (
                i18n.tr("L'enregistrement n'a pas abouti.") in panel.message.text()
                and "Synthetic matching failure" not in panel.message.text()
            )
        panel.bodies.setCurrentIndex(other)
        assert (panel._draft_signature(), panel._form_baseline) == unrelated
    finally:
        release.set()


@pytest.mark.parametrize("bad_identity", ["foreign_system", "foreign_body", "reused_id"])
def test_a_matching_choice_refuses_a_foreign_or_reused_capture(survey: Any, bad_identity: str) -> None:  # noqa: F811
    main, panel, *_ = survey
    capture_id = _fixture_capture(main, panel, harvest=True)
    with pytest.raises(i18n.Refusal):
        main.engine.set_ground_capture_separate(
            ADDRESS + (bad_identity == "foreign_system"),
            "Other body" if bad_identity == "foreign_body" else BODY,
            capture_id,
            "2026-07-07T09:00:00Z" if bad_identity == "reused_id" else STAMP,
            True,
        )
    assert main.engine.flush_writes(10)
    assert next(row for row in _rows(main)[1] if row["id"] == capture_id)["capture_separate"] == 0
