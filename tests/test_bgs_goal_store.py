# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Exercise private pair CAS and monotone documents on real temporary SQLite."""

from __future__ import annotations

from dataclasses import replace

import pytest

from emerit import bgs_goals
from emerit.bgs_goals import Goal, GoalDocument, GoalEntry
from emerit.storage import db, repo, schema

ADDRESS = 8_100_000_001
FIRST = "Synthetic faction A"
SECOND = "Synthetic faction B"
AT = "2026-10-12T10:00:00Z"
LATER = "2026-10-12T10:01:00Z"
MAX = bgs_goals.MAX_SQLITE_INTEGER


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(repo, "now_iso", lambda: AT)
    conn = db.connect(tmp_path / "synthetic.sqlite3")
    schema.initialize(conn)
    conn.execute("BEGIN IMMEDIATE")
    repo.upsert_system(conn, ADDRESS, "Synthetic store system", 0.0, 0.0, 0.0, AT)
    repo.set_system_factions(
        conn,
        ADDRESS,
        [
            {"name": FIRST, "influence": 0.5},
            {"name": SECOND, "influence": 0.3},
        ],
        AT,
        "synthetic",
    )
    repo.set_meta(conn, "bgs:reference:public_marker", "public survives")
    conn.execute("COMMIT")
    try:
        yield conn, tmp_path / "synthetic.sqlite3"
    finally:
        conn.close()


def _goal(faction=FIRST, state="Boom"):
    return Goal(ADDRESS, faction, "observe_state", state_key=state)


def _write(conn, goal, revision, *, at=AT, request="synthetic"):
    conn.execute("BEGIN IMMEDIATE")
    try:
        result = repo.write_bgs_goal(conn, goal, expected_pair_revision=revision, chosen_at=at, request_id=request)
        assert conn.in_transaction
        conn.execute("COMMIT")
        return result
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _remove(conn, faction, revision, *, at=LATER):
    conn.execute("BEGIN IMMEDIATE")
    try:
        result = repo.remove_bgs_goal(
            conn, ADDRESS, faction, expected_pair_revision=revision, chosen_at=at, request_id="remove"
        )
        assert conn.in_transaction
        conn.execute("COMMIT")
        return result
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _install(conn, document):
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, f"bgs:goals:v1:{ADDRESS}", bgs_goals.dump_document(document))
    conn.execute("COMMIT")


def test_stale_same_pair_is_refused_but_another_pair_merges_under_its_own_cas(store):
    left, path = store
    right = db.connect(path)
    try:
        assert repo.read_bgs_goal_document(right, ADDRESS).entries == ()
        first = _write(left, _goal(), 0, request="first")
        encoded = repo.get_meta(left, f"bgs:goals:v1:{ADDRESS}")
        with pytest.raises(repo.BgsGoalChanged):
            _write(right, _goal(state="Famine"), 0, request="stale-first")
        assert repo.get_meta(left, f"bgs:goals:v1:{ADDRESS}") == encoded
        merged = _write(right, _goal(SECOND), 0, at=LATER, request="independent-second")
        assert merged.document.revision == 2 and merged.document.selected_faction == SECOND
        assert merged.document.entry(FIRST) == first.document.entry(FIRST)
        assert merged.document.entry(SECOND).revision == 1
        assert repo.read_bgs_goal_document(left, ADDRESS) == merged.document
        assert repo.get_meta(left, "bgs:reference:public_marker") == "public survives"
    finally:
        right.close()


def test_selection_only_preserves_pair_date_and_real_noop_does_not_issue_sql_write(store):
    conn, _path = store
    _write(conn, _goal(), 0)
    second = _write(conn, _goal(SECOND), 0, at=LATER)
    selected = _write(conn, _goal(), 1, at="2026-10-12T10:02:00Z")
    assert selected.changed and selected.selection_changed and not selected.goal_changed
    assert selected.document.revision == second.document.revision + 1
    assert selected.document.entry(FIRST) == second.document.entry(FIRST)
    assert selected.document.entry(FIRST).chosen_at == AT
    statements = []
    conn.set_trace_callback(statements.append)
    noop = _write(conn, _goal(), 1, at="2026-10-12T10:03:00Z")
    conn.set_trace_callback(None)
    assert not noop.changed and not noop.goal_changed and not noop.selection_changed
    assert noop.document == selected.document
    assert not any(statement.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for statement in statements)


