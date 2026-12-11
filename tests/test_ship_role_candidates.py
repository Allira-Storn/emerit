# SPDX-License-Identifier: GPL-3.0-or-later
"""Real role consumers keep distinct pads, useful holds and comparison equipment."""

import json
import sqlite3
from copy import deepcopy
from dataclasses import replace

import pytest

from emerit import (
    candidates,
    i18n,
    local_ranking_scope,
    loops,
    rank_prose,
    score,
    sheet,
    ship_role_reader,
    ship_roles,
    trials,
)
from emerit.app import local_ranking_store, present, views
from emerit.rules import load_rules
from emerit.storage import db, repo
from tests import test_power_loops as cargo_world
from tests.test_candidates import NOW, _ago, _market, _ring, _site, _station, _system
from tests.test_local_ranking_store_20261110 import _limits

RULES = load_rules()


def custom(role, capacity, pad="M", *, reserves=0, methods=None, vehicle=None, loaded=None, empty=None, reference=None):
    values = {"capacity": capacity, "reserves": reserves, "pad": pad}
    if methods is not None:
        values["methods"] = methods
    if vehicle is not None:
        values["vehicle"] = vehicle
    for key, value in (("loaded_range", loaded), ("empty_range", empty), ("reference_load", reference)):
        if value is not None:
            values[key] = value
    return ship_roles.RoleConfig(
        role,
        "custom",
        overrides=tuple((name, ship_roles.EvidenceValue(value, "user")) for name, value in values.items()),
    )


def stored(conn, **changes):
    document = ship_roles.convert_legacy(methods=("laser", "planetary"), pad="L")
    document = replace(document, roles=tuple(changes.get(item.role, item) for item in document.roles))
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, ship_role_reader.META_KEY, ship_roles.dump_roles(document))
    conn.execute("COMMIT")
    return document


def site(conn, *, pad="M", with_ring=True, with_ground=False):
    conn.execute("BEGIN IMMEDIATE")
    _system(conn, 100, "Synthetic Target", "Li Yong-Rui", "Fortified", 20.0)
    _station(conn, 1001, 100, "Synthetic Port", pad)
    if with_ring:
        _ring(
            conn,
            100,
            "Synthetic Target",
            1,
            "Synthetic Target 1",
            [("Synthetic Target 1 A Ring", "eRingClass_Metalic")],
        )
        repo.upsert_ring_signals(
            conn, 100, "Synthetic Target", 2, "Synthetic Target 1 A Ring", {"platinum": 1}, _ago(1), "synthetic"
        )
        _market(conn, 1001, "platinum", 200_000, 40, 1)
    if with_ground:
        klass = RULES.planetary["iridium"][0]
        repo.upsert_body(
            conn, 100, "Synthetic Target", 3, "Synthetic Target 2", klass, klass, True, 100, 0.2, _ago(1), "synthetic"
        )
        repo.upsert_body_mining_locations(
            conn, 100, "Synthetic Target", 3, "Synthetic Target 2", 1, _ago(1), "synthetic"
        )
        _market(conn, 1001, "iridium", 210_000, 40, 1)
    conn.execute("COMMIT")


def test_medium_role_keeps_a_hotspot_system_discarded_by_the_physical_large_pad(conn, settings):
    site(conn)
    settings = replace(settings, required_pad="L")
    assert 100 not in candidates._universe(conn, frozenset({"laser"}), settings, RULES)
    stored(conn, laser_mining=custom("laser_mining", 40, "M", methods=("laser",)))
    result = candidates.generate(conn, settings, RULES, now=NOW)
    target = next(item for item in result if item.system_address == 100)
    option = next(item for item in target.alternatives if item["commodity"] == "platinum")
    assert option["usable"] and option["capacity"] == 40
    assert option["role_context"]["role"] == "laser_mining"
    assert target.evidence["role_contexts"]["ring_mining"]["fields"]["pad"]["value"] == "M"
    assert settings.required_pad == "L"


def test_reused_role_metadata_preserves_results_and_independent_options(conn, settings, monkeypatch):
    site(conn, with_ground=True)
    conn.execute("BEGIN IMMEDIATE")
    for market_id in (1002, 1003):
        _station(conn, market_id, 100, f"Synthetic Port {market_id}", "M")
        _market(conn, market_id, "platinum", 200_000, 40, 1)
        _market(conn, market_id, "iridium", 210_000, 40, 1)
    for market_id in (1001, 1002, 1003):
        _market(conn, market_id, "bromellite", 100_000, 40, 1)
    conn.execute("COMMIT")
    stored(
        conn,
        laser_mining=custom("laser_mining", 40, "M", methods=("laser",)),
        planetary_mining=custom(
            "planetary_mining", 200, "M", methods=("planetary",), vehicle=next(iter(RULES.rhino.vehicles))
        ),
    )
    original = candidates._role_option

    def without_reuse(option, station, context, rules, _cache=None):
        original(option, station, context, rules)

    with monkeypatch.context() as patch:
        patch.setattr(candidates, "_role_option", without_reuse)
        baseline = candidates.evaluate_one(conn, 100, "Synthetic Target", settings, RULES, now=NOW).as_row()
    result = candidates.evaluate_one(conn, 100, "Synthetic Target", settings, RULES, now=NOW)
    assert result.as_row() == baseline
    groups = {}
    for option in result.alternatives:
        groups.setdefault(option["role_context"]["role"], []).append(option)
    same_role = next(group for group in groups.values() if len(group) >= 2)
    untouched = deepcopy(same_role[1]["role_context"])
    same_role[0]["role_context"]["fields"]["capacity"]["value"] = -1
    same_role[0]["role_context"]["reasons"].append("synthetic")
    assert same_role[1]["role_context"] == untouched
    rejected = [option for option in result.evidence["rejected"] if option.get("role_context")]
    assert len(rejected) >= 2
    untouched_rejected = deepcopy(rejected[1]["role_context"])
    rejected[0]["role_context"]["fields"]["capacity"]["value"] = -2
    assert rejected[1]["role_context"] == untouched_rejected
    fresh = candidates.evaluate_one(conn, 100, "Synthetic Target", settings, RULES, now=NOW)
    assert fresh.as_row() == baseline
    stored(conn, laser_mining=custom("laser_mining", 70, "M", methods=("laser",)))
    changed = candidates.evaluate_one(conn, 100, "Synthetic Target", settings, RULES, now=NOW)
    ring = next(item for item in changed.alternatives if item["role_context"]["role"] == "laser_mining")
    assert ring["role_context"]["fields"]["capacity"]["value"] == 70
    assert same_role[1]["role_context"] == untouched


def test_acquisition_options_keep_independent_current_role_metadata(settings, monkeypatch):
    from tests.test_acquisition_mining_source import NOW as acquisition_now
    from tests.test_acquisition_mining_source import TARGET, setup_world

    conn = setup_world(settings)
    try:
        stored(conn, laser_mining=custom("laser_mining", 100, "L", methods=("laser",)))
        original = candidates._role_option

        def without_reuse(option, station, context, rules, _cache=None):
            original(option, station, context, rules)

        with monkeypatch.context() as patch:
            patch.setattr(candidates, "_role_option", without_reuse)
            baseline = candidates.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=acquisition_now).as_row()
        result = candidates.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=acquisition_now)
        assert result.as_row() == baseline and result.evidence.get("acquisition_source")
        same_role = [option for option in result.alternatives if option.get("role_context")]
        assert len(same_role) >= 2
        untouched = deepcopy(same_role[1]["role_context"])
        same_role[0]["role_context"]["fields"]["capacity"]["value"] = -1
        assert same_role[1]["role_context"] == untouched
    finally:
        conn.close()


@pytest.mark.parametrize("limited", (False, True))
@pytest.mark.parametrize("large_first", (False, True))
def test_shared_port_quotes_preserve_each_ships_hold_and_admission(conn, settings, limited, large_first):
    site(conn, pad="L")
    settings = replace(settings, min_demand=100)
    rules = replace(RULES, state_prices=replace(RULES.state_prices, demand_limits_sale=limited))
    stations = candidates._stations(conn, 100)
    shared = candidates._DestinationMarkets(
        conn, candidates._fixed_markets(stations, frozenset()), rules, settings, NOW, {}
    )

    def options(markets, role):
        return candidates._market_options(
            conn,
            stations,
            settings,
            rules,
            [{"ring": "1 A Ring", "class": "metallic", "key": "1 a ring"}],
            ["metallic"],
            NOW,
            None,
            {},
            "Synthetic Target",
            methods=frozenset({"laser"}),
            markets=markets,
            extraction_address=100,
            role_contexts={"ring_mining": role},
            role_metadata_cache=cache if markets is not None else None,
        )

    cache = {}
    ships = [(40, "M", ("laser",)), (200, "L", ("laser", "core"))]
    if large_first:
        ships.reverse()
    for capacity, pad, methods in ships:
        stored(conn, laser_mining=custom("laser_mining", capacity, pad, methods=methods))
        contexts = candidates._calculation_contexts(ship_role_reader.load(conn, settings, rules, NOW))
        rows, has_market, refused = options(shared, contexts["ring_mining"])
        assert (rows, has_market, refused) == options(None, contexts["ring_mining"])
        assert has_market and len(rows) == 1
        sale = rows[0]
        assert sale["role_admitted"] and sale["capacity"] == capacity
        assert sale["role_context"]["fields"]["pad"]["value"] == pad
        assert sale["market_usable"] is (not limited or capacity == 40)
        assert sale["demand_share"] == (40 / capacity if limited else 1.0)
    assert len(shared.templates) == (2 if limited else 1)
    assert len(shared.quotes) == 1


