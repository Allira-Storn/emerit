# SPDX-License-Identifier: GPL-3.0-or-later
"""One received P0 plan retains the role's original declared range evidence."""

from dataclasses import replace

import pytest

from emerit import rare_role_context, ship_role_reader, ship_roles
from emerit.storage import repo
from tests.test_rare_role_reader import document, run
from tests.test_rare_ship_plan import AT, NOW, RULES, fixture


def received_context(conn, settings, *, capacity=200, reserves=20, fields=()):
    original = document(capacity, reserves)
    rare = next(role for role in original.roles if role.role == "long_range_cargo")
    values = dict(rare.overrides)
    values.update(
        empty_range=ship_roles.EvidenceValue(10.0, "user", "ly", AT, "declared empty"),
        reference_load=ship_roles.EvidenceValue(50, "user", "t", AT, "declared reference"),
    )
    values.update(fields)
    changed = replace(rare, overrides=tuple(values.items()))
    source = replace(original, roles=tuple(changed if role.role == rare.role else role for role in original.roles))
    raw = ship_roles.dump_roles(source)
    assert ship_roles.parse_roles(raw).status == "valid"
    repo.set_meta(conn, ship_role_reader.META_KEY, raw)
    return rare_role_context.from_snapshot(ship_role_reader.load(conn, settings, RULES, NOW))


def models(result):
    return tuple(leg["declared_geometry"] for leg in result["proposals"][0]["circuit"]["legs"])


def test_same_reader_projects_two_models_and_original_p0_budget_and_field_dates(conn, settings):
    fixture(conn)
    ctx = received_context(conn, settings)
    result = run(conn, ctx)
    proposal = result["proposals"][0]
    circuit = proposal["circuit"]
    outward, returning = models(result)
    assert proposal["quantity"] == circuit["quantity"] == 30
    assert proposal["profit_credits"] == circuit["commercial"]["profit_credits"] == 12000
    assert [(item["range_ly"], item["estimated_jumps"]) for item in (outward, returning)] == [(10, 12), (30, 4)]
    assert outward["bounds_evidence"] == returning["bounds_evidence"]
    evidence = returning["bounds_evidence"]
    assert evidence["purchase_quote"] == circuit["evidence"]["purchase_quote"]
    assert evidence["sale_quote"] == circuit["evidence"]["sale_quote"]
    assert evidence["purchase_quote"]["observation_id"] is not None
    assert evidence["sale_quote"]["observation_id"] is not None
    assert evidence["purchase_quote"]["observed_at"] == evidence["sale_quote"]["observed_at"] == AT
    assert evidence["capacity"]["at"] == evidence["reserves"]["at"] == AT
    assert evidence["role_fingerprint"] == ctx.planning.future_budget.role_fingerprint
    proofs = dict(returning["range_evidence"])
    assert proofs["empty_range"]["source"] == "declared empty"
    assert proofs["reference_load"]["source"] == "declared reference"
    assert all(proof["at"] == AT and proof["origin"] == "user" for proof in proofs.values())
    assert circuit["minimum_standard_jumps"] is None
    assert all(leg["minimum_standard_jumps"] is leg["cargo_load"] is None for leg in circuit["legs"])
    assert circuit["closing_load"] is circuit["duration_seconds"] is circuit["merits"] is None
    assert result["selected_key"] is result["loadout_ref"] is None


@pytest.mark.parametrize(
    "field,unit,reason",
    [
        ("empty_range", "LY", "declared_range_unit_unavailable"),
        ("loaded_range", "km", "declared_range_unit_unavailable"),
        ("reference_load", "kg", "declared_reference_unit_unavailable"),
    ],
)
def test_codec_admits_units_but_only_the_declared_model_refuses_them(conn, settings, field, unit, reason):
    fixture(conn)
    value = 50 if field == "reference_load" else 30.0
    ctx = received_context(conn, settings, fields=((field, ship_roles.EvidenceValue(value, "user", unit, AT, "raw")),))
    assert ctx.status == "received"
    result = run(conn, ctx)
    assert result["proposals"][0]["quantity"] == 30
    outward, returning = models(result)
    assert reason in outward["reasons"] and outward["status"] == "unavailable"
    assert dict(outward["range_evidence"])[field]["unit"] == unit
    assert returning["status"] == ("conditional" if field == "empty_range" else "unavailable")


