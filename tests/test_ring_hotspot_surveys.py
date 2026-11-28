# SPDX-License-Identifier: GPL-3.0-or-later
"""Native coverage, unlike aggregate hotspot counts, can certify an absence."""

import json
import sqlite3

import pytest

from emerit import ring_hotspots
from emerit.observations import ops_from_journal_event
from emerit.storage import repo, schema

STAMP = "2026-11-01T00:00:00Z"
LATER = "2026-11-02T00:00:00Z"
SYSTEM = "Survey"
RING = "Survey 2 A Ring"
ADDRESS = 27


def event(**extra):
    return {
        "event": "SAASignalsFound",
        "SystemAddress": ADDRESS,
        "BodyID": 4,
        "BodyName": RING,
        "StarSystem": SYSTEM,
        "timestamp": STAMP,
        **extra,
    }


def apply(conn, settings, raw, source="journal"):
    repo.apply_many(
        conn, ops_from_journal_event(raw, source=source, gateway_at=None, settings=settings, enforce_scope=False)
    )


def records(conn):
    return ring_hotspots.read(conn, ADDRESS, SYSTEM)


@pytest.mark.parametrize(
    ("raw", "coverage", "found"),
    [
        ({}, "partial", {}),
        ({"Signals": []}, "complete", {}),
        ({"Signals": [{"Type": "Platinum", "Count": 2}]}, "complete", {"platinum": 2}),
        ({"Signals": {"platinum": 2}}, "partial", {}),
        ({"Signals": [{"Type": "Platinum", "Count": 2}, {}]}, "partial", {"platinum": 2}),
        ({"Signals": [{"Type": "Platinum", "Count": True}]}, "partial", {}),
        ({"Signals": [{"Type": "Plati num", "Count": 1}]}, "partial", {}),
        ({"Signals": [{"Type": "Platinum", "Count": 2}, {"Type": "platinum", "Count": 1}]}, "partial", {"platinum": 2}),
        ({"Signals": [{"Type": "$SAA_SignalType_Biological;", "Count": 2}]}, "partial", {}),
    ],
)
@pytest.mark.parametrize("source", ["journal", "eddn"])
def test_native_list_keeps_localized_evidence(conn, settings, raw, coverage, found, source):
    apply(conn, settings, event(**raw), source)
    merged, by_ring = records(conn)
    assert merged == found
    assert by_ring["2 a"] == {
        "ring": RING,
        "coverage": coverage,
        "scope": "ring",
        "signals": found,
        "source": source,
        "observed_at": STAMP,
    }


def test_local_mapping_marker_and_shared_mapping_have_distinct_coverage(conn, settings):
    apply(conn, settings, event(event="SAAScanComplete", timestamp=LATER), "eddn")
    assert records(conn)[1]["2 a"]["coverage"] == "partial"
    apply(conn, settings, event(event="SAAScanComplete", BodyID=5, BodyName="Survey 2 B Ring", timestamp=LATER))
    assert records(conn)[1]["2 b"]["coverage"] == "partial"
    assert records(conn)[1]["2 b"]["mapped"] is True
    apply(conn, settings, event(BodyID=5, BodyName="Survey 2 B Ring", Signals=[{"Type": "Tritium", "Count": 1}]))
    _, by_ring = records(conn)
    assert by_ring["2 b"]["signals"] == {"tritium": 1}
    assert by_ring["2 b"]["observed_at"] == STAMP


def test_no_localization_from_body_or_conflicting_ring_ids(conn, settings):
    apply(conn, settings, event(BodyID=3, BodyName="Survey 2", Signals=[{"Type": "Painite", "Count": 3}]))
    apply(conn, settings, event(Signals=[{"Type": "Platinum", "Count": 2}, {"Type": "Tritium", "Count": 1}]))
    apply(conn, settings, event(BodyID=9, Signals=[{"Type": "Platinum", "Count": 3}]), "eddn")
    merged, by_ring = records(conn)
    assert merged == {"painite": 3, "platinum": 3, "tritium": 1}
    assert by_ring["2"]["coverage"] == "partial" and by_ring["2"]["scope"] == "body"
    assert by_ring["2 a"]["coverage"] == "conflicting" and by_ring["2 a"]["signals"] == {"platinum": 2}


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(("partial", "status"), [({"platinum": 2}, "complete"), ({"tritium": 1}, "conflicting")])
def test_later_partial_never_certifies_or_silently_contradicts_a_native_list(conn, reverse, partial, status):
    events = [({"platinum": 2}, STAMP, "journal", True), (partial, LATER, "spansh", False)]
    for signals, at, source, complete in reversed(events) if reverse else events:
        repo.upsert_ring_signals(conn, ADDRESS, SYSTEM, 4, RING, signals, at, source, complete=complete)
    merged, by_ring = records(conn)
    assert set(merged) == {"platinum"} | partial.keys()
    assert by_ring["2 a"]["coverage"] == status
    if status == "complete":
        assert by_ring["2 a"]["observed_at"] == STAMP
    else:
        repo.upsert_ring_signals(conn, ADDRESS, SYSTEM, 4, RING, {}, "2026-11-03T00:00:00Z", "journal", complete=True)
        assert records(conn)[1]["2 a"]["coverage"] == "complete"


