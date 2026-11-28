# SPDX-License-Identifier: GPL-3.0-or-later
"""Captured cargo text preserves quantities, unknowns and canonical call shapes."""

from __future__ import annotations

import inspect
from copy import deepcopy
from pathlib import Path

import pytest

from emerit import i18n, sheet, terms
from emerit.app import present
from tests.test_candidates import RULES
from tests.test_here_screen import _candidate


@pytest.fixture(autouse=True)
def isolated_languages():
    assert Path(present.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
    previous = i18n.current(), terms.current()
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def received(**changes):
    return {
        "known": True,
        "hold": {"waterpurifiers": 1234, "lavianbrandy": 3},
        "held": 1237,
        "cargo_count": 1245,
        "capacity": 2000,
        "free": 755,
        "full": False,
        "ship": "Opaque & <ship>",
        **changes,
    }


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("client", ["en", "fr"])
def test_identified_and_unitemised_cargo_use_the_captured_language(ui, client):
    cargo = received()
    plan = {"items": [{}], "total_merits": 1537.4, "stations": ["A & <Port>", "Beta's Quay"]}
    before = deepcopy((cargo, plan))
    language = i18n.lang(ui, strict=True)
    i18n.install("fr" if ui == "en" else "en")
    terms.install(client)
    globals_before = i18n.current(), terms.current()
    expected = (
        "Opaque & <ship>: 1,237 t of identified cargo → ≈ 1,537 merits, 2 stations: A & <Port>, Beta's Quay; "
        "8 t not itemised; 755 t free of 2,000"
        if ui == "en"
        else "Opaque & <ship> : 1\u202f237 t de marchandises identifiées → ≈ 1\u202f537 mérites, "
        "2 stations : A & <Port>, Beta's Quay ; 8 t non détaillées ; 755 t libres sur 2\u202f000"
    )
    assert present.hold_line(cargo, plan, lang=language) == expected
    assert (cargo, plan) == before and (i18n.current(), terms.current()) == globals_before


BRANCHES = [
    (
        {"known": False, "hold": {"iridium": 1625}, "held": 1625, "cargo_count": 173, "free": 39, "capacity": 212},
        "173 t in hold · contents unknown · 39 t free of 212",
        "173 t en soute · contenu inconnu · 39 t libres sur 212",
    ),
    (
        {"known": False, "cargo_count": None, "free": None, "capacity": None},
        "Hold unknown (inventory not read)",
        "Soute inconnue (inventaire non lu)",
    ),
    (
        {"hold": {}, "held": 0, "cargo_count": 22, "full": True, "free": 0, "capacity": 22},
        "Cargo: 22 t · contents not itemised · near capacity; 0 t free of 22",
        "Cargaison : 22 t · contenu non détaillé · près de sa capacité ; 0 t libres sur 22",
    ),
    (
        {"hold": {}, "held": 0, "cargo_count": 0, "full": True, "free": 1, "capacity": 1},
        "Hold empty; 1 t free of 1",
        "Soute vide ; 1 t libres sur 1",
    ),
    (
        {"hold": {}, "held": 0, "cargo_count": None, "free": None},
        "Cargo unknown",
        "Cargaison inconnue",
    ),
    (
        {"hold": {}, "held": 0, "cargo_count": -2, "full": True, "free": None},
        "Cargo: -2 t · contents not itemised",
        "Cargaison : -2 t · contenu non détaillé",
    ),
    (
        {"hold": {}, "held": 0, "cargo_count": "22", "free": None},
        "Cargo unknown",
        "Cargaison inconnue",
    ),
    (
        {"hold": {"waterpurifiers": 10}, "held": 10, "cargo_count": 10, "free": None},
        "10 t of identified cargo; 0 t not itemised",
        "10 t de marchandises identifiées ; 0 t non détaillées",
    ),
    (
        {"hold": {"waterpurifiers": 10}, "held": 10, "cargo_count": None, "free": None},
        "10 t of identified cargo",
        "10 t de marchandises identifiées",
    ),
]


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("changes,english,french", BRANCHES)
def test_empty_unknown_zero_and_remainder_keep_their_distinct_meaning(ui, changes, english, french):
    cargo = received(ship=None, **changes)
    plan = {"items": [], "total_merits": 999999, "stations": ["Old port"]}
    before = deepcopy((cargo, plan))
    i18n.install("fr" if ui == "en" else "en")
    assert present.hold_line(cargo, plan, lang=i18n.lang(ui, strict=True)) == (english if ui == "en" else french)
    assert (cargo, plan) == before


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("merits,english,french", [(None, "-", "-"), (0, "0", "0"), (1234, "1,234", "1\u202f234")])
@pytest.mark.parametrize("stations", [[], ["One opaque port"]])
def test_sale_merits_keep_unknown_zero_and_single_station_omission(ui, merits, english, french, stations):
    cargo = received(ship=None, cargo_count=None, free=None)
    plan = {"items": [{}], "total_merits": merits, "stations": stations}
    expected = (
        f"1,237 t of identified cargo → ≈ {english} merits"
        if ui == "en"
        else f"1\u202f237 t de marchandises identifiées → ≈ {french} mérites"
    )
    assert present.hold_line(cargo, plan, lang=i18n.lang(ui, strict=True)) == expected


@pytest.mark.parametrize("capacity", [None, 0, False, 1, True, 2000])
@pytest.mark.parametrize("count", [None, 0, False, 1, True])
def test_existing_integer_admission_and_full_flags_are_not_changed(capacity, count):
    guide = {"candidate": {"evidence": {"cargo_capacity": capacity}}}
    live = {"hold_known": True, "hold": {"waterpurifiers": True, "lavianbrandy": False}, "cargo_count": count}
    before = deepcopy((guide, live))
    cargo = present.hold_state(guide, live)
    saved = deepcopy(cargo)
    assert cargo["hold"] == {"waterpurifiers": 1} and cargo["held"] == 1
    present.hold_line(cargo, None, lang=i18n.lang("en", strict=True))
    assert cargo == saved and (guide, live) == before
    assert cargo["cargo_count"] is count


@pytest.mark.parametrize("known", [None, 0, True, False])
def test_only_explicit_false_makes_the_detail_unknown(known):
    live = {"hold_known": known, "hold": {"waterpurifiers": 10}, "cargo_count": 15}
    cargo = present.hold_state(None, live)
    expected = (
        "15 t in hold · contents unknown"
        if known is False
        else "10 t of identified cargo → ≈ 999,999 merits; 5 t not itemised"
    )
    assert present.hold_line(cargo, {"items": [{}], "total_merits": 999999}, lang=i18n.lang("en")) == expected


def test_the_new_language_inputs_are_optional_and_keyword_only():
    for function in (present.hold_line, present.synthesis):
        parameter = inspect.signature(function).parameters["lang"]
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY and parameter.default is None


@pytest.mark.parametrize("ui", ["en", "fr"])
def test_default_line_keeps_its_legacy_text_and_spacing(ui):
    i18n.install(ui)
    cargo = received()
    plan = {"items": [{}], "total_merits": 1537.4, "stations": ["A & <Port>", "Beta's Quay"]}
    expected = (
        "Opaque & <ship> : 1237 t de minerai → ≈ 1\u202f537 mérites, 2 stations : A & <Port>, Beta's Quay ; "
        "8 limpets ; 755 t libres sur 2000"
    )
    assert present.hold_line(cargo, plan) == expected
    assert present.hold_line(cargo, plan, lang=None) == expected
    assert present.hold_line(received(ship=None, hold={}, cargo_count=22, full=True), None) == (
        "soute vide de minerai (22 limpets, qui remplissent la soute) ; 755 t libres sur 2000"
    )


@pytest.mark.parametrize("has_hold", [True, False])
@pytest.mark.parametrize("explicit", [False, True])
def test_synthesis_changes_only_its_received_line_and_preserves_default_child_calls(monkeypatch, has_hold, explicit):
    i18n.install("fr")
    live = {"hold_known": True, "hold": {"waterpurifiers": 10} if has_hold else {}, "cargo_count": 15}
    guide = {"candidate": _candidate(evidence={"cargo_capacity": 20})}
    before = deepcopy((guide, live))
    canonical = present.synthesis(guide, live, RULES, observed=True)
    original = present.hold_line
    calls = []

    def receive(*args, **kwargs):
        calls.append((len(args), kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(present, "hold_line", receive)
    language = i18n.lang("en", strict=True)
    shown = present.synthesis(guide, live, RULES, observed=True, lang=language if explicit else None)
    assert calls == [(2, {"lang": language} if explicit else {})]
    held = sheet.section_by_key(shown, "hold")
    expected = (
        "10 t of identified cargo; 5 t not itemised; 5 t free of 20"
        if has_hold
        else "Cargo: 15 t · contents not itemised; 5 t free of 20"
    )
    assert held is not None
    if explicit:
        expected_blocks = (
            [
                (
                    "table",
                    sheet.Table(
                        ("Commodity", "t", "Destination", "Demand", "Counted (t)", "Merits ≈"),
                        [
                            [
                                sheet.marked_term("commodity", "waterpurifiers", "en"),
                                "10",
                                "no suitable buyer found here",
                                "-",
                                "-",
                                "-",
                            ]
                        ],
                        numeric=frozenset({1, 3, 4, 5}),
                        strong=frozenset({2}),
                    ),
                ),
                ("strong", expected),
            ]
            if has_hold
            else [("p", expected)]
        )
        assert held == sheet.Section("Hold: where to sell", expected_blocks, key="hold")
        canonical_hold = sheet.section_by_key(canonical, "hold")
        index = shown.sections.index(held)
        shown.sections[index] = canonical_hold
        targets = sheet.section_by_key(shown, "targets_here")
        gap = sheet.Gap("no usable sale option known in this system", "no_target")
        assert targets == sheet.Section("What to mine here", [("p", gap)], key="targets_here")
        assert isinstance(targets.blocks[0][1], sheet.Gap) and targets.blocks[0][1].key == "no_target"
        canonical_targets = sheet.section_by_key(canonical, "targets_here")
        shown.sections[shown.sections.index(targets)] = canonical_targets
        potential = next(fact for fact in shown.facts if fact.key == "potential")
        assert potential == sheet.Fact(
            "potential",
            "Potential here",
            sheet.Gap("no score: retained price or mining rate missing", "score"),
            strong=True,
            gap_key="score",
        )
        assert isinstance(potential.value, sheet.Gap)
        assert potential.value.key == "score" and potential.value.annotations == ()
        canonical_potential = next(fact for fact in canonical.facts if fact.key == "potential")
        shown.facts[shown.facts.index(potential)] = canonical_potential
        verdict = next(fact for fact in shown.facts if fact.key == "verdict")
        assert verdict == sheet.Fact(
            "verdict",
            "Verdict",
            "NOTHING TO FARM HERE: no workable sale known in this system",
            strong=True,
        )
        canonical_verdict = next(fact for fact in canonical.facts if fact.key == "verdict")
        shown.facts[shown.facts.index(verdict)] = canonical_verdict
    assert shown == canonical and (guide, live) == before


@pytest.mark.parametrize("has_hold", [True, False])
def test_here_projection_preserves_the_line_and_keeps_the_existing_table_guard(has_hold):
    guide = {"candidate": _candidate(evidence={"cargo_capacity": 20})}
    live = {"hold_known": True, "hold": {"waterpurifiers": 10} if has_hold else {}, "cargo_count": 15}
    synthesis = present.synthesis(guide, live, RULES, lang=i18n.lang("en", strict=True))
    original = deepcopy(synthesis)
    shown = present.here_documents(None, synthesis, guide["candidate"])
    facets = present.here_facets({"synthesis": shown["synthesis"]})
    cargo = sheet.section_by_key(facets["todo"], "hold")
    if has_hold:
        assert cargo is not None and any(kind == "table" for kind, _ in cargo.blocks)
        assert ("strong", "10 t of identified cargo; 5 t not itemised; 5 t free of 20") in cargo.blocks
    else:
        assert cargo is None
    assert synthesis == original
