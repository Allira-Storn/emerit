"""Real synthetic interleavings for derivation under independent writes."""

from __future__ import annotations

import pytest

from emerit import score, trials
from emerit.storage import db, repo
from tests.test_candidates import RULES
from tests.test_d418_derived_consistency import _derived, _markers, _material, _prospect, _seed


def test_journal_can_commit_during_capture_and_the_next_snapshot_includes_it(conn, settings, monkeypatch):
    _seed(conn)
    other = db.connect(settings.db_path)
    other.execute("PRAGMA busy_timeout=0")
    read = trials._derivation_events
    reads = []

    def during_capture(connection):
        cursor = read(connection)
        reads.append(1)
        if len(reads) == 1:
            with db.write_transaction(other):
                _prospect(other, 4, 20.0)
        return cursor

    monkeypatch.setattr(trials, "_derivation_events", during_capture)
    try:
        trials.rebuild(conn, settings, RULES)
        assert _material(conn) == (2, 2, 30.0)
        assert len(reads) == 2  # No full history scan while publishing either attempt.
    finally:
        other.close()


def test_version_change_during_replay_is_not_covered_by_event_revision(conn, settings, monkeypatch):
    _seed(conn)
    with db.write_transaction(conn):
        conn.execute("UPDATE journal_events SET event='CommitCrime' WHERE event_id=3")
    other = db.connect(settings.db_path)
    finish = trials.Deriver.finish
    calls = []

    def update_version(self):
        calls.append(1)
        if len(calls) == 1:
            with db.write_transaction(other):
                other.execute("UPDATE journal_files SET game_version='4.5' WHERE file_id=1")
        return finish(self)

    monkeypatch.setattr(trials.Deriver, "finish", update_version)
    try:
        trials.rebuild(conn, settings, RULES)
        assert len(calls) == 2
    finally:
        other.close()


def test_unrelated_commit_on_each_derivation_does_not_cause_starvation(conn, settings, monkeypatch):
    _seed(conn)
    assert trials.ensure_derived(conn, settings, RULES)
    expected = _derived(conn), _markers(conn)
    other = db.connect(settings.db_path)
    finish = trials.Deriver.finish
    writes = []

    def add_unrelated(self):
        result = finish(self)
        other.execute("BEGIN IMMEDIATE")
        repo.set_meta(other, "synthetic:unrelated", str(len(writes)))
        other.execute("COMMIT")
        writes.append(1)
        return result

    monkeypatch.setattr(trials.Deriver, "finish", add_unrelated)
    try:
        trials.rebuild(conn, settings, RULES)
        assert writes == [1]
        assert (_derived(conn), _markers(conn)) == expected
        assert not conn.in_transaction
    finally:
        other.close()


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("event_id", 8),
        ("line_no", 8),
        ("file_id", 2),
        ("timestamp", "2026-09-14T20:00:09Z"),
        ("event", "Fileheader"),
        ("system_address", 123),
        ("star_system", "Elsewhere"),
        ("payload", '{"Materials":[]}'),
    ],
)
def test_every_event_field_change_requires_fresh_rebuild(conn, settings, monkeypatch, column, value):
    _seed(conn)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("INSERT INTO journal_files (file_id,file_name,first_seen_at) VALUES (2,'synthetic-2','2026-09-14')")
    conn.execute("COMMIT")
    other = db.connect(settings.db_path)
    finish = trials.Deriver.finish
    calls = []
    old_order = [row["event_id"] for row in trials._derivation_events(conn)]

    def change_one(self):
        result = finish(self)
        calls.append(1)
        if len(calls) == 1:
            other.execute("BEGIN IMMEDIATE")
            event_id = 1 if column in {"file_id", "line_no"} else 3
            other.execute(f"UPDATE journal_events SET {column}=? WHERE event_id=?", (value, event_id))
            other.execute("COMMIT")
        return result

    monkeypatch.setattr(trials.Deriver, "finish", change_one)
    try:
        trials.rebuild(conn, settings, RULES)
        assert calls == [1, 1]
        if column in {"file_id", "line_no"}:
            assert old_order == [1, 2, 3]
            assert [row["event_id"] for row in trials._derivation_events(conn)] == [2, 3, 1]
        assert repo.get_meta(conn, trials.META_KEY) == trials.fingerprint(conn, settings, RULES)
        assert not conn.in_transaction
    finally:
        other.close()


