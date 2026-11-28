"""Captured penalty explanations preserve reading facts and canonical defaults."""

from __future__ import annotations

import inspect
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path

import pytest

from emerit import i18n, terms
from emerit.app import present

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)
STAMP = "2026-09-14T18:00:00Z"
MINING = frozenset({"sell_mined_resources"})


@pytest.fixture(autouse=True)
def isolated_languages():
    """Use finite pure facts and explicit time without replacing datetime codecs."""
    root = Path(__file__).resolve().parents[1]
    assert Path(present.__file__).resolve().is_relative_to(root / "src")
    old_ui, old_terms = i18n.current(), terms.current()
    i18n.install("fr")
    terms.install("fr")
    yield
    i18n.install(old_ui)
    terms.install(old_terms)


def candidate(**changes):
    return {"penalties_apply": True, "pp_activity": "undermining", **changes}


def expected_info(kind, ui, client):
    """Assert complete UI shells while obtaining client words from their owner."""

    def level(key):
        return terms.term("penalty_level", key, client)

    if kind == "absent":
        return (
            "not noted: read the system's Powerplay panel in game"
            if ui == "en"
            else "non relevées : lis le panneau Powerplay du système en jeu"
        )
    seen = "noted on 14 Sep" if ui == "en" else "relevées il y a 2 h"
    if kind == "recorded":
        return seen
    if kind == "partial":
        estimate = (
            f"estimate BFP ~{level('high')}, counted in the score"
            if ui == "en"
            else f"estimation BFP ~{level('high')}, comptée dans le score"
        )
        return seen + ("; " if ui == "en" else " ; ") + estimate
    if kind == "estimated":
        axes = f"SSP ~{level('moderate')} / BFP ~{level('very_high')}"
        return (
            f"not noted; estimate {axes}, counted in the score: read the Powerplay panel in game to confirm it"
            if ui == "en"
            else f"non relevées ; estimation {axes}, comptée dans le score : lis le panneau Powerplay en jeu pour la confirmer"
        )
    if kind == "stale":
        state = terms.term("pp_state", "Exploited", client)
        axes = f"SSP {level('standard')} / BFP {level('high')}"
        return (
            f"reading of 13 Sep ({axes}), taken when the system was {state}: to be taken again; "
            f"estimate SSP ~{level('moderate')}, counted in the score"
            if ui == "en"
            else f"relevé du 13/09 ({axes}), quand le système était {state} : à refaire ; "
            f"estimation SSP ~{level('moderate')}, comptée dans le score"
        )
    effect = terms.term("effect", "undermining", client)
    activity = terms.term("effect", "reinforcement", client)
    return (
        f"{effect} penalties: not applicable here ({activity}); old reading, left out of the score: "
        f"SSP {level('standard')} / BFP {level('high')}, on 14 Sep"
        if ui == "en"
        else f"Pénalités de {effect} : sans objet ici ({activity}) ; relevé ancien, hors du score : "
        f"SSP {level('standard')} / BFP {level('high')}, le 14/09"
    )


CASES = {
    "absent": {},
    "recorded": {"ssp": "standard", "bfp": "high", "penalties_observed_at": STAMP},
    "partial": {
        "ssp": "standard",
        "ssp_estimated": "very_high",
        "bfp_estimated": "high",
        "penalties_observed_at": STAMP,
    },
    "estimated": {"ssp_estimated": "moderate", "bfp_estimated": "very_high"},
    "stale": {
        "stale_penalties": {
            "observed_at": "2026-09-13T18:00:00Z",
            "ssp": "standard",
            "bfp": "high",
            "state": "Exploited",
        },
        "ssp_estimated": "moderate",
    },
    "out_of_scope": {
        "penalties_apply": False,
        "pp_activity": "reinforcement",
        "ssp": "standard",
        "bfp": "high",
        "penalties_observed_at": STAMP,
    },
}


