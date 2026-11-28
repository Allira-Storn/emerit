# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare the physical route, accessible sellers and achievable load of a cargo outfit."""

import math
from dataclasses import replace

import pytest

from emerit import loops, ship_roles
from emerit.records import MarketItem
from emerit.score import Calibration
from emerit.storage import repo
from tests.test_candidates import NOW, RULES, _ago, _station


def outfit(model, number, capacity, pad, *, assignment="power_transport", **declarations):
    evidence = ship_roles.EvidenceValue
    reference = ship_roles.LoadoutReference(None, "Journal.synthetic.log", number, _ago(1), "a" * 64)
    role_fields = {
        "model": evidence(model, "observed"),
        "capacity": evidence(capacity, "observed"),
        "pad": evidence(pad, "documented"),
        "maximum_jump_range": evidence(35.0, "observed"),
        **{key: evidence(value, "user") for key, value in declarations.items()},
    }
    if isinstance(reserves := declarations.get("reserves"), int):
        role_fields["useful_capacity"] = evidence(capacity - reserves, "user")
    fingerprint = repr((model, number, capacity, pad, assignment, tuple(declarations.items())))
    role = ship_roles.ResolvedRole(
        "bulk_cargo",
        "follow_latest",
        ("fid", "Synthetic", number),
        reference,
        tuple(role_fields.items()),
        (),
        fingerprint,
    )
    return ship_roles.RoleEvaluationContext(role, assignment, fingerprint)


HOME = loops.Place(101, "Supply", (0, 0, 0), "Stronghold")
TARGET = loops.Target(loops.Place(103, "Destination", (50, 0, 0)), "undermining", "Li Yong-Rui")
MEASURES = loops.LoopMeasures(
    rank=10,
    jump_ranges={"mandalay": 12.0, "type8": 50.0},
    jump_seconds=(45.0, 8),
    stop_seconds=(120.0, 6),
    ship_names={"mandalay": "Mandalay", "type8": "Type-8 Transporter"},
)


def base(conn, *origins):
    return loops.LoopContext(
        conn,
        power="Arissa Lavigny-Duval",
        own=origins or (HOME,),
        capacity=999,
        required_pad="L",
        max_age_hours=72,
        now=NOW,
    )


def port(conn, market_id, address, pad, *, buy=0, sell=0, stock=0, commodity="water"):
    _station(conn, market_id, address, f"Port {market_id}", pad)
    repo.record_market_observations(
        conn,
        market_id,
        _ago(1),
        None,
        "ardent",
        [MarketItem(commodity, sell, buy, 50, stock)],
        None,
    )


def results(ctx, **kwargs):
    return {line.key: line for line in loops.loop_lines(TARGET, ctx, RULES, Calibration(loops=MEASURES), **kwargs)}


def test_physical_trip_uses_model_or_named_capped_comparison_and_respects_declarations(conn):
    root = base(conn)
    mandalay = root.for_role(outfit("mandalay", 1, 148, "M"))
    assert mandalay.capacity == 148
    route = mandalay.route(HOME, 50.0, TARGET, MEASURES)
    assert route.grade == "C" and route.seconds == 2 * (5 * 45 + 120)
    panther = root.for_role(outfit("panthermkii", 2, 1110, "L"))
    different_model = replace(MEASURES, jump_ranges={"type8": 50.0})
    route = panther.route(HOME, 50.0, TARGET, different_model)
    assert route.grade == "C" and route.seconds == 2 * (2 * 45 + 120)
    assert "Type-8 Transporter" in route.text and "plafonnée" in route.text
    declared = root.for_role(
        outfit("mandalay", 1, 148, "M", reserves=8, loaded_range=10.0, empty_range=40.0, reference_load=148)
    )
    assert declared.capacity == 140 and declared.route(HOME, 50.0, TARGET, MEASURES).seconds == 2 * (5 * 45 + 120)
    unknown = root.for_role(outfit("mandalay", 1, 148, "M", loaded_range=None))
    invalid = root.for_role(
        outfit("mandalay", 1, 148, "M", reserves=8, reference_load=100, loaded_range=10.0, empty_range=40.0)
    )
    assert unknown.route(HOME, 50.0, TARGET, MEASURES) is None
    assert invalid.route(HOME, 50.0, TARGET, MEASURES) is None