def test_real_editor_unspecified_range_units_are_qualified_without_rewriting_them(conn, settings):
    fixture(conn)
    fields = tuple(
        (name, ship_roles.EvidenceValue(value, "user", None, AT, "editor"))
        for name, value in (("empty_range", 10.5), ("loaded_range", 30.5), ("reference_load", 50))
    )
    result = run(conn, received_context(conn, settings, fields=fields))
    outward, returning = models(result)
    assert outward["range_ly"] == 10.5 and outward["estimated_jumps"] == 12
    assert returning["range_ly"] == 30.5 and returning["estimated_jumps"] == 4
    assert all(proof["unit"] is None for _name, proof in returning["range_evidence"])


@pytest.mark.parametrize("reference,expected", [(50, "conditional"), (200, "conditional"), (500, "unavailable")])
def test_reference_capacity_is_local_to_needed_models_and_does_not_change_the_role_or_lot(
    conn, settings, reference, expected
):
    fixture(conn)
    fields = (("reference_load", ship_roles.EvidenceValue(reference, "user", "t", AT, "raw reference")),)
    ctx = received_context(conn, settings, reserves=0, fields=fields)
    assert ctx.status == "received"
    result = run(conn, ctx)
    outward, returning = models(result)
    assert outward["status"] == "conditional" and outward["range_basis"] == "empty_declared"
    assert returning["status"] == expected
    if expected == "unavailable":
        assert returning["reasons"] == ("declared_reference_exceeds_capacity",)
        assert returning["estimated_jumps"] is None
    assert result["proposals"][0]["quantity"] == 30
    assert dict(returning["range_evidence"])["reference_load"]["value"] == reference


def test_unknown_stock_stays_unknown_while_wider_return_bounds_receive_capacity(conn, settings):
    fixture(conn, stock=None)
    fields = (("reference_load", ship_roles.EvidenceValue(200, "user", "t", AT, "capacity reference")),)
    result = run(conn, received_context(conn, settings, fields=fields))
    assert result["proposals"][0]["quantity"] is None
    outward, returning = models(result)
    assert outward["status"] == returning["status"] == "conditional"
    assert (returning["cargo_lower"], returning["cargo_upper"]) == (0, 200)
    assert returning["bounds_basis"] == "capacity_upper_with_unknown_purchase"
    assert returning["bounds_evidence"]["planned_quantity"] is None
    assert returning["range_ly"] == 10 and returning["estimated_jumps"] == 12


def test_unknown_origin_range_is_not_promoted_by_its_numeric_value(conn, settings):
    fixture(conn)
    received_context(conn, settings)
    snapshot = ship_role_reader.load(conn, settings, RULES, NOW)
    received = snapshot.context("rare_goods")
    # Unknown is a resolved-field origin, never a permitted user override.
    proof = ship_roles.EvidenceValue(10, "unknown", "ly", AT, "unqualified")
    ship_roles._field("empty_range", proof)
    role = replace(
        received.role,
        fields=tuple((name, proof if name == "empty_range" else value) for name, value in received.role.fields),
    )
    projected = replace(
        snapshot,
        contexts=tuple(replace(item, role=role) if item is received else item for item in snapshot.contexts),
    )
    result = run(conn, rare_role_context.from_snapshot(projected))
    outward, returning = models(result)
    assert outward["status"] == "unavailable" and outward["reasons"] == ("declared_range_unknown",)
    assert returning["status"] == "conditional"
    assert dict(outward["range_evidence"])["empty_range"]["value"] == 10


def test_free_source_label_and_unknown_capacity_do_not_become_a_rejected_budget(conn, settings):
    fixture(conn)
    fields = (("capacity", ship_roles.EvidenceValue(None, "user", "t", AT, "rejected_budget_evidence")),)
    ctx = received_context(conn, settings, fields=fields)
    assert ctx.planning.future_budget.rejected_budget_evidence == ()
    result = run(conn, ctx)
    outward, returning = models(result)
    assert outward["status"] == "conditional" and (outward["cargo_lower"], outward["cargo_upper"]) == (0, 20)
    assert returning["status"] == "unavailable" and returning["cargo_upper"] is None
    assert outward["bounds_evidence"]["capacity"]["source"] == "rejected_budget_evidence"
