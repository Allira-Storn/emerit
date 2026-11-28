# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Complete independent yield blocks and the captured Rules language transport."""

from __future__ import annotations

import gettext
import sqlite3
from dataclasses import replace

import pytest

from emerit import activities, i18n, msg, score, sheet, terms
from emerit.rules import load_rules
from tests import rules_catalogue_oracles as catalogue_oracles
from tests import rules_preamble_oracles as preamble
from tests import test_rules_document_qt as qt_tests
from tests import test_rules_document_view as document_tests

app = qt_tests.app
host = qt_tests.host
core_engine = document_tests.core_engine

RANGES = {
    "bounty_hunting": (1234.5, 1234.5, 1234.5, 1),
    "sell_rare_goods": (1010.25, 1234.5, 1456.75, 3),
    "sell_mined_resources": (900.25, 999.5, 1098.75, 2),
}
KEYS = tuple(RANGES)
NAMES = {
    "fr": ("Chasse aux primes", "Vente de marchandises rares", "Vente de ressources minées"),
    "en": ("Bounty Hunting", "Sell rare goods", "Sell mined resources"),
}
TITLE = {
    "fr": "Ce que chaque activité rapporte, sur ta table",
    "en": "What each activity earns in your table",
}
PARAGRAPH = {
    "fr": (
        "Fourchette des estimations de la dernière table de l’écran Destinations, système par système, hors"
        " systèmes écartés. Une fourchette large indique des estimations différentes selon les lieux ; une"
        " fourchette plate indique des estimations identiques dans cette table."
    ),
    "en": (
        "Range of estimates from the latest table on the Destinations screen, system by system, omitting excluded"
        " systems. A wide range indicates that estimates vary between locations; a flat range indicates identical"
        " estimates in this table."
    ),
}
COLUMNS = {
    "fr": ("Activité", "Médiane", "De … à …", "Sur combien de systèmes"),
    "en": ("Activity", "Median", "From … to …", "Number of systems"),
}
CELLS = {
    "fr": (
        ("1 234 mérites/h", "1 234 à 1 234", "1 système évalué"),
        ("1 234 mérites/h", "1 010 à 1 457", "3 systèmes évalués"),
        ("1 000 mérites/h", "900 à 1 099", "2 systèmes évalués"),
    ),
    "en": (
        ("1,234 merits/h", "1,234 to 1,234", "1 system evaluated"),
        ("1,234 merits/h", "1,010 to 1,457", "3 systems evaluated"),
        ("1,000 merits/h", "900 to 1,099", "2 systems evaluated"),
    ),
}
NOTE = {
    "fr": (
        "Ces chiffres sont les estimations de la dernière table de l’écran Destinations : le nombre de systèmes"
        " dit sur combien de lieux l’activité a pu être chiffrée, pas combien valent le détour."
    ),
    "en": (
        "These figures are estimates from the latest table on the Destinations screen: the system count shows how"
        " many locations could be evaluated for this activity, not how many are worth visiting."
    ),
}
LEGACY_PARAGRAPH = (
    "Fourchette des estimations de la dernière table des destinations, système par système, systèmes écartés"
    " mis de côté. Une fourchette large veut dire que le lieu décide ; une fourchette plate,"
    " que l'activité vaut partout pareil faute d'avoir été mesurée ailleurs."
)
LEGACY_NOTE = (
    "Ces chiffres sortent de tes mesures : le nombre de systèmes dit sur combien de lieux l'activité a pu"
    " être chiffrée, pas combien valent le détour."
)


@pytest.fixture(autouse=True)
def restored_interface():
    state = i18n.capture_interface()
    yield
    i18n.restore_interface(state)


def expected_section(code, client, *, keys=KEYS, cells=None, key=""):
    """Compose the declared oracle with term markers, never with the yield presenter."""
    rows = [
        [sheet.marked_term("activity", activity, client), *values]
        for activity, values in zip(keys, CELLS[code] if cells is None else cells, strict=True)
    ]
    return sheet.Section(
        TITLE[code],
        [("p", PARAGRAPH[code]), ("table", sheet.Table(COLUMNS[code], rows)), ("note", NOTE[code])],
        key=key,
    )


