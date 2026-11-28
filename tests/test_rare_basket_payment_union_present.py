# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Display the bounded canonical payment total without allocating historical earnings."""

from copy import deepcopy

import pytest

from emerit import i18n
from emerit import local_activity_present as present
from tests.test_rare_basket_history_present import history, text


def packet(**changes):
    local = history(1)
    basket = local[0]["basket_observations"]["baskets"][0]
    basket["payment_union"] = {
        "version": 1,
        "basis": "canonical_pairing",
        "scope": "retained_basket_sales",
        "sale_event_ids": [15, 17],
        "payment_event_ids": [16, 18],
        "complete": True,
        "merits": 300,
        "known_merits": 300,
        "branch_exclusive": False,
        "external_status": "not_established",
        "limitations": ["payment_branch_not_exclusive"],
        **changes,
    }
    return local


@pytest.mark.parametrize("language", ["fr", "en"])
def test_complete_reference_total_keeps_its_scope_and_never_becomes_an_hourly_rate(language):
    before_language = i18n.current()
    try:
        i18n.install(language)
        local = packet()
        before = deepcopy(local)
        projection = present.basket_projection(local, basket_details=True)
        words = text(projection)
        if language == "fr":
            assert "Total des paiements rapprochés des ventes retenues : 300 mérites." in words
            assert "Complet uniquement pour les références de paiement des ventes retenues." in words
            assert "origine exclusivement rare non prouvée" in words
            assert "Cadence horaire inconnue." in words
            assert "Sous-total associé connu" not in words
            assert "Certains paiements restent inconnus ; le total est incomplet." not in words
            assert "Le total attribuable exclusivement aux ventes de marchandises rares reste inconnu." in words
        else:
            assert "Total from payments paired to retained sales: 300 merits." in words
            assert "Complete only for the payment references of retained sales." in words
            assert "exclusively" in words
            assert "Hourly rate unknown." in words
            assert "The total attributable exclusively to rare-goods sales remains unknown." in words
        assert local == before
        assert projection["proof_line_count"] > 0
    finally:
        i18n.install(before_language)


@pytest.mark.parametrize("known", [None, 0, 130])
def test_incomplete_union_keeps_unknown_zero_and_known_subtotals_distinct(known):
    local = packet(
        complete=False,
        merits=None,
        known_merits=known,
        limitations=["payment_branch_not_exclusive", "concurrent_source_present"],
    )
    words = text(present.basket_projection(local))
    assert "Total des paiements rapprochés des ventes retenues : inconnu." in words
    assert "total incomplet" in words
    assert "Une autre activité peut expliquer le paiement" in words
    assert "un lien extérieur au panier n'est pas établi" in words
    assert "aussi liée à une vente extérieure" not in words
    assert ("Sous-total inconnu" if known is None else f"Sous-total connu : {known} mérites") in words
    assert "Complet uniquement" not in words


def test_external_reference_uses_the_exact_reference_reason_without_claiming_a_rate():
    local = packet(
        complete=False,
        merits=None,
        known_merits=200,
        external_status="known_external",
        limitations=["payment_branch_not_exclusive", "payment_external_reference"],
    )
    words = text(present.basket_projection(local))
    assert "Une référence de paiement est aussi liée à une vente extérieure au panier." in words
    assert "Sous-total connu : 200 mérites" in words
    assert "un lien extérieur au panier n'est pas établi" not in words


@pytest.mark.parametrize(
    "changes",
    [
        {"version": True},
        {"basis": "proximity"},
        {"scope": "whole_trip"},
        {"complete": "yes"},
        {"branch_exclusive": True},
        {"merits": True},
        {"merits": 300.0},
        {"merits": 999},
        {"known_merits": -1},
        {"external_status": {}},
        {"external_status": "known_external"},
        {"sale_event_ids": [15, 15]},
        {"payment_event_ids": [True]},
        {"payment_event_ids": []},
        {"limitations": ["concurrent_source_present"]},
        {"complete": False},
    ],
)
def test_malformed_or_conflicting_union_does_not_fall_back_to_a_numeric_total(changes):
    words = text(present.basket_projection(packet(**changes)))
    assert "Total des paiements rapprochés des ventes retenues : inconnu." in words
    assert "Données incomplètes" in words
    assert "ventes retenues : 300 mérites" not in words
    assert "Sous-total associé connu" not in words


def test_provenance_omission_keeps_a_received_subtotal_but_no_complete_claim():
    words = text(
        present.basket_projection(
            packet(
                complete=False,
                merits=None,
                sale_event_ids=[],
                payment_event_ids=[],
                limitations=["payment_branch_not_exclusive", "union_provenance_limit"],
            )
        )
    )
    assert "Sous-total connu : 300 mérites" in words
    assert "La limite de preuves empêche de vérifier le total des paiements." in words
    assert "Complet uniquement" not in words


def test_absent_union_retains_the_entire_parent_projection():
    local = history(1)
    before = deepcopy(local)
    words = text(present.basket_projection(local))
    assert "Sous-total associé connu" in words
    assert "Total des paiements rapprochés" not in words
    assert local == before
