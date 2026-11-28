"""Synthetic tests for the label on a sale option whose basket is not admitted."""

from copy import deepcopy

import pytest

from emerit import i18n, sheet
from tests.test_d419_mining_basket_presentation import _basket
from tests.test_selling_section_language import NOW, RULES, received


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
@pytest.mark.parametrize(
    "case,expected",
    [
        ("absent", "indicative"),
        ("malformed", "indicative"),
        ("unlinked", "indicative"),
        ("unavailable", "indicative"),
        ("rate_mismatch", "indicative"),
        ("decision_refused", "indicative"),
        ("historical_complete", "indicative"),
        ("historical_partial", "indicative"),
        ("single_price", "selected"),
        ("single_price_no_activity", "selected"),
        ("single_price_other_activity", "selected"),
        ("single_price_legacy_activity", "selected"),
        ("single_price_unknown_rate", "indicative"),
        ("single_price_zero_rate", "selected"),
        ("excluded", "excluded"),
        ("blocked", "blocked"),
    ],
)
def test_sale_quote_admission_changes_its_label_only(ui, client, case, expected):
    data, candidate, evidence = received()
    basket_candidate, merit = _basket(unvalued=1 if case == "historical_partial" else None)
    receipt = deepcopy(basket_candidate["evidence"]["mining_basket_receipt"])
    activity = {"key": "sell_mined_resources", "decision_state": "admitted", "merits_per_hour": 17_866.9}
    candidate["merit_score"] = merit
    candidate["activity_scores"] = [activity]
    if case != "absent":
        evidence["mining_basket_receipt"] = receipt
    if case == "malformed":
        evidence["mining_basket_receipt"] = {"version": 1}
    if case == "unlinked":
        receipt.update(state="unlinked", reason="plan_changed")
    if case == "unavailable":
        receipt.update(state="unavailable", reason="valuation_unavailable")
    if case == "rate_mismatch":
        receipt.update(branch="single_price", state="not_historical")
        receipt["score_merits_per_hour"] = 19_999.0
    if case == "decision_refused":
        activity["decision_state"] = "unavailable"
    if case.startswith("single_price"):
        receipt.update(branch="single_price", state="not_historical")
    if case == "single_price_no_activity":
        candidate["activity_scores"] = []
    if case == "single_price_other_activity":
        candidate["activity_scores"] = [{"key": "bounty_hunting", "merits_per_hour": 100.0}]
    if case == "single_price_legacy_activity":
        del activity["decision_state"]
    if case == "single_price_unknown_rate":
        activity["merits_per_hour"] = None
        receipt["score_merits_per_hour"] = None
    if case == "single_price_zero_rate":
        activity["merits_per_hour"] = 0.0
        receipt["score_merits_per_hour"] = 0.0
    if case == "excluded":
        candidate["status"] = "exclu"
    if case == "blocked":
        activity["blocked"] = "acquisition_mining"
    before = deepcopy((data, candidate, evidence))
    section = sheet._selling_section(
        data, candidate, evidence, "Test", NOW, RULES, lang=i18n.lang(ui), terms_code=client
    )
    headline = next(payload for _kind, payload in section.blocks if getattr(payload, "key", None) == "selling_retained")
    text = sheet.plain(str(headline))
    prefixes = {
        "fr": {
            "indicative": "Option de vente indicative : ",
            "selected": "Retenue par l'évaluation : ",
            "excluded": "Meilleur ordre connu, pour mémoire (système écarté, aucun mérite compté) : ",
            "blocked": "Meilleur ordre connu, pour mémoire (minage sans mérite ici, aucun mérite compté) : ",
        },
        "en": {
            "indicative": "Indicative sale option: ",
            "selected": "Selected by the assessment: ",
            "excluded": "Best known quote, for reference (system excluded, no merits counted): ",
            "blocked": "Best known quote, for reference (mining earns no merits here, no merits counted): ",
        },
    }
    assert text.startswith(prefixes[ui][expected])
    assert "Port <&A>" in text and "150" in text
    assert (data, candidate, evidence) == before