def expected_legacy(client):
    cells = (
        ("1 234 mérites/h", "1 234 à 1 234", "1 système(s) évalué(s)"),
        ("1 234 mérites/h", "1 010 à 1 457", "3 système(s) évalué(s)"),
        ("1 000 mérites/h", "900 à 1 099", "2 système(s) évalué(s)"),
    )
    rows = [
        [sheet.marked_term("activity", activity, client), *values] for activity, values in zip(KEYS, cells, strict=True)
    ]
    return sheet.Section(
        TITLE["fr"],
        [("p", LEGACY_PARAGRAPH), ("table", sheet.Table(COLUMNS["fr"], rows)), ("note", LEGACY_NOTE)],
    )


@pytest.mark.parametrize("code,client", [("fr", "fr"), ("en", "en"), ("en", "fr")])
def test_complete_yield_block_uses_explicit_interface_and_independent_client_terms(code, client):
    language = i18n.lang(code, strict=True)
    i18n.install("en" if code == "fr" else "fr")
    with terms.using(client):
        actual = activities._yield_section(load_rules(), RANGES, lang=language)
    assert actual == expected_section(code, client)
    rows = actual.blocks[1][1].rows
    assert tuple(sheet.plain(row[0]) for row in rows) == NAMES[client]
    assert all(row[0] != sheet.plain(row[0]) for row in rows)
    assert tuple(tuple(row[1:]) for row in rows) == CELLS[code]


@pytest.mark.parametrize("code,client", [("fr", "fr"), ("en", "en"), ("en", "fr")])
def test_complete_model_keeps_every_other_block_and_renders_all_html_in_captured_language(settings, code, client):
    from tests import rules_handins_oracles as handins
    from tests import rules_modifiers_oracles as modifiers
    from tests import rules_reboot_oracles as reboot

    rules = load_rules()
    language = i18n.lang(code, strict=True)
    calibration = score.Calibration(handin_rate_by_kind={"cartography": 5.0})
    i18n.install("en" if code == "fr" else "fr")
    with terms.using(client):
        legacy = activities.rules_document(rules, settings, calibration, {}, RANGES, navigation=True)
        actual = activities.rules_document(rules, settings, calibration, {}, RANGES, navigation=True, lang=language)
    expected = replace(
        preamble.with_preamble(legacy, code, settings.power),
        sections=[
            expected_section(code, client, key="rules-yields")
            if section.key == "rules-yields"
            else catalogue_oracles.expected_catalogue(code, client, profile="cartography5", ranges="d409")
            if section.key == "rules-catalogue"
            else handins.expected_section(code, profile="cartography5", key="rules-handins")
            if section.key == "rules-handins"
            else modifiers.expected_section(code, client, power=settings.power)
            if section.key == "rules-modifiers"
            else section
            for section in legacy.sections
        ],
    )
    expected = reboot.with_reboot(expected, code, client)
    assert actual == expected
    received = activities.RulesDocumentView.from_document(actual, lang=language)
    assert received.title == expected.name
    assert received.sections == tuple((section.key, section.title) for section in expected.sections)
    assert received.html == sheet.render_html_doc(expected, lang=language)
    assert received.html != sheet.render_html_doc(expected)
    assert '<a name="rules-yields"></a>' in received.html
    assert "<span title=" in received.html
    assert dict(received.sections)["rules-yields"] == TITLE[code]


@pytest.mark.parametrize("code", ["fr", "en"])
def test_omitted_and_none_language_keep_the_entire_legacy_block_model_and_html(settings, code):
    i18n.install(code)
    rules = load_rules()
    with terms.using("fr"):
        section = activities._yield_section(rules, RANGES)
        assert section == activities._yield_section(rules, RANGES, lang=None) == expected_legacy("fr")
        legacy = activities.rules_document(rules, settings, ranges=RANGES, navigation=True)
        explicit_none = activities.rules_document(rules, settings, ranges=RANGES, navigation=True, lang=None)
    assert explicit_none == legacy
    assert activities.RulesDocumentView.from_document(legacy) == activities.RulesDocumentView.from_document(
        explicit_none, lang=None
    )
    assert activities.RulesDocumentView.from_document(legacy).html == sheet.render_html_doc(legacy)


