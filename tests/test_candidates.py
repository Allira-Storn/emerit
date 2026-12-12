# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from emerit import candidates as engine
from emerit import terms
from emerit.app import present, views
from emerit.config import Settings
from emerit.powerplay import iso_utc
from emerit.records import MarketItem, PPObservation, SignalSighting, StationSighting
from emerit.rules import load_rules
from emerit.storage import repo
from tests.conftest import commodity

RULES = load_rules()
NOW = datetime(2026, 9, 14, 20, 0, tzinfo=UTC)


def _ago(hours: float) -> str:
    return iso_utc(NOW - timedelta(hours=hours))


def _system(
    conn: sqlite3.Connection, address: int, name: str, power: str | None, state: str | None, x: float = 0.0
) -> None:
    repo.upsert_system(conn, address, name, x, 0.0, 0.0, _ago(1))
    if state is not None or power is not None:
        obs = PPObservation(
            address,
            name,
            _ago(1),
            None,
            "eddn",
            "FSDJump",
            power,
            state,
            [power] if power else [],
            0.5,
            10,
            20,
            None,
            1,
        )
        repo.record_pp_observation(conn, obs, 60)


def _station(
    conn: sqlite3.Connection, market_id: int, address: int, name: str, pad: str, *, stronghold: bool = False
) -> None:
    repo.upsert_station(
        conn,
        StationSighting(
            market_id,
            address,
            None,
            name,
            "Outpost",
            None,
            38.0,
            None,
            None,
            False,
            stronghold,
            _ago(1),
            "ardent",
            max_pad=pad,
        ),
    )


def _market(
    conn: sqlite3.Connection, market_id: int, commodity: str, price: int, demand: int, hours_ago: float
) -> None:
    repo.record_market_observations(
        conn, market_id, _ago(hours_ago), None, "ardent", [MarketItem(commodity, price, 0, demand, 0)], None
    )


def _res(conn: sqlite3.Connection, address: int, klass: str, source: str, hours_ago: float) -> None:
    repo.upsert_signal_sighting(
        conn,
        SignalSighting(
            address, None, "$MULTIPLAYER_SCENARIO79_TITLE;", "ResourceExtraction", None, klass, _ago(hours_ago), source
        ),
    )


def test_platinum_search_distinguishes_missing_rings_unknown_hotspots_and_a_complete_survey(conn):
    from emerit.app.destination_inspection import laser_evidence

    assert "aucun anneau" in laser_evidence(conn, 81, "Target", RULES)
    _ring(conn, 81, "Target", 1, "Target 1", [("Target 1 A Ring", "eRingClass_Metalic")])
    assert "à vérifier" in laser_evidence(conn, 81, "Target", RULES)
    repo.upsert_ring_signals(
        conn, 81, "Target", 2, "Target 1 A Ring", {"painite": 1}, _ago(1), "journal", complete=True
    )
    assert "excluent" in laser_evidence(conn, 81, "Target", RULES)
    repo.upsert_ring_signals(
        conn, 81, "Target", 2, "Target 1 A Ring", {"platinum": 2}, _ago(0), "journal", complete=True
    )
    assert "confirmé" in laser_evidence(conn, 81, "Target", RULES)


def test_laser_market_discovery_follows_the_ore_and_landing_pad(conn, settings):
    from emerit import market_selection

    for address, name, power in (
        (81, "Two rings", "Edmund Mahon"),
        (82, "Own market", settings.power),
        (83, "Market only", "Edmund Mahon"),
        (84, "Wrong ring", "Edmund Mahon"),
        (85, "Small pad", "Edmund Mahon"),
        (86, "Unknown power", None),
    ):
        _system(conn, address, name, power, "Fortified" if power else None)
        _station(conn, address + 100, address, "Sale", "S" if address == 85 else "M")
        _market(conn, address + 100, "platinum", 275_000, 2000, 1000)
        if address != 83:
            ring_class = "eRingClass_Icy" if address == 84 else "eRingClass_Metalic"
            _ring(conn, address, name, 1, name + " 1", [(name + " 1 A Ring", ring_class)])
    repo.upsert_ring_signals(
        conn, 81, "Two rings", 2, "Two rings 1 A Ring", {"painite": 1}, _ago(1), "journal", complete=True
    )
    _ring(conn, 81, "Two rings", 3, "Two rings 2", [("Two rings 2 A Ring", "eRingClass_Metalic")])
    methods = frozenset({"laser"})
    selection = market_selection.Snapshot({82: frozenset({182})})
    assert engine._universe(conn, methods, settings, RULES) == {81: "Two rings", 82: "Own market", 86: "Unknown power"}
    assert engine._universe(conn, methods, settings, RULES, selection=selection, laser_requirements={"L": 0}) == {}
    repo.upsert_ring_signals(conn, 81, "Two rings", 4, "Two rings 2 A Ring", {}, _ago(1), "eddn", complete=True)
    assert engine._universe(conn, methods, settings, RULES, selection=selection) == {86: "Unknown power"}
    assert engine._universe(conn, methods, settings, RULES, commodities=frozenset({"tritium"})) == {}


def test_laser_market_discovery_checks_the_acquisition_support_ring(conn, settings):
    _system(conn, 81, "Support", settings.power, "Fortified", 0)
    _system(conn, 82, "Close sale", None, "Unoccupied", 2)
    _system(conn, 83, "Distant sale", None, "Unoccupied", 200)
    for address in (82, 83):
        _station(conn, address + 100, address, "Sale", "M")
        _market(conn, address + 100, "platinum", 275_000, 2000, 10)
    _ring(conn, 81, "Support", 1, "Support 1", [("Support 1 A Ring", "eRingClass_Metalic")])
    assert engine._universe(conn, frozenset({"laser"}), settings, RULES) == {82: "Close sale"}
    repo.upsert_ring_signals(conn, 81, "Support", 2, "Support 1 A Ring", {}, _ago(1), "journal", complete=True)
    assert engine._universe(conn, frozenset({"laser"}), settings, RULES) == {}


def test_known_ring_for_a_common_laser_ore_and_no_market_only_prospect(conn, settings):
    from emerit import market_selection

    methods = frozenset({"laser"})
    ores = frozenset({"gold"})
    name = "Gold rings"
    ring = name + " 1 A Ring"
    for address, system in ((81, name), (82, "Market only")):
        _system(conn, address, system, "Edmund Mahon", "Fortified")
        _station(conn, address + 100, address, "Gold buyer", "M")
        _market(conn, address + 100, "gold", 400_000, 2000, 2)
    _ring(conn, 81, name, 1, name + " 1", [(ring, "eRingClass_Metalic")])

    def selected():
        return engine.generate(conn, settings, RULES, now=NOW, methods=methods, commodities=ores)

    def quote():
        (result,) = selected()
        sheet = engine.evaluate_one(conn, 81, name, settings, RULES, now=NOW, methods=methods, commodities=ores)
        assert result.system_address == 81 and result.best_commodity == sheet.best_commodity == "gold"
        assert result.alternatives[0]["laser_hotspot_status"] == sheet.alternatives[0]["laser_hotspot_status"]
        return result.alternatives[0]

    assert engine.laser_market_prospects(conn, settings, RULES, NOW, {"M": 0}, (0, 0, 0), valid_days=30) == []
    assert quote()["laser_hotspot_status"] == "unknown"
    repo.upsert_ring_signals(conn, 81, name, 2, ring, {"platinum": 2}, _ago(2), "journal", complete=True)
    choice = quote()
    assert choice["laser_hotspot_status"] == "confirmed" and choice["any_hotspot"]
    assert engine._universe(conn, methods, settings, RULES, commodities=frozenset({"platinum"})) == {}
    excluded = market_selection.Snapshot({81: frozenset({181})})
    assert engine.generate(conn, settings, RULES, now=NOW, methods=methods, commodities=ores, selection=excluded) == []
    assert engine._universe(conn, methods, settings, RULES, laser_requirements={}) == {}
    assert engine._universe(conn, methods, settings, RULES, laser_requirements={"L": 0}) == {}
    assert engine._universe(conn, methods, settings, RULES, laser_requirements={"M": 2001}) == {}
    repo.upsert_ring_signals(conn, 81, name, 2, ring, {}, _ago(1), "journal", complete=True)
    assert selected() == []
    assert engine.evaluate_one(conn, 81, name, settings, RULES, now=NOW, methods=methods).best_commodity is None


def test_acquisition_common_laser_ore_uses_the_supports_own_hotspot_evidence(conn, settings):
    # This check isolates mining. A personally noted RES can also qualify the
    # support as a hunting destination independently of the gold buyer.
    repo.set_chosen_activities(conn, {engine.MINING_ACTIVITY})
    name = "Support"
    _system(conn, 81, name, settings.power, "Fortified")
    _system(conn, 82, "Export", None, "Unoccupied", 2)
    _station(conn, 182, 82, "Buyer", "M")
    _market(conn, 182, "gold", 400_000, 2000, 2)
    metallic, icy = name + " 1 A Ring", name + " 1 B Ring"
    _ring(conn, 81, name, 1, name + " 1", [(metallic, "eRingClass_Metalic"), (icy, "eRingClass_Icy")])
    repo.upsert_ring_signals(conn, 81, name, 2, metallic, {"platinum": 1}, _ago(1), "journal", complete=True)
    methods = frozenset({"laser"})

    def ranked():
        return engine.generate(conn, settings, RULES, now=NOW, methods=methods, commodities=frozenset({"gold"}))

    (result,) = ranked()
    assert (
        result.best_commodity == "gold" and result.system_address == 82 and result.alternatives[0]["site"] == metallic
    )
    # A named local hotspot now identifies gold as a specific target, but its icy ring cannot be mined for gold.
    repo.set_res_note(conn, 81, name, icy, "res_high", _ago(1), material="gold")
    assert ranked() == []
    # Conflicting exact witnesses on the metallic ring retain an explicitly uncertain route.
    repo.set_res_note(conn, 81, name, metallic, "res_high", _ago(1), material="gold")
    (uncertain,) = ranked()
    assert uncertain.alternatives[0]["laser_hotspot_status"] == "unknown"


