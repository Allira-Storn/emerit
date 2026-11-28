# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Compare the actual Destinations page against the previously shipped join semantics."""

from __future__ import annotations

import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from emerit import candidates, market_selection
from emerit.app import present, views
from emerit.config import Settings
from emerit.storage import repo, schema

NOW = datetime(2030, 1, 2, 3, 4, 5, tzinfo=UTC)
STAMP = "2030-01-02T03:04:05Z"
INNER = " AND system_address IN (SELECT system_address FROM candidates WHERE run_id = ?)"
JOIN_END = " WHERE x IS NOT NULL) AS d ON d.live_address = candidates.system_address"


class Materialized:
    """Return real SQLite rows while closing the cursor before UDF re-registration."""

    def __init__(self, rows):
        self.rows = rows
        self.pos = 0

    def fetchone(self):
        if self.pos == len(self.rows):
            return None
        value = self.rows[self.pos]
        self.pos += 1
        return value

    def fetchall(self):
        rows = self.rows[self.pos :]
        self.pos = len(self.rows)
        return rows

    def __iter__(self):
        return iter(self.fetchall())


class QueryProxy:
    """Compare the shipped join by inserting its historical predicate into actual SQL."""

    def __init__(self, conn, *, alternative, with_reference, run_id):
        self.conn = conn
        self.alternative = alternative
        self.with_reference = with_reference
        self.run_id = run_id
        self.seen = []

    def create_function(self, *args, **kwargs):
        return self.conn.create_function(*args, **kwargs)

    def execute(self, sql, params=()):
        if sql.startswith("SELECT candidates.*"):
            stage = "page"
        elif sql.startswith("SELECT COUNT(*) FROM candidates"):
            stage = "count"
        else:
            # The actual latest-run lookup is delegated, not fabricated.
            cursor = self.conn.execute(sql, params)
            try:
                return Materialized(cursor.fetchall())
            finally:
                cursor.close()
        params = tuple(params)
        original_sql, original_params = sql, params
        if self.with_reference:
            assert INNER not in sql and sql.count(JOIN_END) == 1 and params[0] == self.run_id
            if self.alternative:
                sql = sql.replace(JOIN_END, JOIN_END.replace(" IS NOT NULL)", " IS NOT NULL" + INNER + ")"), 1)
                params = (self.run_id, *params)
                assert params[1:] == original_params
        else:
            assert INNER not in sql and " LEFT JOIN " not in sql and params[0] == self.run_id
            assert sql == original_sql and params == original_params
        entry = {
            "stage": stage,
            "sql": sql,
            "params": params,
            "original_sql": original_sql,
            "original_params": original_params,
            "elapsed_ms": None,
            "error": None,
        }
        self.seen.append(entry)
        started = time.perf_counter()
        try:
            cursor = self.conn.execute(sql, params)
            try:
                return Materialized(cursor.fetchall())
            finally:
                cursor.close()
        except sqlite3.Error as exc:
            entry["error"] = (type(exc).__name__, getattr(exc, "sqlite_errorcode", None), str(exc))
            raise
        finally:
            entry["elapsed_ms"] = (time.perf_counter() - started) * 1000


def settings():
    # These paths are synthetic labels only: all SQL storage is :memory:.
    return Settings(
        journal_dir=Path("C:/synthetic-unused-game"),
        data_dir=Path("C:/synthetic-unused-data"),
        offline_mode=True,
        eddn_enabled=False,
        jobs_enabled=False,
    )


def trial(conn, run_id, spec, sort, reference, limit, offset, alternative):
    proxy = QueryProxy(conn, alternative=alternative, with_reference=reference is not None, run_id=run_id)
    try:
        result = views.candidates_page(proxy, spec, sort, limit, now=NOW, reference=reference, offset=offset)
    except sqlite3.Error as exc:
        return {
            "error": (type(exc).__name__, getattr(exc, "sqlite_errorcode", None), str(exc)),
            "stages": [item["stage"] for item in proxy.seen],
            "queries": proxy.seen,
        }
    assert [entry["stage"] for entry in proxy.seen] == ["page", "count"]
    return {"result": result, "stages": ["page", "count"], "queries": proxy.seen}


def comparable(output):
    return {key: output[key] for key in ("result", "error", "stages") if key in output}


