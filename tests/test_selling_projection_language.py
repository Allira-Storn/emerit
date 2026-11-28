# SPDX-License-Identifier: GPL-3.0-or-later
"""The compact sale retains captured content and its existing typed identities."""

from copy import deepcopy

import pytest

from emerit import i18n, sheet
from emerit.app import present


@pytest.fixture(autouse=True)
def restore_interface():
    previous = i18n.current()
    yield
    i18n.install(previous)


def captured_document():
    section = sheet.Section("Captured sale", key="selling")
    section.strong(sheet.BlockText("Selected A", "selling_retained"))
    section.strong(sheet.BlockText("Restriction A", "selling_restriction"))
    section.note(sheet.BlockText("Restriction detail A", "selling_restriction_detail"))
    section.table(
        sheet.Table(
            ("Commodity A", "Merits/t A", "Presence A", "Method A", "Best buyer A", "Other buyers A"),
            [["Platinum A", "17", "Observed A", "Laser A", "Buyer A", "Buyer B"]],
            numeric=frozenset({1}),
            strong=frozenset({4}),
            highlight=frozenset({0}),
            key="selling_commodities",
            annotations=(sheet.BlockText("Rearm A", "selling_rearm"),),
        )
    )
    section.note("Other facts A")
    section.note(
        sheet.BlockText(
            "All station facts A",
            "stations",
            (
                sheet.BlockText("Profile pad A", "selling_profile_pad"),
                sheet.BlockText("Carrier scope A", "selling_carrier_scope"),
            ),
        )
    )
    return sheet.Document("", "", [], [section], kind="sheet")


@pytest.mark.parametrize("ui,global_ui", [("en", "fr"), ("fr", "en")])
def test_complete_compact_projection_uses_a_and_preserves_six_column_source(ui, global_ui):
    document = captured_document()
    before = deepcopy(document)
    i18n.install(global_ui)
    reference = sheet.FacetReference(42, 3, "Captured Markets link A")
    language = i18n.lang(ui)
    projected = present.here_facets({"sheet": document}, only="mining", selling_reference=reference, lang=language)
    section = sheet.section_by_key(projected["mining"], "selling")
    price = (
        "The price selected by the evaluation may differ from the quotes recorded in Markets."
        if ui == "en"
        else "Le prix retenu par l'évaluation peut différer des cotes relevées dans Marchés."
    )
    assert section.title == "Captured sale"
    assert section.blocks == [
        ("strong", sheet.BlockText("Selected A", "selling_retained")),
        ("strong", sheet.BlockText("Restriction A", "selling_restriction")),
        ("note", sheet.BlockText("Restriction detail A", "selling_restriction_detail")),
        ("note", sheet.BlockText("Rearm A", "selling_rearm")),
        ("note", sheet.BlockText("Profile pad A", "selling_profile_pad")),
        ("note", sheet.BlockText("Carrier scope A", "selling_carrier_scope")),
        ("note", price),
        ("facet", reference),
        (
            "table",
            sheet.Table(
                ("Commodity A", "Merits/t A", "Presence A", "Method A"),
                [["Platinum A", "17", "Observed A", "Laser A"]],
                numeric=frozenset({1}),
                strong=frozenset(),
                highlight=frozenset({0}),
                key="selling_commodities",
                annotations=(sheet.BlockText("Rearm A", "selling_rearm"),),
            ),
        ),
        ("note", "Other facts A"),
    ]
    assert [payload.key for _kind, payload in section.blocks if isinstance(payload, sheet.BlockText)] == [
        "selling_retained",
        "selling_restriction",
        "selling_restriction_detail",
        "selling_rearm",
        "selling_profile_pad",
        "selling_carrier_scope",
    ]
    compact_table = next(payload for kind, payload in section.blocks if kind == "table")
    assert [annotation.key for annotation in compact_table.annotations] == ["selling_rearm"]
    assert document == before
    details = present.station_details(document)
    assert details.state == "present" and details.block == before.sections[0].blocks[-1][1]
    assert details.block.key == "stations"
    assert [annotation.key for annotation in details.block.annotations] == [
        "selling_profile_pad",
        "selling_carrier_scope",
    ]
    full = present.here_facets({"sheet": document}, only="mining", lang=language)["mining"]
    assert full.sections[0] == before.sections[0]
    assert len(next(payload for kind, payload in full.sections[0].blocks if kind == "table").columns) == 6
    html = present.facet_html(projected["mining"], "mining", lang=language)
    assert "Buyer A" not in html and "Buyer B" not in html
    assert reference.href.replace("&", "&amp;") in html


def test_lang_absent_calls_keep_the_original_projection_protocol(monkeypatch):
    document = captured_document()
    reference = sheet.FacetReference(42, 3, "Captured link")
    calls = []
    original = present._selling_projection

    def old_call_shape(section, received_reference):
        calls.append((section, received_reference))
        return original(section, received_reference)

    monkeypatch.setattr(present, "_selling_projection", old_call_shape)
    present.here_facets({"sheet": document}, only="mining", selling_reference=reference)
    assert len(calls) == 1 and calls[0][1] is reference


def test_lang_absent_facet_leaf_receives_no_new_keyword(monkeypatch):
    document = captured_document()
    calls = []
    original = present._facet_section

    def old_call_shape(key, section, reference=None):
        calls.append((key, section, reference))
        return original(key, section, reference)

    monkeypatch.setattr(present, "_facet_section", old_call_shape)
    result = present.here_facets({"sheet": document}, only="mining")
    assert len(calls) == 1 and calls[0][0] == "selling"
    assert result["mining"].sections[0] == document.sections[0]
