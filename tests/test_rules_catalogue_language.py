# SPDX-License-Identifier: GPL-3.0-or-later
"""Whole independent catalogue oracles, legacy defaults and measured branches."""

from __future__ import annotations

from dataclasses import replace

import pytest

from emerit import activities, i18n, msg, score, sheet, terms
from emerit.rules import Activity, load_rules
from tests import rules_catalogue_oracles as oracle
from tests import rules_preamble_oracles as preamble
from tests import test_rules_yields_language as yields

PAIRS = [("fr", "fr"), ("en", "en"), ("en", "fr"), ("fr", "en")]


@pytest.fixture(autouse=True)
def restored_interface():
    previous = i18n.capture_interface()
    yield
    i18n.restore_interface(previous)


def actual_catalogue(rules, calibration, ranges, code, client, *, power="Arissa Lavigny-Duval", navigation=True):
    language = i18n.lang(code, strict=True)
    with terms.using(client):
        return activities._catalogue_section(rules, power, calibration, ranges, navigation=navigation, lang=language)


def single(rules, activity, calibration, code, client, expected_cells, *, power=None, ranges=None):
    rules = replace(rules, activities={"declared": activity})
    actual = actual_catalogue(rules, calibration, ranges, code, client, power=power)
    row = [
        sheet.marked_term("activity", activity.key, client),
        *[oracle.marked(cell, client) for cell in expected_cells],
    ]
    expected = oracle.expected_rows(
        [row], code, highlight=frozenset({0}) if activity.key in oracle.SCORED_KEYS else frozenset()
    )
    assert actual == expected
    return actual


@pytest.mark.parametrize("code,client", PAIRS)
@pytest.mark.parametrize("profile", ["none", "measured", "objects", "partial", "unmatched", "cartography5"])
@pytest.mark.parametrize("navigation", [False, True])
def test_complete_shipped_catalogue_all_rows_six_cells_highlights_and_branches(code, client, profile, navigation):
    i18n.install("en" if code == "fr" else "fr")
    rules = load_rules()
    assert tuple(rules.activities) == tuple(row[0] for row in oracle.SHIPPED_ROWS)
    actual = actual_catalogue(rules, oracle.calibration(profile), oracle.RANGES, code, client, navigation=navigation)
    expected = oracle.expected_catalogue(code, client, profile=profile, ranges="coverage", navigation=navigation)
    assert actual == expected
    table = actual.blocks[1][1]
    assert len(table.columns) == 6 and len(table.rows) == 22 and all(len(row) == 6 for row in table.rows)
    assert table.highlight == frozenset({0, 1, 2, 4, 6, 11, 14, 15, 20})
    assert actual.blocks[2] == ("note", oracle.NOTE[code])


@pytest.mark.parametrize("code,client", PAIRS)
@pytest.mark.parametrize("profile", ["none", "measured", "objects", "partial", "unmatched", "cartography5"])
def test_omitted_and_none_language_keep_complete_legacy_catalogue_and_html(code, client, profile):
    i18n.install(code)
    rules = load_rules()
    calibration = oracle.calibration(profile)
    with terms.using(client):
        actual = activities._catalogue_section(
            rules, "Arissa Lavigny-Duval", calibration, oracle.RANGES, navigation=True
        )
        explicit_none = activities._catalogue_section(
            rules, "Arissa Lavigny-Duval", calibration, oracle.RANGES, navigation=True, lang=None
        )
    expected = oracle.expected_catalogue("fr", client, profile=profile, ranges="coverage", legacy=True)
    assert actual == explicit_none == expected
    assert sheet.render_html_doc(sheet.Document("Synthetic", "", [], [actual])) == sheet.render_html_doc(
        sheet.Document("Synthetic", "", [], [expected])
    )


