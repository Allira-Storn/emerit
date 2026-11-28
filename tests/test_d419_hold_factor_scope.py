"""A hold factor is a calculation input, not a promise about selling a basket."""

from copy import deepcopy

import pytest

from emerit import i18n, score, sheet
from emerit.app import present
from tests.test_d419_mining_targets_scope import _case


@pytest.mark.parametrize("language", [None, "fr", "en"])
@pytest.mark.parametrize("demand", [None, 0, 1, 3000])
@pytest.mark.parametrize("share,expected", [(0.0, "0%"), (0.531, "53%"), (1.0, "100%"), (1.5, "100%")])
def test_reference_hold_description_does_not_infer_a_sale_or_demand(language, demand, share, expected):
    data = {"capacity": 214, "demand": demand, "demand_share": share}
    before = deepcopy(data)
    lang = i18n.lang(language) if language else None
    text = score.hold_text(data, lang=lang)
    if language == "en":
        assert text == f"hold: reference parameters for the calculation: capacity used 214 t; share used {expected}."
    else:
        if language == "fr":
            expected = expected.replace("%", " %")
        assert text == f"soute : Paramètres de référence du calcul : capacité retenue 214 t ; part retenue {expected}."
    assert data == before


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("case", ["complete", "legacy", "partial", "explicit_refusal"])
def test_sheet_and_tooltip_keep_factor_scope_without_affecting_other_activity(language, case):
    candidate, evidence = _case()
    candidate["merit_score"].update(capacity=214, demand=0, demand_share=1.0)
    if case == "legacy":
        del evidence["mining_basket_receipt"]
    elif case == "partial":
        evidence["mining_basket_receipt"]["state"] = "partial"
    elif case == "explicit_refusal":
        candidate["activity_scores"][0]["decision_state"] = "unavailable"
    before = deepcopy(candidate)
    lang = i18n.lang(language)
    section = sheet._score_section(
        candidate["merit_score"], activities=candidate["activity_scores"], candidate=candidate, lang=lang
    )
    tooltip = present.destination_score_help(candidate, lang=lang, terms_code=language)
    text = sheet.render_text(sheet.Document("Synthetic", "", [], [section]))
    expected = (
        "capacity used 214 t; share used 100%" if language == "en" else ("capacité retenue 214 t ; part retenue 100 %")
    )
    assert expected in text and expected in tooltip
    assert "vend entière ici" not in text + tooltip and "sells here at the displayed price" not in text + tooltip
    assert candidate == before


def test_unknown_capacity_or_share_stays_unknown():
    assert score.hold_text({"capacity": None, "demand_share": 1}) is None
    assert score.hold_text({"capacity": 214, "demand_share": None}) is None
