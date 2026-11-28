# SPDX-License-Identifier: GPL-3.0-or-later
"""Automatic same-port allocation never changes the received unit offers."""

from dataclasses import replace

import pytest

from emerit import i18n, rare_circuit_present
from emerit import rare_circuits as core
from tests.test_rare_same_port_basket import basket, context, single


def allocate(a, b, *, demand_limits_sale=False):
    return core.allocate_two_lot_basket((a, b), demand_limits_sale=demand_limits_sale)


@pytest.mark.parametrize("future", [False, True])
def test_two_lots_fill_only_qualified_budget_with_original_proofs(future):
    ctx = context(capacity=70, reserves=20, future=future)
    first, second = single("rare_a", 30, ctx=ctx), single("rare_b", 40, ctx=ctx)
    assert basket(first, second) == (None, ("basket_budget_exceeded",))
    planned, reasons = allocate(first, second)
    assert reasons == () and planned.quantity_total == planned.budget_limit == 50
    assert [(line.commodity, line.quantity) for line in planned.lines] == [("rare_a", 30), ("rare_b", 20)]
    assert planned.commercial == core.Commercial(5_000, 25_000, 20_000)
    assert planned.lines[0].evidence is first.evidence and planned.lines[1].evidence is second.evidence
    assert (first.quantity, second.quantity) == (30, 40)
    assert planned.allocation.objective == "known_pair_gross_trading_profit"
    assert [(item.maximum_quantity, item.planned_quantity) for item in planned.allocation.lots] == [(30, 30), (40, 20)]
    assert planned.duration_seconds is planned.merits is planned.merits_per_hour is None
    if future:
        assert planned.legs[1].declared_geometry.bounds_evidence.planned_quantity == 50
    else:
        assert [leg.cargo_load for leg in planned.legs] == [20, 70]


def test_higher_margin_precedes_alphabetical_commodity():
    ctx = context(capacity=70, reserves=20)
    a = single("rare_a", 30, ctx=ctx, ask=100, bid=200)
    b = single("rare_b", 40, ctx=ctx, ask=100, bid=1100)
    planned, reasons = allocate(a, b)
    assert reasons == () and [line.quantity for line in planned.lines] == [10, 40]
    assert planned.commercial.profit_credits == 41_000


def test_each_small_pair_matches_independent_exhaustive_maximum():
    for budget in range(2, 9):
        ctx = context(capacity=budget, reserves=0)
        for stock_a in range(1, 7):
            for stock_b in range(1, 7):
                for margin_a, margin_b in ((1, 1), (1, 3), (3, 1)):
                    a = single("rare_a", stock_a, ctx=ctx, ask=100, bid=100 + margin_a)
                    b = single("rare_b", stock_b, ctx=ctx, ask=100, bid=100 + margin_b)
                    result, _ = allocate(a, b)
                    expected, expected_a, expected_b = max(
                        (qa * margin_a + qb * margin_b, qa, qb)
                        for qa in range(a.quantity + 1)
                        for qb in range(b.quantity + 1)
                        if qa + qb <= budget
                    )
                    should_offer = a.quantity + b.quantity > budget and expected_a > 0 and expected_b > 0
                    assert (result is not None) == should_offer
                    if not should_offer:
                        continue
                    assert result.commercial.profit_credits == expected
                    assert [line.quantity for line in result.lines] == [expected_a, expected_b]
                    assert sum(line.quantity for line in result.lines) <= budget
                    assert all(line.quantity > 0 for line in result.lines)


@pytest.mark.parametrize("bad", [None, 0])
def test_unknown_or_zero_stock_never_becomes_an_allocated_quantity(bad):
    ctx = context(capacity=70, reserves=20)
    result, _ = allocate(single("rare_a", bad, ctx=ctx), single("rare_b", 40, ctx=ctx))
    assert result is None


