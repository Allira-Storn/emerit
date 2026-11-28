# SPDX-License-Identifier: GPL-3.0-or-later
"""Prospective catalogue lookup uses dated quotes, not completed personal loops."""

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from emerit import fleet, rare_catalogue, rare_catalogue_plan, rare_forecast, ship_roles
from emerit.records import MarketItem
from emerit.rules import load_rules
from emerit.storage import db, repo, schema
from tests.test_fleet import add, outfit
from tests.test_rare_circuit_reader import _prepare
from tests.test_ship_roles_engine import _store
from tests.test_ship_roles_engine import owner as owner

NOW = datetime(2026, 11, 6, 8, tzinfo=UTC)
AT = "2026-11-06T07:00:00Z"
RULES = load_rules()
SHIP = {"status": "received", "capacity": 456, "required_pad": "L", "maximum_jump_range": 40.0}
CANDIDATE = {"pp_activity": "reinforcement", "controlling_power": "Arissa Lavigny-Duval"}


def port(conn, market, address, *, pad="L", carrier=0):
    conn.execute(
        "INSERT INTO stations(market_id,system_address,star_system,station_name,max_pad,is_carrier,"
        "first_seen_at,last_seen_at,last_source) VALUES (?,?,?,?,?,?,?,?,'synthetic')",
        (market, address, f"System {address}", f"Port {market}", pad, carrier, AT, AT),
    )
    repo.upsert_market(conn, market, f"System {address}", f"Port {market}", bool(carrier), AT, "synthetic")


def quote(conn, market, *, stock=600, ask=100, bid=900, demand=0, at=AT):
    repo.record_market_observations(
        conn, market, at, None, "synthetic", [MarketItem("soontillrelics", bid, ask, demand, stock)], None
    )


def setup(conn):
    repo.upsert_system(conn, 1, "Destination", 0, 0, 0, AT)
    repo.upsert_system(conn, 2, "Origin", 120, 0, 0, AT)
    port(conn, 10, 1)
    port(conn, 20, 2)
    quote(conn, 20)


def run(conn, **kwargs):
    return rare_catalogue_plan.load(
        conn,
        kwargs.pop("rules", RULES),
        now=NOW,
        system_address=1,
        selected=kwargs.pop("selected", SHIP),
        candidate=kwargs.pop("candidate", CANDIDATE),
        **kwargs,
    )


def test_reference_catalogue_has_native_symbols_without_static_stock():
    assert rare_catalogue.known_rare("SoontillRelics")
    assert not rare_catalogue.known_rare("waterpurifiers")
    assert len(rare_catalogue.symbols()) == 139
    assert rare_catalogue.catalogue()["goods"]["soontillrelics"] == 128668018
    assert set(rare_catalogue.catalogue()) == {"source", "source_sha256", "retrieved", "license", "goods"}


def test_one_quoted_port_survives_the_offer_cap_without_displacing_originals(conn):
    setup(conn)
    for market in range(30, 50):
        port(conn, market, 1)
    quote(conn, 49, stock=0, ask=0, bid=900, demand=100)
    result = run(conn)
    assert len(result["planning_offers"]) == 16
    assert [row["destination"]["market_id"] for row in result["planning_offers"]] == [10, *range(30, 45)]
    assert result["quoted_alternative"]["destination"]["market_id"] == 49
    assert result["quoted_alternative"]["bid"] == 900
    assert result["coverage"]["quoted_alternative_count"] == 1


def test_quoted_offer_already_in_originals_is_not_duplicated(conn):
    setup(conn)
    quote(conn, 10, stock=0, ask=0, bid=900, demand=100)
    result = run(conn)
    assert len(result["planning_offers"]) == 1
    assert result["planning_offers"][0]["bid"] == 900
    assert "quoted_alternative" not in result
    assert result["coverage"]["quoted_alternative_count"] == 0


def test_one_seller_without_rarity_snapshot_or_destination_quote_yields_effort(conn):
    setup(conn)
    result = run(conn)
    offer = result["planning_offers"][0]
    assert offer["quantity"] == 456
    assert offer["bid"] is offer["sale_price_at"] is None
    assert offer["distance_ly"] == 120
    forecast = rare_forecast.estimate({}, SHIP, result)
    assert forecast["quantity"] == 456 and forecast["duration_seconds"] > 0
    assert forecast["merits"] is forecast["merits_per_hour"] is None
    assert "planned_empty_hold" in forecast["assumptions"]


@pytest.mark.parametrize("stock,expected", [(80, 80), (400, 400), (600, 456), (0, None), (None, None)])
def test_latest_stock_and_nominal_capacity_bound_future_load(conn, stock, expected):
    setup(conn)
    quote(conn, 20, stock=stock, at="2026-11-06T07:30:00Z")
    offers = run(conn)["planning_offers"]
    assert (offers[0]["quantity"] if offers else None) == expected


def test_buyers_do_not_displace_actual_sellers(conn):
    setup(conn)
    for market in range(30, 60):
        port(conn, market, 2)
        quote(conn, market, stock=0, ask=0, at="2026-11-06T07:30:00Z")
    assert run(conn)["planning_offers"][0]["origin"]["market_id"] == 20


@pytest.mark.parametrize("column,value", [("is_carrier", 1), ("is_stronghold_carrier", 1), ("max_pad", "S")])
def test_known_inaccessible_origin_is_not_proposed(conn, column, value):
    setup(conn)
    conn.execute(f"UPDATE stations SET {column}=? WHERE market_id=20", (value,))
    assert not run(conn)["planning_offers"]