@pytest.mark.parametrize("code", ["fr", "en"])
@pytest.mark.parametrize("ranges", [None, {}])
def test_absent_ranges_add_neither_section_nor_outline_entry(settings, code, ranges):
    from tests import rules_modifiers_oracles as modifiers
    from tests import rules_reboot_oracles as reboot

    language = i18n.lang(code)
    rules = load_rules()
    assert activities._yield_section(rules, ranges, lang=language) is None
    legacy = activities.rules_document(rules, settings, ranges=ranges, navigation=True)
    actual = activities.rules_document(rules, settings, ranges=ranges, navigation=True, lang=language)
    expected = replace(
        preamble.with_preamble(legacy, code, settings.power),
        sections=[
            catalogue_oracles.expected_catalogue(code, "fr")
            if section.key == "rules-catalogue"
            else modifiers.expected_section(code, "fr", power=settings.power)
            if section.key == "rules-modifiers"
            else section
            for section in legacy.sections
        ],
    )
    expected = reboot.with_reboot(expected, code, "fr")
    assert actual == expected
    received = activities.RulesDocumentView.from_document(actual, lang=language)
    assert received.html == sheet.render_html_doc(expected, lang=language)
    assert all(key != "rules-yields" for key, _title in received.sections)
    assert 'name="rules-yields"' not in received.html


@pytest.mark.parametrize("code", ["fr", "en"])
def test_raw_medians_sort_before_rounding_and_equal_raw_medians_keep_input_order(code):
    ranges = {
        "bounty_hunting": (10.1, 10.1, 10.1, 1),
        "sell_rare_goods": (10.4, 10.4, 10.4, 1),
        "sell_mined_resources": (10.4, 10.4, 10.4, 1),
    }
    cells = (
        (("10 mérites/h", "10 à 10", "1 système évalué"),) * 3
        if code == "fr"
        else (("10 merits/h", "10 to 10", "1 system evaluated"),) * 3
    )
    with terms.using("fr"):
        actual = activities._yield_section(load_rules(), ranges, lang=i18n.lang(code, strict=True))
    assert actual == expected_section(
        code, "fr", keys=("sell_rare_goods", "sell_mined_resources", "bounty_hunting"), cells=cells
    )
    assert list(ranges) == list(KEYS)


@pytest.mark.parametrize("code", ["fr", "en"])
def test_rounded_units_raw_system_counts_and_large_grouped_numbers_are_complete(code):
    keys = (*KEYS, "holoscreen_hacking")
    ranges = {
        keys[0]: (1234567.4, 1234567.4, 1234567.4, 12345),
        keys[1]: (1.6, 1.6, 1.6, 2),
        keys[2]: (1.4, 1.4, 1.4, 1),
        keys[3]: (0.0, 0.0, 0.0, 0),
    }
    cells = {
        "fr": (
            ("1 234 567 mérites/h", "1 234 567 à 1 234 567", "12 345 systèmes évalués"),
            ("2 mérites/h", "2 à 2", "2 systèmes évalués"),
            ("1 mérite/h", "1 à 1", "1 système évalué"),
            ("0 mérite/h", "0 à 0", "0 système évalué"),
        ),
        "en": (
            ("1,234,567 merits/h", "1,234,567 to 1,234,567", "12,345 systems evaluated"),
            ("2 merits/h", "2 to 2", "2 systems evaluated"),
            ("1 merit/h", "1 to 1", "1 system evaluated"),
            ("0 merits/h", "0 to 0", "0 systems evaluated"),
        ),
    }
    with terms.using("fr"):
        actual = activities._yield_section(load_rules(), ranges, lang=i18n.lang(code, strict=True))
    assert actual == expected_section(code, "fr", keys=keys, cells=cells[code])


def test_range_context_preserves_the_shared_date_time_translation():
    language = i18n.lang("en", strict=True)
    assert msg.DAY_TIME == "{0} à {1}"
    assert language.tr(msg.DAY_TIME) == "{0} at {1}"
    assert language.pgettext("rules-yields-range", "{0} à {1}") == "{0} to {1}"
    with terms.using("fr"):
        section = activities._yield_section(load_rules(), RANGES, lang=language)
    assert section == expected_section("en", "fr")


@pytest.mark.parametrize("code", ["fr", "en"])
def test_owned_section_and_snapshot_need_no_global_language_fallback(monkeypatch, code):
    language = i18n.lang(code, strict=True)
    rules = load_rules()
    expected = sheet.Document("Synthetic yields", "", [], [expected_section(code, "fr", key="rules-yields")])
    expected_html = sheet.render_html_doc(expected, lang=language)

    def forbidden(*args, **kwargs):
        raise AssertionError("Captured language must not be replaced with a global lookup or installation")

    with terms.using("fr"), monkeypatch.context() as captured:
        for name in ("lang", "interface", "tr", "ntr", "install", "restore_interface"):
            captured.setattr(i18n, name, forbidden)
        section = activities._yield_section(rules, RANGES, lang=language)
        section.key = "rules-yields"
        actual = sheet.Document("Synthetic yields", "", [], [section])
        assert actual == expected
        received = activities.RulesDocumentView.from_document(actual, lang=language)
        assert received.html == expected_html
        assert received.sections == (("rules-yields", TITLE[code]),)