@pytest.mark.parametrize("code,client", PAIRS)
@pytest.mark.parametrize("profile", ["none", "measured", "objects"])
def test_complete_document_changes_only_expected_catalogue_and_existing_yields(settings, code, client, profile):
    from tests import rules_handins_oracles as handins
    from tests import rules_modifiers_oracles as modifiers
    from tests import rules_reboot_oracles as reboot

    language = i18n.lang(code, strict=True)
    i18n.install("en" if code == "fr" else "fr")
    rules = load_rules()
    calibration = oracle.calibration(profile)
    with terms.using(client):
        legacy = activities.rules_document(rules, settings, calibration, {}, yields.RANGES, navigation=True)
        actual = activities.rules_document(
            rules, settings, calibration, {}, yields.RANGES, navigation=True, lang=language
        )
    expected = replace(
        preamble.with_preamble(legacy, code, settings.power),
        sections=[
            oracle.expected_catalogue(code, client, profile=profile, ranges="d409")
            if section.key == "rules-catalogue"
            else yields.expected_section(code, client, key="rules-yields")
            if section.key == "rules-yields"
            else handins.expected_section(code, profile="measured", key="rules-handins")
            if section.key == "rules-handins"
            else modifiers.expected_section(code, client, power=settings.power)
            if section.key == "rules-modifiers"
            else section
            for section in legacy.sections
        ],
    )
    expected = reboot.with_reboot(expected, code, client)
    assert actual == expected
    assert actual.facts == preamble.expected_preamble(code, settings.power)[2]
    for old, new in zip(legacy.sections, actual.sections, strict=True):
        if old.key not in {"rules-catalogue", "rules-yields", "rules-handins", "rules-modifiers", reboot.KEY}:
            assert new == old
    snapshot = activities.RulesDocumentView.from_document(actual, lang=language)
    assert snapshot.html == sheet.render_html_doc(expected, lang=language)
    assert snapshot.sections == tuple((section.key, section.title) for section in expected.sections)
    assert ("rules-handins" in dict(snapshot.sections)) is (profile == "measured")
    assert '<a name="rules-catalogue"></a>' in snapshot.html and "<span title=" in snapshot.html


@pytest.mark.parametrize("code,client", PAIRS)
@pytest.mark.parametrize("ranges", [None, {}])
def test_empty_ranges_keep_all_activities_and_complete_translated_catalogue(code, client, ranges):
    actual = actual_catalogue(load_rules(), None, ranges, code, client)
    assert actual == oracle.expected_catalogue(code, client)
    assert all(row[4] == "-" for row in actual.blocks[1][1].rows)


@pytest.mark.parametrize("code,client", PAIRS)
def test_reordered_activity_values_keep_the_same_raw_order_and_highlight_owners(code, client):
    rules = load_rules()
    rules = replace(rules, activities=dict(reversed(tuple(rules.activities.items()))))
    actual = actual_catalogue(rules, oracle.calibration("measured"), oracle.RANGES, code, client)
    expected = oracle.expected_catalogue(code, client, profile="measured", ranges="coverage")
    table = expected.blocks[1][1]
    expected.blocks[1] = (
        "table",
        replace(
            table,
            rows=list(reversed(table.rows)),
            highlight=frozenset(len(table.rows) - 1 - i for i in table.highlight),
        ),
    )
    assert actual == expected


@pytest.mark.parametrize("code,client", PAIRS)
def test_all_needs_targets_order_and_opaque_values_keep_exact_words(code, client, monkeypatch):
    language = i18n.lang(code, strict=True)
    original = i18n.Lang.tr
    opaque = "Opaque Need A.B ÉX"

    def guarded(self, text):
        assert text not in {opaque, "Opaque.Power A.B", "Other Émpire"}
        return original(self, text)

    monkeypatch.setattr(i18n.Lang, "tr", guarded)
    activity = Activity(
        key="cartography",
        targets=("undermining", "acquisition", "reinforcement"),
        undermining_against=("Opaque.Power A.B", "Other Émpire"),
        needs=("res", "megaship", "orbital_port", "settlement", "market", "rings", "station", opaque),
    )
    target = (
        "<acquisition>, <reinforcement>, <undermining>, <undermining> "
        + ("contre " if code == "fr" else "against ")
        + "Opaque.Power A.B, Other Émpire"
    )
    needs = (
        "un RES, un mégavaisseau, un port orbital, une colonie, un marché, des anneaux, une station, "
        if code == "fr"
        else "a RES, a megaship, an orbital port, a settlement, a market, rings, a station, "
    )
    single(
        load_rules(),
        activity,
        None,
        code,
        client,
        [
            target,
            needs + opaque,
            "-",
            "-",
            "aucune mesure présentée ici" if code == "fr" else "no measurement shown here",
        ],
    )
    with terms.using(client):
        assert activities._targets(activity, lang=language) == oracle.marked(target, client)
        assert activities._targets(activity) == oracle.marked(
            "<acquisition>, <reinforcement>, <undermining>, <undermining> contre Opaque.Power A.B, Other Émpire", client
        )


