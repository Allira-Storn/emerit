# SPDX-License-Identifier: GPL-3.0-or-later
"""Complete hand-in language, raw ordering, opaque names and exact legacy contracts."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from html import escape

import pytest

from emerit import activities, i18n, score, sheet, terms
from emerit.rules import load_rules
from tests import rules_catalogue_oracles as catalogue
from tests import rules_handins_oracles as oracle

PAIRS = [("fr", "fr"), ("en", "en"), ("en", "fr"), ("fr", "en")]


@pytest.fixture(autouse=True)
def restored_interface():
    previous = i18n.capture_interface()
    yield
    i18n.restore_interface(previous)


@pytest.mark.parametrize("code,client", PAIRS)
@pytest.mark.parametrize("profile", ["coverage", "numeric", "zero"])
def test_complete_handins_block_and_html_keep_all_literals_numbers_and_opaque_data(code, client, profile):
    language = i18n.lang(code, strict=True)
    i18n.install("en" if code == "fr" else "fr")
    calibration = oracle.calibration(profile)
    before = deepcopy(calibration)
    names = oracle.NAMES.copy()
    with terms.using(client):
        actual = activities._handins_section(calibration, names, lang=language)
    expected = oracle.expected_section(code, profile=profile)
    assert actual == expected
    assert calibration == before and names == oracle.NAMES
    assert len(actual.blocks) == 3
    table = actual.blocks[1][1]
    assert len(table.columns) == 4 and all(len(row) == 4 for row in table.rows)
    assert table.highlight == frozenset()
    document = sheet.Document("Synthetic hand-ins", "", [], [actual])
    expected_document = sheet.Document("Synthetic hand-ins", "", [], [expected])
    assert sheet.render_html_doc(document, lang=language) == sheet.render_html_doc(expected_document, lang=language)
    if profile == "coverage":
        assert [row[1] for row in table.rows[2:5]] == [oracle.OPAQUE_SYSTEM, "", "103"]
        assert all("Excluded fourth system" not in cell for row in table.rows for cell in row)
        html = sheet.render_html_doc(document, lang=language)
        assert escape(oracle.OPAQUE_KIND) in html and escape(oracle.OPAQUE_SYSTEM) in html


@pytest.mark.parametrize("code", ["fr", "en"])
@pytest.mark.parametrize("profile", ["none", "empty", "locals_only"])
def test_absence_uses_global_kind_presence_and_adds_no_handins_index_entry(settings, code, profile):
    from tests import rules_modifiers_oracles as modifiers
    from tests import rules_preamble_oracles as preamble
    from tests import rules_reboot_oracles as reboot

    calibration = {
        "none": None,
        "empty": score.Calibration(),
        "locals_only": score.Calibration(
            handin_rates={"cartography": {7: 100.0}}, handin_samples={"cartography": {7: 2}}
        ),
    }[profile]
    language = i18n.lang(code, strict=True)
    assert activities._handins_section(calibration, oracle.NAMES, lang=language) is None
    document = activities.rules_document(load_rules(), settings, calibration, navigation=True, lang=language)
    legacy = activities.rules_document(load_rules(), settings, calibration, navigation=True)
    expected = preamble.with_preamble(
        replace(
            legacy,
            sections=[
                catalogue.expected_catalogue(code, "fr")
                if section.key == "rules-catalogue"
                else modifiers.expected_section(code, "fr", power=settings.power)
                if section.key == "rules-modifiers"
                else section
                for section in legacy.sections
            ],
        ),
        code,
        settings.power,
    )
    expected = reboot.with_reboot(expected, code, "fr")
    assert document == expected
    snapshot = activities.RulesDocumentView.from_document(document, lang=language)
    assert snapshot.html == sheet.render_html_doc(expected, lang=language)
    assert snapshot.sections == tuple((section.key, section.title) for section in expected.sections)
    assert all(section.key != "rules-handins" for section in document.sections)
    assert all(key != "rules-handins" for key, _title in snapshot.sections)
    assert 'name="rules-handins"' not in snapshot.html


@pytest.mark.parametrize("code", ["fr", "en"])
@pytest.mark.parametrize("names", [None, {}], ids=["none", "empty"])
def test_absent_names_keep_numeric_address_fallbacks_and_global_zero(code, names):
    actual = activities._handins_section(oracle.calibration("fallback"), names, lang=i18n.lang(code, strict=True))
    assert actual == oracle.expected_section(code, profile="fallback")


@pytest.mark.parametrize("code", ["fr", "en"])
def test_unknown_kind_and_names_never_enter_translation_and_plural_uses_raw_counts(monkeypatch, code):
    language = i18n.lang(code, strict=True)
    original_tr, original_ntr = i18n.Lang.tr, i18n.Lang.ntr
    messages, counts = [], []

    def translated(self, text):
        if self is language:
            messages.append(text)
        return original_tr(self, text)

    def plural(self, singular, plural, count):
        if self is language:
            counts.append(count)
        return original_ntr(self, singular, plural, count)

    monkeypatch.setattr(i18n.Lang, "tr", translated)
    monkeypatch.setattr(i18n.Lang, "ntr", plural)
    actual = activities._handins_section(oracle.calibration("coverage"), oracle.NAMES, lang=language)
    assert actual == oracle.expected_section(code)
    assert oracle.OPAQUE_KIND not in messages and oracle.OPAQUE_SYSTEM not in messages
    assert "Excluded fourth system" not in messages and "103" not in messages and "" not in messages
    assert counts == [0, 12345, 1, 0, 12345, 1, 2, 0]
    assert all(type(count) is int for count in counts)


@pytest.mark.parametrize("code,client", PAIRS)
@pytest.mark.parametrize("profile", ["coverage", "numeric", "zero"])
def test_omitted_and_none_language_keep_complete_legacy_section_and_html(code, client, profile):
    i18n.install(code)
    calibration = oracle.calibration(profile)
    with terms.using(client):
        omitted = activities._handins_section(calibration, oracle.NAMES)
        explicit_none = activities._handins_section(calibration, oracle.NAMES, lang=None)
    expected = oracle.expected_section("fr", profile=profile, legacy=True)
    assert omitted == explicit_none == expected
    actual_document = sheet.Document("Synthetic legacy hand-ins", "", [], [omitted])
    expected_document = sheet.Document("Synthetic legacy hand-ins", "", [], [expected])
    assert sheet.render_html_doc(actual_document) == sheet.render_html_doc(expected_document)
    actual_document = replace(actual_document, sections=[replace(omitted, key="rules-handins")])
    expected_document = replace(expected_document, sections=[replace(expected, key="rules-handins")])
    assert activities.RulesDocumentView.from_document(actual_document) == activities.RulesDocumentView.from_document(
        expected_document, lang=None
    )


@pytest.mark.parametrize("code,client", PAIRS)
def test_omitted_and_none_language_keep_complete_legacy_rules_document_with_present_handins(settings, code, client):
    i18n.install(code)
    rules = load_rules()
    calibration = catalogue.calibration("measured")
    with terms.using(client):
        omitted = activities.rules_document(rules, settings, calibration, {}, navigation=True)
        explicit_none = activities.rules_document(rules, settings, calibration, {}, navigation=True, lang=None)
    assert omitted == explicit_none
    expected_handins = oracle.expected_section("fr", profile="measured", legacy=True, key="rules-handins")
    assert [section for section in omitted.sections if section.key == "rules-handins"] == [expected_handins]
    snapshot = activities.RulesDocumentView.from_document(omitted)
    assert snapshot == activities.RulesDocumentView.from_document(explicit_none, lang=None)
    assert snapshot.html == sheet.render_html_doc(explicit_none)
    assert snapshot.sections == tuple((section.key, section.title) for section in explicit_none.sections)


@pytest.mark.parametrize("code,client", PAIRS)
def test_captured_handins_snapshot_needs_no_global_language_and_keeps_whole_html(monkeypatch, code, client):
    language = i18n.lang(code, strict=True)
    expected = sheet.Document(
        "Synthetic captured hand-ins", "", [], [oracle.expected_section(code, key="rules-handins")]
    )
    expected_html = sheet.render_html_doc(expected, lang=language)

    def forbidden(*args, **kwargs):
        raise AssertionError("The hand-in section must use its captured language")

    i18n.install("en" if code == "fr" else "fr")
    with terms.using(client), monkeypatch.context() as captured:
        for name in ("lang", "interface", "tr", "ntr", "install", "restore_interface"):
            captured.setattr(i18n, name, forbidden)
        section = activities._handins_section(oracle.calibration("coverage"), oracle.NAMES, lang=language)
        section.key = "rules-handins"
        actual = sheet.Document("Synthetic captured hand-ins", "", [], [section])
        assert actual == expected
        received = activities.RulesDocumentView.from_document(actual, lang=language)
        assert received.html == expected_html
        assert received.sections == (("rules-handins", oracle.TITLE[code]),)
    i18n.install(code)
    terms.install("en" if client == "fr" else "fr")
    assert received.html == expected_html and received.title == expected.name
    assert activities.RulesDocumentView.from_document(actual, lang=language) == received