def test_removal_keeps_tombstone_and_recreation_refuses_pre_removal_revision(store):
    conn, _path = store
    _write(conn, _goal(), 0)
    other = _write(conn, _goal(SECOND), 0)
    _write(conn, _goal(), 1)
    removed = _remove(conn, FIRST, 1)
    assert removed.document.entry(FIRST) == GoalEntry(FIRST, 2, LATER, None)
    assert removed.document.selected_faction is None
    assert removed.document.entry(SECOND) == other.document.entry(SECOND)
    assert not _remove(conn, FIRST, 2).changed
    recreated = _write(conn, _goal(state="Famine"), 2, at=LATER)
    assert recreated.pair_revision == 3 and recreated.document.entry(FIRST).goal.state_key == "Famine"
    with pytest.raises(repo.BgsGoalChanged):
        _write(conn, _goal(), 1)
    with pytest.raises(repo.BgsGoalChanged):
        _remove(conn, FIRST, 2)
    assert repo.read_bgs_goal_document(conn, ADDRESS) == recreated.document


def test_corrupt_envelope_is_preserved_on_read_write_and_remove_refusal(store):
    conn, _path = store
    corrupt = '{"version":99,"system_address":8100000001,"entries":[]}'
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, f"bgs:goals:v1:{ADDRESS}", corrupt)
    conn.execute("COMMIT")
    for operation in (
        lambda: repo.read_bgs_goal_document(conn, ADDRESS),
        lambda: _write(conn, _goal(), 0),
        lambda: _remove(conn, FIRST, 0),
    ):
        with pytest.raises(bgs_goals.GoalDataError):
            operation()
        assert repo.get_meta(conn, f"bgs:goals:v1:{ADDRESS}") == corrupt
        assert repo.get_meta(conn, "bgs:reference:public_marker") == "public survives"


@pytest.mark.parametrize("document_revision,pair_revision", [(MAX, 1), (MAX, MAX)])
def test_maximum_revision_allows_true_noop_and_refuses_required_increment_without_mutation(
    store, document_revision, pair_revision
):
    conn, _path = store
    document = GoalDocument(ADDRESS, document_revision, FIRST, (GoalEntry(FIRST, pair_revision, AT, _goal()),))
    _install(conn, document)
    encoded = repo.get_meta(conn, f"bgs:goals:v1:{ADDRESS}")
    assert not _write(conn, _goal(), pair_revision, at=LATER).changed
    with pytest.raises(bgs_goals.GoalDataError, match="revision_exhausted"):
        _write(conn, _goal(state="Famine"), pair_revision, at=LATER)
    assert repo.get_meta(conn, f"bgs:goals:v1:{ADDRESS}") == encoded


def test_selection_only_keeps_pair_revision_at_document_capacity_then_refuses_an_increment(store):
    conn, _path = store
    entries = (GoalEntry(FIRST, MAX - 1, AT, _goal()), GoalEntry(SECOND, 1, AT, _goal(SECOND)))
    document = GoalDocument(ADDRESS, MAX - 1, SECOND, entries)
    _install(conn, document)
    selected = _write(conn, _goal(), MAX - 1, at=LATER)
    assert selected.selection_changed and not selected.goal_changed and selected.document.revision == MAX
    assert selected.document.entry(FIRST) == entries[0]
    exhausted = replace(document, revision=MAX)
    _install(conn, exhausted)
    with pytest.raises(bgs_goals.GoalDataError, match="revision_exhausted"):
        _write(conn, _goal(), MAX - 1, at=LATER)
    assert repo.read_bgs_goal_document(conn, ADDRESS) == exhausted


def test_maximum_tombstone_noop_is_retained_and_recreation_needs_capacity(store):
    conn, _path = store
    document = GoalDocument(ADDRESS, MAX, None, (GoalEntry(FIRST, MAX, AT, None),))
    _install(conn, document)
    assert not _remove(conn, FIRST, MAX).changed
    with pytest.raises(bgs_goals.GoalDataError, match="revision_exhausted"):
        _write(conn, _goal(), MAX)
    assert repo.read_bgs_goal_document(conn, ADDRESS) == document


def test_absent_saved_faction_can_be_selected_without_becoming_the_controller(store):
    conn, _path = store
    saved = _write(conn, _goal(SECOND), 0)
    _write(conn, _goal(), 0)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_system_factions(conn, ADDRESS, [{"name": FIRST, "influence": 0.7}], LATER, "synthetic")
    repo.set_system_faction(conn, ADDRESS, FIRST, "None", (), None, LATER)
    conn.execute("COMMIT")
    selected = _write(conn, _goal(SECOND), 1, at=LATER)
    assert selected.document.selected_faction == SECOND and selected.selection_changed and not selected.goal_changed
    assert selected.document.entry(SECOND) == saved.document.entry(SECOND)
    with pytest.raises(bgs_goals.GoalDataError, match="faction_missing"):
        _write(conn, _goal("Synthetic never observed faction"), 0)
    assert repo.read_bgs_goal_document(conn, ADDRESS) == selected.document
