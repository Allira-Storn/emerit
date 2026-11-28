# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded same-port allocations preserve the received evidence and old paths."""

from copy import deepcopy
from dataclasses import replace
from itertools import product

import pytest

from emerit import i18n, rare_circuit_present, rare_ship_plan
from emerit import rare_circuits as core
from emerit.records import MarketItem
from emerit.storage import repo
from tests.test_rare_role_reader import context as role_context
from tests.test_rare_same_port_basket import basket, context, single
from tests.test_rare_same_port_basket_reader import AT, NOW, RULES, baskets, run, sample, selected, station


def allocate(*rows, demand_limits_sale=False):
    return core.allocate_many_lot_basket(tuple(rows), demand_limits_sale=demand_limits_sale)


@pytest.mark.parametrize("future", [False, True])
def test_received_cohort_maximizes_gross_profit_and_retains_omitted_evidence(future):
    ctx = context(capacity=70, reserves=20, future=future)
    a = single("rare_a", 30, ctx=ctx, ask=100, bid=200)
    b = single("rare_b", 40, ctx=ctx, ask=100, bid=1100)
    c = single("rare_c", 20, ctx=ctx, ask=100, bid=400)
    originals = deepcopy((a, b, c))
    assert basket(a, b, c) == (None, ("basket_budget_exceeded",))
    planned, reasons = allocate(a, b, c)
    assert reasons == () and planned.quantity_total == planned.budget_limit == 50
    assert [(line.commodity, line.quantity) for line in planned.lines] == [("rare_b", 40), ("rare_c", 10)]
    assert planned.commercial.profit_credits == 43_000
    assert planned.allocation.objective == "known_received_cohort_gross_trading_profit"
    omitted = planned.allocation.lots[0]
    assert (omitted.commodity, omitted.maximum_quantity, omitted.planned_quantity) == ("rare_a", 30, 0)
    assert omitted.omission_reasons == ("capacity_allocation",)
    assert omitted.evidence is a.evidence and omitted.limits is a.limits
    assert (a, b, c) == originals
    assert planned.duration_seconds is planned.merits is planned.merits_per_hour is None
    if future:
        assert planned.legs[1].declared_geometry.bounds_evidence.planned_quantity == 50
    else:
        assert [leg.cargo_load for leg in planned.legs] == [20, 70]


def test_known_zero_and_nonpositive_margins_are_distinct_from_capacity_omissions():
    ctx = context(capacity=70, reserves=20)
    rows = (
        single("rare_a", 30, ctx=ctx, ask=100, bid=50, demand_limits_sale=True),
        single("rare_b", 40, ctx=ctx, ask=100, bid=1100, demand_limits_sale=True),
        single("rare_c", 20, ctx=ctx, ask=100, bid=400, demand_limits_sale=True),
        single("rare_d", 0, ctx=ctx, ask=100, bid=200, demand_limits_sale=True),
        single("rare_e", 10, ctx=ctx, ask=100, bid=200, demand=0, demand_limits_sale=True),
        single("rare_f", 10, ctx=ctx, ask=100, bid=100, demand_limits_sale=True),
    )
    planned, reasons = allocate(*rows, demand_limits_sale=True)
    assert reasons == () and planned.commercial.profit_credits == 43_000
    omissions = {lot.commodity: lot.omission_reasons for lot in planned.allocation.lots}
    assert omissions == {
        "rare_a": ("negative_margin",),
        "rare_b": (),
        "rare_c": (),
        "rare_d": ("stock_zero",),
        "rare_e": ("demand_zero",),
        "rare_f": ("zero_margin",),
    }
    assert planned.omitted_zero_keys == ("rare_d", "rare_e")
    assert [line.commodity for line in planned.lines] == ["rare_b", "rare_c"]


def test_known_zero_price_is_a_value_and_a_single_lot_optimum_is_not_repackaged():
    ctx = context(capacity=70, reserves=20)
    a = single("rare_a", 30, ctx=ctx, ask=100, bid=0)
    b = single("rare_b", 60, ctx=ctx, ask=0, bid=1000)
    c = single("rare_c", 20, ctx=ctx, ask=100, bid=400)
    assert b.quantity == 50 and b.commercial.profit_credits == 50_000
    assert allocate(a, b, c) == (None, ("allocation_single_lot_optimal",))


