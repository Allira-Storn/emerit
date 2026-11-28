# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Manual origin/UTF-16 oracles for find in already received text."""

from __future__ import annotations

import ast
import builtins
import io
import os
import sqlite3
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace

import pytest

from emerit import terms
from emerit.app import rules_find
from emerit.app.rules_find import FindProjection, find_ranges, project_text


@pytest.mark.parametrize(
    "raw,folded,spans,boundaries",
    [
        ("", "", (), (True,)),
        (" \t\u0301", "", (), (True,)),
        ("ß", "ss", ((0, 1), (0, 1)), (True, False, True)),
        ("e\u0301", "e", ((0, 2),), (True, True)),
        ("\u0301e", "e", ((1, 2),), (True, True)),
        ("  A \t B  ", "a b", ((2, 3), (3, 6), (6, 7)), (True, True, True, True)),
        ("😀 É", "😀 e", ((0, 2), (2, 3), (3, 4)), (True, True, True, True)),
        (
            "oﬃce",
            "office",
            ((0, 1), (1, 2), (1, 2), (1, 2), (2, 3), (3, 4)),
            (True, True, False, False, True, True, True),
        ),
        ("A\u2029B", "a b", ((0, 1), (1, 2), (2, 3)), (True, True, True, True)),
        ("A\ufdd0B", "a\ufdd0b", ((0, 1), (1, 2), (2, 3)), (True, True, True, True)),
        ("e\u0345", "e", ((0, 2),), (True, True)),
        ("a¨b", "a b", ((0, 1), (1, 2), (2, 3)), (True, True, True, True)),
    ],
)
def test_complete_manual_projection_oracles(raw, folded, spans, boundaries):
    result = project_text(raw)
    assert type(result) is FindProjection
    assert (result.raw_text, result.folded_text, result.utf16_spans, result.boundaries) == (
        raw,
        folded,
        spans,
        boundaries,
    )


@pytest.mark.parametrize(
    "raw,query,expected",
    [
        ("Été", "ETE", ((0, 3),)),
        ("Cafe\u0301", "CAFÉ", ((0, 5),)),
        ("Cafe\u0301", "e", ((3, 5),)),
        ("L’  \tÉté", "l` ete", ((0, 8),)),
        ("  A \t B  ", "a b", ((2, 7),)),
        ("Straße", "STRASSE", ((0, 6),)),
        ("ß", "ss", ((0, 1),)),
        ("ß", "s", ()),
        ("ßs", "s", ((1, 2),)),
        ("xßss", "ss", ((1, 2), (2, 4))),
        ("oﬃce", "ffi", ((1, 2),)),
        ("oﬃce", "fi", ()),
        ("ﬃfi", "fi", ((1, 3),)),
        ("😀 É", "e", ((3, 4),)),
        ("😀 É", "😀", ((0, 2),)),
        ("\u0301e", "e", ((1, 2),)),
        ("A\u2029B", "a b", ((0, 3),)),
        ("A\u2029B", "ab", ()),
        ("A\ufdd0B", "a b", ()),
        ("A\ufdd1B", "ab", ()),
        ("A\ufffcB", "a b", ()),
        ("banana", "ana", ((1, 4),)),
        ("aaaa", "aa", ((0, 2), (2, 4))),
        ("l‘été", "l'ete", ()),
        ("a\u00adb", "ab", ()),
        ("e\u0345", "ι", ()),
        ("abc", " \t\u0301", ()),
        ("abc", "", ()),
        ("", "a", ()),
        ("texte", "absent", ()),
    ],
)
def test_manual_match_ranges_are_whole_non_overlapping_utf16_origins(raw, query, expected):
    result = find_ranges(project_text(raw), query)
    assert result == expected
    assert all(left[1] <= right[0] for left, right in zip(result, result[1:], strict=False))