def test_ship_access_both_ends_and_origin_reads_shared_across_hulls(conn, monkeypatch):
    farther = loops.Place(102, "Large supply", (-10.0, 0, 0), "Stronghold")
    conn.execute("BEGIN IMMEDIATE")
    port(conn, 10, HOME.address, "M", buy=17, stock=5000)
    port(conn, 11, farther.address, "L", buy=60, stock=5000)
    port(conn, 31, TARGET.place.address, "M", sell=15)
    port(conn, 32, TARGET.place.address, "L", sell=30)
    conn.commit()
    root = base(conn, HOME, farther)
    counts = []
    original = loops._origins

    def count_origins(*args):
        counts.append("origins")
        return original(*args)

    monkeypatch.setattr(loops, "_origins", count_origins)
    sql = []
    conn.set_trace_callback(sql.append)
    medium = root.for_role(outfit("mandalay", 1, 148, "M"))
    large = root.for_role(outfit("panthermkii", 2, 1110, "L"))
    smaller = results(medium)
    larger = results(large)
    assert counts == ["origins"]
    assert sum("JOIN market_observations" in line for line in sql) == 3
    assert sum("is_stronghold_carrier, status FROM stations" in line for line in sql) == 2
    for result, origin, buy, sell, cost, hold in (
        (smaller, HOME, 10, 31, 17, 148),
        (larger, farther, 11, 32, 60, 1110),
    ):
        assert result[loops.TRANSPORT].plan["origin_system"] == origin.name
        plan = result[loops.FLOOD].plan
        assert (plan["buy_market_id"], plan["sell_market_id"], plan["buy_price"]) == (buy, sell, cost)
        assert plan["cargo_tons"] == plan["goods_tons"] == hold
        assert plan["purchase_cost"] == hold * cost and plan["sell_confirmed_at"] == _ago(1)
    assert results(medium, transport_enabled=False).keys() == {loops.FLOOD}
    assert results(large, flood_enabled=False).keys() == {loops.TRANSPORT}
    assert results(large, flood_context=medium).keys() == {loops.TRANSPORT, loops.FLOOD}


@pytest.mark.parametrize("stock", [0, 10, None, 5000])
def test_purchase_stock_applies_to_score_and_to_both_allocations(conn, stock):
    conn.execute("BEGIN IMMEDIATE")
    port(conn, 10, HOME.address, "L", buy=60, stock=stock)
    port(conn, 30, TARGET.place.address, "L", sell=30)
    conn.commit()
    ctx = base(conn).for_role(outfit("panthermkii", 2, 1110, "L"))
    result = results(ctx)
    if stock == 0:
        assert result[loops.FLOOD].merits_per_hour is None and loops.COMBINED not in result
        return
    for key in (loops.FLOOD, loops.COMBINED):
        line = result[key]
        plan = line.plan
        room = 1110 - plan["powerplay_units"]
        assert plan["goods_tons"] == (min(stock, room) if stock is not None else room)
        assert math.isclose(plan["cargo_tons"], plan["goods_tons"] + plan["powerplay_units"])
        assert plan["purchase_cost"] == plan["goods_tons"] * 60
        f = 3600 / plan["duration_seconds"]
        per = loops._per_ton(TARGET, 30, RULES, Calibration(loops=MEASURES), ctx.power)
        v = loops._unit_value(TARGET, RULES, Calibration(loops=MEASURES), ctx.power)
        assert line.merits_per_hour == round(
            f * (plan["goods_tons"] * per.value + plan["powerplay_units"] * v.value), 1
        )
        if stock is None:
            assert line.confidence == "C" and "stock à l’achat inconnu" in line.detail
        elif stock < room:
            assert "stock relevé" in line.detail


def test_better_supplied_port_beats_a_less_expensive_but_smaller_offer(conn):
    conn.execute("BEGIN IMMEDIATE")
    port(conn, 10, HOME.address, "L", buy=17, stock=10)
    port(conn, 11, HOME.address, "L", buy=60, stock=5000)
    port(conn, 30, TARGET.place.address, "L", sell=30)
    conn.commit()
    ctx = base(conn).for_role(outfit("panthermkii", 2, 1110, "L"))
    assert results(ctx)[loops.FLOOD].plan["buy_market_id"] == 11


def test_combined_requires_one_physical_identity_and_consistent_travel_and_hold(conn):
    root = base(conn)
    transport = root.for_role(outfit("mandalay", 1, 148, "M"))
    flood = root.for_role(outfit("mandalay", 1, 148, "M", assignment="flood"))
    assert transport.same_configuration(flood)
    for changed in (
        outfit("mandalay", 2, 148, "M", assignment="flood"),
        outfit("mandalay", 1, 148, "M", assignment="flood", reserves=20),
        outfit("mandalay", 1, 148, "M", assignment="flood", loaded_range=9.0, reference_load=148, empty_range=29.0),
    ):
        assert not transport.same_configuration(root.for_role(changed))


def test_inaccessible_origins_and_unproved_cargo_routes_have_distinct_receipts(conn):
    conn.execute("BEGIN IMMEDIATE")
    port(conn, 10, HOME.address, "M", buy=17, stock=500)
    conn.commit()
    root = base(conn)
    large = root.for_role(outfit("panthermkii", 2, 1110, "L"))
    lines = results(large)
    assert lines[loops.TRANSPORT].unavailable == "no_accessible_origin"
    assert lines[loops.FLOOD].unavailable == "no_target_quote"
    no_range = root.for_role(outfit("mandalay", 1, 148, "M", loaded_range=None))
    assert results(no_range)[loops.TRANSPORT].unavailable == "range_unknown"


