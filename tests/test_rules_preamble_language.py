# SPDX-License-Identifier: GPL-3.0-or-later
"""Complete preambles, opaque power values and unchanged document ownership."""

from __future__ import annotations

from dataclasses import replace
from html import escape

import pytest

from emerit import activities, i18n, sheet, terms
from emerit.rules import load_rules, parse_rules
from tests import rules_catalogue_oracles as catalogue
from tests import rules_preamble_oracles as oracle
from tests import test_rules_yields_language as yields

PAIRS = [("fr", "fr"), ("en", "en"), ("en", "fr"), ("fr", "en")]


@pytest.fixture(autouse=True)
def restored_interface():
    previous = i18n.capture_interface()
    yield
    i18n.restore_interface(previous)


def expected_sections_without_ethos(legacy, code, client, with_ranges):
    """Reuse admitted D409/D410 oracles under the declared empty-ethos fixture."""
    section = catalogue.expected_catalogue(code, client, ranges="d409" if with_ranges else "none")
    kind, table = section.blocks[1]
    rows = [[*row[:3], "-", *row[4:]] for row in table.rows]
    section.blocks[1] = (kind, replace(table, rows=rows))
    return [
        section
        if old.key == "rules-catalogue"
        else yields.expected_section(code, client, key="rules-yields")
        if old.key == "rules-yields"
        else old
        for old in legacy.sections
    ]


@pytest.mark.parametrize("code,client", PAIRS)
@pytest.mark.parametrize("power", [None, oracle.OPAQUE_POWER], ids=["absent", "opaque"])
@pytest.mark.parametrize("with_ranges", [False, True])
def test_complete_preamble_and_all_html_use_captured_language_without_changing_other_blocks(
    settings, code, client, power, with_ranges
):
    from tests import rules_modifiers_oracles as modifiers
    from tests import rules_reboot_oracles as reboot

    language = i18n.lang(code, strict=True)
    i18n.install("en" if code == "fr" else "fr")
    # All ethos effects are explicitly absent in this pure profile, independent of the opaque power value.
    rules = replace(load_rules(), ethos_powers={})
    settings = replace(settings, power=power)
    ranges = yields.RANGES if with_ranges else None
    with terms.using(client):
        legacy = activities.rules_document(rules, settings, ranges=ranges, navigation=True)
        actual = activities.rules_document(rules, settings, ranges=ranges, navigation=True, lang=language)
    expected = oracle.with_preamble(
        replace(legacy, sections=expected_sections_without_ethos(legacy, code, client, with_ranges)), code, power
    )
    expected = replace(
        expected,
        sections=[
            modifiers.expected_section(code, client, power=power) if section.key == "rules-modifiers" else section
            for section in expected.sections
        ],
    )
    expected = reboot.with_reboot(expected, code, client)
    assert actual == expected
    assert (actual.name, actual.status, actual.facts) == oracle.expected_preamble(code, power)
    assert tuple(fact.key for fact in actual.facts) == ("power", "pledge", "scale", "source")
    assert actual.kind == legacy.kind == ""
    assert actual.facts[0].value == (oracle.TEXT[code]["power_absent"] if power is None else power)
    for before, after in zip(legacy.sections, actual.sections, strict=True):
        if before.key not in {"rules-catalogue", "rules-yields", "rules-modifiers", reboot.KEY}:
            assert after == before
    received = activities.RulesDocumentView.from_document(actual, lang=language)
    assert received.title == expected.name
    assert received.sections == tuple((section.key, section.title) for section in expected.sections)
    assert received.html == sheet.render_html_doc(expected, lang=language)
    assert bool(any(key == "rules-yields" for key, _title in received.sections)) is with_ranges
    if power is not None:
        assert escape(power) in received.html
        assert power not in received.html


