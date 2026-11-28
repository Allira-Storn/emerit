# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Presence is a bounded observation, never a ranking admission."""

import sqlite3

import pytest

from emerit.app import present
from emerit.storage import db, repo
from emerit.storage.ranking_origin import RankingOrigin, RankingReader
from tests.test_ship_roles_engine import NOW

pytest_plugins = ("tests.test_ship_roles_engine",)


def _page(engine):
    return engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 20)


def test_first_start_empty_is_observed_readonly_with_jobs_disabled(owner):
    engine, settings, requests = owner
    assert not settings.jobs_enabled
    assert engine._job_conn is None
    page = _page(engine)
    assert page["ranking_state"] == "unavailable"
    assert page["ranking_head_presence"] == "absent"
    assert page["ranking_epoch"] == engine.ranking_epoch()
    assert engine._job_conn is None and requests == []


def test_legacy_head_is_present_without_admitting_its_contents(owner):
    engine, settings, _requests = owner
    writer = db.connect(settings.db_path)
    try:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute(
            "INSERT INTO candidate_runs(generated_at,power,mode,parameters,candidate_count) VALUES(?,?,?,?,?)",
            (NOW.isoformat(), "Synthetic", "legacy", "{}", 0),
        )
        writer.execute("COMMIT")
    finally:
        writer.close()
    page = _page(engine)
    assert page["ranking_state"] == "unavailable"
    assert page["ranking_head_presence"] == "present"
    assert page["run"] is None and page["rows"] == []


def test_read_error_is_unknown_never_absent(owner, monkeypatch):
    engine, _settings, _requests = owner
    monkeypatch.setattr(db, "connect_readonly", lambda *_a, **_k: (_ for _ in ()).throw(sqlite3.OperationalError()))
    assert _page(engine)["ranking_head_presence"] == "unknown"


@pytest.mark.parametrize("existing_writer", [False, True])
def test_commit_between_snapshot_and_admission_refuses_absence(owner, monkeypatch, existing_writer):
    engine, settings, _requests = owner
    if existing_writer:
        with engine._job_lock:
            engine._connection()
    original = RankingReader.check
    calls = []

    def check(reader):
        original(reader)
        calls.append(True)
        if len(calls) == 2:
            other = db.connect(settings.db_path)
            try:
                other.execute("BEGIN IMMEDIATE")
                repo.set_meta(other, "synthetic:presence-conflict", "1")
                other.execute("COMMIT")
            finally:
                other.close()

    monkeypatch.setattr(RankingReader, "check", check)
    assert engine._ranking_head_presence()[0] == "unknown"
    assert len(calls) >= 2


def test_epoch_revoked_during_final_check_refuses_absence(owner, monkeypatch):
    engine, _settings, _requests = owner
    original = RankingOrigin.check_writer
    calls = []

    def check(origin, writer):
        timeline = original(origin, writer)
        calls.append(True)
        if len(calls) == 2:
            engine._ranking_epoch = "revoked-synthetic-epoch"
        return timeline

    monkeypatch.setattr(RankingOrigin, "check_writer", check)
    page = _page(engine)
    assert page["ranking_head_presence"] == "unknown"
    assert page["ranking_epoch"] != engine.ranking_epoch()


def test_stopped_engine_reports_unknown(owner):
    engine, _settings, _requests = owner
    engine.stop_event.set()
    assert _page(engine)["ranking_head_presence"] == "unknown"


def test_received_empty_run_is_present_with_writer(owner):
    engine, _settings, _requests = owner
    engine._job_candidates()
    page = _page(engine)
    assert page["ranking_state"] == "current"
    assert page["ranking_head_presence"] == "present"
    assert page["run"] is not None and page["rows"] == []
