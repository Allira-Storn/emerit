# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end local discovery over synthetic dated market quotes."""

from copy import deepcopy

import pytest

from emerit import activity_scenario_present, i18n, local_activity_present, market_selection, rare_remote_search
from emerit.records import MarketItem
from emerit.storage import db, repo
from tests.test_rare_buyer_discovery import POWER
from tests.test_rare_buyer_discovery import buyer_db as buyer_db
from tests.test_rare_catalogue_plan import AT, NOW, RULES, SHIP, port, quote
from tests.test_rare_circuit_reader import _prepare
from tests.test_rare_forecast import evidence
from tests.test_rare_remote_present import remote_evaluation
from tests.test_rare_role_reader import context as role_context
from tests.test_rare_ship_plan import AT as NATIVE_AT
from tests.test_ship_roles_engine import owner as owner


def search(conn, address=3, checkpoint=lambda: None):
    return rare_remote_search.read(
        conn,
        RULES,
        now=NOW,
        power=POWER,
        departure_address=address,
        selected=SHIP,
        selection=market_selection.load(conn),
        checkpoint=checkpoint,
    )


def test_departure_seller_buyer_and_merit_model_are_combined(buyer_db):
    conn, _ = buyer_db
    repo.upsert_system(conn, 3, "Departure", 100, 0, 0, AT)
    result = search(conn)
    assert result["departure"]["system_address"] == 3
    best = result["best"]
    assert best["circuit"]["buy_port"]["market_id"] == 20
    assert best["circuit"]["base"]["market_id"] == 10
    assert best["forecast"]["quantity"] == 456
    assert best["forecast"]["rule_projection"]["merits_per_hour"]
    assert best["trips"]["first_sale"]["duration_seconds"] < best["trips"]["repeat"]["duration_seconds"]
    assert result["coverage"]["complete"] is False


def witness_route(conn, sellers=1):
    from tests.test_rare_ship_plan import station

    quote_at = "2026-11-06T17:00:00Z"
    repo.upsert_system(conn, 1, "Departure", 0, 0, 0, AT)
    for index, (address, market) in enumerate([(2, 10), *((3 + n, 20 + n) for n in range(sellers))]):
        name = f"Fixed {address}"
        repo.upsert_system(conn, address, name, 60 + 90 * bool(index) + index, 0, 0, AT)
        station(conn, market, address, name)
        conn.execute("UPDATE stations SET station_type='Coriolis' WHERE market_id=?", (market,))
        repo.upsert_market(conn, market, name, f"Port {market}", False, AT, "synthetic")
        item = MarketItem("newrare", 0, 100, 0, 20) if index else MarketItem("newrare", 500, 0, 0, 0)
        repo.record_public_market_observations(conn, market, quote_at, None, "eddn", [item], None)
    conn.execute("UPDATE systems SET powerplay_state='Fortified', controlling_power=? WHERE system_address=2", (POWER,))


def test_prospective_route_uses_a_third_port_proof_and_keeps_dated_quote_and_payment_guards_separate(conn):
    from emerit.app import views
    from emerit.app.engine import _remote_display_dependencies
    from tests.test_rare_ship_plan import capture

    witness_route(conn)
    positive = "2026-11-06T18:00:00.123456Z"
    contrary = "2026-11-06T19:00:00Z"
    capture(conn, market=999, name="Witness", commodity="newrare", stock=0, ask=0, at=positive)

    def read_at(hour):
        return rare_remote_search.read(
            conn,
            RULES,
            now=NOW.replace(hour=hour, minute=30),
            power=POWER,
            departure_address=1,
            selected=SHIP,
            selection=market_selection.load(conn),
            checkpoint=lambda: None,
        )

    first = read_at(18)
    route = first["best"]
    assert route is not None
    buy, sale, identity = (route["circuit"]["evidence"][name] for name in ("purchase_quote", "sale_quote", "rarity"))
    assert (buy["price"], sale["price"], route["forecast"]["quantity"]) == (100, 500, 20)
    assert buy["observed_at"] == sale["observed_at"] == "2026-11-06T17:00:00Z"
    assert (identity["market_id"], identity["observed_at"], identity["conflicting_report"]) == (999, positive, False)
    assert _remote_display_dependencies(first, 1).freeze().markets.issuperset({10, 20, 999})
    guard = {
        "commodity": "newrare",
        "source_at": first["source_at"],
        "identity": identity,
        "window_id": route["purchase"]["identity_window"],
    }
    when = NOW.replace(hour=20)
    assert views._remote_rarity_guard(conn, guard, when)["status"] == "unchanged"
    capture(conn, market=1000, name="Unrelated", commodity="cobalt", stock=0, ask=0, rare=False, at=contrary)
    assert views._remote_rarity_guard(conn, guard, when)["status"] == "recheck"
    assert read_at(19)["best"]["purchase"]["commodity_identity"] == identity
    capture(conn, market=999, name="Witness", commodity="newrare", stock=0, ask=0, rare=False, at=contrary)
    second = read_at(19)["best"]
    assert second["forecast"]["quantity"] == 20 and second["circuit"]["evidence"]["purchase_quote"] == buy
    assert second["circuit"]["evidence"]["sale_quote"] == sale
    assert second["circuit"]["evidence"]["rarity"] == {
        **identity,
        "conflicting_report": True,
        "conflicting_market_id": 999,
        "conflicting_at": contrary,
    }
    assert "rarity_sources_disagree" in second["circuit"]["planning_assumptions"]
    assert second["forecast"]["merits_per_hour"] is None and second.get("personal_sale_proof") is None