def test_limiting_stock_can_change_the_origin_even_for_the_same_good(conn):
    farther = loops.Place(102, "Farther", (-24.0, 0, 0), "Stronghold")
    conn.execute("BEGIN IMMEDIATE")
    port(conn, 10, HOME.address, "L", buy=17, stock=1)
    port(conn, 20, farther.address, "L", buy=60, stock=1000)
    port(conn, 30, TARGET.place.address, "L", sell=30)
    conn.commit()
    ctx = base(conn, HOME, farther).for_role(outfit("mandalay", 1, 148, "M"))
    plan = results(ctx)[loops.FLOOD].plan
    assert plan["origin_system"] == "Farther" and plan["purchase_cost"] == 148 * 60


@pytest.mark.parametrize("near_stock", [0, 1])
def test_combined_selects_its_own_origin_and_prices_one_feasible_rotation(conn, near_stock):
    middle = loops.Place(102, "Middle", (-12, 0, 0), "Stronghold")
    farther = loops.Place(104, "Farther", (-24, 0, 0), "Stronghold")
    ineligible = loops.Place(105, "Wrong state", (49, 0, 0), "Exploited")
    conn.execute("BEGIN IMMEDIATE")
    port(conn, 10, HOME.address, "L", buy=17, stock=near_stock)
    port(conn, 11, middle.address, "M", buy=17, stock=5000)
    port(conn, 12, farther.address, "L", buy=81, stock=5000)
    port(conn, 13, ineligible.address, "L", buy=1, stock=5000)
    port(conn, 30, TARGET.place.address, "L", sell=52)
    conn.commit()
    ctx = base(conn, HOME, middle, farther, ineligible).for_role(outfit("panthermkii", 2, 1110, "L"))
    result = results(ctx)
    assert result[loops.TRANSPORT].plan["origin_system"] == HOME.name
    combined = result[loops.COMBINED]
    plan = combined.plan
    assert plan["origin_system"] == farther.name
    assert (plan["buy_market_id"], plan["buy_pad"], plan["sell_market_id"], plan["buy_stock"]) == (12, "L", 30, 5000)
    seconds = ctx.route(farther, 74.0, TARGET, MEASURES).seconds
    assert plan["duration_seconds"] == seconds
    calibration = Calibration(loops=MEASURES)
    quota = loops.quota_factor(MEASURES, RULES).value * 60 / RULES.loops.quota_window_minutes
    units = quota * seconds / 3600
    assert plan["powerplay_units"] == pytest.approx(units)
    assert plan["goods_tons"] == pytest.approx(1110 - units)
    assert plan["purchase_cost"] == pytest.approx((1110 - units) * 81)
    per_unit = loops._unit_value(TARGET, RULES, calibration, ctx.power).value
    per_ton = loops._per_ton(TARGET, 52, RULES, calibration, ctx.power).value
    assert combined.merits_per_hour == round(quota * per_unit + (1110 - units) * 3600 / seconds * per_ton, 1)
    full = base(conn, HOME, middle, farther).for_role(outfit("mandalay", 1, 1, "M"))
    assert loops.COMBINED not in results(full)


def test_equal_rate_and_duration_favor_the_cheapest_purchase_then_a_stable_origin(conn):
    farther = loops.Place(102, "Farther", (-1, 0, 0), "Stronghold")
    tied = loops.Place(104, "Third", (-2, 0, 0), "Stronghold")
    conn.execute("BEGIN IMMEDIATE")
    port(conn, 10, HOME.address, "L", buy=60, stock=3000)
    port(conn, 12, farther.address, "L", buy=52, stock=2000)
    port(conn, 14, tied.address, "L", buy=52, stock=2500)
    port(conn, 30, TARGET.place.address, "L", sell=52)
    conn.commit()
    ctx = base(conn, tied, farther, HOME).for_role(outfit("panthermkii", 2, 1110, "L"))
    result = results(ctx)
    for key in (loops.FLOOD, loops.COMBINED):
        plan = result[key].plan
        assert plan["origin_system"] == farther.name and plan["buy_market_id"] == 12
        assert plan["purchase_cost"] == plan["goods_tons"] * 52
    assert result[loops.FLOOD].plan["purchase_cost"] == 57720


