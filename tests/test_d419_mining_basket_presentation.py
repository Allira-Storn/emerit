"""Mining decisions and legacy details are not silently promoted in a sheet."""

import pytest

from emerit import candidates, i18n, sheet
from emerit.app import present


def _merit():
    return {
        "merits_per_hour": 20_000.0,
        "merits_per_hour_mining": 25_000.0,
        "confidence": "B",
        "tons_per_hour": {"value": 100.0, "source": "site", "detail": "Synthetic"},
        "merits_per_ton": {"value": 64.0, "source": "site", "detail": "Synthetic invendable ici"},
    }


def _mining(*, refused=False, rate=20_000.0):
    result = {"key": "sell_mined_resources", "label": "Minage", "merits_per_hour": rate, "confidence": "B"}
    if refused:
        result["decision_state"] = "unavailable"
    return result


def _text(section):
    document = sheet.Document(name="Synthetic", status="à vérifier", facts=[], sections=[section])
    return sheet.plain(sheet.render_text(document))


def test_new_unavailable_mining_is_not_reintroduced_by_sheet_or_mining_facet():
    activity = _mining(refused=True)
    candidate = {"evidence": {"mining_basket_receipt": {"version": 1, "state": "partial"}}}
    section = sheet._score_section(_merit(), activities=[activity], ticked=[activity["key"]], candidate=candidate)
    text = _text(section)
    assert "estimation du minage indisponible" in text
    assert "20\u202f000" not in text and "25\u202f000" not in text
    assert "64 mérites/t" not in text and "Synthetic invendable ici" not in text
    facet_candidate = {
        "activity_scores": [activity],
        "chosen_activities": [activity["key"]],
        "merit_score": {"merits_per_hour": None, "merits_per_hour_mining": 25_000.0},
    }
    assert present._mining_facet_estimate(facet_candidate, i18n.lang("fr")) == []


def test_legacy_factor_detail_is_neutralized_without_dropping_the_old_rate():
    candidate = {"evidence": {}}
    section = sheet._score_section(
        _merit(), activities=[_mining()], ticked=["sell_mined_resources"], candidate=candidate
    )
    text = _text(section)
    assert "Détail de ce calcul antérieur indisponible." in text
    assert "Synthetic invendable ici" not in text
    assert "20\u202f000" in text