@pytest.mark.parametrize("unpriced", [16, 256])
def test_unpriced_witnesses_leave_room_for_an_actual_purchase(conn, unpriced):
    from emerit import rare_nearby
    from tests.test_rare_origin_window_20261104 import _snapshot

    witness_route(conn)
    goods = [f"decoy{n:03d}" for n in range(unpriced)] + ["newrare"]
    _snapshot(conn, 999, "2026-11-06T18:00:00Z", entries=[{"Name": key, "Rare": True} for key in goods], nonce=1)
    when = NOW.replace(hour=20)
    result = rare_remote_search.read(
        conn,
        RULES,
        now=when,
        power=POWER,
        departure_address=1,
        selected=SHIP,
        selection=market_selection.load(conn),
        checkpoint=lambda: None,
    )
    row = result["best"]
    assert row["purchase"]["commodity_identity"]["commodity"] == "newrare" and row["forecast"]["quantity"] == 20
    assert result["coverage"]["origins"]["truncated"] == (unpriced == 256)
    nearby = rare_nearby.read(conn, rare_nearby.Request("Departure", 200), now=when, include_catalogue=True)
    assert any(offer.commodity == "newrare" and offer.rarity_market_id == 999 for offer in nearby.seller_offers)
    assert ("catalogue_result_limit" in nearby.seller_reasons) == (unpriced == 256)


def test_one_shared_measurement_capture_covers_all_buyer_offers_before_selection(buyer_db, monkeypatch):
    conn, _ = buyer_db
    repo.upsert_system(conn, 3, "Buyer2", 60, 0, 0, AT)
    repo.upsert_system(conn, 4, "Origin2", 100, 0, 0, AT)
    repo.upsert_system(conn, 5, "Departure", 75, 0, 0, AT)
    port(conn, 30, 3)
    port(conn, 40, 4)
    quote(conn, 30, stock=0, ask=0, bid=1000, demand=100)
    quote(conn, 40, stock=600, ask=120, bid=0)
    conn.execute("UPDATE systems SET powerplay_state='Fortified',controlling_power=? WHERE system_address=3", (POWER,))
    received, budgets = [], []
    original = rare_remote_search.rare_buyer_discovery.read

    def buyer(*args, **kwargs):
        budgets.append(kwargs["rarity_budget"])
        return original(*args, **kwargs)

    def measurements(addresses, budget):
        received.append((addresses, budget))
        return {"facts_by_system": {}, "coverage": {"complete": False, "requested": len(addresses), "examined": 0}}

    monkeypatch.setattr(rare_remote_search.rare_buyer_discovery, "read", buyer)
    result = rare_remote_search.read(
        conn,
        RULES,
        now=NOW,
        power=POWER,
        departure_address=5,
        selected=SHIP,
        selection=market_selection.load(conn),
        checkpoint=lambda: None,
        facts_for_bs=measurements,
    )
    assert len(received) == 1 and set(received[0][0]) == {1, 3}
    assert len(budgets) == 2 and all(item is received[0][1] for item in budgets)
    assert result["coverage"]["measurements"]["complete"] is False
    assert result["best"] is not None


