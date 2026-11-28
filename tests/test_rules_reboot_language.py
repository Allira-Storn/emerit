# SPDX-License-Identifier: GPL-3.0-or-later
"""Complete reboot detail, local opt-in, owner conditions and exact legacy contracts."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from emerit import activities, i18n, sheet, terms
from emerit.rules import load_rules
from tests import rules_catalogue_oracles as catalogue
from tests import rules_modifiers_oracles as modifiers
from tests import rules_preamble_oracles as preamble
from tests import rules_reboot_oracles as oracle

PAIRS = [("fr", "fr"), ("en", "en"), ("fr", "en"), ("en", "fr")]


@pytest.fixture(autouse=True)
def restored_interface():
    previous = i18n.capture_interface()
    yield
    i18n.restore_interface(previous)


def render_pair(actual, expected, language):
    actual_doc = sheet.Document("Synthetic reboot", "", [], [actual])
    expected_doc = sheet.Document("Synthetic reboot", "", [], [expected])
    assert actual == expected
    assert sheet.render_html_doc(actual_doc, lang=language) == sheet.render_html_doc(expected_doc, lang=language)


@pytest.mark.parametrize("code,client", PAIRS)
@pytest.mark.parametrize("navigation", [False, True])
def test_entire_current_section_detail_five_rows_sources_and_table_metadata(settings, code, client, navigation):
    language = i18n.lang(code, strict=True)
    i18n.install("en" if code == "fr" else "fr")
    rules = load_rules()
    with terms.using(client):
        actual = activities.rules_document(rules, settings, navigation=navigation, lang=language)
    expected = oracle.expected_section(code, client, navigation=navigation)
    selected = [section for section in actual.sections if section.title == oracle.TITLE[client]]
    assert len(selected) == 1
    render_pair(selected[0], expected, language)
    table = selected[0].blocks[1][1]
    assert len(table.columns) == 3 and len(table.rows) == 5 and all(len(row) == 3 for row in table.rows)
    assert table.numeric == table.strong == table.highlight == table.muted == frozenset()
    assert table.key == "" and table.annotations == ()
    assert table.rows[-1][-1] == "-" and ord(table.rows[-1][-1]) == 45
    assert selected[0].title == oracle.TITLE[client] and "<span" not in selected[0].title
    assert selected[0].blocks[0] == ("p", oracle.DETAIL[code])


@pytest.mark.parametrize("code,client", PAIRS)
@pytest.mark.parametrize("detail", [False, True])
def test_detail_presence_and_known_empty_opaque_needs_are_complete(settings, code, client, detail):
    language = i18n.lang(code, strict=True)
    rules = load_rules()
    original = rules.activities["reboot_missions"]
    cases = [
        ((), "rien de particulier" if code == "fr" else "nothing specific"),
        (
            ("settlement", oracle.UNKNOWN, "rings"),
            oracle.NEEDS[code]["settlement"] + ", " + oracle.UNKNOWN + ", " + oracle.NEEDS[code]["rings"],
        ),
    ]
    cases.extend(((key,), value) for key, value in oracle.NEEDS[code].items())
    for needs, value in cases:
        activity = replace(original, needs=needs, detail=original.detail if detail else "")
        with terms.using(client):
            actual = activities._activity_section(activity, rules, settings, None, None, lang=language)
        expected = oracle.expected_section(code, client, detail=detail)
        expected.blocks[-1][1].rows[1][1] = value
        render_pair(actual, expected, language)


@pytest.mark.parametrize("code,client", PAIRS)
@pytest.mark.parametrize(
    "legality,passive,odyssey",
    [
        ("legal", "moderate", True),
        ("illegal", "very_low", False),
        ("reinforcement_only", "low", True),
        ("if_not_caught", "none", False),
        ("legal", "high", False),
        (oracle.UNKNOWN, oracle.NOTE, True),
    ],
)
def test_conduct_known_alternatives_and_opaque_values_keep_complete_composition(
    settings, code, client, legality, passive, odyssey
):
    rules = load_rules()
    activity = replace(rules.activities["reboot_missions"], legality=legality, passive=passive, odyssey=odyssey)
    first = oracle.LEGALITY[code].get(legality, legality)
    second = oracle.PASSIVE[code].get(passive, passive)
    value = first + ", " + second + ((", à pied" if code == "fr" else ", on foot") if odyssey else "")
    expected = oracle.expected_section(code, client)
    expected.blocks[1][1].rows[3][1] = value
    language = i18n.lang(code, strict=True)
    with terms.using(client):
        actual = activities._activity_section(activity, rules, settings, None, None, lang=language)
    render_pair(actual, expected, language)


@pytest.mark.parametrize("code,client", PAIRS)
def test_target_order_and_opaque_against_names_keep_the_existing_owner(settings, code, client):
    rules = load_rules()
    activity = replace(
        rules.activities["reboot_missions"],
        targets=("undermining", "reinforcement", "acquisition"),
        undermining_against=(oracle.OPAQUE, oracle.OTHER),
    )
    expected = oracle.expected_section(code, client)
    expected.blocks[1][1].rows[0][1] = (
        ", ".join(oracle.effect(key, client) for key in ("acquisition", "reinforcement", "undermining"))
        + ", "
        + oracle.effect("undermining", client)
        + (" contre " if code == "fr" else " against ")
        + oracle.OPAQUE
        + ", "
        + oracle.OTHER
    )
    language = i18n.lang(code, strict=True)
    with terms.using(client):
        actual = activities._activity_section(activity, rules, settings, None, None, lang=language)
    render_pair(actual, expected, language)


@pytest.mark.parametrize("code,client", PAIRS)
@pytest.mark.parametrize(
    "multiplier,power,number",
    [
        (1.23456789, oracle.OPAQUE, {"fr": "1,23457", "en": "1.23457"}),
        (12345678.9, oracle.OPAQUE, {"fr": "1,23457e+07", "en": "1.23457e+07"}),
        (-0.0, oracle.OPAQUE, {"fr": "-0", "en": "-0"}),
        (1.0, oracle.OPAQUE, None),
        (1.5, None, None),
        (1.5, "", None),
        (1.5, oracle.OTHER, None),
    ],
)
def test_ethos_uses_owner_predicate_raw_order_and_six_significant_digits(
    settings, code, client, multiplier, power, number
):
    rules = replace(
        load_rules(),
        ethos_multiplier=multiplier,
        ethos_powers={"reboot_missions": {"undermining": (oracle.OPAQUE,), "acquisition": (oracle.OPAQUE,)}},
    )
    activity = rules.activities["reboot_missions"]
    expected_value = (
        oracle.EMPTY_ETHOS[code]
        if number is None
        else "×"
        + number[code]
        + (" en " if code == "fr" else " for ")
        + oracle.effect("acquisition", client)
        + ", "
        + oracle.effect("undermining", client)
    )
    language = i18n.lang(code, strict=True)
    with terms.using(client):
        assert activities._ethos_line(activity, rules, power, lang=language) == expected_value
        actual = activities._activity_section(
            activity, rules, replace(settings, power=power), None, None, lang=language
        )
    expected = oracle.expected_section(code, client)
    expected.blocks[1][1].rows[2][1] = expected_value
    render_pair(actual, expected, language)


@pytest.mark.parametrize("code,client", PAIRS)
@pytest.mark.parametrize(
    "number,value",
    [({"fr": "1,23457", "en": "1.23457"}, 1.23456789), ({"fr": "1,23457e+07", "en": "1.23457e+07"}, 12345678.9)],
)
def test_custom_note_and_optional_vulnerability_preserve_opaque_values_order_and_source(
    settings, code, client, number, value
):
    rules = replace(
        load_rules(),
        vulnerabilities={
            oracle.OPAQUE: ("reboot_missions",),
            "Ignored": ("other",),
            oracle.OTHER: ("reboot_missions",),
        },
        vulnerability_multiplier=value,
    )
    activity = replace(rules.activities["reboot_missions"], note=oracle.NOTE)
    expected = oracle.expected_section(code, client)
    rows = expected.blocks[1][1].rows
    rows.insert(
        1,
        [
            "Conditions de lieu" if code == "fr" else "Location conditions",
            oracle.NOTE,
            "même source" if code == "fr" else "same source",
        ],
    )
    suffix = " (×" + number[code] + (" en " if code == "fr" else " for ") + oracle.effect("undermining", client) + ")"
    rows.insert(
        4,
        [
            "Puissances vulnérables" if code == "fr" else "Vulnerable powers",
            oracle.OPAQUE + ", " + oracle.OTHER + suffix,
            "liste du fichier de règles" if code == "fr" else "list from the rules file",
        ],
    )
    language = i18n.lang(code, strict=True)
    with terms.using(client):
        actual = activities._activity_section(activity, rules, settings, None, None, lang=language)
    render_pair(actual, expected, language)


@pytest.mark.parametrize("code,client", PAIRS)
def test_only_reboot_opt_in_changes_the_whole_document_and_twenty_one_other_details_stay_exact(settings, code, client):
    language = i18n.lang(code, strict=True)
    i18n.install("en" if code == "fr" else "fr")
    rules = load_rules()
    with terms.using(client):
        legacy = activities.rules_document(rules, settings, navigation=True)
        actual = activities.rules_document(rules, settings, navigation=True, lang=language)
    expected = preamble.with_preamble(
        replace(
            legacy,
            sections=[
                catalogue.expected_catalogue(code, client)
                if s.key == "rules-catalogue"
                else modifiers.expected_section(code, client, power=settings.power)
                if s.key == "rules-modifiers"
                else s
                for s in legacy.sections
            ],
        ),
        code,
        settings.power,
    )
    expected = oracle.with_reboot(expected, code, client)
    assert actual == expected
    other_keys = [s.key for s in legacy.sections if s.key.startswith("rules-activity-") and s.key != oracle.KEY]
    assert len(other_keys) == 21
    for old, new in zip(legacy.sections, actual.sections, strict=True):
        if old.key in other_keys:
            assert new == old
    snapshot = activities.RulesDocumentView.from_document(actual, lang=language)
    assert snapshot.html == sheet.render_html_doc(expected, lang=language)
    assert snapshot.sections == tuple((s.key, s.title) for s in expected.sections)
    assert dict(snapshot.sections)[oracle.KEY] == oracle.TITLE[client]
    with terms.using(client):
        for key, activity in rules.activities.items():
            if key != "reboot_missions":
                assert activities._activity_section(
                    activity, rules, settings, None, None, lang=language
                ) == activities._activity_section(activity, rules, settings, None, None)


@pytest.mark.parametrize("code,client", PAIRS)
@pytest.mark.parametrize("navigation", [False, True])
def test_omitted_and_none_language_keep_complete_legacy_section_document_and_html(settings, code, client, navigation):
    i18n.install(code)
    rules = load_rules()
    expected = oracle.expected_section(code, client, legacy=True)
    with terms.using(client):
        omitted = activities._activity_section(rules.activities["reboot_missions"], rules, settings, None, None)
        none = activities._activity_section(rules.activities["reboot_missions"], rules, settings, None, None, lang=None)
        legacy = activities.rules_document(rules, settings, navigation=navigation)
        explicit_none = activities.rules_document(rules, settings, navigation=navigation, lang=None)
        assert (
            activities._ethos_line(rules.activities["reboot_missions"], rules, settings.power)
            == activities._ethos_line(rules.activities["reboot_missions"], rules, settings.power, lang=None)
            == oracle.EMPTY_ETHOS["fr"]
        )
    assert omitted == none == expected
    render_pair(omitted, expected, None)
    assert explicit_none == legacy
    assert sheet.render_html_doc(explicit_none) == sheet.render_html_doc(legacy)
    if navigation:
        assert activities.RulesDocumentView.from_document(
            explicit_none, lang=None
        ) == activities.RulesDocumentView.from_document(legacy)


@pytest.mark.parametrize("code,client", PAIRS)
def test_captured_language_never_translates_title_unknown_values_or_custom_note(settings, code, client, monkeypatch):
    language = i18n.lang(code, strict=True)
    rules = load_rules()
    activity = replace(
        rules.activities["reboot_missions"],
        note=oracle.NOTE,
        needs=(oracle.UNKNOWN,),
        legality=oracle.UNKNOWN,
        passive=oracle.OTHER,
    )
    original_tr = i18n.Lang.tr
    forbidden_texts = {oracle.NOTE, oracle.UNKNOWN, oracle.OTHER, *oracle.TITLE.values()}

    def checked(self, text):
        assert text not in forbidden_texts
        return original_tr(self, text)

    i18n.install("en" if code == "fr" else "fr")

    def global_lookup(*args, **kwargs):
        raise AssertionError("Reboot presentation must keep the captured language")

    with terms.using(client), monkeypatch.context() as captured:
        captured.setattr(i18n.Lang, "tr", checked)
        for name in ("lang", "interface", "tr", "ntr", "install", "restore_interface"):
            captured.setattr(i18n, name, global_lookup)
        actual = activities._activity_section(activity, rules, settings, None, None, lang=language)
    expected = oracle.expected_section(code, client)
    rows = expected.blocks[1][1].rows
    rows.insert(
        1,
        [
            "Conditions de lieu" if code == "fr" else "Location conditions",
            oracle.NOTE,
            "même source" if code == "fr" else "same source",
        ],
    )
    rows[2][1] = oracle.UNKNOWN
    rows[4][1] = oracle.UNKNOWN + ", " + oracle.OTHER + (", à pied" if code == "fr" else ", on foot")
    render_pair(actual, expected, language)


def test_rule_field_extraction_adds_only_the_exact_reboot_detail_selector(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    import messages

    assert "detail" not in messages.RULE_FIELDS
    assert messages.RULE_FIELDS.count("reboot_missions.detail") == 1
    rows = messages._rule_texts()
    source = [(text, where) for text, where in rows if text == oracle.DETAIL["fr"]]
    assert len(source) == 1 and source[0][1].startswith("src/emerit/data/game_rules.toml:")
    assert int(source[0][1].rsplit(":", 1)[1]) > 0
    assert oracle.DETAIL["fr"] in messages.extract()
    language = i18n.lang("en", strict=True)
    assert language.tr(oracle.DETAIL["fr"]) == oracle.DETAIL["en"]
