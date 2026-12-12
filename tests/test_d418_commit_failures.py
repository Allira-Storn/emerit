# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Durability failures exercise the real synthetic SQLite transaction."""

from __future__ import annotations

import sqlite3

import pytest

from emerit import trials
from emerit.storage import db, repo
from tests.test_candidates import RULES
from tests.test_d418_derived_consistency import _derived, _markers, _material, _prospect, _seed


class InterruptedDerivation(BaseException):
    """An interruption that ordinary Exception handlers must not hide."""


class FaultConnection:
    """Forward SQLite operations, injecting faults only at a chosen boundary."""

    def __init__(self, conn, *, commit=None, commit_number=2, mutation=None, rollback_error=False):
        self.conn = conn
        self.commit = commit
        self.commit_number = commit_number
        self.mutation = mutation
        self.rollback_error = rollback_error
        self.begins = 0
        self.commits = 0
        self.rollbacks = 0

    def __getattr__(self, name):
        return getattr(self.conn, name)

    def execute(self, sql, *args):
        if sql in {"SAVEPOINT derivation_read", "BEGIN IMMEDIATE"}:
            self.begins += 1
        if sql == "COMMIT":
            self.commits += 1
            if self.commits == self.commit_number and self.commit == "before":
                raise sqlite3.OperationalError("synthetic COMMIT before execution")
            if self.commits == self.commit_number and self.commit == "after":
                self.conn.execute(sql, *args)
                raise sqlite3.OperationalError("synthetic COMMIT after execution")
        if sql == "ROLLBACK":
            self.rollbacks += 1
            if self.rollback_error:
                raise sqlite3.OperationalError("synthetic ROLLBACK failure")
        if sql == "DELETE FROM sales" and self.mutation is not None:
            raise self.mutation
        return self.conn.execute(sql, *args)


def _previous_and_new_input(conn, settings):
    _seed(conn)
    assert trials.ensure_derived(conn, settings, RULES) is True
    before = _derived(conn), _markers(conn)
    conn.execute("BEGIN IMMEDIATE")
    _prospect(conn, 4, 20.0)
    conn.execute("COMMIT")
    return before


def test_failed_open_commit_rolls_back_without_retry_and_releases_lock(conn, settings):
    before = _previous_and_new_input(conn, settings)
    guarded = FaultConnection(conn, commit="before")
    with pytest.raises(sqlite3.OperationalError, match="synthetic COMMIT before execution"):
        trials.rebuild(guarded, settings, RULES)
    assert (guarded.begins, guarded.commits, guarded.rollbacks) == (2, 2, 1)
    assert not conn.in_transaction
    assert (_derived(conn), _markers(conn)) == before
    assert conn.execute("SELECT count(*) FROM journal_events").fetchone()[0] == 4
    other = db.connect(settings.db_path)
    try:
        other.execute("BEGIN IMMEDIATE")
        other.execute("ROLLBACK")
    finally:
        other.close()


def test_committed_then_exception_is_not_retried_or_misreported(conn, settings):
    before = _previous_and_new_input(conn, settings)
    guarded = FaultConnection(conn, commit="after")
    with pytest.raises(sqlite3.OperationalError, match="synthetic COMMIT after execution"):
        trials.rebuild(guarded, settings, RULES)
    assert (guarded.begins, guarded.commits, guarded.rollbacks) == (2, 2, 0)
    assert not conn.in_transaction
    assert _derived(conn) != before[0]
    assert _material(conn) == (2, 2, 30.0)
    assert repo.get_meta(conn, trials.META_KEY) == trials.fingerprint(conn, settings, RULES)


def test_base_exception_in_partial_replacement_rolls_back_and_propagates(conn, settings):
    before = _previous_and_new_input(conn, settings)
    interrupted = InterruptedDerivation("synthetic interruption")
    guarded = FaultConnection(conn, mutation=interrupted)
    with pytest.raises(InterruptedDerivation) as caught:
        trials.rebuild(guarded, settings, RULES)
    assert caught.value is interrupted
    assert (guarded.begins, guarded.commits, guarded.rollbacks) == (2, 1, 1)
    assert not conn.in_transaction
    assert (_derived(conn), _markers(conn)) == before


def test_rollback_failure_preserves_original_commit_exception_context(conn, settings):
    before = _previous_and_new_input(conn, settings)
    guarded = FaultConnection(conn, commit="before", rollback_error=True)
    try:
        with pytest.raises(sqlite3.OperationalError, match="synthetic ROLLBACK failure") as caught:
            trials.rebuild(guarded, settings, RULES)
        assert isinstance(caught.value.__context__, sqlite3.OperationalError)
        assert "synthetic COMMIT before execution" in str(caught.value.__context__)
        assert (guarded.begins, guarded.commits, guarded.rollbacks) == (2, 2, 1)
        assert conn.in_transaction
    finally:
        # The injected proxy failed; release its real synthetic connection.
        if conn.in_transaction:
            conn.execute("ROLLBACK")
    assert (_derived(conn), _markers(conn)) == before


@pytest.mark.parametrize("boundary", ["before", "after"])
def test_capture_commit_failure_is_not_retried_or_reported_as_success(conn, settings, boundary):
    before = _previous_and_new_input(conn, settings)
    guarded = FaultConnection(conn, commit=boundary, commit_number=1)
    with pytest.raises(sqlite3.OperationalError, match="synthetic COMMIT"):
        trials.rebuild(guarded, settings, RULES)
    assert (guarded.begins, guarded.commits, guarded.rollbacks) == (1, 1, int(boundary == "before"))
    assert not conn.in_transaction
    assert (_derived(conn), _markers(conn)) == before
