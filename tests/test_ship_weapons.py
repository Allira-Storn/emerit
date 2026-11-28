# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Entirely invented loadouts; no journal, configuration or database reads."""

import json
from copy import deepcopy
from dataclasses import fields, replace
from decimal import Decimal, localcontext

import pytest

from emerit.rules import CombatRules, GameRules, load_rules, parse_rules
from emerit.ship_weapons import profile_from_loadout

RULES = CombatRules(
    weapon_families=("Hpt_Slugshot", "Hpt_BeamLaser", "Hpt_PulseLaserBurst"),
    nonweapon_families=("Hpt_MiningLaser", "Hpt_ShieldBooster"),
)


def weapon(slot: str, dps=12.125, *, schema="Modifiers", item="hpt_slugshot_gimbal_large") -> dict:
    return {
        "Slot": slot,
        "Item": item,
        "On": True,
        "Health": 1.0,
        "AmmoInClip": 3,
        "AmmoInHopper": 100,
        "Engineering": {
            "BlueprintID": 123456,
            "BlueprintName": "Weapon_Example",
            "Level": 5,
            "Quality": 1.0,
            "ExperimentalEffect": "special_example",
            schema: [
                {"Label": "DamagePerSecond", "Value": dps, "OriginalValue": 8.0, "LessIsGood": False},
                {"Label": "RateOfFire", "Value": 4.0, "LessIsGood": False},
                {"Label": "BurstSize", "Value": 12.0, "LessIsGood": False},
            ],
        },
    }


def loadout(modules: list, *, ship="test_ship", ship_id=42) -> dict:
    return {
        "event": "Loadout",
        "timestamp": "2026-01-02T03:04:05Z",
        "Ship": ship,
        "ShipID": ship_id,
        "Modules": modules,
    }


def test_six_explicit_final_dps_values_without_pellet_or_effect_multiplier() -> None:
    profile = profile_from_loadout(
        loadout([weapon(f"LargeHardpoint{i}") for i in range(6)]), RULES, source_event_id=27, at="2026-01-02T03:05:00Z"
    )
    assert profile["ship_id"] == 42 and profile["source_event_id"] == 27
    assert profile["at"] == "2026-01-02T03:05:00Z"
    assert profile["known_weapon_count"] == profile["weapon_count"] == 6
    assert profile["coverage_complete"] and profile["total_nominal_dps"] == 72.75
    assert profile["known_nominal_dps"] == 72.75
    assert profile["sustained_dps"] is None and profile["applied_dps"] is None
    json.dumps(profile, allow_nan=False)


def test_missing_eighth_beam_stays_partial_even_with_damage_and_rate() -> None:
    modules = [weapon(f"LargeHardpoint{i}", dps=2.5) for i in range(7)]
    beam = weapon("HugeHardpoint1", item="hpt_beamlaser_gimbal_huge")
    beam["Engineering"]["Modifiers"] = [{"Label": "Damage", "Value": 50}, {"Label": "RateOfFire", "Value": 3}]
    modules.append(beam)
    profile = profile_from_loadout(loadout(modules), RULES)
    assert profile["known_weapon_count"] == 7 and profile["weapon_count"] == 8
    assert profile["known_nominal_dps"] == 17.5
    assert profile["total_nominal_dps"] is None and not profile["coverage_complete"]
    assert profile["unknown_weapon_slots"] == ["hugehardpoint1"]


def test_both_native_engineering_schemas_and_order_have_same_signature() -> None:
    modifiers = loadout([weapon("LargeHardpoint1"), weapon("MediumHardpoint1", dps=7.5)])
    modifications = deepcopy(modifiers)
    for module in modifications["Modules"]:
        engineering = module["Engineering"]
        engineering["Modifications"] = list(reversed(engineering.pop("Modifiers")))
    modifications["Modules"].reverse()
    left = profile_from_loadout(modifiers, RULES)
    right = profile_from_loadout(modifications, RULES)
    assert left["signature"] == right["signature"] and left["signature"]
    assert left["total_nominal_dps"] == right["total_nominal_dps"] == 19.625
    both = deepcopy(modifiers)
    for module in both["Modules"]:
        module["Engineering"]["Modifications"] = deepcopy(module["Engineering"]["Modifiers"])
    assert profile_from_loadout(both, RULES)["signature"] == left["signature"]


def test_differing_parallel_schemas_are_ambiguous() -> None:
    module = weapon("LargeHardpoint1")
    module["Engineering"]["Modifications"] = deepcopy(module["Engineering"]["Modifiers"])
    module["Engineering"]["Modifications"][0]["Value"] = 99
    profile = profile_from_loadout(loadout([module]), RULES)
    assert profile["total_nominal_dps"] is None and profile["known_weapon_count"] == 0
    assert profile["signature"] is None and profile["weapons"][0]["status"] == "ambiguous_engineering"


