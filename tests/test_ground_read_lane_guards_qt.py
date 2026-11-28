# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""The isolated reader preserves native completion, error and context boundaries."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from emerit.storage import db, repo
from tests.test_candidates import _system
from tests.test_ground_read_lane_qt import ADDRESS, BODY, NOW, deposits, save_entry, wait
from tests.test_ground_read_lane_qt import lane as lane


def test_an_exception_retires_its_applier_and_the_owned_reader_still_delivers(lane: Any) -> None:
    main = lane.main
    received: list[Any] = []
    worker_names: list[str] = []

    def fail() -> None:
        worker_names.append(threading.current_thread().name)
        raise OSError("synthetic reader failure")

    def receive(result: Any) -> None:
        received.append((result, "test:ground-failure" in main._appliers))

    main._request_ground_once("test:ground-failure", fail, receive)
    assert wait(lambda: bool(received))
    assert isinstance(received[0][0], OSError) and received[0][1] is False
    assert worker_names == ["emerit-ground"]
    main._request_ground_once("test:ground-recovery", lambda: lane.engine.ground_view(ADDRESS), received.append)
    assert wait(lambda: len(received) == 2)
    assert received[1]["address"] == ADDRESS
    assert "test:ground-recovery" not in main._appliers
    main.stop_views()
    assert not main.ground_views._thread.is_alive()


