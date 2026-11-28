# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Event-level evidence is rebuilt from retained synthetic observations."""

from emerit import trials
from emerit.prospect_aggregate import from_json
from tests.test_candidates import RULES
from tests.test_d418_derived_consistency import _event, _seed


def test_derived_session_keeps_mentions_and_event_observations_distinct(conn, settings):
    _seed(conn)
    conn.execute("BEGIN IMMEDIATE")
    _event(
        conn,
        4,
        "ProspectedAsteroid",
        {
            "Materials": [
                {"Name": "platinum", "Proportion": 25.0},
                {"Name": "$platinum_name;", "Proportion": 25.0},
            ]
        },
    )
    _event(conn, 5, "ProspectedAsteroid", {"Materials": [{"Name": "platinum", "Proportion": 0}]})
    conn.execute("COMMIT")
    assert trials.ensure_derived(conn, settings, RULES)
    row = conn.execute("SELECT prospected, prospect_summary, prospect_event_summary FROM mining_sessions").fetchone()
    aggregate = from_json(row["prospect_event_summary"], expected_events=3, max_bytes=trials.PROSPECT_EVENT_MAX_BYTES)
    assert aggregate is not None
    assert row["prospected"] == aggregate.events == 3
    assert aggregate.materials["platinum"].known_events == 3
    assert aggregate.materials["platinum"].positive_events == 2
    assert aggregate.presence("platinum") == 2 / 3
    assert aggregate.mass_fraction("platinum") == 35 / 300
    import json

    assert json.loads(row["prospect_summary"])["platinum"]["count"] == 4
    assert trials.ensure_derived(conn, settings, RULES) is False


def test_malformed_materials_are_retained_as_unknown_not_a_fake_zero(conn, settings):
    _seed(conn)
    conn.execute("BEGIN IMMEDIATE")
    _event(conn, 4, "ProspectedAsteroid", {"Materials": 42})
    conn.execute("COMMIT")
    assert trials.ensure_derived(conn, settings, RULES)
    row = conn.execute("SELECT prospect_event_summary FROM mining_sessions").fetchone()
    aggregate = from_json(row[0], expected_events=2, max_bytes=trials.PROSPECT_EVENT_MAX_BYTES)
    assert aggregate is not None and aggregate.unattributable_events == 1
    assert aggregate.presence("platinum") is None
    assert aggregate.mass_fraction("platinum") is None


def test_invalid_extreme_numbers_do_not_crash_or_contaminate_legacy_summary(conn, settings):
    _seed(conn)
    conn.execute("BEGIN IMMEDIATE")
    _event(conn, 4, "ProspectedAsteroid", {"Materials": [{"Name": "platinum", "Proportion": 10**400}]})
    _event(conn, 5, "ProspectedAsteroid", {"Materials": [{"Name": "platinum", "Proportion": float("nan")}]})
    _event(conn, 6, "ProspectedAsteroid", {"Materials": [{"Name": "platinum", "Proportion": -20}]})
    conn.execute("COMMIT")
    assert trials.ensure_derived(conn, settings, RULES)
    row = conn.execute("SELECT prospect_summary,prospect_event_summary FROM mining_sessions").fetchone()
    import json

    legacy = json.loads(row[0])["platinum"]
    assert legacy["count"] == 1 and legacy["sum"] == 10.0
    aggregate = from_json(row[1], expected_events=4, max_bytes=trials.PROSPECT_EVENT_MAX_BYTES)
    assert aggregate is not None and aggregate.unattributable_events == 3
    assert aggregate.mass_fraction("platinum") is None