def test_surface_geology_remains_an_option_after_an_independent_laser_discovery(conn, settings):
    name = "Mixed ground"
    _system(conn, 81, name, "Edmund Mahon", "Fortified")
    _station(conn, 181, 81, "Buyer", "M")
    _market(conn, 181, "gold", 40_000, 2000, 2)
    _market(conn, 181, "bastnasite", 200_000, 2000, 2)
    repo.upsert_body(conn, 81, name, 4, name + " 2 a", "Rocky body", "rocky", True, 850.0, 0.31, _ago(4), "journal")
    methods = frozenset({"laser", "planetary"})
    assert engine.generate(conn, settings, RULES, now=NOW, methods=methods) == []
    _ring(conn, 81, name, 1, name + " 1", [(name + " 1 A Ring", "eRingClass_Metalic")])
    (result,) = engine.generate(conn, settings, RULES, now=NOW, methods=methods)
    assert {(o["commodity"], o["method"]) for o in result.alternatives} >= {
        ("gold", "laser"),
        ("bastnasite", "planetary"),
    }
    assert engine.generate(conn, settings, RULES, now=NOW, methods=frozenset({"planetary"})) == []
    repo.upsert_body_mining_locations(conn, 81, name, 4, name + " 2 a", 2, _ago(2), "journal")
    (ground,) = engine.generate(conn, settings, RULES, now=NOW, methods=frozenset({"planetary"}))
    assert ground.best_commodity == "bastnasite"


def test_unclassified_core_signal_stays_attached_to_its_own_ring(conn, settings):
    _system(conn, 81, "Core site", "Edmund Mahon", "Fortified")
    _station(conn, 181, 81, "Core buyer", "M")
    _market(conn, 181, "alexandrite", 261_000, 900, 2)
    repo.upsert_ring_signals(
        conn, 81, "Core site", 2, "Core site 1 A Ring", {"alexandrite": 1}, _ago(1), "journal", complete=True
    )
    methods = frozenset({"core"})
    assert engine._universe(conn, frozenset(), settings, RULES) == {}
    assert engine._universe(conn, methods, settings, RULES) == {81: "Core site"}
    _ring(
        conn,
        81,
        "Core site",
        1,
        "Core site 1",
        [("Core site 1 A Ring", "eRingClass_Metalic"), ("Core site 1 B Ring", "eRingClass_Icy")],
    )
    assert engine._universe(conn, methods, settings, RULES) == {}


def test_landing_and_demand_must_both_fit_the_same_laser_ship(conn, settings):
    from dataclasses import replace

    rules = replace(RULES, state_prices=replace(RULES.state_prices, demand_limits_sale=True))
    _system(conn, 81, "Small mine", "Edmund Mahon", "Fortified")
    _ring(conn, 81, "Small mine", 1, "Small mine 1", [("Small mine 1 A Ring", "eRingClass_Metalic")])
    _station(conn, 181, 81, "Small dock", "M")
    _market(conn, 181, "platinum", 250_000, 20, 2)
    methods = frozenset({"laser"})
    assert engine._universe(conn, methods, settings, rules, laser_requirements={"M": 40, "L": 20}) == {}
    assert engine._universe(conn, methods, settings, rules, laser_requirements={"M": 20, "L": 40}) == {81: "Small mine"}


def test_laser_discovery_and_background_share_the_sheets_effective_demand(conn, settings):
    import json
    from dataclasses import replace

    from emerit import trials

    settings = replace(settings, min_demand=500, required_pad="M")
    rules = replace(RULES, state_prices=replace(RULES.state_prices, demand_limits_sale=True))
    methods = frozenset({"laser"})
    ores = frozenset({"platinum"})
    conn.execute("INSERT INTO journal_files(file_id,file_name,first_seen_at) VALUES(1,'Synthetic',?)", (_ago(2),))
    for address, name in ((81, "Known ring"), (82, "Market only")):
        _system(conn, address, name, "Edmund Mahon", "Fortified", 10)
        port = address + 100
        _station(conn, port, address, "Port", "M")
        _market(conn, port, "platinum", 300_000, 500, 2)
        stamp = _ago(5 / 60)
        sale = {
            "timestamp": stamp,
            "event": "MarketSell",
            "MarketID": port,
            "Type": "platinum",
            "Count": 100,
            "SellPrice": 300_000,
            "TotalSale": 30_000_000,
            "AvgPricePaid": 0,
        }
        conn.execute(
            "INSERT INTO journal_events(file_id,line_no,byte_offset,timestamp,event,system_address,star_system,payload,ingested_at)"
            " VALUES(1,?,0,?,'MarketSell',?,?,?,?)",
            (address, stamp, address, name, json.dumps(sale), stamp),
        )
    _ring(conn, 81, "Known ring", 1, "Known ring 1", [("Known ring 1 A Ring", "eRingClass_Metalic")])
    trials.ensure_derived(conn, settings, rules, force=True)
    assert [tuple(row) for row in conn.execute("SELECT market_id,tons FROM sales ORDER BY market_id")] == [
        (181, 100),
        (182, 100),
    ]

    def generate(now=NOW, policy=rules):
        return engine.generate(conn, settings, policy, now=now, methods=methods, commodities=ores)

    def prospects(now=NOW, policy=rules):
        required = {"M": 500 if policy.state_prices.demand_limits_sale else 0}
        return engine.laser_market_prospects(conn, settings, policy, now, required, (0, 0, 0), valid_days=30)

    # At 20:00, four fifths of each 19:55 sale is still missing from each port's 18:00 quote.
    sheet = engine.evaluate_one(conn, 81, "Known ring", settings, rules, now=NOW, methods=methods, commodities=ores)
    assert sheet.best_commodity is None
    assert (sheet.alternatives[0]["demand"], sheet.alternatives[0]["demand_consumed"]) == (420, 80)
    assert not generate() and not prospects()
    assert generate(policy=RULES)[0].best_demand == 420
    assert prospects(policy=RULES) == [(82, "Market only")]
    # The clock alone can restore demand. A later identical observation can also restore it immediately.
    refilled = NOW + timedelta(minutes=20)
    assert generate(refilled)[0].best_demand == 500 and prospects(refilled) == [(82, "Market only")]
    _market(conn, 182, "platinum", 300_000, 500, 2 / 60)
    assert not generate() and prospects() == [(82, "Market only")]
    _market(conn, 181, "platinum", 300_000, 500, 2 / 60)
    (ranked,) = generate()
    assert ranked.system_address == 81 and ranked.best_demand == 500
    assert not ranked.alternatives[0].get("demand_consumed")


def test_laser_discovery_skips_recent_sales_when_demand_does_not_limit_the_ship(conn, settings):
    _system(conn, 81, "Known", "Edmund Mahon", "Fortified")
    _station(conn, 181, 81, "Port", "M")
    _market(conn, 181, "platinum", 300_000, 800, 3)
    _market(conn, 181, "platinum", 300_000, 0, 2)
    _ring(conn, 81, "Known", 1, "Known 1", [("Known 1 A Ring", "eRingClass_Metalic")])
    queries = []
    conn.set_trace_callback(queries.append)
    try:
        assert engine._universe(conn, frozenset({"laser"}), settings, RULES, now=NOW) == {81: "Known"}
    finally:
        conn.set_trace_callback(None)
    assert not any("FROM SALES " in query.upper() for query in queries)


def test_unsurveyed_market_is_a_background_prospect_only_until_a_ring_is_found(conn, settings):
    from dataclasses import replace

    settings = replace(settings, bubble_radius_ly=700)
    for address, name, price, hours, distance in (
        (81, "Promising", 300_000, 1000, 700),
        (82, "Stale", 350_000, 1000, 600),
        (83, "Distant", 350_000, 24, 701),
        (84, "Checked this month", 350_000, 24, 200),
    ):
        _system(conn, address, name, "Edmund Mahon", "Fortified", distance)
        _station(conn, address + 100, address, "Port", "M")
        _market(conn, address + 100, "platinum", price, 2000, hours)
    _market(conn, 181, "platinum", 300_000, 0, 2)
    _ring(conn, 81, "Promising", 0, "Promising A", [("Promising A Belt", "eRingClass_Metalic")])
    repo.mark_enriched(conn, 84, _ago(24))

    def prospects(**kwargs):
        return engine.laser_market_prospects(conn, settings, RULES, NOW, {"M": 0}, (0, 0, 0), valid_days=30, **kwargs)

    assert prospects() == [(81, "Promising")]
    assert 81 not in engine._universe(conn, frozenset({"laser"}), settings, RULES)
    _system(conn, 85, "Unknown power", None, None, 500)
    _station(conn, 185, 85, "Unknown dock", "M")
    _market(conn, 185, "platinum", 280_000, 2000, 2)
    assert prospects() == [(81, "Promising"), (85, "Unknown power")]
    repo.record_source_request(conn, _ago(2), "GET", "spansh.co.uk", "/api/dump/81", 200, 0, 5, None)
    assert prospects() == [(85, "Unknown power")]
    _ring(conn, 81, "Promising", 1, "Promising 1", [("Promising 1 A Ring", "eRingClass_Metalic")])
    assert prospects(address=81) == []
    assert engine._universe(conn, frozenset({"laser"}), settings, RULES) == {81: "Promising"}


def test_global_and_individual_prospects_use_the_configured_inclusive_bid_threshold(conn, settings):
    for address in (81, 82, 83):
        _system(conn, address, str(address), "Edmund Mahon", "Fortified", 1)
        _station(conn, address + 100, address, "Port", "M")

    def prospects(policy, address=None):
        return engine.laser_market_prospects(
            conn, settings, policy, NOW, {"M": 0}, (0, 0, 0), valid_days=30, address=address
        )

    for mean in (48_000, 20_000, 0):
        policy = replace(
            RULES,
            hotspots=frozenset({"platinum"}),
            gal_avg={"platinum": mean},
            state_prices=replace(RULES.state_prices, means={"platinum": mean}),
            price_decay=replace(RULES.price_decay, boosted_level=1.25),
        )
        threshold = max(5, round(mean * 1.25))
        for address, bid in ((83, threshold - 1), (82, threshold), (81, threshold)):
            _market(conn, address + 100, "platinum", bid, 10, 1)
        expected = [(81, "81"), (82, "82")] if mean else []

        assert prospects(policy) == expected
        assert [row for address in (81, 82, 83) for row in prospects(policy, address)] == expected


def test_a_prospect_stays_valid_through_its_latest_admitted_bid(conn, settings):
    _system(conn, 81, "Uncharted", "Edmund Mahon", "Fortified", 2)
    for port, pad, price, age in ((181, "M", 350_000, 10), (182, "M", 260_000, 3), (183, "S", 410_000, 1)):
        _station(conn, port, 81, str(port), pad)
        repo.upsert_market(conn, port, "Uncharted", str(port), False, _ago(age), "ardent")
        repo.record_public_market_observations(
            conn, port, _ago(age), None, "ardent", [MarketItem("platinum", price, 0, 0, 0)], None
        )
    dates = {}
    assert engine.laser_market_prospects(
        conn, settings, RULES, NOW, {"M": 0}, (0, 0, 0), valid_days=30, address=81, quote_dates=dates
    ) == [(81, "Uncharted")]
    assert dates == {81: _ago(3)}