def test_documented_market_with_only_nonmining_goods_keeps_its_market_status(conn, settings):
    site(conn, with_ring=False)
    _market(conn, 1001, "tea", 1500, 20, 1)
    stations = candidates._stations(conn, 100)
    options, known, refused = candidates._market_options(
        conn, stations, settings, RULES, [], [], NOW, None, {}, "Synthetic Target"
    )
    assert known and not options and not refused


def test_selected_core_role_keeps_mining_only_rate_without_claiming_a_loop(conn, settings, monkeypatch):
    _system(conn, 108, "Synthetic Core Role", "Li Yong-Rui", "Fortified")
    _station(conn, 1081, 108, "Synthetic Port", "M")
    _ring(
        conn,
        108,
        "Synthetic Core Role",
        1,
        "Synthetic Core Role 1",
        [("Synthetic Core Role 1 A Ring", "eRingClass_MetalRich")],
    )
    _market(conn, 1081, "painite", 115940, 3000, 2)
    stored(conn, laser_mining=custom("laser_mining", 40, "M", methods=("core",)))
    calibration = score.Calibration(tons_per_hour={"core": 42}, session_samples={"core": RULES.score.min_samples})
    monkeypatch.setattr(candidates.scoring, "calibrate", lambda *args, **kwargs: calibration)
    result = candidates.evaluate_one(
        conn, 108, "Synthetic Core Role", settings, RULES, now=NOW, methods=frozenset({"core"})
    )
    option = next(item for item in result.alternatives if item["commodity"] == "painite")
    assert option["role_admitted"] and option["method"] == "core"
    assert result.merit_score["tons_per_hour"]["value"] == 42
    assert result.merit_score["merits_per_hour_mining"] is not None
    assert result.merits_per_hour_est is None and result.merit_score["loop_share"] is None


def test_ring_and_ground_options_use_their_own_holds_and_pad_before_demand_shares(conn, settings):
    site(conn, with_ground=True)
    stored(
        conn,
        laser_mining=custom("laser_mining", 40, "L", methods=("laser",)),
        planetary_mining=custom(
            "planetary_mining", 200, "M", reserves=20, methods=("planetary",), vehicle=next(iter(RULES.rhino.vehicles))
        ),
    )
    adjusted = replace(RULES, state_prices=replace(RULES.state_prices, demand_limits_sale=True))
    snapshot = ship_role_reader.load(conn, settings, adjusted, NOW)
    contexts = candidates._calculation_contexts(snapshot)
    rows, _, _ = candidates._market_options(
        conn,
        candidates._stations(conn, 100),
        settings,
        adjusted,
        [{"ring": "1 A Ring", "class": "metallic", "key": "1 a ring"}],
        ["metallic"],
        NOW,
        None,
        {},
        "Synthetic Target",
        methods=frozenset({"laser", "planetary"}),
        bodies=candidates._bodies(conn, 100, "Synthetic Target"),
        role_contexts=contexts,
    )
    ring = next(item for item in rows if item["commodity"] == "platinum")
    ground = next(item for item in rows if item["commodity"] == "iridium" and item["method"] == "planetary")
    assert ring["capacity"] == 40 and ring["demand_share"] == 1.0 and not ring["role_admitted"]
    assert ground["capacity"] == 180 and ground["demand_share"] == pytest.approx(40 / 180)
    assert ground["role_admitted"] and ground["role_context"]["role"] == "planetary_mining"
    assert not ring["usable"]  # physical station M cannot serve this role's L pad.


def test_acquisition_ground_range_uses_the_selected_buyers_demand_and_same_return(conn, settings, monkeypatch):
    from tests.test_rhino import SUPPORT, TARGET, _possible_ground_world

    _possible_ground_world(conn)
    repo.save_ground_spot(
        conn,
        None,
        SUPPORT,
        "Appui 1",
        4,
        -12.5,
        33.25,
        json.dumps([{"commodity": "monazite", "count": 2}]),
        None,
        None,
        _ago(1),
    )
    _market(conn, TARGET * 10 + 1, "monazite", 600_000, 100, 0.5)
    _station(conn, TARGET * 10 + 2, TARGET, "Second Buyer", "L")
    _market(conn, TARGET * 10 + 2, "monazite", 450_000, 160, 0.5)
    conn.commit()
    stored(conn, planetary_mining=custom("planetary_mining", 200, vehicle="mev_rhino", methods=("planetary",)))
    monkeypatch.setattr(loops, "_declared_route", lambda origin, *args: loops._Route(origin, 1800, "C", "30 min"))
    settings = replace(settings, min_demand=1)

    def evaluate(limited):
        rules = replace(RULES, state_prices=replace(RULES.state_prices, demand_limits_sale=limited))
        return candidates.evaluate_one(
            conn,
            TARGET,
            "Cible",
            settings,
            rules,
            now=NOW,
            methods=frozenset({"planetary"}),
            commodities=frozenset({"monazite"}),
        )

    unlimited, limited = evaluate(False), evaluate(True)
    assert unlimited.best_station == "Suri Keep" and limited.best_station == "Second Buyer"
    assert candidates._mining_receipt_admits_decision(limited.evidence, limited.merits_per_hour_est)
    baseline = next(option for option in unlimited.alternatives if option["station"] == "Second Buyer")
    selected = next(option for option in limited.alternatives if option["station"] == limited.best_station)
    assert selected["merits_per_hour"] == limited.merits_per_hour_est == round(baseline["merits_per_hour"] * 0.8, 1)
    (route,) = limited.evidence["ground_routes"]
    assert (route["site"], route["source_system"], route["station"]) == ("1", "Appui", limited.best_station)
    assert route["merits_per_hour"] == limited.merits_per_hour_est
    placement = route["ground_placement"]
    assert placement == selected["ground_placement"] == limited.merit_score["ground_placement"]
    assert (placement["low_rigs"], placement["rank_rigs"], placement["high_rigs"]) == (1, 2.5, 3)
    assert placement["low_rate"] < selected["merits_per_hour"] < placement["high_rate"]
    for field in ("low_rate", "high_rate"):
        assert placement[field] == round(baseline["ground_placement"][field] * 0.8, 1)

    monkeypatch.setattr(loops, "_declared_route", lambda *args: None)
    unknown_trip = evaluate(True)
    assert unknown_trip.merits_per_hour_est is None
    (route,) = unknown_trip.evidence["ground_routes"]
    assert route["merits_per_hour"] is None and route["ground_placement"]["rank_rigs"] == 2.5
    assert route["ground_placement"]["low_rate"] is None and route["ground_placement"]["high_rate"] is None


