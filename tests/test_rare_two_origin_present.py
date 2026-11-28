# SPDX-License-Identifier: GPL-3.0-or-later
"""Present the two sequences of one real basket without inventing a route score."""

from copy import deepcopy
from dataclasses import FrozenInstanceError, asdict, fields

import pytest

from emerit import i18n, terms
from emerit import rare_circuit_present as present
from emerit import rare_circuits as core
from tests.test_rare_basket_present import received_basket
from tests.test_rare_circuits import plan
from tests.test_rare_two_origin_basket import context, row, tour


@pytest.fixture(autouse=True)
def french():
    i18n.install("fr")
    yield
    i18n.install("fr")


def test_two_sequences_share_one_commercial_basket_but_keep_their_exact_active_identity():
    packet = tour().packet()
    before = deepcopy(packet)
    left = present.present({"tour": packet}, role_label="Own role", mode_short="Own mode")
    right = present.present({"tour": packet}, role_label="Own role", mode_short="Own mode", order_index=1)
    assert len(left.groups) == len(right.groups) == 5
    assert left.groups[0] == right.groups[0]
    assert "panier prévu de 2 rares : 70 t" in left.groups[0] and "28\u202f000 Cr" in left.groups[0]
    assert "au plus 20 t" in left.groups[0] and "Budget d'achat prévu : 180 t" in left.groups[3]
    assert left.groups[4] == "Configuration du résultat : Own role · Own mode · scénario futur. charge inconnue."
    assert (
        left.common_identity
        == right.common_identity
        == ("tour", core._typed_fact_key({key: value for key, value in packet.items() if key != "orders"}))
    )
    assert left.identity == (left.common_identity, core._typed_fact_key(packet["orders"][0]))
    assert right.identity == (right.common_identity, core._typed_fact_key(packet["orders"][1]))
    assert left.identity != right.identity
    assert left.selected_order_key == ((2, 11), (3, 12)) and right.selected_order_key == ((3, 12), (2, 11))
    assert (
        left.order_choices
        == right.order_choices
        == ((0, ((2, 11), (3, 12)), "A1 puis A2"), (1, ((3, 12), (2, 11)), "A2 puis A1"))
    )
    assert left.leg_count == right.leg_count == 3
    assert [(port.side, port.address, port.market_id, port.reference) for port in left.ports] == [
        ("buy", 2, 11, "A1"),
        ("buy", 3, 12, "A2"),
        ("sale", 1, 10, "B"),
    ]
    assert left.ports == right.ports and packet == before


def test_first_glance_and_counted_detail_distinguish_three_legs_from_the_native_whole_loop():
    packet = tour(reserves=0).packet()
    views = [present.present({"tour": packet}, order_index=index) for index in range(2)]
    assert "B : Sale port → A1 : Purchase 2 → A2 : Purchase 3 → B" in views[0].groups[1]
    assert "B : Sale port → A2 : Purchase 3 → A1 : Purchase 2 → B" in views[1].groups[1]
    assert "3 sauts estimés ; 4 sauts estimés ; 2 sauts estimés" in views[0].groups[2]
    assert "1 saut estimé ; 4 sauts estimés ; 6 sauts estimés" in views[1].groups[2]
    for view in views:
        assert "modèle à portée déclarée constante" in view.groups[2]
        assert "route et durée inconnues" in view.groups[2]
        assert sum("Modèle déclaré pour" in line for line in view.details) == 3
        assert sum(line.startswith("Minimum optimiste natif distinct") for line in view.details) == 3
        assert sum(line.startswith("Boucle entière : minimum optimiste natif distinct 6") for line in view.details) == 1
        assert "2 ordres consultables pour ce panier" in view.details
        assert "Le choix d'ordre ne change ni le lot ni le budget." in view.details
        label = present.details_label((view,), coverage_count=7)
        assert "3 tronçons" in label and "0 alternatives reçues" in label
        assert f"{len(view.details) + 7} lignes de détail" in label


def test_shared_budget_and_source_are_shown_once_while_each_quote_stays_with_its_real_origin():
    view = present.present({"tour": tour().packet()})
    assert (
        sum(line.startswith("Budget commun du panier : 180 t · lot total prévu : 70 t.") for line in view.details) == 1
    )
    assert sum(line.startswith("Soute totale :") for line in view.details) == 1
    assert sum(line.startswith("Tonnes réservées :") for line in view.details) == 1
    assert "Les charges réelles des trois tronçons et la charge après vente restent inconnues." in view.details
    assert not any("R à l'aller" in line for line in view.details)
    assert "Référence de cote A1 : 1." in view.details
    assert "Référence de cote A2 : 1." in view.details
    assert sum(line == "Référence de cote Vente B : 2." for line in view.details) == 2
    assert sum("Empreinte de source de rareté : synthetic-sha" == line for line in view.details) == 2
    assert sum("charge : inconnu t" in line for line in view.details) == 3
    assert "Après vente, charge conservée : inconnu t." in view.details
    assert any("2026" in line and "synthetic-buy" in line for line in view.details)
    assert any("2026" in line and "synthetic-sale" in line for line in view.details)


