"""Actual synthetic SQL price adjustments reach the captured basket option."""

from emerit import candidates, trials
from emerit.storage import repo
from tests.test_candidates import NOW, RULES, _ago, _market
from tests.test_sheet_prices import FRESH_BUYER, OLD_BUYER, SYSTEM, _world
from tests.test_state_prices import IF_RATIO, MEAN, _antlia, _owned_station


def _receipt(option):
    captured = []
    summary = trials.TrialSummary(sessions=1, refined={"platinum": 2})
    factor = candidates._basket(summary, [option], receipt=captured)
    return factor, captured[0]["rows"][0]["option"]


def test_sql_sibling_adjustment_preserves_each_real_observation_date(conn, settings):
    _world(conn)
    candidate = candidates.evaluate_one(conn, SYSTEM, "Vale", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    option = next(option for option in candidate.alternatives if option["station"] == "Elm")
    assert option["usable"] and option["sibling_price"]["station"] == "Birch"
    factor, received = _receipt(option)
    assert factor is not None and received["market_id"] == option["market_id"]
    assert received["sell_price"] == received["sibling_price"]["price"] == 152_800
    assert received["observed_at"] == _ago(72) and received["sibling_price"]["seen_at"] == _ago(2)
    assert received["sibling_price"]["market_id"] == FRESH_BUYER and received["sibling_price"]["source"] == "journal"
    assert "price_decay" not in received["sibling_price"]
    assert "direct_price" not in received["sibling_price"]


def test_an_aged_sister_values_both_ports_once_using_her_own_confirmation(conn, settings):
    from dataclasses import replace

    from emerit import rank_prose

    _world(conn, regime_hours=2500)
    conn.execute("UPDATE stations SET max_pad='M' WHERE market_id=?", (FRESH_BUYER,))
    conn.execute("UPDATE market_observations SET sell_price=0 WHERE market_id NOT IN (?,?)", (FRESH_BUYER, OLD_BUYER))
    conn.execute(
        "UPDATE market_observations SET observed_at=?, last_confirmed_at=?, sell_price=238723 WHERE market_id=?",
        (_ago(192), _ago(120), FRESH_BUYER),
    )
    conn.execute(
        "UPDATE market_observations SET observed_at=?, last_confirmed_at=?, sell_price=61458 WHERE market_id=?",
        (_ago(1400), _ago(1300), OLD_BUYER),
    )
    large = replace(settings, required_pad="L")
    candidate = candidates.evaluate_one(conn, SYSTEM, "Vale", large, RULES, now=NOW, methods=frozenset({"laser"}))
    proof = candidate.evidence["mining_quote"]
    assert candidate.best_station == "Hazel" and proof["direct_price"] == 61458
    sibling = proof["sibling_price"]
    expected = candidates.price_decay(
        {"commodity": "platinum", "sell_price": 238723, "last_confirmed_at": _ago(120)}, RULES, {}, NOW
    )
    assert expected and 61458 < expected["price"] < 238723
    assert sibling["price"] == candidate.best_sell_price == 238723
    assert "price_decay" not in sibling
    assert sibling["seen_price"] == 61458 and sibling["direct_at"] == _ago(1300)
    assert (sibling["market_id"], sibling["station"], sibling["source"]) == (FRESH_BUYER, "Birch", "journal")
    assert not proof["price_decay"] and not proof["state_price"]
    option = next(o for o in candidate.alternatives if o["station"] == "Hazel")
    factor, received = _receipt(option)
    assert factor.old_quote and received["sibling_price"] == sibling
    assert received["sibling_price"] is not sibling
    assert candidates.ranking_candidate_row(candidate, rank_prose.canonical("fr"))["evidence"]["mining_quote"] == proof
    catalogue = candidates._FleetCatalogue()
    packed = catalogue.pack([dict(proof, fingerprint="ship", quote=proof, methods=["laser"])])
    checked = candidates.received_ship_catalogue(catalogue.parameter)
    assert candidates.recorded_ship_options(packed, checked)[0]["quote"] == proof
    # Older receipts that include an age adjustment must still authenticate the donor date.
    wrong_date = {**expected, "confirmed_at": proof["confirmed_at"]}
    wrong_quote = {**proof, "sibling_price": {**sibling, "price_decay": wrong_date}}
    assert candidates.recorded_ship_options({**packed, "quotes": [wrong_quote]}, checked) == []
    cargo = candidates.sale_plan(conn, SYSTEM, {"platinum": 10}, large, RULES, candidate, NOW)
    assert cargo["items"][0]["best"]["sibling_price"] == sibling
    words = candidates.sibling_price_text(sibling, NOW)
    assert "Birch" in words and "238" in words and "61" in words
    medium = replace(settings, required_pad="M")
    both = candidates.evaluate_one(conn, SYSTEM, "Vale", medium, RULES, now=NOW, methods=frozenset({"laser"}))
    assert both.best_station == "Birch" and both.best_sell_price == 238723
    assert not both.evidence["mining_quote"].get("price_decay")
    held = candidates.sale_plan(conn, SYSTEM, {"platinum": 10}, medium, RULES, both, NOW)
    assert held["items"][0]["best"]["market_id"] == FRESH_BUYER


def test_sql_state_adjustment_reaches_receipt_without_becoming_a_direct_quote(conn, settings):
    _antlia(conn)
    _owned_station(conn, 48002, 4800, "More Enterprise", "Croft")
    _market(conn, 48002, "platinum", 231_583, 539, 25 * 24)
    repo.set_station_faction(conn, 48002, "Boom", None, _ago(25 * 24))
    repo.set_system_factions(
        conn,
        4800,
        [{"name": "Croft", "state": "InfrastructureFailure", "active": ["InfrastructureFailure"]}],
        _ago(3),
        "journal",
    )
    candidate = candidates.evaluate_one(conn, 4800, "Antlia", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    option = candidate.alternatives[0]
    factor, received = _receipt(option)
    assert factor is not None and received["sell_price"] == round(MEAN * IF_RATIO)
    assert received["state_price"]["seen_price"] == 231_583
    assert received["state_price"]["state_at"] == _ago(3)
    assert received["state_price"]["state"] == "InfrastructureFailure"
