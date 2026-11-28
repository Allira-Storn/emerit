# SPDX-License-Identifier: GPL-3.0-or-later
"""Optional references and neutralized sources do not invent or erase original evidence."""

from copy import deepcopy
from dataclasses import replace

import pytest

from emerit import rare_circuit_present, rare_circuits, rare_role_context, ship_role_reader, ship_roles
from emerit.storage import repo
from tests.test_rare_circuits import CONTEXT, plan
from tests.test_rare_role_reader import document
from tests.test_rare_ship_plan import NOW, RULES

AT = "2026-09-14T18:00:00Z"
MARKER = "rejected_budget_evidence"


@pytest.mark.parametrize("reference", [None, (), []])
def test_only_absent_optional_reference_forms_omit_the_row_and_keep_a_real_zero_value(reference):
    proof = {"value": 0, "unit": "t", "origin": "user", "at": AT, "source": "own-zero", "reference": reference}
    before = deepcopy(proof)
    lines = rare_circuit_present._budget_evidence("Capacity", proof)
    assert len(lines) == 1 and "Capacity : 0 t" in lines[0] and "own-zero" in lines[0]
    assert proof == before


@pytest.mark.parametrize("reference", [0, (("event_id", 0),), [("line", 0)]])
def test_real_zero_and_nonempty_references_keep_an_actual_reference_row(reference):
    proof = {"value": 0, "unit": "t", "origin": "user", "source": "own-zero", "reference": reference}
    before = deepcopy(proof)
    lines = rare_circuit_present._budget_evidence("Capacity", proof)
    assert len(lines) == 2 and "0 t" in lines[0]
    assert lines[1] == "Référence de cette valeur : " + str(reference)
    assert proof == before


def _circuit(reference=()):
    evidence = rare_circuits.BudgetEvidence
    budget = rare_circuits.FutureCargoBudget(
        evidence(200, "user", "t", AT, "declared-capacity", reference),
        evidence(20, "legacy", "t", AT, "preserved-reserves"),
        "long_range_cargo",
        "custom",
        "synthetic-proof-fingerprint",
        (("loaded_range", evidence(30.0, "user", "ly", AT, "range-proof")),),
    )
    return plan(
        context=replace(
            CONTEXT,
            source_kind="role",
            scenario="future_configuration_budget",
            usable_space=None,
            retained_cargo=None,
            cargo_at=None,
            future_budget=budget,
        )
    ).packet()


def test_proposal_and_no_offer_coverage_count_real_references_without_empty_pseudo_proofs():
    empty = _circuit()
    referenced = _circuit((("event_id", 0),))
    before = deepcopy(empty)
    empty_view = rare_circuit_present.present({"circuit": empty})
    referenced_view = rare_circuit_present.present({"circuit": referenced})
    assert not any(line.startswith("Référence de cette valeur") for line in empty_view.details)
    assert len(referenced_view.details) == len(empty_view.details) + 1
    assert any("event_id" in line and "0" in line for line in referenced_view.details)
    empty_plan = {
        "source_context": empty["source_context"],
        "proposals": [],
        "reasons": ["no_admitted_local_rare_offer"],
    }
    ref_plan = {**empty_plan, "source_context": referenced["source_context"]}
    empty_lines = rare_circuit_present.coverage_lines(empty_plan, returned=0)
    referenced_lines = rare_circuit_present.coverage_lines(ref_plan, returned=0)
    assert len(referenced_lines) == len(empty_lines) + 1
    assert not any("Référence de cette valeur" in line for line in empty_lines)
    assert str(len(empty_lines)) in rare_circuit_present.details_label((), coverage_count=len(empty_lines))
    assert empty == before and "Soute totale : 200 t" in " ".join(empty_lines)


@pytest.mark.parametrize("source", ["own-kg-proof", MARKER])
@pytest.mark.parametrize(
    "field,admitted_label,rejected_label",
    [
        ("capacity", "Soute totale :", "Capacité non admise :"),
        ("reserves", "Tonnes réservées :", "Réserves non admises :"),
    ],
)
def test_only_paired_neutralized_budget_hides_internal_marker_while_rejected_original_stays_exact(
    conn, settings, source, field, admitted_label, rejected_label
):
    original = document()
    chosen = next(role for role in original.roles if role.role == "long_range_cargo")
    reference = ship_roles.LoadoutReference(0, "SyntheticProof.log", 1, AT, "a" * 64)
    proof = ship_roles.EvidenceValue(200, "user", "kg", AT, source, reference)
    changed = replace(
        chosen, overrides=tuple((key, proof if key == field else value) for key, value in chosen.overrides)
    )
    doc = replace(original, roles=tuple(changed if role.role == changed.role else role for role in original.roles))
    repo.set_meta(conn, ship_role_reader.META_KEY, ship_roles.dump_roles(doc))
    snapshot = ship_role_reader.load(conn, settings, RULES, NOW)
    assert snapshot.document.status == "valid"
    received = rare_role_context.from_snapshot(snapshot)
    assert received.status == "unavailable" and "rare_budget_evidence_unavailable" in received.reasons
    packet = {
        "source_context": received.packet(),
        "status": received.status,
        "reasons": list(received.reasons),
        "proposals": [],
    }
    before = deepcopy(packet)
    lines = rare_circuit_present.coverage_lines(packet, returned=0)
    admitted = next(line for line in lines if line.startswith(admitted_label))
    rejected = next(line for line in lines if line.startswith(rejected_label))
    assert "source inconnue" in admitted and MARKER not in admitted
    assert "200 kg" in rejected and source in rejected and "14/09/2026" in rejected
    assert any("SyntheticProof.log" in line and "event_id" in line and "0" in line for line in lines)
    assert "200 t" not in admitted
    assert not any("Référence de cette valeur : ()" in line for line in lines)
    assert (
        packet == before
        and dict(packet["source_context"]["future_budget"]["rejected_budget_evidence"])[field]["source"] == source
    )


def test_free_sources_are_not_machine_keys_without_the_neutralized_capacity_context():
    circuit = _circuit()
    future = circuit["source_context"]["future_budget"]
    future["capacity"]["source"] = MARKER
    future["role_fields"][0][1]["source"] = MARKER
    lines = rare_circuit_present.present({"circuit": circuit}).details
    assert MARKER in next(line for line in lines if line.startswith("Soute totale :"))
    assert MARKER in next(line for line in lines if line.startswith("Portée en charge :"))