def test_only_unresolved_ores_prioritize_background_lookups_on_partially_classified_rings(conn, settings):
    methods = frozenset({"laser"})
    ore = frozenset({"platinum"})
    for address, name, price in ((81, "Mixed", 300_000), (82, "Uncharted", 350_000)):
        _system(conn, address, name, "Edmund Mahon", "Fortified", 10)
        _station(conn, address + 100, address, "Buyer", "M")
        _market(conn, address + 100, "platinum", price, 2000, 2)
    _market(conn, 181, "painite", 2_000_000, 2000, 2)
    first, second = "Mixed 1 A Ring", "Mixed 1 B Ring"

    def geology(second_class):
        _ring(conn, 81, "Mixed", 1, "Mixed 1", [(first, "eRingClass_Metalic"), (second, second_class)])

    def prospects():
        return engine.laser_market_prospects(conn, settings, RULES, NOW, {"M": 0}, (0, 0, 0), valid_days=30)

    def foreground(commodity):
        return engine._universe(conn, methods, settings, RULES, commodities=commodity, now=NOW)

    geology(None)
    repo.upsert_ring_signals(conn, 81, "Mixed", 2, first, {"painite": 1}, _ago(1), "journal", complete=True)
    assert foreground(ore) == {}
    assert foreground(frozenset({"painite"})) == {81: "Mixed"}
    # Only the unresolved platinum qualifies this system. Its high painite price cannot advance it.
    assert prospects() == [(82, "Uncharted"), (81, "Mixed")]
    geology("eRingClass_Icy")
    assert foreground(ore) == {} and prospects() == [(82, "Uncharted")]
    geology("eRingClass_Metalic")
    assert foreground(ore) == {81: "Mixed"} and prospects() == [(82, "Uncharted")]
    geology(None)
    repo.upsert_ring_signals(conn, 81, "Mixed", 3, second, {}, _ago(1), "eddn", complete=True)
    assert foreground(ore) == {} and prospects() == [(82, "Uncharted")]
    # A contrary explicit note prevents treating that ring survey as certain.
    repo.set_res_note(conn, 81, "Mixed", second, "res_high", _ago(1), material="platinum")
    assert foreground(ore) == {} and prospects() == [(82, "Uncharted"), (81, "Mixed")]


def _populate(conn: sqlite3.Connection) -> None:
    repo.upsert_system(conn, 1, "Kamadhenu", 0.0, 0.0, 0.0, _ago(1))
    # A : hostile, RES dangereux vu par le joueur, anneau métallique, station pad M, marché récent
    _system(conn, 100, "Alpha", "Li Yong-Rui", "Stronghold", x=30.0)
    _res(conn, 100, "res_hazardous", "journal", 5)
    repo.upsert_body_rings(
        conn,
        100,
        "Alpha",
        7,
        "Alpha 2",
        "PristineResources",
        [{"name": "Alpha 2 A Ring", "class": "eRingClass_Metalic"}],
        1500.0,
        _ago(5),
        "journal",
    )
    _station(conn, 1001, 100, "Alpha Port", "M")
    _market(conn, 1001, "platinum", 57520, 2742, 2)
    _market(conn, 1001, "painite", 54143, 1230, 2)
    _market(conn, 1001, "bromellite", 90000, 5000, 2)  # incompatible avec un anneau métallique
    # B : ami
    _system(conn, 200, "Beta", "Arissa Lavigny-Duval", "Exploited")
    _res(conn, 200, "res_high", "eddn", 10)
    # C : carrier forteresse présent
    _system(conn, 300, "Gamma", "Aisling Duval", "Stronghold")
    _res(conn, 300, "res_hazardous", "eddn", 10)
    _station(conn, 3001, 300, "Stronghold Carrier", "L", stronghold=True)
    _station(conn, 3002, 300, "Gamma Dock", "L")
    _market(conn, 3002, "platinum", 60000, 3000, 1)
    # D : hostile, RES, station pad M, marché de dix jours (compté jusqu'à trente) et un relevé périmé
    _system(conn, 400, "Delta", "Yuri Grom", "Exploited", x=100.0)
    _res(conn, 400, "res_high", "eddn", 48)
    _ring(conn, 400, "Delta", 2, "Delta 1", [("Delta 1 A Ring", "eRingClass_Metalic")])
    _station(conn, 4001, 400, "Delta Relay", "M")
    _market(conn, 4001, "platinum", 58000, 4000, 240)
    _market(conn, 4001, "osmium", 70000, 4000, 1000)  # plus de trente jours : conservé avec une confiance réduite
    # E : état Powerplay inconnu
    repo.upsert_system(conn, 500, "Epsilon", 10.0, 0.0, 0.0, _ago(1))
    _res(conn, 500, "res_hazardous", "eddn", 3)
    # F : capitale hostile
    _system(conn, 600, "Lembava", "Li Yong-Rui", "Stronghold")
    _res(conn, 600, "res_hazardous", "eddn", 3)
    _station(conn, 6001, 600, "Capital Port", "L")
    _market(conn, 6001, "platinum", 70000, 9000, 1)
    # G : hostile mais seulement une station pad S
    _system(conn, 700, "Eta", "Zemina Torval", "Fortified")
    _res(conn, 700, "res_low", "eddn", 3)
    _station(conn, 7001, 700, "Eta Outpost", "S")
    _market(conn, 7001, "platinum", 65000, 9000, 1)


def test_combat_profile_finds_populated_targets_without_examining_mines(conn, settings, monkeypatch):
    from emerit import local_ranking_scope, score

    profile = frozenset({"bounty_hunting", "power_kills", "commit_crimes", "scan_datalinks", "scan_ships_wakes"})
    assert not engine.requires_fleet(profile)
    assert all(
        engine.requires_fleet(profile | {activity})
        for activity in (engine.MINING_ACTIVITY, engine.power_loops.TRANSPORT, engine.power_loops.FLOOD)
    )
    repo.set_chosen_activities(conn, profile)
    repo.upsert_system(conn, 1, settings.reference_system, 0.0, 0.0, 0.0, _ago(1))
    _system(conn, 31, "Nearby", "Li Yong-Rui", "Exploited", x=8.0)
    _system(conn, 32, "Distant", "Edmund Mahon", "Fortified", x=100.0)
    _system(conn, 33, "Out of reach", None, "Unoccupied", x=2.0)
    _system(conn, 34, "Empty", "Li Yong-Rui", "Fortified", x=10.0)
    _system(conn, 35, "No Powerplay", None, None, x=10.0)
    conn.execute("UPDATE systems SET population=4500 WHERE system_address IN (31,32,33,35)")
    conn.execute("UPDATE systems SET powers='[\"Edmund Mahon\"]' WHERE system_address=33")
    calibration = score.Calibration(
        action_speed={"power_kill": (18.0, 4), "crime_kill": (11.0, 6)},
        power_kill_merits={"undermining": (300.0, 20)},
        action_yield={("crime_kill", "undermining"): (12.0, 3, 3)},
    )
    monkeypatch.setattr(score, "calibrate", lambda *args, **kwargs: calibration)
    direct = engine.evaluate_one(conn, 31, "Nearby", settings, RULES, activities=profile, now=NOW)

    def unexpected(*args, **kwargs):
        raise AssertionError("This profile does not call for a mining plan or cargo rotation")

    for name in ("_universe", "_mining_configurations", "_evaluate_mining_plan", "_bodies", "_prospecting", "_rings"):
        monkeypatch.setattr(engine, name, unexpected)
    monkeypatch.setattr(engine.power_loops.LoopContext, "load", unexpected)
    monkeypatch.setattr(engine.ship_role_reader, "load", unexpected)
    rows = engine.generate(conn, settings, RULES, now=NOW)
    assert {row.system_address for row in rows} == {31, 32}
    here = next(row for row in rows if row.system_address == 31)
    assert here.best_activity == direct.best_activity == "power_kills"
    assert here.merits_per_hour_est == direct.merits_per_hour_est == 5400.0
    assert here.status != "exclu" and not here.mining_methods
    assert {item["key"] for item in here.activity_scores} == {"power_kills", "commit_crimes"}
    selections = []
    nearby = engine.generate(
        conn,
        settings,
        RULES,
        now=NOW,
        _local_scope=local_ranking_scope.Scope((0.0, 0.0, 0.0), 8.0),
        _local_selection=selections.append,
    )
    assert nearby == [here] and selections[0].outside == 1


def test_mixed_ranking_combines_independent_systems_and_deduplicates_shared_ones(conn, settings):
    repo.set_chosen_activities(conn, {engine.MINING_ACTIVITY, "commit_crimes"})
    _system(conn, 31, "Both", "Edmund Mahon", "Fortified")
    _system(conn, 32, "Without rings", "Li Yong-Rui", "Exploited")
    _system(conn, 33, "Home", settings.power, "Exploited")
    conn.execute("UPDATE systems SET population=1200")
    _res(conn, 31, "res_high", "journal", 2)
    rows = engine.generate(conn, settings, RULES, now=NOW)
    assert sorted(row.system_address for row in rows) == [31, 32]
    by_address = {row.system_address: {item["key"] for item in row.activity_scores} for row in rows}
    assert {"commit_crimes", engine.MINING_ACTIVITY} <= by_address[31]
    assert "commit_crimes" in by_address[32] and engine.MINING_ACTIVITY not in by_address[32]
    repo.set_chosen_activities(conn, {engine.MINING_ACTIVITY})
    assert [row.system_address for row in engine.generate(conn, settings, RULES, now=NOW)] == [31]


