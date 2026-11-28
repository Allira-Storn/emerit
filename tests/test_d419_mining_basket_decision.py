"""Only newly refused mining evidence is excluded from local decisions."""

from __future__ import annotations

import json

import pytest

from emerit import candidates, strategy
from emerit.rules import load_rules

MINING = "sell_mined_resources"
OTHER = "bounty_hunting"


def _activity(key, rate, *, decision_state=None):
    result = {"key": key, "label": key, "merits_per_hour": rate, "confidence": "B"}
    if decision_state is not None:
        result["decision_state"] = decision_state
    return result


def _valid_receipt(branch="historical"):
    option = {
        "market_id": 101,
        "commodity": "bromellite",
        "station": "Synthetic",
        "usable": True,
        "merits_per_ton": 0.0,
    }
    result = {
        "version": 1,
        "branch": branch,
        "source_address": 1,
        "summary_scope": "system",
        "selected": option,
        "score_merits_per_ton": 0.0,
        "score_merits_per_hour": 0.0,
    }
    if branch == "historical":
        return {
            **result,
            "state": "complete",
            "total_tons": 2,
            "valued_tons": 2,
            "rows": [{"commodity": "bromellite", "tons": 2, "valued": True, "option": option}],
        }
    if branch == "ratio":
        result["ratio_proof"] = {"value": 0.8, "samples": 3, "minimum": 3}
    return {**result, "state": "not_historical"}


@pytest.mark.parametrize("state", ["partial", "unlinked", "unavailable"])
def test_explicit_refusal_is_not_a_comparable_mining_activity(state):
    evidence = {"mining_basket_receipt": {"version": 1, "branch": "historical", "state": state}}
    assert not candidates._mining_receipt_admits_decision(evidence)
    mining = _activity(MINING, 20_000, decision_state="unavailable")
    assert candidates.choose_activity([mining], frozenset({MINING})) is None
    selected = candidates.choose_activity([mining, _activity(OTHER, 2000)], frozenset({MINING, OTHER}))
    assert selected["key"] == OTHER and selected["merits_per_hour"] == 2000


def test_new_unknown_mining_with_no_other_activity_does_not_claim_it_pays_nothing():
    candidate = candidates.Candidate(1, "Synthetic", "à vérifier")
    candidate.activity_scores = [_activity(MINING, None, decision_state="unavailable")]
    candidates.apply_activity_choice(candidate, frozenset({MINING}))
    assert candidate.best_activity is None and candidate.merits_per_hour_est is None
    assert any("estimation du minage indisponible" in str(reason) for reason in candidate.reasons)
    assert not any("aucune activité cochée ne paie" in str(reason) for reason in candidate.reasons)


def test_coherent_historical_basket_is_an_estimate_without_site_and_method_proof():
    assert candidates._mining_receipt_admits_decision({})
    complete = {"mining_basket_receipt": _valid_receipt()}
    assert candidates._mining_receipt_admits_decision(complete)
    assert candidates._mining_receipt_admits_decision(complete, 0.0)
    assert not candidates._mining_receipt_admits_decision(complete, 1.0)
    for candidate in (_activity(MINING, 0.0), _activity(MINING, 0.0, decision_state="admitted")):
        chosen = candidates.choose_activity([candidate], frozenset({MINING}))
        assert chosen["merits_per_hour"] == 0.0


@pytest.mark.parametrize(
    "receipt",
    [
        None,
        {},
        {"version": 1, "branch": "historical", "state": "complete"},
        {"version": 1, "branch": "unavailable", "state": "not_historical"},
    ],
)
def test_malformed_new_receipt_is_not_treated_as_legacy(receipt):
    assert not candidates._mining_receipt_admits_decision({"mining_basket_receipt": receipt})


@pytest.mark.parametrize("field", ["summary_scope", "branch", "state"])
@pytest.mark.parametrize("value", [[], {}, None, 7])
def test_malformed_json_field_fails_closed_without_raising(field, value):
    receipt = {**_valid_receipt(), field: value}
    assert not candidates._mining_receipt_admits_decision({"mining_basket_receipt": receipt})


@pytest.mark.parametrize("field,value", [("version", True), ("total_tons", True), ("valued_tons", True)])
def test_json_booleans_are_not_accepted_as_numbers(field, value):
    receipt = {**_valid_receipt(), field: value}
    assert not candidates._mining_receipt_admits_decision({"mining_basket_receipt": receipt})


@pytest.mark.parametrize("branch,admitted", [("single_price", True), ("ratio", True)])
def test_nonhistorical_price_is_distinct_from_unlinked_basket_ratio(branch, admitted):
    receipt = _valid_receipt(branch)
    assert candidates._mining_receipt_admits_decision({"mining_basket_receipt": receipt}) is admitted


