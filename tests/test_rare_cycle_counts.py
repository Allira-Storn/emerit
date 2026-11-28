# SPDX-License-Identifier: GPL-3.0-or-later
"""Received sale-to-sale counts keep uncertainty and evidence distinct."""

from copy import deepcopy

import pytest

from emerit import i18n, local_activity_present, rare_cycle_counts, rare_local, sheet
from emerit.app import present
from emerit.app.local_activities import historical_references
from emerit.rules import load_rules
from tests.test_rare_local import ADDRESS, NOW, POWER, conditions, persist, route


@pytest.fixture
def received(conn):
    persist(conn, route())
    return rare_local.load(
        conn, load_rules(), now=NOW, power=POWER, system_address=ADDRESS, current=conditions(), include_baskets=True
    )


def proof(lot):
    return lot["rarity"]


def render(section):
    return sheet.render_text(
        sheet.Document(name="Synthetic", status="", facts=[], sections=[section]), lang=i18n.lang("fr")
    )


def test_native_p0_proves_two_cycles_and_no_single_commodity_basket(received):
    result = rare_cycle_counts.summarize(received)
    assert result == rare_cycle_counts.CycleCounts(2, 2, False)
    assert received["basket_observations"]["coverage"]["basket_count"] == 0
    assert all(proof(lot)["status"] == "explicit" for lot in received["lots"])


def test_market_and_rarity_unknown_do_not_erase_owner_cycles(received):
    for lot in received["lots"]:
        lot["market_id"] = None
        lot["rarity"]["value"] = None
        lot["rarity"]["status"] = "unavailable"
    assert rare_cycle_counts.summarize(received) == rare_cycle_counts.CycleCounts(2, 0, False)


@pytest.mark.parametrize("kind", ["late", "conflict", "missing", "bad_reference", "different_market"])
def test_each_unqualified_endpoint_only_removes_cycles_using_it(received, kind):
    lot = received["lots"][0]
    if kind == "late":
        lot["rarity"]["relation"] = "after"
    elif kind == "conflict":
        lot["rarity"]["status"] = "conflict"
    elif kind == "missing":
        lot["rarity"]["observations"] = []
    elif kind == "bad_reference":
        lot["rarity"]["sha256s"] = ["0" * 64]
    else:
        lot["market_id"] = 999
    assert rare_cycle_counts.summarize(received) == rare_cycle_counts.CycleCounts(2, 1, False)


def test_equivalent_instants_and_unknown_neighbor_keep_native_proof(received):
    for lot in received["lots"]:
        item = proof(lot)
        item["observed_at"] = item["observed_at"].replace(".000000Z", "Z")
        neighbor = deepcopy(item["observations"][0])
        neighbor.update(snapshot_id=99, sha256="a" * 64, status="missing", value=None)
        item["observations"].append(neighbor)
        item["snapshot_ids"].append(99)
        item["sha256s"].append("a" * 64)
    assert rare_cycle_counts.summarize(received) == rare_cycle_counts.CycleCounts(2, 2, False)


def test_one_snapshot_with_conflicting_hashes_is_not_qualified(received):
    item = proof(received["lots"][0])
    item["snapshot_ids"].append(item["snapshot_ids"][0])
    item["sha256s"].append("f" * 64 if item["sha256s"][0] != "f" * 64 else "e" * 64)
    assert rare_cycle_counts.summarize(received) == rare_cycle_counts.CycleCounts(2, 1, False)


def test_same_snapshot_explicitly_contradicted_is_not_qualified(received):
    item = proof(received["lots"][0])
    contradiction = deepcopy(item["observations"][0])
    contradiction["value"] = False
    item["observations"].append(contradiction)
    assert rare_cycle_counts.summarize(received) == rare_cycle_counts.CycleCounts(2, 1, False)


@pytest.mark.parametrize("status", ["explicit", "conflict", "budget_exhausted", "missing", "invalid"])
def test_referenced_neighbor_status_follows_native_conflict_policy(received, status):
    item = proof(received["lots"][0])
    neighbor = deepcopy(item["observations"][0])
    neighbor.update(snapshot_id=99, sha256="a" * 64, status=status, value=False if status == "explicit" else None)
    item["observations"].append(neighbor)
    item["snapshot_ids"].append(99)
    item["sha256s"].append("a" * 64)
    expected = 2 if status in ("missing", "invalid") else 1
    assert rare_cycle_counts.summarize(received) == rare_cycle_counts.CycleCounts(2, expected, False)