def test_future_observation_does_not_become_current_stock(conn):
    setup(conn)
    quote(conn, 20, at="2026-11-07T07:00:00Z")
    assert not run(conn)["planning_offers"]


def test_explicit_zero_destination_price_is_not_an_unknown_price(conn):
    setup(conn)
    quote(conn, 10, stock=0, ask=0, bid=0, demand=100)
    assert not run(conn)["planning_offers"]


def test_market_carrier_contradiction_refuses_origin(conn):
    setup(conn)
    conn.execute("UPDATE markets SET is_carrier=1 WHERE market_id=20")
    assert not run(conn)["planning_offers"]


def test_ineligible_activity_does_not_read_market_quotes(conn):
    setup(conn)
    seen = []
    conn.set_trace_callback(seen.append)
    result = run(conn, candidate={"pp_activity": "undermining", "controlling_power": "Aisling Duval"})
    conn.set_trace_callback(None)
    assert result["status"] == "ineligible"
    assert not any("market_observations" in sql for sql in seen)


def test_demand_limit_is_respected_when_rule_requires_it(conn):
    setup(conn)
    rules = replace(RULES, state_prices=replace(RULES.state_prices, demand_limits_sale=True))
    assert not run(conn, rules=rules)["planning_offers"]


def test_lookup_budget_stops_without_losing_read_transaction(conn):
    setup(conn)
    ticks = iter([0.0, 4.0, 4.0])
    result = run(conn, monotonic=lambda: next(ticks))
    assert result["planning_offers"] == [] and "time_budget" in result["reasons"]
    assert conn.execute("SELECT COUNT(*) FROM stations").fetchone()[0] == 2


def test_new_migration_indexes_latest_positive_supply_only(conn):
    before = conn.execute("SELECT COUNT(*) FROM market_observations").fetchone()[0]
    conn.executescript(schema.DDL_V52)
    plan = conn.execute(
        "EXPLAIN QUERY PLAN SELECT market_id FROM market_observations WHERE commodity=? "
        "AND is_latest=1 AND buy_price>0 AND supply>0 ORDER BY observed_at DESC,market_id LIMIT 17",
        ("soontillrelics",),
    ).fetchall()
    assert any("ix_market_latest_commodity_date" in row[3] for row in plan)
    assert conn.execute("SELECT COUNT(*) FROM market_observations").fetchone()[0] == before


@pytest.mark.parametrize(
    "configuration,reference_load,ranges,jumps",
    [
        pytest.param("same", 20, [60.0, 30.0], [2, 4], id="same-native-configuration"),
        pytest.param("changed", 20, [24.0, 24.0], [5, 5], id="same-ship-new-configuration"),
        pytest.param("same", 19, [60.0, 38.5], [2, 4], id="load-above-declared-reference"),
    ],
)
def test_catalogue_uses_only_declared_ranges_for_the_selected_native_configuration(
    owner, configuration, reference_load, ranges, jumps
):
    engine, settings, _requests = _prepare(owner)
    conn = db.connect(settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        quote(conn, 11, stock=80, at="2026-09-14T19:00:00Z")
        conn.execute("COMMIT")
        selected = fleet.load(conn, engine.rules, engine.clock())["selected"]
        assert selected["status"] == "received"
    finally:
        conn.close()
    old_reference = ship_roles.LoadoutReference(**selected["loadout_ref"])
    role = ship_roles.RoleConfig(
        "long_range_cargo",
        mode="pinned",
        ship_key=selected["selection_key"],
        loadout_reference=old_reference,
        overrides=(
            ("empty_range", ship_roles.EvidenceValue(60.0, "user", "ly")),
            ("loaded_range", ship_roles.EvidenceValue(30.0, "user", "ly")),
            ("reference_load", ship_roles.EvidenceValue(reference_load, "user", "t")),
        ),
    )
    document = ship_roles.convert_legacy()
    _store(engine, replace(document, roles=tuple(role if item.role == role.role else item for item in document.roles)))
    if configuration == "changed":
        conn = db.connect(settings.db_path)
        try:
            rows = add(
                conn,
                [
                    ("FSDJump", {"SystemAddress": 2, "StarSystem": "Origin"}),
                    ("FSDJump", {"SystemAddress": 1, "StarSystem": "Target"}),
                    ("Loadout", dict(outfit(capacity=20), MaxJumpRange=24.0)),
                ],
                start=60,
                line_start=20,
            )
        finally:
            conn.close()
        engine._on_fleet_committed(rows)
        engine._job_role_context()

    guide = engine.guide(1, allow_enrichment=False, include_rare_plan=False)
    choice = guide["fleet"]["selected"]
    assert choice["selection_key"] == selected["selection_key"] and choice["capacity"] == 20
    assert (choice["loadout_ref"] == selected["loadout_ref"]) is (configuration == "same")
    evaluation = next(item for item in guide["local_activity_evaluations"] if item["activity_key"] == "sell_rare_goods")
    forecast = evaluation["automatic"]["forecast"]
    assert forecast["quantity"] == 20 and forecast["timing"]["ranges_ly"] == ranges
    assert forecast["timing"]["jumps"] == jumps
    if configuration == "changed":
        native = next(item for item in guide["local_activities"] if item["activity_key"] == "sell_rare_goods")
        assert old_reference.event_id in choice["admissible_loadout_ids"]
        assert any(
            row["loadout_event_id"] == old_reference.event_id and row["jump_seconds"] == 1
            for row in native["travel_timing"]["configurations"]
        )
        assert forecast["timing"]["jump_basis"] == "planning_assumption"