@pytest.mark.parametrize("entry", ["section", "snapshot"])
def test_invalid_explicit_language_is_not_silently_replaced(entry):
    invalid = object()
    with pytest.raises(AttributeError):
        if entry == "section":
            activities._yield_section(load_rules(), RANGES, lang=invalid)
        else:
            source = sheet.Document("Synthetic", "", [], [expected_section("fr", "fr", key="rules-yields")])
            activities.RulesDocumentView.from_document(source, lang=invalid)


@pytest.mark.parametrize("code", ["fr", "en"])
def test_real_engine_transports_exact_language_once_and_closes_the_same_three_connections(
    core_engine, monkeypatch, code
):
    """A real admitted ranking keeps the requested language and closes its reader."""
    from contextlib import contextmanager

    from emerit.storage.ranking_origin import RankingOrigin
    from tests.test_destinations import _publish_synthetic_ranking, _store_destinations

    language = i18n.lang(code, strict=True)
    i18n.install("en" if code == "fr" else "fr")
    rows = _store_destinations(core_engine.settings)
    _publish_synthetic_ranking(core_engine, monkeypatch, [rows[0], rows[5]])
    connections, ranking_readers, compositions = [], [], []
    original_read = core_engine._read
    original_open_reader = RankingOrigin.open_reader
    original_document = activities.rules_document

    def tracked_read():
        connection = original_read()
        connections.append(connection)
        return connection

    @contextmanager
    def tracked_ranking_reader(origin):
        with original_open_reader(origin) as reader:
            ranking_readers.append(reader.connection)
            yield reader

    def compose(rules, settings, calibration=None, names=None, ranges=None, *, navigation=False, lang=None, **options):
        assert lang is language and navigation is True
        compositions.append((rules, settings, calibration, names, ranges))
        return original_document(
            rules, settings, calibration, names, ranges, navigation=navigation, lang=lang, **options
        )

    monkeypatch.setattr(core_engine, "_read", tracked_read)
    monkeypatch.setattr(RankingOrigin, "open_reader", tracked_ranking_reader)
    monkeypatch.setattr(activities, "rules_document", compose)
    actual = core_engine.rules_document_for_ui(lang=language)
    assert len(compositions) == 1
    assert compositions[0][4] == {
        "sell_mined_resources": (4000.0, 4000.0, 4000.0, 1),
        "bounty_hunting": (500.0, 850.0, 1200.0, 2),
        "holoscreen_hacking": (1700.0, 1700.0, 1700.0, 1),
    }
    assert len(connections) == 2 and len(ranking_readers) == 1
    assert len({id(connection) for connection in [*connections, *ranking_readers]}) == 3
    for connection in [*connections, *ranking_readers]:
        with pytest.raises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")
    expected = original_document(*compositions[0], navigation=True, lang=language, activity_links=True)
    original = activities.RulesDocumentView.from_document(expected, lang=language)
    assert actual.title == original.title
    assert_logical_outline(actual, original)
    assert actual.html.startswith(sheet.render_html_doc(expected, lang=language) + "\n")


def assert_logical_outline(actual, original):
    end = len(original.sections)
    assert actual.sections[:end] == original.sections
    assert [key for key, _ in actual.sections[end:-1]] == [
        activities.MARKET_VOLUME_QUESTION,
        activities.MARKET_INFLUENCE_QUESTION,
        activities.MINERAL_PRICE_QUESTION,
        activities.MINING_PAYMENT_QUESTION,
        *("rules-situation-" + effect for effect in activities.TARGET_ORDER),
    ]
    assert actual.sections[-1][0] == "rules-glossary"


