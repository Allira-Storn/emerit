# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Challenge presentation boundaries without inventing a measured agent cadence."""

from copy import deepcopy

from emerit import activity_scenario_present, i18n, sheet, terms
from tests.test_agent_payment_source_details import (
    native_agent_book as native_agent_book,
)
from tests.test_agent_payment_source_details import (
    received_plan,
)


def render(plan):
    section = sheet.Section("Synthetic independent payment preview")
    activity_scenario_present._plan_details("power_kills", plan, section)
    assert all(kind in {"p", "note", "strong"} for kind, _text in section.blocks)
    return section, "\n".join(text for _kind, text in section.blocks)


def test_preview_keeps_received_order_even_when_ids_and_dates_disagree(native_agent_book):
    plan = received_plan(native_agent_book)
    native = plan["unit_sources"][0]
    # These are deliberately artificial presentation inputs, not derived rows.
    plan["unit_sources"] = [
        {**native, "event_id": identity, "at": at}
        for identity, at in (
            (408, "2026-09-14T19:31:10Z"),
            (107, "2026-09-14T19:35:10Z"),
            (306, "2026-09-14T19:32:10Z"),
            (205, "2026-09-14T19:39:10Z"),
            (504, "2026-09-14T19:36:10Z"),
        )
    ]
    original = deepcopy(plan)
    section, text = render(plan)
    shown = [value for _kind, value in section.blocks if "entrée de journal " in value]
    assert len(shown) == 3
    for identity, value in zip((408, 107, 306), shown, strict=True):
        assert f"entrée de journal {identity}" in value
    assert "entrée de journal 205" not in text and "entrée de journal 504" not in text
    assert "Paiements affichés : 3 sur 5 retenus." in text
    assert "2 autres paiements non affichés." in text
    assert plan == original and plan["merits_per_hour"] is None


def test_missing_source_fields_are_unknown_and_never_a_zero_payment(native_agent_book):
    plan = received_plan(native_agent_book)
    plan["unit_sources"] = [{"at": None, "event_id": None, "merits_event_id": None, "merits": None}]
    original = deepcopy(plan)
    section, _text = render(plan)
    line = next(value for _kind, value in section.blocks if "entrée de journal " in value)
    assert "entrée de journal inconnue" in line
    assert "référence de mérites indisponible dans ces relevés" in line
    assert "0 mérites" not in line and "entrée de journal 0" not in line and "référence de mérites 0" not in line
    assert plan == original and plan["unit"] == original["unit"]


def test_truthy_nonboolean_rank_flag_does_not_claim_documented_measurement(native_agent_book):
    plan = received_plan(native_agent_book)
    plan["ranks"] = [{"rank": "Master", "merits": 311, "measured_rank": 1}]
    original = deepcopy(plan)
    section, _text = render(plan)
    line = next(value for _kind, value in section.blocks if "Gain conditionnel" in value)
    assert "Gain extrapolé selon la règle" in line
    assert "Rang couvert par les mesures documentées de la règle" not in line
    assert plan == original


def test_refused_plan_cannot_render_leftover_payment_or_rule_provenance(native_agent_book):
    plan = received_plan(native_agent_book)
    plan.update(status="unknown", ranks=[], unit=None, reasons=["local_unit_row_limit"])
    plan["law_source"] = "SYNTHETIC old rule must not certify this refusal"
    original = deepcopy(plan)
    _section, text = render(plan)
    assert "Aucun gain local exploitable" in text
    assert "SYNTHETIC old rule" not in text
    assert "entrée de journal " not in text and "Aperçu des paiements" not in text
    assert plan == original


def test_english_detail_translates_the_actual_received_rule_citation(native_agent_book):
    plan = received_plan(native_agent_book)
    original = deepcopy(plan)
    french = plan["law_source"]
    assert french == native_agent_book["rules"].power_kills.source and french
    old_language, old_terms = i18n.current(), terms.current()
    try:
        assert i18n.install("en") == "en"
        terms.install("en")
        english = i18n.tr(french)
        assert english and english != french
        _section, text = render(plan)
        assert english in text and french not in text
        assert plan == original
    finally:
        i18n.install(old_language)
        terms.install(old_terms)
