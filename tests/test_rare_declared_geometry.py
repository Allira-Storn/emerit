# SPDX-License-Identifier: GPL-3.0-or-later
"""Declared geometry uses qualified load domains, never a guessed physical load."""

import hashlib
import json
from dataclasses import FrozenInstanceError, replace

import pytest

from emerit import rare_circuits as circuits
from tests.test_rare_circuits import ASK, BID, BUY, plan
from tests.test_rare_role_circuits import future


def context(*, capacity=200, reserves=20, empty=10.0, loaded=30.0, reference=50):
    received = future(capacity, reserves)
    proofs = tuple(
        (name, circuits.BudgetEvidence(value, "user", unit, "2026-10-10T12:00:00Z", f"declared:{name}"))
        for name, value, unit in (
            ("empty_range", empty, "ly"),
            ("loaded_range", loaded, "ly"),
            ("reference_load", reference, "t"),
        )
    )
    return replace(received, future_budget=replace(received.future_budget, role_fields=proofs))


def proof_changed(received, name, **changes):
    return replace(
        received,
        future_budget=replace(
            received.future_budget,
            role_fields=tuple(
                (key, replace(proof, **changes) if key == name else proof)
                for key, proof in received.future_budget.role_fields
            ),
        ),
    )


def geometries(received=None, **kwargs):
    result = plan(context=received or context(), **kwargs)
    return result, tuple(leg.declared_geometry for leg in result.legs)


def test_two_different_declared_models_keep_actual_cargo_and_native_numbers_separate():
    result, (outbound, returning) = geometries(replace(context(), reference_maximum_range=40.0))
    assert result.quantity == 30 and result.minimum_standard_jumps == 6
    assert [leg.minimum_standard_jumps for leg in result.legs] == [3, 3]
    assert [
        (item.cargo_lower, item.cargo_upper, item.range_ly, item.estimated_jumps) for item in (outbound, returning)
    ] == [
        (0, 20, 10, 12),
        (30, 50, 30, 4),
    ]
    assert outbound.range_basis == "minimum_empty_loaded_declared" and returning.range_basis == "loaded_declared"
    assert outbound.bounds_evidence is returning.bounds_evidence
    assert outbound.conditions is returning.conditions
    assert returning.bounds_evidence.planned_quantity == result.quantity
    assert returning.bounds_evidence.purchase_quote is ASK and returning.bounds_evidence.sale_quote is BID
    assert result.closing_load is None and all(leg.cargo_load is None for leg in result.legs)
    assert result.duration_seconds is result.merits_per_hour is result.commercial.net_profit_credits is None


@pytest.mark.parametrize(
    "reference,status,reason",
    [
        (49, "unavailable", "declared_reference_too_small"),
        (50, "conditional", None),
        (190, "conditional", None),
        (200, "conditional", None),
        (500, "unavailable", "declared_reference_exceeds_capacity"),
    ],
)
def test_reference_covers_total_return_load_and_cannot_exceed_nominal_capacity(reference, status, reason):
    _result, (outbound, returning) = geometries(context(reference=reference))
    assert returning.status == status
    assert (returning.cargo_lower, returning.cargo_upper) == (30, 50)
    assert returning.bounds_evidence.capacity.value == 200
    assert dict(returning.range_evidence)["reference_load"].value == reference
    if reason:
        assert reason in returning.reasons and returning.estimated_jumps is returning.range_ly is None
    if reference == 49:
        assert outbound.status == "conditional"


def test_zero_reserve_uses_only_empty_outward_and_does_not_certify_current_empty_cargo():
    result, (outbound, returning) = geometries(context(reserves=0, reference=500))
    assert (outbound.cargo_lower, outbound.cargo_upper) == (0, 0)
    assert outbound.status == "conditional" and outbound.range_basis == "empty_declared"
    assert returning.status == "unavailable" and "declared_reference_exceeds_capacity" in returning.reasons
    assert result.source_context.retained_cargo is result.closing_load is None


@pytest.mark.parametrize("reserves,basis", [(0, "empty_declared"), (20, "minimum_empty_loaded_declared")])
def test_zero_purchase_keeps_zero_in_both_domains_without_making_purchase_possible(reserves, basis):
    result, models = geometries(context(reserves=reserves), ask=replace(ASK, quantity=0))
    assert result.status == "impossible" and result.quantity == 0
    assert all(item.range_basis == basis and item.status == "conditional" for item in models)
    assert all((item.cargo_lower, item.cargo_upper) == (0, reserves) for item in models)


