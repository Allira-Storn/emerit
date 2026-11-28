# SPDX-License-Identifier: GPL-3.0-or-later
"""An editor must never overwrite a replacement that reused its former row ID."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import ground
from emerit.app import ground_qt
from emerit.journal.status import SurfaceStatus
from emerit.powerplay import iso_utc
from emerit.storage import db, repo
from tests import test_ground_read_lane_qt as ground_lane_cases
from tests.test_d419_ground_context_sync_qt import _open_existing, _spots
from tests.test_ground_read_lane_qt import ADDRESS, BODY, NOW, click_visible, deposits, save_entry, wait

lane = ground_lane_cases.lane


def test_recreated_identical_spot_is_not_the_open_editor_target(lane: Any) -> None:
    panel, engine = lane.panel, lane.engine
    _open_existing(panel)
    original_id = panel.editing.id
    panel.note.setText("draft belonging to the removed spot")
    conn = db.connect(engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM ground_spots WHERE id = ?", (original_id,)).fetchone()
        columns = [name for name in row.keys() if name != "id"]
        values = tuple(row[name] for name in columns)
        conn.execute("DELETE FROM ground_spots WHERE id = ?", (original_id,))
        query = "INSERT INTO ground_spots (" + ",".join(columns) + ") VALUES (" + ",".join("?" for _ in columns) + ")"
        cursor = conn.execute(query, values)
        assert cursor.lastrowid == original_id
        conn.commit()
    finally:
        conn.close()
    panel.mark_stale()
    panel._load_survey(force=True)
    assert wait(lambda: panel._read_status == "ready" and panel._command_current(panel._command_capture()))
    before = _spots(lane)
    assert panel.note.text() == "draft belonging to the removed spot"
    panel.save()
    assert engine.flush_writes(5)
    assert _spots(lane) == before
    assert "Resélectionne" in panel.message.text()
    _open_existing(panel)
    assert panel.note.text() == "draft belonging to the removed spot"
    panel.save()
    assert wait(lambda: not panel._pending_form and _spots(lane)[0]["note"] == "draft belonging to the removed spot")


def test_recreated_identical_deposit_requires_explicit_reselection(lane: Any) -> None:
    panel, engine = lane.panel, lane.engine
    save_entry(lane, "original deposit")
    assert wait(
        lambda: (
            len(deposits(lane)) == 1 and not panel._pending_form and panel._command_current(panel._command_capture())
        )
    )
    deposit_id = deposits(lane)[0]["id"]
    parent = next(row for row in panel.rows if row.get("number") == 17)
    panel.unfolded.add(ground.spot_home(parent["spot"].id))
    panel._render()
    row = next(
        index
        for index in range(panel.table.rowCount())
        if (line := panel._line(index)) is not None
        and line[1] is not None
        and getattr(line[1].get("deposit"), "id", None) == deposit_id
    )

    def select() -> None:
        item = panel.table.item(row, ground_qt.COORDINATES_COLUMN)
        assert item is not None
        panel.table.scrollToItem(item)
        QApplication.processEvents()
        QTest.mouseClick(
            panel.table.viewport(), Qt.MouseButton.LeftButton, pos=panel.table.visualItemRect(item).center()
        )

    select()
    assert panel.editing_deposit is not None and panel.editing_deposit.id == deposit_id
    panel.note.setText("draft of removed deposit")
    conn = db.connect(engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        old = conn.execute("SELECT * FROM ground_deposits WHERE id = ?", (deposit_id,)).fetchone()
        columns = [name for name in old.keys() if name != "id"]
        values = tuple(old[name] for name in columns)
        conn.execute("DELETE FROM ground_deposits WHERE id = ?", (deposit_id,))
        query = (
            "INSERT INTO ground_deposits (" + ",".join(columns) + ") VALUES (" + ",".join("?" for _ in columns) + ")"
        )
        assert conn.execute(query, values).lastrowid == deposit_id
        conn.commit()
    finally:
        conn.close()
    panel.mark_stale()
    panel._load_survey(force=True)
    assert wait(lambda: panel._read_status == "ready" and panel._command_current(panel._command_capture()))
    before = deposits(lane)
    panel.save()
    assert engine.flush_writes(5) and deposits(lane) == before
    assert panel.note.text() == "draft of removed deposit"
    select()
    assert panel.note.text() == "draft of removed deposit"
    panel.save()
    assert wait(lambda: not panel._pending_form and deposits(lane)[0]["note"] == "draft of removed deposit")


def test_ground_notification_revokes_a_suspended_draft_without_erasing_it(lane: Any) -> None:
    panel, main, engine = lane.panel, lane.main, lane.engine
    _open_existing(panel)
    spot_id = panel.editing.id
    panel.note.setText("suspended draft")
    main.open_system(903, "Other synthetic system", facet="ground", allow_enrichment=False)
    assert wait(lambda: panel.address == 903)
    conn = db.connect(engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE ground_spots SET note = ? WHERE id = ?", ("new received source", spot_id))
        conn.commit()
    finally:
        conn.close()
    engine._emit("ground", {"system_address": ADDRESS})
    QApplication.processEvents()
    main.open_system(ADDRESS, "Synthetic ground lane", facet="ground", allow_enrichment=False)
    assert wait(
        lambda: (
            panel.body == BODY and panel._read_status == "ready" and panel._command_current(panel._command_capture())
        )
    )
    assert panel.note.text() == "suspended draft"
    panel.save()
    assert engine.flush_writes(5)
    assert _spots(lane)[0]["note"] == "new received source"


def test_fresh_manual_entry_needs_no_invented_row_after_ground_update(lane: Any) -> None:
    panel = lane.panel
    panel.clear_form()
    panel.number.setValue(18)
    panel.coordinates.setText("1.0100 / 2.0100")
    panel.note.setText("new independent entry")
    panel.mark_stale()
    panel._load_survey(force=True)
    assert wait(lambda: panel._read_status == "ready" and panel._command_current(panel._command_capture()))
    assert panel.note.text() == "new independent entry"
    panel.save()
    assert wait(lambda: not panel._pending_form and len(_spots(lane)) == 2)
    assert [row["note"] for row in _spots(lane)] == ["original", "new independent entry"]


def test_real_rig_recovery_and_undo_preserve_the_open_spot_draft(lane: Any, monkeypatch: Any) -> None:
    panel, engine = lane.panel, lane.engine
    launch = NOW - timedelta(minutes=10)
    harvest = NOW - timedelta(minutes=8)
    engine.live.feed_events([{"timestamp": iso_utc(launch), "event": "LaunchSRV", "SRVType": "mev_rhino", "ID": 1}])
    status = SurfaceStatus(iso_utc(NOW), BODY, 1.0, 2.0, 1.0, 0.0, 6_000_000.0, "srv")
    monkeypatch.setattr(engine, "surface_status", lambda: status)
    conn = db.connect(engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.insert_ground_sample(
            conn,
            iso_utc(harvest),
            "harvest",
            ADDRESS,
            BODY,
            1.0,
            2.0,
            1.0,
            0.0,
            6_000_000.0,
            "mev_rhino",
            "iridium",
            16,
        )
        conn.commit()
    finally:
        conn.close()
    panel.mark_stale()
    panel._load_survey(force=True)
    assert wait(lambda: panel._read_status == "ready" and panel._command_current(panel._command_capture()))
    _open_existing(panel)
    panel.note.setText("draft during recovery")
    panel._status = status
    panel._rigs = engine.rig_range()
    assert panel._rigs is not None
    panel._show_live(status)
    click_visible(panel.rigs_recovered)
    assert wait(
        lambda: (
            engine.rigs_recovered()
            and panel._read_status == "ready"
            and panel._command_current(panel._command_capture())
        )
    )
    assert panel.note.text() == "draft during recovery" and not panel._form_authority_revoked
    panel._show_live(status)
    click_visible(panel.rigs_recovered)
    assert wait(
        lambda: (
            not engine.rigs_recovered()
            and panel._read_status == "ready"
            and panel._command_current(panel._command_capture())
        )
    )
    assert panel.note.text() == "draft during recovery" and not panel._form_authority_revoked
    panel.save()
    assert wait(lambda: not panel._pending_form and _spots(lane)[0]["note"] == "draft during recovery")


def test_rig_recovery_flag_does_not_hide_a_combined_ground_mutation(lane: Any) -> None:
    panel, engine = lane.panel, lane.engine
    _open_existing(panel)
    panel.note.setText("draft before combined event")
    conn = db.connect(engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE ground_spots SET note = ? WHERE id = ?", ("changed spot", panel.editing.id))
        conn.commit()
    finally:
        conn.close()
    engine._emit("ground", {"system_address": ADDRESS, "rig_recovery": True, "ground_change": True})
    assert wait(lambda: panel._form_authority_revoked)
    assert wait(lambda: panel._read_status == "ready" and panel._command_current(panel._command_capture()))
    panel.save()
    assert engine.flush_writes(5) and _spots(lane)[0]["note"] == "changed spot"
    assert panel.note.text() == "draft before combined event"