def test_local_ground_routes_keep_each_documented_body_and_ore_beyond_six_sales(conn, settings, monkeypatch):
    from tests.test_rhino import SUPPORT, _possible_ground_world

    _possible_ground_world(conn)
    # A witnessed mineral also counts on an unexpected body class and before a scan.
    repo.upsert_body(conn, SUPPORT, "Appui", 7, "Appui 4", "Icy body", "icy", True, 115, 0.2, _ago(3), "test")
    repo.upsert_body(conn, SUPPORT, "Appui", 8, "Appui 5", "Rocky body", "rocky", True, 166, 0.2, _ago(3), "test")
    for body, minerals in (
        ("Appui 1", ("monazite",)),
        ("Appui 4", ("serendibite", "monazite")),
        ("Appui 8", ("serendibite",)),
        ("Appui", ("serendibite",)),
    ):
        repo.save_ground_spot(
            conn,
            None,
            SUPPORT,
            body,
            4,
            -12.5,
            33.25,
            json.dumps([{"commodity": ore, "count": 2} for ore in minerals]),
            None,
            None,
            _ago(1),
        )
    for number in range(8):
        port = SUPPORT * 10 + number
        _station(conn, port, SUPPORT, f"Buyer {number}", "L")
        _market(conn, port, "monazite", 600_000 - 1_000 * number, 200, 1)
    _market(conn, SUPPORT * 10 + 3, "serendibite", 375_000, 200, 1)
    conn.commit()
    stored(conn, planetary_mining=custom("planetary_mining", 200, vehicle="mev_rhino", methods=("planetary",)))
    monkeypatch.setattr(candidates, "rhino_trip", lambda *args: score.Factor(600, "toi", "10 min"))
    result = candidates.evaluate_one(
        conn,
        SUPPORT,
        "Appui",
        settings,
        RULES,
        now=NOW,
        methods=frozenset({"planetary"}),
        commodities=frozenset({"serendibite", "monazite"}),
    )
    assert result.best_commodity == "monazite" and result.best_station == "Buyer 0"
    assert all(option["commodity"] == "monazite" for option in result.alternatives)
    routes = {(route["site"], route["commodity"]): route for route in result.evidence["ground_routes"]}
    assert set(routes) == {("1", "monazite"), ("4", "monazite"), ("4", "serendibite"), ("8", "serendibite")}
    secondary = routes["4", "serendibite"]
    assert secondary["station"] == "Buyer 3" and secondary["score_confidence"] == "C"
    assert (
        secondary["ground_placement"]["low_rate"]
        < secondary["merits_per_hour"]
        < secondary["ground_placement"]["high_rate"]
    )
    assert secondary["merits_per_hour"] < result.merits_per_hour_est
    first = result.evidence["mining_basket_receipt"]["selected"]["site"]
    assert routes[first, "monazite"]["ground_placement"] == result.merit_score["ground_placement"]
    assert routes[first, "monazite"]["merits_per_hour"] == result.merits_per_hour_est

    snapshot = ship_role_reader.load(conn, settings, RULES, NOW)
    physical = []
    for number, model, hold in ((7, "python", 100), (8, "anaconda", 240)):
        role = ship_roles.resolve_role(custom("planetary_mining", hold, methods=("planetary",), vehicle="mev_rhino"))
        fields = dict(role.fields)
        fields["model"] = ship_roles.EvidenceValue(model, "observed")
        role = replace(
            role, mode="automatic", ship_key=("dataset", "pilot", number, "acquired"), fields=tuple(fields.items())
        )
        ship = ship_roles.FleetShip(model, str(number), "observed", (), "native_tools")
        physical.append(ship_roles.RoleEvaluationContext(role, "planetary_mining", model, ship))
    snapshot = replace(snapshot, fleet_planetary=tuple(physical), fleet_assignments=("planetary_mining",))
    result = candidates.evaluate_one(
        conn,
        SUPPORT,
        "Appui",
        settings,
        RULES,
        now=NOW,
        methods=frozenset({"planetary"}),
        commodities=frozenset({"serendibite", "monazite"}),
        role_snapshot=snapshot,
    )
    receipts = result.evidence["mining_ship_options"]
    for outfit in physical:
        ship_routes = [
            route for route in result.evidence["ground_routes"] if route["ship_fingerprint"] == outfit.fingerprint
        ]
        assert {(r["site"], r["commodity"]) for r in ship_routes} == set(routes)
        own = next(ship for ship in receipts if ship["fingerprint"] == outfit.fingerprint)
        best = max(ship_routes, key=lambda route: route["merits_per_hour"])
        assert own["merits_per_hour"] == best["merits_per_hour"]
        assert own["ground_placement"] == best["ground_placement"]
    assert receipts[0]["merits_per_hour"] > receipts[1]["merits_per_hour"]


def test_ground_baskets_and_paid_merits_stay_with_their_own_body(conn, settings):
    from tests.test_rhino import SUPPORT, _possible_ground_world

    _possible_ground_world(conn, monazite_tons=93)
    repo.upsert_body(conn, SUPPORT, "Appui", 7, "Appui 4", "Rocky body", "rocky", True, 115, 0.2, _ago(3), "test")
    repo.save_ground_spot(
        conn,
        None,
        SUPPORT,
        "Appui 4",
        4,
        -12.5,
        33.25,
        json.dumps([{"commodity": "monazite", "count": 1}]),
        None,
        None,
        _ago(1),
    )
    conn.execute(
        "INSERT INTO sales (sale_id,event_id,visit_id,session_id,system_address,star_system,sold_at,commodity,tons,mined,merits)"
        " VALUES (2,1,1,2,?,'Appui',?,'monazite',93,1,42)",
        (SUPPORT, _ago(2)),
    )
    conn.commit()
    measured = trials.summarize(conn, SUPPORT, vehicle=True, commodity="monazite", body_name="Appui 1")
    other = trials.summarize(conn, SUPPORT, vehicle=True, commodity="monazite", body_name="Appui 4")
    assert measured.refined == {"thortveitite": 35, "monazite": 93} and measured.merits == 42
    assert other.refined == {} and other.merits == other.sales == 0
    bodies = candidates._bodies(conn, SUPPORT, "Appui", RULES)
    summary = trials.summarize(conn, SUPPORT, vehicle=True)
    memo = {}
    for body in bodies:
        option = {
            "body": body,
            "commodity": "monazite",
            "method": "planetary",
            "ground_tons": body["refined"].get("monazite", 0),
        }
        local, scope, basket = candidates._local_summary(conn, SUPPORT, option, summary, RULES, memo)
        if body["short"] == "1":
            assert scope == "commodity" and basket and local.merits == 42
        elif body["short"] == "4":
            assert scope == "family" and not basket and local.refined == {} and local.merits == 0

    # The derivation links a pooled sale to the last session to refine the
    # mineral. Its tonnage and paid merits remain true at system level only.
    conn.execute(
        "INSERT INTO mining_sessions (session_id,visit_id,system_address,star_system,body_name,started_at,ended_at,"
        "end_reason,duration_s,tons,refined,prospected,prospect_summary,prospectors,collectors,tools,vehicle,collections,rigs)"
        " SELECT 3,visit_id,system_address,star_system,'Appui 4',?,?,'return',800,45,?,0,'{}',0,0,tools,vehicle,6,2"
        " FROM mining_sessions WHERE session_id=2",
        (_ago(3), _ago(2.5), json.dumps({"monazite": 45})),
    )
    conn.execute("UPDATE sales SET session_id=3 WHERE sale_id=2")
    assert trials.summarize(conn, SUPPORT).merits == 42
    assert all(trials.summarize(conn, SUPPORT, body_name=name).merits == 0 for name in ("Appui 1", "Appui 4"))
    conn.execute("UPDATE sales SET tons=25 WHERE sale_id=2")
    assert trials.summarize(conn, SUPPORT, body_name="Appui 4").merits == 0
    conn.execute(
        "INSERT INTO sales (sale_id,event_id,visit_id,session_id,system_address,star_system,sold_at,commodity,tons,mined,merits)"
        " VALUES (1,1,1,2,?,'Appui',?,'monazite',93,1,70)",
        (SUPPORT, _ago(3.2)),
    )
    assert trials.summarize(conn, SUPPORT, body_name="Appui 4").merits == 42
    assert trials.summarize(conn, SUPPORT, body_name="Appui 1").merits == 70
    other_ore = {"body": bodies[0], "commodity": "serendibite", "method": "planetary", "ground_tons": 0}
    measured, scope, basket = candidates._local_summary(conn, SUPPORT, other_ore, summary, RULES, {})
    assert measured.sold_tons == measured.merits == 0 and scope == "family" and not basket


def test_personal_ground_proof_adds_unscanned_hostile_sites_to_the_ranking_universe(conn, settings):
    methods = frozenset({"planetary"})
    for address, body, deposits in (
        (100, "One 3", [{"commodity": "serendibite"}]),
        (200, "Two", [{"commodity": "serendibite"}]),
        (300, "Three 3", []),
    ):
        name = {100: "One", 200: "Two", 300: "Three"}[address]
        _system(conn, address, name, "Li Yong-Rui", "Fortified", 20.0)
        _station(conn, address + 1, address, "Market", "L")
        repo.save_ground_spot(conn, None, address, body, 1, 1, 1, json.dumps(deposits), None, None, _ago(1))
    _system(conn, 400, "Compatible", "Li Yong-Rui", "Fortified", 20.0)
    _station(conn, 401, 400, "Port", "L")
    repo.upsert_body(conn, 400, "Compatible", 2, "Compatible 2", "Rocky body", "rocky", True, 100, 0.2, _ago(1), "test")
    assert candidates._universe(conn, methods, settings, RULES) == {100: "One"}


def test_coproducts_follow_the_carrying_ships_pad_and_demand_floor(conn, settings):
    site(conn, with_ground=True)
    conn.execute("BEGIN IMMEDIATE")
    for port, pad, price, demand in ((1002, "L", 220_000, 40), (1003, "L", 190_000, 250)):
        _station(conn, port, 100, f"Port {port}", pad)
        _market(conn, port, "iridium", price, demand, 1)
    conn.commit()
    stored(
        conn,
        laser_mining=custom("laser_mining", 400, "L", methods=("laser",)),
        planetary_mining=custom(
            "planetary_mining", 80, "M", methods=("planetary",), vehicle=next(iter(RULES.rhino.vehicles))
        ),
    )
    adjusted = replace(RULES, state_prices=replace(RULES.state_prices, demand_limits_sale=True))
    settings = replace(settings, min_demand=500)
    contexts = candidates._calculation_contexts(ship_role_reader.load(conn, settings, adjusted, NOW))
    rows, _, _ = candidates._market_options(
        conn,
        candidates._stations(conn, 100),
        settings,
        adjusted,
        [{"ring": "1 A Ring", "class": "metallic", "key": "1 a ring"}],
        ["metallic"],
        NOW,
        None,
        {},
        "Synthetic Target",
        methods=frozenset({"laser", "planetary"}),
        bodies=candidates._bodies(conn, 100, "Synthetic Target"),
        role_contexts=contexts,
    )
    calibration = score.calibrate(conn, adjusted)
    for row in rows:
        row["merits_per_ton"] = score.option_merits_per_ton(row["sell_price"], calibration, adjusted, 0.0)
    pools = candidates._sale_pools(rows, contexts, settings, adjusted)
    basket = trials.TrialSummary(sessions=1, refined={"iridium": 4})
    assert candidates._basket_plan(basket, pools[True])["iridium"]["market_id"] == 1002
    assert candidates._basket_plan(basket, pools[False])["iridium"]["market_id"] == 1003
    assert {o["market_id"] for o in pools[False]} == {1003}


