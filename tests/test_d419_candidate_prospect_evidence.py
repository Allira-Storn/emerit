# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Synthetic event evidence never upgrades legacy mention counts to measured ratios."""

from emerit import candidates, trials
from tests.test_candidates import RULES
from tests.test_d418_derived_consistency import _event, _seed


def _candidate_evidence(conn):
    rings = candidates._prospecting(conn, 987654321, "Synthetic")
    key = next(iter(rings))
    return rings, key


def test_duplicate_mentions_do_not_inflate_a_covered_site(conn, settings):
    _seed(conn)
    conn.execute("BEGIN IMMEDIATE")
    _event(
        conn,
        4,
        "ProspectedAsteroid",
        {
            "Materials": [
                {"Name": "platinum", "Proportion": 25},
                {"Name": "platinum", "Proportion": 25},
            ]
        },
    )
    _event(conn, 5, "ProspectedAsteroid", {"Materials": [{"Name": "platinum", "Proportion": 0}]})
    conn.execute("COMMIT")
    assert trials.ensure_derived(conn, settings, RULES)
    rings, key = _candidate_evidence(conn)
    data = rings[key]["materials"]["platinum"]
    assert data["hits"] == 4  # Numeric entries retained for the historical display.
    assert data["event_known"] == 3 and data["event_positive"] == 2
    assert data["event_share"] == 35 / 300
    site, hotspot = candidates._site_evidence("platinum", {"key": key}, rings, {})
    assert not hotspot and site is None  # Events do not prove distinct asteroids for a site estimate.


def test_legacy_or_unattributable_event_has_no_precise_site_rate(conn, settings):
    _seed(conn)
    assert trials.ensure_derived(conn, settings, RULES)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE mining_sessions SET prospect_event_summary=NULL")
    conn.execute("COMMIT")
    rings, key = _candidate_evidence(conn)
    assert rings[key]["materials"]["platinum"]["hits"] == 1
    assert rings[key]["materials"]["platinum"]["event_share"] is None
    assert candidates._site_evidence("platinum", {"key": key}, rings, {})[0] is None

    conn.execute("BEGIN IMMEDIATE")
    _event(conn, 4, "ProspectedAsteroid", {"Materials": [{"Proportion": 15}]})
    conn.execute("COMMIT")
    assert trials.rebuild(conn, settings, RULES)
    rings, key = _candidate_evidence(conn)
    assert rings[key]["materials"]["platinum"]["event_share"] is None
    assert candidates._site_evidence("platinum", {"key": key}, rings, {})[0] is None


def test_missing_column_is_legacy_not_zero(conn, settings):
    _seed(conn)
    assert trials.ensure_derived(conn, settings, RULES)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("ALTER TABLE mining_sessions DROP COLUMN prospect_event_summary")
    conn.execute("COMMIT")
    rings, key = _candidate_evidence(conn)
    assert rings[key]["materials"]["platinum"]["event_share"] is None
    assert candidates._site_evidence("platinum", {"key": key}, rings, {})[0] is None


def test_corrupt_legacy_summary_does_not_erase_admitted_event_readings(conn, settings):
    _seed(conn)
    assert trials.ensure_derived(conn, settings, RULES)
    # Alter only the read boundary; do not mutate the rebuilt derived table.
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "CREATE TEMP VIEW mining_sessions AS SELECT system_address,body_name,prospected,started_at,"
        "'{' AS prospect_summary,prospect_event_summary FROM main.mining_sessions"
    )
    conn.execute("COMMIT")
    rings, key = _candidate_evidence(conn)
    item = rings[key]["materials"]["platinum"]
    assert item["hits"] is None and item["mean"] is None
    assert item["event_known"] == item["event_positive"] == 1
    assert item["event_mean"] == 10.0 and item["event_share"] == 0.1
    # Event evidence alone cannot establish a count of distinct asteroids.
    assert candidates._site_evidence("platinum", {"key": key}, rings, {})[0] is None