@pytest.mark.parametrize("code,client", PAIRS)
def test_no_targets_no_needs_no_power_and_unfavoured_power_have_distinct_absences(code, client):
    activity = Activity(key="cartography")
    cells = (
        ["nulle part", "rien de particulier", "-", "-", "aucune mesure présentée ici"]
        if code == "fr"
        else ["nowhere", "nothing specific", "-", "-", "no measurement shown here"]
    )
    single(load_rules(), activity, None, code, client, cells)
    single(load_rules(), activity, None, code, client, cells, power="Opaque.Power A.B")


@pytest.mark.parametrize("code,client", PAIRS)
def test_ethos_uses_loaded_multiplier_and_raw_target_order_with_integer_precision(code, client):
    power = "Opaque.Power A.B"
    rules = replace(
        load_rules(),
        ethos_multiplier=1.375,
        ethos_powers={"cartography": {"undermining": (power,), "reinforcement": (power,), "acquisition": (power,)}},
    )
    ethos = (
        "+38 % en <acquisition>, <reinforcement>, <undermining>"
        if code == "fr"
        else "+38% for <acquisition>, <reinforcement>, <undermining>"
    )
    empty = ["nulle part", "rien de particulier"] if code == "fr" else ["nowhere", "nothing specific"]
    single(
        rules,
        Activity(key="cartography"),
        None,
        code,
        client,
        [*empty, ethos, "-", "aucune mesure présentée ici" if code == "fr" else "no measurement shown here"],
        power=power,
    )


@pytest.mark.parametrize("code", ["fr", "en"])
@pytest.mark.parametrize("count", [0, 1, 2])
def test_zero_coefficient_and_raw_ore_sale_count_are_not_absent(code, count):
    language = i18n.lang(code, strict=True)
    expected = {
        "fr": [
            "loi recalée sur 0 vente de minerai",
            "loi recalée sur 1 vente de minerai",
            "loi recalée sur 2 ventes de minerai",
        ],
        "en": ["formula fitted to 0 ore sales", "formula fitted to 1 ore sale", "formula fitted to 2 ore sales"],
    }[code][count]
    calibration = score.Calibration(merits_coefficient=0.0, merits_samples=count)
    assert activities._measured(Activity(key="sell_mined_resources"), calibration, lang=language) == expected
    assert (
        activities._measured(Activity(key="sell_mined_resources"), calibration)
        == f"loi recalée sur {count} vente(s) de minerai"
    )


