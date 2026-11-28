# SPDX-License-Identifier: GPL-3.0-or-later
"""A health failure does not suppress the real two-sheet market update."""

from emerit.app.system_sheet import SystemSheet
from tests.test_d419_ground_context_sync_qt import lane as lane
from tests.test_d419_ground_context_sync_qt import native_lane as native_lane
from tests.test_ground_read_lane_qt import ADDRESS, wait


def test_health_failure_keeps_market_receipt_and_both_sheets(lane, monkeypatch, caplog):
    main, engine = lane.main, lane.engine
    selection = main._market_selection_ui
    seen = []
    original_receive = SystemSheet.market_selection_changed
    original_emit = engine._emit
    sentinel = "Synthetic_Health_Secret_Sentinel"

    def receive(sheet, facts):
        seen.append((sheet, facts.get("stamp")))
        return original_receive(sheet, facts)

    def emit(kind, payload):
        if kind == "health":
            raise RuntimeError(sentinel)
        return original_emit(kind, payload)

    engine.write_failure = {"label": "synthetic", "error": "synthetic", "at": "2026-09-14T20:00:00Z"}
    monkeypatch.setattr(SystemSheet, "market_selection_changed", receive)
    monkeypatch.setattr(engine, "_emit", emit)
    selection.begin(ADDRESS, frozenset({987654}), frozenset(), "exclude")
    assert wait(
        lambda: (
            ADDRESS not in selection.pending
            and selection.feedback.get(ADDRESS) is not None
            and selection.feedback[ADDRESS].phase == "read_failed"
        ),
        seconds=15,
    )
    assert wait(lambda: all(any(item[0] is sheet for item in seen) for sheet in main.sheets), seconds=15)
    receipt = selection.feedback[ADDRESS]
    actual = engine.market_selection_stamp()
    assert receipt.committed and receipt.facts["stamp"] == actual == main._market_selection_stamp
    assert all(any(item == (sheet, actual) for item in seen) for sheet in main.sheets)
    assert sentinel not in caplog.text