def test_res_evidence_requires_covered_events_and_preserves_known_zero(conn, settings):
    _seed(conn)
    conn.execute("BEGIN IMMEDIATE")
    _event(conn, 4, "ProspectedAsteroid", {"Materials": [{"Name": "platinum", "Proportion": 0}]})
    conn.execute("COMMIT")
    assert trials.ensure_derived(conn, settings, RULES)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE mining_sessions SET res_class='high'")
    conn.execute("COMMIT")
    evidence = trials.res_prospecting(conn, 987654321)
    assert len(evidence) == 1
    assert evidence[0]["asteroids"] == 2
    assert evidence[0]["covered"] == ("platinum",)
    assert evidence[0]["hits"] == {"platinum": 1}
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE mining_sessions SET prospect_event_summary=NULL")
    conn.execute("COMMIT")
    legacy = trials.res_prospecting(conn, 987654321)
    assert legacy[0]["covered"] == () and legacy[0]["hits"] == {}


def test_rounded_indices_do_not_present_positive_values_as_zero():
    assert candidates._rounded_product(100.0, 0.0000001, 1) is None
    assert candidates._rounded_product(100.0, 0.0, 1) == 0.0
    assert candidates._rounded_product(100.0, 0.1, 1) == 10.0
    assert candidates._value_index(100, {"hits": 1, "share": 0.0000001}) is None
    tiny = {"hits": 1, "asteroids": 1_000_000, "method": "laser"}
    assert candidates._measured_presence(tiny, None, 2) is None


def test_malformed_or_oversized_legacy_documents_are_not_decision_evidence(conn, settings):
    _seed(conn)
    assert trials.ensure_derived(conn, settings, RULES)
    for document in (
        '{"platinum":{"count":null,"sum":10,"max":10}}',
        '{"platinum":{"count":1,"count":2,"sum":10,"max":10}}',
        '{"platinum":{}}',
        '{"platinum":{"count":1,"sum":-5,"max":10}}',
        '{"platinum":{"count":1,"sum":10,"max":150}}',
        '{"platinum":{"count":1,"sum":101,"max":100}}',
        "{" + " " * trials.PROSPECT_EVENT_MAX_BYTES + "}",
        "[" * 2000 + "0" + "]" * 2000,
    ):
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE mining_sessions SET prospect_summary=?", (document,))
        conn.execute("COMMIT")
        rings, key = _candidate_evidence(conn)
        sample = rings[key]["materials"]["platinum"]
        assert sample["hits"] is None and sample["event_known"] == 1
        assert sample["event_mean"] == 10.0
        assert candidates._site_evidence("platinum", {"key": key}, rings, {})[0] is None


def test_unreadable_legacy_session_does_not_turn_other_session_mentions_into_a_total(conn, settings):
    _seed(conn)
    conn.execute("BEGIN IMMEDIATE")
    _event(conn, 4, "SupercruiseEntry", {})
    _event(conn, 5, "SupercruiseExit", {"BodyType": "PlanetaryRing", "Body": "Synthetic 2 A Ring"})
    _event(conn, 6, "ProspectedAsteroid", {"Materials": [{"Name": "platinum", "Proportion": 20.0}]})
    conn.execute("COMMIT")
    assert trials.ensure_derived(conn, settings, RULES)
    ids = [row[0] for row in conn.execute("SELECT session_id FROM mining_sessions ORDER BY session_id")]
    assert len(ids) == 2
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE mining_sessions SET prospect_summary='not-json' WHERE session_id=?", (ids[1],))
    conn.execute("COMMIT")
    rings, key = _candidate_evidence(conn)
    sample = rings[key]["materials"]["platinum"]
    assert not rings[key]["legacy_complete"] and sample["hits"] is None and sample["motherlode"] is None
    assert sample["event_known"] == 2 and sample["event_mean"] == 15.0