def test_without_background_workers_the_existing_three_argument_dispatch_is_preserved(
    lane: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = lane.main
    calls: list[Any] = []
    received: list[Any] = []
    original = main._request_once

    def dispatch(name: str, compute: Any, apply: Any) -> None:
        calls.append((name, compute, apply))
        original(name, compute, apply)

    def compute() -> Any:
        return lane.engine.ground_view(ADDRESS)

    # Restore both owned workers before the fixture stops them.
    with monkeypatch.context() as patch:
        patch.setattr(main, "ground_views", None)
        patch.setattr(main, "views", None)
        patch.setattr(main, "_request_once", dispatch)
        main._request_ground_once("test:ground-inline", compute, received.append)
        assert len(received) == 1 and received[0]["address"] == ADDRESS
    assert len(calls) == 1 and calls[0][:2] == ("test:ground-inline", compute)
    assert "test:ground-inline" not in main._appliers


def test_a_failed_ground_read_keeps_the_draft_and_retry_does_not_repeat_a_write(
    lane: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    panel = lane.panel
    panel._open_form()
    panel.number.setValue(6)
    panel.note.setText("Keep the uncommitted draft")
    panel.ore_checks["iridium"].setChecked(True)
    signature = panel._draft_signature()
    original = lane.engine.ground_view
    calls: list[int] = []

    def read(address: int) -> Any:
        calls.append(address)
        if len(calls) == 1:
            raise OSError("synthetic private read detail")
        return original(address)

    monkeypatch.setattr(lane.engine, "ground_view", read)
    panel.mark_stale()
    panel._load_survey(force=True)
    assert wait(lambda: panel._read_status == "error")
    assert not panel._cache_commands_current and not panel._read_pending
    assert panel._draft_signature() == signature
    assert "private" not in panel.read_message.text() and deposits(lane) == []
    panel.retry_read.click()
    assert wait(lambda: panel._read_status == "ready" and panel._cache_commands_current)
    assert calls == [ADDRESS, ADDRESS]
    assert panel._draft_signature() == signature and deposits(lane) == []
    assert not any(":ground:read:" in name for name in lane.main._appliers)


def test_a_late_ground_answer_cannot_replace_a_new_system_or_erase_its_suspended_draft(
    lane: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    other_address, other_name, other_body = 903, "Synthetic other lane", "Synthetic other lane 1"
    conn = db.connect(lane.engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _system(conn, other_address, other_name, lane.engine.settings.power, "Exploited")
        repo.upsert_body(
            conn,
            other_address,
            other_name,
            1,
            other_body,
            "Rocky body",
            "rocky",
            True,
            1200,
            0.12,
            NOW.isoformat(),
            "journal",
        )
        repo.upsert_body_mining_locations(conn, other_address, other_name, 1, other_body, 2, NOW.isoformat(), "journal")
        conn.commit()
    finally:
        conn.close()
    panel = lane.panel
    panel._open_form()
    panel.number.setValue(6)
    panel.coordinates.setText("1.25 / 2.5")
    panel.note.setText("Only the first system owns this draft")
    panel.ore_checks["iridium"].setChecked(True)
    signature = panel._draft_signature()
    entered, release = threading.Event(), threading.Event()
    lane.releases.append(release)
    original = lane.engine.ground_view
    held = False

    def read(address: int) -> Any:
        nonlocal held
        result = original(address)
        if address == ADDRESS and not held:
            held = True
            entered.set()
            assert release.wait(10)
        return result

    monkeypatch.setattr(lane.engine, "ground_view", read)
    panel.mark_stale()
    panel._load_survey(force=True)
    assert wait(entered.is_set)
    old_token = panel._read_token
    lane.main.open_system(other_address, other_name, facet="ground", allow_enrichment=False)
    assert wait(lambda: panel.address == other_address and panel._read_token > old_token)
    release.set()
    assert wait(lambda: panel._read_status == "ready" and panel.body == other_body)
    assert panel.data["address"] == other_address and not panel.note.text()
    assert not panel._pending_form and panel._cache_commands_current
    lane.main.open_system(ADDRESS, "Synthetic ground lane", facet="ground", allow_enrichment=False)
    assert wait(lambda: panel._read_status == "ready" and panel.body == BODY)
    assert panel._draft_signature() == signature and deposits(lane) == []


def test_a_fast_read_does_not_acknowledge_or_duplicate_a_write_before_its_commit(
    lane: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = threading.Event(), threading.Event()
    lane.releases.append(release)
    original = repo.save_ground_deposit
    calls: list[int] = []

    def write(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        entered.set()
        assert release.wait(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(repo, "save_ground_deposit", write)
    save_entry(lane, "The commit must precede acknowledgement")
    assert wait(entered.is_set)
    assert lane.panel._pending_form and not lane.panel.save_button.isEnabled()
    assert deposits(lane) == []
    lane.panel._load_survey(force=True)
    assert wait(lambda: lane.panel._read_status == "ready")
    assert lane.panel._pending_form and not lane.panel.save_button.isEnabled()
    assert lane.panel.note.text() == "The commit must precede acknowledgement"
    QTest.mouseClick(lane.panel.save_button, Qt.MouseButton.LeftButton)
    assert calls == [1] and deposits(lane) == []
    release.set()
    assert wait(lambda: not lane.panel._pending_form and lane.panel._cache_commands_current)
    assert [row["note"] for row in deposits(lane)] == ["The commit must precede acknowledgement"]


def test_a_commit_notification_supersedes_its_inflight_survey_without_losing_the_next_draft(
    lane: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    panel, main, engine = lane.panel, lane.main, lane.engine
    entered, release = threading.Event(), threading.Event()
    lane.releases.append(release)
    notifications: list[Any] = []
    reads: list[int] = []
    writes: list[int] = []
    original_listener = main.listener
    original_read, original_write = engine.ground_view, repo.save_ground_deposit

    def retain(kind: str, payload: Any) -> None:
        if kind == "ground" and payload.get("system_address") == ADDRESS:
            notifications.append((kind, payload))
        else:
            original_listener(kind, payload)

    def read(address: int) -> Any:
        result = original_read(address)
        reads.append(address)
        if len(reads) == 1:
            entered.set()
            assert release.wait(10)
        return result

    def write(*args: Any, **kwargs: Any) -> Any:
        writes.append(1)
        return original_write(*args, **kwargs)

    monkeypatch.setattr(engine, "ground_view", read)
    monkeypatch.setattr(repo, "save_ground_deposit", write)
    engine.unsubscribe(original_listener)
    engine.subscribe(retain)
    try:
        save_entry(lane, "Commit before the original notification is delivered")
        assert wait(lambda: entered.is_set() and bool(notifications) and not panel._pending_form)
        assert len(writes) == len(notifications) == 1
        assert [row["note"] for row in deposits(lane)] == ["Commit before the original notification is delivered"]
        old_token = panel._read_token
        old_version = panel._data_version
        old_revision = main.sheet_cache.source_revision(ADDRESS, "ground:survey")
        panel.number.setValue(6)
        panel.note.setText("Keep this next entry through the refresh")
        panel.ore_checks["iridium"].setChecked(True)
        signature = panel._draft_signature()
        # Deliver the actual post-COMMIT event through its original Qt bridge.
        original_listener(*notifications[0])
        assert wait(lambda: main.sheet_cache.source_revision(ADDRESS, "ground:survey") != old_revision)
        before_release = {
            "old_token": old_token,
            "current_token": panel._read_token,
            "pending": panel._read_pending,
            "draft_preserved": panel._draft_signature() == signature,
            "committed_rows": len(deposits(lane)),
            "reads_after_select": list(reads),
            "writes": len(writes),
            "source_before": old_revision,
            "source_current": main.sheet_cache.source_revision(ADDRESS, "ground:survey"),
        }
        release.set()
        rearmed = wait(
            lambda: (
                len(reads) == 2 and panel._read_status == "ready" and panel._command_current(panel._command_capture())
            )
        )
        proof = {
            "before_release": before_release,
            "rearmed": rearmed,
            "reads": reads,
            "writes": len(writes),
            "read_status": panel._read_status,
            "pending": panel._read_pending,
            "draft_preserved": panel._draft_signature() == signature,
            "data_version_before": old_version,
            "data_version_after": panel._data_version,
            "received_revision": panel._survey_source_revision,
            "current_revision": main.sheet_cache.source_revision(ADDRESS, "ground:survey"),
        }
        (tmp_path / "commit_notification_proof.json").write_text(json.dumps(proof, indent=2), encoding="utf-8")
        assert rearmed, proof
        assert panel._data_version > old_version
        assert panel._survey_source_revision == main.sheet_cache.source_revision(ADDRESS, "ground:survey")
        assert panel._draft_signature() == signature and writes == [1]
        assert len(deposits(lane)) == 1
    finally:
        release.set()
        engine.unsubscribe(retain)
        engine.subscribe(original_listener)