def test_unused_unknown_loaded_reference_do_not_block_two_empty_models():
    received = proof_changed(
        context(reserves=0, loaded=None, reference=500), "reference_load", origin="unknown", unit="kg"
    )
    _result, models = geometries(received, ask=replace(ASK, quantity=0))
    assert all(item.status == "conditional" and item.range_basis == "empty_declared" for item in models)


def test_unknown_capacity_and_unknown_reserves_are_different_from_a_rejected_budget():
    _result, (outbound, returning) = geometries(context(capacity=None))
    assert outbound.status == "conditional" and (outbound.cargo_lower, outbound.cargo_upper) == (0, 20)
    assert returning.status == "unavailable" and "declared_bounds_unknown" in returning.reasons
    _result, models = geometries(context(reserves=None))
    assert all(item.status == "unavailable" and item.cargo_upper is None for item in models)
    original = circuits.BudgetEvidence(200, "user", "kg", "2026-10-10T12:00:00Z", "original source")
    received = context(capacity=None)
    received = replace(
        received, future_budget=replace(received.future_budget, rejected_budget_evidence=(("capacity", original),))
    )
    result, models = geometries(received)
    assert all(item.reasons == ("rare_budget_evidence_unavailable",) for item in models)
    assert all(item.cargo_lower is item.cargo_upper is item.range_ly is item.estimated_jumps is None for item in models)
    assert result.source_context.future_budget.rejected_budget_evidence[0][1] is original


@pytest.mark.parametrize("capacity", [None, 200])
def test_free_source_text_matching_a_rejection_label_never_rejects_a_valid_budget(capacity):
    received = context(capacity=capacity)
    received = replace(
        received,
        future_budget=replace(
            received.future_budget, capacity=replace(received.future_budget.capacity, source="rejected_budget_evidence")
        ),
    )
    _result, (outbound, _returning) = geometries(received)
    assert outbound.status == "conditional"


@pytest.mark.parametrize(
    "reference,expected,reason",
    [
        (199, "unavailable", "declared_reference_too_small"),
        (200, "conditional", None),
        (201, "unavailable", "declared_reference_exceeds_capacity"),
    ],
)
def test_unknown_quantity_uses_the_explicit_wider_return_domain(reference, expected, reason):
    result, (_outbound, returning) = geometries(context(reference=reference), ask=replace(ASK, quantity=None))
    assert result.quantity is None and returning.bounds_evidence.planned_quantity is None
    assert (returning.cargo_lower, returning.cargo_upper) == (0, 200)
    assert returning.bounds_basis == "capacity_upper_with_unknown_purchase" and returning.status == expected
    if reason:
        assert reason in returning.reasons


@pytest.mark.parametrize(
    "name,expected",
    [
        ("empty_range", ("unavailable", "conditional")),
        ("loaded_range", ("unavailable", "unavailable")),
        ("reference_load", ("unavailable", "unavailable")),
    ],
)
def test_unknown_origin_does_not_certify_a_numeric_field_and_unused_field_does_not_block(name, expected):
    received = proof_changed(context(), name, origin="unknown")
    _result, models = geometries(received)
    assert tuple(item.status for item in models) == expected
    reason = "declared_reference_unknown" if name == "reference_load" else "declared_range_unknown"
    for item in models:
        if item.status == "unavailable":
            assert reason in item.reasons and dict(item.range_evidence)[name].value is not None


@pytest.mark.parametrize("origin", ["user", "legacy", "observed"])
def test_qualified_origins_and_editor_unspecified_units_keep_their_original_provenance(origin):
    received = context()
    for name, _proof in received.future_budget.role_fields:
        received = proof_changed(received, name, origin=origin, unit=None)
    _result, models = geometries(received)
    assert all(item.status == "conditional" for item in models)
    assert all(proof.origin == origin and proof.unit is None and proof.at for _key, proof in models[0].range_evidence)


def test_range_origin_checks_do_not_harden_the_existing_capacity_reserve_contract():
    received = context()
    received = replace(
        received,
        future_budget=replace(
            received.future_budget,
            capacity=replace(received.future_budget.capacity, origin="unknown"),
            reserves=replace(received.future_budget.reserves, origin="unknown"),
        ),
    )
    result, models = geometries(received)
    assert result.quantity == 30 and all(item.status == "conditional" for item in models)


@pytest.mark.parametrize(
    "name,unit,reason",
    [
        ("empty_range", "LY", "declared_range_unit_unavailable"),
        ("loaded_range", "km", "declared_range_unit_unavailable"),
        ("reference_load", "kg", "declared_reference_unit_unavailable"),
    ],
)
def test_noncanonical_field_units_are_refused_locally_without_conversion(name, unit, reason):
    _result, models = geometries(proof_changed(context(), name, unit=unit))
    assert models[0].status == "unavailable" and reason in models[0].reasons
    assert dict(models[0].range_evidence)[name].unit == unit