@pytest.mark.parametrize("kind", ["stock", "demand", "price", "date"])
def test_unknown_required_input_never_becomes_an_omission_or_zero(kind):
    ctx = context(capacity=70, reserves=20)
    rows = [
        single("rare_a", 30, ctx=ctx, demand_limits_sale=True),
        single("rare_b", 40, ctx=ctx, demand_limits_sale=True),
    ]
    if kind == "stock":
        extra = single("rare_c", None, ctx=ctx, demand_limits_sale=True)
    elif kind == "demand":
        extra = single("rare_c", 10, ctx=ctx, demand=None, demand_limits_sale=True)
    elif kind == "price":
        extra = single("rare_c", 10, ctx=ctx, bid=None, demand_limits_sale=True)
    else:
        original = single("rare_c", 10, ctx=ctx, demand_limits_sale=True)
        quote = replace(original.evidence.sale_quote, observed_at=None)
        extra = core.plan_two_port(
            ctx,
            original.buy_port,
            original.base,
            original.evidence.purchase_quote,
            quote,
            original.evidence.rarity,
            demand_limits_sale=True,
        )
    assert allocate(*rows, extra, demand_limits_sale=True) == (None, ("allocation_input_unknown",))


def test_conflicts_and_software_bound_are_refused_without_partial_selection():
    ctx = context(capacity=10, reserves=0)
    rows = tuple(single(f"rare_{index:02}", 1, ctx=ctx) for index in range(17))
    assert core.MAX_SAME_PORT_ALLOCATION_LOTS == rare_ship_plan.MAX_COMMODITIES == 16
    planned, reasons = allocate(*rows[:16])
    assert reasons == () and planned.quantity_total == 10 and len(planned.allocation.lots) == 16
    assert allocate(*rows) == (None, ("allocation_scope_exceeded",))
    assert allocate(*(rows[:16] + (rows[0],))) == (None, ("allocation_scope_exceeded",))
    conflict = replace(rows[0], quantity=2)
    assert allocate(*rows[:3], conflict) == (None, ("basket_line_conflict",))


def test_small_integer_cohorts_match_exhaustive_optimum_and_deterministic_ties():
    for budget, quantities, margins in product(
        range(2, 6), product(range(1, 4), repeat=3), product((-1, 1, 3), repeat=3)
    ):
        ctx = context(capacity=budget, reserves=0)
        rows = tuple(
            single(f"rare_{index}", quantity, ctx=ctx, ask=100, bid=100 + margin)
            for index, (quantity, margin) in enumerate(zip(quantities, margins, strict=True))
        )
        planned, _ = allocate(*rows)
        maxima = [row.quantity for row in rows]
        optimal = max(
            (sum(q * m for q, m in zip(choice, margins, strict=True)), *choice)
            for choice in product(*(range(value + 1) for value in maxima))
            if sum(choice) <= budget
        )
        chosen = optimal[1:]
        should_offer = sum(maxima) > budget and sum(q > 0 for q in chosen) >= 2
        assert (planned is not None) == should_offer
        if should_offer:
            assert planned.commercial.profit_credits == optimal[0]
            assert tuple(lot.planned_quantity for lot in planned.allocation.lots) == chosen
            reverse, _ = allocate(*reversed(rows))
            assert reverse == planned


def test_reader_recovers_three_lot_cohort_and_preserves_unknown_coverage(conn, settings):
    sample(conn, {"rare_a": 30, "rare_b": 40, "rare_c": 20}, bids={"rare_a": 200, "rare_b": 1100, "rare_c": 400})
    result = run(conn, ctx=role_context(conn, settings, capacity=70, reserves=20))
    planned = baskets(result)[0]
    assert [(line["commodity"], line["quantity"]) for line in planned["lines"]] == [("rare_b", 40), ("rare_c", 10)]
    assert result["basket_coverage"]["allocation_recovered_count"] == 1
    assert len([item for item in result["proposals"] if "circuit" in item]) == 3


