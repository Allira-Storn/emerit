# SPDX-License-Identifier: GPL-3.0-or-later
"""Three known lots at two origins share one hold without adding a weaker stop."""

import json
from copy import deepcopy
from dataclasses import replace

import pytest

from emerit import i18n, rare_circuit_present, rare_ship_plan
from emerit import rare_circuits as core
from emerit.journal.market_snapshot import snapshot_ops
from emerit.records import MarketItem
from emerit.storage import repo
from tests.test_rare_ship_plan import AT, CANDIDATE, COLLECTION, NOW, RULES, selected, station
from tests.test_rare_two_origin_basket import context, row


def rows(*, future=True):
    ctx = context(future=future, capacity=70, reserves=20)
    return (
        row("rare_a", 20, origin=2, ctx=ctx, ask=100, bid=200),
        row("rare_b", 20, origin=2, ctx=ctx, ask=100, bid=110),
        row("rare_c", 20, origin=3, ctx=ctx, ask=100, bid=180),
    )


def allocate(items, *, demand_limits_sale=False):
    return core.allocate_three_lot_two_origin_basket(items[:2], items[2:], demand_limits_sale=demand_limits_sale)


@pytest.mark.parametrize("future", [False, True])
def test_three_lots_share_hold_and_keep_both_orders_and_proofs(future):
    a, b, c = rows(future=future)
    before = deepcopy((a, b, c))
    tour, issues = allocate((a, b, c))
    assert issues == () and tour.quantity_total == tour.budget_limit == 50
    assert [(line.commodity, line.quantity) for stop in tour.stops for line in stop.lines] == [
        ("rare_a", 20),
        ("rare_b", 10),
        ("rare_c", 20),
    ]
    assert tour.commercial.profit_credits == 3700
    assert tour.allocation.objective == "known_three_lot_two_origin_gross_trading_profit"
    assert [(x.commodity, x.maximum_quantity, x.planned_quantity) for x in tour.allocation.lots] == [
        ("rare_a", 20, 20),
        ("rare_b", 20, 10),
        ("rare_c", 20, 20),
    ]
    assert tour.stops[0].lines[1].evidence is b.evidence and tour.stops[0].lines[1].limits is b.limits
    assert (a, b, c) == before
    assert [[leg.cargo_load for leg in order.legs] for order in tour.orders] == (
        [[None, None, None], [None, None, None]] if future else [[20, 50, 70], [20, 40, 70]]
    )
    assert core.allocate_three_lot_two_origin_basket((c,), (b, a), demand_limits_sale=False) == (tour, ())
    assert tour.merits is tour.merits_per_hour is tour.duration_seconds is None


def test_equal_margins_do_not_add_a_stop_when_one_origin_ties():
    ctx = context(capacity=24, reserves=20)
    a = row("rare_a", 1, origin=2, ctx=ctx, ask=100, bid=101)
    b = row("rare_b", 1, origin=2, ctx=ctx, ask=100, bid=101)
    c = row("rare_c", 100, origin=3, ctx=ctx, ask=100, bid=101)
    assert allocate((a, b, c)) == (None, ("allocation_single_origin_optimal",))


def test_equal_margins_can_have_alternative_optimal_allocation():
    ctx = context(capacity=24, reserves=20)
    a = row("rare_a", 1, origin=2, ctx=ctx, ask=100, bid=102)
    b = row("rare_b", 1, origin=2, ctx=ctx, ask=100, bid=101)
    c = row("rare_c", 100, origin=3, ctx=ctx, ask=100, bid=101)
    tour, issues = allocate((a, b, c))
    assert issues == () and tour.commercial.profit_credits == 5
    assert [line.quantity for stop in tour.stops for line in stop.lines] == [1, 1, 2]
    assert 1 * 2 + 3 * 1 == 5