def test_measurements_capture_includes_departure_when_it_is_a_buyer(buyer_db):
    conn, _ = buyer_db
    repo.upsert_system(conn, 3, "Departure and buyer", 60, 0, 0, AT)
    repo.upsert_system(conn, 4, "Origin2", 100, 0, 0, AT)
    port(conn, 30, 3)
    port(conn, 40, 4)
    quote(conn, 30, stock=0, ask=0, bid=1000, demand=100)
    quote(conn, 40, stock=600, ask=120, bid=0)
    conn.execute("UPDATE systems SET powerplay_state='Fortified',controlling_power=? WHERE system_address=3", (POWER,))
    received = []

    def measurements(addresses, _budget):
        received.append(addresses)
        return {"facts_by_system": {}, "coverage": {"complete": False}}

    result = rare_remote_search.read(
        conn,
        RULES,
        now=NOW,
        power=POWER,
        departure_address=3,
        selected=SHIP,
        selection=market_selection.load(conn),
        checkpoint=lambda: None,
        facts_for_bs=measurements,
    )
    assert result["best"] is not None
    assert len(received) == 1 and set(received[0]) == {1, 3}
    assert received[0].count(3) == 1


@pytest.mark.parametrize("rate, expected_buyer, expected_reference", [(0, 1, False), (1000, 3, True)])
def test_two_origins_rank_departure_buyer_with_its_own_personal_rate(
    buyer_db, rate, expected_buyer, expected_reference
):
    conn, _ = buyer_db
    repo.upsert_system(conn, 3, "Departure and buyer", 60, 0, 0, AT)
    repo.upsert_system(conn, 4, "Origin2", 100, 0, 0, AT)
    port(conn, 30, 3)
    port(conn, 40, 4)
    quote(conn, 30, stock=0, ask=0, bid=1000, demand=100)
    quote(conn, 40, stock=600, ask=120, bid=0)
    conn.execute("UPDATE systems SET powerplay_state='Fortified',controlling_power=? WHERE system_address=3", (POWER,))
    facts, selected, _ = evidence()
    selected.update(required_pad="L", capacity=456)
    facts.update(system_address=3, power=POWER, at=NOW.isoformat(), forecast_sale_scopes={})
    context = {"effect": "reinforcement", "state": "Fortified", "target_power": POWER, "player_power": POWER}
    facts["current"] = context
    facts["groups"][0].update(context=context, source_market_id=40, sale_market_id=30, observed_merits_per_ton=rate)
    other_origin = deepcopy(facts["groups"][0])
    other_origin.update(group_id="other-origin", source_market_id=20, observed_merits_per_ton=0)
    facts["groups"].append(other_origin)
    received = []

    def measurements(addresses, _budget):
        received.append(addresses)
        return {"facts_by_system": {3: facts}, "coverage": {"complete": True}}

    result = rare_remote_search.read(
        conn,
        RULES,
        now=NOW,
        power=POWER,
        departure_address=3,
        selected=selected,
        selection=market_selection.load(conn),
        checkpoint=lambda: None,
        facts_for_bs=measurements,
    )
    assert len(received) == 1 and set(received[0]) == {1, 3} and received[0].count(3) == 1
    best = result["best"]
    assert best["offer"]["port"]["system_address"] == expected_buyer
    assert bool(best["forecast"].get("reference")) is expected_reference
    if expected_reference:
        assert best["circuit"]["buy_port"]["market_id"] == 40
        assert best["forecast"]["reference"]["merits_per_ton"] == rate


