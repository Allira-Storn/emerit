"""Exercise saved choice feedback and both real sheets under a scheduler failure."""

from emerit.app.system_sheet import SystemSheet
from tests.test_d419_ground_context_sync_qt import lane as lane
from tests.test_d419_ground_context_sync_qt import native_lane as native_lane
from tests.test_ground_read_lane_qt import ADDRESS, wait


def test_scheduler_failure_delivers_saved_stamp_to_both_sheets(lane, monkeypatch):
    main, engine = lane.main, lane.engine
    selection = main._market_selection_ui
    seen = []
    original_receive = SystemSheet.market_selection_changed
    original_request = engine._request_safely
    error = RuntimeError("synthetic scheduler failure")

    def receive(sheet, facts):
        seen.append((sheet, facts.get("stamp")))
        return original_receive(sheet, facts)

    def request(name, trigger, delay=None):
        if name == "candidates" and trigger == "market selection":
            raise error
        return original_request(name, trigger, delay)

    monkeypatch.setattr(SystemSheet, "market_selection_changed", receive)
    monkeypatch.setattr(engine, "_request_safely", request)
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