def test_station_drone_services_follow_each_market_for_ring_and_ground_options(conn, settings):
    site(conn, with_ground=True)
    conn.execute("BEGIN IMMEDIATE")
    for market_id, name, services in (
        (1001, "Synthetic Port", '["Restock"]'),
        (1002, "No Restock", '["Dock"]'),
        (1003, "Unknown Services", None),
    ):
        if market_id != 1001:
            _station(conn, market_id, 100, name, "M")
            _market(conn, market_id, "platinum", 200_000, 40, 1)
            _market(conn, market_id, "iridium", 210_000, 40, 1)
        conn.execute("UPDATE stations SET services = ? WHERE market_id = ?", (services, market_id))
    conn.commit()

    def options_for_system():
        options, _, _ = candidates._market_options(
            conn,
            candidates._stations(conn, 100),
            settings,
            RULES,
            [{"ring": "1 A Ring", "class": "metallic", "key": "1 a ring"}],
            ["metallic"],
            NOW,
            None,
            {},
            "Synthetic Target",
            methods=frozenset({"laser", "planetary"}),
            bodies=candidates._bodies(conn, 100, "Synthetic Target"),
        )
        return options

    options = options_for_system()
    expected = {1001: True, 1002: False, 1003: None}
    for market_id, rearm in expected.items():
        station_options = [item for item in options if item["market_id"] == market_id]
        assert {item["method"] for item in station_options} == {"laser", "planetary"}
        assert all(item["rearm"] is rearm for item in station_options)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE stations SET services = ? WHERE market_id = ?", ('["Dock"]', 1001))
    conn.commit()
    assert all(item["rearm"] is False for item in options_for_system() if item["market_id"] == 1001)


@pytest.mark.parametrize("capacity,reserves,pad", [(None, 0, "M"), (200, None, "M"), (200, 0, None), (0, 0, "M")])
def test_explicit_unknown_or_zero_never_borrows_current_capacity_or_pad(conn, settings, capacity, reserves, pad):
    site(conn)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, repo.CARGO_CAPACITY_META_KEY, "999")
    conn.execute("COMMIT")
    stored(conn, laser_mining=custom("laser_mining", capacity, pad, reserves=reserves, methods=("laser",)))
    result = candidates.evaluate_one(conn, 100, "Synthetic Target", settings, RULES, now=NOW)
    option = next(item for item in result.alternatives if item["commodity"] == "platinum")
    assert option["capacity"] == (capacity if capacity is not None and reserves == 0 else None)
    assert not option["usable"] and not option["role_admitted"]
    assert result.best_commodity is None and result.merits_per_hour_est is None
    assert result.evidence["cargo_capacity"] == 999  # factual physical cargo owner stays separate.


def context(role, capacity, *, pad="M", loaded=None, empty=None, reference=None, reserves=0):
    document = ship_roles.convert_legacy()
    resolved = ship_roles.resolve_role(
        custom(role, capacity, pad, reserves=reserves, loaded=loaded, empty=empty, reference=reference)
    )
    if role == "medium_cargo":
        document = replace(
            document,
            assignments=tuple(
                (key, "medium_cargo" if key == "flood" else value) for key, value in document.assignments
            ),
        )
        return ship_roles.evaluation_context(resolved, "flood", document)
    return ship_roles.evaluation_context(resolved, "power_transport", document)


def loop_context(conn, role):
    base = loops.LoopContext(
        conn,
        power="Arissa Lavigny-Duval",
        own=[loops.Place(1, "Synthetic Origin", (0, 0, 0), "Stronghold")],
        capacity=999,
        required_pad="L",
        max_age_hours=720,
        now=NOW,
    )
    return base.for_role(role)


def test_explicit_loop_cannot_borrow_a_fast_measured_trip_or_another_models_jump_range(conn):
    role = context("bulk_cargo", 100)
    selected = loop_context(conn, role)
    measures = loops.LoopMeasures(
        jump_seconds=(60.0, 3), stop_seconds=(120.0, 3), jump_ranges={"unrelated_ship": 200.0}
    )
    target = loops.Target(loops.Place(2, "Synthetic Target", (100, 0, 0)), "undermining", "Li Yong-Rui")
    assert selected.capacity == 100 and selected.required_pad == "M" and selected.ship is None
    assert selected.route(selected.own[0], 100.0, target, measures) is None


def test_declared_loop_uses_the_selected_load_bound_and_separate_return_range(conn):
    role = context("bulk_cargo", 100, loaded=20, empty=50, reference=100)
    selected = loop_context(conn, role)
    measures = loops.LoopMeasures(
        jump_seconds=(60.0, 3), stop_seconds=(120.0, 3), jump_ranges={"unrelated_ship": 200.0}
    )
    target = loops.Target(loops.Place(2, "Synthetic Target", (100, 0, 0)), "undermining", "Li Yong-Rui")
    route = selected.route(selected.own[0], 100.0, target, measures)
    assert route.seconds == 7 * 60 + 2 * 120 and route.grade == "C"
    assert "sous hypothèse" in route.text and "route réelle inconnue" in route.text
    overloaded = loop_context(conn, context("bulk_cargo", 101, loaded=20, empty=50, reference=100))
    assert overloaded.route(overloaded.own[0], 100.0, target, measures) is None


def test_two_roles_share_physical_quote_reads_but_admit_their_own_pad(conn, monkeypatch):
    statements = []
    monkeypatch.setattr(repo, "station_offers", lambda conn, address: statements.append(address) or [])
    base = loop_context(conn, context("bulk_cargo", 100, pad="L"))
    other = base.for_role(context("medium_cargo", 20, pad="M"))
    assert base._offers(100) == other._offers(100) == []
    assert statements == [100] and base.required_pad == "L" and other.required_pad == "M"


def test_different_transport_and_flood_roles_cannot_make_one_combined_loop(conn, monkeypatch):
    transport = loop_context(conn, context("bulk_cargo", 100))
    flood = transport.for_role(context("medium_cargo", 20))
    target = loops.Target(loops.Place(2, "Synthetic Target", (100, 0, 0)), "undermining", "Li Yong-Rui")
    returned = loops.LoopLine(loops.TRANSPORT, "Opaque transport", 100, "C", "Opaque received fact")
    monkeypatch.setattr(loops, "_transport_line", lambda *args: (returned, {"route": object()}))
    monkeypatch.setattr(
        loops,
        "_flood_line",
        lambda *args: loops.LoopLine(loops.FLOOD, "Opaque flood", 200, "C", "Opaque received fact"),
    )
    monkeypatch.setattr(flood, "quotes", lambda *args: [loops.Offer("biowaste", 10, "Synthetic Port")])
    lines = loops.loop_lines(target, transport, RULES, score.Calibration(), flood_context=flood)
    assert [line.key for line in lines] == [loops.TRANSPORT, loops.FLOOD]


def test_calibration_comparison_uses_selected_equipment_instead_of_current_meta(conn):
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, repo.SHIP_META_KEY, "physical_ship")
    repo.set_meta(conn, repo.TOOLS_META_KEY, "miningtoolv2_large")
    conn.execute("COMMIT")
    document = ship_roles.convert_legacy()
    config = custom("laser_mining", 100, methods=("laser",))
    config = replace(config, overrides=(*config.overrides, ("tools", ship_roles.EvidenceValue("laser_medium", "user"))))
    selected = ship_roles.evaluation_context(ship_roles.resolve_role(config), "ring_mining", document)
    calibration = score.calibrate(conn, RULES, mining_context=selected)
    assert calibration.tools == "laser_medium" and calibration.comparison_fingerprint == selected.fingerprint
    assert calibration.ship is None
    assert repo.get_meta(conn, repo.TOOLS_META_KEY) == "miningtoolv2_large"


def test_foreign_site_rate_remains_dated_history_without_becoming_selected_outfit_rate():
    config = custom("laser_mining", 100, methods=("laser",))
    selected = ship_roles.evaluation_context(
        ship_roles.resolve_role(config), "ring_mining", ship_roles.convert_legacy()
    )
    historical = trials.TrialSummary(
        sessions=2, tons=1000, mining_seconds=3600, paired_sales=1, merits=100, merits_tons=1000
    )
    historical.loops, historical.loop_seconds, historical.loop_merits = 1, 3600, 100
    calibration = score.Calibration(tons_per_hour={"asteroid": 50}, session_samples={"asteroid": 3})
    result = score.score_candidate(
        200_000, "laser", historical, calibration, RULES, hotspot=True, role_context=selected
    )
    assert result.tons_per_hour.value == 50 and result.tons_per_hour.source != "site"
    assert result.confidence == "C" and result.measured is not None
    assert result.measured["merits_per_hour"] == 100


