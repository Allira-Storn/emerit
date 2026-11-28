# SPDX-License-Identifier: GPL-3.0-or-later
"""Empty future searches retain their original accepted and rejected evidence."""

from dataclasses import replace

from emerit import rare_circuit_present, rare_role_context, ship_role_reader, ship_roles
from emerit.storage import repo
from tests.test_rare_role_reader import context, document, run
from tests.test_rare_ship_plan import NOW, RULES


def test_no_offer_future_keeps_its_own_proofs_in_the_counted_fold_only(conn, settings):
    result = run(conn, context(conn, settings))
    assert result["proposals"] == [] and result["source_context"]["future_budget"]["capacity"]["value"] == 200
    lines = rare_circuit_present.coverage_lines(
        result, returned=0, role_label="Own future role", mode_label="Own declared configuration"
    )
    text = " ".join(lines)
    assert "Own future role" in text and "Own declared configuration" in text
    assert "Soute totale : 200 t" in text and "Tonnes réservées : 20 t" in text
    assert "declared" in text and "R + lot au retour" in text
    assert "2 tronçons" not in rare_circuit_present.details_label((), coverage_count=len(lines))
    assert "Soute totale" not in " ".join(rare_circuit_present.coverage_lines(result, returned=1))


def test_valid_document_with_unadmitted_units_retains_the_original_kg_proof_without_conversion(conn, settings):
    original = document()
    chosen = next(role for role in original.roles if role.role == "long_range_cargo")
    proof = ship_roles.EvidenceValue(200, "user", "kg", "2026-09-12T11:00:00Z", "own-kg-proof")
    changed = replace(
        chosen, overrides=tuple((key, proof if key == "capacity" else value) for key, value in chosen.overrides)
    )
    value = replace(original, roles=tuple(changed if role.role == changed.role else role for role in original.roles))
    repo.set_meta(conn, ship_role_reader.META_KEY, ship_roles.dump_roles(value))
    snapshot = ship_role_reader.load(conn, settings, RULES, NOW)
    assert snapshot.document.status == "valid"
    received = rare_role_context.from_snapshot(snapshot)
    assert received.status == "unavailable"
    result = {
        "source_context": received.packet(),
        "status": received.status,
        "reasons": list(received.reasons),
        "proposals": [],
    }
    assert result["proposals"] == [] and result["reasons"] == ["rare_budget_evidence_unavailable"]
    summary = rare_circuit_present.empty_summary(result)
    lines = rare_circuit_present.coverage_lines(result, returned=0)
    text = " ".join(lines)
    assert "unités du budget ne sont pas admises" in summary
    assert "Capacité non admise : 200 kg" in text and "own-kg-proof" in text and "12/09/2026" in text
    assert "Soute totale : 200 t" not in text
    rejected = result["source_context"]["future_budget"]["rejected_budget_evidence"]
    assert dict(rejected)["capacity"]["unit"] == "kg" and dict(rejected)["capacity"]["value"] == 200