@pytest.mark.parametrize(
    "value",
    [
        True,
        False,
        -1,
        float("nan"),
        float("inf"),
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("1E-1000"),
        "12.125",
        None,
    ],
)
def test_invalid_native_dps_is_unknown_not_zero(value) -> None:
    profile = profile_from_loadout(loadout([weapon("LargeHardpoint1", value)]), RULES)
    assert profile["known_weapon_count"] == 0 and profile["known_nominal_dps"] is None
    assert profile["total_nominal_dps"] is None and not profile["coverage_complete"]
    assert profile["unknown_weapon_slots"] == ["largehardpoint1"]
    json.dumps(profile, allow_nan=False)


def test_missing_modules_and_explicit_unarmed_loadout_have_different_nominal_states() -> None:
    missing = profile_from_loadout({"event": "Loadout", "Ship": "test_ship", "ShipID": 42}, RULES)
    unarmed = profile_from_loadout(loadout([]), RULES)
    assert missing["known_nominal_dps"] is None and not missing["coverage_complete"]
    assert unarmed["known_nominal_dps"] == 0 and unarmed["coverage_complete"]


def test_explicit_zero_is_measured_and_original_value_is_never_fallback() -> None:
    zero = profile_from_loadout(loadout([weapon("LargeHardpoint1", 0)]), RULES)
    assert zero["known_weapon_count"] == 1 and zero["coverage_complete"]
    assert zero["total_nominal_dps"] == 0
    module = weapon("LargeHardpoint1")
    del module["Engineering"]["Modifiers"][0]["Value"]
    missing = profile_from_loadout(loadout([module]), RULES)
    assert missing["total_nominal_dps"] is None and missing["known_weapon_count"] == 0


@pytest.mark.parametrize("same_value", [True, False])
def test_duplicate_label_cannot_produce_a_measure(same_value: bool) -> None:
    module = weapon("LargeHardpoint1")
    row = deepcopy(module["Engineering"]["Modifiers"][0])
    if not same_value:
        row["Value"] = 999
    module["Engineering"]["Modifiers"].append(row)
    profile = profile_from_loadout(loadout([module]), RULES)
    assert profile["total_nominal_dps"] is None and profile["signature"] is None


@pytest.mark.parametrize("different_item", [True, False])
def test_duplicate_slot_has_no_double_count_or_compatible_signature(different_item: bool) -> None:
    first = weapon("LargeHardpoint1")
    other = deepcopy(first)
    other["Slot"] = "LARGEHARDPOINT1"
    if different_item:
        other["Item"] = "hpt_beamlaser_gimbal_large"
    profile = profile_from_loadout(loadout([first, other, weapon("MediumHardpoint1", 2)]), RULES)
    assert profile["weapon_count"] == 2 and profile["known_weapon_count"] == 1
    assert profile["known_nominal_dps"] == 2 and profile["total_nominal_dps"] is None
    assert profile["unknown_weapon_slots"] == ["largehardpoint1"] and profile["signature"] is None


def test_mining_and_utility_modules_never_enter_weapon_sum() -> None:
    modules = [
        weapon("LargeHardpoint1", 20),
        weapon("MediumHardpoint1", 999, item="hpt_mininglaser_fixed_medium"),
        weapon("TinyHardpoint1", 999, item="hpt_shieldbooster_size0_class5"),
        {"Slot": "PowerPlant", "Item": "int_powerplant_size6_class5"},
    ]
    profile = profile_from_loadout(loadout(modules), RULES)
    assert profile["weapon_count"] == 1 and profile["total_nominal_dps"] == 20
    assert profile["coverage_complete"] and not profile["unknown_module_slots"]


def test_unknown_hardpoint_and_family_prefix_boundary_do_not_certify_coverage() -> None:
    modules = [weapon("LargeHardpoint1", 3), weapon("MediumHardpoint1", 100, item="hpt_slugshotfuture_fixed_medium")]
    profile = profile_from_loadout(loadout(modules), RULES)
    assert profile["known_nominal_dps"] == 3 and profile["weapon_count"] == 1
    assert profile["unknown_module_slots"] == ["mediumhardpoint1"]
    assert profile["total_nominal_dps"] is None and profile["signature"] is None
    neutral = profile_from_loadout(loadout([weapon("LargeHardpoint1")]), CombatRules())
    assert neutral["total_nominal_dps"] is None and neutral["weapon_count"] == 0


def test_transient_engineering_and_effects_change_signature_at_their_own_date() -> None:
    previous = loadout([weapon("LargeHardpoint1", 10)])
    transitional = deepcopy(previous)
    transitional["timestamp"] = "2026-01-03T03:04:05Z"
    transitional["Modules"][0]["Engineering"]["Level"] = 1
    transitional["Modules"][0]["Engineering"]["ExperimentalEffect"] = "special_other"
    final = deepcopy(transitional)
    final["Modules"][0]["Engineering"]["Level"] = 5
    final["Modules"][0]["Engineering"]["Modifiers"][0]["Value"] = 20
    profiles = [profile_from_loadout(payload, RULES) for payload in (previous, transitional, final)]
    assert len({profile["signature"] for profile in profiles}) == 3
    assert [profile["total_nominal_dps"] for profile in profiles] == [10, 10, 20]
    assert profiles[0]["at"] != profiles[1]["at"]


