# SPDX-License-Identifier: GPL-3.0-or-later
"""Present real synthetic core baskets without recasting them as single commodities."""

from copy import deepcopy
from dataclasses import replace

import pytest

from emerit import i18n, terms
from emerit import rare_circuit_present as present
from emerit import rare_circuits as core
from tests.test_rare_circuits import ASK, BID, BUY, CONTEXT, SALE, plan
from tests.test_rare_declared_geometry_present import declared_context

FIRST = "lavianbrandy"
SECOND = "sothiscrystallinegold"


@pytest.fixture(autouse=True)
def french():
    i18n.install("fr")
    yield
    i18n.install("fr")


def basket_inputs(*, context=None, buy=BUY, sale=SALE, second_purchase=None, second_sale=None, extras=()):
    """Use the real core once per canonical synthetic commodity line."""
    context = context or declared_context(reference=100)
    first = plan(
        context=context,
        buy=buy,
        sale=sale,
        ask=replace(ASK, commodity=FIRST, quantity=30, observation_id=101),
        bid=replace(BID, commodity=FIRST, observation_id=102),
    )
    second = plan(
        context=context,
        buy=buy,
        sale=sale,
        ask=second_purchase or replace(ASK, commodity=SECOND, quantity=40, observation_id=201),
        bid=second_sale or replace(BID, commodity=SECOND, observation_id=202),
    )
    return (first, second, *extras)


def received_basket(**kwargs):
    singles = basket_inputs(**kwargs)
    basket, issues = core.same_port_basket(singles, demand_limits_sale=False)
    assert issues == () and isinstance(basket, core.SamePortBasket)
    return basket


def test_future_basket_has_five_groups_one_physical_pair_and_all_original_proofs():
    basket = received_basket()
    packet = basket.packet()
    before = deepcopy(packet)
    view = present.present({"basket": packet}, role_label="Own role", mode_label="Own mode", mode_short="Own short")
    assert len(view.groups) == 5
    assert "panier prévu de 2 rares : 70 t" in view.groups[0]
    assert "28\u202f000 Cr" in view.groups[0] and "au plus 20 t" in view.groups[0]
    assert "B → A → B" in view.groups[1] and "trajet initial vers B exclu" in view.groups[1]
    assert "aller 12 sauts estimés, retour 4 sauts estimés" in view.groups[2]
    assert "Budget d'achat prévu : 180 t" in view.groups[3]
    assert view.groups[4] == "Configuration du résultat : Own role · Own short · scénario futur. charge inconnue."
    assert len(view.ports) == 2 and [(port.side, port.address, port.market_id) for port in view.ports] == [
        ("buy", 2, 11),
        ("sale", 1, 10),
    ]
    assert (
        sum(line.startswith("Budget commun du panier : 180 t · lot total prévu : 70 t.") for line in view.details) == 1
    )
    assert sum("Tonnes réservées" in line for line in view.details) == 1
    assert sum("Modèle déclaré pour" in line for line in view.details) == 2
    assert sum("Boucle entière : minimum optimiste natif distinct 6" in line for line in view.details) == 1
    assert sum("charge : inconnu t" in line for line in view.details) == 2
    assert any("de 70 à 90 t" in line for line in view.details)
    assert all(
        f"Référence de cote {side} : {identity}." in view.details
        for side, identity in (("Achat A", 101), ("Vente B", 102), ("Achat A", 201), ("Vente B", 202))
    )
    assert sum("Référence de rareté : 3." == line for line in view.details) == 2
    assert sum("Empreinte de source de rareté : synthetic-sha" == line for line in view.details) == 2
    assert sum("approche : 30,0 s.l." in line for line in view.details) == 1
    assert sum("approche : 800,0 s.l." in line for line in view.details) == 1
    assert packet == before and basket.quantity_total == 70


def test_session_basket_uses_its_real_retained_load_and_shared_budget_without_fake_future_fields():
    context = replace(CONTEXT, nominal_capacity=200, usable_space=183, retained_cargo=17)
    basket = received_basket(context=context)
    packet = basket.packet()
    view = present.present({"basket": packet})
    assert "panier prévu de 2 rares : 70 t" in view.groups[0]
    assert "Charge conservée : 17 t · plafond : place libre" in view.groups[3]
    assert "Synthetic ship" in view.groups[4] and "session" in view.groups[4]
    assert "Budget commun du panier : 183 t · lot total prévu : 70 t." in view.details
    assert any("charge : 17 t" in line for line in view.details)
    assert any("charge : 87 t" in line for line in view.details)
    assert "Après vente, charge conservée : 17 t." in view.details
    assert "future_budget" not in packet["source_context"]
    assert all("future_purchase_budget" not in line["limits"] for line in packet["lines"])
    assert not any("Configuration du résultat" in line for line in (*view.groups, *view.details))


@pytest.mark.parametrize("side", ["purchase", "sale"])
@pytest.mark.parametrize(
    "field,value",
    [
        ("observation_id", None),
        ("observation_id", 999),
        ("observed_at", "2026-09-15T18:00:00Z"),
        ("price", 0),
        ("quantity", 41),
        ("source", "another-synthetic-source"),
    ],
)
def test_identity_preserves_every_real_quote_scalar_in_every_line(side, field, value):
    original = received_basket().packet()
    quote = (
        replace(ASK, commodity=SECOND, quantity=40, observation_id=201)
        if side == "purchase"
        else replace(BID, commodity=SECOND, observation_id=202)
    )
    changed = received_basket(**{f"second_{side}": replace(quote, **{field: value})}).packet()
    left = present.present({"basket": original})
    right = present.present({"basket": changed})
    assert right.identity != left.identity
    assert right.identity[0] == "basket"
    assert len(right.identity[-1]) == 2
    received = changed["lines"][1]["evidence"][f"{side}_quote"]
    assert received[field] == value
    if field == "observation_id" and value is None:
        assert (
            "Référence de cote Achat A : inconnu." in right.details
            or "Référence de cote Vente B : inconnu." in right.details
        )