def test_hunting_and_scanning_use_their_own_sites(conn, settings, monkeypatch):
    from emerit import score

    _system(conn, 31, "Beacon", settings.power, "Fortified")
    _system(conn, 32, "Port", settings.power, "Fortified")
    _system(conn, 33, "Uplink", "Li Yong-Rui", "Exploited")
    _station(conn, 320, 32, "Port", "S")
    _station(conn, 330, 33, "Relay", "S")
    conn.execute("UPDATE stations SET station_type='Coriolis' WHERE market_id=320")
    conn.execute("UPDATE stations SET station_type='MegaShip' WHERE market_id=330")
    repo.upsert_signal_sighting(
        conn,
        SignalSighting(31, "Beacon", "Synthetic", "NavBeacon", None, "compromised_nav_beacon", _ago(1), "journal"),
    )
    assert engine._activity_destinations(conn, settings, RULES, frozenset({"holoscreen_hacking"})) == {32: "Port"}
    assert engine._activity_destinations(conn, settings, RULES, frozenset({"scan_datalinks"})) == {33: "Uplink"}
    repo.set_chosen_activities(conn, {"bounty_hunting"})
    calibration = score.Calibration(
        bounty_credits_per_hour=1_000_000,
        bounty_speed_by_site={"compromised_nav_beacon": 5_008_000},
        bounty_site_samples={"compromised_nav_beacon": 2},
    )
    monkeypatch.setattr(score, "calibrate", lambda *args, **kwargs: calibration)
    (beacon,) = engine.generate(conn, settings, RULES, now=NOW)
    assert beacon.system_address == 31 and beacon.best_activity == "bounty_hunting"
    assert beacon.merits_per_hour_est == 1000 and beacon.system_res_level is None
    _station(conn, 310, 31, "Small Port", "S")
    mixed = engine.evaluate_system(
        conn,
        31,
        "Beacon",
        replace(settings, required_pad="L"),
        RULES,
        NOW,
        None,
        activities=frozenset({"bounty_hunting", engine.MINING_ACTIVITY}),
        calibration=calibration,
    )
    assert mixed.status != "exclu" and mixed.best_activity == "bounty_hunting"


def test_statuses_and_ranking(conn: sqlite3.Connection, settings: Settings) -> None:
    _populate(conn)
    result = engine.generate(conn, settings, RULES, now=NOW)
    by_name = {c.system_name: c for c in result}
    alpha = by_name["Alpha"]
    assert alpha.status == "à vérifier" and alpha.best_commodity == "platinum" and alpha.best_sell_price == 57520
    assert alpha.best_station == "Alpha Port" and alpha.best_station_pad == "M" and alpha.ring_classes == ["metallic"]
    assert alpha.res_level == "res_hazardous" and alpha.carrier_status == "inconnu" and alpha.distance_ly == 30.0
    assert [o["commodity"] for o in alpha.alternatives] == [
        "platinum",
        "painite",
    ]  # bromellite écartée : anneau incompatible
    assert "absence de Porte-vaisseaux de forteresse (scan FSS sur place)" in alpha.checklist
    assert any(f"teneur en {commodity('platinum')}" in item for item in alpha.checklist)
    # système de ta puissance : plus exclu, c'est une cible de renforcement (minerai extrait et vendu ici)
    beta = by_name["Beta"]
    assert beta.status == "à vérifier" and beta.pp_activity == "reinforcement"
    assert any("renforcement" in reason for reason in beta.reasons)
    assert any("jamais mesurés" in item for item in beta.checklist)
    # carrier forteresse d'Aisling Duval : il annule la sape activité par activité ; sans population ni port orbital,
    # rien de ce qui y résiste n'est possible, et c'est cela qui écarte Gamma (I3)
    gamma = by_name["Gamma"]
    assert gamma.status == "exclu" and gamma.carrier_status == "présent"
    assert gamma.evidence["exclusion"] == engine.carrier_text(RULES, "Aisling Duval") + ", et aucune n'est possible ici"
    delta = by_name["Delta"]
    # dix jours : le prix compte (la table serait vide sans cela) mais se confirme à l'amarrage ; le relevé de
    # plus de trente jours est ignoré, même mieux payé
    assert delta.status == "à vérifier" and delta.score == 70000 and delta.best_commodity == "osmium"
    assert any(item.startswith("prix à confirmer à l'amarrage : plus revu depuis 42 j") for item in delta.checklist)
    # le RES n'est qu'un bonus : signalé (anneau inconnu), jamais dans la liste à vérifier
    assert not any("RES" in item for item in delta.checklist)
    assert any(r.startswith(f"{engine.res_text('res_high')} vu (EDDN") and "anneau inconnu" in r for r in delta.reasons)
    epsilon = by_name["Epsilon"]
    assert (
        epsilon.status == "à vérifier"
        and "état Powerplay" in epsilon.checklist
        and "aucune station connue" in epsilon.reasons
    )
    assert by_name["Lembava"].status == "exclu" and any("capitale" in r for r in by_name["Lembava"].reasons)
    assert by_name["Eta"].status == "exclu" and any("pad" in r for r in by_name["Eta"].reasons)
    # Delta passe devant Alpha : son prix compte maintenant, et il porte un score
    assert [c.system_name for c in result[:2]] == ["Delta", "Alpha"]
    # trois exclus en queue de liste : Beta, système de ta puissance, est devenu une cible de renforcement
    assert all(c.status == "exclu" for c in result[-3:])
    assert "Beta" not in [c.system_name for c in result[-3:]]


def test_carrier_sighting_keeps_its_system_and_original_evidence(conn: sqlite3.Connection) -> None:
    def sighting(address: int, name: str, kind: str, hours: float, source: str) -> None:
        repo.upsert_signal_sighting(conn, SignalSighting(address, None, name, None, None, kind, _ago(hours), source))

    sighting(100, "Z", "stronghold_carrier", 8, "first")
    sighting(100, "A", "stronghold_carrier", 8, "second")
    sighting(100, "newer", "stronghold_carrier", 2, "newer")
    sighting(200, "elsewhere", "stronghold_carrier", 10, "elsewhere")
    sighting(300, "other signal", "res_high", 10, "other")

    assert engine._carrier_status(conn, 100, []) == ("présent", {"signal_seen_at": _ago(8), "source": "first"})
    assert engine._carrier_status(conn, 200, []) == ("présent", {"signal_seen_at": _ago(10), "source": "elsewhere"})
    assert engine._carrier_status(conn, 300, []) == ("inconnu", {})


def test_store_and_render(conn: sqlite3.Connection, settings: Settings) -> None:
    _populate(conn)
    result = engine.generate(conn, settings, RULES, now=NOW)
    run_id = engine.store(conn, settings, result, {"test": True})
    rows = conn.execute(
        "SELECT rank, system_name, status, best_sell_price FROM candidates WHERE run_id = ? ORDER BY rank", (run_id,)
    ).fetchall()
    assert rows[0]["system_name"] == "Delta" and rows[0]["best_sell_price"] == 70000 and len(rows) == 7
    run = conn.execute("SELECT power, mode, candidate_count FROM candidate_runs WHERE run_id = ?", (run_id,)).fetchone()
    assert tuple(run) == ("Arissa Lavigny-Duval", "undermining", 7)
    text = engine.render(result, top=5, now=NOW)
    # le terminal écrit le mot du statut ; la base garde la clé
    assert "Alpha" in text and "Alpha Port" in text and "à confirmer sur place" in text
    assert "7 systèmes évalués" in text and "écartés" in text and "recommandable" not in text
    assert "Lembava" not in text.split("systèmes évalués")[0]


def test_pinned_comparison_uses_one_ranking_and_explains_active_filters(conn, settings):
    from emerit import i18n
    from emerit.app import destination_inspection, present

    _populate(conn)
    ranked = engine.generate(conn, settings, RULES, now=NOW)
    run = engine.store(conn, settings, ranked, {"test": True})
    selection = [(r.system_address, r.system_name) for r in ranked[:2]] + [(998, "Uncharted")]
    filtered = present.CandidateFilter(price_min=9999999, hide_excluded=False)
    _station(conn, 99123, 998, "Small port", "S")
    rows = destination_inspection.inspect(conn, run, selection, filtered, NOW, RULES, i18n.lang("fr"), "fr")
    assert [r["address"] for r in rows] == [address for address, _ in selection]
    assert all("Prix min" in r["filters"] and r["price"] for r in rows[:2])
    assert all(fragment in rows[2]["absent"] for fragment in ("aucun anneau", "· S.", "Coordonnées", "Aucun prix"))
    eta = next(candidate for candidate in ranked if candidate.system_name == "Eta")
    (excluded,) = destination_inspection.inspect(
        conn, run, [(eta.system_address, eta.system_name)], present.CandidateFilter(), NOW, RULES, i18n.lang("fr"), "fr"
    )
    assert any("pad" in explanation for explanation in excluded["filters"])
    assert destination_inspection.inspect(conn, run + 1, selection, filtered, NOW, RULES, i18n.lang("fr"), "fr") is None


def test_recommandable_requires_verified_carrier_absence(conn: sqlite3.Connection, settings: Settings) -> None:
    _populate(conn)
    result = engine.generate(conn, settings, RULES, now=NOW)
    assert not [c for c in result if c.status == "recommandable"]


def _ring(
    conn: sqlite3.Connection, address: int, system: str, body_id: int, body: str, rings: list[tuple[str, str]]
) -> None:
    repo.upsert_body_rings(
        conn,
        address,
        system,
        body_id,
        body,
        "CommonResources",
        [{"name": name, "class": klass} for name, klass in rings],
        100.0,
        _ago(2),
        "journal",
    )


def _site(conn: sqlite3.Connection, address: int, system: str, ring: str, res_level: str) -> None:
    repo.upsert_site(
        conn,
        source="edpm_res",
        system_name=system,
        ring_name=ring,
        material="",
        res_level=res_level,
        overlap="",
        note=None,
        source_url=None,
        fetched_at=_ago(1),
        system_address=address,
    )