def test_one_compatibility_expansion_with_internal_spaces_cannot_be_partially_found():
    phrase = "صلى الله عليه وسلم"
    projection = project_text("ﷺ")
    assert projection.folded_text == phrase
    assert projection.utf16_spans == ((0, 1),) * 18
    assert projection.boundaries == (True,) + (False,) * 17 + (True,)
    assert find_ranges(projection, phrase) == ((0, 1),)
    assert find_ranges(projection, "الله") == ()
    assert find_ranges(project_text("ﷺ \tX"), phrase + " x") == ((0, 4),)


@pytest.mark.parametrize(
    "text",
    [
        "  Núi   Baltah’sine ",
        "ASCII ` quote\tand\nspace",
        "Ée\u0301İΐ\u0345",
        "\u0301a \u0301b",
        "a\u00a0\u202f\u2003b",
        "ßﬃⅣﷺ",
        "😀\U00010400\U00010428",
        "A\u2029B\u2028C\ufdd0D\ufdd1E\ufffc",
    ],
)
def test_projection_keeps_the_existing_fold_contract_without_changing_that_owner(text):
    assert project_text(text).folded_text == terms.fold(text)


def test_projection_and_nested_maps_are_immutable():
    projection = project_text("ß")
    with pytest.raises(FrozenInstanceError):
        projection.folded_text = "s"
    with pytest.raises(TypeError):
        projection.utf16_spans[0] = (0, 2)
    with pytest.raises(TypeError):
        projection.utf16_spans[0][0] = 1
    with pytest.raises(TypeError):
        projection.boundaries[1] = True
    assert not hasattr(projection, "__dict__")


@pytest.mark.parametrize("value", [None, False, 7, b"text", ["text"]])
def test_project_text_refuses_coercion_from_other_types(value):
    with pytest.raises(TypeError):
        project_text(value)


@pytest.mark.parametrize("value", [None, False, 7, b"text", ["text"]])
def test_query_refuses_coercion_from_other_types(value):
    with pytest.raises(TypeError):
        find_ranges(project_text("text"), value)


def test_foreign_shapes_and_string_subclasses_are_not_accepted_as_canonical_inputs():
    class Text(str):
        pass

    with pytest.raises(TypeError):
        project_text(Text("text"))
    with pytest.raises(TypeError):
        find_ranges(project_text("text"), Text("text"))
    fake = SimpleNamespace(raw_text="text", folded_text="text", utf16_spans=(), boundaries=())
    with pytest.raises(TypeError):
        find_ranges(fake, "text")


def test_projection_constructor_does_not_admit_mutable_or_incoherent_shapes():
    with pytest.raises(TypeError):
        FindProjection("a", "a", [(0, 1)], (True, True))
    with pytest.raises(ValueError):
        FindProjection("a", "different", ((0, 1),), (True, True))
    with pytest.raises(ValueError):
        FindProjection("a", "a", ((0, 2),), (True, True))
    with pytest.raises(TypeError):
        FindProjection("a", "a", ((False, 1),), (True, True))


def test_many_rejected_half_expansions_terminate_and_leave_the_later_whole_match():
    projection = project_text("ß " * 1000 + "X")
    assert find_ranges(projection, "s") == ()
    assert find_ranges(projection, "x") == ((2000, 2001),)


def test_projection_and_search_need_no_external_acquisition(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Find must use only its owned strings")

    with monkeypatch.context() as pure:
        for owner, name in (
            (builtins, "open"),
            (io, "open"),
            (Path, "open"),
            (Path, "stat"),
            (Path, "resolve"),
            (Path, "home"),
            (sqlite3, "connect"),
            (os, "getenv"),
        ):
            pure.setattr(owner, name, forbidden)
        projection = project_text("😀 Cafe\u0301")
        assert find_ranges(projection, "café") == ((3, 8),)


def test_the_owner_imports_only_the_declared_pure_dependencies():
    source = Path(rules_find.__file__).read_text(encoding="utf-8")
    modules = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules.update(item.name for item in node.names)
        elif isinstance(node, ast.ImportFrom):
            modules.add(node.module)
            if node.module == "emerit":
                assert [item.name for item in node.names] == ["terms"]
    assert modules == {"__future__", "unicodedata", "dataclasses", "emerit"}
