# SPDX-License-Identifier: GPL-3.0-or-later
"""Two admitted rare origins share one hold without forcing a worse tour."""

from copy import deepcopy
from dataclasses import replace
from itertools import product

import pytest

from emerit import i18n, rare_circuit_present, rare_ship_plan
from emerit import rare_circuits as core
from tests.test_rare_ship_plan import AT, CANDIDATE, NOW, RULES, selected
from tests.test_rare_two_origin_basket import context, row
from tests.test_rare_two_origin_basket_reader import sample


def allocate(a, b):
    return core.allocate_two_origin_basket((a,), (b,), demand_limits_sale=False)


@pytest.mark.parametrize("future", [False, True])
def test_two_origins_share_hold_preserve_proofs_and_recalculate_both_orders(future):
    ctx = context(future=future, capacity=70, reserves=20)
    a = row("rare_a", 30, origin=2, ctx=ctx, ask=100, bid=200)
    b = row("rare_b", 40, origin=3, ctx=ctx, ask=100, bid=1100)
    before = deepcopy((a, b))
    assert core.two_origin_basket((a,), (b,), demand_limits_sale=False) == (None, ("tour_budget_exceeded",))
    tour, issues = allocate(a, b)
    assert issues == () and tour.quantity_total == tour.budget_limit == 50
    assert [stop.quantity_total for stop in tour.stops] == [10, 40]
    assert tour.commercial.profit_credits == 41_000
    assert tour.allocation.objective == "known_two_origin_gross_trading_profit"
    assert [(lot.commodity, lot.maximum_quantity, lot.planned_quantity) for lot in tour.allocation.lots] == [
        ("rare_a", 30, 10),
        ("rare_b", 40, 40),
    ]
    assert tour.stops[0].lines[0].evidence is a.evidence
    assert tour.stops[1].lines[0].limits is b.limits
    assert (a, b) == before
    assert [[leg.cargo_load for leg in order.legs] for order in tour.orders] == (
        [[None, None, None], [None, None, None]] if future else [[20, 30, 70], [20, 60, 70]]
    )
    if future:
        assert [
            [leg.declared_geometry.bounds_evidence.planned_quantity for leg in order.legs] for order in tour.orders
        ] == [[0, 10, 50], [0, 40, 50]]
    assert tour.merits is tour.merits_per_hour is tour.duration_seconds is None
    assert allocate(b, a) == (tour, ())


@pytest.mark.parametrize("equal", [False, True])
def test_single_lot_equal_or_better_never_becomes_an_unnecessary_tour(equal):
    ctx = context(capacity=70, reserves=20)
    a = row("rare_a", 50, origin=2, ctx=ctx, ask=100, bid=200)
    b = row("rare_b", 40, origin=3, ctx=ctx, ask=100, bid=200 if equal else 101)
    assert allocate(a, b) == (None, ("allocation_single_lot_optimal",))


@pytest.mark.parametrize("field", ["stock", "price", "date", "rarity"])
def test_unknown_or_noncanonical_proof_does_not_produce_a_tour(field):
    ctx = context(capacity=70, reserves=20)
    a, b = row("rare_a", 30, origin=2, ctx=ctx), row("rare_b", 40, origin=3, ctx=ctx)
    if field == "stock":
        a = replace(a, limits=replace(a.limits, observed_stock=None))
    elif field == "price":
        a = replace(a, evidence=replace(a.evidence, purchase_quote=replace(a.evidence.purchase_quote, price=None)))
    elif field == "date":
        a = replace(
            a, evidence=replace(a.evidence, purchase_quote=replace(a.evidence.purchase_quote, observed_at=None))
        )
    else:
        a = replace(a, evidence=replace(a.evidence, rarity=replace(a.evidence.rarity, status="unknown")))
    assert allocate(a, b)[0] is None


def test_integer_allocations_match_unrestricted_optimum_without_extra_stop():
    for qa, qb, ma, mb, budget in product(range(1, 5), range(1, 5), (1, 3), (1, 3), range(1, 6)):
        ctx = context(capacity=budget, reserves=0)
        a = row("rare_a", qa, origin=2, ctx=ctx, ask=100, bid=100 + ma)
        b = row("rare_b", qb, origin=3, ctx=ctx, ask=100, bid=100 + mb)
        result, _ = allocate(a, b)
        maxima = (a.quantity, b.quantity)
        best = max(
            (x * ma + y * mb, -(int(x > 0) + int(y > 0)), x, y)
            for x in range(maxima[0] + 1)
            for y in range(maxima[1] + 1)
            if x + y <= budget
        )
        should_offer = sum(maxima) > budget and best[2] > 0 and best[3] > 0
        assert (result is not None) == should_offer
        if result is not None:
            assert result.commercial.profit_credits == best[0]
            assert [stop.quantity_total for stop in result.stops] == list(best[2:])


def test_real_reader_recovers_one_adjusted_tour_and_keeps_singles(conn):
    sample(conn, stock=4)
    result = rare_ship_plan.load(
        conn,
        RULES,
        now=NOW,
        system_address=1,
        candidate=CANDIDATE,
        selected=selected(
            capacity=26, is_current=True, cargo_qualified=True, free_capacity=6, cargo_count=20, cargo_at=AT
        ),
    )
    tours = [item["tour"] for item in result["proposals"] if "tour" in item]
    assert len(tours) == 1 and tours[0]["quantity_total"] == 6
    assert [stop["quantity_total"] for stop in tours[0]["stops"]] == [4, 2]
    assert len([item for item in result["proposals"] if "circuit" in item]) == 2
    coverage = result["tour_coverage"]
    assert coverage["allocation_recovered_count"] == coverage["allocation_retained_count"] == 1
    assert coverage["assembly_reason_counts"] == {}


