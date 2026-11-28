"""Whole previous-cycle sections retain their inputs and captured number language."""

from copy import deepcopy
from dataclasses import asdict
from pathlib import Path

import pytest

from emerit import i18n, sheet, strategy, terms
from emerit.sheet import Document, Section, Table
from tests.test_powerplay_control_units_language import expected_complement, expected_units, packet
from tests.test_strategy import NOW, RULES

# Deliberately constructed unit inputs, not outputs claimed from a runtime owner.
UNIT_CYCLES = [
    {"cycle": 12007, "power": "Opaque <&> Power", "undermining": 1250, "erosion": 2500, "reinforcement": 9876543},
    {"cycle": "007/raw", "power": None, "undermining": None, "erosion": None, "reinforcement": 0},
    {"cycle": 0, "power": "", "undermining": 0, "erosion": 0, "reinforcement": None},
    {"cycle": -7, "power": "<b>Opaque</b>", "undermining": -1234.5, "erosion": -9999.5, "reinforcement": 1234.5},
    {"cycle": 12345, "power": "Other", "undermining": 9007199254740993, "erosion": True, "reinforcement": "-0.0"},
    {"cycle": "last", "power": "Other", "undermining": 1250.5, "reinforcement": "1234.6"},
]
UNIT_NUMBERS = {
    "fr": [
        ["1 250", "2 500", "9 876 543"],
        ["?", "0", "0"],
        ["0", "0", "?"],
        ["-1 234", "-10 000", "1 234"],
        ["9 007 199 254 740 992", "1", "0"],
        ["1 250", "0", "1 235"],
    ],
    "en": [
        ["1,250", "2,500", "9,876,543"],
        ["?", "0", "0"],
        ["0", "0", "?"],
        ["-1,234", "-10,000", "1,234"],
        ["9,007,199,254,740,992", "1", "0"],
        ["1,250", "0", "1,235"],
    ],
}
UNIT_IDENTITIES = [
    ["12007", "Opaque <&> Power"],
    ["007/raw", "?"],
    ["0", "?"],
    ["-7", "<b>Opaque</b>"],
    ["12345", "Other"],
    ["last", "Other"],
]


