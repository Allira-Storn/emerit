# SPDX-License-Identifier: GPL-3.0-or-later
"""Complete modifier language, literal formats, helper defaults and legacy ownership."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace

import pytest

from emerit import activities, i18n, sheet, terms
from tests import rules_modifiers_oracles as oracle

PAIRS = [("fr", "fr"), ("en", "en"), ("en", "fr"), ("fr", "en")]
PROFILES = ["shipped", "numbers", "tiny", "empty"]


@pytest.fixture(autouse=True)
def restored_interface():
    previous = i18n.capture_interface()
    yield
    i18n.restore_interface(previous)


@pytest.mark.parametrize("code,client", PAIRS)
@pytest.mark.parametrize("profile", PROFILES)
@pytest.mark.parametrize("navigation", [False, True])
def test_complete_modifier_section_all_thirteen_rows_formats_metadata_and_html(code, client, profile, navigation):
    language = i18n.lang(code, strict=True)
    i18n.install("en" if code == "fr" else "fr")
    rules = oracle.profile_rules(profile)
    before = deepcopy(rules)
    with terms.using(client):
        actual = activities._modifiers_section(rules, "Arissa Lavigny-Duval", navigation=navigation, lang=language)
    expected = oracle.expected_section(code, client, profile=profile, navigation=navigation)
    assert actual == expected and rules == before
    assert [kind for kind, _value in actual.blocks] == ["table", "note"]
    table = actual.blocks[0][1]
    assert len(table.rows) == 13 and len(table.columns) == 4 and all(len(row) == 4 for row in table.rows)
    assert table.numeric == table.strong == table.highlight == table.muted == frozenset()
    assert table.key == "" and table.annotations == ()
    document = sheet.Document("Synthetic modifiers", "", [], [actual])
    expected_document = sheet.Document("Synthetic modifiers", "", [], [expected])
    assert sheet.render_html_doc(document, lang=language) == sheet.render_html_doc(expected_document, lang=language)
    if navigation:
        snapshot = activities.RulesDocumentView.from_document(document, lang=language)
        assert snapshot.sections == (("rules-modifiers", oracle.TITLE[code]),)
        assert snapshot.html == sheet.render_html_doc(expected_document, lang=language)


@pytest.mark.parametrize("code,client", PAIRS)
@pytest.mark.parametrize("power", oracle.POWERS, ids=["none", "empty", "vowel", "consonant", "opaque"])
def test_shipped_modifier_block_keeps_power_specific_focus_and_absent_power_zero(code, client, power):
    language = i18n.lang(code, strict=True)
    i18n.install("en" if code == "fr" else "fr")
    with terms.using(client):
        actual = activities._modifiers_section(oracle.profile_rules("shipped"), power, navigation=True, lang=language)
    assert actual == oracle.expected_section(code, client, power=power)
    rows = actual.blocks[0][1].rows
    assert rows[3][0].count("⌖") == 1
    if power in (None, ""):
        assert [rows[index][2] for index in (2, 3, 4)] == (["+0 %"] * 3 if code == "fr" else ["+0%"] * 3)
    if power == oracle.OPAQUE_POWER:
        assert oracle.OPAQUE_POWER in rows[3][0]


@pytest.mark.parametrize("code,client", PAIRS)
@pytest.mark.parametrize("profile", PROFILES)
@pytest.mark.parametrize("navigation", [False, True])
def test_omitted_and_none_language_keep_complete_legacy_modifier_model_and_html(code, client, profile, navigation):
    i18n.install(code)
    rules = oracle.profile_rules(profile)
    with terms.using(client):
        omitted = activities._modifiers_section(rules, "Arissa Lavigny-Duval", navigation=navigation)
        explicit_none = activities._modifiers_section(rules, "Arissa Lavigny-Duval", navigation=navigation, lang=None)
    expected = oracle.expected_section("fr", client, profile=profile, navigation=navigation, legacy=True)
    assert omitted == explicit_none == expected
    actual_document = sheet.Document("Synthetic legacy modifiers", "", [], [omitted])
    expected_document = sheet.Document("Synthetic legacy modifiers", "", [], [expected])
    assert sheet.render_html_doc(actual_document) == sheet.render_html_doc(expected_document)


@pytest.mark.parametrize("code,client", PAIRS)
def test_whole_legacy_rules_document_stays_exact_with_omitted_and_none_language(settings, code, client):
    i18n.install(code)
    rules = oracle.profile_rules("shipped")
    with terms.using(client):
        omitted = activities.rules_document(rules, settings, navigation=True)
        explicit_none = activities.rules_document(rules, settings, navigation=True, lang=None)
    assert omitted == explicit_none
    expected = oracle.expected_section("fr", client, power=settings.power, legacy=True)
    assert [section for section in omitted.sections if section.key == "rules-modifiers"] == [expected]
    snapshot = activities.RulesDocumentView.from_document(omitted)
    assert snapshot == activities.RulesDocumentView.from_document(explicit_none, lang=None)
    assert snapshot.html == sheet.render_html_doc(explicit_none)


@pytest.mark.parametrize("code", ["fr", "en"])
@pytest.mark.parametrize(
    "hour,confirmed,clock", [(0, False, "00:00"), (7.5, True, "07:30"), (7.5, False, "07:30"), (12.25, True, "12:15")]
)
def test_focus_helper_uses_complete_confirmed_message_and_exact_fractional_UTC_clock(code, hour, confirmed, clock):
    rules = oracle.profile_rules("shipped")
    rules = replace(rules, focus=replace(rules.focus, change_hour_utc=hour, change_hour_confirmed=confirmed))
    assert activities._focus_rule(rules, lang=i18n.lang(code, strict=True)) == oracle.FOCUS_RULE[code][
        confirmed
    ].format(clock)
    expected_legacy = oracle.FOCUS_RULE["fr"][confirmed].format(clock)
    assert activities._focus_rule(rules) == activities._focus_rule(rules, lang=None) == expected_legacy


@pytest.mark.parametrize("code", ["fr", "en"])
@pytest.mark.parametrize(
    "table,fr,en",
    [
        (None, "non chiffrée", "not quantified"),
        ({}, "non chiffrée", "not quantified"),
        ({"larger": 3.0, "zero": 0.0}, "jusqu'à ×0", "down to ×0"),
        ({"larger": 3.0, "negative_zero": -0.0}, "jusqu'à ×-0", "down to ×-0"),
        ({"larger": 2.0, "minimum": 0.0000123456789}, "jusqu'à ×1,23457e-05", "down to ×1.23457e-05"),
    ],
)
def test_minimum_helper_keeps_missing_zero_sign_and_general_precision_with_local_context(code, table, fr, en):
    rules = oracle.profile_rules("shipped")
    rules = replace(rules, score=replace(rules.score, penalties={} if table is None else {"ssp": table}))
    language = i18n.lang(code, strict=True)
    assert activities._lowest(rules, "ssp", lang=language) == (fr if code == "fr" else en)
    assert activities._lowest(rules, "ssp") == activities._lowest(rules, "ssp", lang=None) == fr
    if code == "en":
        assert language.tr("non chiffrée") == "not estimated"
        assert language.pgettext("rules-modifiers-minimum", "non chiffrée") == "not quantified"


@pytest.mark.parametrize("code,client", PAIRS)
@pytest.mark.parametrize("kind", ["ssp", "bfp"])
def test_penalty_helper_preserves_independent_client_casing_and_legacy_capitalisation(code, client, kind):
    i18n.install("en" if code == "fr" else "fr")
    with terms.using(client):
        assert activities._penalty_name(kind, lang=i18n.lang(code, strict=True)) == oracle.PENALTY_NAMES[client][kind]
        expected_legacy = (
            {"ssp": "Pénalité de force du système (SSP)", "bfp": "Pénalité au-delà de la ligne de front (BFP)"}[kind]
            if client == "fr"
            else oracle.PENALTY_NAMES[client][kind]
        )
        assert activities._penalty_name(kind) == activities._penalty_name(kind, lang=None) == expected_legacy


@pytest.mark.parametrize("code,client", PAIRS)
@pytest.mark.parametrize("profile", PROFILES)
def test_carrier_helper_keeps_zero_single_multiple_order_and_conditional_opaque_suffix(code, client, profile):
    rules = oracle.profile_rules(profile)
    with terms.using(client):
        actual = activities._carrier_proof(rules, lang=i18n.lang(code, strict=True))
        assert actual == oracle.carrier_expected(code, client, profile)
        legacy = activities._carrier_proof(rules)
        assert (
            legacy
            == activities._carrier_proof(rules, lang=None)
            == oracle.carrier_expected("fr", client, profile, legacy=True)
        )
    if profile == "numbers":
        assert oracle.OPAQUE_POWER not in actual
    if profile == "tiny":
        assert oracle.OPAQUE_POWER in actual and oracle.OPAQUE_OTHER in actual


@pytest.mark.parametrize("code,client", PAIRS)
def test_modifier_composition_and_whole_snapshot_require_no_global_language(monkeypatch, code, client):
    language = i18n.lang(code, strict=True)
    rules = oracle.profile_rules("shipped")
    expected = sheet.Document("Synthetic captured modifiers", "", [], [oracle.expected_section(code, client)])
    expected_html = sheet.render_html_doc(expected, lang=language)
    i18n.install("en" if code == "fr" else "fr")

    def forbidden(*args, **kwargs):
        raise AssertionError("Modifiers must use the exact captured Lang")

    with terms.using(client), monkeypatch.context() as captured:
        for name in ("lang", "interface", "tr", "ntr", "install", "restore_interface"):
            captured.setattr(i18n, name, forbidden)
        section = activities._modifiers_section(rules, "Arissa Lavigny-Duval", navigation=True, lang=language)
        document = sheet.Document("Synthetic captured modifiers", "", [], [section])
        assert document == expected
        snapshot = activities.RulesDocumentView.from_document(document, lang=language)
        assert snapshot.html == expected_html and snapshot.sections == (("rules-modifiers", oracle.TITLE[code]),)