def test_site_ring_drives_compatibility_and_belts_are_ignored(conn: sqlite3.Connection, settings: Settings) -> None:
    # Theta : RES dangereux listé sur « 4 B Ring » (rocheux), ceinture métallique autour de l'étoile, palladium acheté cher
    _system(conn, 800, "Theta", "Edmund Mahon", "Fortified")
    _res(conn, 800, "res_hazardous", "eddn", 3)
    _ring(conn, 800, "Theta", 0, "Theta", [("Theta A Belt", "eRingClass_Metalic")])
    _ring(
        conn,
        800,
        "Theta",
        30,
        "Theta 4",
        [("Theta 4 A Ring", "eRingClass_Rocky"), ("Theta 4 B Ring", "eRingClass_Rocky")],
    )
    _site(conn, 800, "Theta", "4 B Ring", "Hazardous")
    _station(conn, 8001, 800, "Theta Enterprise", "L")
    _market(conn, 8001, "palladium", 150000, 900000, 2)
    _market(conn, 8001, "gold", 140000, 900000, 2)
    _market(conn, 8001, "gallite", 50000, 900000, 2)
    _market(conn, 8001, "bertrandite", 45000, 900000, 2)
    theta = engine.evaluate_one(conn, 800, "Theta", settings, RULES, now=NOW)
    assert theta.ring_classes == ["rocky"] and theta.best_commodity == "gallite"
    assert [o["commodity"] for o in theta.evidence["rejected"]] == ["palladium", "gold", "bertrandite"]
    assert any(r.startswith("mis de côté : ") and "Palladium" in r for r in theta.reasons)
    assert "Theta 4 B Ring" in (theta.site_summary or "") and "roch" in theta.site_summary
    assert not any("anneau visé inconnu" in item for item in theta.checklist)
    assert theta.evidence["system_ring_classes"] == ["rocky"]  # la ceinture métallique n'est pas un anneau
    assert theta.best_share is None and theta.best_prior == round(4 / 23, 3)

    # Iota : deux classes d'anneaux planétaires, aucun anneau de site connu : ambiguïté dans la liste de vérification
    _system(conn, 900, "Iota", "Edmund Mahon", "Fortified")
    _res(conn, 900, "res_high", "eddn", 3)
    _ring(conn, 900, "Iota", 5, "Iota 1", [("Iota 1 A Ring", "eRingClass_Metalic")])
    _ring(conn, 900, "Iota", 9, "Iota 2", [("Iota 2 A Ring", "eRingClass_Rocky")])
    _station(conn, 9001, 900, "Iota Hub", "L")
    _market(conn, 9001, "platinum", 60000, 3000, 2)
    iota = engine.evaluate_one(conn, 900, "Iota", settings, RULES, now=NOW)
    assert iota.best_commodity == "platinum" and iota.ring_classes == ["metallic", "rocky"]
    # aucun anneau désigné (ni hotspot ni mesure) : c'est la marchandise qui reste à vérifier, pas le RES ; seul
    # l'anneau métallique donne le platine au laser, la vérification le nomme au lieu d'un « anneau visé inconnu »
    assert any(
        item.startswith(f"teneur en {commodity('platinum')} sur Iota 1 A Ring à vérifier") for item in iota.checklist
    )
    assert not any("anneau visé inconnu" in item for item in iota.checklist)
    assert iota.evidence["target_rings"] == ["Iota 1 A Ring"]
    assert not any("RES" in item for item in iota.checklist)
    # sans prospection, la part affichée est l'a priori de la table communautaire (anneau métallique)
    assert iota.best_prior == RULES.frequency_of("platinum", "metallic") == round(6 / 37, 3)
    rendered = engine.render([iota], top=1, now=NOW)
    assert f"~{iota.best_prior:.0%}" in rendered and "« ~ »" in rendered

    # Kappa : seules des marchandises incompatibles avec l'anneau du site sont achetées
    _system(conn, 950, "Kappa", "Edmund Mahon", "Fortified")
    _res(conn, 950, "res_hazardous", "eddn", 3)
    _ring(conn, 950, "Kappa", 7, "Kappa 3", [("Kappa 3 A Ring", "eRingClass_Icy")])
    _site(conn, 950, "Kappa", "3 A Ring", "Haz")
    _station(conn, 9501, 950, "Kappa Port", "L")
    _market(conn, 9501, "platinum", 60000, 3000, 2)
    kappa = engine.evaluate_one(conn, 950, "Kappa", settings, RULES, now=NOW)
    assert kappa.best_commodity is None and any("incompatibles avec l'anneau du site" in r for r in kappa.reasons)
    assert any("minerai compatible avec l'anneau du site (glace)" in item for item in kappa.checklist)
    text = engine.render([theta, iota, kappa], top=5, now=NOW)
    assert "site : Theta 4 B Ring" in text and "métal,roch ?" in text and "roch ?" not in text.split("Iota")[0]


def test_prospecting_measures_content_and_rejects_absent_commodities(conn, settings):
    """Historical identity: D419 records readings but refuses absence or site-strength claims."""
    from tests.d419_observation_fixtures import journal_sessions, material, site

    site(conn, rings=[("2 A Ring", "eRingClass_Rocky", {"gallite": 80000, "coltan": 60000, "bauxite": 30000})])
    readings = [material("gallite", 20) for _ in range(15)]
    for reading in readings:
        reading["Materials"].append({"Name": "bauxite", "Proportion": 0})
    journal_sessions(conn, settings, [("Twin 2 A Ring", readings)])
    observed = engine._prospecting(conn, 1700, "Twin")["2 a"]["materials"]
    assert observed["gallite"]["event_known"] == observed["gallite"]["event_positive"] == 15
    assert observed["bauxite"]["event_known"] == 15 and observed["bauxite"]["event_positive"] == 0
    assert observed["bauxite"]["event_mean"] == 0 and "coltan" not in observed
    candidate = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW)
    assert candidate.best_share is None and candidate.status != "exclu"
    assert candidate.best_station == "Twin Port" and candidate.res_level == "res_hazardous"
    assert not any("teneur mesurée" in value for value in candidate.reasons + candidate.verified)
    assert not any(
        item["commodity"] == "coltan" and "absent" in item["reason"] for item in candidate.evidence["rejected"]
    )


def test_mining_methods_select_tables_and_core_counts(conn, settings):
    """Historical identity: method eligibility survives without an event-derived core probability."""
    from tests.d419_observation_fixtures import journal_sessions, material, site

    site(
        conn,
        rings=[("3 A Ring", "eRingClass_Icy", {"tritium": 60000, "lowtemperaturediamond": 300000, "opal": 400000})],
    )
    readings = [
        material("tritium", 20),
        material("lowtemperaturediamond", 20),
        material("tritium", 0, MotherlodeMaterial="opal"),
    ]
    journal_sessions(conn, settings, [("Twin 3 A Ring", readings)])
    evidence = engine._prospecting(conn, 1700, "Twin")["3 a"]["materials"]
    assert evidence["opal"]["motherlode"] == 1
    for methods in ({"laser"}, {"subsurface"}, {"core"}, {"laser", "core"}):
        candidate = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW, methods=frozenset(methods))
        options = {option["commodity"]: option for option in candidate.alternatives}
        assert set(candidate.mining_methods) == methods and candidate.best_share is None
        assert not any("2/15" in value or "mesurée" in value for value in candidate.verified)
        if "core" not in methods:
            assert "opal" not in options and {"tritium", "lowtemperaturediamond"} <= set(options)
        if methods == {"core"}:
            assert "tritium" not in options and candidate.best_method == "core"
        if "core" in methods:
            assert options["opal"]["usable"] and options["opal"]["merits_per_hour"] is None


def test_ring_key_normalisation() -> None:
    assert engine.ring_key("Ega 4 B Ring", "Ega") == "4 b"
    assert engine.ring_key("4 Ring B", "Ega") == "4 b"
    assert engine.ring_key("1 Pegasi B 6 A Ring", "1 Pegasi") == "b 6 a"
    assert engine.ring_key("B 6 A Ring", "1 Pegasi") == "b 6 a"
    assert engine.ring_key(None, "Ega") is None and engine.is_belt("Ega A Belt") and not engine.is_belt("Ega 4 B Ring")


def test_legacy_prospecting_does_not_prove_absence_or_low_content(conn: sqlite3.Connection, settings: Settings) -> None:
    # Legacy material mentions do not prove the number of covered events or absence of coltan.
    _system(conn, 970, "Lambda", "Edmund Mahon", "Fortified")
    _res(conn, 970, "res_hazardous", "eddn", 3)
    _ring(conn, 970, "Lambda", 30, "Lambda 4", [("Lambda 4 B Ring", "eRingClass_Rocky")])
    _site(conn, 970, "Lambda", "4 B Ring", "Hazardous")
    _station(conn, 9701, 970, "Lambda Enterprise", "L")
    _market(conn, 9701, "gallite", 50000, 900000, 2)
    _market(conn, 9701, "bauxite", 1200, 900000, 2)
    _market(conn, 9701, "coltan", 40000, 900000, 2)
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " cycle_id, res_classes, res_drops, res_drop_list, docked, first_event_id, last_event_id)"
        " VALUES (1, 970, 'Lambda', ?, ?, 'FSDJump', 1, '[]', 0, '[]', '[]', 1, 1)",
        (_ago(3), _ago(2)),
    )
    conn.execute(
        "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, body_id, body_name, res_class,"
        " threat, started_at, ended_at, end_reason, duration_s, tons, refined, prospected, prospect_summary, prospectors,"
        " collectors, tons_per_hour) VALUES (1, 1, 970, 'Lambda', 32, 'Lambda 4 B Ring', 'res_hazardous', 4, ?, ?,"
        " 'supercroisière', 600, 0, '{}', 15, ?, 16, 0, NULL)",
        (
            _ago(3),
            _ago(2.8),
            '{"bauxite": {"count": 10, "max": 37.3, "sum": 212.0}, "gallite": {"count": 6, "max": 25.7, "sum": 120.0}}',
        ),
    )
    lam = engine.evaluate_one(conn, 970, "Lambda", settings, RULES, now=NOW)
    assert lam.best_commodity == "gallite" and lam.best_share is None
    assert lam.status != "exclu" and not any("trop faible" in r for r in lam.reasons)
    assert not any(o["commodity"] == "coltan" and "absent" in o["reason"] for o in lam.evidence["rejected"])
    assert not any("teneur en Gallite mesurée" in v for v in lam.verified)
    legacy = engine._prospecting(conn, 970, "Lambda")
    assert all(item["event_share"] is None for entry in legacy.values() for item in entry["materials"].values())

    # A low legacy count is also not an event-level measurement.
    _system(conn, 980, "Mu", "Edmund Mahon", "Fortified")
    _res(conn, 980, "res_hazardous", "eddn", 3)
    _ring(conn, 980, "Mu", 30, "Mu 4", [("Mu 4 B Ring", "eRingClass_Rocky")])
    _site(conn, 980, "Mu", "4 B Ring", "Hazardous")
    _station(conn, 9801, 980, "Mu Enterprise", "L")
    _market(conn, 9801, "gallite", 50000, 900000, 2)
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " cycle_id, res_classes, res_drops, res_drop_list, docked, first_event_id, last_event_id)"
        " VALUES (2, 980, 'Mu', ?, ?, 'FSDJump', 1, '[]', 0, '[]', '[]', 2, 2)",
        (_ago(3), _ago(2)),
    )
    conn.execute(
        "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, body_id, body_name, res_class,"
        " threat, started_at, ended_at, end_reason, duration_s, tons, refined, prospected, prospect_summary, prospectors,"
        " collectors, tons_per_hour) VALUES (2, 2, 980, 'Mu', 32, 'Mu 4 B Ring', 'res_hazardous', 4, ?, ?,"
        " 'supercroisière', 600, 0, '{}', 15, ?, 16, 0, NULL)",
        (_ago(3), _ago(2.8), '{"gallite": {"count": 1, "max": 10.0, "sum": 10.0}}'),
    )
    mu = engine.evaluate_one(conn, 980, "Mu", settings, RULES, now=NOW)
    assert not any("teneur mesurée trop faible" in reason for reason in mu.reasons)
    assert mu.best_share is None