@pytest.mark.parametrize("language", ["fr", "en"])
def test_complete_document_displays_both_counts_in_each_language(received, language):
    sections = local_activity_present.details(
        [received, {"activity_key": "powerplay_cz", "reason_codes": []}], lang=i18n.lang(language)
    )
    text = sheet.render_text(
        sheet.Document(name="Synthetic", status="", facts=[], sections=sections), lang=i18n.lang(language)
    )
    if language == "fr":
        assert "2 cycles complets de vente à vente" in text
        assert "Parmi eux, 2 remplissent les deux critères." in text
    else:
        assert "2 complete sale-to-sale cycles" in text
        assert "Of these, 2 meet both criteria." in text


def test_duplicate_pairs_are_strictly_typed_and_conflicts_refused(received):
    cycle = received["cycles"][0]
    received["cycles"].append(deepcopy(cycle))
    assert rare_cycle_counts.summarize(received) == rare_cycle_counts.CycleCounts(2, 2, True)
    received["cycles"][-1]["complete"] = 1
    assert rare_cycle_counts.summarize(received) is None


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        ("fr", "Pour ce compte de cycles, les ventes ou cycles répétés ne sont comptés qu’une fois."),
        ("en", "For this cycle count, duplicate sales or cycles are counted only once."),
    ],
)
def test_duplicate_note_is_scoped_to_cycle_count(received, language, expected):
    received["cycles"].append(deepcopy(received["cycles"][0]))
    section = sheet.Section("Synthetic")
    local_activity_present._rare_details(received, section, lang=i18n.lang(language))
    text = sheet.render_text(
        sheet.Document(name="Synthetic", status="", facts=[], sections=[section]), lang=i18n.lang(language)
    )
    assert expected in text
    assert rare_cycle_counts.summarize(received) == rare_cycle_counts.CycleCounts(2, 2, True)


def test_conflicting_lot_and_reused_end_are_not_silently_counted(received):
    received["lots"][0]["market_id"] = 1
    received["lots"].append(deepcopy(received["lots"][0]))
    received["lots"][-1]["market_id"] = True
    assert rare_cycle_counts.summarize(received) is None


def test_same_final_sale_with_two_starts_is_unavailable(received):
    received["cycles"].append(deepcopy(received["cycles"][1]))
    received["cycles"][-1]["start_sale_event_id"] = received["cycles"][0]["start_sale_event_id"]
    assert rare_cycle_counts.summarize(received) is None


def test_overlapping_commodities_are_observations_not_physical_trip_counts(received):
    first, last = deepcopy(received["lots"][:2])
    first["sale_event_id"], last["sale_event_id"] = 8001, 8002
    first["commodity"] = last["commodity"] = "synthetic_other"
    first["rarity"] = last["rarity"] = {}
    received["lots"].extend((first, last))
    cycle = deepcopy(received["cycles"][0])
    cycle["start_sale_event_id"], cycle["end_sale_event_id"] = 8001, 8002
    cycle["source_refs"][-1] = 8002
    received["cycles"].append(cycle)
    assert rare_cycle_counts.summarize(received) == rare_cycle_counts.CycleCounts(3, 2, False)


@pytest.mark.parametrize("field", ["lots", "cycles", "coverage"])
def test_missing_structure_is_unavailable_not_zero(received, field):
    del received[field]
    assert rare_cycle_counts.summarize(received) is None


def test_valid_empty_partial_and_previous_reference_keep_distinct_states(received):
    received["cycles"] = []
    received["coverage"]["complete"] = False
    received["coverage"]["reasons"] = ["event_limit"]
    assert rare_cycle_counts.summarize(received) == rare_cycle_counts.CycleCounts(0, 0, False)
    stale = historical_references([received], reason="reader_failed")[0]
    assert rare_cycle_counts.summarize(stale) == rare_cycle_counts.CycleCounts(0, 0, False)
    section = sheet.Section("Synthetic")
    local_activity_present._rare_details(stale, section, lang=i18n.lang("fr"))
    rendered = render(section)
    assert "Repère historique non actualisé" in rendered
    assert "Historique reçu incomplet" in rendered


def test_malformed_cycle_list_does_not_crash_the_existing_detail(received):
    received["cycles"].append({"source_refs": None, "complete": 1})
    section = sheet.Section("Synthetic")
    local_activity_present._rare_details(received, section, lang=i18n.lang("fr"))
    text = render(section)
    assert "Nombre de cycles indisponible" in text
    assert "Données incomplètes" in text
    assert "rare_alpha" in text


