"""Mining basket evidence is captured where the numeric factor is produced."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from emerit import candidates, score, trials
from emerit.powerplay import parse_timestamp
from emerit.records import StationSighting
from emerit.rules import load_rules
from emerit.storage import repo
from tests.test_candidates import _ring
from tests.test_mining_loops import AMBER, LINDEN, RULES, SUPPORT, TARGET, _afternoon


def _option(commodity, station, market_id, value, *, usable=True, rearm=False):
    return {
        "commodity": commodity,
        "station": station,
        "market_id": market_id,
        "sell_price": 1000,
        "observed_at": "2026-10-03T12:07:00Z",
        "confirmed_at": "2026-10-03T12:07:00Z",
        "merits_per_ton": value,
        "usable": usable,
        "method": "laser",
        "site": "Synthetic Ring",
        "rearm": rearm,
    }


def test_basket_receipt_is_the_full_plan_actually_used_for_the_factor():
    summary = trials.TrialSummary(sessions=2, refined={"bromellite": 194, "tritium": 20})
    options = [
        _option("bromellite", "Linden", 101, 64.0),
        *[_option("bromellite", f"Lower {i}", 200 + i, 10.0 + i) for i in range(7)],
        _option("tritium", "Amber", 102, 46.3, rearm=True),
    ]
    receipts = []
    factor = candidates._basket(summary, options, receipt=receipts)
    assert factor.value == pytest.approx((194 * 64.0 + 20 * 46.3) / 214, abs=0.005)
    assert len(receipts) == 1
    receipt = receipts[0]
    assert receipt["total_tons"] == receipt["valued_tons"] == 214
    assert [(row["commodity"], row["tons"], row["option"]["market_id"]) for row in receipt["rows"]] == [
        ("bromellite", 194, 101),
        ("tritium", 20, 102),
    ]
    assert all(row["valued"] for row in receipt["rows"])
    assert candidates._basket(summary, options).as_dict() == factor.as_dict()


def test_basket_composition_changes_the_estimate_without_removing_mining():
    options = [_option("bromellite", "A", 101, 64.0), _option("tritium", "B", 102, 30.0)]
    mixtures = [
        trials.TrialSummary(sessions=1, tons=100, mining_seconds=3600, refined=refined)
        for refined in ({"bromellite": 80, "tritium": 20}, {"bromellite": 20, "tritium": 70})
    ]
    calibration = score.Calibration(merits_coefficient=0.375219, merits_samples=5, lot_tons=1.0, lot_samples=5)
    rates = []
    for summary in mixtures:
        basket = candidates._basket(summary, options)
        result = score.score_candidate(250_000, "laser", summary, calibration, RULES, basket=basket)
        choice = candidates.choose_activity(
            [{"key": "sell_mined_resources", "merits_per_hour": result.merits_per_hour}],
            frozenset({"sell_mined_resources"}),
        )
        assert choice is not None and choice["key"] == "sell_mined_resources"
        rates.append(result.merits_per_hour)
    assert rates[0] > rates[1] > 0


def test_unvalued_component_is_neutral_and_true_zero_is_valued():
    summary = trials.TrialSummary(sessions=1, refined={"bromellite": 3, "tritium": 2})
    receipt = []
    factor = candidates._basket(summary, [_option("bromellite", "Station", 101, 0.0)], receipt=receipt)
    assert factor.value == 0.0
    assert receipt[0]["total_tons"] == 5 and receipt[0]["valued_tons"] == 3
    assert receipt[0]["rows"][0]["valued"] and receipt[0]["rows"][0]["option"]["merits_per_ton"] == 0.0
    assert not receipt[0]["rows"][1]["valued"] and receipt[0]["rows"][1]["option"] is None
    assert "non valorisé dans ce calcul" in factor.detail and "invendable" not in factor.detail


def test_empty_summary_does_not_create_a_basket_receipt():
    receipt = []
    assert candidates._basket(trials.TrialSummary(), [], receipt=receipt) is None
    assert receipt == []


@pytest.mark.parametrize("branch", ["historical", "ratio", "single_price", "unavailable"])
def test_scorer_reports_the_actual_substitution_branch_without_changing_its_result(branch):
    rules = load_rules()
    summary = trials.TrialSummary(sessions=1, tons=50, mining_seconds=3600)
    calibration = score.Calibration(merits_coefficient=0.375219, merits_samples=5, lot_tons=1.0, lot_samples=5)
    if branch == "ratio":
        calibration = replace(calibration, basket_ratio=0.8, basket_samples=rules.score.min_samples)
    basket = score.Factor(64.0, "site", "Synthetic basket") if branch == "historical" else None
    price = None if branch == "unavailable" else 250_000
    captured = []
    actual = score.score_candidate(
        price, "laser", summary, calibration, rules, basket=basket, valuation_receipt=captured
    )
    original = score.score_candidate(price, "laser", summary, calibration, rules, basket=basket)
    assert captured == [branch]
    assert actual == original


def test_basket_present_but_disabled_is_not_reported_as_used():
    rules = load_rules()
    summary = trials.TrialSummary(sessions=1, tons=50, mining_seconds=3600)
    calibration = score.Calibration(merits_coefficient=0.375219, merits_samples=5, lot_tons=1.0, lot_samples=5)
    captured = []
    score.score_candidate(
        250_000,
        "laser",
        summary,
        calibration,
        rules,
        basket=score.Factor(64.0, "site", "Synthetic basket"),
        basket_established=False,
        valuation_receipt=captured,
    )
    assert captured == ["single_price"]


def test_support_basket_with_two_buyers_remains_visible_and_ranked(settings):
    connection = _afternoon(settings)
    try:
        _ring(connection, SUPPORT, "Appui", 3, "Appui 3", [("Appui 3 A Ring", "eRingClass_Icy")])
        seen = "2026-10-03T12:38:00Z"
        repo.upsert_ring_signals(
            connection, SUPPORT, "Appui", 3, "Appui 3 A Ring", {"bromellite": 2, "tritium": 1}, seen, "journal"
        )
        for market, name, services in ((AMBER, "Amber", ["dock", "rearm"]), (LINDEN, "Linden", ["dock"])):
            repo.upsert_station(
                connection,
                StationSighting(
                    market,
                    TARGET,
                    "Cible",
                    name,
                    "Outpost",
                    None,
                    1600.0,
                    None,
                    services,
                    False,
                    False,
                    seen,
                    "journal",
                    max_pad="L",
                ),
            )
        now = parse_timestamp("2026-10-03T12:42:00Z")
        candidate = candidates.evaluate_one(connection, TARGET, "Cible", settings, RULES, now=now)
    finally:
        connection.close()
    assert (candidate.best_commodity, candidate.best_station, candidate.best_sell_price) == ("tritium", "Amber", 56_000)
    proof = candidate.evidence["mining_basket_receipt"]
    assert proof["state"] == "complete" and proof["branch"] == "historical"
    assert proof["summary_scope"] == "system" and proof["source_address"] == SUPPORT
    assert [(row["commodity"], row["tons"], row["option"]["market_id"]) for row in proof["rows"]] == [
        ("bromellite", 194, LINDEN),
        ("tritium", 20, AMBER),
    ]
    assert proof["selected"]["market_id"] == AMBER
    assert proof["score_merits_per_ton"] == candidate.merit_score["merits_per_ton"]["value"] == 62.8
    assert proof["score_merits_per_hour"] == candidate.merit_score["merits_per_hour"] == 17_878.3
    mining = next(item for item in candidate.activity_scores if item["key"] == "sell_mined_resources")
    assert mining.get("decision_state") != "unavailable" and mining["merits_per_hour"] == 17_878.3
    assert candidate.best_activity == "sell_mined_resources" and candidate.merits_per_hour_est == 17_878.3


def test_same_named_stations_with_different_market_ids_are_unlinked():
    top = _option("bromellite", "Shared", 101, 64.0)
    other = _option("bromellite", "Shared", 102, 60.0)
    summary = trials.TrialSummary(sessions=1, refined={"bromellite": 10})
    captured = []
    candidates._basket(summary, [top, other], receipt=captured)
    top_proof = candidates._basket_option_receipt(top)
    source = SimpleNamespace(
        place=SimpleNamespace(address=1),
        selection_receipt={"source_address": 1, "outcome": {"selected": top_proof, "plan": {"bromellite": top_proof}}},
    )
    result = candidates._final_basket_receipt(
        "historical", captured[0], top, [top, other], source, {}, source_address=1, summary_scope="system"
    )
    assert result["state"] == "unlinked" and result["reason"] == "sale_identity_ambiguous"


@pytest.mark.parametrize("station_id,observed_id,expected", [(101, 101, 101), (101, 102, None), (101, None, None)])
def test_option_transports_only_a_matched_market_observation(settings, station_id, observed_id, expected):
    row = {
        "market_id": observed_id,
        "commodity": "bromellite",
        "sell_price": 1000,
        "demand": 1,
        "observed_at": "2026-10-03T12:07:00Z",
        "source": "journal",
    }
    station = {
        "market_id": station_id,
        "station_name": "Synthetic",
        "max_pad": "L",
        "dist_from_star_ls": 10,
        "faction_state": None,
        "economy": None,
        "status": None,
    }
    quote = candidates._market_quote(
        row, station, parse_timestamp("2026-10-03T12:17:00Z"), settings.market_max_age_hours
    )
    option = candidates._option_row(
        quote,
        settings,
        {},
        "Synthetic",
        method="laser",
        compatible=True,
        site="Ring",
        prospect=None,
        hotspot=False,
        prior=None,
    )
    assert option["market_id"] == expected


def test_rearm_selected_plan_cannot_be_replaced_by_the_best_price_plan(monkeypatch):
    top = _option("bromellite", "Linden", 101, 64.0, rearm=False)
    restock = _option("bromellite", "Amber", 102, 39.3, rearm=True)
    summary = trials.TrialSummary(sessions=1, refined={"bromellite": 10})
    monkeypatch.setattr(
        candidates,
        "acquisition_loop",
        lambda *args, sale, **kwargs: score.Factor(1.0 if sale["station"] == "Amber" else 0.5),
    )
    captured = []
    chosen, _loop, _ratio, rebuy = candidates._rearm_sale(
        [top, restock],
        None,
        None,
        None,
        None,
        None,
        None,
        RULES,
        0.0,
        summary,
        [top, restock],
        "bromellite",
        receipt=captured,
    )
    assert chosen is restock and rebuy is restock
    assert captured[0]["plan"]["bromellite"]["market_id"] == 102
    final = []
    candidates._basket(summary, [top, restock], receipt=final)
    source = SimpleNamespace(
        place=SimpleNamespace(address=1),
        selection_receipt={"source_address": 1, "summary_scope": "system", "outcome": captured[0]},
    )
    result = candidates._final_basket_receipt(
        "historical", final[0], chosen, [top, restock], source, {}, source_address=1, summary_scope="system"
    )
    assert result["state"] == "unlinked" and result["reason"] == "plan_changed"


def test_station_choice_compares_price_loop_and_demand_together(monkeypatch):
    top = {**_option("bromellite", "High price", 101, 100.0, rearm=True), "demand_share": 0.5}
    other = {**_option("bromellite", "Higher demand", 102, 80.0, rearm=True), "demand_share": 1.0}
    monkeypatch.setattr(candidates, "acquisition_loop", lambda *args, **kwargs: score.Factor(0.5))

    def choose():
        return candidates._rearm_sale(
            [top, other], 100.0, 100, None, None, None, None, RULES, 0.0, commodity="bromellite"
        )

    chosen, loop, ratio, _rebuy = choose()
    assert chosen["station"] == "Higher demand" and loop.value == 0.5 and ratio == pytest.approx(0.8)
    top["demand_share"], other["demand_share"] = 1.0, 0.5
    assert choose()[0]["station"] == "High price"


def test_station_choice_uses_the_rounded_hourly_rate(monkeypatch):
    first = {**_option("bromellite", "B", 102, 54.2, rearm=True), "demand_share": 0.966}
    second = {**_option("bromellite", "A", 101, 50.58, rearm=True), "demand_share": 0.697}
    monkeypatch.setattr(
        candidates,
        "acquisition_loop",
        lambda *args, sale, **kwargs: score.Factor({"A": 0.848, "B": 0.571}[sale["station"]]),
    )
    chosen, *_ = candidates._rearm_sale(
        [first, second], 47.3, 100, None, None, None, None, RULES, 0.0, commodity="bromellite"
    )
    assert chosen["station"] == "A"


def test_station_choice_uses_the_same_two_decimal_value_as_the_score(monkeypatch):
    top = {**_option("bromellite", "A", 101, 10.0, rearm=True), "demand_share": 0.9992}
    other = {**_option("bromellite", "B", 102, 10.0, rearm=True), "demand_share": 1.0}
    monkeypatch.setattr(candidates, "acquisition_loop", lambda *args, **kwargs: score.Factor(1.0))
    chosen, _loop, _ratio, _rebuy = candidates._rearm_sale(
        [top, other],
        100.0,
        100,
        None,
        None,
        None,
        None,
        RULES,
        0.0,
        commodity="bromellite",
        unit_value=lambda option: {"A": 10.04, "B": 10.03}[option["station"]],
    )
    assert chosen["station"] == "A"


def test_basket_without_target_keeps_its_actual_sale_plan(monkeypatch):
    target = _option("bromellite", "Target buyer", 101, 64.0, rearm=True)
    other = _option("tritium", "Other buyer", 102, 30.0)
    summary = trials.TrialSummary(sessions=1, refined={"tritium": 10})
    stops = []

    def route(*args, sale, **kwargs):
        stops.append((sale["station"], sale["rearm"]))
        return score.Factor(0.5)

    monkeypatch.setattr(candidates, "acquisition_loop", route)
    selection = []
    chosen, loop, _ratio, _rebuy = candidates._rearm_sale(
        [target],
        100.0,
        100,
        None,
        None,
        None,
        None,
        RULES,
        0.0,
        summary,
        [target, other],
        "bromellite",
        receipt=selection,
    )
    assert set(selection[0]["plan"]) == {"tritium"}
    assert stops == [("Other buyer", False)]
    context = {
        "source": object(),
        "target": object(),
        "summary": summary,
        "rules": RULES,
        "measures": object(),
        "role": None,
        "work": None,
        "rate": 100.0,
        "capacity": 100,
        "ship": "synthetic",
        "commodity": "bromellite",
        "method": "laser",
        "discount": 0.0,
    }
    source = SimpleNamespace(
        place=SimpleNamespace(address=1),
        restock=("Other buyer", False),
        selection_context=context,
        selection_receipt={"source_address": 1, "summary_scope": "system", "outcome": selection[0]},
    )
    basket = []
    candidates._basket(summary, [target, other], receipt=basket)
    receipt = candidates._final_basket_receipt(
        "historical",
        basket[0],
        chosen,
        [target, other],
        source,
        {"loop_share": 0.5},
        source_address=1,
        summary_scope="system",
        final_loop=loop,
        final_loop_context=context,
    )
    assert receipt["state"] == "complete"


def test_wholly_unpriced_large_basket_leaves_the_fallback_available():
    summary = trials.TrialSummary(sessions=1, refined={f"mineral_{i}": 1 for i in range(257)})
    receipts = []
    factor = candidates._basket(summary, [], receipt=receipts)
    assert factor is None
    assert receipts == [{"state": "unavailable", "reason": "receipt_limit"}]


def test_price_receipt_keeps_sibling_and_adjustment_origins_separate():
    sibling = {
        **_option("bromellite", "Selected", 101, 64.0),
        "observed_at": "2026-10-01T12:07:00Z",
        "source": "journal",
        "sibling_price": {
            "seen_price": 30_000,
            "price": 60_000,
            "station": "Sibling",
            "seen_at": "2026-10-03T11:07:00Z",
            "states": ["Boom"],
        },
    }
    state = {
        **_option("tritium", "Another", 102, 46.3),
        "state_price": {
            "seen_price": 50_000,
            "price": 40_000,
            "state": "Boom",
            "states": ["Boom"],
            "state_at": "2026-10-03T10:07:00Z",
            "source": "eddn",
        },
    }
    decay = {
        **_option("platinum", "Third", 103, 10.0),
        "price_decay": {"seen_price": 20_000, "price": 15_000, "age_hours": 72.0, "share": 0.75},
    }
    summary = trials.TrialSummary(sessions=1, refined={"bromellite": 2, "tritium": 1, "platinum": 1})
    receipts = []
    candidates._basket(summary, [sibling, state, decay], receipt=receipts)
    options = {row["commodity"]: row["option"] for row in receipts[0]["rows"]}
    assert options["bromellite"]["observed_at"] == "2026-10-01T12:07:00Z"
    assert options["bromellite"]["sibling_price"]["seen_at"] == "2026-10-03T11:07:00Z"
    assert "market_id" not in options["bromellite"]["sibling_price"]
    assert "source" not in options["bromellite"]["sibling_price"]
    assert options["tritium"]["state_price"]["state_at"] == "2026-10-03T10:07:00Z"
    assert options["tritium"]["state_price"]["source"] == "eddn"
    assert options["platinum"]["price_decay"]["age_hours"] == 72.0
    sibling["sibling_price"]["states"].append("War")
    assert options["bromellite"]["sibling_price"]["states"] == ["Boom"]


def test_missing_scope_is_uncertain_but_ambiguous_market_identity_is_rejected():
    selected = _option("bromellite", "Station", 101, 64.0)
    other = _option("bromellite", "Station", 102, 50.0)
    summary = trials.TrialSummary(sessions=1, refined={"bromellite": 3})
    captured = []
    candidates._basket(summary, [selected, other], receipt=captured)
    missing_scope = candidates._final_basket_receipt("historical", captured[0], selected, [selected], None, {})
    assert missing_scope["state"] == "unlinked" and missing_scope["reason"] == "details_missing"
    ambiguous = candidates._final_basket_receipt(
        "historical", captured[0], selected, [selected, other], None, {}, source_address=1, summary_scope="family"
    )
    assert ambiguous["state"] == "unlinked" and ambiguous["reason"] == "sale_identity_ambiguous"
    accepted = candidates._final_basket_receipt(
        "historical", captured[0], selected, [selected], None, {}, source_address=1, summary_scope="family"
    )
    assert accepted["state"] == "complete" and accepted["source_address"] == 1
    assert accepted["summary_scope"] == "family"


def test_missing_scope_keeps_the_rate_but_cannot_hide_a_conflicting_sale():
    selected = _option("bromellite", "Station", 101, 64.0)
    other = _option("bromellite", "Station", 102, 50.0)
    summary = trials.TrialSummary(sessions=1, refined={"bromellite": 3})
    captured = []
    candidates._basket(summary, [selected], receipt=captured)
    score_data = {"merits_per_ton": {"value": 64.0}, "merits_per_hour": 6400.0}
    missing = candidates._final_basket_receipt("historical", captured[0], selected, [selected], None, score_data)
    assert candidates._mining_receipt_admits_decision({"mining_basket_receipt": missing}, 6400.0)
    assert not candidates._mining_receipt_admits_decision({"mining_basket_receipt": missing}, 6300.0)
    conflict = candidates._final_basket_receipt(
        "historical", captured[0], selected, [selected, other], None, score_data
    )
    assert conflict["reason"] == "sale_identity_ambiguous"
    assert not candidates._mining_receipt_admits_decision({"mining_basket_receipt": conflict}, 6400.0)
    unknown_id = {**selected, "market_id": None}
    conflict = candidates._final_basket_receipt(
        "historical", captured[0], unknown_id, [selected, other], None, score_data
    )
    assert conflict["reason"] == "sale_identity_ambiguous"


def test_missing_details_do_not_admit_a_self_contradictory_basket():
    selected = _option("bromellite", "Station", 101, 64.0)
    summary = trials.TrialSummary(sessions=1, refined={"bromellite": 3})
    captured = []
    candidates._basket(summary, [selected], receipt=captured)
    receipt = candidates._final_basket_receipt(
        "historical",
        captured[0],
        selected,
        [selected],
        None,
        {"merits_per_ton": {"value": 64.0}, "merits_per_hour": 6400.0},
    )
    assert candidates._mining_receipt_admits_decision({"mining_basket_receipt": receipt}, 6400.0)
    wrong_commodity = {**receipt, "rows": [{**receipt["rows"][0], "commodity": "tritium"}]}
    wrong_total = {**receipt, "total_tons": 4}
    unusable_row = {**receipt["rows"][0], "option": {**receipt["rows"][0]["option"], "usable": False}}
    assert not candidates._mining_receipt_admits_decision({"mining_basket_receipt": wrong_commodity}, 6400.0)
    assert not candidates._mining_receipt_admits_decision({"mining_basket_receipt": wrong_total}, 6400.0)
    assert not candidates._mining_receipt_admits_decision(
        {"mining_basket_receipt": {**receipt, "rows": [unusable_row]}}, 6400.0
    )
    assert candidates._mining_receipt_admits_decision(
        {"mining_basket_receipt": {**receipt, "score_merits_per_hour": None, "score_merits_per_ton": None}}, 6400.0
    )
    partial = {**receipt, "rows": [receipt["rows"][0], {"commodity": "tritium", "tons": None, "valued": False}]}
    assert not candidates._mining_receipt_admits_decision(
        {"mining_basket_receipt": {**partial, "total_tons": 2}}, 6400.0
    )
    partial["rows"][1]["tons"] = 10
    partial["rows"][1]["valued"] = None
    assert not candidates._mining_receipt_admits_decision({"mining_basket_receipt": partial}, 6400.0)
    assert not candidates._mining_receipt_admits_decision(
        {"mining_basket_receipt": {**receipt, "valued_tons": 0}}, 6400.0
    )


@pytest.mark.parametrize("missing_key", ["commodity", "option"])
def test_incomplete_historical_row_keeps_the_estimate(missing_key):
    selected = _option("bromellite", "Station", 101, 64.0)
    summary = trials.TrialSummary(sessions=1, refined={"bromellite": 3})
    captured = []
    candidates._basket(summary, [selected], receipt=captured)
    del captured[0]["rows"][0][missing_key]
    receipt = candidates._final_basket_receipt(
        "historical",
        captured[0],
        selected,
        [selected],
        None,
        {"merits_per_ton": {"value": 64.0}, "merits_per_hour": 6400.0},
        source_address=1,
        summary_scope="system",
    )
    assert receipt["reason"] == "details_missing"
    assert candidates._mining_receipt_admits_decision({"mining_basket_receipt": receipt}, 6400.0)


def test_selected_and_basket_market_ids_cannot_disagree_when_options_are_missing():
    selected = _option("bromellite", "Station", 101, 64.0)
    other = {**selected, "market_id": 102}
    summary = trials.TrialSummary(sessions=1, refined={"bromellite": 3})
    captured = []
    candidates._basket(summary, [other], receipt=captured)
    receipt = candidates._final_basket_receipt(
        "historical",
        captured[0],
        selected,
        [],
        None,
        {"merits_per_ton": {"value": 64.0}, "merits_per_hour": 6400.0},
        source_address=1,
        summary_scope="system",
    )
    assert receipt["reason"] == "sale_identity_ambiguous"


def test_missing_ratio_detail_keeps_the_calculated_estimate():
    selected = _option("bromellite", "Station", 101, 64.0)
    receipt = candidates._final_basket_receipt(
        "ratio",
        None,
        selected,
        [selected],
        None,
        {"merits_per_ton": {"value": 51.2}, "merits_per_hour": 5120.0},
        source_address=1,
        summary_scope="system",
    )
    assert receipt["reason"] == "details_missing"
    assert candidates._mining_receipt_admits_decision({"mining_basket_receipt": receipt}, 5120.0)
    conflicting_ratio = {**receipt, "ratio_proof": {"value": 0.8, "samples": 1, "minimum": 3}}
    assert not candidates._mining_receipt_admits_decision({"mining_basket_receipt": conflicting_ratio}, 5120.0)
    negative_samples = {**receipt, "ratio_proof": {"value": 0.8, "samples": -1, "minimum": -2}}
    assert not candidates._mining_receipt_admits_decision({"mining_basket_receipt": negative_samples}, 5120.0)


def test_oversized_historical_detail_keeps_the_calculated_estimate():
    options = [_option(f"ore{i}", f"Station{i}", 1000 + i, 20.0) for i in range(257)]
    summary = trials.TrialSummary(sessions=1, refined={option["commodity"]: 1 for option in options})
    captured = []
    value = candidates._basket(summary, options, receipt=captured)
    assert value.value == 20.0 and captured[0]["reason"] == "receipt_limit"
    receipt = candidates._final_basket_receipt(
        "historical",
        captured[0],
        options[0],
        options,
        None,
        {"merits_per_ton": {"value": value.value}, "merits_per_hour": 2000.0},
        source_address=1,
        summary_scope="system",
    )
    assert receipt["reason"] == "details_missing"
    assert candidates._mining_receipt_admits_decision({"mining_basket_receipt": receipt}, 2000.0)
    oversized = {
        "rows": [
            {
                "commodity": option["commodity"],
                "tons": 1,
                "valued": True,
                "option": candidates._basket_option_receipt(option),
            }
            for option in options
        ],
        "total_tons": 257,
        "valued_tons": 257,
    }
    arguments = (
        "historical",
        oversized,
        options[0],
        options,
        None,
        {"merits_per_ton": {"value": 20.0}, "merits_per_hour": 2000.0},
    )
    assert (
        candidates._final_basket_receipt(*arguments, source_address=1, summary_scope="system")["reason"]
        == "details_missing"
    )
    oversized["rows"][1]["commodity"] = "different_ore"
    assert (
        candidates._final_basket_receipt(*arguments, source_address=1, summary_scope="system")["reason"]
        == "basket_contradiction"
    )


def test_final_receipt_keeps_a_valued_zero_distinct_from_an_unvalued_component():
    selected = _option("bromellite", "Station", 101, 0.0)
    summary = trials.TrialSummary(sessions=1, refined={"bromellite": 3, "tritium": 2})
    captured = []
    candidates._basket(summary, [selected], receipt=captured)
    receipt = candidates._final_basket_receipt(
        "historical",
        captured[0],
        selected,
        [selected],
        None,
        {"merits_per_hour": 0.0},
        source_address=1,
        summary_scope="system",
    )
    assert receipt["state"] == "partial" and receipt["valued_tons"] == 3 and receipt["total_tons"] == 5
    assert receipt["rows"][0]["option"]["merits_per_ton"] == 0.0
    assert receipt["rows"][1]["option"] is None and receipt["score_merits_per_hour"] == 0.0


def test_support_receipt_does_not_treat_a_preliminary_loop_as_the_final_loop():
    selected = _option("bromellite", "Station", 101, 64.0)
    summary = trials.TrialSummary(sessions=1, refined={"bromellite": 3})
    captured = []
    candidates._basket(summary, [selected], receipt=captured)
    proof = candidates._basket_option_receipt(selected)
    outcome = {
        "selected": proof,
        "rebuy": proof,
        "plan": {"bromellite": proof},
        "ratio": 1.0,
        "loop_share": 0.5,
        "loop_call": {"sale": proof, "method": "laser"},
    }
    loop_context = {
        "source": object(),
        "target": object(),
        "summary": summary,
        "rules": RULES,
        "measures": object(),
        "role": None,
        "work": None,
        "rate": 10.0,
        "capacity": 20,
        "ship": "synthetic",
        "commodity": "bromellite",
        "method": "laser",
        "discount": 0.0,
    }
    source = SimpleNamespace(
        place=SimpleNamespace(address=1),
        selection_receipt={"source_address": 1, "summary_scope": "system", "outcome": outcome},
        selection_context=loop_context,
        restock=("Station", False),
    )
    received = candidates._final_basket_receipt(
        "historical",
        captured[0],
        selected,
        [selected],
        source,
        {"loop_share": 0.6},
        source_address=1,
        summary_scope="system",
        final_loop=score.Factor(0.6),
        final_loop_context=loop_context,
    )
    assert received["state"] == "unlinked" and received["reason"] == "loop_unlinked"
    consistent = candidates._final_basket_receipt(
        "historical",
        captured[0],
        selected,
        [selected],
        source,
        {"loop_share": 0.5},
        source_address=1,
        summary_scope="system",
        final_loop=score.Factor(0.5),
        final_loop_context=loop_context,
    )
    assert consistent["state"] == "complete"
    assert consistent["rearm"]["preliminary_loop_share"] == consistent["rearm"]["final_loop_share"] == 0.5
    uncertain_rebuy = {**proof, "rearm": None}
    outcome["rebuy"] = uncertain_rebuy
    outcome["loop_call"] = {"sale": uncertain_rebuy, "method": "laser"}
    source.restock = ("Station", True)
    uncertain_rearm = candidates._final_basket_receipt(
        "historical",
        captured[0],
        selected,
        [selected],
        source,
        {"loop_share": 0.5},
        source_address=1,
        summary_scope="system",
        final_loop=score.Factor(0.5),
        final_loop_context=loop_context,
    )
    assert uncertain_rearm["reason"] == "details_missing"
    outcome["rebuy"] = proof
    outcome["loop_call"] = {"sale": proof, "method": "laser"}
    source.restock = ("Station", False)
    copied_context = {**loop_context, "summary": replace(summary)}
    equivalent = candidates._final_basket_receipt(
        "historical",
        captured[0],
        selected,
        [selected],
        source,
        {"loop_share": 0.5},
        source_address=1,
        summary_scope="system",
        final_loop=score.Factor(0.5),
        final_loop_context=copied_context,
    )
    assert equivalent["state"] == "complete"
    outcome["loop_share"] = None
    conflicting_known_shares = candidates._final_basket_receipt(
        "historical",
        captured[0],
        selected,
        [selected],
        source,
        {"loop_share": 0.5},
        source_address=1,
        summary_scope="system",
        final_loop=score.Factor(0.6),
        final_loop_context=loop_context,
    )
    assert conflicting_known_shares["reason"] == "loop_unlinked"
    missing_share = candidates._final_basket_receipt(
        "historical",
        captured[0],
        selected,
        [selected],
        source,
        {"loop_share": 0.5},
        source_address=1,
        summary_scope="system",
        final_loop=score.Factor(0.5),
        final_loop_context=loop_context,
    )
    assert missing_share["reason"] == "details_missing"
    outcome["loop_share"] = 0.5
    changed = candidates._final_basket_receipt(
        "historical",
        captured[0],
        selected,
        [selected],
        source,
        {"loop_share": 0.5},
        source_address=1,
        summary_scope="system",
        final_loop=score.Factor(0.5),
        final_loop_context={**loop_context, "capacity": 21},
    )
    assert changed["state"] == "unlinked" and changed["reason"] == "loop_context_changed"
    source.restock = ("Different", False)
    restock = candidates._final_basket_receipt(
        "historical",
        captured[0],
        selected,
        [selected],
        source,
        {"loop_share": 0.5},
        source_address=1,
        summary_scope="system",
        final_loop=score.Factor(0.5),
        final_loop_context=loop_context,
    )
    assert restock["state"] == "unlinked" and restock["reason"] == "restock_changed"
    source.restock = None
    outcome["loop_share"] = None
    loop_context["fallback_share"] = 0.5
    common = {
        "source_address": 1,
        "summary_scope": "system",
        "final_loop": None,
        "final_loop_context": loop_context,
    }
    changed_fallback = candidates._final_basket_receipt(
        "historical", captured[0], selected, [selected], source, {"loop_share": 0.8}, **common
    )
    assert changed_fallback["state"] == "unlinked" and changed_fallback["reason"] == "loop_unlinked"
    missing_fallback = candidates._final_basket_receipt(
        "historical", captured[0], selected, [selected], source, {}, **common
    )
    assert missing_fallback["reason"] == "details_missing"
    same_fallback = candidates._final_basket_receipt(
        "historical", captured[0], selected, [selected], source, {"loop_share": 0.5}, **common
    )
    assert same_fallback["state"] == "complete" and same_fallback["rearm"]["rebuy"] is None


def test_valuation_branch_unavailable_never_becomes_a_nonhistorical_success():
    unavailable = candidates._final_basket_receipt("unavailable", None, None, [], None, {})
    assert unavailable == {
        "version": 1,
        "branch": "unavailable",
        "state": "unavailable",
        "reason": "valuation_unavailable",
    }
    selected = _option("bromellite", "Station", 101, 64.0)
    single = candidates._final_basket_receipt(
        "single_price",
        None,
        selected,
        [selected],
        None,
        {"merits_per_ton": {"value": 64.0}},
        source_address=1,
        summary_scope="system",
    )
    assert single["branch"] == "single_price" and single["state"] == "not_historical"
    assert candidates._mining_receipt_admits_decision({"mining_basket_receipt": single})
    ratio = candidates._final_basket_receipt(
        "ratio",
        None,
        selected,
        [selected],
        None,
        {"merits_per_ton": {"value": 51.2}},
        source_address=1,
        summary_scope="system",
        ratio_proof={"value": 0.8, "samples": 3, "minimum": 3},
    )
    assert candidates._mining_receipt_admits_decision({"mining_basket_receipt": ratio})
    assert not candidates._mining_receipt_admits_decision(
        {"mining_basket_receipt": {**ratio, "ratio_proof": {"value": 0.8, "samples": 2, "minimum": 3}}}
    )


def test_no_valued_components_is_unavailable_and_a_real_valued_zero_is_complete():
    selected = _option("bromellite", "Station", 101, 0.0)
    missing = trials.TrialSummary(sessions=1, refined={"tritium": 2})
    receipts = []
    candidates._basket(missing, [selected], receipt=receipts)
    result = candidates._final_basket_receipt(
        "historical",
        receipts[0],
        selected,
        [selected],
        None,
        {"merits_per_hour": 0.0},
        source_address=1,
        summary_scope="system",
    )
    assert result["state"] == "unavailable" and result["reason"] == "no_valued_components"
    zero = trials.TrialSummary(sessions=1, refined={"bromellite": 2})
    receipts = []
    candidates._basket(zero, [selected], receipt=receipts)
    result = candidates._final_basket_receipt(
        "historical",
        receipts[0],
        selected,
        [selected],
        None,
        {"merits_per_hour": 0.0},
        source_address=1,
        summary_scope="system",
    )
    assert result["state"] == "complete" and result["score_merits_per_hour"] == 0.0


def test_restock_uses_the_selected_mining_method_and_rejects_a_changed_method(monkeypatch):
    top = _option("bromellite", "Linden", 101, 64.0, rearm=False)
    rebuy = {**_option("tritium", "Amber", 102, 46.3, rearm=True), "method": "core"}
    summary = trials.TrialSummary(sessions=1, refined={"bromellite": 3, "tritium": 1})
    monkeypatch.setattr(candidates, "acquisition_loop", lambda *args, **kwargs: score.Factor(0.5))
    selection = []
    chosen, _loop, _ratio, chosen_rebuy = candidates._rearm_sale(
        [top, rebuy],
        None,
        None,
        None,
        None,
        None,
        None,
        RULES,
        0.0,
        summary,
        [top, rebuy],
        "bromellite",
        receipt=selection,
    )
    assert chosen is top and chosen_rebuy is rebuy
    assert selection[0]["loop_call"]["method"] == selection[0]["selected"]["method"] == "laser"
    context = {
        "source": object(),
        "target": object(),
        "summary": summary,
        "rules": RULES,
        "measures": object(),
        "role": None,
        "work": None,
        "rate": 10.0,
        "capacity": 20,
        "ship": "synthetic",
        "commodity": "bromellite",
        "method": "laser",
        "discount": 0.0,
    }
    source = SimpleNamespace(
        place=SimpleNamespace(address=1),
        restock=("Amber", True),
        selection_context=context,
        selection_receipt={"source_address": 1, "summary_scope": "system", "outcome": selection[0]},
    )
    basket = []
    candidates._basket(summary, [top, rebuy], receipt=basket)
    result = candidates._final_basket_receipt(
        "historical",
        basket[0],
        top,
        [top, rebuy],
        source,
        {"loop_share": 0.5},
        source_address=1,
        summary_scope="system",
        final_loop=score.Factor(0.5),
        final_loop_context=context,
    )
    assert result["state"] == "complete"
    result = candidates._final_basket_receipt(
        "historical",
        basket[0],
        top,
        [top, rebuy],
        source,
        {"loop_share": 0.5},
        source_address=1,
        summary_scope="system",
        final_loop=score.Factor(0.5),
        final_loop_context={**context, "method": "core"},
    )
    assert result["state"] == "unlinked" and result["reason"] == "loop_context_changed"
