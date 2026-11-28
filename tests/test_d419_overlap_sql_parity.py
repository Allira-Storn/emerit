# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""SQL filtering and ordering use the same admitted overlaps as the visible cell."""

from datetime import UTC, datetime

import pytest

from emerit.app import present, views
from emerit.candidates import Candidate, store

NOW = datetime(2026, 10, 31, 19, tzinfo=UTC)


@pytest.mark.parametrize("descending", [False, True])
@pytest.mark.parametrize("filtered", [False, True])
def test_overlap_filter_and_sort_use_the_visible_evidence_in_sql(conn, settings, descending, filtered):
    examples = [
        ("Measured", [{"proof": "mesuré", "price": 900}]),
        ("Mixed", [{"proof": "mesuré", "price": 900}, {"proof": "note", "price": 100}]),
        ("Note", [{"proof": "note", "price": 500}]),
        ("Equal", [{"proof": "liste", "price": 500}]),
        ("List", [{"proof": "liste", "price": 300}]),
        ("Unknown", [{"price": 200}]),
        ("Opaque", [{"proof": "other", "price": 175}]),
        ("NullProof", [{"proof": None, "price": 150}]),
        ("Zero", [{"proof": "note", "price": 0}]),
        ("NullPrice", [{"proof": "note", "price": None}]),
        ("NoPrice", [{"proof": "note"}]),
        ("Negative", [{"proof": "note", "price": -5}]),
        ("Empty", []),
    ]
    candidates = [
        Candidate(
            system_address=index,
            system_name=name,
            status="à vérifier",
            evidence={"overlaps": items, "overlap_best": items[0] if items else None},
        )
        for index, (name, items) in enumerate(examples, 1)
    ]
    store(conn, settings, candidates, {"trigger": "synthetic-overlap-test"})
    all_rows = views.candidates_page(conn, present.CandidateFilter(hide_excluded=False), limit=100, now=NOW)["rows"]
    spec = present.CandidateFilter(overlap=filtered, hide_excluded=False)
    expected_rows = present.filter_candidates(all_rows, spec=spec, now=NOW)
    sort = (("overlap", descending), ("system", False))
    expected = [row["system_name"] for row in present.sort_rows(expected_rows, sort)]
    actual = views.candidates_page(conn, spec, sort, limit=100, now=NOW)
    assert actual["total"] == len(examples)
    assert actual["filtered"] == len(expected)
    assert [row["system_name"] for row in actual["rows"]] == expected
    limited = views.candidates_page(conn, spec, sort, limit=3, now=NOW)
    assert limited["filtered"] == len(expected)
    assert [row["system_name"] for row in limited["rows"]] == expected[:3]
    if filtered:
        assert "Measured" not in expected and "Empty" not in expected
        assert {
            "Mixed",
            "Note",
            "Equal",
            "List",
            "Unknown",
            "Opaque",
            "NullProof",
            "Zero",
            "NullPrice",
            "NoPrice",
            "Negative",
        } == set(expected)
    by_name = {row["system_name"]: row for row in all_rows}
    assert present.sort_value("overlap", by_name["Measured"]) is None
    assert present.sort_value("overlap", by_name["Mixed"]) == 100
    assert present.sort_value("overlap", by_name["Zero"]) is None