def test_mining_methods_select_tables_without_treating_legacy_counts_as_proof(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    _system(conn, 990, "Sigma", "Edmund Mahon", "Fortified")
    _res(conn, 990, "res_hazardous", "eddn", 3)
    _ring(conn, 990, "Sigma", 7, "Sigma 3", [("Sigma 3 A Ring", "eRingClass_Icy")])
    _site(conn, 990, "Sigma", "3 A Ring", "Hazardous")
    _station(conn, 9901, 990, "Sigma Port", "L")
    _market(conn, 9901, "opal", 900000, 3000, 2)
    _market(conn, 9901, "lowtemperaturediamond", 300000, 3000, 2)
    _market(conn, 9901, "tritium", 60000, 3000, 2)
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " cycle_id, res_classes, res_drops, res_drop_list, docked, first_event_id, last_event_id)"
        " VALUES (3, 990, 'Sigma', ?, ?, 'FSDJump', 1, '[]', 0, '[]', '[]', 3, 3)",
        (_ago(3), _ago(2)),
    )
    conn.execute(
        "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, body_id, body_name, res_class,"
        " threat, started_at, ended_at, end_reason, duration_s, tons, refined, prospected, prospect_summary, prospectors,"
        " collectors, tons_per_hour) VALUES (3, 3, 990, 'Sigma', 8, 'Sigma 3 A Ring', 'res_hazardous', 4, ?, ?,"
        " 'supercroisière', 600, 0, '{}', 15, ?, 16, 0, NULL)",
        (
            _ago(3),
            _ago(2.8),
            '{"tritium": {"count": 9, "max": 30.0, "sum": 180.0}, "lowtemperaturediamond": {"count": 6, "max": 25.0, "sum": 120.0}, "opal": {"count": 0, "max": 0.0, "sum": 0.0, "motherlode": 2}}',
        ),
    )
    laser = engine.evaluate_one(conn, 990, "Sigma", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    # Method eligibility survives, but legacy mentions cannot decide a measured ranking.
    assert laser.mining_methods == ["laser"] and laser.best_share is None
    assert {"lowtemperaturediamond", "tritium"} <= {o["commodity"] for o in laser.alternatives}
    assert "opal" not in {o["commodity"] for o in laser.alternatives}
    sub = engine.evaluate_one(conn, 990, "Sigma", settings, RULES, now=NOW, methods=frozenset({"subsurface"}))
    assert sub.best_commodity in {"tritium", "lowtemperaturediamond"} and sub.best_method == "subsurface"
    core = engine.evaluate_one(conn, 990, "Sigma", settings, RULES, now=NOW, methods=frozenset({"core"}))
    assert core.best_method == "core" and core.best_share is None
    assert not any("cœurs de" in v and "2/15" in v for v in core.verified)
    assert "tritium" not in {o["commodity"] for o in core.alternatives}
    both = engine.evaluate_one(conn, 990, "Sigma", settings, RULES, now=NOW, methods=frozenset({"laser", "core"}))
    # sans session qui ouvre un cœur, l'opale n'a aucun débit (D200) : elle reste une option, après les diamants au
    # laser, qui se chiffrent ; seule, elle serait retenue sans score (ci-dessus)
    assert both.mining_methods == ["laser", "core"] and both.best_share is None
    assert {o["commodity"] for o in both.alternatives} >= {"opal", "tritium"}
    opal_option = next(o for o in both.alternatives if o["commodity"] == "opal")
    assert opal_option["usable"] and opal_option["merits_per_hour"] is None
    assert core.merits_per_hour_est is None and core.merit_score["tons_per_hour"]["value"] is None
    assert "(minage laser, cœur)" in engine.render([both], top=3, now=NOW)


def test_planetary_mining_uses_landable_bodies(conn: sqlite3.Connection, settings: Settings) -> None:
    # Tau : aucun anneau ; un corps rocheux posable avec 3 emplacements d'extraction (signaux FSS) et un corps glacé
    _system(conn, 995, "Tau", "Edmund Mahon", "Fortified")
    repo.upsert_body(conn, 995, "Tau", 4, "Tau 2 a", "Rocky body", "rocky", True, 850.0, 0.31, _ago(4), "journal")
    repo.upsert_body_mining_locations(conn, 995, "Tau", 4, "Tau 2 a", 3, _ago(3), "journal")
    repo.upsert_body(conn, 995, "Tau", 6, "Tau 3", "Icy body", "icy", True, 1200.0, 0.12, _ago(4), "journal")
    _station(conn, 9951, 995, "Tau Landing", "L")
    _market(conn, 9951, "bastnasite", 90000, 3000, 2)
    _market(conn, 9951, "platinum", 60000, 3000, 2)
    _market(conn, 9951, "helium3", 40000, 3000, 2)
    rhino = engine.evaluate_one(conn, 995, "Tau", settings, RULES, now=NOW, methods=frozenset({"planetary"}))
    assert rhino.mining_methods == ["planetary"] and rhino.best_commodity == "bastnasite"
    rocky, rocky_short = terms.term("body_class", "rocky"), terms.term("body_class", "rocky", short=True)
    assert rhino.best_method == "planetary" and rhino.site_kind == "body" and rhino.site_label == f"2 a ({rocky_short})"
    assert rhino.landable_bodies == 2 and f"2 a ({rocky}, 3 emplacement(s), 0.31 g)" in (rhino.planetary_summary or "")
    assert any("3 emplacement(s) d'extraction planétaire sur 2 a" in v for v in rhino.verified)
    assert any(f"rendement du Rhino en {commodity('bastnasite')}" in item for item in rhino.checklist)
    assert not any("RES" in item for item in rhino.checklist) and rhino.status == "à vérifier"
    assert any("site au sol" in r for r in rhino.reasons)
    assert rhino.locations_seen == 3 and engine._verification_flags(rhino) == "E"
    # sans RES ni liste, Tau n'entre dans l'univers que pour le minage planétaire (emplacements vus)
    planetary_universe = engine.generate(conn, settings, RULES, now=NOW, methods=frozenset({"planetary"}))
    assert "Tau" in {c.system_name for c in planetary_universe}
    laser_universe = engine.generate(conn, settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert "Tau" not in {c.system_name for c in laser_universe}
    assert {o["commodity"] for o in rhino.alternatives} == {"bastnasite", "platinum", "helium3"}
    helium = next(o for o in rhino.alternatives if o["commodity"] == "helium3")
    assert helium["site"] == "3" and helium["body"]["class"] == "icy" and helium["method"] == "planetary"
    laser = engine.evaluate_one(conn, 995, "Tau", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    # Sans anneau connu, le marché existe mais ne prouve pas un site minable au laser.
    assert laser.best_commodity is None and laser.merits_per_hour_est is None
    assert any(o["commodity"] == "platinum" and o.get("method_unknown") for o in laser.alternatives)
    # un RES absent ne met plus rien dans la liste : c'est une note, le minage reste possible
    assert not any("RES" in item for item in laser.checklist) and laser.planetary_summary is None
    assert any("site ou méthode de minage à confirmer" in reason for reason in laser.reasons)
    both = engine.evaluate_one(conn, 995, "Tau", settings, RULES, now=NOW, methods=frozenset({"laser", "planetary"}))
    assert both.mining_methods == ["laser", "planetary"] and {o["method"] for o in both.alternatives} == {
        None,
        "planetary",
    }
    text = engine.render([rhino], top=3, now=NOW)
    assert f"2 a ({rocky_short})" in text and f"corps posables : 2 a ({rocky}" in text and "minage planétaire" in text
    stored = rhino.as_row()["evidence"]
    assert stored["site_kind"] == "body" and stored["landable_bodies"] == 2 and stored["bodies"][0]["short"] == "2 a"

    # Upsilon : seul un corps glacé est posable, la bastnäsite (rocheux) est écartée
    _system(conn, 996, "Upsilon", "Edmund Mahon", "Fortified")
    repo.upsert_body(conn, 996, "Upsilon", 2, "Upsilon 1", "Icy body", "icy", True, 300.0, 0.2, _ago(4), "journal")
    _station(conn, 9961, 996, "Upsilon Dock", "L")
    _market(conn, 9961, "bastnasite", 90000, 3000, 2)
    upsilon = engine.evaluate_one(conn, 996, "Upsilon", settings, RULES, now=NOW, methods=frozenset({"planetary"}))
    assert upsilon.best_commodity is None and upsilon.evidence["rejected"][0]["reason"] == "corps posables glace"
    assert any("incompatibles avec les corps posables (glace)" in r for r in upsilon.reasons)


def _omega(conn: sqlite3.Connection) -> None:
    # Omega : platine à 60 000 cr/t, trois sessions de minage à toi ailleurs, aucune vente de minerai appariée
    _system(conn, 997, "Omega", "Edmund Mahon", "Fortified")
    _res(conn, 997, "res_hazardous", "eddn", 3)
    _ring(conn, 997, "Omega", 3, "Omega 1", [("Omega 1 A Ring", "eRingClass_Metalic")])
    _site(conn, 997, "Omega", "1 A Ring", "Hazardous")
    _station(conn, 9971, 997, "Omega Hub", "L")
    _market(conn, 9971, "platinum", 60000, 3000, 2)
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " cycle_id, res_classes, res_drops, res_drop_list, docked, first_event_id, last_event_id)"
        " VALUES (7, 998, 'Elsewhere', ?, ?, 'FSDJump', 1, '[]', 0, '[]', '[]', 7, 7)",
        (_ago(30), _ago(29)),
    )
    for index, (duration, tons) in enumerate(((1800, 20), (3600, 60), (2400, 30))):
        conn.execute(
            "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, started_at, ended_at,"
            " end_reason, duration_s, tons, refined, prospected, prospect_summary, tons_per_hour, tools)"
            " VALUES (?, 7, 998, 'Elsewhere', ?, ?, 'saut', ?, ?, '{}', 0, '{}', ?, 'laser_medium')",
            (20 + index, _ago(30), _ago(29), duration, tons, round(tons / (duration / 3600), 1)),
        )


def test_merit_score_uses_your_sessions_and_the_rules_formula(conn: sqlite3.Connection, settings: Settings) -> None:
    _omega(conn)
    omega = engine.evaluate_one(conn, 997, "Omega", settings, RULES, now=NOW)
    score = omega.merit_score or {}
    assert omega.score_confidence == "C" and score["tons_per_hour"]["value"] == 45.0  # médiane de 40, 60, 45 t/h
    assert score["tons_per_hour"]["source"] == "toi" and score["merits_per_ton"]["source"] == "règles"
    # loi linéaire des règles (niveau sans pénalité, puissance non vulnérable), lots de 2 t : 0,6768 × 120 = 81,2,
    # tronqué à 81 mérites, soit 40,5/t, puis le bonus Undermining d'Arissa (+15 %) : 46,58 mérites/t ; pénalités non
    # relevées : comptées au niveau supposé Standard / Very High (×0,5), soit 23,29, ce que la loi livrée au niveau
    # Standard / Very High donnait déjà (23,0, à la troncature près)
    assert score["penalty"]["value"] == 0.5 and "niveau supposé" in score["penalty"]["detail"]
    assert score["merits_per_ton"]["value"] == 23.29 and omega.merits_per_hour_est == 1048.0
    assert any("temps de boucle non compté" in note for note in score["notes"])
    text = engine.render([omega], top=1, now=NOW)
    assert "1 048 C" in text and "Score : mérites par heure théoriques" in text
    ticks: list[int] = []
    ordered = engine.generate(conn, settings, RULES, now=NOW, pace=lambda: ticks.append(1))
    assert ordered[0].merits_per_hour_est == max(c.merits_per_hour_est or 0 for c in ordered)
    assert len(ticks) == len(ordered) // engine.PACE_EVERY  # la main est rendue tous les PACE_EVERY systèmes


def test_explicit_mining_target_refusal_applies_to_the_guide_hold_and_ranking(conn, settings):
    _omega(conn)
    key = engine.MINING_ACTIVITY
    mining = RULES.activities[key]
    custom = replace(RULES, activities={**RULES.activities, key: replace(mining, targets=("reinforcement",))})

    def guide(rules):
        return views.guide_view(conn, settings, rules, 997, "Omega", now=NOW, hold={"platinum": 4})

    allowed = guide(RULES)
    assert allowed["candidate"]["merits_per_hour_est"] == 1048.0
    assert allowed["sale_plan"]["total_merits"] > 0
    refused = guide(custom)
    (decision,) = refused["activity_target_rules"][key]
    assert decision.eligible is False and decision.effect == "undermining"
    score = next(s for s in refused["candidate"]["activity_scores"] if s["key"] == key)
    assert score.get("blocked") == "effect_ineligible" and score["merits_per_hour"] is None
    assert refused["candidate"]["merit_score"]["merits_per_hour"] is None
    alternatives = refused["candidate"]["evidence"]["alternatives"]
    assert alternatives and all(not sale["rate_admitted"] and sale["merits_per_hour"] is None for sale in alternatives)
    assert refused["sale_plan"]["total_merits"] == 0
    assert refused["sale_plan"]["items"][0]["best"]["station"] == "Omega Hub"
    ranked = next(c for c in engine.generate(conn, settings, custom, now=NOW) if c.system_address == 997)
    assert ranked.merits_per_hour_est is None and ranked.best_activity != key
    run = engine.store(conn, settings, [ranked], {})
    for selection, excluded in (({key}, True), ({key, "bounty_hunting"}, False), ({key}, True)):
        engine.apply_activity_choice(ranked, frozenset(selection))
        assert (ranked.status == "exclu") == excluded
        assert engine.rerank(conn, run, frozenset(selection)) == 1
        assert conn.execute("SELECT status FROM candidates WHERE run_id=?", (run,)).fetchone()[0] == ranked.status

    exception = replace(custom.activities[key], undermining_against=("Edmund Mahon",))
    scoped = replace(custom, activities={**custom.activities, key: exception})
    assert guide(scoped)["candidate"]["merits_per_hour_est"] == 1048.0
    unknown_owner = engine.Candidate(997, "Omega", pp_activity="undermining")
    assert key not in engine.activity_blocks(unknown_owner, scoped)
    assert key not in engine.activity_blocks(replace(unknown_owner, pp_activity=None), custom)

    for partial in (
        replace(RULES, activities={name: rule for name, rule in RULES.activities.items() if name != key}),
        replace(RULES, activities={**RULES.activities, key: replace(mining, targets=())}),
    ):
        uncertain = guide(partial)
        assert key not in uncertain["activity_target_rules"]
        assert uncertain["candidate"]["merits_per_hour_est"] == 1048.0


def test_powerplay_context_frontline_penalties_and_score(conn: sqlite3.Connection, settings: Settings) -> None:
    # territoire d'Arissa : deux systèmes contrôlés (un Exploited compte aussi) ; cible ennemie Rho à 10 AL du plus proche
    _system(conn, 1001, "Home Fortified", settings.power, "Fortified", 0.0)
    _system(conn, 1002, "Home Exploited", settings.power, "Exploited", 100.0)
    _system(conn, 998, "Rho", "Edmund Mahon", "Fortified", 110.0)
    repo.upsert_system(conn, 998, "Rho", 110.0, 0.0, 0.0, _ago(1), 4_685_476)
    _res(conn, 998, "res_hazardous", "eddn", 3)
    _ring(conn, 998, "Rho", 3, "Rho 1", [("Rho 1 A Ring", "eRingClass_Metalic")])
    _site(conn, 998, "Rho", "1 A Ring", "Hazardous")
    _station(conn, 9981, 998, "Rho Hub", "L")
    _market(conn, 9981, "platinum", 60000, 3000, 2)
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " cycle_id, res_classes, res_drops, res_drop_list, docked, first_event_id, last_event_id)"
        " VALUES (8, 999, 'Elsewhere', ?, ?, 'FSDJump', 1, '[]', 0, '[]', '[]', 8, 8)",
        (_ago(30), _ago(29)),
    )
    for index, (duration, tons) in enumerate(((1800, 20), (3600, 60), (2400, 30))):
        conn.execute(
            "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, started_at, ended_at,"
            " end_reason, duration_s, tons, refined, prospected, prospect_summary, tons_per_hour, tools)"
            " VALUES (?, 8, 999, 'Elsewhere', ?, ?, 'saut', ?, ?, '{}', 0, '{}', ?, 'laser_medium')",
            (30 + index, _ago(30), _ago(29), duration, tons, round(tons / (duration / 3600), 1)),
        )
    rho = engine.evaluate_one(conn, 998, "Rho", settings, RULES, now=NOW)
    assert rho.pp_activity == "undermining" and rho.bonus == 0.15 and rho.population == 4_685_476
    # la ligne de front est le Fortified ou Stronghold le plus proche (wiki Powerplay) : l'Exploited à 10 AL
    # n'est pas un point d'appui
    assert rho.frontline_distance_ly == 110.0 and rho.frontline_system == "Home Fortified"
    assert rho.frontline_state == "Fortified" and rho.ssp is None
    score = rho.merit_score or {}
    # une pénalité inconnue n'est pas « aucune pénalité » : le niveau supposé du fichier de règles, et c'est dit
    assert score["penalty"]["value"] == 0.5 and "non relevées" in score["penalty"]["detail"]
    assumed = (
        f"SSP {terms.term('penalty_level', 'standard', 'fr')} / BFP {terms.term('penalty_level', 'very_high', 'fr')}"
    )
    assert f"niveau supposé {assumed}" in score["penalty"]["detail"]
    # sans pénalités relevées : 40,5 mérites/t × 1,15 de bonus × 0,5, confiance C
    assert score["merits_per_ton"]["value"] == 23.29 and rho.score_confidence == "C"
    assert any("non relevées" in note for note in score["notes"])
    undermining = terms.term("effect", "undermining")
    assert f"bonus {undermining} +15%" in score["merits_per_ton"]["detail"]
    text = engine.render([rho], top=1, now=NOW)
    # le terminal écrit les termes du jeu dans ceux de l'affichage (le réglage, sinon le client français)
    fortified = terms.term("pp_state", "Fortified")
    assert (
        f"{undermining} contre Edmund Mahon (bonus +15%)" in text
        and f"front à 110 AL (Home Fortified, {fortified})" in text
    )
    assert (
        "population 4,7 M" in text
        and "pénalités de déstabilisation non relevées" in text
        and "   110 " in text.split("\n")[2]
    )
    # pénalités relevées au panneau : SSP High, BFP Standard, rapportées à la loi des règles, celle du niveau sans
    # pénalité : 2/3 pour la SSP, 1 pour la BFP
    repo.set_system_penalties(conn, 998, "Rho", "high", "standard", 2958, _ago(2), None)
    rho = engine.evaluate_one(conn, 998, "Rho", settings, RULES, now=NOW)
    assert rho.ssp == "high" and rho.bfp == "standard"
    score = rho.merit_score or {}
    assert score["penalty"]["value"] == 0.667 and score["penalty"]["source"] == "règles"
    assert score["merits_per_ton"]["value"] == round(40.5 * 1.15 * 0.667, 2)
    assert abs(rho.merits_per_hour_est - 45.0 * round(40.5 * 1.15 * 0.667, 2)) < 0.11
    assert (
        f"SSP {terms.term('penalty_level', 'high')} / BFP {terms.term('penalty_level', 'standard')}"
        in engine.render([rho], top=1, now=NOW)
    )
    # système ami : renforcement, avec le malus du fichier de règles au lieu du bonus d'Undermining
    home = engine.evaluate_one(conn, 1001, "Home Fortified", settings, RULES, now=NOW)
    assert home.pp_activity == "reinforcement" and home.frontline_distance_ly == 0.0
    assert home.bonus == RULES.bonus(settings.power, "reinforcement") < 0
    # l'éthos a son propre champ : la vulnérabilité ne vaut que contre la puissance visée (I8)
    assert home.vulnerability == 1.0 and home.ethos == RULES.ethos(settings.power, "reinforcement")
    # le malus se dit avec son signe, et la condition du renforcement est rappelée partout où l'activité s'écrit
    from emerit.app import present as ui

    reinforcement = terms.term("effect", "reinforcement")
    assert f"{reinforcement} (extrait et vendu ici), bonus -35%" in engine.context_text(home.as_row())
    # la colonne Effet, étroite : la forme courte (« renfort »), le nom entier en infobulle
    assert ui.activity_text(home.as_row()) == f"{terms.term('effect', 'reinforcement', short=True)} -35%"
    assert engine.fmt_population(312_000) == "312 k" and engine.fmt_population(None) == "?"


def test_bgs_state_reaches_candidate_and_sheet(conn: sqlite3.Connection, settings: Settings) -> None:
    _system(conn, 1300, "Boomtown", "Edmund Mahon", "Fortified")
    _res(conn, 1300, "res_hazardous", "eddn", 3)
    _ring(conn, 1300, "Boomtown", 3, "Boomtown 1", [("Boomtown 1 A Ring", "eRingClass_Metalic")])
    _site(conn, 1300, "Boomtown", "1 A Ring", "Hazardous")
    _station(conn, 13001, 1300, "Boom Port", "L")
    _market(conn, 13001, "platinum", 60000, 3000, 2)
    repo.set_system_faction(conn, 1300, "Miners Guild", "Boom", ["Boom", "CivilLiberty"], "Extraction", _ago(1))
    repo.set_station_faction(conn, 13001, "Boom", "Industrial", _ago(1))
    boom = engine.evaluate_one(conn, 1300, "Boomtown", settings, RULES, now=NOW)
    assert boom.faction_state == "Boom" and boom.faction_states == ["Boom", "CivilLiberty"]
    assert boom.economy == "Extraction" and boom.station_state == "Boom" and boom.station_economy == "Industrial"
    assert boom.controlling_faction == "Miners Guild"
    text = engine.render([boom], top=1, now=NOW)
    liberty, extraction = terms.term("bgs_state", "CivilLiberty"), terms.term("economy", "Extraction")
    boom_word = terms.term("bgs_state", "Boom")  # « Essor économique », relevé sur une capture F10 (D219)
    assert boom_word == "Essor économique"
    assert f"état BGS {boom_word} ({boom_word}, {liberty}), station {boom_word}, économie {extraction}" in text
    stored = boom.as_row()["evidence"]
    assert stored["station_state"] == "Boom" and stored["faction_states"] == ["Boom", "CivilLiberty"]


def test_sheet_renders_listed_sites_without_prospecting(conn: sqlite3.Connection, settings: Settings) -> None:
    from emerit import sheet

    _system(conn, 1400, "Quietsite", "Edmund Mahon", "Fortified")
    _res(conn, 1400, "res_hazardous", "eddn", 3)
    _ring(conn, 1400, "Quietsite", 3, "Quietsite 2", [("Quietsite 2 A Ring", "eRingClass_Icy")])
    _site(conn, 1400, "Quietsite", "2 A Ring", "Haz")
    _station(conn, 14001, 1400, "Quiet Port", "L")
    _market(conn, 14001, "tritium", 60000, 3000, 2)
    candidate = engine.evaluate_one(conn, 1400, "Quietsite", settings, RULES, now=NOW)
    data = sheet.build(conn, candidate, NOW)
    text = sheet.render(data, settings, RULES, NOW)  # plantait : variable `data` écrasée par la boucle des sites
    assert "FICHE D'ESSAI : Quietsite" in text and "Quietsite 2 A Ring" in text


def test_damaged_stations_are_not_sell_points_and_planetary_universe_is_bounded(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    # Psi : la station la mieux payée est en réparation, la seconde reste utilisable
    _system(conn, 1500, "Psi", "Edmund Mahon", "Fortified")
    _res(conn, 1500, "res_hazardous", "eddn", 3)
    _ring(conn, 1500, "Psi", 3, "Psi 1", [("Psi 1 A Ring", "eRingClass_Metalic")])
    _site(conn, 1500, "Psi", "1 A Ring", "Hazardous")
    _station(conn, 15001, 1500, "Psi Broken", "L")
    _station(conn, 15002, 1500, "Psi Port", "L")
    _market(conn, 15001, "platinum", 90000, 3000, 2)
    _market(conn, 15002, "platinum", 60000, 3000, 2)
    repo.set_station_status(conn, 15001, "UnderRepairs", _ago(1))
    psi = engine.evaluate_one(conn, 1500, "Psi", settings, RULES, now=NOW)
    assert psi.best_station == "Psi Port" and psi.best_sell_price == 60000 and psi.station_status is None
    repo.set_station_status(conn, 15001, None, _ago(0.5))  # réparée : elle reprend la tête
    assert engine.evaluate_one(conn, 1500, "Psi", settings, RULES, now=NOW).best_station == "Psi Broken"
    # univers planétaire : un corps à emplacements dans un système ami ou sans station n'en fait pas partie
    repo.upsert_body(conn, 1500, "Psi", 4, "Psi 2 a", "Rocky body", "rocky", True, 100.0, 0.3, _ago(4), "spansh")
    repo.upsert_body_mining_locations(conn, 1500, "Psi", 4, "Psi 2 a", 8, _ago(3), "spansh")
    _system(conn, 1501, "Home Mining", settings.power, "Fortified")
    _station(conn, 15011, 1501, "Home Port", "L")
    repo.upsert_body_mining_locations(conn, 1501, "Home Mining", 2, "Home Mining 1", 6, _ago(3), "spansh")
    _system(conn, 1502, "Lonely", "Edmund Mahon", "Exploited")
    repo.upsert_body_mining_locations(conn, 1502, "Lonely", 2, "Lonely 1", 6, _ago(3), "spansh")
    universe = engine._universe(conn, frozenset({"planetary"}), settings, RULES)
    assert 1500 in universe and 1501 not in universe and 1502 not in universe
    assert 1501 not in engine._universe(conn, frozenset({"laser"}), settings, RULES)


def test_penalties_are_estimated_from_your_readings(conn: sqlite3.Connection, settings: Settings) -> None:
    """La pénalité croît avec la population (SSP) et avec la distance à ta ligne de front (BFP) : un relevé borne
    les systèmes au-delà, sans jamais se faire passer pour un relevé."""
    from emerit.rules import PENALTY_LEVELS

    assert RULES.frontline_states == ("Fortified", "Stronghold")
    territory = [("Bastion", 0.0, 0.0, 0.0, "Fortified"), ("Avant-poste", 50.0, 0.0, 0.0, "Exploited")]
    point = (60.0, 0.0, 0.0)
    assert engine.nearest_own_system(territory, point)[1] == "Avant-poste"  # tout état confondu
    front = engine.nearest_own_system(territory, point, RULES.frontline_states)
    assert front == (60.0, "Bastion", "Fortified")  # l'Exploited ne fait pas front

    readings = [(1_000_000.0, "moderate"), (3_000_000.0, "high")]
    assert engine._estimate_penalty(500_000, readings) is None  # en dessous du premier relevé : rien à en dire
    assert engine._estimate_penalty(1_000_000, readings) == ("moderate", 2)
    assert engine._estimate_penalty(4_000_000, readings) == ("high", 2)
    assert engine._estimate_penalty(None, readings) is None
    assert PENALTY_LEVELS.index("high") > PENALTY_LEVELS.index("moderate")

    # un système relevé, puis un autre plus peuplé et plus loin du front : ses pénalités sont déduites
    _system(conn, 1001, "Bastion", settings.power, "Fortified", 0.0)
    _system(conn, 2001, "Relevé", "Edmund Mahon", "Fortified", 100.0)
    repo.upsert_system(conn, 2001, "Relevé", 100.0, 0.0, 0.0, _ago(1), 1_000_000)
    _res(conn, 2001, "res_high", "eddn", 3)
    repo.set_system_penalties(conn, 2001, "Relevé", "standard", "very_high", 2958, _ago(2), None)
    _system(conn, 2002, "Déduit", "Edmund Mahon", "Fortified", 200.0)
    repo.upsert_system(conn, 2002, "Déduit", 200.0, 0.0, 0.0, _ago(1), 2_000_000)
    _res(conn, 2002, "res_high", "eddn", 3)
    _ring(conn, 2002, "Déduit", 3, "Déduit 1", [("Déduit 1 A Ring", "eRingClass_Metalic")])
    _site(conn, 2002, "Déduit", "1 A Ring", "High")
    _station(conn, 20021, 2002, "Déduit Hub", "L")
    _market(conn, 20021, "platinum", 200000, 3000, 2)
    guessed = engine.evaluate_one(conn, 2002, "Déduit", settings, RULES, now=NOW)
    assert guessed.ssp is None and guessed.bfp is None  # rien n'a été relevé ici
    assert guessed.ssp_estimated == "standard" and guessed.bfp_estimated == "very_high"
    assert guessed.penalty_readings == 1
    row = guessed.as_row()
    assert present.penalties_text(row) == "~S/~VH"
    assert "déduit de tes relevés" in (present.candidate_tooltips(row, RULES)[present.COLUMN_INDEX["penalties"]] or "")
    detail = (guessed.merit_score or {})["penalty"]["detail"]
    assert "niveau déduit de tes 1 relevé(s)" in detail
    # le système relevé garde ses niveaux lus, sans « ~ »
    read = engine.evaluate_one(conn, 2001, "Relevé", settings, RULES, now=NOW)
    assert read.ssp == "standard" and read.bfp == "very_high" and read.bfp_estimated is None
    assert present.penalties_text(read.as_row()) == "S/VH"


def test_a_neighbouring_carrier_makes_another_one_unlikely(conn: sqlite3.Connection, settings: Settings) -> None:
    """A nearby carrier lowers confidence while direct sightings take precedence."""
    _system(conn, 700, "Porte", "Yuri Grom", "Stronghold")
    _station(conn, 7001, 700, "Porte Carrier", "L", stronghold=True)
    _system(conn, 701, "Voisin", "Yuri Grom", "Stronghold", x=20.0)
    _station(conn, 7011, 701, "Voisin Port", "M")
    _market(conn, 7011, "platinum", 200000, 3000, 2)
    _system(conn, 702, "Lointain", "Yuri Grom", "Stronghold", x=80.0)
    _station(conn, 7021, 702, "Lointain Port", "M")
    _market(conn, 7021, "platinum", 200000, 3000, 2)
    carriers = repo.stronghold_carrier_positions(conn)
    assert carriers == {"Yuri Grom": [(0.0, 0.0, 0.0)]}
    near = engine.evaluate_one(conn, 701, "Voisin", settings, RULES, now=NOW)
    assert near.evidence["carrier_spacing_ly"] == 20.0
    assert any(
        r.startswith("Porte-vaisseaux de forteresse improbable : un autre de Yuri Grom à 20 AL") for r in near.reasons
    )
    # la vérification reste dans la liste : l'espacement est une règle communautaire, pas une mesure
    assert any("absence de Porte-vaisseaux de forteresse" in item for item in near.checklist)
    far = engine.evaluate_one(conn, 702, "Lointain", settings, RULES, now=NOW)
    assert "carrier_spacing_ly" not in far.evidence
    assert not any("improbable" in r for r in far.reasons)
