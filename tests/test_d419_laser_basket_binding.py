"""Synthetic tests bind an acquisition basket to its chosen rearm sale."""

import copy
from types import SimpleNamespace

import pytest

from emerit import candidates, score, sheet, trials
from emerit.powerplay import parse_timestamp
from emerit.records import MarketItem
from emerit.storage import repo
from tests.test_d419_mining_basket_receipt import _option
from tests.test_mining_loops import LINDEN, NOW_LOOP, RULES, TARGET, _measured, _world


def test_only_a_received_selected_commodity_can_replace_its_basket_line():
    summary = trials.TrialSummary(sessions=1, refined={"bromellite": 10, "tritium": 5})
    top = _option("bromellite", "Best", 1, 100.0)
    selected = _option("bromellite", "Rearm", 2, 90.0, rearm=True)
    other = _option("tritium", "Other", 3, 20.0)
    options = [top, selected, other]
    receipts = []
    factor = candidates._basket(summary, options, receipt=receipts, selected=selected)
    assert factor.value == pytest.approx((10 * 90.0 + 5 * 20.0) / 15, abs=0.01)
    assert [(row["commodity"], row["option"]["station"]) for row in receipts[0]["rows"]] == [
        ("bromellite", "Rearm"),
        ("tritium", "Other"),
    ]
    not_received = _option("bromellite", "Unreceived", 4, 1000.0)
    absent_commodity = _option("monazite", "Rearm", 5, 1000.0)
    unusable = {**selected, "usable": False}
    for candidate, offered in (
        (not_received, options),
        (absent_commodity, [*options, absent_commodity]),
        (unusable, [*options, unusable]),
    ):
        result = []
        unchanged = candidates._basket(summary, offered, receipt=result, selected=candidate)
        assert unchanged.value == pytest.approx((10 * 100.0 + 5 * 20.0) / 15, abs=0.01)
        assert result[0]["rows"][0]["option"]["station"] == "Best"
    empty_receipt = []
    assert candidates._basket(trials.TrialSummary(), options, receipt=empty_receipt, selected=selected) is None
    assert empty_receipt == []


def test_two_real_market_identities_for_same_sale_key_remain_ambiguous():
    selected = _option("bromellite", "Shared", 101, 64.0)
    other = _option("bromellite", "Shared", 102, 60.0)
    options = [selected, other]
    summary = trials.TrialSummary(sessions=1, refined={"bromellite": 10})
    receipts = []
    candidates._basket(summary, options, receipt=receipts)
    proof = candidates._basket_option_receipt(selected)
    source = SimpleNamespace(
        place=SimpleNamespace(address=1),
        selection_receipt={
            "source_address": 1,
            "summary_scope": "commodity",
            "outcome": {"selected": proof, "plan": {"bromellite": proof}},
        },
    )
    result = candidates._final_basket_receipt(
        "historical", receipts[0], selected, options, source, {}, source_address=1, summary_scope="commodity"
    )
    assert result["state"] == "unlinked" and result["reason"] == "sale_identity_ambiguous"


def _selected_world(settings, tritium_price):
    conn, _ = _measured(settings)
    _world(conn)
    if tritium_price is not None:
        repo.record_market_observations(
            conn,
            LINDEN,
            "2026-10-03T10:07:00Z",
            None,
            "synthetic",
            [MarketItem("tritium", tritium_price, 0, 3000, 0)],
            None,
        )
        conn.commit()
    return conn


def test_historical_basket_with_uncertain_site_and_method_still_ranks(settings):
    conn = _selected_world(settings, 1000)
    try:
        candidate = candidates.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=parse_timestamp(NOW_LOOP))
        receipt = candidate.evidence["mining_basket_receipt"]
        assert receipt["branch"] == "historical" and receipt["rows"]
        assert candidate.best_activity == "sell_mined_resources" and candidate.merits_per_hour_est is not None
        now = parse_timestamp(NOW_LOOP)
        document = sheet.render(sheet.build(conn, candidate, now, settings=settings, rules=RULES), settings, RULES, now)
        assert "Composition historique" in document
        assert "site et la méthode" in document
        assert "score ≈" in document
    finally:
        conn.close()


def test_historical_basket_can_rank_an_acquisition_support(settings, monkeypatch):
    conn = _selected_world(settings, 1000)
    original = candidates._score_support
    measured = []

    def observe(*args, **kwargs):
        found, entry, rank = original(*args, **kwargs)
        if candidates._basket_refined(found.summary):
            measured.append((entry, rank))
        return found, entry, rank

    monkeypatch.setattr(candidates, "_score_support", observe)
    try:
        candidates.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=parse_timestamp(NOW_LOOP))
        assert measured
        assert any(entry["merits_per_hour"] is not None and rank[0] for entry, rank in measured)
    finally:
        conn.close()