def test_ranking_fingerprint_excludes_reserved_rare_role_but_tracks_transport_assignment(conn, settings):
    stored(conn, laser_mining=custom("laser_mining", 40, methods=("laser",)))
    first = ship_role_reader.load(conn, settings, RULES, NOW)
    stored(
        conn,
        laser_mining=custom("laser_mining", 40, methods=("laser",)),
        long_range_cargo=custom("long_range_cargo", 200),
    )
    second = ship_role_reader.load(conn, settings, RULES, NOW)
    assert first.fingerprint != second.fingerprint
    assert candidates.ranking_role_fingerprint(first) == candidates.ranking_role_fingerprint(second)
    document = replace(
        second.document,
        assignments=tuple(
            (key, "medium_cargo" if key == "flood" else value) for key, value in second.document.assignments
        ),
    )
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, ship_role_reader.META_KEY, ship_roles.dump_roles(document))
    conn.execute("COMMIT")
    third = ship_role_reader.load(conn, settings, RULES, NOW)
    assert candidates.ranking_role_fingerprint(second) != candidates.ranking_role_fingerprint(third)
    assert first.context("ring_mining").fingerprint == third.context("ring_mining").fingerprint


def test_one_role_read_and_one_calibration_serve_two_real_systems(conn, settings, monkeypatch):
    site(conn)
    conn.execute("BEGIN IMMEDIATE")
    _system(conn, 200, "Other Synthetic Target", "Li Yong-Rui", "Fortified", 30.0)
    _station(conn, 2001, 200, "Other Synthetic Port", "M")
    _ring(conn, 200, "Other Synthetic Target", 4, "Other Synthetic Target 1", [("Other A Ring", "eRingClass_Metalic")])
    repo.upsert_ring_signals(
        conn, 200, "Other Synthetic Target", 4, "Other A Ring", {"platinum": 1}, _ago(1), "synthetic"
    )
    _market(conn, 2001, "platinum", 200_000, 400, 1)
    conn.execute("COMMIT")
    stored(conn, laser_mining=custom("laser_mining", 40, methods=("laser",)))
    original_load, original_calibrate = ship_role_reader.load, score.calibrate
    reads, calibrations = [], []

    def load(*args, **kwargs):
        reads.append(1)
        return original_load(*args, **kwargs)

    def calibrate(*args, **kwargs):
        calibrations.append(1)
        return original_calibrate(*args, **kwargs)

    def sale_evidence_not_used(rows):
        raise AssertionError("Destination scoring opened historical market evidence")

    monkeypatch.setattr(score, "_native_market_sales", sale_evidence_not_used)
    monkeypatch.setattr(ship_role_reader, "load", load)
    monkeypatch.setattr(score, "calibrate", calibrate)
    result = candidates.generate(conn, settings, RULES, now=NOW)
    assert {100, 200} <= {candidate.system_address for candidate in result}
    assert reads == calibrations == [1]
    assert len({candidate.evidence["role_fingerprint"] for candidate in result}) == 1


def test_role_methods_expand_old_preferences_but_an_explicit_request_filters_the_union(conn, settings):
    site(conn, with_ground=True)
    stored(
        conn,
        laser_mining=custom("laser_mining", 40, methods=("laser",)),
        planetary_mining=custom(
            "planetary_mining", 200, methods=("planetary",), vehicle=next(iter(RULES.rhino.vehicles))
        ),
    )
    settings = replace(settings, mining_methods=frozenset({"laser"}))
    result = candidates.evaluate_one(conn, 100, "Synthetic Target", settings, RULES, now=NOW)
    assert set(result.mining_methods) == {"laser", "planetary"}
    assert any(option["method"] == "planetary" for option in result.alternatives)
    filtered = candidates.evaluate_one(
        conn, 100, "Synthetic Target", settings, RULES, now=NOW, methods=frozenset({"laser"})
    )
    assert filtered.mining_methods == ["laser"]
    assert all(option["method"] != "planetary" for option in filtered.alternatives)
    assert settings.mining_methods == frozenset({"laser"})


def test_store_precondition_admits_under_the_write_lock_and_preserves_the_previous_run_on_refusal(
    conn, settings, monkeypatch
):
    monkeypatch.setattr(candidates, "now_iso", lambda: "2026-09-14T20:00:00Z")
    previous = candidates.store(conn, settings, [candidates.Candidate(1, "Previous Synthetic Target")], {})
    before = [dict(row) for row in repo.latest_candidates(conn, previous)]
    expected = repo.get_meta(conn, ship_role_reader.META_KEY)
    writer = db.connect(settings.db_path)
    callbacks = []
    try:
        writer.execute("PRAGMA busy_timeout=0")
        writer.execute("BEGIN IMMEDIATE")
        repo.set_meta(
            writer, ship_role_reader.META_KEY, ship_roles.dump_roles(ship_roles.convert_legacy(mining_capacity=64))
        )
        writer.execute("COMMIT")

        def admission(locked):
            assert locked is conn and locked.in_transaction
            assert repo.latest_candidate_run(locked)["run_id"] == previous
            # BEGIN IMMEDIATE is already held, not merely a deferred read transaction.
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                writer.execute("BEGIN IMMEDIATE")
            callbacks.append(1)
            if repo.get_meta(locked, ship_role_reader.META_KEY) != expected:
                raise candidates.CandidateSelectionChanged("Synthetic role changed before storage")

        with pytest.raises(candidates.CandidateSelectionChanged, match="role changed"):
            candidates.store(
                conn,
                settings,
                [candidates.Candidate(2, "New Synthetic Target")],
                {},
                precondition=admission,
            )
        assert callbacks == [1] and not conn.in_transaction
        assert conn.execute("SELECT COUNT(*) FROM candidate_runs").fetchone()[0] == 1
        assert repo.latest_candidate_run(conn)["run_id"] == previous
        assert [dict(row) for row in repo.latest_candidates(conn, previous)] == before
    finally:
        writer.close()


def fleet_outfit(number, model, pad, capacity):
    config = custom("laser_mining", capacity, pad, methods=("laser",))
    role = ship_roles.resolve_role(config)
    fields = dict(role.fields)
    fields["model"] = ship_roles.EvidenceValue(model, "observed")
    role = replace(
        role, mode="automatic", ship_key=("dataset", "commander", number, "acquired"), fields=tuple(fields.items())
    )
    physical = ship_roles.FleetShip(model.title(), str(number), "observed", (("laser_medium", number),), "native_tools")
    return ship_roles.RoleEvaluationContext(role, "ring_mining", model, physical)


def test_fleet_estimates_share_rates_without_reading_market_capture_payloads(conn, settings, monkeypatch):
    site(conn)
    snapshot = replace(
        ship_role_reader.load(conn, settings, RULES, NOW),
        fleet_mining=(fleet_outfit(1, "python", "M", 48), fleet_outfit(2, "lakonminer", "L", 240)),
    )

    def unexpected_sale_evidence(rows):
        raise AssertionError("Fleet scoring opened historical market evidence")

    monkeypatch.setattr(score, "_native_market_sales", unexpected_sale_evidence)
    candidate = candidates.evaluate_one(conn, 100, "Synthetic Target", settings, RULES, now=NOW, role_snapshot=snapshot)
    assert candidate.system_address == 100
    assert {item["model"] for item in candidate.evidence["mining_ship_options"]} == {"python", "lakonminer"}


