# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Event-based mining explanations do not claim distinct physical asteroids."""

import pytest

from emerit import i18n
from emerit.app import present
from emerit.rules import load_rules
from tests.test_destination_tooltip_language import NOW, explanation_row


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "-"),
        (0.0, "0%"),
        (1e-300, "< 0,1 %"),
        (0.00099, "< 0,1 %"),
        (0.001, "0,1 %"),
        (0.005, "0,5 %"),
        (0.01, "1%"),
    ],
)
def test_cell_percentage_preserves_zero_and_small_positive(value, expected):
    assert present.fmt_share(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"), [(None, "-"), (0.0, "0%"), (1e-300, "< 0.1%"), (0.001, "0.1%"), (0.005, "0.5%")]
)
def test_english_cell_uses_the_captured_context(value, expected):
    previous = i18n.current()
    try:
        i18n.install("fr")
        assert present.fmt_share(value, lang=i18n.lang("en", strict=True)) == expected
    finally:
        i18n.install(previous)


@pytest.mark.parametrize("method", ["laser", "core"])
@pytest.mark.parametrize("value", [0.0, 1e-300, 0.001, 0.25])
def test_unadmitted_ranking_measurement_is_not_presented(method, value):
    row = explanation_row(best_share=value, best_method=method, prospected=20)
    text = present.candidate_tooltips(row, load_rules(), NOW, lang=i18n.lang("fr"))[present.COLUMN_INDEX["share"]]
    assert "Part mesurée indisponible : les relevés restent à confirmer." in text
    assert "20 prospections" not in text
    assert present.fmt_part(row) == ("◉" if method == "core" else "~3%")


@pytest.mark.parametrize("hotspot", [False, True])
def test_prior_is_distinct_and_does_not_round_positive_to_zero(hotspot):
    row = explanation_row(best_share=None, best_prior=1e-300, best_hotspot=hotspot)
    text = present.candidate_tooltips(row, load_rules(), NOW, lang=i18n.lang("fr"))[present.COLUMN_INDEX["share"]]
    assert "Estimation de présence enregistrée" in text and "< 0,1 %" in text
    assert "Référence de prospection" not in text
    row["evidence"]["mining_quote"] = {
        "station": row["best_station"],
        "commodity": row["best_commodity"],
        "prior_measured_at": "2026-08-05",
    }
    fresh = present.candidate_tooltips(row, load_rules(), NOW, lang=i18n.lang("fr"))[present.COLUMN_INDEX["share"]]
    assert "Présence estimée au laser" in fresh and "Référence de prospection" in fresh and "< 0,1 %" in fresh
    assert present.fmt_part(row) == "~< 0,1 %"


def test_measured_res_proof_names_positive_prospecting_events():
    proof = present.proof_text({"proof": "mesuré", "hits": 2, "asteroids": 3, "ratio": 4.0})
    assert (
        proof
        == "mesuré par toi : 2/3 prospections avec une proportion positive après ton drop, 4.0 fois l'a priori de la table"
    )


def test_stored_measured_overlaps_are_hidden_and_notes_and_lists_survive():
    row = explanation_row()
    assert [item["proof"] for item in present._overlaps(row)] == ["note", "liste"]
    assert "noté" in present.overlap_text(row) and "mesuré" not in present.overlap_text(row)