def ensure_query_pair(old, new, with_reference):
    assert len(old["queries"]) == len(new["queries"])
    for a, b in zip(old["queries"], new["queries"], strict=True):
        assert a["stage"] == b["stage"] and a["original_sql"] == b["original_sql"]
        assert a["original_params"] == b["original_params"]
        if with_reference:
            assert b["sql"] == a["sql"].replace(
                JOIN_END, JOIN_END.replace(" IS NOT NULL)", " IS NOT NULL" + INNER + ")"), 1
            )
            assert b["params"] == (a["params"][0], *a["params"])
        else:
            assert b["sql"] == a["sql"] and b["params"] == a["params"]


def compare(conn, run_id, spec, sort, reference, limit, offset):
    old = trial(conn, run_id, spec, sort, reference, limit, offset, False)
    new = trial(conn, run_id, spec, sort, reference, limit, offset, True)
    assert comparable(old) == comparable(new), "Different decoded result, error or stage"
    ensure_query_pair(old, new, reference is not None)
    return old, new


def extended_database():
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    schema.initialize(conn)
    conn.execute("BEGIN IMMEDIATE")
    for index in range(80):
        x = (
            None
            if index == 4
            else str(index)
            if index == 5
            else "NaN"
            if index == 8
            else "Infinity"
            if index == 9
            else float(index)
        )
        y = None if index == 6 else 1.0
        z = None if index == 7 else 2.0
        repo.upsert_system(conn, 100000 + index, f"Synthetic system {index}", x, y, z, STAMP)
    repo.upsert_system(conn, 800001, "Synthetic previous-only", "malformed", 1.0, 1.0, STAMP)
    repo.upsert_system(conn, 900000, "Synthetic unreferenced", "malformed", 1.0, 1.0, STAMP)
    conn.commit()
    older = [
        candidates.Candidate(system_address=800001, system_name="Old malformed only", status="recommandable"),
        candidates.Candidate(system_address=100000, system_name="Old shared", status="recommandable"),
    ]
    rows = []
    for index in range(90):
        address = 100000 if index < 3 else 100000 + index
        rows.append(
            candidates.Candidate(
                system_address=address,
                system_name=f"Synthetic candidate {index:05d}",
                status="exclu" if index == 10 else "recommandable",
                best_station=f"Synthetic station {index:05d}",
                best_station_pad="M" if index == 10 or index % 2 else "L",
                best_commodity="painite" if index == 10 or index % 3 == 0 else "gold",
                best_price_observed_at=STAMP,
                distance_ly=float(index),
                score=float(index % 5),
                merits_per_hour_est=float(index % 7),
                site_names=["Inner ring" if index % 2 == 0 else "Outer ring"],
                alternatives=[{"commodity": "gold"}] if index % 4 == 0 and index != 10 else [],
                evidence={"hotspot_list": [{"commodity": "gold"}]} if index % 2 == 0 and index != 10 else {},
            )
        )
    with patch.object(candidates, "now_iso", return_value=STAMP), patch.object(repo, "now_iso", return_value=STAMP):
        stamp = market_selection.load(conn).stamp
        candidates.store(conn, settings(), older, {"trigger": "synthetic-old"}, expected_selection_stamp=stamp)
        run_id = candidates.store(
            conn, settings(), rows, {"trigger": "synthetic-current"}, expected_selection_stamp=stamp
        )
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "UPDATE candidates SET rank = CASE WHEN rank % 11 = 0 THEN NULL ELSE rank % 5 END WHERE run_id = ?", (run_id,)
    )
    conn.commit()
    return conn, run_id


def assert_same(conn, run_id, spec, sort, reference, limit, offset, label):
    try:
        return compare(conn, run_id, spec, sort, reference, limit, offset)
    except AssertionError as exc:
        raise AssertionError(f"Synthetic equivalence failed: {label}") from exc