def test_fleet_competition_keeps_one_system_own_sale_and_ship_after_rerank(conn, settings, monkeypatch):
    site(conn)
    conn.execute("BEGIN IMMEDIATE")
    _system(conn, 200, "Large target", "Li Yong-Rui", "Fortified", 30.0)
    _station(conn, 2001, 200, "Large port", "L")
    _ring(conn, 200, "Large target", 4, "Large target 1", [("Large target A Ring", "eRingClass_Metalic")])
    repo.upsert_ring_signals(conn, 200, "Large target", 4, "Large target A Ring", {"platinum": 1}, _ago(1), "test")
    _market(conn, 2001, "platinum", 250_000, 4000, 1)
    conn.execute("COMMIT")
    base = ship_role_reader.load(conn, settings, RULES, NOW)

    small = fleet_outfit(1, "python", "M", 48)
    big = fleet_outfit(2, "lakonminer", "L", 240)
    big = replace(big, fleet_ship=replace(big.fleet_ship, equipment="proposed"))
    unknown = fleet_outfit(3, "anaconda", "L", None)
    snapshot = replace(base, fleet_mining=(small, big, unknown), fleet_assignments=("ring_mining",))

    def calibrations(conn, rules, contexts, *, power=None, base=None):
        return {
            c.fingerprint: score.Calibration(
                tons_per_hour={"asteroid": 100 if c == small else 500},
                session_samples={"asteroid": 6},
                comparison_fingerprint=c.fingerprint,
                mining_rate_basis="model_tools",
                local_trip=score.LocalTrip(0.0, 3, ("lakonminer",), "model_tools", 3) if c == big else None,
            )
            for c in contexts
        }

    monkeypatch.setattr(score, "fleet_calibrations", calibrations)
    selected = frozenset({candidates.MINING_ACTIVITY})
    conn.execute("BEGIN IMMEDIATE")
    repo.set_chosen_activities(conn, selected)
    conn.execute("COMMIT")
    physical_queries = []
    conn.set_trace_callback(
        lambda sql: (
            physical_queries.append(sql)
            if "FROM market_observations WHERE is_latest = 1 AND market_id IN" in sql
            else None
        )
    )
    rows = candidates.generate(conn, settings, RULES, now=NOW, role_snapshot=snapshot)
    conn.set_trace_callback(None)
    assert len(rows) == len({row.system_address for row in rows})
    assert len(physical_queries) == 2
    for address, expected in ((100, small), (200, big)):
        item = next(c for c in rows if c.system_address == address)
        single = candidates.evaluate_one(
            conn, address, None, settings, RULES, now=NOW, activities=selected, role_snapshot=snapshot
        )
        for candidate in (item, single):
            winner = candidate.evidence["activity_ships"][candidates.MINING_ACTIVITY]
            options = candidate.evidence["mining_ship_options"]
            assert options[0] == winner
            assert winner["ship_key"] == expected.role.ship_key
            # Same full mining-time estimate; only the observed zero-duration
            # trip establishes that all of the cycle can be spent mining.
            expected_share = 1.0 if expected is big else None
            assert candidate.merit_score["loop_share"] == winner["loop_share"] == expected_share
            assert candidate.merit_score["merits_per_hour_mining"] == winner["merits_per_hour"]
            assert (winner["station"], winner["commodity"]) == (candidate.best_station, candidate.best_commodity)
            assert candidate.evidence["mining_role"]["fingerprint"] == expected.fingerprint
            if expected is big:
                assert winner["equipment"] == "proposed" and winner["confidence"] == "C"
            assert candidate.evidence["best_ship_sort"] == expected.fingerprint
            assert winner["sell_price"] == candidate.best_sell_price == (200000 if address == 100 else 250000)
            assert candidate.best_method == "laser"
            assert candidate.merits_per_hour_est == winner["merits_per_hour"] > 0
            assert candidates._mining_receipt_admits_decision(candidate.evidence, winner["merits_per_hour"])
            assert next(o for o in options if o["fingerprint"] == "anaconda")["reason"] == "useful_capacity_unknown"
            assert winner["throughput"] > 0 and winner["tool_counts"] == expected.fleet_ship.tool_counts
            assert candidate.evidence["role_fingerprint"] == candidates.ranking_role_fingerprint(snapshot)
            candidates.apply_activity_choice(candidate, frozenset({"bounty_hunting"}))
            assert candidate.evidence["best_ship_sort"] is None
        if address == 100:
            assert next(o for o in options if o["fingerprint"] == "lakonminer")["reason"] == "no_accessible_station"

    for candidate in rows:
        candidates.apply_activity_choice(candidate, selected)
    run = candidates.store(conn, settings, rows, {})
    for chosen in (frozenset({"bounty_hunting"}), selected):
        candidates.rerank(conn, run, chosen)
        stored_rows = {row["system_address"]: json.loads(row["evidence"]) for row in repo.latest_candidates(conn, run)}
        for address, model in ((100, "python"), (200, "lakonminer")):
            evidence = stored_rows[address]
            assert evidence["best_ship_sort"] == (model if chosen == selected else None)
            assert evidence["mining_ship_options"][0]["model"] == model


def cargo_outfit(number, model, capacity, reach, assignment):
    ship = {
        "key": ("dataset", "commander", number, "acquired"),
        "model": model,
        "name": model.title(),
        "ident": str(number),
        "loadout_ref": {
            "event_id": number,
            "file_name": "Journal.synthetic.log",
            "line_no": number,
            "timestamp": cargo_world.NOW.isoformat(),
            "sha256": "a" * 64,
        },
        "mining_equipment": {"capacity": capacity, "maximum_jump_range": reach},
    }
    config = ship_roles.RoleConfig(
        "bulk_cargo",
        overrides=tuple(
            (key, ship_roles.EvidenceValue(value, "user"))
            for key, value in (("loaded_range", reach), ("empty_range", reach), ("reference_load", capacity))
        ),
    )
    return ship_role_reader._fleet_context(ship, RULES, config, assignment, (), (), "observed", "Loadout")


def test_cargo_winners_match_each_real_rotation_on_the_system_sheet_and_after_rerank(settings):
    conn = cargo_world._prepare(settings)
    try:
        base = ship_role_reader.load(conn, settings, RULES, cargo_world.NOW)
        fleet = tuple(
            cargo_outfit(number, model, capacity, reach, duty)
            for duty in ("power_transport", "flood")
            for number, model, capacity, reach in ((1, "type8", 300, 35), (2, "panthermkii", 1100, 8))
        )
        snapshot = replace(base, fleet_cargo=fleet, fleet_assignments=("power_transport", "flood"))
        fingerprint = candidates.ranking_role_fingerprint(snapshot)
        assert fingerprint != candidates.ranking_role_fingerprint(replace(snapshot, fleet_cargo=fleet[:-1]))
        selected = frozenset({loops.TRANSPORT, loops.FLOOD})
        conn.execute("BEGIN IMMEDIATE")
        repo.set_chosen_activities(conn, selected)
        _site(conn, cargo_world.TARGET, "Example Reach", "1 A Ring", "res")
        conn.execute("COMMIT")
        rows = candidates.generate(conn, settings, RULES, now=cargo_world.NOW, role_snapshot=snapshot)
        (candidate,) = [row for row in rows if row.system_address == cargo_world.TARGET]
        scores = {row["key"]: row for row in candidate.activity_scores}
        winners = candidate.evidence["activity_ships"]
        assert winners[loops.TRANSPORT]["model"] == "type8"
        assert winners[loops.FLOOD]["model"] == winners[loops.COMBINED]["model"] == "panthermkii"
        assert candidate.evidence["role_fingerprint"] == fingerprint
        options = {item["model"]: item["activities"] for item in candidate.evidence["cargo_ship_options"]}
        assert set(options) == {"type8", "panthermkii"}
        for key in (loops.TRANSPORT, loops.FLOOD, loops.COMBINED):
            row = scores[key]
            winner = winners[key]["model"]
            assert row["merits_per_hour"] == max(item[key]["merits_per_hour"] for item in options.values())
            assert row["plan"] == options[winner][key]["plan"]
            assert row["plan"]["destination_system"] == "Example Reach"
            if key in (loops.FLOOD, loops.COMBINED):
                plan = row["plan"]
                assert (plan["buy_station"], plan["sell_station"], plan["commodity"]) == (
                    "Depot Station",
                    "Trade Exchange",
                    "biowaste",
                )
                assert plan["purchase_cost"] == plan["goods_tons"] * plan["buy_price"]
                assert plan["cargo_tons"] == pytest.approx(plan["goods_tons"] + plan["powerplay_units"])
                assert plan["cargo_tons"] <= winners[key]["capacity"] + 1e-8
        section = sheet._cargo_fleet_section(candidate.evidence, i18n.lang("en"), "en")
        (table,) = [value for kind, value in section.blocks if kind == "table"]
        assert len(table.rows) == 2 and len(table.columns) == 4
        assert all("Depot Station" in row[2] for row in table.rows)
        rendered = sheet._html_table(table, sheet.HTML_COLORS, lang=i18n.lang("en")).split("</th></tr>")[0]
        assert sheet.TERM_OPEN not in rendered and 'span title="' in rendered
        assert sheet.TERM_OPEN not in sheet._text_table(table)[0]
        assert (("sheet",), section.key) in present.FACET_SECTIONS["todo"]
        run = candidates.store(conn, settings, [candidate], {})
        for key in (loops.FLOOD, loops.TRANSPORT):
            candidates.rerank(conn, run, frozenset({key}))
            row = views.candidates_view(conn)["rows"][0]
            assert row["best_activity"] == key
            assert winners[key]["name"] in sheet.ranked_ship_label(row)
            assert row["merits_per_hour_est"] == scores[key]["merits_per_hour"]
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE stations SET max_pad='M' WHERE system_address=?", (cargo_world.TARGET,))
        conn.execute("COMMIT")
        medium = candidates.evaluate_one(
            conn,
            cargo_world.TARGET,
            "Example Reach",
            settings,
            RULES,
            now=cargo_world.NOW,
            role_snapshot=snapshot,
            activities=selected,
        )
        assert medium.evidence["activity_ships"][loops.FLOOD]["model"] == "type8"
        large = next(item for item in medium.evidence["cargo_ship_options"] if item["model"] == "panthermkii")
        assert large["activities"][loops.TRANSPORT] == {"reason": "no_accessible_station"}
        assert large["activities"][loops.FLOOD] == {"reason": "no_accessible_station"}
    finally:
        conn.close()


