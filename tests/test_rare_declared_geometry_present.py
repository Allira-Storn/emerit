# SPDX-License-Identifier: GPL-3.0-or-later
"""Declared effort renders its received legs without replacing native or session facts."""

import hashlib
import json
from copy import deepcopy
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from emerit import rare_circuit_present, rare_circuits
from tests.test_rare_circuits import ASK, BUY, CONTEXT, SALE, plan

AT = "2026-09-12T11:00:00Z"


def declared_context(
    *,
    capacity=200,
    reserves=20,
    empty=10.0,
    loaded=30.0,
    reference=50,
    empty_origin="user",
    reference_origin="user",
    loaded_unit="ly",
):
    evidence = rare_circuits.BudgetEvidence
    budget = rare_circuits.FutureCargoBudget(
        evidence(capacity, "user", "t", AT, "own-capacity"),
        evidence(reserves, "user", "t", AT, "own-reserves"),
        "long_range_cargo",
        "custom",
        "own-declared-fingerprint",
        (
            ("empty_range", evidence(empty, empty_origin, None, AT, "own-empty", (("event_id", 0),))),
            ("loaded_range", evidence(loaded, "user", loaded_unit, AT, "own-loaded")),
            ("reference_load", evidence(reference, reference_origin, "t", AT, "own-reference")),
        ),
    )
    return replace(
        CONTEXT,
        source_kind="role",
        scenario="future_configuration_budget",
        selection_key=None,
        loadout_ref=(),
        ship_name=None,
        ship_model=None,
        equipment_at=None,
        cargo_at=None,
        nominal_capacity=capacity,
        usable_space=None,
        retained_cargo=None,
        future_budget=budget,
    )


def declared_circuit(**kwargs):
    return plan(context=declared_context(**kwargs)).packet()