def test_real_reader_keeps_single_optimum_and_honest_tour_refusal(conn):
    sample(conn, stock=4)
    result = rare_ship_plan.load(
        conn,
        RULES,
        now=NOW,
        system_address=1,
        candidate=CANDIDATE,
        selected=selected(
            capacity=24, is_current=True, cargo_qualified=True, free_capacity=4, cargo_count=20, cargo_at=AT
        ),
    )
    assert not [item for item in result["proposals"] if "tour" in item]
    singles = [item for item in result["proposals"] if "circuit" in item]
    assert len(singles) == 2
    assert all(item["quantity"] == item["circuit"]["quantity"] == 4 for item in singles)
    assert all(item["profit_credits"] == item["circuit"]["commercial"]["profit_credits"] == 1600 for item in singles)
    assert result["tour_coverage"]["assembly_reason_counts"] == {"tour_budget_exceeded": 1}
    assert "allocation_recovered_count" not in result["tour_coverage"]


@pytest.mark.parametrize(
    "candidate",
    [
        {"pp_activity": "undermining", "controlling_power": "Edmund Mahon"},
        {"pp_activity": None},
    ],
)
def test_ineligible_or_unknown_powerplay_never_reaches_allocation(conn, monkeypatch, candidate):
    sample(conn, stock=4)

    def reject(*args, **kwargs):
        pytest.fail("An unadmitted activity must not reach the allocator")

    monkeypatch.setattr(core, "allocate_two_origin_basket", reject)
    result = rare_ship_plan.load(
        conn,
        RULES,
        now=NOW,
        system_address=1,
        candidate=candidate,
        selected=selected(
            capacity=26, is_current=True, cargo_qualified=True, free_capacity=6, cargo_count=20, cargo_at=AT
        ),
    )
    assert result["status"] in ("ineligible", "unknown") and result["proposals"] == []


@pytest.mark.parametrize("language", ["fr", "en"])
def test_presentation_keeps_two_allocated_purchases_at_top_and_identity(language):
    ctx = context(capacity=70, reserves=20)
    a = row("rare_a", 30, origin=2, ctx=ctx, ask=100, bid=200)
    b = row("rare_b", 40, origin=3, ctx=ctx, ask=100, bid=1100)
    tour, issues = allocate(a, b)
    assert issues == ()
    previous = i18n.current()
    try:
        i18n.install(language)
        packet = tour.packet()
        presented = rare_circuit_present.present({"tour": packet})
        assert presented.details[0] == ("Achats prévus :" if language == "fr" else "Planned purchases:")
        assert "A1" in presented.details[1] and "rare_a" in presented.details[1] and "10 t" in presented.details[1]
        assert "A2" in presented.details[2] and "rare_b" in presented.details[2] and "40 t" in presented.details[2]
        assert all(key in presented.groups[0] for key in ("rare_a", "rare_b"))
        reversed_order = rare_circuit_present.present({"tour": packet}, order_index=1)
        assert (
            "A2" in reversed_order.details[1]
            and "rare_b" in reversed_order.details[1]
            and "40 t" in reversed_order.details[1]
        )
        assert (
            "A1" in reversed_order.details[2]
            and "rare_a" in reversed_order.details[2]
            and "10 t" in reversed_order.details[2]
        )
        assert reversed_order.groups[0].index("rare_b") < reversed_order.groups[0].index("rare_a")
        assert reversed_order.common_identity == presented.common_identity
        changed = deepcopy(packet)
        changed["allocation"]["lots"][0]["maximum_quantity"] += 1
        for index in (0, 1):
            old = rare_circuit_present.present({"tour": packet}, order_index=index)
            revised = rare_circuit_present.present({"tour": changed}, order_index=index)
            assert old.identity != revised.identity
    finally:
        i18n.install(previous)


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("invalid", [None, 0, True, -1])
def test_malformed_purchase_is_excluded_and_aggregates_unconfirmed(language, invalid):
    ctx = context(capacity=70, reserves=20)
    a = row("rare_a", 30, origin=2, ctx=ctx, ask=100, bid=200)
    b = row("rare_b", 40, origin=3, ctx=ctx, ask=100, bid=1100)
    tour, issues = allocate(a, b)
    assert issues == ()
    packet = tour.packet()
    packet["stops"][0]["lines"][0]["quantity"] = invalid
    previous = i18n.current()
    try:
        i18n.install(language)
        presented = rare_circuit_present.present({"tour": packet})
        assert "rare_a" not in presented.groups[0] and "rare_b" in presented.groups[0]
        assert ("incomplète" if language == "fr" else "Incomplete") in presented.groups[0]
        assert "41" not in presented.groups[0] and "50 t" not in presented.groups[0]
        assert ("incomplète" if language == "fr" else "Incomplete") in presented.details[1]
        assert not any(
            "Budget commun du panier" in line or "Shared basket budget" in line for line in presented.details
        )
    finally:
        i18n.install(previous)