@pytest.mark.parametrize("code", ["fr", "en"])
@pytest.mark.parametrize(
    "merits,shown,unit",
    [
        (0.0, "0", "plural_en"),
        (1.0, "1", "singular"),
        (1.5, "1.5", "plural"),
        (1.0000001, "1", "singular"),
        (1.23456789e-5, "1.23457e-05", "fraction"),
    ],
)
@pytest.mark.parametrize("count", [0, 1, 2])
def test_agent_general_precision_separate_agreements_and_present_zero_unit(code, merits, shown, unit, count):
    language = i18n.lang(code, strict=True)
    number = shown.replace(".", ",") if code == "fr" else shown
    singular = unit == "singular" or (code == "fr" and unit in {"plural_en", "fraction"})
    merit_unit = ("mérite" if singular else "mérites") if code == "fr" else ("merit" if singular else "merits")
    kill_unit = "kill" if count == 1 or (code == "fr" and count == 0) else "kills"
    effect = sheet.marked_term("effect", "undermining", "fr")
    expected = (
        f"{number} {merit_unit} par kill en {effect} ({count} {kill_unit}, unité normalisée : 0)"
        if code == "fr"
        else f"{number} {merit_unit} per kill for {effect} ({count} {kill_unit}, normalised unit value: 0)"
    )
    calibration = score.Calibration(
        power_kill_merits={"undermining": (merits, count)}, power_kill_units={"undermining": (0.0, 1)}
    )
    assert activities._measured(Activity(key="power_kills"), calibration, lang=language) == expected


@pytest.mark.parametrize("code", ["fr", "en"])
@pytest.mark.parametrize(
    "kind,key,number,word",
    [
        ("power_delivery", "transport_power_commodities", "6.84", "unit delivered"),
        ("ship_scan", "scan_ships_wakes", "1.3", "scan"),
        ("datalink_scan", "scan_datalinks", "1.3", "scan"),
        ("holoscreen", "holoscreen_hacking", "1.3", "holoscreen"),
        ("crime_kill", "commit_crimes", "1.3", "murder"),
    ],
)
@pytest.mark.parametrize("count", [0, 1, 12345])
def test_action_precision_and_attempt_count_never_use_the_paid_count(code, kind, key, number, word, count):
    raw = 6.836 if kind == "power_delivery" else 1.26
    calibration = score.Calibration(action_yield={(kind, "undermining"): (raw, count, {0: 0, 1: 0, 12345: 2}[count])})
    effect = sheet.marked_term("effect", "undermining", "fr")
    count_text = {0: "0", 1: "1", 12345: "12 345" if code == "fr" else "12,345"}[count]
    if code == "fr":
        noun = "unité" if kind == "power_delivery" else "tentative"
        noun += "s" if count > 1 else ""
        unit = {"unit delivered": "unité livrée", "scan": "scan", "holoscreen": "écran", "murder": "meurtre"}[word]
        expected = f"mérites : {number.replace('.', ',')} par {unit} en {effect} ({count_text} {noun})"
        if kind == "power_delivery":
            expected += ", au niveau sans pénalité et hors avantage d'escadron"
    else:
        noun = "unit" if kind == "power_delivery" else "attempt"
        noun += "s" if count != 1 else ""
        expected = f"merits: {number} per {word} for {effect} ({count_text} {noun})"
        if kind == "power_delivery":
            expected += ", at the level without penalties or the squadron advantage"
    assert activities._measured(Activity(key=key), calibration, lang=i18n.lang(code, strict=True)) == expected


@pytest.mark.parametrize("code", ["fr", "en"])
def test_unknown_target_fallback_and_missing_bounty_rate_do_not_claim_a_measure(code):
    language = i18n.lang(code, strict=True)
    assert activities._effect(None, lang=language) == ("cible inconnue" if code == "fr" else "unknown target")
    assert activities._effect(None) == "cible inconnue"
    assert activities._measured(Activity(key="bounty_hunting", rate=0), None, lang=language) == "-"
    calibration = score.Calibration(bounty_rate_by_target={"": 1234.5}, bounty_target_samples={"": 0})
    assert activities._measured(Activity(key="bounty_hunting"), calibration, lang=language) == (
        "1 234,5 cr/mérite en cible inconnue (0 prime)"
        if code == "fr"
        else "1,234.5 cr/merit for unknown target (0 bounties)"
    )


