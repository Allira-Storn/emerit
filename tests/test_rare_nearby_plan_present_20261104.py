# SPDX-License-Identifier: GPL-3.0-or-later
"""Present the actually received local-search provenance without inventing an offer."""

import pytest

from emerit import i18n, rare_circuit_present


@pytest.fixture(autouse=True)
def language():
    previous = i18n.capture_interface()
    try:
        i18n.install("fr")
        yield
    finally:
        i18n.restore_interface(previous)


def plan(status, reason):
    return {
        "coverage": {"complete": False},
        "nearby_extension": {
            "status": status,
            "reason": reason,
            "center_name": "Synthetic Center",
            "radius": 200.0,
            "searched_at": "2026-09-14T20:00:00Z",
        },
    }


@pytest.mark.parametrize(
    ("status", "reason", "expected"),
    [
        ("added", "added", "Le calcul propose une boucle simple supplémentaire"),
        ("skipped", "proposal_limit", "Cinq propositions sont déjà retenues"),
        ("skipped", "proof_budget", "La limite de lecture des preuves"),
        ("skipped", "stock_zero", "Piste supplémentaire écartée : stock nul"),
        ("skipped", "origin_quote_unavailable", "Aucune boucle supplémentaire n'a été retenue"),
    ],
)
def test_local_search_date_center_radius_and_outcome_are_separate(status, reason, expected):
    lines = rare_circuit_present.coverage_lines(plan(status, reason), returned=1)
    text = " ".join(lines)
    assert "Synthetic Center" in text and "200" in text and "20:00:00 UTC" in text
    assert expected in text


def test_old_packets_do_not_gain_search_provenance():
    lines = rare_circuit_present.coverage_lines({"coverage": {}}, returned=0)
    assert all("Recherche locale du" not in line for line in lines)


def test_incompatible_search_is_not_presented_as_used():
    text = " ".join(rare_circuit_present.coverage_lines(plan("skipped", "source_mismatch"), returned=0))
    assert "non utilisée pour ce calcul" in text
    assert "examinée pour compléter ce calcul" not in text


def test_added_loop_keeps_ordinary_counts_and_buyer_limit_distinct():
    data = plan("added", "added")
    data["coverage"]["proposal_count"] = 0
    data["nearby_extension"].update(
        inherited_retained_count=0,
        additional_simple_count=1,
        visible_proposal_count=1,
        buyer_coverage_partial=True,
    )
    text = " ".join(rare_circuit_present.coverage_lines(data, returned=1))
    assert "Propositions consultables au total : 1, dont une issue" in text
    assert "Pour le calcul ordinaire :" in text
    assert "Propositions calculées : 0 · propositions consultables : 0." in text
    assert "tous les acheteurs potentiels soient examinés" in text


def test_english_preserves_search_use_and_separate_totals():
    i18n.install("en")
    data = plan("added", "added")
    data["coverage"]["proposal_count"] = 0
    data["nearby_extension"].update(inherited_retained_count=0, additional_simple_count=1, visible_proposal_count=1)
    text = " ".join(rare_circuit_present.coverage_lines(data, returned=1))
    assert "Its results were considered for this calculation." in text
    assert "Total proposals available: 1, including one from the local search." in text
    assert "For the standard calculation:" in text
    assert "Proposals calculated: 0" in text
    ignored = " ".join(rare_circuit_present.coverage_lines(plan("skipped", "source_mismatch"), returned=0))
    assert "Its results were not used for this calculation." in ignored
