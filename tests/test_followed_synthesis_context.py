# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Receive the whole followed fact and its synthesis complement in one context."""

from __future__ import annotations

import html
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path

import pytest

from emerit import bgs, candidates, i18n, rank_prose, sheet, terms
from emerit.app import present
from emerit.msg import Msg
from tests.test_candidates import RULES

CONTEXTS = [("fr", "fr"), ("fr", "en"), ("en", "fr"), ("en", "en")]
FACTION = "O'paque & <Faction>"
ABSENT = object()


@pytest.fixture(autouse=True)
def restore_context():
    assert Path(present.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
    previous = i18n.current(), terms.current()
    yield
    i18n.install(previous[0])
    terms.install(previous[1])
    assert not rank_prose.is_structured()


def received(power="Li Yong-Rui"):
    return {
        "candidate": {
            "system_address": 42,
            "system_name": "Opaque & <System>",
            "status": "recommandable",
            "controlling_power": power,
            "pp_activity": "undermining",
            "best_activity": "power_kills",
            "chosen_activities": ["sell_mined_resources", "power_kills"],
            "activity_scores": [],
            "carrier_status": "sans objet",
            "evidence": {"jurisdiction": {"faction": FACTION, "system": True, "port": False}},
        }
    }, {"hold": {}, "hold_known": True, "cargo_count": 0}


def expected_warning(ui, power):
    if ui == "en":
        agents = f"{power}'s agents" if power else "other powers' agents"
        return f"⚠ {FACTION} holds jurisdiction here: shoot {agents} only, never the police or its ships."
    agents = (
        "des autres puissances"
        if not power
        else "d'Arissa Lavigny-Duval"
        if power == "Arissa Lavigny-Duval"
        else f"de {power}"
    )
    return (
        f"⚠ {FACTION} fait la loi ici : ne tire que sur les agents {agents}, jamais sur la police ni sur ses vaisseaux."
    )


def expected_document(ui, warning=ABSENT, *, canonical=False):
    english = ui == "en" and not canonical
    facts = [
        sheet.Fact(
            "verdict",
            "Verdict",
            "NOTHING TO FARM HERE: no workable sale known in this system"
            if english
            else "RIEN À EXPLOITER ICI : aucune vente exploitable connue dans ce système",
            strong=True,
        )
    ]
    if warning is not ABSENT:
        facts.append(sheet.Fact("followed", "Followed faction" if english else "Faction suivie", warning, strong=True))
    facts.append(
        sheet.Fact(
            "potential",
            "Potential here" if english else "Potentiel ici",
            sheet.Gap(
                "no score: retained price or mining rate missing"
                if english
                else "pas de score : prix retenu ou débit manquant",
                "score",
            ),
            strong=True,
            gap_key="score",
        )
    )
    return sheet.Document(
        "Synthèse",
        "recommandable",
        facts,
        [
            sheet.Section(
                "Hold: where to sell" if english else "Soute : où vendre",
                [
                    (
                        "p",
                        "soute vide de minerai (0 limpets)" if canonical else "Hold empty" if english else "Soute vide",
                    )
                ],
                key="hold",
            ),
            sheet.Section(
                "Cibles ici, par mérites" if canonical else "What to mine here" if english else "Quoi miner ici",
                [
                    (
                        "p",
                        sheet.Gap(
                            "no usable sale option known in this system"
                            if english
                            else "aucune option de vente utilisable connue dans ce système",
                            "no_target",
                        ),
                    )
                ],
                key="targets_here",
            ),
        ],
        kind="synthesis",
    )


def assert_complete_document(shown, expected):
    assert shown == expected
    potential = next(fact for fact in shown.facts if fact.key == "potential")
    gap = shown.sections[1].blocks[0][1]
    assert type(potential.value) is sheet.Gap
    assert (potential.value.key, potential.value.annotations) == ("score", ())
    assert type(gap) is sheet.Gap and (gap.key, gap.annotations) == ("no_target", ())


@pytest.mark.parametrize("ui,client", CONTEXTS)
@pytest.mark.parametrize("power", ["Li Yong-Rui", "Arissa Lavigny-Duval", None])
def test_real_warning_whole_fact_and_document_ignore_opposite_ambient_languages(ui, client, power):
    guide, live = received(power)
    before = deepcopy((guide, live))
    language = i18n.lang(ui, strict=True)
    i18n.install("en" if ui == "fr" else "fr")
    terms.install("en" if client == "fr" else "fr")
    ambient = i18n.current(), terms.current()
    native = bgs.jurisdiction_msg(FACTION, power)
    assert type(native) is Msg and not rank_prose.is_owned(native)
    warning = expected_warning(ui, power)
    shown = present.synthesis(guide, live, RULES, lang=language, terms_code=client)
    assert_complete_document(shown, expected_document(ui, warning))
    assert sheet.render_text(shown, lang=language).count(warning) == 1
    assert sheet.render_html_doc(shown, lang=language).count(html.escape(warning, quote=True)) == 1
    assert (guide, live) == before and (i18n.current(), terms.current()) == ambient


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize(
    "kwargs", [{}, {"lang": None}, {"terms_code": "invalid"}, {"lang": None, "terms_code": "invalid"}]
)
def test_none_language_keeps_native_str_or_structured_message_and_exact_owner_call(monkeypatch, nested, kwargs):
    guide, live = received()
    i18n.install("fr")
    terms.install("en")
    original, calls = candidates.followed_warning, []

    def receive(*args, **owner_kwargs):
        calls.append((args, owner_kwargs, rank_prose.is_structured()))
        return original(*args, **owner_kwargs)

    monkeypatch.setattr(present, "followed_warning", receive)
    with rank_prose.structured() if nested else nullcontext():
        shown = present.synthesis(guide, live, RULES, **kwargs)
        value = next(fact.value for fact in shown.facts if fact.key == "followed")
        assert type(value) is (Msg if nested else str)
        assert str(value) == expected_warning("fr", "Li Yong-Rui")
        assert_complete_document(shown, expected_document("fr", value, canonical=True))
        assert rank_prose.is_structured() is nested
    candidate = guide["candidate"]
    assert calls == [((candidate["evidence"], "undermining", "Li Yong-Rui", RULES, "power_kills"), {}, nested)]


@pytest.mark.parametrize("ui,client", CONTEXTS)
@pytest.mark.parametrize("missing", ["faction", "jurisdiction", "system-owner", "warning-activity"])
def test_real_jurisdiction_and_warn_guards_keep_the_complete_complement(ui, client, missing):
    guide, live = received()
    candidate = guide["candidate"]
    if missing == "faction":
        candidate["evidence"]["jurisdiction"]["faction"] = ""
    elif missing == "jurisdiction":
        candidate["evidence"] = {}
    elif missing == "system-owner":
        candidate["evidence"]["jurisdiction"]["system"] = False
    else:
        candidate["best_activity"] = ""
    before = deepcopy((guide, live))
    shown = present.synthesis(guide, live, RULES, lang=i18n.lang(ui, strict=True), terms_code=client)
    assert_complete_document(shown, expected_document(ui))
    assert (guide, live) == before


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_exclusion_suppresses_the_whole_followed_fact_without_skipping_its_owner(monkeypatch, ui):
    guide, live = received()
    guide["candidate"].update(status="exclu", reasons=["Opaque exclusion"])
    original, calls = candidates.followed_warning, []

    def receive(*args):
        calls.append(rank_prose.is_structured())
        return original(*args)

    monkeypatch.setattr(present, "followed_warning", receive)
    shown = present.synthesis(guide, live, RULES, lang=i18n.lang(ui), terms_code="fr")
    assert shown is not None and all(fact.key != "followed" for fact in shown.facts)
    assert calls == [True]


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("failure", [None, "owner", "render"])
@pytest.mark.parametrize("client", [None, "fr", ""])
def test_factory_once_restoration_before_render_and_presence_before_empty_render(monkeypatch, nested, failure, client):
    guide, live = received()
    language, calls = i18n.lang("en"), []

    class Warning(Msg):
        def render(self, lang=None, code=None):
            calls.append(("render", rank_prose.is_structured(), lang, code))
            assert rank_prose.is_structured() is nested
            if failure == "render":
                raise RuntimeError("render")
            return ""

    warning = Warning("pas de score")
    assert not rank_prose.is_owned(warning)

    def owner(*args):
        calls.append(("owner", rank_prose.is_structured(), args))
        assert rank_prose.is_structured()
        if failure == "owner":
            raise RuntimeError("owner")
        return warning

    monkeypatch.setattr(present, "followed_warning", owner)
    with rank_prose.structured() if nested else nullcontext():
        if failure:
            with pytest.raises(RuntimeError, match=failure):
                present.synthesis(guide, live, RULES, lang=language, terms_code=client)
        else:
            shown = present.synthesis(guide, live, RULES, lang=language, terms_code=client)
            assert_complete_document(shown, expected_document("en", ""))
        assert rank_prose.is_structured() is nested
    assert calls[0] == (
        "owner",
        True,
        (guide["candidate"]["evidence"], "undermining", "Li Yong-Rui", RULES, "power_kills"),
    )
    expected = [] if failure == "owner" else [("render", nested, language, "en" if client is None else client)]
    assert calls[1:] == expected


@pytest.mark.parametrize("value", [None, "", "raison non précisée <opaque>"])
def test_absent_or_opaque_warning_is_not_retranslated(monkeypatch, value):
    guide, live = received()
    monkeypatch.setattr(present, "followed_warning", lambda *_args: value)
    shown = present.synthesis(guide, live, RULES, lang=i18n.lang("en", strict=True), terms_code="fr")
    assert_complete_document(shown, expected_document("en", value if value else ABSENT))


def test_custom_warning_does_not_gain_a_render_protocol(monkeypatch):
    class Opaque:
        def __init__(self):
            self.calls = 0

        def __str__(self):
            self.calls += 1
            return "raison non précisée <custom>"

        def render(self, *_args):
            raise AssertionError("Custom warning is opaque")

    guide, live = received()
    warning = Opaque()
    monkeypatch.setattr(present, "followed_warning", lambda *_args: warning)
    shown = present.synthesis(guide, live, RULES, lang=i18n.lang("en", strict=True), terms_code="fr")
    assert_complete_document(shown, expected_document("en", "raison non précisée <custom>"))
    assert warning.calls == 1