def test_actual_page_matches_shipped_join_for_filters_and_errors():
    base, run_id = extended_database()
    success_cases = 0
    error_cases_received = []
    try:
        variants = ((True, False), (False, True))
        for automatic_index, analyze in variants:
            base.execute(f"PRAGMA automatic_index = {1 if automatic_index else 0}")
            if analyze:
                base.execute("BEGIN IMMEDIATE")
                base.execute("ANALYZE")
                base.commit()
            base.execute("BEGIN")  # Synthetic read-only snapshot.
            try:
                filters = (
                    ("all", {}),
                    ("text", {"search": "Synthetic candidate"}),
                    ("pad", {"pad_min": "L"}),
                    ("commodity_json", {"commodity": "gold"}),
                    ("hotspot_json", {"hotspot": "gold"}),
                    ("site_json", {"site": "Inner ring"}),
                    ("combined", {"search": "Synthetic", "pad_min": "L", "commodity": "gold"}),
                    ("empty", {"search": "DefinitelyAbsentSynthetic"}),
                )
                for reference in ((0.0, 0.0, 0.0), None):
                    for distance in (None, 0.0, 300.0):
                        for name, extra in filters:
                            spec = present.CandidateFilter(hide_excluded=False, max_distance=distance, **extra)
                            for sort in ((("score", True), ("rank", False)), (("distance", False), ("rank", False))):
                                label = (automatic_index, reference is not None, distance, name, sort[0][0])
                                whole, _ = assert_same(base, run_id, spec, sort, reference, 150, 0, label)
                                assert "result" in whole, f"Unexpected baseline error: {label}"
                                all_rows = whole["result"]["rows"]
                                assert whole["result"]["total"] == 90
                                if name == "empty":
                                    assert not all_rows and whole["result"]["filtered"] == 0
                                else:
                                    assert all_rows, f"Synthetic filter exercised no rows: {label}"
                                for limit, offset in ((0, 0), (25, 0), (25, 25), (150, 0), (25, 125)):
                                    page, _ = assert_same(base, run_id, spec, sort, reference, limit, offset, label)
                                    assert page["result"]["rows"] == all_rows[offset : offset + limit]
                                    assert page["result"]["filtered"] == whole["result"]["filtered"]
                                success_cases += 1
            finally:
                base.rollback()
            # The matched malformed candidate is deliberately excluded by the non-distance filters.
            bad = sqlite3.connect(":memory:", isolation_level=None)
            bad.row_factory = sqlite3.Row
            base.backup(bad)
            bad.execute("BEGIN IMMEDIATE")
            bad.execute("UPDATE systems SET x = 'malformed' WHERE system_address = 100010")
            bad.commit()
            bad.execute("BEGIN")
            try:
                for limit, expected_stages in ((150, ["page"]), (0, ["page", "count"])):
                    spec = present.CandidateFilter(hide_excluded=False, max_distance=300.0)
                    old, _ = assert_same(
                        bad,
                        run_id,
                        spec,
                        present.DEFAULT_SORT,
                        (0.0, 0.0, 0.0),
                        limit,
                        0,
                        ("matched", automatic_index, limit),
                    )
                    assert old["stages"] == expected_stages
                    assert old.get("error") == (
                        "OperationalError",
                        sqlite3.SQLITE_ERROR,
                        "user-defined function raised exception",
                    )
                    error_cases_received.append(
                        {"case": "matched", "limit": limit, "stages": old["stages"], "error": old["error"]}
                    )
                for name, extra in (
                    ("excluded_status", {"hide_excluded": True}),
                    ("excluded_text", {"hide_excluded": False, "search": "Synthetic candidate 00000"}),
                    ("excluded_pad", {"hide_excluded": False, "pad_min": "L"}),
                    ("excluded_commodity", {"hide_excluded": False, "commodity": "gold"}),
                    ("excluded_hotspot", {"hide_excluded": False, "hotspot": "gold"}),
                ):
                    spec = present.CandidateFilter(max_distance=300.0, **extra)
                    for limit in (0, 25):
                        old, _ = assert_same(
                            bad,
                            run_id,
                            spec,
                            present.DEFAULT_SORT,
                            (0.0, 0.0, 0.0),
                            limit,
                            0,
                            (name, automatic_index, limit),
                        )
                        assert "result" in old, f"Unexpected excluded error: {name}"
                        assert old["result"]["filtered"] > 0
                        error_cases_received.append({"case": name, "limit": limit, "error": None})
                no_ref = present.CandidateFilter(hide_excluded=False, max_distance=None)
                old, _ = assert_same(
                    bad, run_id, no_ref, present.DEFAULT_SORT, None, 150, 0, ("no_reference", automatic_index)
                )
                assert "result" in old and old["result"]["total"] == 90
                error_cases_received.append({"case": "no_reference", "error": None})
            finally:
                bad.rollback()
                bad.close()
        assert success_cases == 192
        assert len(error_cases_received) == 26
    finally:
        base.close()