@pytest.mark.parametrize("field", ["stock", "date", "price", "rarity", "noncanonical", "duplicate"])
def test_unknown_or_unadmitted_proof_never_yields_new_tour(field):
    a, b, c = rows()
    if field == "stock":
        a = replace(a, limits=replace(a.limits, observed_stock=None))
    elif field == "date":
        a = replace(
            a, evidence=replace(a.evidence, purchase_quote=replace(a.evidence.purchase_quote, observed_at=None))
        )
    elif field == "price":
        a = replace(a, evidence=replace(a.evidence, purchase_quote=replace(a.evidence.purchase_quote, price=None)))
    elif field == "rarity":
        a = replace(a, evidence=replace(a.evidence, rarity=replace(a.evidence.rarity, status="unknown")))
    elif field == "noncanonical":
        a = replace(a, quantity=19)
    else:
        b = a
    assert allocate((a, b, c))[0] is None


def test_out_of_scope_or_nonpositive_margin_does_not_produce_tour():
    a, b, c = rows()
    assert core.allocate_three_lot_two_origin_basket((a,), (c,), demand_limits_sale=False)[0] is None
    negative = row("rare_b", 20, origin=2, ctx=a.source_context, ask=100, bid=100)
    assert allocate((a, negative, c))[0] is None


def seed_three(conn, *, bids=(200, 110, 180)):
    repo.set_meta(conn, "fleet:dataset_id", COLLECTION)
    repo.upsert_system(conn, 1, "Target", 0, 0, 0, AT)
    for address, market, keys in ((2, 11, ("rare_a", "rare_b")), (3, 12, ("rare_c",))):
        name = f"Origin {address}"
        repo.upsert_system(conn, address, name, address * 20, 0, 0, AT)
        station(conn, market, address, name)
        data = {
            "timestamp": AT,
            "MarketID": market,
            "StationName": f"Port {market}",
            "StarSystem": name,
            "StationType": "Coriolis",
            "Items": [
                {"Name": key, "Rare": True, "Stock": 2, "BuyPrice": 100, "SellPrice": 0, "Demand": 0} for key in keys
            ],
        }
        for operation, arguments in snapshot_ops(json.dumps(data).encode(), data, "synthetic", None):
            operation(conn, *arguments)
    station(conn, 10, 1, "Target")
    repo.upsert_market(conn, 10, "Target", "Port 10", False, AT, "synthetic")
    repo.record_market_observations(
        conn,
        10,
        AT,
        None,
        "synthetic",
        [MarketItem(key, bid, 0, 100, 0) for key, bid in zip(("rare_a", "rare_b", "rare_c"), bids, strict=True)],
        None,
    )


def read(conn, *, capacity=5, candidate=CANDIDATE):
    return rare_ship_plan.load(
        conn,
        RULES,
        now=NOW,
        system_address=1,
        candidate=candidate,
        selected=selected(
            capacity=20 + capacity,
            is_current=True,
            cargo_qualified=True,
            free_capacity=capacity,
            cargo_count=20,
            cargo_at=AT,
        ),
    )


def test_reader_recovers_tour_without_losing_individual_proposals(conn):
    seed_three(conn)
    result = read(conn)
    tours = [item["tour"] for item in result["proposals"] if "tour" in item]
    assert len(tours) == 1
    tour = tours[0]
    assert [(line["commodity"], line["quantity"]) for stop in tour["stops"] for line in stop["lines"]] == [
        ("rare_a", 2),
        ("rare_b", 1),
        ("rare_c", 2),
    ]
    assert tour["commercial"]["profit_credits"] == 370
    assert len([item for item in result["proposals"] if "circuit" in item]) == 3
    assert result["tour_coverage"]["allocation_recovered_count"] == 1
    assert result["tour_coverage"]["allocation_retained_count"] == 1


def test_reader_mono_port_tie_keeps_refusal_and_real_one_port_proposal(conn):
    seed_three(conn, bids=(101, 101, 101))
    result = read(conn, capacity=3)
    assert not [item for item in result["proposals"] if "tour" in item]
    assert result["tour_coverage"]["assembly_reason_counts"]["tour_budget_exceeded"] == 1
    basket = next(item["basket"] for item in result["proposals"] if "basket" in item)
    assert basket["quantity_total"] == 3 and basket["commercial"]["profit_credits"] == 3
    assert [(line["commodity"], line["quantity"]) for line in basket["lines"]] == [("rare_a", 2), ("rare_b", 1)]


