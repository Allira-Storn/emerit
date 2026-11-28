# SPDX-License-Identifier: GPL-3.0-or-later
"""Three-family coverage preserves independent facts and the global pair budget."""

import re
from copy import deepcopy

import pytest

from emerit import i18n
from emerit import rare_circuit_present as present
from tests.test_rare_basket_coverage import coverage as parent_coverage


@pytest.fixture(autouse=True)
def french():
    i18n.install("fr")
    yield
    i18n.install("fr")


def coverage():
    """Use deliberately different received populations rather than derived counts."""
    return {
        "coverage": {"origins": 11, "buyers": 17, "proposal_count": 3},
        "basket_coverage": {
            "scope": "received_local_pairs",
            "pair_attempt_count": 6,
            "basket_candidate_count": 2,
            "basket_retained_count": 1,
            "basket_truncated_count": 1,
            "combined_candidate_count": 7,
            "combined_retained_count": 3,
            "assembly_reason_counts": {"basket_budget_exceeded": 1},
        },
        "tour_coverage": {
            "scope": "received_local_two_origin_pairs",
            "pair_limit": 32,
            "pair_count": 4,
            "pair_attempt_count": 3,
            "pair_unexamined_count": 1,
            "tour_candidate_count": 2,
            "tour_retained_count": 1,
            "tour_truncated_count": 1,
            "same_port_candidate_count": 2,
            "same_port_retained_count": 1,
            "combined_candidate_count": 7,
            "combined_retained_count": 3,
            "assembly_reason_counts": {"tour_budget_exceeded": 1},
        },
    }


def test_one_global_summary_counts_three_populations_but_not_two_orders_as_two_baskets():
    packet = coverage()
    before = deepcopy(packet)
    lines = present.coverage_lines(packet, returned=3)
    assert (
        "3 propositions individuelles calculées · 2 paniers à un port d'achat calculés · 2 paniers à deux ports d'achat calculés · 7 propositions au total avant sélection"
        in lines
    )
    assert (
        "3 propositions consultables · 1 panier à un port d'achat retenu · 1 panier à deux ports d'achat retenu"
        in lines
    )
    assert "1 panier à deux ports d'achat hors sélection" in lines
    assert "1 panier à un port d'achat hors sélection" in lines
    assert "Limite de recherche locale : 32 paires de ports d'achat." in lines
    assert "4 paires de ports d'achat dans les relevés" in lines
    assert "3 paires de ports d'achat examinées" in lines
    assert "1 paire de ports d'achat non examinée" in lines
    assert (
        "Panier à deux ports d'achat non constitué : Lots connus au-delà du budget commun · 1 paire concernée." in lines
    )
    assert "Panier à un port d'achat non constitué : Lots connus au-delà du budget commun · 1 paire concernée." in lines
    assert not any("2 paniers calculés" in line or line.startswith("Propositions calculées :") for line in lines)
    assert "Données incomplètes" not in lines and packet == before


@pytest.mark.parametrize("group", [None, False, [], {}, {"scope": "global"}])
def test_invalid_present_tour_group_never_reuses_the_old_two_family_summary(group):
    packet = coverage()
    packet["tour_coverage"] = group
    lines = present.coverage_lines(packet, returned=3)
    assert "Données incomplètes" in lines
    assert not any("calculé" in line or "consultable" in line for line in lines)
    assert any("11" in line and "17" in line for line in lines)


@pytest.mark.parametrize("value", [None, True, False, -1, 1.5, "2"])
@pytest.mark.parametrize("key", ["tour_candidate_count", "combined_candidate_count"])
def test_invalid_candidate_fact_omits_only_candidate_block_without_a_false_zero(monkeypatch, key, value):
    packet = coverage()
    packet["tour_coverage"][key] = value
    original = present.ntr
    seen = []

    def plural(singular, plural, count):
        assert type(count) is int and count >= 0
        seen.append((singular, count))
        return original(singular, plural, count)

    monkeypatch.setattr(present, "ntr", plural)
    lines = present.coverage_lines(packet, returned=3)
    assert "Données incomplètes" in lines
    assert not any("calculé" in line for line in lines)
    assert any("3 propositions consultables" in line for line in lines)
    assert not any("calculé" in singular for singular, _count in seen)
    assert "1 paire de ports d'achat non examinée" in lines


def test_missing_same_port_group_is_legitimate_and_never_invents_its_truncation():
    packet = coverage()
    del packet["basket_coverage"]
    lines = present.coverage_lines(packet, returned=3)
    assert "Données incomplètes" not in lines
    assert not any("un port d'achat hors sélection" in line for line in lines)
    assert any("2 paniers à un port d'achat calculés" in line for line in lines)


@pytest.mark.parametrize("value", [None, True, -1])
def test_invalid_same_port_truncation_cannot_be_subtracted_from_candidate_and_retained(value):
    packet = coverage()
    packet["basket_coverage"]["basket_truncated_count"] = value
    lines = present.coverage_lines(packet, returned=3)
    assert "Données incomplètes" in lines
    assert not any("un port d'achat hors sélection" in line for line in lines)
    assert "1 panier à deux ports d'achat hors sélection" in lines


def test_conflicting_global_counts_omit_both_global_numeric_blocks():
    packet = coverage()
    packet["basket_coverage"]["combined_candidate_count"] = 99
    lines = present.coverage_lines(packet, returned=3)
    assert "Données incomplètes" in lines
    assert not any("calculé" in line or "consultable" in line for line in lines)
    assert "1 paire de ports d'achat non examinée" in lines