def test_session_uses_each_actual_prefix_and_never_borrows_a_future_role():
    packet = tour(future=False).packet()
    view = present.present({"tour": packet}, role_label="Must not replace session")
    assert "Charge conservée : 20 t" in view.groups[3] and "session" in view.groups[4]
    assert "Must not replace session" not in " ".join((*view.groups, *view.details))
    assert "Budget commun du panier : 180 t · lot total prévu : 70 t." in view.details
    assert all(any(f"charge : {load} t" in line for line in view.details) for load in (20, 50, 90))
    assert "Après vente, charge conservée : 20 t." in view.details
    assert not any("Modèle déclaré pour" in line for line in view.details)
    assert "future_budget" not in packet["source_context"]


def test_pair_local_omissions_keep_their_origin_and_the_common_known_quantity():
    ctx = context()
    result, issues = core.two_origin_basket(
        (row(ctx=ctx), row("unknown_first", None, ctx=ctx)),
        (row("rare_b", 40, origin=3, ctx=ctx), row("zero_second", 0, origin=3, ctx=ctx)),
        demand_limits_sale=False,
    )
    assert issues == () and result.quantity_total == 70
    view = present.present({"tour": result.packet()})
    assert "panier partiel prévu de 2 rares : 70 t" in view.groups[0]
    assert f"1 rare non incluse à l'achat A1, lot inconnu : {terms.term('commodity', 'unknown_first')}." in view.details
    assert f"1 rare non incluse à l'achat A2, lot nul : {terms.term('commodity', 'zero_second')}." in view.details
    assert not any("non constitué" in line for line in (*view.groups, *view.details))


def test_reference_refusal_is_local_to_its_model_and_never_rejects_the_commercial_basket():
    packet = tour(reserves=0, reference=35).packet()
    forward = present.present({"tour": packet})
    reverse = present.present({"tour": packet}, order_index=1)
    assert "3 sauts estimés ; 4 sauts estimés ; non estimé" in forward.groups[2]
    assert "1 saut estimé ; non estimé ; non estimé" in reverse.groups[2]
    assert "La charge de référence est inférieure à la borne haute." in reverse.details
    assert forward.groups[0] == reverse.groups[0] and "28\u202f000 Cr" in forward.groups[0]
    assert len(reverse.ports) == 3


@pytest.mark.parametrize("index", [True, False, None, -1, 2, "1"])
def test_only_the_two_received_integer_sequence_indices_are_accepted(index):
    with pytest.raises(ValueError, match="sequence index"):
        present.present({"tour": tour().packet()}, order_index=index)


@pytest.mark.parametrize("sibling", ["circuit", "basket"])
def test_tour_dispatch_never_guesses_among_competing_wrappers(sibling):
    packet = {"tour": tour().packet(), sibling: {}}
    assert present.proposal_payload(packet) is None
    with pytest.raises(ValueError, match="Exactly one"):
        present.present(packet)


def test_quote_changes_preserve_binary64_type_and_bit_identity_in_common_and_active_views():
    packet = tour().packet()
    original = present.present({"tour": packet})
    quote = packet["stops"][0]["lines"][0]["evidence"]["purchase_quote"]
    identities = []
    for value in (False, 0, 0.0, -0.0):
        changed = deepcopy(packet)
        changed["stops"][0]["lines"][0]["evidence"]["purchase_quote"]["price"] = value
        view = present.present({"tour": changed})
        assert view.common_identity != original.common_identity
        identities.append(view.common_identity)
        assert view.common_identity == (
            "tour",
            core._typed_fact_key({key: item for key, item in changed.items() if key != "orders"}),
        )
    assert len(set(identities)) == 4
    assert quote["price"] == 100


def test_legacy_serialized_fields_remain_exact_and_optional_metadata_is_read_only():
    assert [item.name for item in fields(present.Proposal)] == ["identity", "groups", "details", "ports"]
    assert [item.name for item in fields(present.PortAction)] == [
        "side",
        "address",
        "market_id",
        "system_name",
        "station_name",
    ]
    port = present.PortAction("buy", 2, 11, "Origin", "Station", reference="A1")
    view = present.Proposal(
        ("tour",),
        (),
        (),
        (port,),
        common_identity=("tour",),
        order_choices=(),
        selected_order_key=((2, 11), (3, 12)),
        leg_count=3,
    )
    assert set(asdict(view)) == {"identity", "groups", "details", "ports"}
    assert set(asdict(view)["ports"][0]) == {"side", "address", "market_id", "system_name", "station_name"}
    assert port.reference == "A1" and view.common_identity == ("tour",) and view.leg_count == 3
    assert not hasattr(port, "__dict__") and not hasattr(view, "__dict__")
    with pytest.raises((FrozenInstanceError, TypeError, AttributeError)):
        view._leg_count = 2
    with pytest.raises((FrozenInstanceError, TypeError, AttributeError)):
        port._reference = "A2"
    for parent in (
        present.present({"circuit": plan().packet()}),
        present.present({"basket": received_basket().packet()}),
    ):
        assert parent.common_identity is parent.selected_order_key is parent.leg_count is None
        assert parent.order_choices == () and all(port.reference is None for port in parent.ports)
        assert set(asdict(parent)) == {"identity", "groups", "details", "ports"}
