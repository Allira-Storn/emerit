# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Defensive pure inputs; these do not claim native multi-sale payment sharing."""

from copy import deepcopy

from emerit import rare_local


def test_internal_pool_references_must_match_each_canonical_sale_link():
    data = (
        [15, 17],
        [
            {"event_id": 15, "merits_event_id": 16, "merits": 100},
            {"event_id": 17, "merits_event_id": 18, "merits": 200},
        ],
        {
            16: {
                "merits_event_id": 16,
                "sale_event_ids": [15, 17],
                "assigned_merits": 100,
                "status": "shared",
            },
            18: {
                "merits_event_id": 18,
                "sale_event_ids": [17],
                "assigned_merits": 200,
                "status": "assigned",
            },
        },
        {16, 18},
    )
    before = deepcopy(data)
    result = rare_local._basket_payment_union(*data, coverage_complete=True)

    assert data == before
    assert result["complete"] is False
    assert result["merits"] is None
    assert result["known_merits"] == 200
    assert result["payment_event_ids"] == [16, 18]
    assert result["external_status"] == "not_established"
    assert result["branch_exclusive"] is False
    assert "payment_identity_conflict" in result["limitations"]


def test_competition_preserves_corrected_amount_without_claiming_external_payment():
    data = (
        [15],
        [
            {
                "event_id": 15,
                "merits_event_id": 16,
                "merits": 130,
                "MeritsGained": 2930,
                "TotalMerits": 3930,
            }
        ],
        {
            16: {
                "merits_event_id": 16,
                "sale_event_ids": [15],
                "assigned_merits": 130,
                "status": "assigned",
                "MeritsGained": 2930,
                "TotalMerits": 3930,
                "limitations": ["payment_total_incomplete", "payment_branch_not_exclusive"],
            }
        },
        {16},
    )
    competitor = ({"event_id": 14, "event": "CommitCrime", "CrimeType": "murder"},)
    before = deepcopy((data, competitor))
    result = rare_local._basket_payment_union(*data, coverage_complete=True, concurrent_sources=competitor)

    assert (data, competitor) == before
    assert result["complete"] is False
    assert result["merits"] is None
    assert result["known_merits"] == 130
    assert result["payment_event_ids"] == [16]
    assert result["external_status"] == "not_established"
    assert result["branch_exclusive"] is False
    assert "concurrent_source_present" in result["limitations"]
