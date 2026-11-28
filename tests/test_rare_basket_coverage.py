# SPDX-License-Identifier: GPL-3.0-or-later
"""Basket coverage distinguishes received populations and incomplete numeric blocks."""

from copy import deepcopy

import pytest

from emerit import i18n
from emerit import rare_circuit_present as present


@pytest.fixture(autouse=True)
def french():
    i18n.install("fr")
    yield
    i18n.install("fr")


def coverage():
    return {
        "coverage": {"origins": 7, "buyers": 11, "proposal_count": 1, "stock_zero_count": 0},
        "basket_coverage": {
            "scope": "received_local_pairs",
            "pair_attempt_count": 3,
            "basket_candidate_count": 2,
            "combined_candidate_count": 3,
            "combined_retained_count": 2,
            "basket_retained_count": 1,
            "basket_truncated_count": 1,
            "assembly_reason_counts": {"basket_budget_exceeded": 1},
        },
    }


def test_absent_basket_group_keeps_exact_legacy_coverage():
    packet = coverage()
    del packet["basket_coverage"]
    before = deepcopy(packet)
    assert present.coverage_lines(packet, returned=1) == (
        "Recherche limitée aux relevés locaux reçus ; aucune absence à l'échelle de la galaxie n'est établie.",
        "Lignes de cotes d'achat : 7 · lignes de cotes de vente : 11 ; pas des ports uniques.",
        "Offres d'origine : stock nul 0 · stock inconnu inconnu.",
        "Propositions calculées : 1 · propositions consultables : 1.",
    )
    assert packet == before


def test_received_independent_counts_never_mix_singles_and_combined_retained():
    packet = coverage()
    before = deepcopy(packet)
    lines = present.coverage_lines(packet, returned=5)
    assert "3 paires locales examinées pour un panier" in lines
    assert "1 proposition individuelle calculée · 2 paniers calculés · 3 propositions au total avant sélection" in lines
    assert "2 propositions consultables · 1 panier retenu · 1 panier hors sélection" in lines
    assert "Panier non constitué : Lots connus au-delà du budget commun · 1 paire concernée." in lines
    assert not any(line.startswith("Propositions calculées :") for line in lines)
    assert packet == before


@pytest.mark.parametrize("value", [None, True, False, -1, 1.5, "2"])
@pytest.mark.parametrize("key", ["basket_candidate_count", "combined_candidate_count"])
def test_invalid_calculated_counter_omits_only_calculated_block_without_false_plural(monkeypatch, key, value):
    packet = coverage()
    packet["basket_coverage"][key] = value
    original = present.ntr
    received = []

    def plural(singular, plural, count):
        assert type(count) is int and count >= 0
        received.append(count)
        return original(singular, plural, count)

    monkeypatch.setattr(present, "ntr", plural)
    lines = present.coverage_lines(packet, returned=5)
    assert "Données incomplètes" in lines
    assert not any("calculé" in line or line.startswith("Propositions calculées") for line in lines)
    assert "2 propositions consultables · 1 panier retenu · 1 panier hors sélection" in lines
    assert "3 paires locales examinées pour un panier" in lines
    assert received == [3, 2, 1, 1, 1]


def test_missing_retained_counter_preserves_other_blocks_and_qualifies_incomplete():
    packet = coverage()
    del packet["basket_coverage"]["combined_retained_count"]
    lines = present.coverage_lines(packet, returned=5)
    assert "Données incomplètes" in lines
    assert "1 proposition individuelle calculée · 2 paniers calculés · 3 propositions au total avant sélection" in lines
    assert not any("consultable" in line or "retenu" in line or "hors sélection" in line for line in lines)
    assert not any(line.startswith("Propositions calculées :") for line in lines)


@pytest.mark.parametrize("group", [None, [], {}, {"scope": "worldwide"}])
def test_malformed_present_group_cannot_fall_back_to_legacy_mixed_population(group):
    packet = coverage()
    packet["basket_coverage"] = group
    lines = present.coverage_lines(packet, returned=5)
    assert "Données incomplètes" in lines
    assert any("Lignes de cotes d'achat : 7" in line for line in lines)
    assert not any("calculé" in line or "consultable" in line for line in lines)


def test_real_zero_counts_keep_real_plural_arguments_and_no_false_assembly_refusal(monkeypatch):
    packet = coverage()
    packet["coverage"]["proposal_count"] = 0
    for key in packet["basket_coverage"]:
        if key.endswith("_count"):
            packet["basket_coverage"][key] = 0
    packet["basket_coverage"]["assembly_reason_counts"] = {}
    original = present.ntr
    received = []

    def plural(singular, plural, count):
        received.append(count)
        return original(singular, plural, count)

    monkeypatch.setattr(present, "ntr", plural)
    lines = present.coverage_lines(packet, returned=0)
    assert received == [0] * 7
    assert "Données incomplètes" not in lines
    assert not any("non constitué" in line for line in lines)


@pytest.mark.parametrize("reasons", [{"unknown_internal_cause": 1}, {"basket_budget_exceeded": None}])
def test_unknown_or_invalid_reason_does_not_leak_a_key_or_make_a_partial_basket(reasons):
    packet = coverage()
    packet["basket_coverage"]["assembly_reason_counts"] = reasons
    lines = present.coverage_lines(packet, returned=2)
    assert "Données incomplètes" in lines
    assert not any("unknown_internal_cause" in line or "non constitué" in line for line in lines)
    assert any("proposition individuelle calculée" in line for line in lines)


@pytest.mark.parametrize(
    "packet,expected",
    [
        ({"circuit": {}}, "circuit"),
        ({"basket": {}}, "basket"),
        ({"circuit": {}, "basket": {}}, None),
        ({"circuit": None, "basket": {}}, None),
        ({"commodity": "basket"}, None),
        ({"basket": []}, None),
    ],
)
def test_dispatch_requires_one_explicit_mapping_without_guessing(packet, expected):
    received = present.proposal_payload(packet)
    assert (received[0] if received else None) == expected
    if received:
        assert received[1] is packet[expected]
    else:
        with pytest.raises(ValueError, match="Exactly one"):
            present.present(packet)


def test_compiled_english_coverage_uses_each_independent_actual_count():
    i18n.install("en")
    lines = present.coverage_lines(coverage(), returned=5)
    assert "3 local port pairs examined for baskets" in lines
    assert (
        "1 single-commodity proposal calculated · 2 baskets calculated · 3 proposals in total before selection" in lines
    )
    assert "2 proposals available to view · 1 basket retained · 1 basket not selected" in lines
    assert "Basket could not be formed: Known purchase quantities exceed shared budget · 1 affected pair." in lines


@pytest.mark.parametrize("count", [0, 1, 2])
def test_compiled_english_count_fragment_has_real_zero_one_two_agreement(count):
    i18n.install("en")
    packet = coverage()
    packet["basket_coverage"]["basket_truncated_count"] = count
    lines = present.coverage_lines(packet, returned=2)
    word = "basket" if count == 1 else "baskets"
    assert any(f"{count} {word} not selected" in line for line in lines)
