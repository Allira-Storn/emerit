# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Precise native event chronology and consistent admission of dated records."""

from __future__ import annotations

import hashlib
import json
import sys
from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from emerit import trials
from emerit.collector import run_backfill
from emerit.config import Settings
from emerit.journal.events import JournalContext, build_row
from emerit.rules import load_rules
from emerit.storage import db, repo
from tests.conftest import write_journal
from tests.test_power_kills import _hunt
from tests.test_rare_basket_payment_union_reader import assert_canonical_pairing, receive_native
from tests.test_trials import journey

NOW = datetime(2026, 9, 14, 23, tzinfo=UTC)
TABLES = ("system_visits", "mining_sessions", "sales", "community_goals", "donations", "bounties", "handins")


def _freeze(monkeypatch):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)

    for name, module in tuple(sys.modules.items()):
        if name.startswith("emerit") and getattr(module, "datetime", None) is datetime:
            monkeypatch.setattr(module, "datetime", Frozen)
    monkeypatch.setattr(repo, "now_iso", lambda: "2026-09-14T23:00:00Z")


def _tables(conn):
    return {table: [dict(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY 1")] for table in TABLES}


def _sources(conn):
    return [tuple(row) for row in conn.execute("SELECT * FROM journal_events ORDER BY event_id")]


def _uniform(raw):
    for row in raw:
        row["timestamp"] = (
            datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
            .astimezone(UTC)
            .isoformat(timespec="microseconds")
            .replace("+00:00", "Z")
        )


def _native(path, monkeypatch, raw):
    _freeze(monkeypatch)
    path.mkdir()
    journals = path / "synthetic_journals"
    journals.mkdir()
    settings = Settings(
        journal_dir=journals,
        data_dir=path / "synthetic_data",
        power="Arissa Lavigny-Duval",
        offline_mode=True,
        eddn_enabled=False,
        jobs_enabled=False,
        update_check=False,
    )
    file = write_journal(journals, "Journal.2026-09-14T175900.01.log", raw)
    original = hashlib.sha256(file.read_bytes()).hexdigest()
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    before = _sources(conn)
    rules = load_rules()
    trials.rebuild(conn, settings, rules)
    assert _sources(conn) == before
    assert hashlib.sha256(file.read_bytes()).hexdigest() == original
    return conn, settings, rules


@pytest.mark.parametrize("uniform", [False, True])
def test_later_fractional_crime_does_not_take_an_earlier_sale_payment(tmp_path, monkeypatch, uniform):
    def crime(raw, context):
        raw.append(
            context["event"](
                context["first"] + timedelta(seconds=1.5),
                "CommitCrime",
                CrimeType="murder",
                Faction="SYNTHETIC faction",
            )
        )
        if uniform:
            _uniform(raw)

    def control(raw, context):
        crime(raw, context)
        _uniform(raw)

    expected_path, actual_path = tmp_path / "control", tmp_path / "actual"
    expected_path.mkdir()
    actual_path.mkdir()
    expected, _settings, _rules, _raw = receive_native(expected_path, monkeypatch, control)
    actual, settings, rules, _raw = receive_native(actual_path, monkeypatch, crime)
    try:
        assert_canonical_pairing(expected)
        assert_canonical_pairing(actual)
        assert [
            tuple(row) for row in actual.execute("SELECT event_id,merits_event_id,merits FROM sales ORDER BY event_id")
        ] == [(15, 16, 100), (18, 19, 200)]
        assert _tables(actual) == _tables(expected)
        before = _sources(actual)
        assert trials.ensure_derived(actual, settings, rules) is False
        assert _sources(actual) == before
    finally:
        expected.close()
        actual.close()


def test_fractional_next_target_does_not_precede_the_bounty(tmp_path, monkeypatch):
    raw = _hunt()
    for row in raw:
        if row["timestamp"] == "2026-09-14T20:05:30Z" and row["event"] == "ShipTargeted":
            row["timestamp"] = "2026-09-14T20:05:30.500000Z"
    control = deepcopy(raw)
    _uniform(control)
    expected, _settings, _rules = _native(tmp_path / "control", monkeypatch, control)
    actual, _settings, _rules = _native(tmp_path / "actual", monkeypatch, raw)
    try:
        assert _tables(actual) == _tables(expected)
        bounties = list(actual.execute("SELECT merits FROM bounties ORDER BY bounty_id"))
        assert bounties and bounties[0][0] == 288
    finally:
        expected.close()
        actual.close()


def test_microseconds_offsets_and_equal_instants_keep_native_file_line_order(conn, settings, monkeypatch):
    _freeze(monkeypatch)
    first, second = "Journal.synthetic.A.log", "Journal.synthetic.B.log"
    conn.execute("BEGIN IMMEDIATE")
    repo.ensure_journal_file(conn, first)
    repo.ensure_journal_file(conn, second)
    # Insert IDs in a different order from native file/line ties and UTC instants.
    entries = [
        (second, 1, "2026-09-14T19:00:00.000001Z", 5),
        (first, 3, "2026-09-14T19:00:00.000001+00:00", 3),
        (first, 1, "2026-09-14T19:00:00.000002Z", 1),
        (first, 2, "2026-09-14T21:00:00.000001+02:00", 2),
        (second, 2, "2026-09-14T18:59:59.999999Z", 6),
    ]
    for file, line, timestamp, address in entries:
        payload = {"event": "Location", "timestamp": timestamp, "SystemAddress": address, "StarSystem": str(address)}
        repo.insert_journal_rows(conn, file, [build_row(payload, line, line * 100, JournalContext())])
    conn.commit()
    source = _sources(conn)
    trials.rebuild(conn, settings, load_rules())
    visits = list(conn.execute("SELECT system_address,first_event_id FROM system_visits ORDER BY visit_id"))
    assert [tuple(row) for row in visits] == [(6, 5), (2, 4), (3, 2), (5, 1), (1, 3)]
    before = _tables(conn)
    trials.rebuild(conn, settings, load_rules())
    assert _tables(conn) == before and _sources(conn) == source


@pytest.mark.parametrize("kind", ["Powerplay", "PowerplayMerits", "CommitCrime"])
@pytest.mark.parametrize("stamp", ["2026-09-14T18:51:03Zinvalid", ""])
def test_invalid_counter_or_action_dates_cannot_affect_the_common_sequence(tmp_path, monkeypatch, kind, stamp):
    raw = journey()
    extra = {
        "event": kind,
        "timestamp": stamp,
        "Power": "Arissa Lavigny-Duval",
        "Merits": 0,
        "MeritsGained": 400,
        "TotalMerits": 400,
        "CrimeType": "murder",
        "Faction": "SYNTHETIC faction",
    }
    expected, _settings, _rules = _native(tmp_path / "control", monkeypatch, raw)
    actual, _settings, _rules = _native(tmp_path / "actual", monkeypatch, [*raw, extra])
    try:
        assert actual.execute("SELECT count(*) FROM journal_events WHERE timestamp=?", (stamp,)).fetchone()[0] == 1
        assert _tables(actual) == _tables(expected)
        assert actual.execute("SELECT merits FROM sales WHERE commodity='platinum'").fetchone()[0] == 400
    finally:
        expected.close()
        actual.close()


def test_version_change_rebuilds_once_without_changing_retained_sources(tmp_path, monkeypatch):
    conn, settings, rules = _native(tmp_path / "native", monkeypatch, journey())
    try:
        before, sources = _tables(conn), _sources(conn)
        with monkeypatch.context() as old:
            old.setattr(trials, "DERIVE_VERSION", 36)
            previous = trials.fingerprint(conn, settings, rules)
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, trials.META_KEY, previous)
        conn.commit()
        calls = []
        real = trials.rebuild

        def rebuild(*args):
            calls.append(True)
            return real(*args)

        monkeypatch.setattr(trials, "rebuild", rebuild)
        assert trials.ensure_derived(conn, settings, rules) is True
        assert trials.ensure_derived(conn, settings, rules) is False
        assert calls == [True]
        assert repo.get_meta(conn, trials.META_KEY) != previous
        assert _tables(conn) == before and _sources(conn) == sources
    finally:
        conn.close()


def test_pure_counter_and_part_apis_keep_literal_dates_and_missing_timestamp_contracts():
    def row(identity, gain, total, timestamp=None):
        result = {
            "event_id": identity,
            "event": "PowerplayMerits",
            "payload": json.dumps({"MeritsGained": gain, "TotalMerits": total}),
        }
        if timestamp is not None:
            result["timestamp"] = timestamp
        return result

    rows = [row(1, 2930, 3930), row(2, 2800, 6730), row(3, 130, 6860), row(4, 10, 3940)]
    assert trials.lost_races(rows) == frozenset({2, 3})
    assert trials.merit_parts(rows) == {1: (2800, 130)}
    rows[0]["timestamp"] = "2026-09-14T19:00:00Z"
    rows[1]["timestamp"] = "2026-09-14T19:00:00+00:00"
    rows[2]["timestamp"] = "2026-09-14T19:00:00Z"
    assert trials.merit_parts(rows) == {}


def test_malformed_stored_json_keeps_the_existing_refusal(tmp_path, monkeypatch):
    conn, settings, rules = _native(tmp_path / "native", monkeypatch, journey())
    try:
        before = _tables(conn)
        row = build_row(
            {"event": "PowerplayMerits", "timestamp": "2026-09-14T18:51:03Z"},
            9999,
            999900,
            JournalContext(),
        )
        row.payload = "{"
        conn.execute("BEGIN IMMEDIATE")
        repo.insert_journal_rows(conn, "Journal.2026-09-14T175900.01.log", [row])
        conn.commit()
        sources = _sources(conn)
        trials.rebuild(conn, settings, rules)
        assert _tables(conn) == before and _sources(conn) == sources
    finally:
        conn.close()