def test_strategy_ignores_unavailable_mining_but_keeps_independent_and_legacy_rates():
    rules = load_rules()
    card = strategy.Card("pp:1", "attack_now", 1, "Synthetic", "warning", 0, strategy.Msg("Synthetic"))
    mining = _activity(MINING, 20_000, decision_state="unavailable")
    row = {
        "activity_scores": json.dumps([mining, _activity(OTHER, 2000)]),
        "chosen_activities": json.dumps([MINING, OTHER]),
    }
    best, _clean = strategy._effort_rates(row, card, rules)
    assert best.key == OTHER and best.per_hour == 2000
    row["activity_scores"] = json.dumps([mining])
    assert strategy._effort_rates(row, card, rules) == (None, None)
    row["activity_scores"] = json.dumps([_activity(MINING, 20_000)])
    best, _clean = strategy._effort_rates(row, card, rules)
    assert best.key == MINING and best.per_hour == 20_000


def test_rerank_replaces_only_its_decision_reason_in_both_directions(conn, settings):
    candidate = candidates.Candidate(1, "Synthetic", "à vérifier")
    candidate.activity_scores = [_activity(MINING, 20_000, decision_state="unavailable"), _activity(OTHER, 2000)]
    candidates.apply_activity_choice(candidate, frozenset({MINING}))
    run = candidates.store(conn, settings, [candidate], {})

    def snapshot():
        row = conn.execute("SELECT evidence, reasons FROM candidates WHERE run_id = ?", (run,)).fetchone()
        return json.loads(row["evidence"]), json.loads(row["reasons"])

    before, reasons = snapshot()
    assert before["best_activity"] is None and "estimation du minage indisponible" in reasons
    assert candidates.rerank(conn, run, frozenset({OTHER})) == 1
    after, reasons = snapshot()
    assert after["best_activity"] == OTHER and after["merits_per_hour_est"] == 2000
    assert "estimation du minage indisponible" not in reasons
    assert not any(point["kind"] == "estimate_unavailable" for point in after["reason_points"])
    assert candidates.rerank(conn, run, frozenset({MINING})) == 1
    restored, reasons = snapshot()
    assert restored["best_activity"] is None and restored["merits_per_hour_est"] is None
    assert reasons.count("estimation du minage indisponible") == 1
    assert not any("aucune activité cochée ne paie" in reason for reason in reasons)


def test_unqualified_selected_options_do_not_expose_raw_rates_as_comparable():
    selected = {
        "commodity": "bromellite",
        "station": "A",
        "market_id": 101,
        "method": "laser",
        "site": "Ring",
        "merits_per_ton": 50,
    }
    alternative = {
        "commodity": "tritium",
        "station": "B",
        "market_id": 102,
        "method": "laser",
        "site": "Ring",
        "merits_per_ton": 30,
    }
    candidate = candidates.Candidate(1, "Synthetic", "à vérifier")
    candidate.merits_per_hour_est = 1234.0
    candidate.alternatives = [selected, alternative]
    candidate.evidence["mining_basket_receipt"] = {"version": 1, "branch": "historical", "state": "partial"}
    calls = []
    candidates._score_options(candidate, selected, [selected, alternative], {}, lambda option: calls.append(option))
    assert [option["merits_per_hour"] for option in candidate.alternatives] == [None, None]
    assert calls == [alternative]  # The other option is assessed on its own evidence.


def test_missing_market_identity_keeps_a_rate_but_conflicting_identities_do_not():
    base = {"commodity": "tritium", "station": "Same", "method": "laser", "site": "Ring", "merits_per_ton": 50}
    alternatives = [{**base, "market_id": 101}, {**base, "market_id": 102}, {**base, "station": "Unknown"}]
    valid = {**base, "station": "Known", "market_id": 103}
    candidate = candidates.Candidate(1, "Synthetic", "à vérifier")
    candidate.alternatives = [*alternatives, valid]
    calls = []

    def evaluate(option):
        calls.append(option)
        return 42

    candidates._score_options(candidate, None, candidate.alternatives, {}, evaluate)
    assert [option["rate_admitted"] for option in candidate.alternatives] == [False, False, True, True]
    assert [option["merits_per_hour"] for option in candidate.alternatives] == [None, None, 42, 42]
    assert calls == [alternatives[2], valid]


def test_ring_projection_recovers_only_an_unambiguous_sale_identity():
    option = {
        "commodity": "tritium",
        "station": "Port",
        "market_id": 103,
        "method": "laser",
        "site": "Ring",
        "merits_per_ton": 50,
    }
    ring_option = {key: value for key, value in option.items() if key != "market_id"}
    candidate = candidates.Candidate(1, "Synthetic", "à vérifier")
    candidate.alternatives = [option]
    rings = {"Ring": {"options": [ring_option]}}
    candidates._score_options(candidate, None, [option], rings, lambda _option: 42)
    assert ring_option["rate_admitted"] is True and ring_option["merits_per_hour"] == 42
    ambiguous = {**option, "market_id": 104}
    candidates._score_options(candidate, None, [option, ambiguous], rings, lambda _option: 42)
    assert ring_option["rate_admitted"] is False and ring_option["merits_per_hour"] is None