@pytest.mark.parametrize("bad", [{"internal_marker": 1}, {"tour_budget_exceeded": True}, {"tour_budget_exceeded": 0}])
def test_invalid_reason_is_never_displayed_or_reinterpreted_as_omitted_stock(bad):
    packet = coverage()
    packet["tour_coverage"]["assembly_reason_counts"] = bad
    lines = present.coverage_lines(packet, returned=3)
    assert "Données incomplètes" in lines
    assert not any("internal_marker" in line or "Panier à deux ports d'achat non constitué" in line for line in lines)
    assert "1 paire de ports d'achat non examinée" in lines


def test_zero_candidate_and_retained_populations_keep_real_plural_arguments(monkeypatch):
    packet = coverage()
    packet["coverage"]["proposal_count"] = 0
    for group in (packet["basket_coverage"], packet["tour_coverage"]):
        for key in group:
            if key.endswith("_count"):
                group[key] = 0
        group["assembly_reason_counts"] = {}
    original = present.ntr
    received = []

    def plural(singular, plural, count):
        received.append(count)
        return original(singular, plural, count)

    monkeypatch.setattr(present, "ntr", plural)
    lines = present.coverage_lines(packet, returned=0)
    assert "Données incomplètes" not in lines
    assert received.count(32) == 1 and all(value == 0 for value in received if value != 32)
    assert not any("non constitué" in line for line in lines)


def test_tour_group_absent_keeps_the_exact_parent_coverage_branch():
    packet = parent_coverage()
    assert present.coverage_lines(packet, returned=2) == (
        "Recherche limitée aux relevés locaux reçus ; aucune absence à l'échelle de la galaxie n'est établie.",
        "Lignes de cotes d'achat : 7 · lignes de cotes de vente : 11 ; pas des ports uniques.",
        "Offres d'origine : stock nul 0 · stock inconnu inconnu.",
        "3 paires locales examinées pour un panier",
        "1 proposition individuelle calculée · 2 paniers calculés · 3 propositions au total avant sélection",
        "2 propositions consultables · 1 panier retenu · 1 panier hors sélection",
        "Panier non constitué : Lots connus au-delà du budget commun · 1 paire concernée.",
    )


@pytest.mark.parametrize("contradiction", ["pairs", "quota", "population", "assembly"])
def test_contradictory_received_equations_omit_only_dependent_blocks(contradiction):
    packet = coverage()
    tour = packet["tour_coverage"]
    if contradiction == "pairs":
        tour["pair_count"] = 9
    elif contradiction == "quota":
        tour.update(pair_count=36, pair_attempt_count=33, pair_unexamined_count=3)
        tour["assembly_reason_counts"] = {"tour_budget_exceeded": 31}
    elif contradiction == "population":
        tour["tour_truncated_count"] = 5
    else:
        tour["assembly_reason_counts"] = {}
    before = deepcopy(packet)
    lines = present.coverage_lines(packet, returned=3)
    assert lines.count("Données incomplètes") == 1 and packet == before
    assert "1 panier à un port d'achat hors sélection" in lines
    assert any("Panier à un port d'achat non constitué" in line for line in lines)
    if contradiction == "population":
        assert not any(
            "calculé" in line or "consultable" in line or "deux ports d'achat hors sélection" in line for line in lines
        )
        assert "3 paires de ports d'achat examinées" in lines
    else:
        assert any("propositions individuelles calculées" in line for line in lines)
        assert any("propositions consultables" in line for line in lines)
        assert "1 panier à deux ports d'achat hors sélection" in lines
        assert not any(
            re.match(r"(?:Limite de recherche locale : |\d+ paires? de ports d'achat )", line) for line in lines
        )
    if contradiction == "assembly":
        assert not any("deux ports d'achat non constitué" in line for line in lines)
    else:
        assert any("deux ports d'achat non constitué" in line for line in lines)


@pytest.mark.parametrize("field", ["pair_limit", "pair_count", "pair_attempt_count", "pair_unexamined_count"])
def test_missing_pair_operand_does_not_invent_an_equation_or_hide_known_independent_facts(field):
    packet = coverage()
    packet["tour_coverage"][field] = None
    lines = present.coverage_lines(packet, returned=3)
    assert lines.count("Données incomplètes") == 1
    assert any("propositions individuelles calculées" in line for line in lines)
    assert any("propositions consultables" in line for line in lines)
    assert (
        sum(bool(re.match(r"(?:Limite de recherche locale : |\d+ paires? de ports d'achat )", line)) for line in lines)
        == 3
    )
    assert any("deux ports d'achat non constitué" in line for line in lines)


@pytest.mark.parametrize(
    "missing,changes",
    [
        ("pair_limit", {"pair_count": 9}),
        ("pair_unexamined_count", {"pair_attempt_count": 33, "assembly_reason_counts": {"tour_budget_exceeded": 31}}),
    ],
)
def test_unrelated_missing_operand_does_not_mask_a_proven_pair_contradiction(missing, changes):
    packet = coverage()
    packet["tour_coverage"].update(changes)
    packet["tour_coverage"][missing] = None
    lines = present.coverage_lines(packet, returned=3)
    assert lines.count("Données incomplètes") == 1
    assert not any(re.match(r"(?:Limite de recherche locale : |\d+ paires? de ports d'achat )", line) for line in lines)
    assert any("propositions consultables" in line for line in lines)