def test_penalty_context_is_keyword_only_and_keeps_two_required_inputs():
    parameters = inspect.signature(present.penalties_info_text).parameters
    assert list(parameters) == ["c", "now", "lang", "terms_code"]
    for name in ("c", "now"):
        assert parameters[name].default is inspect.Parameter.empty
    for name in ("lang", "terms_code"):
        assert parameters[name].kind is inspect.Parameter.KEYWORD_ONLY
        assert parameters[name].default is None


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
@pytest.mark.parametrize("kind", CASES)
def test_captured_info_summary_and_flags_ignore_opposite_globals(ui, client, kind):
    row = candidate(**deepcopy(CASES[kind]))
    before = deepcopy(row)
    i18n.install("fr" if ui == "en" else "en")
    terms.install("fr" if client == "en" else "en")
    canonical = present.readings_state(row, in_system=True, activities=MINING, now=NOW)
    language = i18n.lang(ui)
    expected = expected_info(kind, ui, client)
    assert present.penalties_info_text(row, NOW, lang=language, terms_code=client) == expected
    found = present.readings_state(row, in_system=True, activities=MINING, now=NOW, lang=language, terms_code=client)
    effect = terms.term("effect", "undermining", client)
    prefix = f"{effect} penalties: {expected}" if ui == "en" else f"Pénalités de {effect} : {expected}"
    assert found["summary"].rsplit(" · ", 1)[0] == (expected if kind == "out_of_scope" else prefix)
    for key in ("penalties_offered", "penalties_entered", "penalties_stale", "urgent", "res_offered"):
        assert found[key] == canonical[key]
    assert row == before


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_explicit_language_is_the_default_client_without_changing_ambient_terms(ui):
    row = candidate(**CASES["estimated"])
    terms.install("fr" if ui == "en" else "en")
    language = i18n.lang(ui)
    assert present.penalties_info_text(row, NOW, lang=language) == expected_info("estimated", ui, ui)
    default = present.readings_state(row, in_system=False, activities=MINING, now=NOW, lang=language)
    explicit = present.readings_state(row, in_system=False, activities=MINING, now=NOW, lang=language, terms_code=ui)
    assert default == explicit


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_canonical_recording_and_estimate_keep_their_original_spacing_and_client_option_is_inert(ui, client):
    i18n.install(ui)
    terms.install(client)
    row = candidate(**CASES["partial"])
    before = deepcopy(row)
    level = terms.term("penalty_level", "high", client)
    expected = (
        f"noted on 14/09 ; estimate BFP ~{level}, counted in the score"
        if ui == "en"
        else f"relevées il y a 2 h ; estimation BFP ~{level}, comptée dans le score"
    )
    assert present.penalties_info_text(row, NOW) == expected
    assert present.penalties_info_text(row, NOW, lang=None, terms_code="unreceived-client") == expected
    canonical = present.readings_state(row, in_system=False, activities=MINING, now=NOW)
    assert (
        present.readings_state(row, in_system=False, activities=MINING, now=NOW, terms_code="unreceived-client")
        == canonical
    )
    assert row == before


@pytest.mark.parametrize("branch", ["out_of_scope", "stale", "age", "level"])
def test_canonical_child_calls_receive_no_new_keywords(branch, monkeypatch):
    specs = {
        "out_of_scope": ("penalties_out_of_scope_text", candidate(penalties_apply=False), 2),
        "stale": ("stale_reading_text", candidate(stale_penalties={"state": "Exploited"}), 1),
        "age": ("fmt_ago", candidate(ssp="standard", penalties_observed_at=STAMP), 2),
        "level": ("penalty_level", candidate(ssp_estimated="high"), 1),
    }
    name, row, arity = specs[branch]
    real, calls = getattr(present, name), []

    def observed(*args, **kwargs):
        calls.append((len(args), kwargs))
        return real(*args, **kwargs)

    monkeypatch.setattr(present, name, observed)
    present.penalties_info_text(row, NOW, terms_code="en")
    assert calls == [(arity, {})]


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("stamp", [None, "not-a-received-time"])
def test_unknown_reading_time_stays_unknown(ui, stamp):
    row = candidate(ssp="standard", penalties_observed_at=stamp)
    expected = "noted on ?" if ui == "en" else "relevées ?"
    assert present.penalties_info_text(row, NOW, lang=i18n.lang(ui), terms_code="fr") == expected


@pytest.mark.parametrize("values", [{}, {"ssp": 0, "bfp": False}, {"ssp_estimated": 0, "bfp_estimated": None}])
def test_false_and_missing_levels_do_not_turn_into_a_recording_or_zero_penalty(values):
    row = candidate(**values)
    assert present.penalties_info_text(row, NOW, lang=i18n.lang("en"), terms_code="fr") == expected_info(
        "absent", "en", "fr"
    )
    state = present.readings_state(
        row, in_system=True, activities=MINING, now=NOW, lang=i18n.lang("en"), terms_code="fr"
    )
    assert state["penalties_entered"] is False and state["urgent"] is True


def test_unknown_estimate_keeps_the_term_owner_fallback_and_never_becomes_standard():
    row = candidate(ssp_estimated="opaque-native-key")
    level = terms.term("penalty_level", "opaque-native-key", "en")
    expected = f"not noted; estimate SSP ~{level}, counted in the score: read the Powerplay panel in game to confirm it"
    assert present.penalties_info_text(row, NOW, lang=i18n.lang("en"), terms_code="en") == expected
    assert level != terms.term("penalty_level", "standard", "en")