@pytest.mark.parametrize(
    "value,reason",
    [
        (0, "declared_range_zero"),
        (None, "declared_range_unknown"),
        (True, "declared_range_unknown"),
        (-1, "declared_range_unknown"),
        (float("nan"), "declared_range_unknown"),
        (float("inf"), "declared_range_unknown"),
    ],
)
def test_invalid_unknown_and_received_zero_range_remain_distinct(value, reason):
    _result, models = geometries(context(loaded=value))
    assert all(item.status == "unavailable" and reason in item.reasons for item in models)


@pytest.mark.parametrize("value", [True, 20.5, -1, None])
def test_reference_load_requires_a_nonboolean_integer(value):
    _result, models = geometries(context(reference=value))
    assert all("declared_reference_unknown" in item.reasons for item in models)


@pytest.mark.parametrize("capacity", [None, 200])
def test_reference_integer_has_no_extra_ceiling_but_still_cannot_exceed_known_capacity(capacity):
    result, (outbound, returning) = geometries(context(capacity=capacity, reference=2**63))
    assert dict(outbound.range_evidence)["reference_load"].value == 2**63
    if capacity is None:
        assert result.quantity is None
        assert outbound.status == "conditional" and outbound.range_ly == 10 and outbound.estimated_jumps == 12
        assert returning.status == "unavailable" and returning.reasons == ("declared_bounds_unknown",)
    else:
        assert result.quantity == 30
        assert all(item.reasons == ("declared_reference_exceeds_capacity",) for item in (outbound, returning))
        assert all(item.estimated_jumps is item.range_ly is None for item in (outbound, returning))


@pytest.mark.parametrize(
    "distance,span,jumps,reason",
    [
        (0.0, 30.5, 0, None),
        (120.0, 30.5, 4, None),
        (1e-300, 1e300, None, "declared_ratio_unusable"),
        (120.0, 1e-308, None, "declared_ratio_unusable"),
    ],
)
def test_true_zero_fractional_range_and_float_underflow_overflow(distance, span, jumps, reason):
    _result, models = geometries(context(empty=span, loaded=span), buy=replace(BUY, coordinates=(distance, 0.0, 0.0)))
    assert all(item.estimated_jumps == jumps for item in models)
    if reason:
        assert all(item.status == "unavailable" and reason in item.reasons and item.range_ly is None for item in models)
    else:
        assert all(item.status == "conditional" for item in models)


def test_absent_coordinates_do_not_become_zero_distance():
    _result, models = geometries(buy=replace(BUY, coordinates=None))
    assert all(item.status == "unavailable" and "declared_distance_unknown" in item.reasons for item in models)


@pytest.mark.parametrize("quantity", [True, 20.5, -1, 181])
def test_direct_helper_rejects_invalid_or_over_budget_quantity_without_reinterpreting_as_unknown(quantity):
    limits = plan(context=context()).limits
    models = circuits._declared_geometries(
        context(), quantity=quantity, purchase_quote=ASK, sale_quote=BID, limits=limits, distance=120
    )
    assert all(item.reasons == ("declared_bounds_invalid",) for item in models)
    assert all(item.cargo_lower is item.cargo_upper is None for item in models)


def test_declared_dtos_and_detached_packet_remain_deeply_immutable():
    result, (outbound, returning) = geometries()
    with pytest.raises(FrozenInstanceError):
        outbound.range_ly = 90
    with pytest.raises(TypeError):
        replace(outbound, range_evidence=(("loaded_range", {"value": 30}),))
    from emerit.ship_roles import EvidenceValue

    with pytest.raises(TypeError):
        replace(outbound, range_evidence=(("loaded_range", EvidenceValue(30)),))
    packet = result.packet()
    packet["legs"][0]["declared_geometry"]["range_evidence"][0][1]["value"] = 900
    assert dict(returning.range_evidence)["empty_range"].value == 10


def test_session_positive_parent_packet_is_byte_shape_compatible():
    packet = plan().packet()
    assert all("declared_geometry" not in leg for leg in packet["legs"])
    assert hashlib.sha256(json.dumps(packet, sort_keys=True, separators=(",", ":")).encode()).hexdigest() == (
        "ee750e0bab951f0a44d0af25fbe402b8ff4865474cb7e6a3bed3184423d97349"
    )