@pytest.mark.parametrize(
    "candidate", [{"pp_activity": "undermining", "controlling_power": "Edmund Mahon"}, {"pp_activity": None}]
)
def test_reader_ineligible_never_calls_three_lot_allocator(conn, monkeypatch, candidate):
    seed_three(conn)
    monkeypatch.setattr(core, "allocate_three_lot_two_origin_basket", lambda *a, **k: pytest.fail("unadmitted"))
    result = read(conn, candidate=candidate)
    assert result["status"] in ("ineligible", "unknown") and not result["proposals"]


@pytest.mark.parametrize("language", ["fr", "en"])
def test_presentation_lists_every_purchase_in_selected_port_order_and_guards_identity(language):
    tour, issues = allocate(rows())
    assert issues == ()
    packet = tour.packet()
    previous = i18n.current()
    try:
        i18n.install(language)
        forward = rare_circuit_present.present({"tour": packet}, order_index=0)
        reverse = rare_circuit_present.present({"tour": packet}, order_index=1)
        assert forward.details[0] == ("Achats prévus :" if language == "fr" else "Planned purchases:")
        assert all(key in forward.groups[0] for key in ("rare_a", "rare_b", "rare_c"))
        assert forward.groups[0].index("rare_a") < forward.groups[0].index("rare_b") < forward.groups[0].index("rare_c")
        assert reverse.groups[0].index("rare_c") < reverse.groups[0].index("rare_a") < reverse.groups[0].index("rare_b")
        assert forward.common_identity == reverse.common_identity
        for lot in range(3):
            altered = deepcopy(packet)
            altered["allocation"]["lots"][lot]["maximum_quantity"] += 1
            for order in (0, 1):
                assert (
                    rare_circuit_present.present({"tour": altered}, order_index=order).identity
                    != rare_circuit_present.present({"tour": packet}, order_index=order).identity
                )
    finally:
        i18n.install(previous)


@pytest.mark.parametrize("bad_key", ["-", "$", "$rare_a_name;"])
def test_empty_or_alias_canonical_commodity_is_never_allocated(bad_key):
    a, _b, c = rows()
    b = row(bad_key, 20, origin=2, ctx=a.source_context, ask=100, bid=110)
    assert allocate((a, b, c))[0] is None


@pytest.mark.parametrize("demand", [None, 0])
def test_unknown_or_zero_active_demand_never_yields_three_lot_tour(demand):
    ctx = context(capacity=70, reserves=20)
    a = row("rare_a", 20, origin=2, ctx=ctx, ask=100, bid=200, demand=demand, demand_limits_sale=True)
    b = row("rare_b", 20, origin=2, ctx=ctx, ask=100, bid=110, demand=100, demand_limits_sale=True)
    c = row("rare_c", 20, origin=3, ctx=ctx, ask=100, bid=180, demand=100, demand_limits_sale=True)
    assert allocate((a, b, c), demand_limits_sale=True)[0] is None


def test_active_demand_cap_is_preserved_as_individual_evidence():
    ctx = context(capacity=70, reserves=20)
    a = row("rare_a", 30, origin=2, ctx=ctx, ask=100, bid=200, demand=20, demand_limits_sale=True)
    b = row("rare_b", 30, origin=2, ctx=ctx, ask=100, bid=110, demand=20, demand_limits_sale=True)
    c = row("rare_c", 30, origin=3, ctx=ctx, ask=100, bid=180, demand=20, demand_limits_sale=True)
    tour, issues = allocate((a, b, c), demand_limits_sale=True)
    assert issues == ()
    assert [(line.quantity, line.limits.observed_demand) for stop in tour.stops for line in stop.lines] == [
        (20, 20),
        (10, 20),
        (20, 20),
    ]


