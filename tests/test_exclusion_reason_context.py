# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Keep one exclusion selector and render only its explicitly received owned leaf."""

from __future__ import annotations

import inspect
from copy import deepcopy
from pathlib import Path

import pytest

from emerit import candidates, i18n, rank_prose, terms
from emerit.msg import Arg, Msg, Term

CONTEXTS = [("fr", "fr"), ("fr", "en"), ("en", "fr"), ("en", "en")]


@pytest.fixture(autouse=True)
def restore_context():
    assert Path(candidates.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
    previous = i18n.current(), terms.current()
    yield
    i18n.install(previous[0])
    terms.install(previous[1])
    assert not rank_prose.is_structured()


def owned_message():
    with rank_prose.structured():
        return rank_prose.text("raison non précisée")


class Received(Arg):
    def __init__(self, canonical, shown):
        self.canonical, self.shown, self.calls = canonical, shown, []

    def render(self, lang, code):
        self.calls.append((lang.code, code))
        return self.canonical if (lang.code, code) == ("fr", "fr") else self.shown


class Opaque:
    def __init__(self, text, *, truthy=True):
        self.text, self.truthy, self.str_calls = text, truthy, 0

    def __bool__(self):
        return self.truthy

    def __str__(self):
        self.str_calls += 1
        return self.text

    def render(self, *_args, **_kwargs):
        raise AssertionError("A custom leaf does not own a translated projection")


def test_context_extension_is_keyword_only_and_defaults_to_none():
    parameters = inspect.signature(candidates.exclusion_reason).parameters
    assert list(parameters) == ["c", "lang", "terms_code"]
    for name in ("lang", "terms_code"):
        assert parameters[name].kind is inspect.Parameter.KEYWORD_ONLY
        assert parameters[name].default is None


@pytest.mark.parametrize("ui,client", CONTEXTS)
@pytest.mark.parametrize("source", ["evidence", "first-reason"])
def test_selected_owned_message_uses_both_explicit_languages_without_changing_candidate(ui, client, source):
    leaf = owned_message()
    candidate = {"status": "exclu", "reasons": [leaf, "Ignored reason"], "reason_points": ["Wrong owner"]}
    if source == "evidence":
        candidate["evidence"] = {"exclusion": leaf}
    before = deepcopy(candidate)
    i18n.install("en" if ui == "fr" else "fr")
    terms.install("en" if client == "fr" else "fr")
    ambient = i18n.current(), terms.current()
    expected = "reason not specified" if ui == "en" else "raison non précisée"
    assert candidates.exclusion_reason(candidate, lang=i18n.lang(ui, strict=True), terms_code=client) == expected
    assert candidate == before and (i18n.current(), terms.current()) == ambient


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_owned_typed_client_term_is_not_replaced_by_ambient_or_ui_language(ui, client):
    leaf = rank_prose.owned(Term("pp_state", "Stronghold"))
    candidate = {"status": "exclu", "evidence": {"exclusion": leaf}, "reasons": []}
    i18n.install("en" if ui == "fr" else "fr")
    terms.install("en" if client == "fr" else "fr")
    assert candidates.exclusion_reason(candidate, lang=i18n.lang(ui), terms_code=client) == (
        "Stronghold" if client == "en" else "Défendu"
    )
    assert candidate["evidence"]["exclusion"] is leaf


@pytest.mark.parametrize("mode", ["omitted", "none", "terms-only", "none-and-terms", "lang-only", "lang-and-none"])
def test_compatibility_modes_keep_owned_canonical_and_only_translate_missing_reason(mode):
    language = i18n.lang("en", strict=True)
    kwargs = {
        "omitted": {},
        "none": {"lang": None},
        "terms-only": {"terms_code": "invalid"},
        "none-and-terms": {"lang": None, "terms_code": "invalid"},
        "lang-only": {"lang": language},
        "lang-and-none": {"lang": language, "terms_code": None},
    }[mode]
    i18n.install("en")
    terms.install("en")
    for source in ("evidence", "first-reason"):
        leaf = owned_message()
        candidate = {"status": "exclu", "reasons": [leaf]}
        if source == "evidence":
            candidate["evidence"] = {"exclusion": leaf}
        assert candidates.exclusion_reason(candidate, **kwargs) == "raison non précisée"
    assert candidates.exclusion_reason({"status": "exclu"}, **kwargs) == (
        "reason not specified" if mode in {"lang-only", "lang-and-none"} else "raison non précisée"
    )


@pytest.mark.parametrize("ui,client", CONTEXTS)
@pytest.mark.parametrize("reasons", [None, [], [""], ["", "Ignored reason"]])
def test_fallback_depends_on_list_emptiness_not_first_string_truthiness(ui, client, reasons):
    candidate = {"status": "exclu", "evidence": {"exclusion": ""}, "reasons": reasons}
    before = deepcopy(candidate)
    expected = "" if reasons else "reason not specified" if ui == "en" else "raison non précisée"
    assert candidates.exclusion_reason(candidate, lang=i18n.lang(ui), terms_code=client) == expected
    assert candidate == before


def test_truthy_exclusion_rendered_empty_does_not_reselect_reason_or_fallback():
    received = Received("Canonical exclusion", "")
    leaf = rank_prose.owned(received)
    candidate = {"status": "exclu", "evidence": {"exclusion": leaf}, "reasons": ["Must stay ignored"]}
    assert candidates.exclusion_reason(candidate, lang=i18n.lang("en"), terms_code="fr") == ""
    assert received.calls == [("en", "fr")]
    assert candidate["evidence"]["exclusion"] is leaf


def test_first_owned_reason_with_empty_canonical_text_stays_selected_before_render():
    received = Received("", "Received UI reason")
    leaf = rank_prose.owned(received)
    candidate = {"status": "exclu", "evidence": {"exclusion": None}, "reasons": [leaf, "Never chosen"]}
    assert str(leaf) == ""
    received.calls.clear()
    assert candidates.exclusion_reason(candidate, lang=i18n.lang("en"), terms_code="fr") == "Received UI reason"
    assert received.calls == [("fr", "fr"), ("en", "fr")]
    assert candidate["reasons"][0] is leaf


@pytest.mark.parametrize("both_explicit", [False, True])
@pytest.mark.parametrize("exclusion_truthy", [False, True])
def test_custom_leaves_keep_historical_conversion_count_and_never_gain_render(both_explicit, exclusion_truthy):
    evidence = Opaque("Opaque evidence", truthy=exclusion_truthy)
    first, second = Opaque("raison non précisée"), Opaque("Opaque second")
    candidate = {"status": "exclu", "evidence": {"exclusion": evidence}, "reasons": [first, second]}
    kwargs = {"lang": i18n.lang("en", strict=True)}
    if both_explicit:
        kwargs["terms_code"] = "fr"
    expected = "Opaque evidence" if exclusion_truthy else "raison non précisée"
    assert candidates.exclusion_reason(candidate, **kwargs) == expected
    assert (evidence.str_calls, first.str_calls, second.str_calls) == (int(exclusion_truthy), 1, 1)
    assert candidate["evidence"]["exclusion"] is evidence and candidate["reasons"] == [first, second]


@pytest.mark.parametrize("value", ["raison non précisée", Msg("raison non précisée")])
def test_unowned_strings_and_messages_stay_canonical_in_the_new_mode(value):
    candidate = {"status": "exclu", "evidence": {"exclusion": value}, "reasons": []}
    assert not rank_prose.is_owned(value)
    assert (
        candidates.exclusion_reason(candidate, lang=i18n.lang("en", strict=True), terms_code="fr")
        == "raison non précisée"
    )
    assert candidate["evidence"]["exclusion"] is value


@pytest.mark.parametrize("status", [None, "à vérifier", "recommandable"])
def test_nonexcluded_status_never_converts_or_renders_leaves(status):
    leaf = Opaque("Must not be read")
    candidate = {"status": status, "evidence": {"exclusion": leaf}, "reasons": [leaf]}
    assert candidates.exclusion_reason(candidate, lang=i18n.lang("en"), terms_code="invalid") is None
    assert leaf.str_calls == 0


@pytest.mark.parametrize("client", ["", "invalid"])
def test_invalid_explicit_client_is_not_silently_replaced_for_an_owned_leaf(client):
    candidate = {"status": "exclu", "evidence": {"exclusion": owned_message()}}
    with pytest.raises(ValueError, match="Unsupported ranking game terms language"):
        candidates.exclusion_reason(candidate, lang=i18n.lang("en"), terms_code=client)
    assert not rank_prose.is_structured()


def test_owned_render_error_propagates_without_changing_ambient_or_structured_scope():
    class Failure(Arg):
        def render(self, lang, code):
            raise RuntimeError("owned render")

    leaf = rank_prose.owned(Failure())
    candidate = {"status": "exclu", "evidence": {"exclusion": leaf}}
    ambient = i18n.current(), terms.current()
    with rank_prose.structured():
        with pytest.raises(RuntimeError, match="owned render"):
            candidates.exclusion_reason(candidate, lang=i18n.lang("en"), terms_code="fr")
        assert rank_prose.is_structured()
    assert candidate["evidence"]["exclusion"] is leaf
    assert (i18n.current(), terms.current()) == ambient


def test_reason_conversion_error_still_precedes_selection_of_truthy_exclusion():
    class Failure:
        def __str__(self):
            raise RuntimeError("canonical reason")

    received = Received("Canonical exclusion", "Received exclusion")
    leaf = rank_prose.owned(received)
    candidate = {"status": "exclu", "evidence": {"exclusion": leaf}, "reasons": [Failure()]}
    with rank_prose.structured():
        with pytest.raises(RuntimeError, match="canonical reason"):
            candidates.exclusion_reason(candidate, lang=i18n.lang("en"), terms_code="fr")
        assert rank_prose.is_structured()
    assert received.calls == [] and candidate["evidence"]["exclusion"] is leaf
