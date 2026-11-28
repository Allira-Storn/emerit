# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Pure defensive union inputs; these fixtures do not claim native same-ID sharing."""

from copy import deepcopy

import pytest

from emerit import rare_local


def received():
    sources = [
        {"event_id": 15, "merits_event_id": 16, "merits": 100},
        {"event_id": 17, "merits_event_id": 18, "merits": 200},
    ]
    pool = {
        16: {
            "merits_event_id": 16,
            "sale_event_ids": [15],
            "assigned_merits": 100,
            "status": "assigned",
            "limitations": ["payment_total_incomplete", "payment_branch_not_exclusive"],
        },
        18: {
            "merits_event_id": 18,
            "sale_event_ids": [17],
            "assigned_merits": 200,
            "status": "assigned",
            "limitations": ["payment_total_incomplete", "payment_branch_not_exclusive"],
        },
    }
    return [15, 17], sources, pool, {16, 18}


def run(data, **kwargs):
    before = deepcopy(data)
    result = rare_local._basket_payment_union(*data, coverage_complete=kwargs.pop("coverage_complete", True), **kwargs)
    assert data == before
    assert result["branch_exclusive"] is False
    return result


def test_two_canonical_payments_form_a_complete_scoped_union_without_changing_inputs():
    result = run(received())
    assert result["complete"] is True and result["merits"] == result["known_merits"] == 300
    assert result["payment_event_ids"] == [16, 18] and result["external_status"] == "not_established"
    assert result["limitations"] == ["payment_branch_not_exclusive"]


def test_same_id_shared_only_inside_the_union_is_counted_once():
    ids, sources, pool, emitted = received()
    sources[1].update(merits_event_id=16, merits=100)
    pool[16].update(sale_event_ids=[15, 17], status="shared")
    result = run((ids, sources, pool, emitted))
    assert result["complete"] is True and result["merits"] == result["known_merits"] == 100
    assert result["payment_event_ids"] == [16] and "shared_payment_identity" in result["limitations"]


def test_exact_external_reference_excludes_that_amount_but_keeps_other_known_ids():
    data = received()
    data[2][16].update(sale_event_ids=[15, 99], status="shared")
    result = run(data)
    assert result["complete"] is False and result["merits"] is None and result["known_merits"] == 200
    assert result["external_status"] == "known_external" and result["payment_event_ids"] == [16, 18]


@pytest.mark.parametrize("amount", [None, True, False, -1, 10**1000])
def test_unknown_or_invalid_canonical_amount_does_not_become_zero(amount):
    data = received()
    data[1][0]["merits"] = amount
    result = run(data)
    assert result["complete"] is False and result["merits"] is None and result["known_merits"] == 200


def test_conflicting_corrected_amounts_for_one_id_are_not_added():
    ids, sources, pool, emitted = received()
    sources[1].update(merits_event_id=16, merits=200)
    pool[16].update(sale_event_ids=[15, 17], status="shared")
    result = run((ids, sources, pool, emitted))
    assert result["complete"] is False and result["merits"] is result["known_merits"] is None
    assert "payment_identity_conflict" in result["limitations"]


@pytest.mark.parametrize("missing", ["reference", "source", "emitted", "pool"])
def test_incomplete_links_keep_only_the_other_received_payment(missing):
    data = received()
    if missing == "reference":
        data[1][1]["merits_event_id"] = None
    elif missing == "source":
        data[1].pop()
    elif missing == "emitted":
        data[3].remove(18)
    else:
        data[2].pop(18)
    result = run(data)
    assert result["complete"] is False and result["merits"] is None and result["known_merits"] == 100


@pytest.mark.parametrize("coverage", [None, False, 1, "true"])
def test_complete_coverage_requires_the_exact_boolean_true(coverage):
    result = run(received(), coverage_complete=coverage)
    assert result["complete"] is False and result["merits"] is None and result["known_merits"] == 300
    assert "coverage_incomplete" in result["limitations"]


def test_competing_source_does_not_claim_exact_external_sharing():
    result = run(received(), concurrent_sources=({"event_id": 19, "event": "CommitCrime"},))
    assert result["complete"] is False and result["merits"] is None and result["known_merits"] == 300
    assert result["external_status"] == "not_established" and "concurrent_source_present" in result["limitations"]


def test_declared_omission_refuses_a_total_without_discarding_known_amounts():
    result = run(received(), incomplete_reasons=("provenance_limit",))
    assert result["complete"] is False and result["merits"] is None and result["known_merits"] == 300
    assert "provenance_limit" in result["limitations"]


@pytest.mark.parametrize("status", ["conflict", "unavailable", None])
def test_invalid_pool_status_cannot_supply_a_complete_amount(status):
    data = received()
    data[2][16]["status"] = status
    result = run(data)
    assert result["complete"] is False and result["known_merits"] == 200


@pytest.mark.parametrize("identity", [None, True, False, 0, -1])
def test_invalid_native_reference_is_not_an_integer_alias(identity):
    data = received()
    data[1][0]["merits_event_id"] = identity
    result = run(data)
    assert result["complete"] is False and result["known_merits"] == 200


def test_a_received_linked_zero_is_zero_but_absent_evidence_is_unknown():
    data = (
        [15],
        [{"event_id": 15, "merits_event_id": 16, "merits": 0}],
        {16: {"merits_event_id": 16, "sale_event_ids": [15], "assigned_merits": 0, "status": "assigned"}},
        {16},
    )
    result = run(data)
    assert result["complete"] is True and result["merits"] == result["known_merits"] == 0
    absent = run(([], [], {}, set()))
    assert absent["complete"] is False and absent["merits"] is absent["known_merits"] is None


def test_a_sum_outside_the_existing_integer_representation_is_not_presented():
    data = received()
    for source in data[1]:
        source["merits"] = 10**308
    for payment in data[2].values():
        payment["assigned_merits"] = 10**308
    result = run(data)
    assert result["complete"] is False and result["merits"] is result["known_merits"] is None
    assert "payment_amount_unrepresentable" in result["limitations"]


def test_the_received_owner_concurrency_marker_survives_an_empty_extra_capture():
    data = received()
    data[2][16]["limitations"].append("concurrent_payment_sources")
    result = run(data, concurrent_sources=())
    assert result["complete"] is False and result["merits"] is None and result["known_merits"] == 300
    assert result["external_status"] == "not_established"
    assert "concurrent_source_present" in result["limitations"]