def test_legacy_price_does_not_claim_a_proven_restocking_choice(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("legacy selection must not be reconstructed")

    monkeypatch.setattr(sheet, "_rearm_retained", forbidden)
    section = sheet._score_section({"price": 0}, candidate={"evidence": {}})
    text = _text(section)
    assert "0 cr/t" in text and "vente indicative" in text


def test_an_admitted_other_activity_precedes_a_refused_mining_activity():
    mining = _mining(refused=True)
    other = {"key": "bounty_hunting", "label": "Primes", "merits_per_hour": 2000.0, "confidence": "B"}
    section = sheet._score_section(_merit(), activities=[mining, other], ticked=[mining["key"], other["key"]])
    table = next(value for kind, value in section.blocks if kind == "table" and value.key == sheet.ACTIVITIES_TABLE)
    assert "primes" in sheet.plain(table.rows[0][0]) and table.rows[0][1] != "-"
    assert table.rows[1][1] == "-"


def test_destination_tooltip_does_not_revive_a_refused_mining_rate():
    activity = _mining(refused=True)
    candidate = {
        "merit_score": _merit(),
        "activity_scores": [activity],
        "chosen_activities": [activity["key"]],
        "evidence": {"mining_basket_receipt": {"state": "partial"}},
    }
    text = present.destination_score_help(candidate, lang=i18n.lang("fr"), terms_code="fr")
    assert "estimation du minage indisponible" in text
    assert "20\u202f000" not in text and "25\u202f000" not in text
    assert "Synthetic invendable ici" not in text
    assert candidate["merit_score"]["merits_per_hour"] == 20_000.0


def test_destination_tooltip_neutralizes_only_legacy_factor_detail():
    candidate = {"merit_score": _merit(), "activity_scores": [_mining()], "evidence": {}}
    text = present.destination_score_help(candidate, lang=i18n.lang("fr"), terms_code="fr")
    assert "Détail de ce calcul antérieur indisponible." in text
    assert "Synthetic invendable ici" not in text
    assert candidate["merit_score"]["merits_per_ton"]["detail"] == "Synthetic invendable ici"


def _basket(count=2, *, unvalued=None):
    commodities = ["bromellite", "tritium", "painite", "monazite", "platinum"]
    rows = []
    for index in range(count):
        option = {
            "commodity": commodities[index],
            "station": ["Linden", "Amber", "C", "D", "E"][index],
            "market_id": index + 1,
            "usable": True,
            "sell_price": 78_000 if index == 0 else 56_000,
            "merits_per_ton": 64.0 if index == 0 else 46.3,
            "observed_at": "2026-10-01T07:07:00+00:00",
            "source": "eddn",
        }
        rows.append(
            {
                "commodity": commodities[index],
                "tons": [194, 20, 1, 1, 1][index],
                "valued": index != unvalued,
                "option": option if index != unvalued else None,
            }
        )
    total = sum(row["tons"] for row in rows)
    receipt = {
        "version": 1,
        "branch": "historical",
        "state": "partial" if unvalued is not None else "complete",
        "source_address": 1,
        "summary_scope": "system",
        "selected": rows[0]["option"],
        "total_tons": total,
        "valued_tons": sum(row["tons"] for row in rows if row["valued"]),
        "score_merits_per_ton": 62.35,
        "score_merits_per_hour": 17_866.9,
        "rows": rows,
    }
    merit = {**_merit(), "merits_per_hour": 17_866.9}
    candidate = {"system_address": 1, "system_name": "Synthetic", "evidence": {"mining_basket_receipt": receipt}}
    return candidate, merit


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("scope", ["commodity", "family", "system"])
def test_unlinked_basket_keeps_all_rows_source_scope_and_unknown_period(language, scope):
    candidate, merit = _basket(5)
    receipt = candidate["evidence"]["mining_basket_receipt"]
    receipt.update(state="unlinked", summary_scope=scope)
    lang = i18n.lang(language, strict=True)
    section = sheet._score_section(merit, candidate=candidate, lang=lang, terms_code=language)
    document = sheet.Document("Synthetic", "", [], [section])
    text = sheet.plain(sheet.render_text(document, lang=lang))
    assert "Synthetic" in text
    assert ("Période des sessions non documentée" if language == "fr" else "Session period not documented") in text
    table = next(value for kind, value in section.blocks if kind == "table" and len(value.rows) == 5)
    assert len(table.rows) == 5
    assert all(any(str(row["tons"]) in cell for cell in table.rows[index]) for index, row in enumerate(receipt["rows"]))


def test_ranked_basket_keeps_its_composition_when_buyer_and_scope_are_missing():
    candidate, merit = _basket()
    receipt = candidate["evidence"]["mining_basket_receipt"]
    receipt.update(state="unlinked", reason="details_missing", source_address=None, summary_scope=None)
    receipt["rows"][0]["option"] = None
    activity = _mining(rate=17_866.9)
    section = sheet._score_section(merit, activities=[activity], candidate=candidate)
    text = _text(section)
    assert "Panier historique" in text and "non classé" not in text
    assert "Bromellite" in text and "Tritium" in text
    assert "Système des sessions historiques non conservé" in text


@pytest.mark.parametrize("count", [2, 4, 5])
def test_basket_preview_keeps_every_historical_row(count):
    candidate, merit = _basket(count)
    section = sheet._score_section(merit, candidate=candidate)
    table = next(value for kind, value in section.blocks if kind == "table" and value.key == "mining_basket")
    assert len(table.rows) == count
    assert "Linden" in table.rows[0] and "Amber" in table.rows[1]
    assert "194" in sheet.plain(table.rows[0][0]) and "20" in sheet.plain(table.rows[1][0])
    assert "64,0" in table.rows[0][2] and "46,3" in table.rows[1][2]
    text = _text(section)
    assert "62,35 mérites/t du panier" in text
    assert "Affichage partiel" not in text


@pytest.mark.parametrize("language", ["fr", "en"])
def test_historical_estimate_does_not_claim_a_measured_trip(language):
    candidate, merit = _basket()
    candidate["evidence"]["mining_basket_receipt"]["rearm"] = {"final_loop_share": None, "rebuy": None}
    section = sheet._score_section(merit, candidate=candidate, lang=i18n.lang(language), terms_code=language)
    text = _text(section)
    assert ("mérites/h estimés" if language == "fr" else "estimated merits/h") in text
    assert ("mérites/h de boucle" if language == "fr" else "merits/h per loop") not in text


def test_unvalued_component_is_explained_with_the_partial_estimate():
    candidate, merit = _basket(5, unvalued=4)
    evidence = candidate["evidence"]
    assert candidates._mining_receipt_admits_decision(evidence, merit["merits_per_hour"])
    assert candidates._mining_receipt_is_well_formed(evidence, merit["merits_per_hour"], allow_partial=True)
    activity = _mining(rate=17_866.9)
    section = sheet._score_section(merit, activities=[activity], candidate=candidate)
    text = _text(section)
    assert "Estimation partielle" in text and "Affichage partiel" not in text
    table = next(value for kind, value in section.blocks if kind == "table" and value.key == "mining_basket")
    assert len(table.rows) == 5
    assert "216 t sur 217 t" in text
    assert "17\u202f867 mérites/h" in text
    assert "composantes non valorisées comptent pour zéro" in text


def test_an_invalid_partial_receipt_is_not_presented_as_a_valid_preview():
    candidate, merit = _basket(2, unvalued=1)
    candidate["evidence"]["mining_basket_receipt"]["valued_tons"] += 1
    section = sheet._score_section(merit, candidate=candidate)
    assert all(kind != "table" or value.key != "mining_basket" for kind, value in section.blocks)


def test_sibling_price_keeps_its_own_date_and_unknown_provider():
    candidate, merit = _basket()
    option = candidate["evidence"]["mining_basket_receipt"]["rows"][0]["option"]
    option["sibling_price"] = {"station": "Sister", "seen_at": "2026-09-30T06:07:00+00:00"}
    section = sheet._score_section(merit, candidate=candidate)
    text = _text(section)
    assert "station sœur" in text and "Sister" in text and "2026-09-30" in text
    assert "Source inconnue" in text and "Certaines dates ou sources" in text


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("price", ["abc", [], None])
def test_invalid_price_is_unknown_and_cannot_crash_the_preview(language, price):
    candidate, merit = _basket()
    candidate["evidence"]["mining_basket_receipt"]["rows"][0]["option"]["sell_price"] = price
    section = sheet._score_section(merit, candidate=candidate, lang=i18n.lang(language), terms_code=language)
    table = next(value for kind, value in section.blocks if kind == "table" and value.key == "mining_basket")
    assert table.rows[0][2].startswith("? cr/t")


def test_complete_receipt_does_not_override_an_explicit_refusal():
    candidate, merit = _basket()
    section = sheet._score_section(merit, activities=[_mining(refused=True)], candidate=candidate)
    assert all(kind != "table" or value.key != "mining_basket" for kind, value in section.blocks)
    assert "17\u202f867 mérites/h" not in _text(section)


def test_partial_receipt_is_comparable_without_an_activity_marker():
    candidate, merit = _basket(2, unvalued=1)
    candidate.update(
        merit_score=merit, activity_scores=[_mining(rate=17_866.9)], chosen_activities=["sell_mined_resources"]
    )
    section = sheet._score_section(merit, activities=candidate["activity_scores"], candidate=candidate)
    text = _text(section)
    assert "estimation du minage indisponible" not in text and "17\u202f867 mérites/h" in text
    tooltip = present.destination_score_help(candidate, lang=i18n.lang("fr"), terms_code="fr")
    assert "estimation du minage indisponible" not in tooltip and "17\u202f867 mérites/h" in tooltip


def test_duplicate_mining_activities_do_not_guess_a_reference_rate():
    candidate, merit = _basket()
    activities = [_mining(rate=17_866.9), _mining(rate=17_866.9)]
    candidate.update(merit_score=merit, activity_scores=activities)
    section = sheet._score_section(merit, activities=activities, candidate=candidate)
    assert all(kind != "table" or block.key != "mining_basket" for kind, block in section.blocks)
    assert "estimation du minage indisponible" in _text(section)


def test_state_date_stays_distinct_from_price_observation_date():
    candidate, merit = _basket()
    option = candidate["evidence"]["mining_basket_receipt"]["rows"][0]["option"]
    option["state_price"] = {"state": "boom", "state_at": "2026-09-27T05:07:00+00:00"}
    text = _text(sheet._score_section(merit, candidate=candidate))
    assert "2026-10-01" in text and "État daté du 2026-09-27" in text


def test_english_preview_translates_all_qualifiers_and_partial_coverage():
    candidate, merit = _basket(5, unvalued=4)
    option = candidate["evidence"]["mining_basket_receipt"]["rows"][0]["option"]
    option["sibling_price"] = {"station": "Sister", "seen_at": "2026-09-30T06:07:00+00:00"}
    option["state_price"] = {"state": "boom", "state_at": "2026-09-27T05:07:00+00:00"}
    section = sheet._score_section(
        merit,
        candidate=candidate,
        activities=[_mining(refused=True, rate=17_866.9)],
        lang=i18n.lang("en", strict=True),
        terms_code="en",
    )
    text = _text(section)
    assert "Historical mix" in text and "Partial estimate" in text
    assert "Platinum" in text and "Partial display" not in text
    assert "Unvalued components count as zero" in text
    assert "sister station" in text and "State dated 2026-09-27" in text
    assert "⟦" not in text