def test_territory_index_preserves_sparse_admissible_sellers_with_unknown_stock(conn):
    count = 2 * RULES.loops.flood_origin_candidates + 2
    origins = [loops.Place(200 + i, f"Origin {i}", (-i, 0, 0), "Stronghold") for i in range(count)]
    conn.execute("BEGIN IMMEDIATE")
    port(conn, 10, origins[0].address, "L")
    port(conn, 11, origins[-1].address, "L", buy=81, stock=None)
    port(conn, 30, TARGET.place.address, "L", sell=52)
    port(conn, 31, TARGET.place.address, "L", sell=1, commodity="copper")
    conn.commit()
    root = base(conn, *origins)
    for number in (2, 3):
        ctx = root.for_role(outfit("panthermkii", number, 1110, "L"))
        combined = results(ctx)[loops.COMBINED]
        assert combined.confidence == "C" and combined.plan["origin_system"] == origins[-1].name
        assert combined.plan["commodity"] == "water" and combined.plan["buy_stock"] is None
    # No cross-hull rescan of the territory or the cheap target good it cannot supply.
    assert root._possible_suppliers.cache_info().misses == 2


def test_legacy_measured_durations_do_not_bound_other_departures(conn):
    farther = loops.Place(102, "Unmeasured", (-1, 0, 0), "Stronghold")
    distant = loops.Place(104, "Distant measured", (-300, 0, 0), "Stronghold")
    conn.execute("BEGIN IMMEDIATE")
    port(conn, 10, HOME.address, "L", buy=1, stock=5000)
    port(conn, 12, farther.address, "L", buy=10, stock=5000)
    port(conn, 14, distant.address, "L", buy=10, stock=5000)
    port(conn, 30, TARGET.place.address, "L", sell=52)
    conn.commit()
    ctx = base(conn, HOME, farther, distant)

    def measured(place, seconds):
        return loops.MeasuredLoop(place.address, place.name, 103, "Destination", seconds, 2, _ago(1), ("transport",))

    # The closest measured route takes hours; neither another measured duration
    # nor the geometric estimates may be pruned on that basis.
    for seconds, winner in ((240, distant), (2000, farther)):
        cal = Calibration(loops=replace(MEASURES, loops=(measured(HOME, 200000), measured(distant, seconds))))
        line = next(line for line in loops.loop_lines(TARGET, ctx, RULES, cal) if line.key == loops.COMBINED)
        assert line.plan["origin_system"] == winner.name


def test_unknown_stock_lowers_an_otherwise_measured_flood_rate(conn):
    conn.execute("BEGIN IMMEDIATE")
    port(conn, 10, HOME.address, "L", buy=60, stock=None)
    port(conn, 30, TARGET.place.address, "L", sell=30)
    conn.commit()
    loop = loops.MeasuredLoop(
        HOME.address, HOME.name, TARGET.place.address, TARGET.place.name, 600, 2, _ago(1), ("flood",)
    )
    calibration = Calibration(
        loops=replace(
            MEASURES, loops=(loop,), flood={(TARGET.place.address, TARGET.effect): loops.FloodValue(2.0, 10, 500)}
        )
    )
    (line,) = loops.loop_lines(TARGET, base(conn), RULES, calibration, transport_enabled=False)
    assert line.confidence == "C" and line.plan["buy_stock"] is None
    assert line.merits_per_hour == round(999 * 6 * 2 * (1 - 30 / RULES.verification.flood_price_max), 1)


def test_distinct_destinations_cannot_share_a_combined_rate(conn):
    conn.execute("BEGIN IMMEDIATE")
    port(conn, 10, HOME.address, "L", buy=60, stock=500)
    port(conn, 30, TARGET.place.address, "L", sell=30)
    port(conn, 31, 999, "L", sell=40)
    conn.commit()
    other = replace(TARGET, place=loops.Place(999, "Other target", (75.0, 0, 0)))
    ctx = base(conn).for_role(outfit("panthermkii", 2, 1110, "L"))
    lines = results(ctx, flood_target=other)
    assert lines[loops.FLOOD].plan["destination_system"] == other.place.name and loops.COMBINED not in lines


def test_partly_surveyed_origin_documents_one_pad_and_marks_the_other_conditional(conn):
    conn.execute("BEGIN IMMEDIATE")
    port(conn, 10, HOME.address, "M")
    port(conn, 11, HOME.address, "M")
    conn.execute("UPDATE stations SET max_pad=NULL,landing_pads=NULL WHERE market_id=11")
    conn.commit()
    root = base(conn)
    medium = results(root.for_role(outfit("mandalay", 1, 148, "M")), flood_enabled=False)[loops.TRANSPORT]
    large = results(root.for_role(outfit("panthermkii", 2, 1110, "L")), flood_enabled=False)[loops.TRANSPORT]
    assert medium.merits_per_hour and medium.plan["origin_pad_status"] == "documented"
    assert (
        large.merits_per_hour and large.plan["origin_known_pad"] == "M" and large.plan["origin_pad_status"] == "unknown"
    )
    assert "amarrage à confirmer" in large.detail and "Supply" in large.detail