def test_malformed_entries_do_not_break_the_complete_document(received):
    received["cycles"].append({"source_refs": None, "complete": 1})
    received["groups"].append(None)
    received["lots"].append(7)
    sections = local_activity_present.details(
        [received, {"activity_key": "powerplay_cz", "reason_codes": []}], lang=i18n.lang("fr")
    )
    text = sheet.render_text(
        sheet.Document(name="Synthetic", status="", facts=[], sections=sections), lang=i18n.lang("fr")
    )
    assert "Nombre de cycles indisponible" in text and "Données incomplètes" in text
    assert "rare_alpha" in text


def test_malformed_labels_keep_valid_rows_in_the_complete_document(received):
    broken_group = deepcopy(received["groups"][0])
    broken_group.update(commodity=["invalid"], source_station=17, sale_station={})
    received["groups"].append(broken_group)
    broken_lot = deepcopy(received["lots"][0])
    broken_lot["commodity"] = ["invalid"]
    received["lots"].append(broken_lot)
    sections = local_activity_present.details(
        [received, {"activity_key": "powerplay_cz", "reason_codes": []}], lang=i18n.lang("fr")
    )
    text = sheet.render_text(
        sheet.Document(name="Synthetic", status="", facts=[], sections=sections), lang=i18n.lang("fr")
    )
    assert "Nombre de cycles indisponible" in text and "Données incomplètes" in text
    assert "rare_alpha" in text


def test_invalid_duration_preserves_other_rows_in_the_complete_document(received):
    received["cycles"][0]["seconds"] = "oops"
    sections = local_activity_present.details(
        [received, {"activity_key": "powerplay_cz", "reason_codes": []}], lang=i18n.lang("fr")
    )
    text = sheet.render_text(
        sheet.Document(name="Synthetic", status="", facts=[], sections=sections), lang=i18n.lang("fr")
    )
    assert "Nombre de cycles indisponible" in text and "Données incomplètes" in text
    assert "durée inconnue" in text and "rare_alpha" in text
    tables = [value for kind, value in sections[0].blocks if kind == "table"]
    assert len(tables[2].rows) == 2


def test_invalid_group_collection_preserves_sales_and_cycles_in_the_complete_document(received):
    received["groups"] = 1
    sections = local_activity_present.details(
        [received, {"activity_key": "powerplay_cz", "reason_codes": []}], lang=i18n.lang("fr")
    )
    text = sheet.render_text(
        sheet.Document(name="Synthetic", status="", facts=[], sections=sections), lang=i18n.lang("fr")
    )
    assert sections[0].title == "Détail des repères personnels"
    assert "Données incomplètes" in text and "rare_alpha" in text
    assert "2 cycles complets de vente à vente" in text


@pytest.mark.parametrize("invalid_collection", [True, False])
def test_normal_synthesis_survives_invalid_groups_and_keeps_valid_evidence(received, invalid_collection):
    if invalid_collection:
        received["groups"] = 1
    else:
        received["groups"] = [None, {}, *received["groups"]]
    data = [received, {"activity_key": "powerplay_cz", "reason_codes": []}]
    document = present.synthesis({"local_activities": data}, None, load_rules(), lang=i18n.lang("fr"))
    text = sheet.render_text(document, lang=i18n.lang("fr"))
    assert "Détail des repères personnels" in text and "Données incomplètes" in text
    assert "rare_alpha" in text and "2 cycles complets de vente à vente" in text


@pytest.mark.parametrize("kind", ["empty_refs", "wrong_final_ref", "wrong_seconds"])
def test_complete_cycles_require_native_boundaries(received, kind):
    cycle = received["cycles"][0]
    if kind == "empty_refs":
        cycle["source_refs"] = []
    elif kind == "wrong_final_ref":
        cycle["source_refs"][-1] = 99999
    else:
        cycle["seconds"] += 1
    assert rare_cycle_counts.summarize(received) is None


def test_oversized_or_cyclic_model_is_unavailable(received):
    received["cycles"] = received["cycles"] * 129
    assert rare_cycle_counts.summarize(received) is None
    received["cycles"] = []
    received["lots"][0]["cycle"] = received["lots"][0]
    assert rare_cycle_counts.summarize(received) is None
