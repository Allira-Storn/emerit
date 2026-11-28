"""Offscreen worker-isolation witness; run only after the final suite is idle."""

import os
import threading

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from emerit.app.qt import ViewWorker  # noqa: E402


def test_local_long_calculation_does_not_block_guide_and_keeps_latest_pending():
    started, release, guide_done, latest_done = (threading.Event() for _ in range(4))
    outcomes = []
    local = ViewWorker(lambda name, result: outcomes.append((name, result)), thread_name="synthetic-local-ranking")
    guide = ViewWorker(lambda name, result: guide_done.set(), thread_name="synthetic-guide")

    def long_calculation():
        started.set()
        assert release.wait(5)
        return "first"

    def latest():
        latest_done.set()
        return "latest"

    try:
        local.request("local", long_calculation)
        assert started.wait(5)
        local.request("local", lambda: "obsolete")
        local.request("local", latest)
        guide.request("guide", lambda: "ready")
        assert guide_done.wait(2), "a local calculation blocked the separate guide worker"
        release.set()
        assert latest_done.wait(5)
    finally:
        release.set()
        local.stop()
        guide.stop()
    assert ("local", "obsolete") not in outcomes