def test_unknown_applicable_demand_and_nonpositive_margin_do_not_create_basket():
    ctx = context(capacity=70, reserves=20)
    unknown = single("rare_a", 30, ctx=ctx, demand=None, demand_limits_sale=True)
    known = single("rare_b", 40, ctx=ctx, demand=100, demand_limits_sale=True)
    assert allocate(unknown, known, demand_limits_sale=True)[0] is None
    loss = single("rare_a", 30, ctx=ctx, ask=100, bid=50)
    assert allocate(loss, single("rare_b", 40, ctx=ctx))[0] is None


def test_active_demand_is_a_limit_and_single_lot_optimum_is_not_fabricated():
    ctx = context(capacity=70, reserves=20)
    a = single("rare_a", 30, ctx=ctx, ask=100, bid=200, demand=15, demand_limits_sale=True)
    b = single("rare_b", 40, ctx=ctx, ask=100, bid=1100, demand=100, demand_limits_sale=True)
    planned, _ = allocate(a, b, demand_limits_sale=True)
    assert [line.quantity for line in planned.lines] == [10, 40]
    assert planned.lines[0].limits.observed_demand == 15
    b_full = single("rare_b", 50, ctx=ctx, ask=100, bid=1100)
    assert allocate(single("rare_a", 30, ctx=ctx), b_full) == (None, ("allocation_single_lot_optimal",))


def test_conflicting_or_tampered_evidence_is_refused():
    ctx = context(capacity=70, reserves=20)
    a, b = single("rare_a", 30, ctx=ctx), single("rare_b", 40, ctx=ctx)
    assert allocate(a, replace(b, quantity=10))[0] is None
    assert allocate(a, a)[0] is None
    bad = replace(b, evidence=replace(b.evidence, rarity=replace(b.evidence.rarity, value=False)))
    assert allocate(a, bad)[0] is None
    undated = replace(b, evidence=replace(b.evidence, sale_quote=replace(b.evidence.sale_quote, observed_at=None)))
    assert allocate(a, undated)[0] is None


@pytest.mark.parametrize("language, unknown", [("fr", "source inconnue"), ("en", "unknown source")])
def test_missing_quote_provenance_is_preserved_and_not_invented(language, unknown):
    ctx = context(capacity=70, reserves=20)
    a, b = single("rare_a", 30, ctx=ctx), single("rare_b", 40, ctx=ctx)
    purchase = replace(a.evidence.purchase_quote, observation_id=None, source=None)
    rebuilt = core.plan_two_port(
        ctx, a.buy_port, a.base, purchase, a.evidence.sale_quote, a.evidence.rarity, demand_limits_sale=False
    )
    planned, reasons = allocate(rebuilt, b)
    assert reasons == ()
    assert planned.lines[0].evidence.purchase_quote == purchase
    assert purchase.observation_id is purchase.source is None
    previous = i18n.current()
    try:
        i18n.install(language)
        result = rare_circuit_present.present({"basket": planned.packet()})
        assert any(unknown in line and "100 Cr/t" in line and "30 t" in line for line in result.details)
        assert any(i18n.tr("Achat A") in line and i18n.tr("inconnu") in line for line in result.details)
    finally:
        i18n.install(previous)


@pytest.mark.parametrize("future", [False, True])
@pytest.mark.parametrize(
    ("language", "heading", "detail", "original_limit", "allocated"),
    [
        (
            "fr",
            "Panier ajusté automatiquement à la soute.",
            "bénéfice commercial non net",
            "plafond individuel : 40 t",
            "Quantité affectée au panier : 20 t",
        ),
        (
            "en",
            "Basket automatically adjusted to cargo capacity.",
            "trading profit excluding other costs",
            "individual lot ceiling: 40 t",
            "Basket allocation: 20 t",
        ),
    ],
)
def test_adjustment_is_explained_in_both_languages(language, heading, detail, original_limit, allocated, future):
    ctx = context(capacity=70, reserves=20, future=future)
    basket, reasons = allocate(single("rare_a", 30, ctx=ctx), single("rare_b", 40, ctx=ctx))
    assert reasons == ()
    previous = i18n.current()
    try:
        i18n.install(language)
        result = rare_circuit_present.present({"basket": basket.packet()})
        assert heading in result.groups[0]
        separator = " : " if language == "fr" else ": "
        assert f"rare_a{separator}30 t" in result.groups[0]
        assert f"rare_b{separator}20 t" in result.groups[0]
        before, quantities = result.groups[0].split("\n")
        assert quantities == f"rare_a{separator}30 t · rare_b{separator}20 t"
        if future:
            assert i18n.tr("Avant achat : au plus {0} t d'autres marchandises.").format("20") in before
        assert any(detail in line for line in result.details)
        assert any(original_limit in line for line in result.details)
        assert any(allocated in line for line in result.details)
        assert len(result.ports) == 2
    finally:
        i18n.install(previous)