def test_unknown_stock_in_real_quote_does_not_produce_three_lot_tour():
    ctx = context(capacity=70, reserves=20)
    a = row("rare_a", None, origin=2, ctx=ctx, ask=100, bid=200)
    b = row("rare_b", 20, origin=2, ctx=ctx, ask=100, bid=110)
    c = row("rare_c", 20, origin=3, ctx=ctx, ask=100, bid=180)
    assert a.evidence.purchase_quote.quantity is None
    assert allocate((a, b, c))[0] is None


@pytest.mark.parametrize("language", ["fr", "en"])
def test_reader_coverage_for_three_lots_is_neutral_and_distinguishes_maximum(conn, language):
    seed_three(conn)
    result = read(conn)
    coverage = result["tour_coverage"]
    assert coverage["allocation_three_lot_recovered_count"] == coverage["allocation_three_lot_retained_count"] == 1
    previous = i18n.current()
    try:
        i18n.install(language)
        text = rare_circuit_present._tour_coverage_lines(
            result["coverage"],
            coverage,
            result.get("basket_coverage"),
            returned=len(result["proposals"]),
            basket_present=True,
        )
        assert any(("alternative ajustée" if language == "fr" else "adjusted alternative") in line for line in text)
        assert not any(("alternative à deux achats" if language == "fr" else "two purchases") in line for line in text)
        tour = next(item["tour"] for item in result["proposals"] if "tour" in item)
        shown = rare_circuit_present.present({"tour": tour})
        detail_prefix = "Rare du panier :" if language == "fr" else "Rare commodity in basket:"
        index = next(i for i, line in enumerate(shown.details) if line.startswith(detail_prefix) and "rare_b" in line)
        proof = shown.details[index + 1].lower()
        allocation = shown.details[index + 2].lower()
        assert ("plafond individuel" if language == "fr" else "individual lot ceiling") in proof and "2 t" in proof
        assert ("quantité affectée" if language == "fr" else "basket allocation:") in allocation and "1 t" in allocation
    finally:
        i18n.install(previous)


def add_fourth_origin(conn):
    repo.upsert_system(conn, 4, "Origin 4", 80, 0, 0, AT)
    station(conn, 13, 4, "Origin 4")
    data = {
        "timestamp": AT,
        "MarketID": 13,
        "StationName": "Port 13",
        "StarSystem": "Origin 4",
        "StationType": "Coriolis",
        "Items": [{"Name": "rare_d", "Rare": True, "Stock": 4, "BuyPrice": 100, "SellPrice": 0, "Demand": 0}],
    }
    for operation, arguments in snapshot_ops(json.dumps(data).encode(), data, "synthetic", None):
        operation(conn, *arguments)
    repo.record_market_observations(conn, 10, AT, None, "synthetic", [MarketItem("rare_d", 190, 0, 100, 0)], None)


@pytest.mark.parametrize("language", ["fr", "en"])
def test_mixed_allocation_coverage_keeps_two_and_three_lot_counts_honest(conn, language):
    seed_three(conn)
    add_fourth_origin(conn)
    result = read(conn)
    coverage = result["tour_coverage"]
    assert coverage["allocation_recovered_count"] > coverage["allocation_three_lot_recovered_count"] > 0
    assert coverage["allocation_three_lot_retained_count"] <= coverage["allocation_retained_count"]
    assert coverage["combined_candidate_count"] > coverage["combined_retained_count"] == 5
    previous = i18n.current()
    try:
        i18n.install(language)
        lines = rare_circuit_present._tour_coverage_lines(
            result["coverage"],
            coverage,
            result.get("basket_coverage"),
            returned=len(result["proposals"]),
            basket_present=True,
        )
        assert any(("alternative ajustée" if language == "fr" else "adjusted alternative") in line for line in lines)
        assert not any(("alternative à deux achats" if language == "fr" else "two purchases") in line for line in lines)
    finally:
        i18n.install(previous)