@pytest.mark.parametrize("code", ["fr", "en"])
def test_real_engine_without_admitted_ranking_transports_language_and_closes_its_readers(
    core_engine, monkeypatch, code
):
    language = i18n.lang(code, strict=True)
    i18n.install("en" if code == "fr" else "fr")
    connections, compositions = [], []
    original_read = core_engine._read
    original_document = activities.rules_document

    def read():
        connection = original_read()
        connections.append(connection)
        return connection

    def compose(rules, settings, calibration=None, names=None, ranges=None, *, navigation=False, lang=None, **options):
        assert lang is language and navigation is True
        compositions.append((rules, settings, calibration, names, ranges))
        return original_document(
            rules, settings, calibration, names, ranges, navigation=navigation, lang=lang, **options
        )

    monkeypatch.setattr(core_engine, "_read", read)
    monkeypatch.setattr(activities, "rules_document", compose)
    actual = core_engine.rules_document_for_ui(lang=language)
    assert len(compositions) == 1 and len(connections) == 2
    assert compositions[0][4] == {}
    for connection in connections:
        with pytest.raises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")
    expected = original_document(*compositions[0], navigation=True, lang=language, activity_links=True)
    original = activities.RulesDocumentView.from_document(expected, lang=language)
    assert actual.title == original.title
    assert_logical_outline(actual, original)
    assert actual.html.startswith(sheet.render_html_doc(expected, lang=language) + "\n")
    assert all(key != "rules-yields" for key, _title in actual.sections)


@pytest.mark.parametrize("code,client", [("fr", "fr"), ("en", "en"), ("en", "fr")])
def test_worker_passes_the_same_captured_language_without_global_lookup_or_widget_reads(
    host, monkeypatch, code, client
):
    i18n.install(code)
    terms.install(client)
    qt_tests.select_rules(host)
    request = host._rules_inflight
    expected_language = request.context.language
    original = host.engine.rules_document_for_ui
    seen = []

    def observed(*, lang):
        assert lang is expected_language
        seen.append((lang, terms.language()))
        return original(lang=lang)

    def forbidden(*args, **kwargs):
        raise AssertionError("Rules worker must use its captured language and ordinary Python state")

    monkeypatch.setattr(host.engine, "rules_document_for_ui", observed)
    with monkeypatch.context() as worker:
        for name in ("lang", "interface", "install", "restore_interface"):
            worker.setattr(i18n, name, forbidden)
        for widget, name in ((host, "isVisible"), (host.rules_page, "isVisible"), (host.tabs, "currentWidget")):
            worker.setattr(widget, name, forbidden)
        result = host.queued.pop(0)[1]()
    assert result.status == "ok" and result.request is request
    assert seen == [(expected_language, client)] and seen[0][0] is expected_language
    assert host.engine.languages == [expected_language] and host.engine.languages[0] is expected_language
    host._appliers["rules_document"](result)
    assert host._rules_received is result


@pytest.mark.parametrize("phase", ["before_compute", "during_getter"])
def test_same_code_catalogue_replacement_retires_the_old_language_instead_of_adopting_it(host, monkeypatch, phase):
    qt_tests.select_rules(host)
    request = host._rules_inflight
    original = host.engine.rules_document_for_ui
    replacement = i18n.InterfaceState(request.context.interface.code, gettext.NullTranslations())
    assert replacement.catalogue is not request.context.interface.catalogue
    languages = []

    def observed(*, lang):
        assert lang is request.context.language
        languages.append(lang)
        document = original(lang=lang)
        i18n.restore_interface(replacement)
        return document

    if phase == "before_compute":
        i18n.restore_interface(replacement)
    else:
        monkeypatch.setattr(host.engine, "rules_document_for_ui", observed)
    result = host.finish()
    assert result.status == "retired" and result.document is None and result.completed_at is None
    assert host._rules_received is None and host._rules_base_html == ""
    assert len(languages) == (1 if phase == "during_getter" else 0)


@pytest.mark.parametrize("code", ["fr", "en"])
def test_failed_same_context_keeps_the_whole_accepted_document_and_captured_language(host, code):
    i18n.install(code)
    qt_tests.select_rules(host)
    accepted = host.finish()
    state = accepted.document, accepted.completed_at, host._rules_base_html, accepted.request.context.language
    host.refresh_rules()
    assert host._rules_inflight.context.language is state[3]
    host.engine.body = RuntimeError("SYNTHETIC_FAILED_SECOND_READ")
    result = host.finish()
    assert result.status == "error" and result.document is None
    assert host._rules_received is accepted
    assert (accepted.document, accepted.completed_at, host._rules_base_html, accepted.request.context.language) == state
    assert "SYNTHETIC_FAILED_SECOND_READ" not in host.rules_status.text()