@pytest.mark.parametrize("code", ["fr", "en"])
@pytest.mark.parametrize("power,expected_power", [("", None), ("   ", "   ")], ids=["empty", "spaces"])
def test_power_fallback_preserves_existing_truthiness_and_does_not_strip(settings, code, power, expected_power):
    language = i18n.lang(code, strict=True)
    i18n.install("en" if code == "fr" else "fr")
    actual = activities.rules_document(load_rules(), replace(settings, power=power), lang=language)
    expected = oracle.expected_preamble(code, power)
    assert (actual.name, actual.status, actual.facts) == expected
    assert actual.facts[0].value == (oracle.TEXT[code]["power_absent"] if expected_power is None else expected_power)


@pytest.mark.parametrize("code", ["fr", "en"])
@pytest.mark.parametrize("power", [None, "", "   ", oracle.OPAQUE_POWER], ids=["none", "empty", "spaces", "opaque"])
def test_omitted_and_none_language_keep_entire_legacy_preamble_document_and_html(settings, code, power):
    i18n.install(code)
    rules = load_rules()
    settings = replace(settings, power=power)
    with terms.using("en"):
        omitted = activities.rules_document(rules, settings, ranges=yields.RANGES, navigation=True)
        explicit_none = activities.rules_document(rules, settings, ranges=yields.RANGES, navigation=True, lang=None)
    assert omitted == explicit_none
    assert (omitted.name, omitted.status, omitted.facts) == oracle.expected_preamble("fr", power, legacy=True)
    assert activities.RulesDocumentView.from_document(omitted) == activities.RulesDocumentView.from_document(
        explicit_none, lang=None
    )
    assert activities.RulesDocumentView.from_document(omitted).html == sheet.render_html_doc(explicit_none)


@pytest.mark.parametrize("code", ["fr", "en"])
def test_owned_preamble_snapshot_keeps_its_title_and_facts_after_global_language_changes(settings, code):
    language = i18n.lang(code, strict=True)
    rules = load_rules()
    settings = replace(settings, power=oracle.OPAQUE_POWER)
    with terms.using("en" if code == "fr" else "fr"):
        document = activities.rules_document(rules, settings, navigation=True, lang=language)
    expected_name, expected_status, expected_facts = oracle.expected_preamble(code, oracle.OPAQUE_POWER)
    assert (document.name, document.status, document.facts) == (expected_name, expected_status, expected_facts)
    expected_html = sheet.render_html_doc(document, lang=language)
    received = activities.RulesDocumentView.from_document(document, lang=language)
    i18n.install("en" if code == "fr" else "fr")
    terms.install(code)
    assert (document.name, document.status, document.facts) == (expected_name, expected_status, expected_facts)
    assert received.title == expected_name and received.html == expected_html
    assert activities.RulesDocumentView.from_document(document, lang=language) == received


@pytest.mark.parametrize(
    "code, expected",
    [
        (
            "fr",
            "Le délai initial est de 1 jour, puis de 4 jours par changement. Vérifie en jeu.",
        ),
        ("en", "The initial cooldown is 1 day. It then lasts 4 days for each change. Check the timer in game."),
    ],
)
def test_pledge_delay_uses_only_the_loaded_rule(settings, code, expected):
    language = i18n.lang(code, strict=True)
    rules = parse_rules({"powerplay": {"pledge_cooldown_days": [1, 4]}})
    assert rules.pledge_cooldown_days == (1, 4)
    doc = activities.rules_document(
        replace(load_rules(), pledge_cooldown_days=rules.pledge_cooldown_days), settings, lang=language
    )
    assert doc.facts[1].value == expected
    assert expected in sheet.render_html_doc(doc, lang=language)
    assert parse_rules({}).pledge_cooldown_days is None
    old = activities.rules_document(replace(load_rules(), pledge_cooldown_days=None), settings, lang=language)
    assert [fact.key for fact in old.facts] == ["power", "scale", "source"]


@pytest.mark.parametrize("invalid", [True, 3, "3,7", [3], [3, 7, 9], [True, 7], [3, 7.0], [3, 0], [-1, 7]])
def test_pledge_delay_requires_two_positive_whole_day_counts(invalid):
    with pytest.raises(ValueError, match="pledge_cooldown_days"):
        parse_rules({"powerplay": {"pledge_cooldown_days": invalid}})
