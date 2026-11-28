# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Synthetic interleavings for the durable derivation snapshot."""

from __future__ import annotations

import json
import sqlite3
import threading

import pytest

from emerit import trials
from emerit.storage import db, repo
from tests.test_candidates import RULES

STAMP = "2026-09-14T20:00:00Z"
ADDRESS = 987654321
TABLES = ("system_visits", "mining_sessions", "sales", "community_goals", "donations", "bounties", "handins")


def _event(conn: sqlite3.Connection, index: int, name: str, payload: dict) -> None:
    stamp = f"2026-09-14T20:00:{index:02}Z"
    value = {"timestamp": stamp, "event": name, **payload}
    conn.execute(
        "INSERT INTO journal_events (event_id,file_id,line_no,byte_offset,timestamp,event,system_address,"
        "star_system,payload,ingested_at) VALUES (?,1,?,0,?,?,?,'Synthetic',?,?)",
        (index, index, stamp, name, ADDRESS, json.dumps(value), stamp),
    )


def _prospect(conn: sqlite3.Connection, index: int, value: float) -> None:
    _event(conn, index, "ProspectedAsteroid", {"Materials": [{"Name": "platinum", "Proportion": value}]})


def _seed(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("INSERT INTO journal_files (file_id,file_name,first_seen_at) VALUES (1,?,?)", ("synthetic", STAMP))
    _event(conn, 1, "FSDJump", {"StarSystem": "Synthetic", "SystemAddress": ADDRESS})
    _event(conn, 2, "SupercruiseExit", {"BodyType": "PlanetaryRing", "Body": "Synthetic 2 A Ring"})
    _prospect(conn, 3, 10.0)
    conn.execute("COMMIT")


def _second(settings):
    """A genuinely separate connection to the temporary synthetic fixture database."""
    return db.connect(settings.db_path)


def _material(conn: sqlite3.Connection) -> tuple[int, int, float]:
    row = conn.execute("SELECT prospected,prospect_summary FROM mining_sessions").fetchone()
    assert row is not None
    material = json.loads(row["prospect_summary"])["platinum"]
    return int(row["prospected"]), int(material["count"]), float(material["sum"])


def _derived(conn: sqlite3.Connection) -> tuple:
    return tuple(tuple(tuple(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY rowid")) for table in TABLES)


def _markers(conn: sqlite3.Connection) -> tuple:
    return tuple(repo.get_meta(conn, key) for key in (trials.META_KEY, trials.QUAY_META_KEY, trials.BACKLOG_META_KEY))


def test_concurrent_committed_event_is_never_hidden_by_new_fingerprint(conn, settings, monkeypatch):
    _seed(conn)
    other = _second(settings)
    original = trials.Deriver.finish
    collisions = []

    def finish(self):
        result = original(self)
        if not collisions:
            assert not conn.in_transaction
            other.execute("BEGIN IMMEDIATE")
            _prospect(other, 4, 20.0)
            other.execute("COMMIT")
            collisions.append(True)
        return result

    monkeypatch.setattr(trials.Deriver, "finish", finish)
    try:
        assert trials.ensure_derived(conn, settings, RULES) is True
        assert collisions == [True]
        assert conn.execute("SELECT COUNT(*) FROM journal_events").fetchone()[0] == 4
        assert _material(conn) == (2, 2, 30.0)
        assert repo.get_meta(conn, trials.META_KEY) == trials.fingerprint(conn, settings, RULES)
        assert trials.ensure_derived(conn, settings, RULES) is False
        assert _material(conn) == (2, 2, 30.0)
    finally:
        other.close()


def test_external_payload_change_with_same_max_and_count_is_detected(conn, settings, monkeypatch):
    _seed(conn)
    other = _second(settings)
    original = trials.Deriver.finish
    injected = []
    before = tuple(conn.execute("SELECT MAX(event_id), COUNT(*) FROM journal_events").fetchone())

    def finish(self):
        result = original(self)
        if not injected:
            payload = {
                "event": "ProspectedAsteroid",
                "timestamp": "2026-09-14T20:00:03Z",
                "Materials": [{"Name": "platinum", "Proportion": 25.0}],
            }
            other.execute("BEGIN IMMEDIATE")
            other.execute("UPDATE journal_events SET payload=? WHERE event_id=3", (json.dumps(payload),))
            other.execute("COMMIT")
            injected.append(True)
        return result

    monkeypatch.setattr(trials.Deriver, "finish", finish)
    try:
        assert trials.ensure_derived(conn, settings, RULES) is True
        assert injected == [True]
        assert tuple(conn.execute("SELECT MAX(event_id), COUNT(*) FROM journal_events").fetchone()) == before
        assert _material(conn) == (1, 1, 25.0)
        assert trials.ensure_derived(conn, settings, RULES) is False
    finally:
        other.close()


def test_repeated_collisions_refuse_without_changing_previous_derived_state(conn, settings, monkeypatch):
    _seed(conn)
    assert trials.ensure_derived(conn, settings, RULES) is True
    before_tables, before_markers = _derived(conn), _markers(conn)
    other = _second(settings)
    other.execute("BEGIN IMMEDIATE")
    _prospect(other, 4, 20.0)
    other.execute("COMMIT")
    original = trials.Deriver.finish
    collisions = []

    def finish(self):
        result = original(self)
        other.execute("BEGIN IMMEDIATE")
        _prospect(other, 5 + len(collisions), 30.0 + len(collisions))
        other.execute("COMMIT")
        collisions.append(True)
        return result

    monkeypatch.setattr(trials.Deriver, "finish", finish)
    try:
        with pytest.raises(trials.DerivationSnapshotChanged):
            trials.ensure_derived(conn, settings, RULES)
        assert len(collisions) == 2
        assert not conn.in_transaction
        assert _derived(conn) == before_tables
        assert _markers(conn) == before_markers
        assert conn.execute("SELECT COUNT(*) FROM journal_events").fetchone()[0] == 6
    finally:
        other.close()


def test_derive_version_rebuilds_an_old_falsely_current_marker_once(conn, settings, monkeypatch):
    _seed(conn)
    current_version = trials.DERIVE_VERSION
    assert current_version >= 38
    monkeypatch.setattr(trials, "DERIVE_VERSION", 37)
    assert trials.ensure_derived(conn, settings, RULES) is True
    assert _material(conn) == (1, 1, 10.0)
    # Reproduce an already-poisoned historical marker: data changed in place but
    # MAX and COUNT stayed equal, so the v37 fingerprint still matches.
    other = _second(settings)
    try:
        payload = {
            "event": "ProspectedAsteroid",
            "timestamp": "2026-09-14T20:00:03Z",
            "Materials": [{"Name": "platinum", "Proportion": 20.0}],
        }
        other.execute("BEGIN IMMEDIATE")
        other.execute("UPDATE journal_events SET payload=? WHERE event_id=3", (json.dumps(payload),))
        other.execute("COMMIT")
        assert repo.get_meta(conn, trials.META_KEY) == trials.fingerprint(conn, settings, RULES)
        monkeypatch.setattr(trials, "DERIVE_VERSION", current_version)
        assert trials.ensure_derived(conn, settings, RULES) is True
        assert _material(conn) == (1, 1, 20.0)
        assert trials.ensure_derived(conn, settings, RULES) is False
    finally:
        other.close()


def test_stable_noop_does_not_write_or_replace_derived_tables(conn, settings):
    _seed(conn)
    assert trials.ensure_derived(conn, settings, RULES) is True
    before_tables, before_markers, changes = _derived(conn), _markers(conn), conn.total_changes
    assert trials.ensure_derived(conn, settings, RULES) is False
    assert conn.total_changes == changes
    assert _derived(conn) == before_tables and _markers(conn) == before_markers


def test_noop_path_rechecks_concurrent_event_before_claiming_current(conn, settings, monkeypatch):
    _seed(conn)
    assert trials.ensure_derived(conn, settings, RULES) is True
    original = trials.fingerprint
    attempting = threading.Event()
    done = threading.Event()
    errors = []

    def insert_on_other_connection():
        other = _second(settings)
        try:
            attempting.set()
            other.execute("BEGIN IMMEDIATE")
            _prospect(other, 4, 20.0)
            other.execute("COMMIT")
        except BaseException as exc:
            errors.append(exc)
        finally:
            other.close()
            done.set()

    worker = threading.Thread(target=insert_on_other_connection)
    started = []

    def fingerprint(connection, configuration, rules):
        result = original(connection, configuration, rules)
        if not started:
            started.append(True)
            worker.start()
            assert attempting.wait(2)
            assert not done.wait(0.05)
        return result

    monkeypatch.setattr(trials, "fingerprint", fingerprint)
    try:
        assert trials.ensure_derived(conn, settings, RULES) is False
        assert done.wait(5) and not errors
        assert trials.ensure_derived(conn, settings, RULES) is True
        assert started == [True] and _material(conn) == (2, 2, 30.0)
        assert trials.ensure_derived(conn, settings, RULES) is False
    finally:
        if worker.ident is not None:
            worker.join(timeout=5)
        assert not worker.is_alive()


def test_noop_works_with_distinct_per_connection_data_versions(conn, settings):
    _seed(conn)
    assert trials.ensure_derived(conn, settings, RULES) is True
    other = _second(settings)
    try:
        initial_second_version = other.execute("PRAGMA data_version").fetchone()[0]
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, "synthetic:unrelated", "one")
        conn.execute("COMMIT")
        assert other.execute("PRAGMA data_version").fetchone()[0] != initial_second_version
        assert trials.ensure_derived(conn, settings, RULES) is False
        assert trials.ensure_derived(other, settings, RULES) is False
        assert _material(conn) == _material(other) == (1, 1, 10.0)
    finally:
        other.close()