def test_reader_keeps_unknown_lot_visible_and_does_not_adjust(conn, settings):
    sample(conn, {"rare_a": 30, "rare_b": 40, "rare_c": None})
    result = run(conn, ctx=role_context(conn, settings, capacity=70, reserves=20))
    assert baskets(result) == []
    assert result["basket_coverage"]["assembly_reason_counts"] == {"allocation_input_unknown": 1}
    assert result["coverage"]["stock_unknown_count"] == 1


@pytest.mark.parametrize("more_buyers", [False, True])
def test_reader_proves_single_lot_optimum_and_reports_top_five_retention(conn, settings, more_buyers):
    sample(conn, {"rare_a": 30, "rare_b": 60, "rare_c": 20}, bids={"rare_a": 200, "rare_b": 1100, "rare_c": 400})
    if more_buyers:
        for index in range(5):
            market = 20 + index
            station(conn, market, 1, "Target")
            repo.upsert_market(conn, market, "Target", f"Port {market}", False, AT, "synthetic")
            repo.record_market_observations(
                conn, market, AT, None, "synthetic", [MarketItem("rare_b", 2000 + index, 0, 100, 0)], None
            )
    result = run(conn, ctx=role_context(conn, settings, capacity=70, reserves=20))
    counts = result["basket_coverage"]
    assert counts["assembly_reason_counts"] == {"allocation_single_lot_optimal": 1}
    assert counts["allocation_single_optimum_count"] == 1
    assert counts["allocation_single_retained_count"] == (0 if more_buyers else 1)
    matching = [
        item
        for item in result["proposals"]
        if item.get("origin_market_id") == 11 and item.get("sale_market_id") == 10 and item.get("commodity") == "rare_b"
    ]
    if more_buyers:
        assert not matching and len(result["proposals"]) == 5
    else:
        assert len(matching) == 1 and matching[0]["quantity"] == 50 and matching[0]["profit_credits"] == 50_000
    text = " ".join(rare_circuit_present.coverage_lines(result, returned=len(result["proposals"])))
    assert f"{0 if more_buyers else 1} dans la sélection" in text


def test_missing_single_proposal_never_becomes_a_claimed_single_optimum(conn, settings, monkeypatch):
    sample(conn, {"rare_a": 30, "rare_b": 60, "rare_c": 20}, bids={"rare_a": 200, "rare_b": 1100, "rare_c": 400})
    monkeypatch.setattr(rare_ship_plan, "_cohort_single_optimum", lambda *args: None)
    result = run(conn, ctx=role_context(conn, settings, capacity=70, reserves=20))
    assert result["basket_coverage"]["assembly_reason_counts"] == {"basket_budget_exceeded": 1}
    assert "allocation_single_optimum_count" not in result["basket_coverage"]


def test_undated_buyer_is_not_misrepresented_as_exhaustively_compared(conn, settings):
    sample(conn, {"rare_a": 30, "rare_b": 40, "rare_c": 20, "rare_d": 10})
    conn.execute("UPDATE market_observations SET observed_at='not-a-date' WHERE market_id=10 AND commodity='rare_a'")
    result = run(conn, ctx=role_context(conn, settings, capacity=70, reserves=20))
    planned = baskets(result)[0]
    assert [lot["commodity"] for lot in planned["allocation"]["lots"]] == ["rare_b", "rare_c", "rare_d"]
    presented = rare_circuit_present.present({"basket": planned})
    assert any(
        "offres datées admises" in line and "d'autres offres peuvent manquer" in line for line in presented.details
    )


@pytest.mark.parametrize("future", [False, True])
@pytest.mark.parametrize(
    ("candidate", "expected"),
    [
        ({"pp_activity": "undermining", "controlling_power": "Edmund Mahon"}, "ineligible"),
        ({"pp_activity": None}, "unknown"),
    ],
)
def test_reader_never_allocates_a_cohort_before_powerplay_eligibility(
    conn, settings, monkeypatch, future, candidate, expected
):
    sample(conn, {"rare_a": 30, "rare_b": 40, "rare_c": 20})
    ctx = role_context(conn, settings, capacity=70, reserves=20) if future else None
    arguments = (
        {"planning_context": ctx.planning, "source_dataset_id": ctx.source_dataset_id}
        if ctx
        else {
            "selected": selected(
                capacity=70, is_current=True, cargo_qualified=True, free_capacity=50, cargo_count=20, cargo_at=AT
            )
        }
    )

    def reject_unexpected_allocation(*args, **kwargs):
        pytest.fail("An unadmitted rare activity must not reach cohort allocation")

    monkeypatch.setattr(core, "allocate_many_lot_basket", reject_unexpected_allocation)
    result = rare_ship_plan.load(conn, RULES, now=NOW, system_address=1, candidate=candidate, **arguments)
    assert result["status"] == expected and result["proposals"] == []
    assert "basket_coverage" not in result


