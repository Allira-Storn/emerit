# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Live observations do not claim a committed database snapshot."""

from __future__ import annotations

import math
import sqlite3
from datetime import UTC, datetime

from emerit import trials
from emerit.app.live import LiveTracker
from emerit.prospect_event import interpret

NOW = datetime(2026, 9, 14, 20, 0, tzinfo=UTC)


def _session(*materials):
    session = trials.Session(
        session_id=1,
        visit_id=1,
        system_address=101,
        star_system="Synthetic",
        body_id=2,
        body_name="Synthetic 2 A Ring",
        res_class=None,
        threat=None,
        started_at="2026-09-14T20:00:00Z",
    )
    for values in materials:
        session.prospect_events.add(interpret({"Materials": values}))
        session.prospected += 1
    return session


def _p(value):
    return {"Name": "platinum", "Proportion": value}


def test_live_uses_event_values_not_raw_mentions_or_positive_mean():
    session = _session([_p(25), _p(25)], [_p(0)])
    session.prospect_summary = {"platinum": {"count": 3, "sum": 50.0, "max": 25.0, "motherlode": 1}}
    result = LiveTracker._session_state(session, NOW)
    assert result["prospect_events"]["source"] == "live"
    assert result["prospect_events"]["events"] == 2
    assert result["prospect_events"]["aligned"] is True
    row = result["prospect_events"]["materials"]["platinum"]
    assert row == {
        "known_events": 2,
        "positive_events": 1,
        "unknown_named_events": 0,
        "mean_known": 12.5,
        "maximum": 25.0,
        "presence": 0.5,
        "mass_fraction": 0.125,
        "cores": 1,
    }
    assert result["materials"]["platinum"] == {"hits": 1, "mean": 12.5, "max": 25.0, "share": 0.125, "cores": 1}


def test_incomplete_conflicting_and_unattributable_are_not_known_zero():
    session = _session([_p(25), _p(70)], [_p(0)])
    result = LiveTracker._session_state(session, NOW)
    row = result["prospect_events"]["materials"]["platinum"]
    assert (row["known_events"], row["positive_events"], row["unknown_named_events"]) == (1, 0, 1)
    assert row["mean_known"] == 0.0  # One real zero is known, but full coverage is not.
    assert row["presence"] is None and row["mass_fraction"] is None
    assert "platinum" not in result["materials"]

    unknown = _session([_p(25), {}])
    result = LiveTracker._session_state(unknown, NOW)
    assert result["prospect_events"]["unattributable_events"] == 1
    assert result["prospect_events"]["materials"]["platinum"]["mean_known"] == 25.0
    assert result["prospect_events"]["materials"]["platinum"]["mass_fraction"] is None
    assert "platinum" not in result["materials"]


def test_known_zero_and_small_positive_underflow_remain_distinct():
    zero = LiveTracker._session_state(_session([_p(0)]), NOW)
    z = zero["prospect_events"]["materials"]["platinum"]
    assert z["mean_known"] == z["presence"] == z["mass_fraction"] == 0.0
    tiny = LiveTracker._session_state(_session([_p(math.ulp(0.0))]), NOW)
    t = tiny["prospect_events"]["materials"]["platinum"]
    assert t["mean_known"] > 0 and t["presence"] == 1.0
    assert t["mass_fraction"] is None and "platinum" not in tiny["materials"]


def test_partial_and_core_only_evidence_stay_separate():
    session = _session([_p(0.1)], [])
    session.prospect_summary = {"platinum": {"count": 1}, "painite": {"motherlode": 2}}
    result = LiveTracker._session_state(session, NOW)["prospect_events"]["materials"]
    assert result["platinum"]["mean_known"] == 0.1
    assert result["platinum"]["presence"] is None
    assert result["painite"]["known_events"] == 0
    assert result["painite"]["mean_known"] is None
    assert result["painite"]["cores"] == 2


def test_count_mismatch_suppresses_measured_ratios():
    session = _session([_p(25)])
    session.prospected = 2
    result = LiveTracker._session_state(session, NOW)
    assert result["prospect_events"]["aligned"] is False
    row = result["prospect_events"]["materials"]["platinum"]
    assert row["presence"] is None and row["mass_fraction"] is None
    assert result["materials"] == {}


def test_live_snapshot_projection_never_reads_or_claims_a_database(monkeypatch):
    def fail(*_args, **_kwargs):
        raise AssertionError("Live projection must not open a database")

    monkeypatch.setattr(sqlite3, "connect", fail)
    result = LiveTracker._session_state(_session([_p(25)]), NOW)
    assert result["prospect_events"]["source"] == "live"
    assert result["prospect_events"]["materials"]["platinum"]["mass_fraction"] == 0.25
