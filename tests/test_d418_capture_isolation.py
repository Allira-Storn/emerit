# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Synthetic same-connection fences and frozen rule inputs."""

from __future__ import annotations

from copy import deepcopy

import pytest

from emerit import trials
from emerit.storage import repo
from tests.test_candidates import RULES
from tests.test_d418_derived_consistency import _derived, _markers, _material, _prospect, _seed


def test_same_connection_committed_write_before_final_lock_forces_rebuild_retry(conn, settings, monkeypatch):
    _seed(conn)
    finish = trials.Deriver.finish
    calls = []

    def inject(self):
        result = finish(self)
        calls.append(1)
        if len(calls) == 1:
            assert not conn.in_transaction
            conn.execute("BEGIN IMMEDIATE")
            _prospect(conn, 4, 20.0)
            conn.execute("COMMIT")
        return result

    monkeypatch.setattr(trials.Deriver, "finish", inject)
    result = trials.rebuild(conn, settings, RULES)
    assert result["sessions"] == 1 and len(calls) == 2
    assert _material(conn) == (2, 2, 30.0)
    assert repo.get_meta(conn, trials.META_KEY) == trials.fingerprint(conn, settings, RULES)
    assert not conn.in_transaction


def test_same_connection_write_during_locked_fingerprint_refuses_two_attempts(conn, settings, monkeypatch):
    _seed(conn)
    assert trials.ensure_derived(conn, settings, RULES) is True
    before = _derived(conn), _markers(conn)
    fingerprint = trials.fingerprint
    replace = repo.replace_derived
    injected, replacements = [], []
    fingerprint_calls = []

    def inject(connection, configuration, rules):
        result = fingerprint(connection, configuration, rules)
        fingerprint_calls.append(1)
        if connection.in_transaction and len(fingerprint_calls) % 2 == 0:
            repo.set_meta(connection, "synthetic:fingerprint-interference", str(len(injected)))
            injected.append(1)
        return result

    def track_replace(*args, **kwargs):
        replacements.append(1)
        return replace(*args, **kwargs)

    monkeypatch.setattr(trials, "fingerprint", inject)
    monkeypatch.setattr(repo, "replace_derived", track_replace)
    with pytest.raises(trials.DerivationSnapshotChanged):
        trials.rebuild(conn, settings, RULES)
    assert len(injected) == 2 and replacements == []
    assert len(fingerprint_calls) == 4
    assert not conn.in_transaction and repo.get_meta(conn, "synthetic:fingerprint-interference") is None
    assert (_derived(conn), _markers(conn)) == before


def test_nested_rule_a_b_a_during_feed_uses_captured_rules(conn, settings, monkeypatch):
    _seed(conn)
    rules = deepcopy(RULES)
    assert trials.ensure_derived(conn, settings, rules) is True
    before = _derived(conn), _markers(conn)
    original = rules.bonuses["*"]["undermining"]
    feed = trials.Deriver.feed
    witnessed = []

    def mutate_temporarily(self, row):
        if witnessed:
            return feed(self, row)
        rules.bonuses["*"]["undermining"] = original + 0.5
        try:
            assert self.rules is not rules
            assert rules.bonus("Synthetic power", "undermining") == original + 0.5
            assert self.rules.bonus("Synthetic power", "undermining") == original
            witnessed.append(1)
            return feed(self, row)
        finally:
            rules.bonuses["*"]["undermining"] = original

    monkeypatch.setattr(trials.Deriver, "feed", mutate_temporarily)
    assert trials.rebuild(conn, settings, rules)["sessions"] == 1
    assert witnessed == [1]
    assert rules.bonuses["*"]["undermining"] == original
    assert (_derived(conn), _markers(conn)) == before
