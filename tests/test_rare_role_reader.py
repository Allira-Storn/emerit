# SPDX-License-Identifier: GPL-3.0-or-later
"""Both rare sources use the same dated, bounded P0 market reader."""

from dataclasses import replace

import pytest

from emerit import rare_role_context, rare_ship_plan, ship_role_reader, ship_roles
from tests.test_rare_ship_plan import AT, CANDIDATE, NOW, RULES, capture, fixture, station


def document(capacity=200, reserves=20):
    role = ship_roles.RoleConfig(
        "long_range_cargo",
        "custom",
        overrides=(
            ("capacity", ship_roles.EvidenceValue(capacity, "user", "t", AT, "declared")),
            ("reserves", ship_roles.EvidenceValue(reserves, "user", "t", AT, "declared")),
            ("pad", ship_roles.EvidenceValue("M", "user", source="declared")),
            ("loaded_range", ship_roles.EvidenceValue(30.0, "user", "ly", AT, "declared")),
            ("reference_load", ship_roles.EvidenceValue(200, "user", "t", AT, "declared")),
        ),
    )
    original = ship_roles.convert_legacy()
    return replace(original, roles=tuple(role if item.role == role.role else item for item in original.roles))


def context(conn, settings, capacity=200, reserves=20):
    from emerit.storage import repo

    repo.set_meta(conn, ship_role_reader.META_KEY, ship_roles.dump_roles(document(capacity, reserves)))
    return rare_role_context.from_snapshot(ship_role_reader.load(conn, settings, RULES, NOW))


def run(conn, ctx):
    return rare_ship_plan.load(
        conn,
        RULES,
        now=NOW,
        system_address=1,
        candidate=CANDIDATE,
        planning_context=ctx.planning,
        source_dataset_id=ctx.source_dataset_id,
    )


def test_custom_future_has_no_native_uuid_requirement_or_fake_selection(conn, settings):
    fixture(conn)
    conn.execute("DELETE FROM meta WHERE key='fleet:dataset_id'")
    ctx = context(conn, settings)
    result = run(conn, ctx)
    circuit = result["proposals"][0]["circuit"]
    assert result["selected_key"] is None and result["loadout_ref"] is None
    assert circuit["quantity"] == 30 and circuit["limits"]["future_purchase_budget"] == 180
    assert circuit["source_context"]["reference_maximum_range"] is None
    assert circuit["minimum_standard_jumps"] is None
    proof = dict(circuit["source_context"]["future_budget"]["role_fields"])
    assert proof["loaded_range"]["value"] == 30 and proof["loaded_range"]["origin"] == "user"
    assert circuit["evidence"]["rarity"]["relation"] == "at_or_before"


@pytest.mark.parametrize("reserves,expected", [(None, None), (0, 30), (200, 0), (201, None)])
def test_reader_keeps_unknown_zero_and_invalid_reserves_distinct(conn, settings, reserves, expected):
    fixture(conn)
    result = run(conn, context(conn, settings, reserves=reserves))
    if reserves == 201:
        assert result["status"] == "unavailable" and result["reasons"] == ["future_budget_invalid"]
    else:
        assert result["proposals"][0]["quantity"] == expected
        assert result["proposals"][0]["quantity"] == result["proposals"][0]["circuit"]["quantity"]


@pytest.mark.parametrize("market", [10, 11])
def test_same_reader_retains_both_port_exclusions_and_qualified_closure(conn, settings, market):
    from emerit import market_selection

    fixture(conn)
    ctx = context(conn, settings)
    conn.execute("UPDATE stations SET status='UnderRepairs',status_at=? WHERE market_id=?", (AT, market))
    assert run(conn, ctx)["proposals"] == []
    conn.execute("UPDATE stations SET status=NULL,status_at=NULL WHERE market_id=?", (market,))
    selection = market_selection.Snapshot({1 if market == 10 else 2: frozenset({market})}, revision=1)
    result = rare_ship_plan.load(
        conn,
        RULES,
        now=NOW,
        system_address=1,
        candidate=CANDIDATE,
        planning_context=ctx.planning,
        selection=selection,
    )
    assert result["proposals"] == []


def test_top_five_order_uses_same_future_budget_as_the_circuit(conn, settings):
    from emerit.records import MarketItem
    from emerit.storage import repo

    fixture(conn, stock=1, bid=1100)
    # With U=1, the low-stock high-margin offer beats six high-stock small margins.
    for offset in range(6):
        commodity, market, address = f"rare{offset}", 20 + offset, 3 + offset
        repo.upsert_system(conn, address, f"Origin{offset}", 120 + offset, 0, 0, AT)
        station(conn, market, address, f"Origin{offset}")
        capture(conn, market, f"Origin{offset}", stock=100, commodity=commodity)
        repo.record_market_observations(conn, 10, AT, None, "synthetic", [MarketItem(commodity, 200, 0, 100, 0)], None)
    result = run(conn, context(conn, settings, capacity=100, reserves=99))
    assert len(result["proposals"]) == 5 and result["coverage"]["proposal_count"] == 7
    assert result["proposals"][0]["commodity"] == "syntheticrare"
    assert all(item["quantity"] == item["circuit"]["quantity"] == 1 for item in result["proposals"])
    assert all(
        item["profit_credits"] == item["circuit"]["commercial"]["profit_credits"] for item in result["proposals"]
    )