def test_v58_upgrades_only_matching_local_observations():
    with sqlite3.connect(":memory:", isolation_level=None) as conn:
        conn.executescript("""
            CREATE TABLE ring_signals(system_address,body_id,body_name,observed_at,source,signals, PRIMARY KEY(system_address,body_id));
            CREATE TABLE journal_events(event,payload);
            PRAGMA user_version=57;
            """)
        for number, source, signals in (
            (1, "journal", {}),
            (2, "journal", {}),
            (3, "eddn", {}),
            (4, "journal", {}),
            (5, "journal", {"platinum": 1}),
            (6, "journal", {}),
        ):
            conn.execute(
                "INSERT INTO ring_signals VALUES(?,?,?,?,?,?)",
                (ADDRESS, number, RING, STAMP, source, json.dumps(signals)),
            )
        for raw in (
            event(BodyID=1, event="SAAScanComplete"),
            event(BodyID=3, event="SAAScanComplete"),
            event(BodyID=4, event="SAAScanComplete"),
            event(BodyID=4, Signals=[{}]),
            event(BodyID=5, Signals=[{"Type": "Platinum", "Count": 1}]),
            event(BodyID=6, timestamp=LATER, event="SAAScanComplete"),
        ):
            conn.execute("INSERT INTO journal_events VALUES (?,?)", (raw["event"], json.dumps(raw)))
        conn.execute("PRAGMA query_only=ON")
        assert records(conn)[0] == {"platinum": 1}
        assert records(conn)[1]["2 a"]["coverage"] == "conflicting"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 57
        conn.execute("PRAGMA query_only=OFF")
        for _ in range(2):
            schema.migrate_v58(conn)
            assert dict(conn.execute("SELECT body_id,coverage FROM ring_signals")) == {
                1: "local_scan",
                2: None,
                3: None,
                4: None,
                5: "complete",
                6: None,
            }
            assert conn.execute("PRAGMA user_version").fetchone()[0] == 58


def test_store_participates_in_callers_transaction(conn):
    conn.execute("BEGIN IMMEDIATE")
    repo.upsert_ring_signals(conn, ADDRESS, SYSTEM, 4, RING, {}, STAMP, "journal", complete=True)
    assert records(conn)[1]["2 a"]["coverage"] == "complete"
    conn.execute("ROLLBACK")
    assert records(conn) == ({}, {})


def test_two_competing_native_lists_observed_at_the_same_time_require_a_new_survey(conn):
    readings = [{"platinum": 2}, {"painite": 1}]
    for signals in readings + readings[::-1]:
        repo.upsert_ring_signals(conn, ADDRESS, SYSTEM, 4, RING, signals, STAMP, "eddn", complete=True)
    merged, by_ring = records(conn)
    assert merged == {"platinum": 2, "painite": 1}
    assert by_ring["2 a"]["coverage"] == "conflicting"
    repo.upsert_ring_signals(conn, ADDRESS, SYSTEM, 4, RING, {"painite": 1}, LATER, "journal", complete=True)
    assert records(conn)[1]["2 a"]["coverage"] == "complete"


def test_silence_preserves_an_earlier_confirmed_positive_without_certifying_absence(conn, settings):
    repo.upsert_ring_signals(conn, ADDRESS, SYSTEM, 4, RING, {"platinum": 2}, STAMP, "spansh")
    apply(conn, settings, event(timestamp=LATER))
    assert records(conn)[1]["2 a"]["signals"] == {"platinum": 2}
    assert records(conn)[1]["2 a"]["coverage"] == "partial"


def test_complementary_partial_lists_keep_dated_confirmations_and_do_not_invent_a_conflict(conn):
    repo.upsert_ring_signals(conn, ADDRESS, SYSTEM, 4, RING, {"platinum": 2}, STAMP, "spansh")
    repo.upsert_ring_signals(conn, ADDRESS, SYSTEM, 4, RING, {"painite": 1}, "2026-11-03T00:00:00Z", "eddn")
    details = records(conn)[1]["2 a"]
    assert details["signals"] == {"platinum": 2, "painite": 1}
    assert details["signal_witnesses"] == {"platinum": {"source": "spansh", "observed_at": STAMP}}
    repo.upsert_ring_signals(conn, ADDRESS, SYSTEM, 4, RING, {"painite": 1}, LATER, "journal", complete=True)
    assert records(conn)[1]["2 a"]["coverage"] == "complete"
    assert records(conn)[1]["2 a"]["signals"] == {"painite": 1}


@pytest.mark.parametrize(("later_ore", "expected"), [("platinum", "conflicting"), ("painite", "complete")])
def test_corroborated_mineral_survives_an_intervening_out_of_order_list(conn, later_ore, expected):
    repo.upsert_ring_signals(
        conn, ADDRESS, SYSTEM, 4, RING, {"platinum": 2, "painite": 1}, STAMP, "journal", complete=True
    )
    repo.upsert_ring_signals(conn, ADDRESS, SYSTEM, 4, RING, {later_ore: 1}, "2026-11-03T00:00:00Z", "spansh")
    repo.upsert_ring_signals(conn, ADDRESS, SYSTEM, 4, RING, {"painite": 1}, LATER, "eddn", complete=True)
    record = records(conn)[1]["2 a"]
    assert record["coverage"] == expected
    assert record["source"] == ("spansh" if expected == "conflicting" else "eddn")