@pytest.mark.parametrize("language", ["fr", "en"])
def test_compact_summary_counts_only_planned_purchases_and_details_omissions(language):
    ctx = context(capacity=4, reserves=0)
    rows = tuple(single(f"rare_{index}", 1, ctx=ctx) for index in range(5))
    planned, reasons = allocate(*rows)
    assert reasons == () and len(planned.lines) == 4
    previous = i18n.current()
    try:
        i18n.install(language)
        presented = rare_circuit_present.present({"basket": planned.packet()})
        summary = presented.groups[0]
        assert presented.details[:5] == (
            ("Achats prévus :" if language == "fr" else "Planned purchases:"),
            *(f"rare_{index}{' : ' if language == 'fr' else ': '}1 t" for index in range(4)),
        )
        for index in range(3):
            assert f"rare_{index}" in summary
        assert "rare_3" not in summary and "rare_4" not in summary
        assert (
            "+ 1 autre achat prévu dans le détail" if language == "fr" else "+ 1 more planned purchase in details"
        ) in summary
        assert any(
            "rare_4" in line and ("soute affectée" if language == "fr" else "capacity allocated") in line
            for line in presented.details
        )
        changed = planned.packet()
        changed["allocation"]["lots"][4]["evidence"]["sale_quote"]["source"] = "changed-synthetic-source"
        assert rare_circuit_present.present({"basket": changed}).identity != presented.identity
        changed = planned.packet()
        changed["allocation"]["lots"][4]["evidence"]["rarity"]["sha256s"] = ("changed-synthetic-hash",)
        assert rare_circuit_present.present({"basket": changed}).identity != presented.identity
        changed = planned.packet()
        changed["allocation"]["lots"][4]["limits"]["observed_stock"] = 99
        assert rare_circuit_present.present({"basket": changed}).identity != presented.identity
    finally:
        i18n.install(previous)


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("invalid", [None, 0, True, -1])
def test_purchase_list_at_bound_excludes_and_qualifies_invalid_quantities(language, invalid):
    ctx = context(capacity=31, reserves=0)
    rows = tuple(single(f"rare_{index:02}", 2, ctx=ctx) for index in range(16))
    planned, reasons = allocate(*rows)
    assert reasons == () and len(planned.lines) == 16
    packet = planned.packet()
    # A malformed projection must not become an admitted planned purchase.
    packet["lines"][0]["quantity"] = invalid
    previous = i18n.current()
    try:
        i18n.install(language)
        presented = rare_circuit_present.present({"basket": packet})
        details = presented.details
        assert details[0] == ("Achats prévus :" if language == "fr" else "Planned purchases:")
        assert ("incomplète" if language == "fr" else "Incomplete") in details[1]
        assert all(f"rare_{index:02}" in details[index + 1] for index in range(1, 16))
        assert "rare_00" not in " ".join(details[:17])
        summary = presented.groups[0]
        assert "rare_00" not in summary
        assert ("+ 12 autres achats" if language == "fr" else "+ 12 more planned purchases") in summary
        assert ("incomplète" if language == "fr" else "Incomplete") in summary
        assert "31 t" not in summary and "Cr" not in summary
        assert not any("Budget commun du panier" in line or "Shared basket budget" in line for line in details)
    finally:
        i18n.install(previous)


def test_purchase_list_includes_all_sixteen_admitted_lots():
    ctx = context(capacity=31, reserves=0)
    rows = tuple(single(f"rare_{index:02}", 2, ctx=ctx) for index in range(16))
    planned, reasons = allocate(*rows)
    assert reasons == () and len(planned.lines) == 16
    details = rare_circuit_present.present({"basket": planned.packet()}).details
    assert all(f"rare_{index:02}" in details[index + 1] for index in range(16))
