# SPDX-License-Identifier: GPL-3.0-or-later
"""Historical baskets use real local derivation without acquiring a projected merit rate."""

from copy import deepcopy

import pytest

from emerit import local_activity_present as present
from emerit import sheet
from tests.test_local_activities_here import facts
from tests.test_rare_observed_baskets import derive, received, stamp


def history(cycles=2, *, partial=False):
    data = received(cycles)
    if partial:
        data = ([row for row in data[0] if row["timestamp"] <= stamp(211)], data[1][:1], data[2])
    local = facts()
    local[0] = derive(data)
    local[0]["activity_key"] = "sell_rare_goods"
    return local


def text(projection):
    return sheet.render_text(sheet.Document("", "", [], [projection["section"]]))


def test_additive_section_preserves_the_entire_legacy_document_and_input():
    local = history()
    before = deepcopy(local)
    legacy = deepcopy(local)
    legacy[0].pop("basket_observations")
    old = present.details(legacy)
    sections = present.details(local)
    assert sections[:-1] == old
    assert sections[-1].key == present.BASKET_DETAIL_KEY
    assert local == before
    assert present.basket_projection(legacy) == {
        "section": None,
        "options": (),
        "selected_id": None,
        "basket_count": None,
        "proof_line_count": None,
        "details_open": False,
        "selection_message": "",
    }


def test_only_the_selected_baskets_proofs_are_formatted(monkeypatch):
    local = history(4)
    calls = []
    real = present._basket_proofs

    def recorded(group, basket):
        calls.append(basket["basket_id"])
        return real(group, basket)

    monkeypatch.setattr(present, "_basket_proofs", recorded)
    result = present.basket_projection(local)
    assert len(result["options"]) == result["basket_count"] == 4
    assert calls == [result["selected_id"]]
    assert "Achat : journal" not in text(result)
    opened = present.basket_projection(local, basket_id=result["selected_id"], basket_details=True)
    assert opened["proof_line_count"] == result["proof_line_count"] > 0
    proofs = real(
        local[0]["basket_observations"],
        next(
            basket
            for basket in local[0]["basket_observations"]["baskets"]
            if basket["basket_id"] == result["selected_id"]
        ),
    )
    assert result["proof_line_count"] == sum(kind in {"p", "note"} for kind, _value in proofs)
    assert "Achat : journal" in text(opened)


def test_partial_quantities_are_known_not_a_false_inventory_error():
    result = present.basket_projection(history(1, partial=True), basket_details=True)
    value = text(result)
    assert "reliquat 26 t" in value
    assert "Les ventes reçues ne couvrent pas toutes les quantités achetées." in value
    assert "ce n'est pas la soute actuelle" in value
    assert "ne correspond pas" not in value and "dépasse le reliquat" not in value
    assert "total inconnu" in value and "cadence horaire inconnue" in value


def test_fraction_rarity_and_payment_dates_remain_separate_and_total_unknown():
    local = history(1)
    group = local[0]["basket_observations"]
    group["payments"][0]["payment_at"] = None
    group["baskets"][0]["lines"][0]["sale_parts"][1]["rarity"]["value"] = False
    result = present.basket_projection(local, basket_details=True)
    value = text(result)
    assert "Rareté du relevé : oui" in value and "Rareté du relevé : non" in value
    assert "date inconnue · montant corrigé reçu" in value
    assert "sous-total" in value.casefold() and "origine exclusivement rare non prouvée" in value
    assert "total inconnu" in value and "30 mérites" in value


@pytest.mark.parametrize("count", [None, True, -1, "2", 99])
def test_bad_counts_never_become_zero_or_an_active_selector(count):
    local = history()
    local[0]["basket_observations"]["coverage"]["basket_count"] = count
    result = present.basket_projection(local)
    assert result["basket_count"] is None and result["selected_id"] is None
    assert result["options"] == () and not result["details_open"]
    assert "Données incomplètes" in text(result)


@pytest.mark.parametrize(
    "baskets,count",
    [
        (None, 0),
        (True, 0),
        ({}, 0),
        ("invalid", 0),
        ([None, True, "invalid", 7], 0),
        ([{"basket_id": "retained"}, None], 1),
    ],
)
def test_malformed_basket_containers_and_members_remain_unknown(baskets, count):
    local = [
        {
            "activity_key": "sell_rare_goods",
            "basket_observations": {
                "baskets": baskets,
                "coverage": {"basket_count": count},
            },
        }
    ]
    result = present.basket_projection(local, basket_details=True)
    assert result["basket_count"] is None and result["selected_id"] is None
    assert result["options"] == () and result["proof_line_count"] is None and not result["details_open"]
    assert "Données incomplètes" in text(result)
    assert "Aucun panier disponible" not in text(result)


@pytest.mark.parametrize("baskets", [[], ()])
def test_valid_empty_basket_collections_preserve_the_received_exact_zero(baskets):
    local = [
        {
            "activity_key": "sell_rare_goods",
            "basket_observations": {
                "baskets": baskets,
                "coverage": {"basket_count": 0},
            },
        }
    ]
    result = present.basket_projection(local, basket_details=True)
    assert type(result["basket_count"]) is int and result["basket_count"] == 0
    assert result["options"] == () and result["selected_id"] is None
    assert result["proof_line_count"] is None and not result["details_open"]
    assert "Aucun panier disponible" in text(result) and "Données incomplètes" not in text(result)


def test_duplicate_ids_and_missing_group_do_not_revive_a_previous_selection():
    local = history()
    first = present.basket_projection(local)["selected_id"]
    baskets = local[0]["basket_observations"]["baskets"]
    baskets[0]["basket_id"] = baskets[1]["basket_id"]
    assert present.basket_projection(local, basket_id=first)["selected_id"] is None
    local[0]["basket_observations"] = None
    assert present.basket_projection(local, basket_id=first)["basket_count"] is None


def test_unknown_and_equal_dates_are_qualified_without_event_id_ordering():
    local = history()
    baskets = local[0]["basket_observations"]["baskets"]
    baskets[0]["last_sale_at"] = baskets[1]["last_sale_at"]
    result = present.basket_projection(local)
    assert result["selected_id"] == baskets[0]["basket_id"]
    assert "même date" in result["selection_message"]
    for basket in baskets:
        basket["last_sale_at"] = None
    result = present.basket_projection(local)
    assert result["selected_id"] == baskets[0]["basket_id"]
    assert "Dates de vente inconnues" in text(result)


@pytest.mark.parametrize(
    "code",
    [
        "basket_sale_exceeds_remainder",
        "basket_inventory_mismatch",
        "basket_multiple_purchases_same_commodity",
        "basket_purchase_after_sales_started",
        "basket_multiple_origins",
        "basket_cargo_provenance_interrupted",
        "basket_initial_absence_unproven",
        "chronological_order_ambiguous",
        "initial_context_unqualified",
        "basket_quantity_remaining",
    ],
)
def test_every_closed_structural_reason_has_its_concrete_visible_words(code):
    local = history(1)
    basket = local[0]["basket_observations"]["baskets"][0]
    basket["quantity_status"] = "partial"
    basket["limitations"] = [code]
    result = present.basket_projection(local)
    assert present._reasons([code]) in text(result)
    assert "D'autres limites" not in text(result)
