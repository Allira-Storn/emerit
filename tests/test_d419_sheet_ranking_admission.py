# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""A dated or revoked destination cannot become an on-site recommendation."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from emerit.app import present
from emerit.app.system_sheet import SystemSheet
from tests.test_here_screen import RULES, _candidate, _top


class Engine:
    def __init__(self, state, *, current=True, fail=False):
        self.state = state
        self.current = current
        self.fail = fail
        self.calls = 0

    def candidates_page(self, *_args, **_kwargs):
        return {
            "ranking_state": self.state,
            "ranking_epoch": "synthetic-epoch",
            "ranking_snapshot_at": "2026-10-30T00:00:00Z",
            "rows": [{"system_address": 2, "system_name": "Synthetic", "status": "à vérifier"}],
            "run": {"generated_at": "2026-10-30T00:00:00Z"},
        }

    def fresh_candidate(self, *_args, **_kwargs):
        self.calls += 1
        if self.fail:
            raise RuntimeError("synthetic failure")
        return {
            "status": "à vérifier",
            "merits_per_hour_est": 10,
            "evidence": {"test": "synthetic"},
            "evaluation_snapshot_at": "2026-10-30T00:01:00Z",
        }

    def ranking_still_current(self, epoch):
        return self.current and epoch == "synthetic-epoch"


@pytest.mark.parametrize("state", [None, "unavailable", "dated"])
def test_noncurrent_table_does_not_select_a_destination(state):
    engine = Engine(state)
    assert SystemSheet._top_candidate(SimpleNamespace(engine=engine), 1) is None
    assert engine.calls == 0


@pytest.mark.parametrize("current, fail", [(False, False), (True, True)])
def test_revocation_or_failed_local_evaluation_does_not_fall_back_to_table(current, fail):
    engine = Engine("current", current=current, fail=fail)
    assert SystemSheet._top_candidate(SimpleNamespace(engine=engine), 1) is None
    assert engine.calls == 1


def test_current_admission_and_current_local_result_are_both_kept():
    engine = Engine("current")
    selected = SystemSheet._top_candidate(SimpleNamespace(engine=engine), 1)
    assert selected["system_name"] == "Synthetic"
    assert not selected["fresh"] and selected["evidence"] == {"test": "synthetic"}
    assert selected["ranking_snapshot_at"] == "2026-10-30T00:00:00Z"
    assert selected["evaluation_snapshot_at"] == "2026-10-30T00:01:00Z"


def test_late_guide_is_refused_before_render_or_cache():
    owner = SimpleNamespace(
        engine=SimpleNamespace(ranking_epoch_matches=lambda _epoch: False),
        main=SimpleNamespace(_market_strict_verification_required=False),
        _guide_stale=False,
        _retire_mining_quotes=Mock(),
        _render_received_guide=Mock(),
        _cache_store_guide=Mock(),
    )
    SystemSheet._apply_guide(owner, {"ranking_epoch": "old-epoch"})
    assert owner._guide_stale
    owner._retire_mining_quotes.assert_called_once_with(expired=True)
    owner._render_received_guide.assert_not_called()
    owner._cache_store_guide.assert_not_called()


def test_elsewhere_discloses_both_received_capture_times():
    candidate = _candidate()
    top = {
        **_top(79359.0),
        "ranking_snapshot_at": "2026-10-30T00:00:00Z",
        "evaluation_snapshot_at": "2026-10-30T01:00:00Z",
    }
    banner = present.here_banner({"candidate": candidate}, None, RULES, top)
    assert banner is not None and banner["elsewhere"] is not None
    assert "actualité non garantie" in banner["elsewhere"]["text"]
    assert present._fmt_moment(top["ranking_snapshot_at"]) in banner["elsewhere"]["text"]
    assert present._fmt_moment(top["evaluation_snapshot_at"]) in banner["elsewhere"]["text"]
    landmarks = present.landmarks({}, candidate, top, RULES)
    assert landmarks is not None and "actualité non garantie" in str(landmarks.blocks)
