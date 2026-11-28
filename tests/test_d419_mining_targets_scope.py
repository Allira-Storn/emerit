"""Mining table scope follows the admitted owner without assigning it to rows."""

from copy import deepcopy

import pytest

from emerit import i18n, sheet
from emerit.app import present
from tests.test_candidates import RULES
from tests.test_d419_mining_basket_decision import MINING, OTHER, _activity, _valid_receipt
from tests.test_mining_targets_language import received


def _case(branch="historical"):
    candidate, evidence = received()
    candidate["system_address"] = 1
    candidate["activity_scores"] = [_activity(MINING, 0.0, decision_state="admitted"), _activity(OTHER, 80)]
    candidate["merit_score"]["merits_per_hour"] = 0.0
    evidence["mining_basket_receipt"] = _valid_receipt(branch)
    return candidate, evidence


def _section(candidate, evidence, language):
    return present._synthesis_targets_section(candidate, evidence, RULES, None, None, lang=i18n.lang(language))


@pytest.mark.parametrize("language", ["fr", "en"])
def test_historical_owner_is_explained_without_changing_independent_options(language):
    candidate, evidence = _case()
    before = deepcopy((candidate, evidence))
    section = _section(candidate, evidence, language)
    owner = section.blocks[0][1]
    assert ("historical mix" if language == "en" else "panier historique") in owner
    reserve = section.blocks[1][1]
    assert ("evaluated separately" if language == "en" else "évaluées séparément") in reserve
    table = next(value for kind, value in section.blocks if kind == "table")
    assert len(table.rows) == 4 and table.rows[0][4] in {"12,346", "12\u202f346"}
    assert (candidate, evidence) == before


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("branch", ["single_price", "ratio"])
def test_other_used_branch_does_not_claim_the_historical_mix(language, branch):
    candidate, evidence = _case(branch)
    section = _section(candidate, evidence, language)
    assert section.blocks[0][1].startswith("Merits/h are shown" if language == "en" else "Les mérites/h")
    assert all("Mining estimate for this assessment: historical mix" not in str(block) for _, block in section.blocks)
    assert all(
        "Estimation minière de l'évaluation : panier historique" not in str(block) for _, block in section.blocks
    )


@pytest.mark.parametrize("language", ["fr", "en"])
def test_score_value_and_its_origin_are_visible_beside_the_sale_options(language):
    candidate, evidence = _case()
    candidate["merit_score"]["merits_per_ton"] = {"value": 62.76, "source": "site", "detail": "Synthetic mix"}
    section = _section(candidate, evidence, language)
    notes = " ".join(str(value) for kind, value in section.blocks if kind == "note")
    assert ("62,76" if language == "fr" else "62.76") in notes
    assert "Synthetic mix" in notes
    assert ("Valeur retenue par le score" if language == "fr" else "Value used by the score") in notes


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize(
    "branch,fr,en",
    [("historical", "panier", "basket"), ("ratio", "ratio", "ratio"), ("single_price", "prix seul", "target price")],
)
def test_destination_row_names_the_estimate_source(language, branch, fr, en):
    candidate, evidence = _case(branch)
    candidate.update(evidence=evidence, best_activity=MINING, merits_per_hour_est=0.0, score_confidence="C")
    row = present.candidate_row(candidate, lang=i18n.lang(language))
    assert row[present.COLUMN_INDEX["score"]].endswith(fr if language == "fr" else en)


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("case", ["explicit_refusal", "partial", "invalid"])
def test_refused_or_incoherent_owner_masks_rates_and_their_sort_key(language, case):
    candidate, evidence = _case()
    options = evidence["ring_options"]["Opaque 2 A Ring"]["options"]
    options[:] = [
        {**options[0], "commodity": "tritium", "merits_per_ton": 20, "merits_per_hour": 9000, "rate_admitted": False},
        {**options[0], "commodity": "bromellite", "merits_per_ton": 50, "merits_per_hour": 100, "rate_admitted": False},
    ]
    evidence["ring_options"] = {"Opaque 2 A Ring": {"options": options}}
    if case == "explicit_refusal":
        candidate["activity_scores"][0]["decision_state"] = "unavailable"
    elif case == "partial":
        evidence["mining_basket_receipt"]["state"] = "partial"
    else:
        evidence["mining_basket_receipt"]["rows"] = []
    other = deepcopy(candidate["activity_scores"][1])
    section = _section(candidate, evidence, language)
    assert (
        "selected mining estimate unavailable" if language == "en" else "estimation du minage retenu indisponible"
    ) in str(section.blocks[0][1])
    table = next(value for kind, value in section.blocks if kind == "table")
    assert all(row[4] == "-" for row in table.rows)
    assert table.rows[0][0] == sheet.marked_term("commodity", "bromellite", language)
    assert candidate["activity_scores"][1] == other


@pytest.mark.parametrize("language", ["fr", "en"])
def test_legacy_and_empty_table_never_claim_a_historical_owner(language):
    candidate, evidence = _case()
    del evidence["mining_basket_receipt"]
    candidate["merit_score"]["merits_per_ton"] = 12
    section = _section(candidate, evidence, language)
    assert ("earlier calculation" if language == "en" else "calcul antérieur") in str(section.blocks[0][1])
    empty = _section(candidate, {}, language)
    assert len(empty.blocks) == 1 and empty.blocks[0][0] == "p"


@pytest.mark.parametrize("language", ["fr", "en"])
def test_independent_option_rate_is_shown_and_sorts_before_unranked_per_ton(language):
    candidate, evidence = _case()
    option = evidence["ring_options"]["Opaque 2 A Ring"]["options"][0]
    evidence["ring_options"] = {
        "Opaque 2 A Ring": {
            "options": [
                {
                    **option,
                    "commodity": "tritium",
                    "merits_per_ton": 80,
                    "merits_per_hour": 9000,
                    "rate_admitted": False,
                },
                {
                    **option,
                    "commodity": "bromellite",
                    "merits_per_ton": 2,
                    "merits_per_hour": 20,
                    "rate_admitted": True,
                },
            ]
        }
    }
    section = _section(candidate, evidence, language)
    table = next(value for kind, value in section.blocks if kind == "table")
    assert table.rows[0][0] == sheet.marked_term("commodity", "bromellite", language)
    assert table.rows[0][4] == "20"
    assert table.rows[1][0] == sheet.marked_term("commodity", "tritium", language)
    assert table.rows[1][4] == "-"