@pytest.fixture(autouse=True)
def isolated_languages():
    assert Path(strategy.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
    previous = i18n.current(), terms.current()
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def expected_section(ui, client, *, canonical=False):
    """Use literal numbers and inherited catalogue data, never a number formatter."""
    columns = (
        ("Cycle", "Puissance", "Déstabilisation réelle", "Érosion du tick", "Renforcement")
        if canonical
        else (
            ui.tr("Cycle"),
            ui.tr("Puissance"),
            ui.tr("{0} réelle").format(terms.term("effect", "undermining", client)),
            ui.tr("Érosion du tick"),
            terms.term("effect", "reinforcement", client),
        )
    )
    rows = [
        identity + numbers
        for identity, numbers in zip(UNIT_IDENTITIES, UNIT_NUMBERS["fr" if canonical else ui.code], strict=True)
    ]
    return Section(
        "Cycles précédents (dernier relevé de chacun)"
        if canonical
        else ui.tr("Cycles précédents (dernier relevé de chacun)"),
        [("table", Table(columns, rows, numeric=frozenset({2, 3, 4})))],
        key="past_cycles",
    )


def expected_document(ui, client, *, include_cycles=True):
    """Retain the independently written complete parent complement from D351."""
    facts, sections = expected_complement(ui, client, current=True, erosion=1)
    units, recent, race = expected_units(ui, client, pace=12, current=True, bound=False, erosion=1, estimated=True)
    sections = [expected_section(ui, client) if item.key == "past_cycles" else item for item in sections]
    ordered = sections[:2] + [recent] + sections[2:4] + [race] + sections[4:]
    if not include_cycles:
        ordered = [item for item in ordered if item.key != "past_cycles"]
    return Document("Opaque <system>", "", facts[:1] + units + facts[1:], ordered, kind="strategy")


@pytest.mark.parametrize("ui_code", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_whole_section_document_and_renderings_under_opposite_globals(ui_code, client):
    ui = i18n.lang(ui_code, strict=True)
    i18n.install("en" if ui_code == "fr" else "fr")
    terms.install("en" if client == "fr" else "fr")
    globals_before = i18n.current(), terms.current()
    data = packet()
    data["cycles"] = deepcopy(UNIT_CYCLES)
    before = deepcopy(data)
    document = strategy.detail_document(data, RULES, NOW, lang=ui, terms_code=client)
    expected = expected_document(ui, client)
    assert document == expected and asdict(document) == asdict(expected)
    actual_section = next(item for item in document.sections if item.key == "past_cycles")
    assert actual_section == expected_section(ui, client)
    assert sheet.render_text(document, lang=ui) == sheet.render_text(expected, lang=ui)
    assert sheet.render_html_doc(document, lang=ui) == sheet.render_html_doc(expected, lang=ui)
    assert sheet.TERM_OPEN not in sheet.render_text(document, lang=ui)
    assert sheet.TERM_OPEN not in sheet.render_html_doc(document, lang=ui)
    assert data == before and (i18n.current(), terms.current()) == globals_before
    assert strategy._num(1250) == "1 250"


@pytest.mark.parametrize("client", [None, "fr", "en", ""])
def test_none_and_terms_only_keep_the_whole_canonical_document(client):
    i18n.install("en")
    terms.install("en")
    data = packet()
    data["cycles"] = deepcopy(UNIT_CYCLES)
    before = deepcopy(data)
    canonical = strategy.detail_document(data, RULES, NOW)
    explicit = strategy.detail_document(data, RULES, NOW, lang=None, terms_code=client)
    assert explicit == canonical and asdict(explicit) == asdict(canonical)
    assert next(item for item in explicit.sections if item.key == "past_cycles") == expected_section(
        i18n.lang("fr", strict=True), "fr", canonical=True
    )
    assert sheet.render_text(explicit) == sheet.render_text(canonical)
    assert sheet.render_html_doc(explicit) == sheet.render_html_doc(canonical)
    assert data == before


@pytest.mark.parametrize("ui_code", ["fr", "en"])
@pytest.mark.parametrize("client", [None, ""])
def test_existing_empty_client_resolution_is_unchanged(ui_code, client):
    ui = i18n.lang(ui_code, strict=True)
    data = packet()
    data["cycles"] = deepcopy(UNIT_CYCLES)
    assert strategy.detail_document(data, RULES, NOW, lang=ui, terms_code=client) == expected_document(ui, ui_code)


@pytest.mark.parametrize("ui_code", ["fr", "en"])
@pytest.mark.parametrize("missing", ["absent", "none", "empty"])
def test_missing_cycles_preserve_the_whole_document_without_the_section(ui_code, missing):
    ui = i18n.lang(ui_code, strict=True)
    client = "fr" if ui_code == "en" else "en"
    data = packet()
    if missing == "absent":
        del data["cycles"]
    else:
        data["cycles"] = None if missing == "none" else []
    before = deepcopy(data)
    document = strategy.detail_document(data, RULES, NOW, lang=ui, terms_code=client)
    expected = expected_document(ui, client, include_cycles=False)
    assert document == expected and asdict(document) == asdict(expected)
    assert sheet.render_html_doc(document, lang=ui) == sheet.render_html_doc(expected, lang=ui)
    assert data == before


@pytest.mark.parametrize("ui_code", [None, "en"])
@pytest.mark.parametrize(
    ("value", "error"), [("invalid", ValueError), (float("inf"), OverflowError), (object(), TypeError)]
)
def test_invalid_counter_types_retain_the_existing_exception(ui_code, value, error):
    data = packet()
    data["cycles"][0]["undermining"] = value
    ui = None if ui_code is None else i18n.lang(ui_code, strict=True)
    with pytest.raises(error):
        strategy.detail_document(data, RULES, NOW, lang=ui, terms_code="fr")
