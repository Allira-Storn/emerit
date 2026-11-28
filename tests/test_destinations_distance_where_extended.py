# SPDX-License-Identifier: GPL-3.0-or-later
"""Additional page/count and failure comparisons for distance selection."""

import sqlite3
from datetime import UTC, datetime

import pytest

from emerit.app import present, views
from emerit.candidates import Candidate, store
from emerit.storage import repo


def _set_version(conn, version):
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(f"PRAGMA user_version = {version}")
    conn.execute("COMMIT")


@pytest.mark.parametrize("key", ["rate", "score"])
@pytest.mark.parametrize("descending", [False, True])
def test_indexed_sort_matches_legacy_pages_and_uses_index(conn, settings, key, descending):
    rows = [
        Candidate(
            system_address=index,
            system_name=f"Synthetic {index}",
            status="à vérifier" if index != 4 else "exclu",
            system_factor=None if index == 3 else float(index % 2),
            merits_per_hour_est=None if index == 2 else float(index % 3),
        )
        for index in range(1, 8)
    ]
    store(conn, settings, rows, {"trigger": "test"})
    sort = ((key, descending),)
    spec = present.CandidateFilter()
    _set_version(conn, 53)
    expected = [views.candidates_page(conn, spec, sort, 2, offset=offset) for offset in (0, 2, 4)]
    _set_version(conn, 54)
    statements = []
    conn.set_trace_callback(statements.append)
    try:
        actual = [views.candidates_page(conn, spec, sort, 2, offset=offset) for offset in (0, 2, 4)]
    finally:
        conn.set_trace_callback(None)
    assert actual == expected and not conn.in_transaction
    selection = next(sql for sql in statements if sql.startswith("SELECT candidates.*") and "ORDER BY" in sql)
    plan = [row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + selection)]
    assert any(f"ix_candidates_{key}_{'desc' if descending else 'asc'}" in line for line in plan)


@pytest.mark.parametrize("malformed", ["{", "{system_factor:2}"])
def test_indexed_sort_preserves_invalid_and_json5_behavior(conn, settings, malformed):
    store(
        conn,
        settings,
        [
            Candidate(system_address=1, system_name="Valid", status="à vérifier", system_factor=1),
            Candidate(system_address=2, system_name="Other", status="exclu", system_factor=2),
        ],
        {"trigger": "test"},
    )
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE candidates SET evidence = ? WHERE system_address = 2", (malformed,))
    conn.execute("COMMIT")
    sort = (("rate", False),)
    spec = present.CandidateFilter()
    _set_version(conn, 53)
    expected = views.candidates_page(conn, spec, sort, 10)
    _set_version(conn, 54)
    assert views.candidates_page(conn, spec, sort, 10) == expected
    assert not conn.in_transaction
    if malformed == "{":
        with pytest.raises(sqlite3.OperationalError, match="malformed JSON"):
            views.candidates_page(conn, present.CandidateFilter(hide_excluded=False), sort, 10)
        assert not conn.in_transaction
    else:
        _set_version(conn, 53)
        expected = views.candidates_page(conn, present.CandidateFilter(hide_excluded=False), sort, 10)
        _set_version(conn, 54)
        assert views.candidates_page(conn, present.CandidateFilter(hide_excluded=False), sort, 10) == expected


def test_indexed_sort_preserves_the_callers_transaction(conn, settings):
    store(conn, settings, [Candidate(system_address=1, system_name="Synthetic", status="à vérifier")], {})
    conn.execute("BEGIN IMMEDIATE")
    try:
        assert views.candidates_page(conn, present.CandidateFilter(), (("score", False),), 10)["total"] == 1
        assert conn.in_transaction
    finally:
        conn.execute("ROLLBACK")


def test_indexed_sort_uses_one_snapshot_if_a_writer_changes_json(conn, settings):
    store(conn, settings, [Candidate(system_address=1, system_name="Synthetic", status="à vérifier")], {})
    writer = sqlite3.connect(settings.db_path, isolation_level=None, timeout=0)

    class InterleavedReader:
        wrote = False

        def __getattr__(self, name):
            return getattr(conn, name)

        def execute(self, sql, *args):
            result = conn.execute(sql, *args)
            if sql.startswith("SELECT 1 FROM candidates WHERE run_id") and not self.wrote:
                writer.execute("BEGIN IMMEDIATE")
                writer.execute("UPDATE candidates SET evidence = '{' WHERE system_address = 1")
                writer.execute("COMMIT")
                self.wrote = True
            return result

    reader = InterleavedReader()
    try:
        page = views.candidates_page(reader, present.CandidateFilter(), (("rate", False),), 10)
        assert reader.wrote and len(page["rows"]) == 1
        assert not conn.in_transaction
        with pytest.raises(sqlite3.OperationalError, match="malformed JSON"):
            views.candidates_page(conn, present.CandidateFilter(), (("rate", False),), 10)
        assert not conn.in_transaction
    finally:
        writer.close()


