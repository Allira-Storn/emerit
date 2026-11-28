# SPDX-License-Identifier: GPL-3.0-or-later
"""Captured mining options retain one algorithm, literal rows and qualified factors."""

from __future__ import annotations

import html
import inspect
from copy import deepcopy
from pathlib import Path

import pytest

from emerit import i18n, sheet, terms
from emerit.app import present
from tests.test_candidates import RULES
from tests.test_here_screen import _candidate


@pytest.fixture(autouse=True)
def isolated_context():
    assert Path(present.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
    previous = i18n.current(), terms.current()
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def option(commodity="platinum", **changes):
    value = {
        "commodity": commodity,
        "usable": True,
        "station": "Opaque & <Port>",
        "pad": "L",
        "merits_per_ton": 100.5,
        "merits_per_hour": 12345.6,
        "rate_admitted": True,
        "sell_price": 200000,
        "measured": True,
        "share": 0.25,
    }
    value.update(changes)
    return value


def received():
    first = option()
    duplicate = option(station="Lower duplicate", merits_per_hour=9000)
    evidence = {
        "ring_options": {
            "Opaque 2 A Ring": {"options": [first, duplicate, option("painite", usable=False, merits_per_hour=999999)]},
            "Opaque 3 B Ring": {
                "options": [option("osmium", measured=False, hotspot=True, merits_per_ton=80, merits_per_hour=5000.4)]
            },
            "Opaque 4 A Ring": {
                "options": [
                    option(
                        "tritium",
                        measured=False,
                        prior=0.1,
                        station=None,
                        pad=None,
                        merits_per_ton=40,
                        merits_per_hour=0,
                    )
                ]
            },
            "Opaque 5 A Ring": {
                "options": [
                    option("water", measured=False, prior=0, merits_per_ton=None, merits_per_hour=None, sell_price=0)
                ]
            },
            "Opaque 6 A Ring": {
                "options": [option("painite", measured=False, merits_per_ton=None, merits_per_hour=None, sell_price=0)]
            },
        },
        "overlaps": [{"ring": "Opaque 2 A Ring", "commodity": "platinum", "res_class": "res_hazardous"}],
    }
    candidate = _candidate(
        system_name="Opaque",
        evidence=evidence,
        merit_score={
            "tons_per_hour": {"value": 1234.5, "source": "toi"},
            "penalty": {"value": 0.5},
            "loop_share": 0.75,
        },
    )
    return candidate, evidence


def expected_note(ui, factor=None, source=None, loop=True):
    if ui == "en":
        parts = [
            "rate used: 1,234 t/h (" + (source or "your measurements") + ")",
            "demand taken into account",
            factor or "penalty factor recorded in the assessment",
        ]
        if loop:
            parts.append("75% of the time spent mining")
        return (
            "Merits/t apply to the sale shown. Merits/h are not measurements of the yield of that mineral alone"
            " or of that ring. “Evidence” refers to the mineral’s presence. Reference values for this assessment: "
            + ", ".join(parts)
            + "."
        )
    parts = [
        "débit retenu : 1\u202f234 t/h (" + (source or "tes mesures") + ")",
        "demande prise en compte",
        factor or "facteur de pénalité renseigné dans l’évaluation",
    ]
    if loop:
        parts.append("75 % du temps en minage")
    return (
        "Les mérites/t concernent la vente indiquée. Les mérites/h ne valent pas une mesure du rendement du seul"
        " minerai ou de cet anneau. « Preuve » renseigne la présence du minerai. Références de l'évaluation : "
        + ", ".join(parts)
        + "."
    )


def scope_note(ui):
    if ui == "en":
        return "Merits/h are shown only for options evaluated separately."
    return "Les mérites/h ne sont affichés que pour les options évaluées séparément."


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("client", ["en", "fr"])
def test_complete_literal_options_and_note_keep_order_dedup_four_rows_and_context(ui, client):
    candidate, evidence = received()
    before = deepcopy((candidate, evidence))
    i18n.install("fr" if ui == "en" else "en")
    terms.install("fr" if client == "en" else "en")
    globals_before = i18n.current(), terms.current()
    shown = present._synthesis_targets_section(
        candidate, evidence, RULES, None, None, lang=i18n.lang(ui, strict=True), terms_code=client
    )
    mark = lambda key: sheet.marked_term("commodity", key, client)  # noqa: E731
    res = sheet.marked_term("site", "res_hazardous", client, short=True)
    columns = (
        ("Commodity", "Ring", "Station", "Merits/t", "Merits/h", "Evidence")
        if ui == "en"
        else ("Marchandise", "Anneau", "Station", "Mérites/t", "Mérites/h", "Preuve")
    )
    rows = [
        [
            mark("platinum"),
            "2 A Ring",
            "Opaque & <Port> (L)",
            "50",
            "12,346" if ui == "en" else "12\u202f346",
            ("measured 25%" if ui == "en" else "mesuré 25 %") + " + RES " + res,
        ],
        [mark("osmium"), "3 B Ring", "Opaque & <Port> (L)", "40", "5,000" if ui == "en" else "5\u202f000", "hotspot"],
        [mark("tritium"), "4 A Ring", "? (?)", "20", "0", "prior estimate ~10%" if ui == "en" else "a priori ~10 %"],
        [mark("water"), "5 A Ring", "Opaque & <Port> (L)", "-", "-", "prior estimate" if ui == "en" else "a priori"],
    ]
    expected = sheet.Section(
        "What to mine here" if ui == "en" else "Quoi miner ici",
        [
            ("note", scope_note(ui)),
            ("table", sheet.Table(columns, rows, numeric=frozenset({3, 4}), highlight=frozenset({0}))),
            ("note", expected_note(ui)),
        ],
        key="targets_here",
    )
    assert shown == expected and (candidate, evidence) == before
    assert (i18n.current(), terms.current()) == globals_before
    document = sheet.Document("", "", [], [shown], kind="synthesis")
    rendered = sheet.render_html_doc(document, lang=i18n.lang(ui))
    plain = sheet.render_text(document)
    assert "Opaque &amp; &lt;Port&gt;" in rendered and sheet.TERM_OPEN not in plain
    for family, key, short in [
        ("commodity", "platinum", False),
        ("commodity", "osmium", False),
        ("site", "res_hazardous", True),
    ]:
        word = terms.term(family, key, client, short=short)
        tip = terms.tip(family, key, client, translate=i18n.lang(ui).tr, short=short)
        assert word in plain
        if tip:
            encoded = html.escape(tip, quote=True).replace("\n", "&#10;")
            assert f'<span title="{encoded}">{html.escape(word)}</span>' in rendered
        else:
            assert f">{html.escape(word)}</td>" in rendered


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize(
    "applies,penalty,en,fr",
    [
        (False, {"value": None}, "penalties do not apply here", "pénalités sans objet ici"),
        (
            True,
            {"value": 0},
            "penalty factor recorded in the assessment",
            "facteur de pénalité renseigné dans l’évaluation",
        ),
        (
            True,
            {"value": None, "source": "site"},
            "penalties are reported as included in the local measurement; separate factor unknown",
            "pénalités signalées comme comprises dans la mesure locale ; facteur séparé inconnu",
        ),
        (
            None,
            {"value": None},
            "penalty factor unknown: no separate adjustment to merits/t",
            "facteur de pénalité inconnu : aucun ajustement séparé dans Mérites/t",
        ),
    ],
)
def test_complete_note_qualifies_each_penalty_branch_without_changing_the_factor(applies, penalty, en, fr, ui):
    candidate, evidence = received()
    candidate["penalties_apply"] = applies
    candidate["merit_score"]["penalty"] = penalty
    before = deepcopy(candidate)
    note = present._targets_note(candidate, 1234.5, lang=i18n.lang(ui, strict=True))
    assert note == expected_note(ui, en if ui == "en" else fr)
    if penalty.get("value") == 0:
        shown = present._synthesis_targets_section(candidate, evidence, RULES, None, None, lang=i18n.lang(ui))
        assert next(block for kind, block in shown.blocks if kind == "table").rows[0][3] == "100"
    assert candidate == before


@pytest.mark.parametrize(
    "source,en,fr",
    [
        ("site", "measured here", "mesuré ici"),
        ("appui", "measured in the support system", "mesuré à l'appui"),
        ("toi", "your measurements", "tes mesures"),
        ("loi", "measured formula (rules file)", "loi mesurée (fichier de règles)"),
        ("règles", "rules file", "fichier de règles"),
        ("opaque source", "?", "?"),
        (None, "?", "?"),
    ],
)
@pytest.mark.parametrize("ui", ["en", "fr"])
def test_source_labels_are_owned_keys_and_never_matched_against_received_prose(source, en, fr, ui):
    candidate, _ = received()
    candidate["merit_score"]["tons_per_hour"]["source"] = source
    assert present._targets_note(candidate, 1234.5, lang=i18n.lang(ui)) == expected_note(
        ui, source=en if ui == "en" else fr
    )


@pytest.mark.parametrize("loop", [None, 0, 1])
@pytest.mark.parametrize("ui", ["en", "fr"])
def test_zero_unknown_and_whole_loop_keep_the_existing_note_guard(loop, ui):
    candidate, _ = received()
    candidate["merit_score"]["loop_share"] = loop
    assert present._targets_note(candidate, 1234.5, lang=i18n.lang(ui)) == expected_note(ui, loop=False)


@pytest.mark.parametrize("rate", [None, 0])
def test_unknown_and_zero_rate_do_not_add_a_note(rate):
    candidate, evidence = received()
    candidate["merit_score"]["tons_per_hour"]["value"] = rate
    shown = present._synthesis_targets_section(candidate, evidence, RULES, None, None, lang=i18n.lang("en"))
    assert [kind for kind, _ in shown.blocks] == ["note", "table"]


@pytest.mark.parametrize(
    "changes,en,fr",
    [
        ({"measured": True, "share": None}, "measured", "mesuré"),
        ({"measured": True, "share": 0}, "measured 0%", "mesuré 0 %"),
        ({"measured": False, "hotspot": True}, "hotspot", "hotspot"),
        ({"measured": False, "prior": 0}, "prior estimate", "a priori"),
        ({"measured": False, "prior": 0.125}, "prior estimate ~12%", "a priori ~12 %"),
    ],
)
@pytest.mark.parametrize("ui", ["en", "fr"])
def test_presence_branches_keep_their_priority_and_zero_decimal_precision(changes, en, fr, ui):
    candidate = _candidate(merit_score={})
    evidence = {"ring_options": {"Opaque": {"options": [option(**changes)]}}}
    section = present._synthesis_targets_section(candidate, evidence, RULES, None, None, lang=i18n.lang(ui))
    assert next(block for kind, block in section.blocks if kind == "table").rows[0][5] == (en if ui == "en" else fr)


@pytest.mark.parametrize("ui", ["en", "fr"])
def test_empty_states_preserve_priority_opaque_reason_and_gap_identity(ui):
    candidate, evidence = received()
    language = i18n.lang(ui, strict=True)
    excluded = present._synthesis_targets_section(
        candidate, evidence, RULES, "excluded", "Opaque <reason>", lang=language
    )
    assert excluded.blocks == [("p", "none: system excluded" if ui == "en" else "aucune : système écarté")]
    blocked = present._synthesis_targets_section(candidate, evidence, RULES, None, "⊘ Opaque <reason>", lang=language)
    assert blocked.blocks == [
        (
            "p",
            "Mining earns no merits here. Reason (as received): minage sans mérite ici (Opaque <reason>)."
            if ui == "en"
            else "Le minage ne rapporte pas de mérites ici. Motif (texte reçu) : minage sans mérite ici (Opaque <reason>).",
        )
    ]
    empty = present._synthesis_targets_section(candidate, {}, RULES, None, None, lang=language)
    gap = empty.blocks[0][1]
    assert isinstance(gap, sheet.Gap) and gap.key == "no_target" and gap.annotations == present.NO_TARGET.annotations
    assert str(gap) == (
        "no usable sale option known in this system"
        if ui == "en"
        else "aucune option de vente utilisable connue dans ce système"
    )


@pytest.mark.parametrize(
    "rings,expected",
    [
        ([], "ring not specified"),
        (["Opaque 1 A Ring"], "1 A Ring"),
        (["Opaque 1 A Ring", "Opaque 2 A Ring", "Opaque 3 A Ring"], "1 A Ring, 2 A Ring …"),
    ],
)
def test_fallback_alternatives_use_the_same_fitting_ring_owner(monkeypatch, rings, expected):
    candidate = _candidate(system_name="Opaque")
    row = option(measured=False, prior=0.1)
    evidence = {"alternatives": [row, option("osmium", usable=False)], "rings": [{"opaque": True}]}
    calls = []

    def fitting(*args):
        calls.append(args)
        return rings

    monkeypatch.setattr(present, "fitting_rings", fitting)
    before = deepcopy(evidence)
    section = present._synthesis_targets_section(candidate, evidence, RULES, None, None, lang=i18n.lang("en"))
    assert len(calls) == 1 and calls[0] == (row, evidence["rings"], RULES)
    assert (
        next(block for kind, block in section.blocks if kind == "table").rows[0][1] == expected and evidence == before
    )


def test_canonical_leaf_callshapes_and_captured_summary_only_are_preserved(monkeypatch):
    candidate, evidence = received()
    calls = []
    original = present.marked_term

    def mark(*args, **kwargs):
        calls.append((args, kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(present, "marked_term", mark)
    canonical = present._synthesis_targets_section(candidate, evidence, RULES, None, None)
    assert all(len(args) == 2 and kwargs == {} for args, kwargs in calls)
    assert (
        present._synthesis_targets_section(candidate, evidence, RULES, None, None, terms_code="not-a-client")
        == canonical
    )
    assert inspect.signature(present._targets_note).parameters["lang"].kind is inspect.Parameter.KEYWORD_ONLY
    explicit = present._synthesis_targets_section(candidate, evidence, RULES, None, None, lang=i18n.lang("en"))
    assert explicit == present._synthesis_targets_section(
        candidate, evidence, RULES, None, None, lang=i18n.lang("en"), terms_code="en"
    )
    one = sheet.Document("", "", [], [explicit])
    assert present.facet_summary(one, "mining", lang=i18n.lang("en")) == []
    one.sections.insert(0, sheet.Section("opaque", [("p", "opaque")], key="mining"))
    assert present.facet_summary(one, "mining", lang=i18n.lang("en")) == [
        ("mining", "Mine"),
        ("targets_here", "What to mine here"),
    ]
    assert present.facet_summary(one, "mining", lang=None)[-1][0] == "targets_here"