def test_excluding_platinum_keeps_the_ships_that_can_deliver_to_the_same_system(settings):
    conn = cargo_world._prepare(settings)
    try:
        base = ship_role_reader.load(conn, settings, RULES, cargo_world.NOW)
        fleet = tuple(cargo_outfit(1, "type8", 300, 35, role) for role in ("power_transport", "flood"))
        snapshot = replace(base, fleet_cargo=fleet, fleet_assignments=("power_transport", "flood"))
        target, name, ring = cargo_world.TARGET, "Example Reach", "Example Reach 1 A Ring"
        conn.execute("BEGIN IMMEDIATE")
        _ring(conn, target, name, 71, name + " 1", [(ring, "eRingClass_Metalic")])
        repo.upsert_ring_signals(conn, target, name, 72, ring, {}, _ago(1), "journal", complete=True)
        conn.execute("COMMIT")
        result = candidates.evaluate_one(
            conn,
            target,
            name,
            settings,
            RULES,
            now=cargo_world.NOW,
            role_snapshot=snapshot,
            methods=frozenset({"laser"}),
            commodities=frozenset({"platinum"}),
            activities=frozenset({candidates.MINING_ACTIVITY}),
        )
        assert result.status == "exclu"
        candidates.apply_activity_choice(result, frozenset({loops.TRANSPORT}))
        assert result.status != "exclu" and result.best_activity == loops.TRANSPORT
        (ship,) = result.evidence["cargo_ship_options"]
        assert ship["model"] == "type8"
        assert ship["activities"][loops.TRANSPORT]["merits_per_hour"] == result.merits_per_hour_est > 0
    finally:
        conn.close()


def test_cargo_matrix_keeps_the_assumptions_of_nonwinning_ships():
    option = {
        "name": "Medium ship",
        "capacity": 100,
        "pad": "M",
        "activities": {
            loops.TRANSPORT: {
                "merits_per_hour": 250,
                "confidence": "C",
                "plan": {"powerplay_units": 100, "origin_pad_status": "unknown", "origin_system": "Origin"},
            },
            loops.FLOOD: {
                "merits_per_hour": 100,
                "confidence": "C",
                "plan": {
                    "buy_station": "Market A",
                    "sell_station": "Market B",
                    "goods_tons": 100,
                    "purchase_cost": 1700,
                    "commodity": "water",
                    "buy_stock": None,
                },
            },
        },
    }
    second = {"name": "Large ship", "activities": {loops.COMBINED: {"merits_per_hour": 300, "confidence": "C"}}}
    section = sheet._cargo_fleet_section({"cargo_ship_options": [option, second]}, i18n.lang("fr"), "fr")
    table = section.blocks[0][1]
    row = next(line for line in table.rows if "Medium ship" in line[0])
    assert "pad à confirmer à Origin" in row[1]
    assert "stock à confirmer" in row[2] and "de Eau" not in sheet.plain(row[2])
    assert "soute remplie" in row[3]


def test_declared_cargo_dimensions_do_not_claim_the_last_delivery_ship():
    config = ship_roles.RoleConfig("bulk_cargo", overrides=(("pad", ship_roles.EvidenceValue("L", "user")),))
    role = ship_roles.resolve_role(
        config, legacy_fields=(("model", ship_roles.EvidenceValue("mandalay", "legacy")),), destination_cargo=True
    )
    outfit = ship_roles.evaluation_context(role, "power_transport", ship_roles.convert_legacy())
    ship = candidates._ship_description(outfit)
    assert ship["model"] is None and ship["equipment"] == "custom"
    assert sheet._fleet_ship_name(ship, i18n.lang("fr")) == "Configuration déclarée"


def test_projected_fleet_options_round_trip_in_local_global_and_dated_pages(conn, settings, tmp_path):
    _system(conn, 100, "Synthetic home", "Li Yong-Rui", "Fortified", 0)
    item = candidates.Candidate(100, "Synthetic home")
    role = {"role": "laser_mining", "fingerprint": "native", "fields": {"tools": {"value": "laser_medium"}}}
    item.alternatives = [
        {"commodity": "platinum", "station": "First", "role_context": deepcopy(role)},
        {"commodity": "osmium", "station": "Second", "role_context": deepcopy(role)},
    ]
    item.activity_scores = [
        {"key": candidates.MINING_ACTIVITY, "label": "Mining", "merits_per_hour": 0, "role_context": deepcopy(role)}
    ]
    own = dict.fromkeys(candidates._SHIP_FIELDS)
    own.update(
        fingerprint="observed",
        model="python",
        ship_key=["dataset", "commander", 1, "date"],
        equipment="observed",
        tool_counts=[["laser_medium", 2]],
        throughput_basis="model_tools",
        throughput_donors=["python"],
    )
    estimated = {
        **own,
        "fingerprint": "unavailable",
        "model": "anaconda",
        "equipment": "proposed",
        "reason": "useful_capacity_unknown",
    }
    actual = {
        **dict.fromkeys(candidates._SHIP_ESTIMATE_FIELDS),
        **own,
        "reason": None,
        "method": "laser",
        "commodity": "platinum",
        "station": "Synthetic Port",
        "sell_price": 280_941,
        "merits_per_hour": 0,
        "source_system": item.system_name,
    }
    cargo = [
        {
            "name": "Cargo ship",
            "capacity": 150,
            "pad": "M",
            "activities": {
                loops.FLOOD: {
                    "merits_per_hour": 7140,
                    "confidence": "C",
                    "plan": {
                        "buy_station": "Market A",
                        "goods_tons": 150,
                        "purchase_cost": 4200,
                    },
                }
            },
        }
    ]
    item.evidence.update(
        mining_ship_options=[actual, estimated],
        activity_ships={candidates.MINING_ACTIVITY: actual},
        cargo_ship_options=cargo,
    )
    projection = rank_prose.canonical("fr")
    version = candidates.RANKING_PROJECTION_VERSION
    scope = local_ranking_scope.Scope((0, 0, 0), 1)
    selection = local_ranking_scope.select(conn, {100: item.system_name}, scope, max_systems=1)
    with candidates.spool_ranking([item], projection, settings=settings, summary=True) as frames:
        catalogue = frames.ship_catalogue
        assert candidates.received_ship_catalogue(catalogue) is catalogue
        (values,) = tuple(frames)
        alternatives = json.loads(values[-1])["alternatives"]
        assert alternatives[0] == item.alternatives[0]
        assert alternatives[1]["role_context_ref"][0] == 0 and "role_context" not in alternatives[1]
        packed = json.loads(values[-1])["mining_ship_options"]
        assert "observed" not in json.dumps(packed)
        assert candidates.recorded_ship_options(packed, {**catalogue, "digest": "another run"}) == []
        corrupt = deepcopy(catalogue)
        corrupt["entries"][0]["model"] = "unrelated"
        assert candidates.received_ship_catalogue(corrupt) is None
        assert candidates.recorded_ship_options({**packed, "values": packed["values"][:1]}, catalogue) == []
        inputs = {"ranking_projection": version, candidates.FLEET_CATALOGUE_PARAMETER: catalogue}
        with repo.candidate_write_transaction(conn):
            run = repo.insert_candidate_run(
                conn,
                generated_at=NOW.isoformat(),
                power=settings.power,
                mode=candidates.MODE,
                reference_system=None,
                parameters=inputs,
                candidate_count=1,
            )
            repo.insert_encoded_candidate(conn, run, values)
        candidates.rerank(conn, run, frozenset({candidates.MINING_ACTIVITY}))
        assert json.loads(repo.candidates_to_rerank(conn, run)[0]["activity_scores"])[0]["role_context"] == role
        local = local_ranking_store.build(
            frames,
            selection,
            scope,
            temp_root=tmp_path,
            journal_dir=settings.journal_dir,
            generated_at=NOW.isoformat(),
            power=settings.power,
            center_name=item.system_name,
            limits=_limits(),
            projection_version=version,
        )
        try:
            pages = [
                views.candidates_view(conn),
                views.candidates_page(conn, views.CandidateFilter(), now=NOW),
                views.candidates_page(conn, views.CandidateFilter(), now=NOW, neutral_historical=True),
                local.page(views.CandidateFilter(), (("system", False),), 5, now=NOW),
            ]
            for page in pages:
                proof = page["rows"][0]["evidence"]
                assert proof["alternatives"] == item.alternatives == page["rows"][0]["alternatives"]
                assert (
                    proof["alternatives"][1]["role_context"]["fields"]
                    is not proof["alternatives"][0]["role_context"]["fields"]
                )
                assert proof["mining_ship_options"] == [actual, estimated]
                assert proof["cargo_ship_options"] == cargo
                sale = proof["mining_ship_options"][0]
                assert (sale["commodity"], sale["station"], sale["sell_price"]) == (
                    "platinum",
                    "Synthetic Port",
                    280_941,
                )
                assert sale == proof["activity_ships"][candidates.MINING_ACTIVITY]
        finally:
            local.close()
    legacy = {"evidence": json.dumps({"mining_ship_options": [actual, estimated]})}
    assert views._decode_candidate(legacy)["evidence"]["mining_ship_options"] == [actual, estimated]
    assert "mining_ship_options" not in views._decode_candidate({"evidence": "{}"})["evidence"]
    assert "cargo_ship_options" not in views._decode_candidate({"evidence": "{}"})["evidence"]
    assert (
        item.as_row()["evidence"]["alternatives"]
        == views._decode_candidate({"evidence": json.dumps({"alternatives": item.alternatives})})["alternatives"]
    )


