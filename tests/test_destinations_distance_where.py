# SPDX-License-Identifier: GPL-3.0-or-later
"""Distance predicate equivalence and page/count ownership."""

import sqlite3
from datetime import UTC, datetime

import pytest

from emerit.app import present, views
from emerit.candidates import Candidate, store
from emerit.storage import repo


@pytest.mark.parametrize("reference", [None, (0.0, 0.0, 0.0)])
@pytest.mark.parametrize("sort", [(("distance", False),), (("system", False),)])
def test_owned_distance_page_and_count_equal_legacy(conn, settings, monkeypatch, reference, sort):
    now = datetime(2026, 9, 15, 12, tzinfo=UTC)
    repo.upsert_system(conn, 1, "Alpha", 3.0, 4.0, 0.0, "2026-09-15T10:00:00Z")
    repo.upsert_system(conn, 2, "Beta", 10.0, 0.0, 0.0, "2026-09-15T10:00:00Z")
    rows = [
        Candidate(system_address=1, system_name="Alpha", status="à vérifier", distance_ly=7.0),
        Candidate(system_address=2, system_name="Beta", status="à vérifier", distance_ly=3.0),
        Candidate(system_address=3, system_name="Gamma", status="à vérifier", distance_ly=None),
        Candidate(system_address=4, system_name="Delta", status="exclu", distance_ly=2.0),
    ]
    store(conn, settings, rows, {"trigger": "test"})
    spec = present.CandidateFilter(max_distance=6.0)
    original = views.candidates_where

    def legacy(spec, now=None, *, distance="distance_ly", _owned_stable_distance=False):
        return original(spec, now, distance=distance)

    with monkeypatch.context() as context:
        context.setattr(views, "candidates_where", legacy)
        old = [views.candidates_page(conn, spec, sort, 1, now=now, reference=reference, offset=i) for i in range(4)]
    new = [views.candidates_page(conn, spec, sort, 1, now=now, reference=reference, offset=i) for i in range(4)]
    assert new == old
    assert all(page["filtered"] == 2 and page["total"] == 4 for page in new)


@pytest.mark.parametrize("bound", [None, -1, 0, 5, 100, "5", "invalid"])
@pytest.mark.parametrize("distance", [None, -1, 0, 5, 6, "invalid", b"invalid"])
def test_selection_truth_table_including_unknowns_and_sqlite_types(bound, distance):
    with sqlite3.connect(":memory:") as conn:
        row = conn.execute(
            "SELECT (? IS NULL OR ? <= ?) IS TRUE, COALESCE(? <= ?, ? IS NULL) IS TRUE",
            (distance, distance, bound, distance, bound, distance),
        ).fetchone()
    assert row[0] == row[1]


def test_same_alias_and_nondeterministic_udf_remain_on_legacy_path():
    expression = "COALESCE(d.distance_live, distance_ly)"
    clause, params = views.candidates_where(
        present.CandidateFilter(max_distance=6.0, hide_excluded=False), distance=expression
    )
    assert clause == f"({expression} IS NULL OR {expression} <= ?)"
    calls = []
    with sqlite3.connect(":memory:") as conn:
        conn.create_function("changing_distance", 0, lambda: calls.append(1) or len(calls), deterministic=False)
        rows = conn.execute(
            f"SELECT 1 FROM (SELECT changing_distance() AS distance_live) AS d,"
            f" (SELECT NULL AS distance_ly) WHERE {clause}",
            params,
        ).fetchall()
    assert rows == [(1,)] and calls


def test_noncanonical_expression_stays_legacy_even_with_opt_in():
    clause, params = views.candidates_where(
        present.CandidateFilter(max_distance=6.0, hide_excluded=False),
        distance="random()",
        _owned_stable_distance=True,
    )
    assert clause == "(random() IS NULL OR random() <= ?)" and params == [6.0]


def test_udf_error_remains_an_error():
    def fail():
        raise ValueError("bad coordinate")

    with sqlite3.connect(":memory:") as conn:
        conn.create_function("bad_distance", 0, fail, deterministic=True)
        outcomes = []
        for predicate in (
            "(bad_distance() IS NULL OR bad_distance() <= ?)",
            "COALESCE(bad_distance() <= ?, bad_distance() IS NULL)",
        ):
            with pytest.raises(sqlite3.OperationalError) as error:
                conn.execute(f"SELECT 1 WHERE {predicate}", (6.0,)).fetchall()
            outcomes.append((type(error.value), str(error.value), error.value.sqlite_errorcode))
    assert outcomes[0] == outcomes[1]


def test_live_page_and_count_do_not_hide_invalid_coordinates(conn, settings, monkeypatch):
    now = datetime(2026, 9, 15, 12, tzinfo=UTC)
    repo.upsert_system(conn, 1, "Alpha", 3.0, 4.0, 0.0, "2026-09-15T10:00:00Z")
    conn.execute("UPDATE systems SET x = 'invalid' WHERE system_address = 1")
    store(conn, settings, [Candidate(system_address=1, system_name="Alpha", status="à vérifier")], {"trigger": "test"})
    original = views.candidates_where

    def legacy(spec, now=None, *, distance="distance_ly", _owned_stable_distance=False):
        return original(spec, now, distance=distance)

    def error():
        with pytest.raises(sqlite3.OperationalError) as caught:
            views.candidates_page(conn, present.CandidateFilter(max_distance=6), now=now, reference=(0.0, 0.0, 0.0))
        return type(caught.value), str(caught.value), caught.value.sqlite_errorcode

    with monkeypatch.context() as context:
        context.setattr(views, "candidates_where", legacy)
        before = error()
    assert error() == before