@pytest.mark.parametrize("entry", ["rebuild", "ensure_derived"])
def test_same_connection_write_during_first_snapshot_is_rolled_back(conn, settings, monkeypatch, entry):
    _seed(conn)
    fingerprint = trials.fingerprint
    changes = []

    def inject(connection, configured, rules):
        result = fingerprint(connection, configured, rules)
        repo.set_meta(connection, "synthetic:must_rollback", str(len(changes)))
        changes.append(1)
        return result

    monkeypatch.setattr(trials, "fingerprint", inject)
    before = _derived(conn), _markers(conn)
    with pytest.raises(trials.DerivationSnapshotChanged):
        getattr(trials, entry)(conn, settings, RULES)
    assert changes == [1, 1]
    assert repo.get_meta(conn, "synthetic:must_rollback") is None
    assert (_derived(conn), _markers(conn)) == before
    assert not conn.in_transaction


@pytest.mark.parametrize("source", ["focus", "squadron", "penalties"])
def test_changed_deriver_context_is_recaptured(conn, settings, monkeypatch, source):
    _seed(conn)
    other = db.connect(settings.db_path)
    finish = trials.Deriver.finish
    calls = []

    def change_context(self):
        result = finish(self)
        calls.append(1)
        if len(calls) == 1:
            other.execute("BEGIN IMMEDIATE")
            if source == "focus":
                repo.set_system_focus(other, 987654321, "Synthetic", "2026-09-14", True, "2026-09-14T20:00:00Z")
            elif source == "squadron":
                repo.set_meta(other, repo.SQUADRON_HISTORY_META_KEY, "[]")
            else:
                other.execute(
                    "INSERT INTO penalty_readings (system_address, cycle_id, ssp, bfp, observed_at) VALUES (987654321, 1, 'Standard', 'Standard', '2026-09-14')"
                )
            other.execute("COMMIT")
        return result

    monkeypatch.setattr(trials.Deriver, "finish", change_context)
    try:
        trials.rebuild(conn, settings, RULES)
        assert calls == [1, 1]
        assert repo.get_meta(conn, trials.META_KEY) == trials.fingerprint(conn, settings, RULES)
    finally:
        other.close()


def test_sale_law_reads_engagement_and_system_from_final_transaction(conn, settings, monkeypatch):
    _seed(conn)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "INSERT INTO systems (system_address, name, first_seen_at, last_seen_at, powerplay_state, controlling_faction) "
        "VALUES (987654321, 'Synthetic', '2026-09-14', '2026-09-14', 'Exploited', 'Old')"
    )
    repo.set_meta(conn, repo.PLEDGED_AT_META_KEY, "2026-09-01")
    conn.execute("COMMIT")
    other = db.connect(settings.db_path)
    finish = trials.Deriver.finish
    sale_law = score.sale_law
    observed = []

    def change_live_state(self):
        result = finish(self)
        other.execute("BEGIN IMMEDIATE")
        other.execute(
            "UPDATE systems SET powerplay_state='Fortified', controlling_faction='New' WHERE system_address=987654321"
        )
        repo.set_meta(other, repo.PLEDGED_AT_META_KEY, "2026-09-12")
        other.execute("COMMIT")
        return result

    def observe_law(connection, rules, *, power):
        assert connection.in_transaction
        state = connection.execute(
            "SELECT powerplay_state, controlling_faction FROM systems WHERE system_address=987654321"
        ).fetchone()
        observed.append((repo.get_meta(connection, repo.PLEDGED_AT_META_KEY), tuple(state)))
        return sale_law(connection, rules, power=power)

    monkeypatch.setattr(trials.Deriver, "finish", change_live_state)
    monkeypatch.setattr(score, "sale_law", observe_law)
    try:
        trials.rebuild(conn, settings, RULES)
        assert observed == [("2026-09-12", ("Fortified", "New"))]
    finally:
        other.close()