def test_indexed_sort_falls_back_when_a_reader_has_no_indexes(conn, settings):
    store(conn, settings, [Candidate(system_address=1, system_name="Synthetic", status="à vérifier")], {})
    conn.execute("DROP INDEX ix_candidates_invalid_json")
    statements = []
    conn.set_trace_callback(statements.append)
    try:
        page = views.candidates_page(conn, present.CandidateFilter(), (("rate", False),), 10)
    finally:
        conn.set_trace_callback(None)
    assert len(page["rows"]) == 1 and not conn.in_transaction
    assert not any("json_valid(evidence)" in sql for sql in statements)


@pytest.mark.parametrize(
    "reference,maximum,limit,offset",
    [
        (None, None, 25, 0),
        (None, 0, 25, 25),
        (None, 5, 150, 0),
        ((0.0, 0.0, 0.0), 6, 25, 25),
        ((0.0, 0.0, 0.0), 10, 150, 0),
        ((0.0, 0.0, 0.0), 5, 25, 1000),
    ],
)
@pytest.mark.parametrize("sort", [(("rate", True), ("score", True)), (("distance", False),), (("system", False),)])
def test_distance_paging_and_combined_filter_match_legacy(
    conn, settings, monkeypatch, reference, maximum, limit, offset, sort
):
    now = datetime(2026, 9, 15, 12, tzinfo=UTC)
    candidates = []
    for index in range(1, 181):
        if index % 7:
            repo.upsert_system(conn, index, f"System {index:03}", float(index % 11), 0.0, 0.0, "2026-09-15T10:00:00Z")
        candidates.append(
            Candidate(
                system_address=index,
                system_name=f"System {index:03}",
                status="à vérifier",
                controlling_power="Test power" if index % 3 else "Other",
                distance_ly=float(index % 11),
                system_factor=float(index % 4),
                merits_per_hour_est=float(index % 9) * 100,
            )
        )
    store(conn, settings, candidates, {"trigger": "test"})
    spec = present.CandidateFilter(max_distance=maximum, power="Test power")
    original = views.candidates_where

    def legacy(spec, now=None, *, distance="distance_ly", _owned_stable_distance=False):
        return original(spec, now, distance=distance)

    def page():
        return views.candidates_page(conn, spec, sort, limit, now=now, reference=reference, offset=offset)

    with monkeypatch.context() as context:
        context.setattr(views, "candidates_where", legacy)
        expected = page()
    assert page() == expected
    assert expected["total"] == 180


@pytest.mark.parametrize("reference", [None, (0.0, 0.0, 0.0)])
def test_invalid_json_error_is_not_hidden(conn, settings, monkeypatch, reference):
    now = datetime(2026, 9, 15, 12, tzinfo=UTC)
    repo.upsert_system(conn, 1, "Alpha", 1.0, 0.0, 0.0, "2026-09-15T10:00:00Z")
    store(conn, settings, [Candidate(system_address=1, system_name="Alpha", status="à vérifier")], {"trigger": "test"})
    conn.execute("UPDATE candidates SET evidence = '{' WHERE system_address = 1")
    original = views.candidates_where

    def legacy(spec, now=None, *, distance="distance_ly", _owned_stable_distance=False):
        return original(spec, now, distance=distance)

    def failure():
        with pytest.raises(sqlite3.OperationalError) as caught:
            views.candidates_page(
                conn, present.CandidateFilter(max_distance=6, commodity="platinum"), now=now, reference=reference
            )
        return type(caught.value), str(caught.value), caught.value.sqlite_errorcode

    with monkeypatch.context() as context:
        context.setattr(views, "candidates_where", legacy)
        old = failure()
    assert failure() == old


def test_invalid_maximum_conversion_is_unchanged():
    spec = present.CandidateFilter(max_distance="invalid")
    with pytest.raises(ValueError):
        views.candidates_where(spec)
    with pytest.raises(ValueError):
        views.candidates_where(spec, _owned_stable_distance=True)
