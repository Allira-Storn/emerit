# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Whole public header witnesses, independent of its composers and ambient language."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from emerit import i18n, rank_prose, terms
from emerit.app import present

CONTEXTS = (("fr", "fr"), ("fr", "en"), ("en", "fr"), ("en", "en"))
FIELDS = ("name", "status", "chip", "chip_tip", "line", "line_tip", "target", "known")
TIPS = {
    ("fr", "fr"): "terme du client français, relevé sur un panneau du jeu\nclient anglais : Stronghold",
    ("fr", "en"): "terme du client anglais\nclient français : Défendu",
    ("en", "fr"): "French client term, read on a game panel\nEnglish client: Stronghold",
    ("en", "en"): "English client term\nFrench client: Défendu",
}


@pytest.fixture(autouse=True)
def isolated_languages():
    assert Path(present.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
    previous = i18n.current(), terms.current()
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def captured(ui, client):
    language = i18n.lang(ui, strict=True)
    i18n.install("en" if ui == "fr" else "fr")
    terms.install("en" if client == "fr" else "fr")
    return language


def received(**changes):
    row = {
        "system_name": "Opaque <A & B>",
        "system_address": 2**63 - 1,
        "status": "à vérifier",
        "controlling_power": "Opaque Power",
        "powerplay_state": "Stronghold",
        "pp_activity": "reinforcement",
        "bonus": -0.35,
        "population": 5_400_000,
        "controlling_faction": "Opaque Faction",
        "penalties_apply": False,
        "evidence": {
            "check_points": [
                {
                    "text": "Opaque terminal (`emerit enrich`)",
                    "label": "Opaque first",
                    "commands": ["emerit enrich"],
                    "kind": "stations",
                    "automatic": True,
                },
                {"text": "Opaque second", "label": "Unused label", "commands": []},
            ]
        },
    }
    row.update(changes)
    return row


def context_witness(ui, client):
    effect = "renforcement" if client == "fr" else "Reinforcement"
    penalty = "déstabilisation" if client == "fr" else "Undermining"
    if ui == "fr":
        return (
            f"{effect} (extrait et vendu ici), bonus -35 % ; distance au front inconnue ; population 5,4 M ; "
            f"pénalités de {penalty} : sans objet ici ({effect})"
        )
    return (
        f"{effect} (mined and sold here), -35% bonus; distance to the front line unknown; population 5.4 M; "
        f"{penalty} penalties: not applicable here ({effect})"
    )


def whole_header(ui, client):
    state = "Défendu" if client == "fr" else "Stronghold"
    line = (
        f"Système de ta puissance ({state}) · ici tu renforces, mérites −35\u00a0% · "
        "Opaque Faction contrôle · 5,4 M hab."
        if ui == "fr"
        else f"Your power's system ({state}) · here you reinforce, merits −35% · Opaque Faction in control · pop. 5.4 M"
    )
    return {
        "name": "Opaque <A & B>",
        "status": "à vérifier",
        "chip": "? à confirmer sur place : 2 points" if ui == "fr" else "? to check on site: 2 points",
        "chip_tip": (
            "À confirmer sur place :\n☐ Opaque first\n☐ Opaque second"
            if ui == "fr"
            else "To check on site:\n☐ Opaque first\n☐ Opaque second"
        ),
        "line": line,
        "line_tip": TIPS[ui, client] + "\n\n" + context_witness(ui, client),
        "target": "Opaque target",
        "known": True,
    }


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_whole_header_captures_ui_client_and_preserves_the_complete_input(ui, client):
    language = captured(ui, client)
    guide = {"candidate": received(), "target": "Opaque target", "system_name": "Unused guide name"}
    live = {"star_system": "Unused live name", "opaque": [1, 2]}
    before = deepcopy((guide, live))
    actual = present.here_header(guide, live, "A different power", lang=language, terms_code=client)
    assert actual == whole_header(ui, client)
    assert tuple(actual) == FIELDS and type(actual["known"]) is bool
    assert (guide, live) == before


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_complete_line_uses_effect_precedence_and_keeps_focus_separate_from_targets(ui, client):
    language = captured(ui, client)
    state = "Exploité" if client == "fr" else "Exploited"
    row = {
        "controlling_power": "Arissa Lavigny-Duval",
        "powerplay_state": "Exploited",
        "pp_activity": "undermining",
        "vulnerability": 1.5,
        "bonus": 0,
        "focused": True,
        "population": 0,
        "personal_target": True,
        "squad_target": True,
    }
    before = deepcopy(row)
    expected = (
        f"Système tenu par Arissa Lavigny-Duval ({state}) · ici tu déstabilises, vente de minerai ×1,5, "
        "⌖ cible Powerplay d'Arissa Lavigny-Duval aujourd'hui"
        if ui == "fr"
        else f"System held by Arissa Lavigny-Duval ({state}) · here you undermine, ore sales ×1.5, "
        "⌖ Powerplay target of Arissa Lavigny-Duval today"
    )
    assert present.here_line(row, "Arissa Lavigny-Duval", lang=language, terms_code=client) == expected
    assert row == before
    row.update(pp_activity="reinforcement", controlling_power="A contradictory owner", focused=True, bonus=0.25)
    expected = (
        f"Système de ta puissance ({state}) · ici tu renforces, mérites +25\u00a0%"
        if ui == "fr"
        else f"Your power's system ({state}) · here you reinforce, merits +25%"
    )
    assert present.here_line(row, "Arissa Lavigny-Duval", lang=language, terms_code=client) == expected


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_complete_line_distinguishes_unoccupied_unknown_and_opaque_owner(ui, client):
    language = captured(ui, client)
    cases = [
        (
            {"powerplay_state": "Unoccupied", "pp_activity": "acquisition"},
            "Système inoccupé · ici tu acquiers",
            "Unoccupied system · here you acquire",
        ),
        ({}, "État Powerplay inconnu", "Powerplay state unknown"),
        (
            {"controlling_power": "O'paque <&>", "powerplay_state": "Opaque State"},
            "Système tenu par O'paque <&> (Opaque State)",
            "System held by O'paque <&> (Opaque State)",
        ),
        (
            {"controlling_power": "O'paque <&>"},
            "Système tenu par O'paque <&>",
            "System held by O'paque <&>",
        ),
    ]
    for row, french, english in cases:
        before = deepcopy(row)
        assert present.here_line(row, None, lang=language, terms_code=client) == (french if ui == "fr" else english)
        assert row == before


@pytest.mark.parametrize("ui", ("fr", "en"))
def test_population_thresholds_and_bonus_signs_are_selected_before_rounding(ui):
    language = captured(ui, ui)
    populations = [
        (None, "?", "?"),
        (0, "0", "0"),
        (999, "999", "999"),
        (1000, "1 k", "1 k"),
        (999_999, "1000 k", "1000 k"),
        (1_000_000, "1,0 M", "1.0 M"),
        (999_999_999, "1000,0 M", "1000.0 M"),
        (1_000_000_000, "1,0 G", "1.0 G"),
    ]
    for value, french, english in populations:
        number = french if ui == "fr" else english
        assert present.population_text(value, lang=language) == number
        expected = "État Powerplay inconnu" if ui == "fr" else "Powerplay state unknown"
        if value:
            expected += f" · {number} hab." if ui == "fr" else f" · pop. {number}"
        assert present.here_line({"population": value}, None, lang=language, terms_code=ui) == expected
    for value, french, english in [
        (-0.0001, "−0\u00a0%", "−0%"),
        (-0.0, "0\u00a0%", "0%"),
        (0.25, "+25\u00a0%", "+25%"),
        (-0.35, "−35\u00a0%", "−35%"),
    ]:
        assert present._signed_percent(value, lang=language) == (french if ui == "fr" else english)
    with pytest.raises(TypeError):
        present._signed_percent(None, lang=language)


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_owned_points_render_only_display_and_legacy_words_stay_opaque(ui, client):
    language = captured(ui, client)
    with rank_prose.structured():
        owned_text = rank_prose.text("Système tenu par {0}", "Unused owned text")
        owned_label = rank_prose.text("Système de ta puissance")
    row = received(
        evidence={
            "check_points": [
                {"text": owned_text, "label": owned_label, "commands": ["private command"]},
                {"text": "Système inoccupé", "label": "Unused label"},
            ]
        }
    )
    guide = {"candidate": row, "target": "Opaque target"}
    expected = whole_header(ui, client)
    expected["chip_tip"] = (
        "À confirmer sur place :\n☐ Système de ta puissance\n☐ Système inoccupé"
        if ui == "fr"
        else "To check on site:\n☐ Your power's system\n☐ Système inoccupé"
    )
    before = deepcopy(guide)
    with rank_prose.structured():
        assert present.here_header(guide, None, None, lang=language, terms_code=client) == expected
        assert rank_prose.is_structured()
    assert guide == before and rank_prose.is_owned(owned_text) and rank_prose.is_owned(owned_label)


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_verified_uses_its_original_list_and_preserves_opaque_foreign_protocol(ui, client):
    language = captured(ui, client)

    class Foreign(str):
        def render(self, *_args, **_kwargs):
            pytest.fail("A foreign string is never a received owned message")

    with rank_prose.structured():
        owned = rank_prose.text("Système tenu par {0}", "O'paque <&>")
    row = received(
        status="recommandable",
        evidence={"verified": [owned, Foreign("Système inoccupé")], "verified_points": [{"text": "Never select"}]},
    )
    expected = whole_header(ui, client)
    expected["status"] = "recommandable"
    expected["chip"] = "✓ vérifié" if ui == "fr" else "✓ verified"
    expected["chip_tip"] = (
        "Vérifié par toi :\n✓ Système tenu par O'paque <&>\n✓ Système inoccupé"
        if ui == "fr"
        else "Verified by you:\n✓ System held by O'paque <&>\n✓ Système inoccupé"
    )
    assert (
        present.here_header({"candidate": row, "target": "Opaque target"}, None, None, lang=language, terms_code=client)
        == expected
    )
    assert row["evidence"]["verified"][0] is owned


@pytest.mark.parametrize("ui", ("fr", "en"))
def test_an_empty_owned_verified_leaf_does_not_make_its_received_list_empty(ui):
    language = captured(ui, ui)
    owned = rank_prose.owned("")
    row = received(status="recommandable", evidence={"verified": [owned]})
    expected = whole_header(ui, ui)
    expected["status"] = "recommandable"
    expected["chip"] = "✓ vérifié" if ui == "fr" else "✓ verified"
    expected["chip_tip"] = "Vérifié par toi :\n✓ " if ui == "fr" else "Verified by you:\n✓ "
    assert (
        present.here_header({"candidate": row, "target": "Opaque target"}, None, None, lang=language, terms_code=ui)
        == expected
    )
    assert row["evidence"]["verified"] == [owned]


def test_check_scope_is_restored_before_render_and_when_the_factory_or_render_fails(monkeypatch):
    language = captured("en", "fr")

    class ProbeError(Exception):
        pass

    def failed_points(_candidate):
        assert rank_prose.is_structured()
        raise ProbeError("factory")

    with monkeypatch.context() as patch:
        patch.setattr(present.checks, "points", failed_points)
        with pytest.raises(ProbeError, match="factory"):
            present.here_header({"candidate": received()}, None, None, lang=language, terms_code="fr")
        assert not rank_prose.is_structured()
        with rank_prose.structured():
            with pytest.raises(ProbeError, match="factory"):
                present.here_header({"candidate": received()}, None, None, lang=language, terms_code="fr")
            assert rank_prose.is_structured()
    with rank_prose.structured():
        owned = rank_prose.text("Système de ta puissance")

    def failed_render(value, context):
        assert value is owned and context.lang is language and context.terms_code == "fr"
        assert not rank_prose.is_structured()
        raise ProbeError("renderer")

    monkeypatch.setattr(rank_prose, "render", failed_render)
    row = received(evidence={"check_points": [{"text": owned}]})
    with pytest.raises(ProbeError, match="renderer"):
        present.here_header({"candidate": row}, None, None, lang=language, terms_code="fr")
    assert not rank_prose.is_structured()


@pytest.mark.parametrize("ui", ("fr", "en"))
def test_pending_cardinals_keep_the_real_points_and_the_whole_package(monkeypatch, ui):
    language = captured(ui, ui)
    for count in (0, 1, 2, 1234):
        points = [SimpleNamespace(display=f"Opaque point {index}") for index in range(count)]
        calls = []

        def read_points(row, *, captured_calls=calls, captured_points=points):
            captured_calls.append(row)
            return captured_points

        monkeypatch.setattr(present.checks, "points", read_points)
        row = received()
        expected = whole_header(ui, ui)
        expected["chip"] = "? à confirmer sur place" if ui == "fr" else "? to check on site"
        expected["chip_tip"] = ""
        if count:
            number = ("1\u202f234" if ui == "fr" else "1,234") if count == 1234 else str(count)
            word = "point" if count == 1 else "points"
            expected["chip"] += (" : " if ui == "fr" else ": ") + f"{number} {word}"
            prefix = "À confirmer sur place :" if ui == "fr" else "To check on site:"
            expected["chip_tip"] = prefix + "\n" + "\n".join(f"☐ Opaque point {i}" for i in range(count))
        assert (
            present.here_header({"candidate": row, "target": "Opaque target"}, None, None, lang=language, terms_code=ui)
            == expected
        )
        assert calls == [row]


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_other_statuses_do_not_read_checks_and_keep_full_exclusion_values(monkeypatch, ui, client):
    language = captured(ui, client)
    monkeypatch.setattr(present.checks, "points", lambda *_a, **_k: pytest.fail("No pending status"))
    cases = [
        ("recommandable", {}, [], "✓ vérifié", "✓ verified", "", ""),
        ("Opaque <status>", {}, [], "? Opaque <status>", "? Opaque <status>", "", ""),
        (
            "exclu",
            {"exclusion": "Opaque evidence"},
            ["Not selected"],
            "⊘ écarté",
            "⊘ excluded",
            "Opaque evidence",
            "Opaque evidence",
        ),
        ("exclu", {}, ["", "Never selected"], "⊘ écarté", "⊘ excluded", "", ""),
        ("exclu", {}, [], "⊘ écarté", "⊘ excluded", "raison non précisée", "reason not specified"),
    ]
    for status, evidence, reasons, french_chip, english_chip, french_tip, english_tip in cases:
        row = received(status=status, evidence=evidence, reasons=reasons)
        expected = whole_header(ui, client)
        expected.update(status=status, chip=french_chip if ui == "fr" else english_chip)
        expected["chip_tip"] = french_tip if ui == "fr" else english_tip
        assert (
            present.here_header(
                {"candidate": row, "target": "Opaque target"}, None, None, lang=language, terms_code=client
            )
            == expected
        )


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_absent_candidate_branches_never_consume_game_terms(monkeypatch, ui, client):
    language = captured(ui, client)
    monkeypatch.setattr(present, "context_text", lambda *_a, **_k: pytest.fail("No candidate context"))
    monkeypatch.setattr(terms, "term", lambda *_a, **_k: pytest.fail("No candidate game term"))
    empty = {
        "name": "Aucun système" if ui == "fr" else "No system",
        "status": None,
        "chip": "",
        "chip_tip": "",
        "line": "",
        "line_tip": "",
        "target": None,
        "known": False,
    }
    assert present.here_header(None, None, None, lang=language, terms_code="") == empty
    assert present.here_header({"candidate": {}}, {}, None, lang=language, terms_code=client) == empty
    expected = dict(empty)
    expected.update(
        name="Opaque live <&>",
        chip="système non évalué" if ui == "fr" else "system not evaluated",
        known=True,
    )
    assert (
        present.here_header(
            {"candidate": {}, "system_name": "Unused guide"},
            {"star_system": "Opaque live <&>"},
            None,
            lang=language,
            terms_code=client,
        )
        == expected
    )


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_an_evaluated_candidate_keeps_guide_name_fallback_and_its_whole_package(ui, client):
    language = captured(ui, client)
    row = received(system_name="")
    guide = {"candidate": row, "system_name": "Guide O'paque <&>", "target": "Opaque target"}
    before = deepcopy(guide)
    expected = whole_header(ui, client)
    expected["name"] = "Guide O'paque <&>"
    assert (
        present.here_header(guide, {"star_system": "Unused live"}, None, lang=language, terms_code=client) == expected
    )
    guide.pop("system_name")
    expected["name"] = "?"
    assert present.here_header(guide, None, None, lang=language, terms_code=client) == expected
    assert guide == {key: value for key, value in before.items() if key != "system_name"}


@pytest.mark.parametrize("ui", ("fr", "en"))
def test_missing_client_uses_captured_ui_and_empty_client_is_forwarded(monkeypatch, ui):
    language = captured(ui, ui)
    guide = {"candidate": received(), "target": "Opaque target"}
    assert present.here_header(guide, None, None, lang=language) == whole_header(ui, ui)
    observed = []
    original = terms.term

    def term(family, key, code=None, **kwargs):
        observed.append((family, key, code))
        return original(family, key, code, **kwargs)

    monkeypatch.setattr(terms, "term", term)
    with pytest.raises(ValueError):
        present.here_line({"powerplay_state": "Stronghold"}, None, lang=language, terms_code="")
    assert observed == [("pp_state", "Stronghold", "")]


def test_default_and_terms_only_keep_the_parent_package_and_positional_child_calls(monkeypatch):
    i18n.install("fr")
    terms.install("fr")
    guide = {"candidate": received(), "target": "Opaque target"}
    calls = []
    for name in ("here_line", "context_text"):
        original = getattr(present, name)

        def receive(*args, _name=name, _original=original, **kwargs):
            calls.append((_name, len(args), kwargs))
            return _original(*args, **kwargs)

        monkeypatch.setattr(present, name, receive)
    expected = whole_header("fr", "fr")
    expected["line_tip"] = expected["line_tip"].replace("bonus -35 %", "bonus -35%")
    for kwargs in ({}, {"lang": None, "terms_code": "not-a-client"}):
        calls.clear()
        assert present.here_header(guide, None, None, **kwargs) == expected
        assert calls == [("here_line", 2, {}), ("context_text", 1, {})]


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_captured_context_is_forwarded_to_the_existing_context_owner(monkeypatch, ui, client):
    language = captured(ui, client)
    row = received()
    calls = []

    def context(candidate, code=None, **kwargs):
        calls.append((candidate, code, kwargs))
        return "Opaque complete owner context"

    monkeypatch.setattr(present, "context_text", context)
    expected = whole_header(ui, client)
    expected["line_tip"] = TIPS[ui, client] + "\n\nOpaque complete owner context"
    assert (
        present.here_header({"candidate": row, "target": "Opaque target"}, None, None, lang=language, terms_code=client)
        == expected
    )
    assert calls == [(row, client, {"ui_lang": language})]
