# SPDX-License-Identifier: GPL-3.0-or-later
"""Ground gestures follow a received market context without losing drafts."""

from __future__ import annotations

from threading import Event
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit.app.ground_qt import COORDINATES_COLUMN, GroundPanel
from emerit.app.qt import MainWindow
from emerit.storage import db, repo
from tests import test_ground_read_lane_qt as ground_lane_cases
from tests.test_ground_read_lane_qt import ADDRESS, BODY, click_visible, wait

native_lane = ground_lane_cases.lane


@pytest.fixture
def lane(native_lane: Any) -> Any:
    return native_lane


@pytest.fixture
def initial_receipts(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    events: list[tuple[Any, ...]] = []
    receive = MainWindow._receive_market_selection_stamp
    load = GroundPanel._load_survey
    apply = GroundPanel._apply

    def recorded_receive(main: Any, stamp: Any) -> bool:
        previous = getattr(main, "_market_selection_stamp", None)
        accepted = receive(main, stamp)
        events.append(("selection", previous, stamp, accepted))
        return accepted

    def recorded_load(panel: Any, *, force: bool = False) -> None:
        events.append(("read", panel.address, force))
        load(panel, force=force)

    def recorded_apply(panel: Any, value: Any, **kwargs: Any) -> None:
        apply(panel, value, **kwargs)
        events.append(("survey", panel.address, panel.body, panel._command_current(panel._command_capture())))

    monkeypatch.setattr(MainWindow, "_receive_market_selection_stamp", recorded_receive)
    monkeypatch.setattr(GroundPanel, "_load_survey", recorded_load)
    monkeypatch.setattr(GroundPanel, "_apply", recorded_apply)
    return events


def _spots(lane: Any) -> list[dict[str, Any]]:
    conn = db.connect_readonly(lane.engine.settings.db_path)
    try:
        return [dict(row) for row in repo.ground_spots(conn, ADDRESS, BODY)]
    finally:
        conn.close()


def _open_existing(panel: Any) -> None:
    row = next(index for index in range(panel.table.rowCount()) if (panel._entry(index) or {}).get("number") == 17)
    item = panel.table.item(row, COORDINATES_COLUMN)
    assert item is not None
    panel.table.scrollToItem(item)
    QApplication.processEvents()
    QTest.mouseClick(panel.table.viewport(), Qt.MouseButton.LeftButton, pos=panel.table.visualItemRect(item).center())
    assert panel.editing is not None and panel.editing.number == 17


def test_first_received_market_choice_keeps_ground_usable_without_a_facet_switch(
    initial_receipts: list[tuple[Any, ...]], lane: Any
) -> None:
    selections = [event for event in initial_receipts if event[0] == "selection"]
    assert any(event[1] is None and isinstance(event[2], str) and event[3] for event in selections)
    forced = next(index for index, event in enumerate(initial_receipts) if event[0] == "read" and event[2])
    assert any(event == ("survey", ADDRESS, BODY, True) for event in initial_receipts[:forced])
    assert lane.main.consulted.facet() == "ground"


def test_market_receipt_revokes_then_reconciles_once_and_preserves_editor(
    lane: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    panel, main, engine = lane.panel, lane.main, lane.engine
    current = main._market_selection_stamp
    assert isinstance(current, str)
    calls: list[int] = []
    entered, release = Event(), Event()
    lane.releases.append(release)
    read = engine.ground_view

    def held(address: int) -> Any:
        calls.append(address)
        entered.set()
        assert release.wait(10)
        return read(address)

    monkeypatch.setattr(engine, "ground_view", held)
    assert main._receive_market_selection_stamp(current)
    QApplication.processEvents()
    assert calls == [] and panel._command_current(panel._command_capture())

    _open_existing(panel)
    panel.note.setText("synthetic unsaved draft")
    original = _spots(lane)

    # Both notifications belong to this commit and are queued before Qt handles either.
    engine.set_markets_excluded(ADDRESS, {987654}).result(10)
    assert wait(entered.is_set)
    assert not panel._command_current(panel._command_capture())
    assert panel.note.text() == "synthetic unsaved draft"
    panel.save()
    assert _spots(lane) == original
    release.set()
    assert wait(lambda: panel._read_status == "ready" and panel._command_current(panel._command_capture()))
    assert calls == [ADDRESS]
    assert panel.note.text() == "synthetic unsaved draft"
    click_visible(panel.save_button)
    assert wait(lambda: not panel._pending_form and _spots(lane)[0]["note"] == "synthetic unsaved draft")
    assert len(_spots(lane)) == len(original)


def test_stale_form_submission_is_refused_without_losing_values(lane: Any) -> None:
    panel = lane.panel
    home = next(row for row in panel.rows if row.get("number") == 17)
    assert panel.new_deposit(home, (1.01, 2.01))
    panel.coordinates.setText("1.0100 / 2.0100")
    panel.ore_checks["iridium"].setChecked(True)
    panel.note.setText("unwritten draft")
    panel.projection_context_changed()  # unchanged provider is a strict no-op
    assert panel._command_current(panel._command_capture())
    panel.invalidate_commands()
    panel.save()
    assert panel.note.text() == "unwritten draft" and panel.ore_checks["iridium"].isChecked()
    conn = db.connect_readonly(lane.engine.settings.db_path)
    try:
        assert repo.ground_deposits(conn, ADDRESS, BODY) == []
    finally:
        conn.close()


def test_market_and_ground_notifications_follow_the_same_durable_commit(lane: Any) -> None:
    engine = lane.engine
    received: list[tuple[str, str]] = []

    def observe(kind: str, _payload: Any) -> None:
        if kind in ("market_selection", "ground"):
            received.append((kind, engine.market_selection_stamp()))

    engine.subscribe(observe)
    try:
        handle = engine.set_markets_excluded(ADDRESS, {987654})
        handle.result(10)
        assert [kind for kind, _stamp in received] == ["ground", "market_selection"]
        assert all(stamp == handle.selection_receipt["selection"]["stamp"] for _kind, stamp in received)
        assert wait(lambda: lane.panel._command_current(lane.panel._command_capture()))
        received.clear()
        engine.set_markets_excluded(ADDRESS, {987654}).result(10)
        assert [kind for kind, _stamp in received] == ["market_selection"]
        assert wait(lambda: lane.main._market_selection_stamp == handle.selection_receipt["selection"]["stamp"])
        assert wait(lambda: lane.panel._command_current(lane.panel._command_capture()))
    finally:
        engine.unsubscribe(observe)


def test_hidden_ground_waits_until_return_before_reading_new_context(
    lane: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    panel, main, engine = lane.panel, lane.main, lane.engine
    main.tabs.setCurrentWidget(main.candidates_page)
    QApplication.processEvents()
    calls: list[int] = []
    read = engine.ground_view

    def counted(address: int) -> Any:
        calls.append(address)
        return read(address)

    monkeypatch.setattr(engine, "ground_view", counted)
    handle = engine.set_markets_excluded(ADDRESS, {987654})
    handle.result(10)
    assert wait(lambda: main._market_selection_stamp == handle.selection_receipt["selection"]["stamp"])
    assert calls == [] and not panel._command_current(panel._command_capture())
    main.tabs.setCurrentWidget(main.consulted)
    assert wait(lambda: panel._read_status == "ready" and panel._command_current(panel._command_capture()))
    assert calls == [ADDRESS]


def test_deleted_edited_spot_is_not_recreated_by_a_later_save(lane: Any) -> None:
    panel, engine = lane.panel, lane.engine
    _open_existing(panel)
    spot_id = panel.editing.id
    panel.note.setText("keep this draft")
    engine.delete_ground_spot(ADDRESS, spot_id).result(10)
    panel.mark_stale()
    panel._load_survey(force=True)
    assert wait(lambda: panel._read_status == "ready" and panel._command_current(panel._command_capture()))
    assert _spots(lane) == []
    panel.save()
    assert panel.note.text() == "keep this draft" and _spots(lane) == []


def test_two_committed_choices_never_admit_the_first_pending_reply(lane: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    panel, main, engine = lane.panel, lane.main, lane.engine
    entered, release = Event(), Event()
    lane.releases.append(release)
    calls: list[int] = []
    applied: list[str] = []
    read, apply = engine.ground_view, panel._apply

    def held(address: int) -> Any:
        calls.append(address)
        if len(calls) == 1:
            entered.set()
            assert release.wait(10)
        return read(address)

    def recorded(value: Any, **kwargs: Any) -> None:
        applied.append(main._market_selection_stamp)
        apply(value, **kwargs)

    monkeypatch.setattr(engine, "ground_view", held)
    monkeypatch.setattr(panel, "_apply", recorded)
    first = engine.set_markets_excluded(ADDRESS, {987654})
    first.result(10)
    assert wait(entered.is_set)
    second = engine.set_markets_excluded(ADDRESS, {987655})
    second.result(10)
    assert wait(lambda: main._market_selection_stamp == second.selection_receipt["selection"]["stamp"])
    assert first.selection_receipt["selection"]["stamp"] != main._market_selection_stamp
    assert not panel._command_current(panel._command_capture())
    release.set()
    assert wait(lambda: panel._read_status == "ready" and panel._command_current(panel._command_capture()))
    assert calls == [ADDRESS, ADDRESS]
    assert applied == [second.selection_receipt["selection"]["stamp"]]


@pytest.mark.parametrize("failed_kind", ["ground", "market_selection"])
def test_market_listener_failure_does_not_lose_ground_notification_or_repeat_write(lane: Any, failed_kind: str) -> None:
    engine = lane.engine
    events: list[str] = []

    def listener(kind: str, _payload: Any) -> None:
        if kind in ("market_selection", "ground"):
            events.append(kind)
        if kind == failed_kind:
            raise ValueError("synthetic listener failure")

    engine.subscribe(listener)
    try:
        handle = engine.set_markets_excluded(ADDRESS, {987654})
        handle.result(10)
        assert handle.committed and handle.callback_error is None
        assert events == ["ground", "market_selection"]
        assert engine.market_selection_stamp() == handle.selection_receipt["selection"]["stamp"]
    finally:
        engine.unsubscribe(listener)


def test_market_notification_after_a_blocked_ground_turn_admits_only_the_final_context(
    lane: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Qt turn between actual commit notifications cannot lose the user's draft or admit an old read."""
    panel, main, engine = lane.panel, lane.main, lane.engine
    _open_existing(panel)
    panel.note.setText("Keep the synthetic draft across interleaved notifications")
    signature, original_rows = panel._draft_signature(), _spots(lane)
    prior_stamp = main._market_selection_stamp
    entered, release = Event(), Event()
    lane.releases.append(release)
    events: list[tuple[str, Any]] = []
    reads: list[int] = []
    applied: list[str] = []
    listener, read, apply = main.listener, engine.ground_view, panel._apply

    def hold_first(address: int) -> Any:
        value = read(address)
        reads.append(address)
        if len(reads) == 1:
            entered.set()
            assert release.wait(10)
        return value

    def retain(kind: str, payload: Any) -> None:
        if kind in ("market_selection", "ground"):
            events.append((kind, payload))
        else:
            listener(kind, payload)

    def record_application(value: Any, **kwargs: Any) -> None:
        applied.append(main._market_selection_stamp)
        apply(value, **kwargs)

    monkeypatch.setattr(engine, "ground_view", hold_first)
    monkeypatch.setattr(panel, "_apply", record_application)
    engine.unsubscribe(listener)
    engine.subscribe(retain)
    try:
        handle = engine.set_markets_excluded(ADDRESS, {987654})
        handle.result(10)
        assert [kind for kind, _payload in events] == ["ground", "market_selection"]
        stamp = handle.selection_receipt["selection"]["stamp"]
        assert isinstance(stamp, str) and stamp != prior_stamp

        listener(*events[0])
        assert wait(entered.is_set)  # A full UI turn occurs while the first real reader is held.
        old_token, old_key = panel._read_token, panel._cache_key
        assert main._market_selection_stamp == prior_stamp
        assert panel._draft_signature() == signature and _spots(lane) == original_rows

        listener(*events[1])
        assert wait(lambda: main._market_selection_stamp == stamp)
        assert panel._read_token > old_token and panel._provided_cache_key(ADDRESS) != old_key
        assert not panel._command_current(panel._command_capture())
        assert panel._draft_signature() == signature and _spots(lane) == original_rows
        release.set()
        assert wait(lambda: panel._read_status == "ready" and panel._command_current(panel._command_capture()))
        assert reads == [ADDRESS, ADDRESS]
        assert applied == [stamp]
        assert panel._cache_key == panel._provided_cache_key(ADDRESS)
        assert panel._survey_source_revision == main.sheet_cache.source_revision(ADDRESS, "ground:survey")
        assert panel._draft_signature() == signature and _spots(lane) == original_rows
        click_visible(panel.save_button)
        assert wait(
            lambda: (
                not panel._pending_form
                and _spots(lane)[0]["note"] == "Keep the synthetic draft across interleaved notifications"
            )
        )
        assert len(_spots(lane)) == len(original_rows)
    finally:
        release.set()
        engine.unsubscribe(retain)
        engine.subscribe(listener)


def test_first_market_receipt_while_hidden_reconciles_on_real_return(
    lane: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    panel, main, engine = lane.panel, lane.main, lane.engine
    stamp = engine.market_selection_stamp()
    main.sheet_cache.discard(panel._cache_key)
    main._market_selection_stamp = None  # Prepare an initial, not-yet-received UI context.
    panel.stale = True
    panel.show_system(ADDRESS, "Synthetic ground lane")
    assert wait(lambda: panel._read_status == "ready" and panel._command_current(panel._command_capture()))
    main.tabs.setCurrentWidget(main.candidates_page)
    QApplication.processEvents()
    reads: list[int] = []
    original = engine.ground_view

    def read(address: int) -> Any:
        reads.append(address)
        return original(address)

    monkeypatch.setattr(engine, "ground_view", read)
    assert main._receive_market_selection_stamp(stamp)
    QApplication.processEvents()
    assert reads == [] and not panel._command_current(panel._command_capture())
    main.tabs.setCurrentWidget(main.consulted)
    assert wait(lambda: panel._read_status == "ready" and panel._command_current(panel._command_capture()))
    assert reads == [ADDRESS]


@pytest.mark.parametrize("failed_kind", ["ground", "market_selection"])
def test_notification_error_after_commit_attempts_both_without_retry(
    lane: Any, monkeypatch: pytest.MonkeyPatch, failed_kind: str
) -> None:
    engine = lane.engine
    original = engine._emit
    events: list[str] = []

    def failing_emit(kind: str, payload: Any) -> None:
        if kind in ("market_selection", "ground"):
            events.append(kind)
        if kind == failed_kind:
            raise ValueError("synthetic notification failure")
        original(kind, payload)

    monkeypatch.setattr(engine, "_emit", failing_emit)
    handle = engine.set_markets_excluded(ADDRESS, {987654})
    handle.result(10)
    assert handle.committed and isinstance(handle.callback_error, ValueError)
    assert events == ["ground", "market_selection"]
    assert engine.market_selection_stamp() == handle.selection_receipt["selection"]["stamp"]