def test_absent_invalid_and_missing_native_role_do_not_become_session(conn, settings):
    from emerit.storage import repo

    absent = rare_role_context.from_snapshot(ship_role_reader.load(conn, settings, RULES, NOW))
    assert absent.status == "unavailable" and absent.planning.source_kind == "role"
    repo.set_meta(conn, ship_role_reader.META_KEY, "{bad")
    invalid = rare_role_context.from_snapshot(ship_role_reader.load(conn, settings, RULES, NOW))
    assert "role_document_unavailable" in invalid.reasons and invalid.planning.selection_key is None
    original = document()
    native = ship_roles.RoleConfig("long_range_cargo", "follow_latest", ("missing", "owner", 1, "save"))
    native_doc = replace(original, roles=tuple(native if role.role == native.role else role for role in original.roles))
    repo.set_meta(conn, ship_role_reader.META_KEY, ship_roles.dump_roles(native_doc))
    refused = rare_role_context.from_snapshot(ship_role_reader.load(conn, settings, RULES, NOW))
    assert refused.status == "unavailable" and "configuration_unavailable" in refused.reasons


def test_public_session_adapter_is_not_shadowed_by_the_new_keyword():
    from tests.test_rare_ship_plan import selected

    assert rare_ship_plan.planning_context(selected()).scenario == "empty_hold_assumption"


def test_zero_capacity_with_excess_reserves_is_an_invalid_budget_not_a_clamped_hold(conn, settings):
    fixture(conn)
    result = run(conn, context(conn, settings, capacity=0, reserves=1))
    assert result["status"] == "unavailable" and result["reasons"] == ["future_budget_invalid"]


def test_automatic_legacy_capacity_does_not_supply_an_unreceived_reserve(conn, settings):
    from emerit.storage import repo

    fixture(conn)
    repo.set_meta(conn, ship_role_reader.META_KEY, ship_roles.dump_roles(ship_roles.convert_legacy()))
    snapshot = ship_role_reader.load(conn, settings, RULES, NOW)
    ctx = rare_role_context.from_snapshot(snapshot)
    assert ctx.planning.selection_key is None and ctx.planning.future_budget.mode == "automatic"
    assert ctx.planning.future_budget.reserves.value is None
    assert all(item["quantity"] is None for item in run(conn, ctx)["proposals"])


@pytest.mark.parametrize("field", ["capacity", "reserves"])
@pytest.mark.parametrize("value", [None, 0, 20])
def test_noncanonical_cargo_units_are_refused_without_rewriting_original_evidence(conn, settings, field, value):
    from emerit.storage import repo

    original = document()
    rare = next(role for role in original.roles if role.role == "long_range_cargo")
    changed = replace(
        rare,
        overrides=tuple(
            (name, replace(proof, value=value, unit="kg")) if name == field else (name, proof)
            for name, proof in rare.overrides
        ),
    )
    source = replace(original, roles=tuple(changed if role.role == rare.role else role for role in original.roles))
    raw = ship_roles.dump_roles(source)
    assert ship_roles.parse_roles(raw).status == "valid"
    repo.set_meta(conn, ship_role_reader.META_KEY, raw)
    received = rare_role_context.from_snapshot(ship_role_reader.load(conn, settings, RULES, NOW))
    assert received.status == "unavailable" and "rare_budget_evidence_unavailable" in received.reasons
    budget = received.planning.future_budget
    assert budget.purchase_budget is None
    admitted = getattr(budget, field)
    assert admitted.value is admitted.unit is admitted.at is None and admitted.reference == ()
    assert admitted.source == "rejected_budget_evidence"
    name, rejected = budget.rejected_budget_evidence[0]
    assert name == field and rejected.value == value and rejected.unit == "kg"
    assert rejected.at == AT and rejected.source == "declared"
    assert received.packet()["future_budget"]["rejected_budget_evidence"][0][1]["unit"] == "kg"


@pytest.mark.parametrize("unit", [None, "t"])
def test_canonical_or_unspecified_capacity_unit_preserves_explicit_zero(conn, settings, unit):
    from emerit.storage import repo

    original = document(capacity=20, reserves=0)
    rare = next(role for role in original.roles if role.role == "long_range_cargo")
    changed = replace(rare, overrides=tuple((name, replace(proof, unit=unit)) for name, proof in rare.overrides))
    source = replace(original, roles=tuple(changed if role.role == rare.role else role for role in original.roles))
    repo.set_meta(conn, ship_role_reader.META_KEY, ship_roles.dump_roles(source))
    received = rare_role_context.from_snapshot(ship_role_reader.load(conn, settings, RULES, NOW))
    assert received.status == "received" and received.planning.future_budget.purchase_budget == 20
    assert received.planning.future_budget.rejected_budget_evidence == ()