@pytest.mark.parametrize("code", ["fr", "en"])
def test_object_raw_ties_preserve_insertion_order_case_and_punctuation(code):
    calibration = score.Calibration(
        handin_per_item={
            "salvage": {"Opaque Z.A.B": (12345.6, 1), "ÉX A.B": (12345.6, 2), "Aa ITEM": (1.4, 3), "fourth": (0.0, 4)}
        }
    )
    expected = (
        "Mérites par objet : Opaque Z.A.B 12 346, ÉX A.B 12 346, Aa ITEM 1"
        if code == "fr"
        else "Merits per item: Opaque Z.A.B 12,346, ÉX A.B 12,346, Aa ITEM 1"
    )
    assert (
        activities._measured(Activity(key="collect_salvage"), calibration, lang=i18n.lang(code, strict=True))
        == expected
    )


@pytest.mark.parametrize("code", ["fr", "en"])
@pytest.mark.parametrize("count", [0, 1, 2])
def test_raw_handin_counts_and_zero_rate_remain_distinct_from_zero_item_value(code, count):
    language = i18n.lang(code, strict=True)
    unit = {"fr": ["0 remise", "1 remise", "2 remises"], "en": ["0 hand-ins", "1 hand-in", "2 hand-ins"]}[code][count]
    calibration = score.Calibration(handin_rate_by_kind={"salvage": 12345.6}, handin_kind_samples={"salvage": count})
    expected = (
        f"12 346 cr de données par mérite ({unit})" if code == "fr" else f"12,346 cr of data value per merit ({unit})"
    )
    assert activities._measured(Activity(key="collect_salvage"), calibration, lang=language) == expected
    calibration.handin_rate_by_kind["salvage"] = 0.0
    assert activities._measured(Activity(key="collect_salvage"), calibration, lang=language) == (
        "aucune mesure présentée ici" if code == "fr" else "no measurement shown here"
    )
    calibration.handin_per_item["salvage"] = {"Opaque A.B ÉX": (0.0, 1)}
    assert activities._measured(Activity(key="collect_salvage"), calibration, lang=language) == (
        "Mérites par objet : Opaque A.B ÉX 0" if code == "fr" else "Merits per item: Opaque A.B ÉX 0"
    )


@pytest.mark.parametrize("code", ["fr", "en"])
def test_range_raw_count_rounded_boundaries_and_context_remain_distinct(code):
    language = i18n.lang(code, strict=True)
    cases = [
        (None, "-"),
        ({}, "-"),
        ({"cartography": (0.0, 0.0, 0.0, 0)}, "0 (0 système)" if code == "fr" else "0 (0 systems)"),
        ({"cartography": (1.1, 1.4, 1.49, 2)}, "1 (2 systèmes)" if code == "fr" else "1 (2 systems)"),
        (
            {"cartography": (1234.4, 2345.5, 3456.6, 3)},
            "1 234 à 3 457 ; médiane 2 346" if code == "fr" else "1,234 to 3,457; median 2,346",
        ),
    ]
    for ranges, expected in cases:
        assert activities._range_text(ranges, "cartography", lang=language) == expected
    if code == "en":
        assert language.tr(msg.DAY_TIME) == "{0} at {1}"


@pytest.mark.parametrize("code,client", PAIRS)
def test_captured_catalogue_composition_and_complete_snapshot_need_no_global_language(code, client, monkeypatch):
    language = i18n.lang(code, strict=True)
    rules = load_rules()
    calibration = oracle.calibration("measured")
    expected = oracle.expected_catalogue(code, client, profile="measured", ranges="coverage")
    expected_document = sheet.Document("Synthetic catalogue", "", [], [expected])
    expected_html = sheet.render_html_doc(expected_document, lang=language)

    def forbidden(*args, **kwargs):
        raise AssertionError("Captured catalogue presentation must not select a global language")

    with terms.using(client), monkeypatch.context() as captured:
        for name in ("interface", "lang", "install", "restore_interface", "tr", "ntr"):
            captured.setattr(i18n, name, forbidden)
        actual = activities._catalogue_section(
            rules, "Arissa Lavigny-Duval", calibration, oracle.RANGES, navigation=True, lang=language
        )
        assert actual == expected
        snapshot = activities.RulesDocumentView.from_document(
            sheet.Document("Synthetic catalogue", "", [], [actual]), lang=language
        )
        assert snapshot.html == expected_html
