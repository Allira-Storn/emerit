"""The banner and sheet qualify the same synthetic quote consistently."""

import copy

import pytest

from emerit import i18n, sheet, terms
from emerit.app import present
from tests.test_d419_mining_basket_presentation import _basket
from tests.test_here_coherence import _twin_guide
from tests.test_selling_section_language import NOW, RULES, received


@pytest.mark.parametrize("ui,client", [("fr", "fr"), ("fr", "en"), ("en", "fr"), ("en", "en")])
@pytest.mark.parametrize(
    "case",
    [
        "absent",
        "invalid",
        "unlinked",
        "rate_unknown",
        "refused",
        "historical",
        "partial",
        "selected",
        "selected_zero",
        "legacy",
    ],
)
def test_banner_and_sheet_share_sale_qualification(ui, client, case):
    data, candidate, evidence = received()
    basket, merit = _basket(unvalued=1 if case == "partial" else None)
    receipt = copy.deepcopy(basket["evidence"]["mining_basket_receipt"])
    activity = {"key": "sell_mined_resources", "decision_state": "admitted", "merits_per_hour": 17_866.9}
    candidate["activity_scores"] = [activity]
    candidate["merit_score"] = merit
    candidate["site_summary"] = "Synthetic site"
    if case != "absent":
        evidence["mining_basket_receipt"] = receipt
    if case == "invalid":
        evidence["mining_basket_receipt"] = {"version": 1}
    if case == "unlinked":
        receipt.update(state="unlinked", reason="plan_changed")
    if case == "rate_unknown":
        receipt.update(branch="single_price", state="not_historical", score_merits_per_hour=None)
        activity["merits_per_hour"] = None
    if case == "refused":
        activity["decision_state"] = "unavailable"
    if case in {"selected", "selected_zero", "legacy"}:
        receipt.update(branch="single_price", state="not_historical")
    if case == "selected_zero":
        receipt["score_merits_per_hour"] = 0.0
        activity["merits_per_hour"] = 0.0
    if case == "legacy":
        del activity["decision_state"]
    before = copy.deepcopy((data, candidate, evidence))
    previous_ui, previous_terms = i18n.current(), terms.current()
    try:
        i18n.install(ui)
        terms.install(client)
        lang = i18n.lang(ui, strict=True)
        section = sheet._selling_section(data, candidate, evidence, "Test", NOW, RULES, lang=lang, terms_code=client)
        headline = next(v for _, v in section.blocks if getattr(v, "key", None) == "selling_retained")
        banner = present.retained_sale(candidate)
        assert banner is not None
        indicative = case not in {"selected", "selected_zero", "legacy"}
        banner_prefix = (
            ("Vente indicative : " if ui == "fr" else "Indicative sale: ")
            if indicative
            else ("Vente retenue : " if ui == "fr" else "Retained sale: ")
        )
        sheet_prefix = (
            ("Option de vente indicative : " if ui == "fr" else "Indicative sale option: ")
            if indicative
            else ("Retenue par l'évaluation : " if ui == "fr" else "Selected by the assessment: ")
        )
        assert banner["text"].startswith(banner_prefix)
        assert sheet.plain(str(headline)).startswith(sheet_prefix)
        assert "Port <&A>" in banner["text"] and "150" in banner["text"]
        assert "Synthetic site" in banner["tip"]
        assert (data, candidate, evidence) == before
    finally:
        i18n.install(previous_ui)
        terms.install(previous_terms)


def test_banner_without_a_commodity_has_no_sale():
    assert present.retained_sale({"best_commodity": None}) is None


def test_banner_keeps_market_restrictions_and_site_details():
    candidate = {
        "best_commodity": "platinum",
        "best_sell_price": 100,
        "best_station": "Synthetic",
        "site_summary": "Synthetic site",
        "evidence": {"market_selection": {"ids": [44], "names": ["Excluded"], "unknown_count": 0}},
    }
    previous = i18n.current()
    try:
        i18n.install("fr")
        banner = present.retained_sale(candidate)
        assert banner is not None and "Vente indicative" in banner["text"]
        assert "marché" in banner["text"] and "Excluded" in banner["tip"] and "Synthetic site" in banner["tip"]
    finally:
        i18n.install(previous)


@pytest.mark.parametrize("bad", [{"activity_scores": ["bad"]}, {"merit_score": "bad"}, {"evidence": "bad"}])
def test_malformed_received_context_is_indicative_without_an_exception(bad):
    candidate = {"best_commodity": "platinum", "best_sell_price": 100, "best_station": "Synthetic", **bad}
    evidence = candidate.get("evidence")
    assert sheet.sale_quote_is_indicative(candidate, evidence if isinstance(evidence, dict) else {})
    assert present.retained_sale(candidate) is not None


def test_real_synthetic_sheet_and_banner_keep_plan_priority(conn, settings):
    previous = i18n.current()
    try:
        i18n.install("fr")
        guide = _twin_guide(conn, settings, {"platinum": 50})
        receipt = guide["candidate"]["evidence"]["mining_basket_receipt"]
        assert receipt["state"] == "not_historical" and receipt["score_merits_per_hour"] is None
        section = sheet.section_by_key(guide["document"], "selling")
        assert section is not None
        headline = next(v for _, v in section.blocks if getattr(v, "key", None) == "selling_retained")
        assert sheet.plain(str(headline)).startswith("Option de vente indicative : ")
        fallback = present.here_banner({**guide, "sale_plan": None}, None, RULES)
        assert fallback is not None and fallback["sale"]["text"].startswith("Vente indicative : ")
        live = {"system_address": 1700, "star_system": "Twin", "cargo_count": 60, "hold": {"platinum": 50}}
        planned = present.here_banner(guide, live, RULES)
        assert planned is not None and "50 t → Twin Port" in planned["sale"]["text"]
    finally:
        i18n.install(previous)


@pytest.mark.parametrize("reason", ["excluded", "blocked"])
def test_real_banner_does_not_propose_unusable_sale(conn, settings, reason):
    guide = _twin_guide(conn, settings)
    candidate = copy.deepcopy(guide["candidate"])
    if reason == "excluded":
        candidate["status"] = "exclu"
        candidate["reasons"] = ["synthetic exclusion"]
    else:
        candidate["activity_scores"] = [{"key": "sell_mined_resources", "blocked": "synthetic block"}]
        candidate["chosen_activities"] = ["sell_mined_resources"]
    banner = present.here_banner({**guide, "candidate": candidate, "sale_plan": None}, None, RULES)
    assert banner is not None and banner["sale"] is None
