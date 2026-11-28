# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Hide one presentation unit while preserving received combat evidence."""

from copy import deepcopy
from dataclasses import fields, is_dataclass

import pytest

from emerit import combat_present, i18n, sheet
from tests.test_combat import ZONE, common, loadout, row, run


@pytest.fixture(autouse=True)
def french_interface():
    previous = i18n.current()
    i18n.install("fr")
    try:
        yield
    finally:
        i18n.install(previous)


def observations():
    return run(
        [
            *common(),
            row(0, "GameModeChange", GameMode="Operation"),
            row(4, "Bounty", TotalReward=100, SharedWithOthers=2, Target="testship"),
            row(30, "GameModeChange", GameMode="MainGame"),
            row(40, "SupercruiseDestinationDrop", Type=ZONE),
            row(45, "FactionKillBond", Reward=200, AwardingFaction="Synthetic A", VictimFaction="Synthetic B"),
            row(46, "PowerplayMerits", Power="Arissa Lavigny-Duval", MeritsGained=12, TotalMerits=112),
            row(50, "SupercruiseEntry"),
            loadout(60, damage=41),
        ]
    )


def typed(value):
    """Include metadata that equality of str subclasses does not compare."""
    if isinstance(value, sheet.BlockText):
        return type(value), str(value), value.key, tuple(typed(item) for item in value.annotations)
    if is_dataclass(value):
        return type(value), tuple((field.name, typed(getattr(value, field.name))) for field in fields(value))
    if isinstance(value, dict):
        return type(value), tuple((key, typed(item)) for key, item in value.items())
    if isinstance(value, list | tuple):
        return type(value), tuple(typed(item) for item in value)
    if isinstance(value, set | frozenset):
        return type(value), frozenset(typed(item) for item in value)
    return type(value), value


@pytest.mark.parametrize("operations", [False, True])
def test_only_the_equipment_history_section_is_removed_and_input_is_unchanged(operations):
    data = observations()
    original = deepcopy(data)
    assert len(data["profiles"]["history"]) == 2
    assert len({item["signature"] for item in data["profiles"]["history"]}) == 2
    assert data["groups"] and data["passages"]

    complete = combat_present.document(data, operations=operations)
    explicit_complete = combat_present.document(data, operations=operations, include_equipment_history=True)
    shorter = combat_present.document(data, operations=operations, include_equipment_history=False)

    assert typed(explicit_complete) == typed(complete)
    assert [section.key for section in complete.sections].count("combat-equipment") == 1
    expected = deepcopy(complete)
    expected.sections = [section for section in expected.sections if section.key != "combat-equipment"]
    assert typed(shorter) == typed(expected)
    assert data == original

    group = next(section for section in shorter.sections if section.key == "combat-groups")
    equipment = group.blocks[0][1].rows[0][1]
    assert "vaisseau 7" in equipment
    assert "11:59:51 UTC" in equipment
    assert "12:01:00 UTC" not in equipment
    assert data["profiles"]["current"]["known_nominal_dps"] == 41


@pytest.mark.parametrize("operations", [False, True])
def test_html_keeps_current_summary_and_passage_link_without_the_history(operations):
    data = observations()
    original = deepcopy(data)
    complete = combat_present.render_html(data, operations=operations)
    explicit_complete = combat_present.render_html(data, operations=operations, include_equipment_history=True)
    shorter = combat_present.render_html(data, operations=operations, include_equipment_history=False)

    assert explicit_complete == complete
    assert "combat-equipment" in complete and "Équipements observés" in complete
    assert "combat-equipment" not in shorter and "Équipements observés" not in shorter
    assert "Modules non classés" not in shorter and "Emplacement d'arme" not in shorter
    assert "combat-summary" in shorter and "combat-groups" in shorter
    assert 'href="#combat-passages"' in shorter and "combat-passages" in shorter
    assert "41,0 DPS nominaux" in shorter
    assert data == original


@pytest.mark.parametrize("operations", [False, True])
def test_default_html_preserves_document_callshape_and_false_is_explicit(monkeypatch, operations):
    data = observations()
    calls = []
    original_document = combat_present.document

    def record_document(*args, **kwargs):
        calls.append((args, kwargs))
        return original_document(*args, **kwargs)

    monkeypatch.setattr(combat_present, "document", record_document)
    combat_present.render_html(data, operations=operations)
    combat_present.render_html(data, operations=operations, include_equipment_history=True)
    combat_present.render_html(data, operations=operations, include_equipment_history=False)
    assert len(calls) == 3
    assert all(args == (data,) and args[0] is data for args, _kwargs in calls)
    assert [kwargs for _args, kwargs in calls] == [
        {"operations": operations},
        {"operations": operations},
        {"operations": operations, "include_equipment_history": False},
    ]


def test_hidden_listing_never_iterates_history_when_there_are_no_groups():
    class UnvisitedHistory(list):
        def __iter__(self):
            raise AssertionError("The hidden history listing must not be composed")

    data = observations()
    current = deepcopy(data["profiles"]["current"])
    data["groups"] = []
    data["profiles"]["history"] = UnvisitedHistory(data["profiles"]["history"])
    shorter = combat_present.document(data, include_equipment_history=False)
    assert "combat-equipment" not in [section.key for section in shorter.sections]
    assert {"combat-summary", "combat-groups", "combat-passages"} <= {section.key for section in shorter.sections}
    assert data["profiles"]["current"] == current and data["groups"] == []


def test_unknown_equipment_keeps_its_summary_in_the_shorter_projection():
    data = observations()
    data["profiles"] = {"current": None, "history": []}
    data["groups"] = []
    original = deepcopy(data)
    complete = combat_present.document(data)
    shorter = combat_present.document(data, include_equipment_history=False)
    expected = deepcopy(complete)
    expected.sections = [section for section in expected.sections if section.key != "combat-equipment"]
    assert typed(shorter) == typed(expected)
    rendered = sheet.render_text(shorter)
    assert "DPS nominal inconnu" in rendered
    assert "Équipements observés" not in rendered
    assert data == original
