# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Local combat documents retain uncertainty, dated evidence and activity boundaries."""

from emerit import combat_present, sheet, terms
from tests.test_combat import common, row, run


def observations():
    return run(
        [
            *common(),
            row(0, "GameModeChange", GameMode="Operation"),
            row(4, "Bounty", TotalReward=100, SharedWithOthers=2, Target="testship"),
            row(30, "GameModeChange", GameMode="MainGame"),
            row(40, "SupercruiseDestinationDrop", Type="$Warzone_Powerplay_Med:#index=7;"),
            row(50, "SupercruiseEntry"),
        ]
    )


def text(data, operations=False):
    return sheet.render_text(combat_present.document(data, operations=operations))


def test_site_summary_survives_an_omitted_history_and_preserves_partial_visits():
    data = run(
        [
            *common(),
            row(0, "FSDJump", SystemAddress=200, ControllingPower="Li Yong-Rui", PowerplayState="Exploited"),
            row(1, "SupercruiseDestinationDrop", Type="$Warzone_PointRace_High:#index=2;"),
            row(21, "FactionKillBond", Reward=300),
            row(64, "SupercruiseEntry"),
            row(75, "SupercruiseDestinationDrop", Type="$MULTIPLAYER_SCENARIO80_TITLE;"),
            row(87, "CommitCrime", CrimeType="murder"),
            row(88, "PowerplayMerits", MeritsGained=11, TotalMerits=111),
        ]
    )
    for language in ("fr", "en"):
        with terms.using(language):
            summary = sheet.render_text(combat_present.document({**data, "passages": []}, summary_only=True))
            for site in ("bgs_cz_high", "compromised_nav_beacon"):
                name = terms.term("site", site)
                assert name in summary and name in text(data)
                assert name not in text(data, operations=True)
    assert "1 min 3 s" in summary and "300 cr" in summary and "intervalle partiel" in summary
    assert "lié au meurtre" in summary and "11 mérites" in summary
    assert "1 obligation de combat" in summary and "0 récompense" not in summary
    assert "Aucune récompense relevée" not in summary


def test_operations_without_galactic_position_do_not_enter_local_system_measurements():
    data = observations()
    local = text(data)
    global_ops = text(data, operations=True)
    assert "Opérations de combat" not in local
    assert "Opérations de combat" in global_ops
    assert "SharedWithOthers" not in local
    assert "shared_with_others" in global_ops
    assert "récompenses de participation" not in global_ops or "destructions personnelles" in global_ops


def test_summary_limits_are_next_to_values_and_complete_evidence_stays_below():
    data = observations()
    doc = combat_present.document(data, operations=True)
    assert len(doc.sections[0].blocks) == 1
    table = doc.sections[0].blocks[0][1]
    assert len(table.rows) == 5
    assert "appliqué inconnus" in table.rows[1][1]
    assert "exclusivement combat restent inconnus" in table.rows[3][1]
    rendered = sheet.render_text(doc)
    assert "DamagePerSecond" in rendered
    assert "2026" in rendered and "UTC" in rendered
    assert "Variation du compteur" not in rendered  # no counter pair was supplied


def test_unknown_equipment_and_payment_never_render_as_measured_zero():
    data = observations()
    data["profiles"]["current"] = None
    rendered = text(data, operations=True)
    assert "DPS nominal inconnu" in rendered
    assert "paiement inconnu" in rendered
    assert "rendement comparable pas encore mesuré" in rendered


def test_unidentified_historical_configurations_are_not_collapsed_and_native_evidence_is_escaped():
    data = observations()
    profiles = data["profiles"]["history"]
    profiles[0]["signature"] = None
    profiles.append({**profiles[0], "source_event_id": 987, "at": "2026-01-01T12:00:00.123Z"})
    profiles[-1]["weapons"] = [{"slot": "<unsafe>", "item": "hpt_example", "nominal_dps": None}]
    rendered = combat_present.render_html(data, operations=True)
    assert "987" in rendered and "12:00:00.123 UTC" in rendered
    assert "<unsafe>" not in rendered
    assert "&lt;unsafe&gt;" in rendered
    assert 'href="#combat-passages"' in rendered
    assert 'name="combat-passages"' in rendered or 'id="combat-passages"' in rendered


def test_group_equipment_dates_and_ship_ids_come_from_its_actual_passages():
    data = observations()
    original = data["profiles"]["history"][0]
    data["profiles"]["history"].append({**original, "source_event_id": 999, "ship_id": 8, "at": "2026-01-01T12:01:00Z"})
    doc = combat_present.document(data, operations=True)
    section = next(item for item in doc.sections if item.key == "combat-groups")
    equipment = section.blocks[0][1].rows[0][1]
    assert "vaisseau 7" in equipment
    assert "vaisseau 8" not in equipment and "12:01:00" not in equipment


def test_fractional_observation_is_the_latest_received_configuration():
    data = observations()
    original = data["profiles"]["history"][0]
    data["profiles"]["history"].append({**original, "source_event_id": 988, "at": "2026-01-01T11:59:51.250001Z"})
    for passage in data["passages"]:
        passage["profile_event_ids"].append(988)
    doc = combat_present.document(data, operations=True)
    history = next(item for item in doc.sections if item.key == "combat-equipment")
    assert "11:59:51.250001 UTC" in history.blocks[0][1].rows[0][2]
    group = next(item for item in doc.sections if item.key == "combat-groups")
    assert "11:59:51.250001 UTC" in group.blocks[0][1].rows[0][1]


def test_large_native_integer_provenance_is_exact_and_nonfinite_display_is_unknown():
    assert combat_present._number(9_007_199_254_740_993).replace("\u202f", "") == "9007199254740993"
    assert combat_present._number(2 * 10**308).replace("\u202f", "") == str(2 * 10**308)
    assert combat_present._number(float("inf")) == "inconnu"