def test_same_display_names_do_not_replace_complete_port_or_single_identity():
    first = received_basket()
    second = received_basket(sale=replace(SALE, market_id=99))
    first_view = present.present({"basket": first.packet()})
    assert first_view.identity != present.present({"basket": second.packet()}).identity
    assert first_view.identity != present.present({"circuit": basket_inputs()[0].packet()}).identity
    assert first_view.ports[1].station_name == present.present({"basket": second.packet()}).ports[1].station_name


def test_real_pair_local_unknown_and_zero_omissions_mark_only_the_planned_basket_partial():
    context = declared_context(reference=100)
    extras = tuple(
        plan(
            context=context,
            ask=replace(ASK, commodity=key, quantity=quantity, observation_id=identity),
            bid=replace(BID, commodity=key, observation_id=identity + 1),
        )
        for key, quantity, identity in (("unknownrare", None, 301), ("zerorare", 0, 401))
    )
    basket = received_basket(context=context, extras=extras)
    view = present.present({"basket": basket.packet()})
    assert "panier partiel prévu de 2 rares : 70 t" in view.groups[0]
    assert (
        f"1 rare non incluse dans cette paire, lot inconnu : {terms.term('commodity', 'unknownrare')}." in view.details
    )
    assert f"1 rare non incluse dans cette paire, lot nul : {terms.term('commodity', 'zerorare')}." in view.details
    assert not any("impossible" in line or "aucun lot achetable" in line for line in (*view.groups, *view.details))
    assert basket.quantity_total == 70 and basket.status == "conditional"


@pytest.mark.parametrize("price,word", [(0, "8\u202f000"), (None, "inconnu")])
def test_loss_zero_and_unknown_commercial_components_are_not_dropped_or_reconstructed(price, word):
    basket = received_basket(second_sale=replace(BID, commodity=SECOND, price=price, observation_id=202))
    view = present.present({"basket": basket.packet()})
    assert "70 t" in view.groups[0] and word in view.groups[0]
    second_profit = "-4\u202f000" if price == 0 else "inconnu"
    assert any(f"Bénéfice commercial conditionnel : {second_profit} Cr" in line for line in view.details)
    assert (
        any("Prix 0 Cr/t" in line for line in view.details)
        if price == 0
        else any("Prix inconnu Cr/t" in line for line in view.details)
    )


def test_real_zero_aggregate_profit_is_not_unknown_or_hidden():
    basket = received_basket(second_purchase=replace(ASK, commodity=SECOND, quantity=40, price=800, observation_id=201))
    assert basket.commercial.profit_credits == 0
    view = present.present({"basket": basket.packet()})
    assert "bénéfice commercial non net : 0 Cr" in view.groups[0]
    assert "Bénéfice commercial conditionnel : -12\u202f000 Cr · prix à confirmer." in view.details


def test_reference_refusal_keeps_commercial_basket_and_only_qualifies_the_affected_leg():
    basket = received_basket(context=declared_context(reference=89))
    view = present.present({"basket": basket.packet()})
    assert "28\u202f000 Cr" in view.groups[0] and "70 t" in view.groups[0]
    assert "aller 12 sauts estimés, retour non estimé" in view.groups[2]
    assert "La charge de référence est inférieure à la borne haute." in view.details
    assert len(view.ports) == 2 and len(view.groups) == 5


def test_details_counter_uses_the_real_basket_rows_and_selected_alternative():
    view = present.present({"basket": received_basket().packet()})
    single = present.present({"circuit": basket_inputs()[0].packet()})
    label = present.details_label((view, single), coverage_count=7)
    assert "1 alternative reçue" in label
    assert f"{len(view.details) + 7} lignes de détail" in label


@pytest.mark.parametrize("language", ["fr", "en"])
def test_real_basket_and_pair_omissions_use_the_compiled_language_and_own_terms(language):
    context = declared_context(reference=100)
    unknown = plan(
        context=context,
        ask=replace(ASK, commodity="unknownrare", quantity=None, observation_id=301),
        bid=replace(BID, commodity="unknownrare", observation_id=302),
    )
    basket = received_basket(context=context, extras=(unknown,))
    i18n.install(language)
    view = present.present({"basket": basket.packet()})
    assert len(view.groups) == 5 and len(view.ports) == 2
    if language == "en":
        assert "planned partial basket: 2 rare commodities · 70 t · trade profit: 28,000 Cr, not net" in view.groups[0]
        assert "Shared basket budget: 180 t · total planned purchase: 70 t." in view.details
        assert any(
            "1 rare commodity not included for this port pair, purchase quantity unknown" in line
            for line in view.details
        )
        assert any("Quote reference (Purchase A): 201." == line for line in view.details)
        assert "panier" not in " ".join((*view.groups, *view.details))
    else:
        assert "panier partiel prévu de 2 rares : 70 t" in view.groups[0]
        assert any("1 rare non incluse dans cette paire, lot inconnu" in line for line in view.details)
    assert any(terms.term("commodity", FIRST) in line for line in view.details)