def test_session_packet_and_all_presented_fields_remain_exactly_the_received_d302_render():
    packet = plan().packet()
    assert all("declared_geometry" not in leg for leg in packet["legs"])
    before = deepcopy(packet)
    golden = json.loads(
        (Path(__file__).parent / "golden/rare_declared_session_present_d302.json").read_text(encoding="utf-8")
    )
    packet_bytes = json.dumps(packet, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert hashlib.sha256(packet_bytes).hexdigest() == golden["packet_sha256"]
    details = golden["projection"]["details"]
    for port in ("Achat A", "Vente B"):
        old = f"{port} : aire maximale L · accès inconnu · légalité inconnu · fermé non · état daté du date inconnue."
        new = f"{port} : aire maximale L · accès inconnu · légalité inconnu · fermé non · date de l’état inconnue."
        assert details.count(old) == 1
        details[details.index(old)] = new
    projection = json.loads(json.dumps(asdict(rare_circuit_present.present({"circuit": packet})), ensure_ascii=False))
    assert projection == golden["projection"]
    assert packet == before


def test_two_received_declared_models_keep_native_counts_and_commercial_values_separate():
    packet = declared_circuit()
    before = deepcopy(packet)
    view = rare_circuit_present.present({"circuit": packet})
    assert len(view.groups) == 5
    assert "aller 12 sauts estimés, retour 4 sauts estimés" in view.groups[2]
    assert "modèle à portée déclarée constante" in view.groups[2] and "route et durée inconnues" in view.groups[2]
    assert "minimum" not in view.groups[2] and "16" not in view.groups[2]
    assert "lot prévu : 30 t" in view.groups[0] and "12\u202f000 Cr" in view.groups[0]
    assert "au plus 20 t" in view.groups[0]
    assert [leg["minimum_standard_jumps"] for leg in packet["legs"]] == [3, 3]
    assert sum("minimum géométrique : 3 sauts" in line for line in view.details) == 2
    assert sum("Minimum optimiste natif distinct : 3" in line for line in view.details) == 2
    assert sum("Boucle entière : minimum optimiste natif distinct 6" in line for line in view.details) == 1
    assert any("de 0 à 20 t ; charge réelle inconnue" in line for line in view.details)
    assert any("de 30 à 50 t ; charge réelle inconnue" in line for line in view.details)
    assert all(leg["cargo_load"] is None for leg in packet["legs"]) and packet["closing_load"] is None
    assert packet == before


@pytest.mark.parametrize(
    "kwargs,outbound,inbound,reason",
    [
        (
            {"empty_origin": "unknown"},
            "non estimé",
            "4 sauts estimés",
            "La portée nécessaire à cette jambe reste inconnue.",
        ),
        ({"reference_origin": "unknown"}, "non estimé", "non estimé", "La charge de référence n'est pas établie."),
        (
            {"reference": 49},
            "12 sauts estimés",
            "non estimé",
            "La charge de référence est inférieure à la borne haute.",
        ),
        ({"reference": 500}, "non estimé", "non estimé", "La charge de référence dépasse la soute totale déclarée."),
        (
            {"reserves": 0, "reference": 500},
            "12 sauts estimés",
            "non estimé",
            "La charge de référence dépasse la soute totale déclarée.",
        ),
        ({"loaded_unit": "km"}, "non estimé", "non estimé", "L'unité de cette portée n'est pas admise."),
    ],
)
def test_each_leg_has_its_own_received_result_and_a_human_reason(kwargs, outbound, inbound, reason):
    packet = declared_circuit(**kwargs)
    before = deepcopy(packet)
    view = rare_circuit_present.present({"circuit": packet})
    assert f"aller {outbound}, retour {inbound}" in view.groups[2]
    assert reason in view.details
    assert not any("declared_" in text or "unavailable" in text for text in (*view.groups, *view.details))
    assert packet == before


def test_unknown_purchase_uses_the_received_broad_bound_without_inventing_lot_or_profit():
    circuit = plan(context=declared_context(reference=200), ask=replace(ASK, quantity=None)).packet()
    before = deepcopy(circuit)
    view = rare_circuit_present.present({"circuit": circuit})
    assert "lot prévu : inconnu t" in view.groups[0] and "inconnu Cr" in view.groups[0]
    assert "aller 12 sauts estimés, retour 12 sauts estimés" in view.groups[2]
    assert "Borne large faute de lot connu ; l'achat doit rester dans le budget prévu." in view.details
    assert any("de 0 à 200 t" in line for line in view.details)
    assert circuit["quantity"] is None and circuit["commercial"]["profit_credits"] is None and circuit == before


def test_zero_purchase_and_zero_distance_do_not_erase_the_commercial_refusal_or_invent_a_route():
    circuit = plan(
        context=declared_context(reserves=0),
        ask=replace(ASK, quantity=0),
        buy=replace(BUY, coordinates=SALE.coordinates),
    ).packet()
    view = rare_circuit_present.present({"circuit": circuit})
    assert circuit["status"] == "impossible" and "Impossible" in view.groups[0]
    assert "lot prévu : 0 t" in view.groups[0]
    assert "aller 0 sauts estimés, retour 0 sauts estimés" in view.groups[2]
    assert "route et durée inconnues" in view.groups[2]


def test_original_units_origins_dates_and_zero_reference_are_explicit_without_rewriting_proofs():
    circuit = declared_circuit(loaded_unit="LY")
    before = deepcopy(circuit)
    view = rare_circuit_present.present({"circuit": circuit})
    declared_lines = rare_circuit_present._declared_details(circuit["legs"][0])
    text = "\n".join(declared_lines)
    assert "Portée sans cargaison : 10,0 unité non précisée" in text
    assert "Portée en charge : 30,0 LY" in text and "own-loaded" in text
    assert "Charge de référence : 50 t" in text and "12/09/2026" in text
    assert "event_id" in text and "0" in text
    assert "Référence de cette valeur : ()" not in text
    assert any("L'unité de cette portée n'est pas admise." in line for line in view.details)
    assert circuit == before


def test_render_reads_the_received_result_instead_of_recomputing_from_current_or_shared_proof_values():
    circuit = declared_circuit()
    geometry = circuit["legs"][0]["declared_geometry"]
    geometry["estimated_jumps"] = 77
    geometry["range_ly"] = 1.25
    geometry["range_evidence"] = (
        ("empty_range", {"value": 900, "origin": "user", "unit": "ly", "source": "other-proof"}),
    )
    before = deepcopy(circuit)
    view = rare_circuit_present.present({"circuit": circuit})
    assert "aller 77 sauts estimés, retour 4 sauts estimés" in view.groups[2]
    assert any("portée du modèle : 1,2 AL" in line for line in view.details)
    assert any("other-proof" in line for line in view.details)
    assert circuit == before