def test_personal_price_scope_is_separate_from_payment_attribution():
    selected = {"selection_key": ("dataset", "a" * 64, 7, "save")}
    quote = {
        "sale_event_id": 50,
        "price": 100,
        "market_id": 10,
        "commodity": "soontillrelics",
        "observed_at": AT,
        "source": "native_personal_sale",
    }
    proof = {
        "version": "native_sale_1",
        "sale_event_id": 50,
        "dock_event_id": 49,
        "system_address": 1,
        "market_id": 10,
        "commodity": "soontillrelics",
        "observed_at": AT,
        "price": 100,
        "quantity": 20,
        "scope": "a" * 64,
    }
    facts = {
        "system_address": 1,
        "forecast_sale_scopes": {50: "a" * 64, 51: "b" * 64},
        "forecast_payment_scopes": {50: "a" * 64},
        "forecast_sale_proofs": {50: proof},
        "lots": [
            {"sale_event_id": 50, "native_sale_quote": quote},
            {"sale_event_id": 51, "native_sale_quote": {"sale_event_id": 51, "price": 200}},
            {"sale_event_id": 52, "native_sale_quote": {"sale_event_id": 53, "price": 300}},
        ],
    }
    before = deepcopy(facts)
    received = rare_remote_search._scope_personal_quotes(facts, selected)
    assert received["lots"][0]["native_sale_quote"]["price"] == 100
    assert "native_sale_quote" not in received["lots"][1]
    assert "native_sale_quote" not in received["lots"][2]
    assert received["forecast_payment_scopes"] == facts["forecast_payment_scopes"] and facts == before
    assert rare_remote_search._scope_personal_quotes(facts, {"selection_key": None}) is None
    absent = deepcopy(facts)
    absent.pop("forecast_sale_proofs")
    assert "native_sale_quote" not in rare_remote_search._scope_personal_quotes(absent, selected)["lots"][0]
    contradictory = deepcopy(facts)
    contradictory["forecast_sale_proofs"][50]["dock_event_id"] = True
    assert "native_sale_quote" not in rare_remote_search._scope_personal_quotes(contradictory, selected)["lots"][0]


def test_missing_native_sale_proof_uses_market_quote_and_reports_partial_measurement_coverage(buyer_db):
    conn, _ = buyer_db
    repo.upsert_system(conn, 3, "Departure", 60, 0, 0, AT)
    facts, selected, _ = evidence()
    selected.update(required_pad="L", capacity=456)
    scope = selected["selection_key"][1]
    facts.update(system_address=1, power=POWER, at=NOW.isoformat(), forecast_sale_scopes={50: scope}, groups=[])
    facts["lots"] = [
        {
            "sale_event_id": 50,
            "native_sale_quote": {"sale_event_id": 50, "price": 5000, "source": "native_personal_sale"},
        }
    ]

    def measurements(addresses, _budget):
        assert addresses == (1,)
        return {"facts_by_system": {1: facts}, "coverage": {"complete": True, "reasons": []}}

    result = rare_remote_search.read(
        conn,
        RULES,
        now=NOW,
        power=POWER,
        departure_address=3,
        selected=selected,
        selection=market_selection.load(conn),
        checkpoint=lambda: None,
        facts_for_bs=measurements,
    )
    coverage = result["coverage"]["measurements"]
    assert coverage["complete"] is False and "personal_sale_proof_missing" in coverage["reasons"]
    assert result["best"]["forecast"]["sale_quote"]["price"] == 900
    assert result["best"]["forecast"]["sale_quote"].get("source") != "native_personal_sale"


def test_purchase_remains_when_destination_is_unknown(buyer_db):
    conn, _ = buyer_db
    repo.upsert_system(conn, 3, "Departure", 100, 0, 0, AT)
    conn.execute("UPDATE systems SET controlling_power=NULL,powerplay_state=NULL WHERE system_address=1")
    result = search(conn)
    assert result["purchase"] is not None and result["best"] is None


@pytest.mark.parametrize(
    "reserves,reason", [(None, "future_budget_unknown"), (500, "future_budget_zero"), (501, "future_budget_invalid")]
)
def test_future_role_budget_refusal_retains_purchase_without_claiming_missing_buyer(
    buyer_db, settings, reserves, reason
):
    conn, _ = buyer_db
    repo.upsert_system(conn, 3, "Departure", 100, 0, 0, AT)
    role = role_context(conn, settings, capacity=500, reserves=reserves)
    selected = {
        "status": "received",
        "source_kind": "role",
        "capacity": 500,
        "required_pad": "M",
        "role_identity": role.semantic_key,
        "selection_key": None,
        "maximum_jump_range": None,
    }
    result = rare_remote_search.read(
        conn,
        RULES,
        now=NOW,
        power=POWER,
        departure_address=3,
        selected=selected,
        selection=market_selection.load(conn),
        checkpoint=lambda: None,
        role_context=role,
    )
    assert result["status"] == "unavailable" and reason in result["reasons"]
    assert result["purchase"] is not None and result["best"] is None
    assert result["role_identity"] == role.semantic_key and result["ship_key"] is None