def test_alternative_role_references_require_the_exact_complete_json_in_the_same_row():
    # JSON booleans, integers and floats compare equal in Python but carry different evidence.
    contexts = [{"role": "laser_mining", "fingerprint": "same", "value": value} for value in (1, True, 1.0)]
    original = [{"role_context": deepcopy(c)} for c in (*contexts, *contexts)]
    packed = repo.pack_alternative_roles(original)
    assert [option["role_context_ref"][0] for option in packed[3:]] == [0, 1, 2]
    evidence = {"ranking_projection": 1, "alternatives": packed}
    restored = views._decode_candidate({"evidence": json.dumps(evidence)})
    assert json.dumps(restored["alternatives"], sort_keys=True) == json.dumps(original, sort_keys=True)
    for index in (-1, 1, 3, 4, 6, False, "0"):
        invalid = deepcopy(evidence)
        invalid["alternatives"][3]["role_context_ref"][0] = index
        with pytest.raises(repo.CandidateWriteError, match="role"):
            repo.encode_candidate_values(1, {"system_name": "Test", "status": "-", "evidence": invalid})
        with pytest.raises(repo.CandidateWriteError, match="role"):
            views._decode_candidate({"evidence": json.dumps(invalid)})
    chained = deepcopy(evidence)
    chained["alternatives"][4]["role_context_ref"] = [3, packed[3]["role_context_ref"][1]]
    with pytest.raises(repo.CandidateWriteError, match="role"):
        views._decode_candidate({"evidence": json.dumps(chained)})
    foreign = deepcopy(evidence)
    foreign["alternatives"][0]["role_context"]["value"] = 99
    with pytest.raises(repo.CandidateWriteError, match="role"):
        views._decode_candidate({"evidence": json.dumps(foreign)})
    skipped = deepcopy(evidence)
    skipped["alternatives"][1] = deepcopy(packed[0])
    skipped["alternatives"][3]["role_context_ref"][0] = 1
    with pytest.raises(repo.CandidateWriteError, match="first complete source"):
        views._decode_candidate({"evidence": json.dumps(skipped)})


def test_bounty_uses_the_systems_hunting_ground_independently_of_the_fleet_mining_site(conn, settings, monkeypatch):
    site(conn)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE systems SET controlling_power=?, population=NULL WHERE system_address=100", (settings.power,))
    _ring(conn, 100, "Synthetic Target", 10, "Synthetic Target 3", [("Synthetic Target 3 B Ring", "eRingClass_Icy")])
    repo.set_res_note(conn, 100, "Synthetic Target", "Synthetic Target 1 A Ring", "none", _ago(1))
    _site(conn, 100, "Synthetic Target", "3 B Ring", "Hazardous")
    repo.set_res_note(conn, 100, "Synthetic Target", "Synthetic Target 3 B Ring", "res_hazardous", _ago(1))
    conn.execute("COMMIT")
    base = ship_role_reader.load(conn, settings, RULES, NOW)
    ships = (fleet_outfit(1, "python", "M", 48), fleet_outfit(2, "type8", "M", 80))
    snapshot = replace(base, fleet_mining=ships, fleet_assignments=("ring_mining",))
    calibration = score.Calibration(
        tons_per_hour={"asteroid": 100},
        session_samples={"asteroid": 6},
        bounty_speed_by_site={"res_hazardous": 10_000_000},
        bounty_site_samples={"res_hazardous": 5},
        bounty_target_samples={"reinforcement": 5},
        bounty_rate_by_target={"reinforcement": 1000},
    )
    monkeypatch.setattr(
        score,
        "fleet_calibrations",
        lambda _c, _r, contexts, **kw: {
            ctx.fingerprint: replace(calibration, comparison_fingerprint=ctx.fingerprint) for ctx in contexts
        },
    )
    hunt_calls = []
    previous = candidates.bounty_score

    def count_hunts(*args, **kwargs):
        hunt_calls.append(1)
        return previous(*args, **kwargs)

    monkeypatch.setattr(candidates, "bounty_score", count_hunts)
    c = candidates.evaluate_one(
        conn, 100, None, settings, RULES, now=NOW, role_snapshot=snapshot, activities=frozenset({"bounty_hunting"})
    )
    assert hunt_calls == [1]
    assert c.best_commodity == "platinum" and c.res_level is None
    assert c.best_activity == "bounty_hunting" and c.merits_per_hour_est == 10_000
    mining = c.evidence["activity_ships"][candidates.MINING_ACTIVITY]
    candidates.apply_activity_choice(c, frozenset({candidates.MINING_ACTIVITY}))
    assert c.best_activity == candidates.MINING_ACTIVITY and c.merits_per_hour_est == mining["merits_per_hour"]
    assert c.best_station == mining["station"] and c.res_level is None

    repo.upsert_ring_signals(
        conn, 100, "Synthetic Target", 2, "Synthetic Target 1 A Ring", {}, _ago(0), "journal", complete=True
    )
    hunted = candidates.evaluate_one(
        conn,
        100,
        None,
        settings,
        RULES,
        now=NOW,
        role_snapshot=snapshot,
        methods=frozenset({"laser"}),
        activities=frozenset({"bounty_hunting", candidates.MINING_ACTIVITY}),
    )
    assert (hunted.best_activity, hunted.merits_per_hour_est) == ("bounty_hunting", 10000)
    assert hunted.best_commodity is None and not hunted.alternatives
    assert all(option.get("merits_per_hour") is None for option in hunted.evidence["mining_ship_options"])
    hunt = next(activity for activity in c.activity_scores if activity["key"] == "bounty_hunting")
    assert hunted.status != "exclu" and hunted.score_confidence == hunt["confidence"]
    candidates.apply_activity_choice(hunted, frozenset({candidates.MINING_ACTIVITY}))
    assert hunted.best_activity is None and hunted.merits_per_hour_est is None

    conn.execute("BEGIN IMMEDIATE")
    repo.set_res_note(conn, 100, "Synthetic Target", "Synthetic Target 3 B Ring", "none", _ago(0))
    conn.execute("COMMIT")
    updated = candidates.evaluate_one(
        conn, 100, None, settings, RULES, now=NOW, role_snapshot=snapshot, activities=frozenset({"bounty_hunting"})
    )
    assert updated.system_res_level is None and updated.best_activity is None
    assert hunt_calls == [1, 1, 1]


def test_ship_quote_references_preserve_each_sale_and_read_pre_quote_catalogues():
    quote = {
        "station": "Old port",
        "commodity": "platinum",
        "sell_price": 130000,
        "direct_price": 180000,
        "confirmed_at": "2025-10-13T00:00:00Z",
    }
    offer = dict(
        quote=quote, station="Old port", commodity="platinum", sell_price=130000, method="laser", methods=["laser"]
    )
    owner = candidates._FleetCatalogue()
    packed = owner.pack([dict(offer, fingerprint="a"), dict(offer, fingerprint="b")])
    assert packed["quotes"] == [quote]
    catalogue = candidates.received_ship_catalogue(owner.parameter)
    read = candidates.recorded_ship_options(packed, catalogue)
    assert [(o["quote"], o["methods"]) for o in read] == [(quote, ["laser"])] * 2
    assert not candidates.recorded_ship_options(packed | {"quotes": [dict(quote, sell_price=1)]}, catalogue)
    historical_entries = [{k: v for k, v in e.items() if k != "methods"} for e in catalogue["entries"]]
    digest = candidates._catalogue_digest(historical_entries)
    historical = candidates.received_ship_catalogue(dict(entries=historical_entries, digest=digest))
    compact = dict(catalogue=digest, values=[[index, estimate[:-1]] for index, estimate in packed["values"]])
    before = candidates.recorded_ship_options(compact, historical)
    assert (
        all(o["sell_price"] == 130000 and "quote" not in o and "methods" not in o for o in before) and len(before) == 2
    )
    assert candidates.recorded_ship_options(compact | {"catalogue": catalogue["digest"]}, catalogue) == []


def test_each_recorded_surface_ship_keeps_its_own_rig_scenarios():
    owner = candidates._FleetCatalogue()
    estimate = dict(low_rigs=1, rank_rigs=2.5, high_rigs=3, low_rate=2300, high_rate=4900)
    surface = dict(
        fingerprint="moon", methods=["planetary"], method="planetary", merits_per_hour=4300, ground_placement=estimate
    )
    laser = dict(fingerprint="ring", methods=["laser"], method="laser", merits_per_hour=4100)
    packed = owner.pack([surface, laser])
    catalogue = candidates.received_ship_catalogue(owner.parameter)
    received = candidates.recorded_ship_options(packed, catalogue)
    assert received[0]["ground_placement"] == estimate
    assert "ground_placement" not in received[1]
    one = dict(low_rigs=1, rank_rigs=1, high_rigs=1, low_rate=4300, high_rate=4300)
    packed["values"][0][1][-1] = one
    assert candidates.recorded_ship_options(packed, catalogue)[0]["ground_placement"] == one
    packed["values"][0][1][-1] = dict(estimate, high_rate=3500)
    assert candidates.recorded_ship_options(packed, catalogue) == []