@pytest.mark.parametrize("language", ["fr", "en"])
def test_future_unknown_reserves_remain_before_separate_quantity_line(language):
    ctx = context(capacity=70, reserves=20, future=True)
    basket, _ = allocate(single("rare_a", 30, ctx=ctx), single("rare_b", 40, ctx=ctx))
    packet = basket.packet()
    packet["source_context"]["future_budget"]["reserves"]["value"] = None
    previous = i18n.current()
    try:
        i18n.install(language)
        before, quantities = rare_circuit_present.present({"basket": packet}).groups[0].split("\n")
        assert i18n.tr("Préparation avant achat inconnue : réserves non établies.") in before
        assert "rare_a" in quantities and "rare_b" in quantities
    finally:
        i18n.install(previous)


@pytest.mark.parametrize("bad", [None, 0, -1, True, "20"])
def test_invalid_allocated_quantity_stays_unknown_in_summary(bad):
    ctx = context(capacity=70, reserves=20)
    basket, _ = allocate(single("rare_a", 30, ctx=ctx), single("rare_b", 40, ctx=ctx))
    packet = basket.packet()
    packet["lines"][1]["quantity"] = bad
    previous = i18n.current()
    try:
        i18n.install("fr")
        result = rare_circuit_present.present({"basket": packet})
        assert "rare_b : inconnu t" in result.groups[0]
    finally:
        i18n.install(previous)


@pytest.mark.parametrize(
    ("language", "word"),
    [("fr", "panier complet hors soute"), ("en", "full basket exceeded cargo capacity")],
)
def test_coverage_distinguishes_recovered_basket_and_retained_alternative(language, word):
    coverage = {"proposal_count": 2}
    basket_counts = {
        "scope": "received_local_pairs",
        "pair_attempt_count": 1,
        "basket_candidate_count": 1,
        "combined_candidate_count": 3,
        "combined_retained_count": 3,
        "basket_retained_count": 1,
        "basket_truncated_count": 0,
        "assembly_reason_counts": {},
        "allocation_recovered_count": 1,
        "allocation_retained_count": 1,
    }
    previous = i18n.current()
    try:
        i18n.install(language)
        lines = rare_circuit_present._basket_coverage_lines(coverage, basket_counts)
        assert any(word in line for line in lines)
        basket_counts["allocation_recovered_count"] = 2
        lines = rare_circuit_present._basket_coverage_lines(coverage, basket_counts)
        assert not any(word in line for line in lines)
    finally:
        i18n.install(previous)


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize(("recovered", "retained"), [(1, 0), (2, 1), (2, 2)])
def test_coverage_wording_handles_independent_recovered_and_retained_counts(language, recovered, retained):
    coverage = {"proposal_count": 2}
    basket_counts = {
        "scope": "received_local_pairs",
        "pair_attempt_count": recovered,
        "basket_candidate_count": recovered,
        "combined_candidate_count": recovered + 2,
        "combined_retained_count": retained + 2,
        "basket_retained_count": retained,
        "basket_truncated_count": recovered - retained,
        "assembly_reason_counts": {},
        "allocation_recovered_count": recovered,
        "allocation_retained_count": retained,
    }
    previous = i18n.current()
    try:
        i18n.install(language)
        lines = rare_circuit_present._basket_coverage_lines(coverage, basket_counts)
        expected = f"{retained} dans la sélection" if language == "fr" else f"{retained} in the selection"
        assert any(expected in line for line in lines)
    finally:
        i18n.install(previous)