def test_complete_laser_basket_is_a_comparable_estimate(settings):
    conn = _selected_world(settings, 1000)
    now = parse_timestamp(NOW_LOOP)
    try:
        candidate = candidates.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=now)
        receipt = candidate.evidence["mining_basket_receipt"]
        rows = {row["commodity"]: row for row in receipt["rows"]}
        assert candidate.best_activity == "sell_mined_resources" and candidate.merits_per_hour_est is not None
        assert receipt["state"] == "complete" and receipt["branch"] == "historical"
        assert (candidate.best_commodity, candidate.best_station) == ("lowtemperaturediamond", "Amber")
        assert (rows["lowtemperaturediamond"]["tons"], rows["lowtemperaturediamond"]["option"]["station"]) == (
            52,
            "Amber",
        )
        assert (rows["tritium"]["tons"], rows["tritium"]["option"]["station"]) == (89, "Linden")
        assert receipt["total_tons"] == receipt["valued_tons"] == 141
        weighted = sum(row["tons"] * row["option"]["merits_per_ton"] for row in rows.values()) / 141
        assert receipt["score_merits_per_ton"] == pytest.approx(weighted, abs=0.01)
        merit = candidate.merit_score
        assert merit["merits_per_ton"]["value"] == pytest.approx(weighted, abs=0.01)
        assert candidates._mining_receipt_admits_decision(candidate.evidence)
        document = sheet.render(sheet.build(conn, candidate, now, settings=settings, rules=RULES), settings, RULES, now)
        assert "Amber" in document and "Linden" in document
    finally:
        conn.close()


def test_unpriced_component_stays_partial_after_selected_sale(settings):
    conn = _selected_world(settings, None)
    try:
        candidate = candidates.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=parse_timestamp(NOW_LOOP))
        receipt = candidate.evidence["mining_basket_receipt"]
        assert receipt["state"] == "partial" and receipt["valued_tons"] < receipt["total_tons"]
        assert candidate.best_activity == "sell_mined_resources" and candidate.merits_per_hour_est is not None
        rows = {row["commodity"]: row for row in receipt["rows"]}
        assert rows["lowtemperaturediamond"]["option"]["station"] == "Amber"
        assert rows["tritium"]["option"] is None and not rows["tritium"]["valued"]
    finally:
        conn.close()


def test_laser_without_targeted_summary_keeps_its_real_broader_scope(settings, monkeypatch):
    conn = _selected_world(settings, 1000)
    monkeypatch.setattr(candidates, "_focused_summary", lambda *args, **kwargs: None)
    try:
        candidate = candidates.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=parse_timestamp(NOW_LOOP))
        receipt = candidate.evidence["mining_basket_receipt"]
        assert receipt["summary_scope"] in {"family", "system"}
        assert candidate.merits_per_hour_est is not None
    finally:
        conn.close()


@pytest.mark.parametrize(
    "mutation",
    [
        "unavailable",
        "selected",
        "other_line",
        "identity_missing",
        "source",
        "scope",
        "context_absent",
        "context_scope_absent",
        "context_invalid",
    ],
)
def test_unbound_selected_sale_never_becomes_a_complete_decision(mutation):
    selected = _option("bromellite", "Station", 101, 64.0, rearm=True)
    other = _option("tritium", "Other", 102, 30.0)
    summary = trials.TrialSummary(sessions=1, refined={"bromellite": 10, "tritium": 5})
    captured = []
    candidates._basket(summary, [selected, other], receipt=captured)
    selected_proof = candidates._basket_option_receipt(selected)
    plan = {row["commodity"]: row["option"] for row in captured[0]["rows"]}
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
        "summary_scope": "system",
    }
    outcome = {
        "selected": selected_proof,
        "rebuy": selected_proof,
        "plan": plan,
        "ratio": 1.0,
        "loop_share": 0.5,
        "loop_call": {"sale": selected_proof, "method": "laser"},
    }
    receipt = {"source_address": 1, "summary_scope": "system", "outcome": outcome}
    source = SimpleNamespace(
        place=SimpleNamespace(address=1),
        selection_receipt=receipt,
        selection_context=context,
        restock=("Station", True),
    )

    def evaluate():
        return candidates._final_basket_receipt(
            "historical",
            captured[0],
            selected,
            [selected, other],
            source,
            {"merits_per_ton": {"value": 52.67}, "merits_per_hour": 100.0, "loop_share": 0.5},
            source_address=1,
            summary_scope=source.selection_context.get("summary_scope")
            if source.selection_context is not None
            else "system",
            final_loop=score.Factor(0.5),
            final_loop_context=context,
        )

    assert evaluate()["state"] == "complete"
    source.selection_receipt = copy.deepcopy(receipt)
    outcome = source.selection_receipt["outcome"]
    if mutation == "unavailable":
        outcome["state"] = "unavailable"
    elif mutation == "source":
        source.selection_receipt["source_address"] += 1
    elif mutation == "scope":
        source.selection_receipt["summary_scope"] = "family"
    elif mutation == "context_absent":
        source.selection_context = None
    elif mutation == "context_scope_absent":
        source.selection_context = {key: value for key, value in context.items() if key != "summary_scope"}
    elif mutation == "context_invalid":
        source.selection_context = {**context, "summary_scope": "unknown"}
    elif mutation == "selected":
        outcome["selected"]["sell_price"] += 1
    elif mutation == "identity_missing":
        outcome["selected"]["market_id"] = None
    else:
        outcome["plan"]["tritium"]["sell_price"] += 1
    assert evaluate()["state"] == "unlinked"