def test_future_role_search_uses_purchase_budget_and_does_not_assume_first_leg_load(buyer_db, settings):
    conn, _ = buyer_db
    repo.upsert_system(conn, 3, "Departure", 100, 0, 0, AT)
    role = role_context(conn, settings, capacity=500, reserves=40)
    selected = {
        "status": "received",
        "source_kind": "role",
        "capacity": 500,
        "required_pad": "M",
        "role_identity": role.semantic_key,
        "selection_key": None,
        "maximum_jump_range": None,
    }
    result = rare_remote_search.read(
        conn,
        RULES,
        now=NOW,
        power=POWER,
        departure_address=3,
        selected=selected,
        selection=market_selection.load(conn),
        checkpoint=lambda: None,
        role_context=role,
    )
    assert result["status"] == "conditional" and result["ship_key"] is None
    assert result["role_identity"] == role.semantic_key
    assert result["best"]["circuit"]["quantity"] == 460
    assert "planned_empty_hold" not in result["best"]["circuit"]["planning_assumptions"]
    assert result["best"]["trips"]["first_sale"]["duration_seconds"] is None
    evaluation = {
        "activity_key": "sell_rare_goods",
        "context": (3, POWER, ()),
        "conditions": {"status": "blocked", "rare_eligibility": "ineligible"},
        "automatic": {"ship_key": ("session",), "role_identity": role.semantic_key, "remote": result},
    }
    details = activity_scenario_present.details([evaluation], lang=i18n.lang("fr"))
    text = " ".join(str(value) for _, value in details[0].blocks)
    assert "460" in text and "Tonnes réservées : 40 t" in text
    assert "Équipement reçu le" not in text and "Soute prévue vide" not in text
    english = activity_scenario_present.details([evaluation], lang=i18n.lang("en"))
    text_en = " ".join(str(value) for _, value in english[0].blocks)
    assert "Total cargo capacity: 500 t" in text_en and "Reserved cargo space: 40 t" in text_en


def test_cancel_aborts_without_discarding_caller_connection(buyer_db):
    conn, _ = buyer_db
    repo.upsert_system(conn, 3, "Departure", 100, 0, 0, AT)

    def cancel():
        raise RuntimeError("cancelled")

    with pytest.raises(RuntimeError, match="cancelled"):
        search(conn, checkpoint=cancel)
    assert conn.execute("SELECT 1").fetchone()[0] == 1


def test_remote_advice_is_visible_even_when_departure_conditions_are_blocked():
    evaluation = remote_evaluation()
    row = local_activity_present.rows([], evaluations=[evaluation], lang=i18n.lang("fr"))[0]
    assert "Start → Source → Target" in row[2]
    assert "mérites/h" in row[1]
    assert "Conditions incompatibles" in row[3]


def test_real_engine_reads_catalogue_purchase_and_buyer_in_one_snapshot(owner):
    engine, settings, _requests = _prepare(owner)
    conn = db.connect(settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.record_market_observations(
            conn, 11, NATIVE_AT, None, "synthetic", [MarketItem("soontillrelics", 0, 100, 0, 80)], None
        )
        repo.record_market_observations(
            conn, 10, NATIVE_AT, None, "synthetic", [MarketItem("soontillrelics", 1000, 0, 100, 0)], None
        )
        conn.execute("COMMIT")
    finally:
        conn.close()
    result = engine.rare_circuit_plan(
        1, request=("synthetic", 1, 7), context_stamp=engine.rare_circuit_context_stamp, include_remote=True
    )
    remote = result["remote_plan"]
    assert remote["best"]["circuit"]["buy_port"]["market_id"] == 11
    assert remote["best"]["circuit"]["base"]["market_id"] == 10
    assert remote["best"]["forecast"]["quantity"] == 20
    assert remote["best"]["forecast"]["rule_projection"]["merits_per_hour"]
    assert remote["dated_snapshot"] and not remote["actions_current"]
