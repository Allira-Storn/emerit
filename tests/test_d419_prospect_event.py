# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Synthetic event observations, distinct from inferred asteroid frequency."""

from __future__ import annotations

from copy import deepcopy

import pytest

from emerit.prospect_event import ProspectEvent, ProspectMaterial, interpret


def event(*entries):
    return {"event": "ProspectedAsteroid", "Materials": list(entries)}


def material(name, value):
    return {"Name": name, "Proportion": value}


def test_identical_mentions_are_one_value_but_keep_the_raw_numeric_count():
    received = event(material("platinum", 25), material("$platinum_name;", 25.0))
    original = deepcopy(received)
    assert interpret(received) == ProspectEvent({"platinum": ProspectMaterial(25.0, 2)}, False)
    assert received == original
    assert interpret(event(*reversed(received["Materials"]))) == interpret(received)


@pytest.mark.parametrize("values", [(25, 70), (70, 25), (25, None), (None, 25), (25, True), (True, 25)])
def test_conflicting_or_incomplete_mentions_have_no_selected_value(values):
    actual = interpret(event(*(material("platinum", value) for value in values)))
    assert actual.materials["platinum"].value is None
    assert actual.materials["platinum"].numeric_mentions == sum(
        isinstance(value, int | float) and not isinstance(value, bool) for value in values
    )
    assert actual.unattributable is (None in values or any(isinstance(value, bool) for value in values))


@pytest.mark.parametrize(
    "value", [None, True, False, "25", float("nan"), float("inf"), -float("inf"), -1, 101, 10**1000]
)
def test_invalid_value_is_unknown_not_zero(value):
    actual = interpret(event(material("platinum", value)))
    assert actual.materials["platinum"].value is None
    assert actual.materials["platinum"].numeric_mentions == int(
        isinstance(value, int | float) and not isinstance(value, bool)
    )
    assert actual.unattributable is True


@pytest.mark.parametrize("value", [0, 0.1, 25, 100])
def test_valid_values_preserve_zero_and_small_positive_value(value):
    actual = interpret(event(material("platinum", value)))
    assert actual == ProspectEvent({"platinum": ProspectMaterial(float(value), 1)}, False)


@pytest.mark.parametrize("payload", [None, [], "event", {}, {"Materials": None}, {"Materials": {}}, {"Materials": "x"}])
def test_invalid_or_missing_container_has_unknown_coverage(payload):
    assert interpret(payload) == ProspectEvent({}, True)


@pytest.mark.parametrize("bad", [None, {}, {"Name": "", "Proportion": 5}, {"Name": 12, "Proportion": 5}, "bad"])
def test_unattributable_entry_does_not_erase_valid_named_reading(bad):
    actual = interpret(event(material("platinum", 25), bad))
    assert actual.materials == {"platinum": ProspectMaterial(25.0, 1)}
    assert actual.unattributable is True


def test_empty_list_core_only_and_unlisted_minerals_are_not_surface_zero():
    actual = interpret({"Materials": [], "MotherlodeMaterial": "platinum"})
    assert actual == ProspectEvent({}, False)
    assert actual.materials.get("platinum") is None


def test_minerals_remain_separate_and_a_conflict_does_not_erase_another():
    actual = interpret(event(material("platinum", 25), material("painite", 10), material("painite", 30)))
    assert actual.materials == {"platinum": ProspectMaterial(25.0, 1), "painite": ProspectMaterial(None, 2)}
    assert actual.unattributable is False


def test_arbitrary_display_names_are_not_fused_with_technical_keys():
    actual = interpret(event(material("lowtemperaturediamond", 5), material("Low Temperature Diamonds", 5)))
    assert len(actual.materials) == 2


def test_separate_matching_events_are_not_collapsed():
    first = interpret(event(material("platinum", 25)))
    second = interpret(event(material("platinum", 25)))
    assert first == second == ProspectEvent({"platinum": ProspectMaterial(25.0, 1)}, False)
    assert first is not second