def test_operational_state_names_ids_and_dates_are_not_equipment_definition() -> None:
    original = loadout([weapon("LargeHardpoint1")])
    changed = deepcopy(original)
    changed.update(ShipID=99, ShipName="Invented private name", ShipIdent="EXAMPLE", timestamp="2026-02-01T00:00:00Z")
    module = changed["Modules"][0]
    module.update(AmmoInClip=0, AmmoInHopper=0, Health=0.25, On=False, Priority=5, Value=1)
    module["Engineering"].update(Engineer="Invented engineer", EngineerID=999)
    left = profile_from_loadout(original, RULES, source_event_id=1)
    right = profile_from_loadout(changed, RULES, source_event_id=2)
    assert left["signature"] == right["signature"] and left["signature"]
    assert right["weapons"][0]["operational"]["AmmoInClip"] == 0
    assert right["ship_id"] == 99 and right["source_event_id"] == 2
    assert "Invented" not in json.dumps(right)


def test_current_unarmed_ship_is_not_last_other_ship_profile() -> None:
    old = profile_from_loadout(loadout([weapon("LargeHardpoint1")], ship_id=42), RULES)
    current = profile_from_loadout(loadout([], ship="unarmed_test_ship", ship_id=81), RULES)
    assert old["weapon_count"] == 1 and current["weapon_count"] == 0
    assert current["coverage_complete"] and current["total_nominal_dps"] == 0
    assert current["ship_id"] == 81 and current["signature"] != old["signature"]
    missing = loadout([])
    del missing["Modules"]
    assert profile_from_loadout(missing, RULES)["total_nominal_dps"] is None


def test_missing_engineering_is_unknown_and_not_a_standard_compatible_signature() -> None:
    module = weapon("LargeHardpoint1")
    del module["Engineering"]
    profile = profile_from_loadout(loadout([module]), RULES)
    assert profile["total_nominal_dps"] is None and profile["signature"] is None
    assert profile["weapons"][0]["status"] == "missing_engineering"


@pytest.mark.parametrize("module", [None, {}, {"Item": "hpt_slugshot_gimbal_large"}, {"Slot": "LargeHardpoint1"}])
def test_malformed_module_never_becomes_an_unarmed_complete_profile(module) -> None:
    profile = profile_from_loadout(loadout([module]), RULES)
    assert not profile["coverage_complete"] and profile["total_nominal_dps"] is None
    assert profile["unknown_module_slots"] and profile["signature"] is None


def test_decimal_sum_is_independent_of_ambient_precision() -> None:
    modules = [
        weapon("LargeHardpoint1", Decimal("0.123456789123456789")),
        weapon("LargeHardpoint2", Decimal("0.876543210876543211")),
    ]
    with localcontext() as context:
        context.prec = 3
        profile = profile_from_loadout(loadout(modules), RULES)
    assert profile["known_nominal_dps"] == profile["total_nominal_dps"] == 1
    assert profile["coverage_complete"]


def test_combat_rules_are_optional_additive_and_packaged_keys_are_positive() -> None:
    rule_fields = fields(GameRules)
    names = tuple(item.name for item in rule_fields)
    combat_index = names.index("combat")
    assert rule_fields[combat_index].default_factory is CombatRules
    assert names[combat_index - 1 : combat_index + 2] == ("focus", "combat", "bgs_goals")
    defaults = parse_rules({}).combat
    assert defaults == CombatRules() and not defaults.cz_type_prefixes and not defaults.weapon_families
    parsed = parse_rules(
        {
            "combat": {
                "history_days": 3,
                "max_events": 12,
                "cz_type_prefixes": ["$Warzone_Powerplay_Med:"],
                "weapon_families": ["Hpt_Slugshot"],
                "nonweapon_families": ["Hpt_MiningLaser"],
            }
        }
    )
    assert parsed.combat.history_days == 3 and parsed.combat.max_events == 12
    assert replace(parsed).combat == parsed.combat
    packaged = load_rules().combat
    assert packaged.cz_type_prefixes == ("$Warzone_Powerplay_Med:",)
    assert "Hpt_Slugshot" in packaged.weapon_families and "Hpt_MiningLaser" in packaged.nonweapon_families
    assert packaged.history_days == 90 and packaged.max_events == 50000


@pytest.mark.parametrize(
    "config",
    [
        {"history_days": True},
        {"history_days": 0},
        {"history_days": 1.5},
        {"max_events": -1},
        {"weapon_families": "Hpt_Slugshot"},
        {"nonweapon_families": [False]},
        {"cz_type_prefixes": [""]},
        {"weapon_families": [" Hpt_Slugshot"]},
        {"weapon_families": ["Hpt_Slugshot", "hpt_slugshot"]},
        {"weapon_families": ["Hpt_Slugshot"], "nonweapon_families": ["Hpt_Slugshot_Gimbal"]},
    ],
)
def test_invalid_combat_rules_are_rejected(config) -> None:
    with pytest.raises(ValueError, match=r"\[combat\]"):
        parse_rules({"combat": config})
