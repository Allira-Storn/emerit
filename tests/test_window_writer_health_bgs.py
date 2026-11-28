# SPDX-License-Identifier: GPL-3.0-or-later
"""A BGS goal follow-up is still attempted after an injected health error."""

from tests.test_engine_bgs_goals import ADDRESS, FIRST, _document, _goal
from tests.test_engine_bgs_goals import engine as engine


def test_committed_bgs_goal_emits_and_retains_health_error(engine):
    events = []
    engine.subscribe(lambda kind, payload: events.append((kind, payload)))
    error = RuntimeError("Synthetic_Health_Secret_Sentinel")

    def health():
        raise error

    engine._writes.on_ok = health
    handle = engine.set_bgs_goal(_goal(), expected_pair_revision=0, request_id="synthetic-health")
    assert handle.done.wait(10) and handle.committed and handle.callback_error is error
    assert _document(engine) == handle.receipt.document
    assert [(kind, payload) for kind, payload in events if kind == "bgs_goal"] == [
        ("bgs_goal", {"address": ADDRESS, "faction": FIRST, "request_id": "synthetic-health"})
    ]

    events.clear()
    unchanged = engine.set_bgs_goal(_goal(), expected_pair_revision=1, request_id="synthetic-noop")
    assert unchanged.done.wait(10) and unchanged.committed and unchanged.callback_error is error
    assert not unchanged.receipt.changed and not any(kind == "bgs_goal" for kind, _payload in events)
