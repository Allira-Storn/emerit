# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Synthetic observations verify combat boundaries, attribution and unknowns."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from emerit import combat
from emerit.journal.events import RETAINED_EVENTS, RETENTION_SIGNATURE, redact, should_retain
from emerit.rules import load_rules

START = datetime(2026, 1, 1, 12, tzinfo=UTC)
POWER = "Arissa Lavigny-Duval"
ZONE = "$Warzone_Powerplay_Med:#index=7;"


def row(seconds: float, event: str, **values):
    moment = START + timedelta(seconds=seconds)
    payload = {"timestamp": moment.isoformat().replace("+00:00", "Z"), "event": event, **values}
    return {"timestamp": payload["timestamp"], "event": event, "payload": payload}


def sequence(*events):
    return [{"event_id": index, **event} for index, event in enumerate(events, 1)]


def loadout(seconds=0, *, identity=7, damage=40):
    return row(
        seconds,
        "Loadout",
        Ship="testship",
        ShipID=identity,
        Modules=[
            {
                "Slot": "LargeHardpoint1",
                "Item": "hpt_beamlaser_fixed_large",
                "Engineering": {"Modifiers": [{"Label": "DamagePerSecond", "Value": damage}]},
            }
        ],
    )


def run(events, *, end=120, system_address=None):
    return combat.derive(
        sequence(*events),
        load_rules(),
        start=START,
        end=START + timedelta(seconds=end),
        now=START + timedelta(seconds=end),
        power=POWER,
        system_address=system_address,
    )


def common():
    return [
        row(-10, "LoadGame", Ship="testship", ShipID=7, GameMode="Solo"),
        loadout(-9),
        row(
            -8,
            "Location",
            SystemAddress=100,
            StarSystem="Synthetic Alpha",
            PowerplayState="Unoccupied",
            Powers=[POWER, "Li Yong-Rui"],
        ),
        row(-7, "Powerplay", Power=POWER, Merits=100),
    ]


def test_typed_zone_and_empty_passages_contribute_duration():
    data = run(
        [
            *common(),
            row(0, "SupercruiseDestinationDrop", Type=ZONE, Threat=0),
            row(5, "FactionKillBond", Reward=200, AwardingFaction="Synthetic A", VictimFaction="Synthetic B"),
            row(6, "PowerplayMerits", Power=POWER, MeritsGained=12, TotalMerits=112),
            row(30, "SupercruiseEntry"),
            row(40, "SupercruiseDestinationDrop", Type=ZONE),
            row(70, "SupercruiseEntry"),
        ]
    )
    assert len(data["passages"]) == 2
    first, empty = data["passages"]
    assert first["rates"]["passage_merits_per_hour"] == 1440
    assert first["merits"]["combat_candidate"] == 12 and first["merits"]["exclusive_combat"] is None
    assert first["camp"] is None and first["zone_localised"] is None
    assert empty["rates"]["reward_events_per_hour"] == 0
    assert empty["rates"]["passage_merits_per_hour"] is None
    # Empty passages do not invent a faction and are not selected out by reward metadata.
    assert len(data["groups"]) == 1
    assert data["groups"][0]["duration_seconds"] == 60
    assert data["groups"][0]["zero_reward_count"] == 1
    assert data["groups"][0]["payment_unknown_count"] == 1
    assert data["groups"][0]["rates"]["passage_merits_per_hour"] == 720


@pytest.mark.parametrize("intensity", ["High", "Med", "Low"])
def test_local_conflict_and_compromised_beacon_have_separate_observed_intervals(intensity):
    zone = f"$Warzone_PointRace_{intensity}:#index=17;"
    beacon = "$MULTIPLAYER_SCENARIO80_TITLE;"
    data = run(
        [
            *common(),
            row(0, "SupercruiseDestinationDrop", Type=zone),
            row(1, "SupercruiseExit"),
            row(11, "FactionKillBond", AwardingFaction="Union", VictimFaction="League", Reward=200),
            row(31, "SupercruiseEntry"),
            row(39, "SupercruiseDestinationDrop", Type=beacon),
            row(54, "Bounty", TotalReward=800),
            row(99, "SupercruiseEntry"),
        ]
    )
    battle, hunt = data["passages"]
    assert battle["kind"] == f"bgs_cz_{intensity.lower()}" and battle["zone_type"] == zone
    assert battle["duration_seconds"] == 31 and battle["counts"]["FactionKillBond"] == 1
    assert battle["awarding_factions"] == ["Union"] and battle["victim_factions"] == ["League"]
    assert battle["camp"] is None and not battle.get("victory")
    assert hunt["kind"] == "compromised_nav_beacon" and hunt["zone_type"] == beacon
    assert hunt["duration_seconds"] == 60 and hunt["rates"]["reward_events_per_hour"] == 60
    assert hunt["rates"]["passage_merits_per_hour"] is None
    assert all(proposal["rate"] is None for proposal in data["proposals"])


def test_local_zone_is_not_current_powerplay_zone_and_clipping_does_not_invent_duration():
    data = run([*common(), row(-2, "SupercruiseDestinationDrop", Type="$Warzone_PointRace_Med:#index=3;")])
    assert data["context"]["zone_type"] is None
    assert data["passages"][0]["partial"] and data["passages"][0]["duration_seconds"] is None
    assert "current_typed_zone_unknown" in data["proposals"][0]["reasons"]
    unrelated = run(
        [
            *common(),
            row(0, "SupercruiseDestinationDrop", Type="$Warzone_PointRace_Experimental:#index=1;"),
            row(5, "FactionKillBond", Reward=500),
        ]
    )
    assert unrelated["passages"][0]["kind"] == "unclassified"


def test_hostile_murder_explains_gain_instead_of_a_neighbouring_ineligible_scan():
    data = run(
        [
            *common(),
            row(0, "FSDJump", SystemAddress=200, ControllingPower="Li Yong-Rui", PowerplayState="Exploited"),
            row(1, "SupercruiseDestinationDrop", Type="$MULTIPLAYER_SCENARIO80_TITLE;"),
            row(2, "ShipTargeted", ScanStage=3, PilotName="One"),
            row(8, "CommitCrime", CrimeType="assault", Victim="One"),
            row(9, "ShipTargeted", ScanStage=3, PilotName="Two"),
            row(10, "CommitCrime", CrimeType="murder", Victim="One"),
            row(11, "PowerplayMerits", Power=POWER, MeritsGained=27, TotalMerits=127),
            row(62, "SupercruiseEntry"),
        ]
    )
    (gain,) = data["ledger"]
    assert gain["classification"] == "crime_candidate"
    assert [source["event"] for source in gain["source_details"]] == ["CommitCrime"]
    assert len(gain["candidate_event_ids"]) == 1 and not gain["competing_event_ids"]
    (passage,) = data["passages"]
    assert passage["merits"]["crime_candidate"] == passage["merits"]["reconciled"] == 27
    assert passage["merits"]["excluded"] == passage["merits"]["combat_candidate"] == 0
    assert passage["merits"]["exclusive_combat"] is None and not any(passage["counts"].values())
    assert "One" not in json.dumps(data) and "Two" not in json.dumps(data)


def test_assignment_above_crime_ceiling_is_not_used_as_a_murder_reward():
    data = run(
        [
            *common(),
            row(0, "FSDJump", SystemAddress=200, ControllingPower="Li Yong-Rui", PowerplayState="Exploited"),
            row(1, "SupercruiseDestinationDrop", Type="$MULTIPLAYER_SCENARIO80_TITLE;"),
            row(10, "CommitCrime", CrimeType="murder"),
            row(11, "PowerplayMerits", Power=POWER, MeritsGained=2400, TotalMerits=2500),
        ]
    )
    assert data["ledger"][0]["classification"] == "assignment_probable"
    assert data["passages"][0]["merits"]["crime_candidate"] == 0


def test_a_murder_with_competing_rewards_or_unknown_context_remains_ambiguous():
    data = run(
        [
            *common(),
            row(0, "Location", SystemAddress=100),
            row(1, "SupercruiseDestinationDrop", Type="$MULTIPLAYER_SCENARIO80_TITLE;"),
            row(3, "ShipTargeted", ScanStage=3),
            row(4, "CommitCrime", CrimeType="murder"),
            row(5, "PowerplayMerits", Power=POWER, MeritsGained=21, TotalMerits=121),
            row(9, "FSDJump", SystemAddress=200, ControllingPower="Li Yong-Rui", PowerplayState="Exploited"),
            row(11, "SupercruiseDestinationDrop", Type="$MULTIPLAYER_SCENARIO80_TITLE;"),
            row(30, "Bounty", TotalReward=500),
            row(31, "CommitCrime", CrimeType="murder"),
            row(32, "PowerplayMerits", Power=POWER, MeritsGained=23, TotalMerits=144),
            row(80, "CommitCrime", CrimeType="assault"),
            row(81, "PowerplayMerits", Power=POWER, MeritsGained=12, TotalMerits=156),
        ]
    )
    first, second, unrelated = [entry for entry in data["ledger"] if entry["event"] == "PowerplayMerits"]
    assert first["classification"] == second["classification"] == "ambiguous"
    assert first["competing_event_ids"] and len(second["candidate_event_ids"]) == 2
    assert unrelated["classification"] == "unattributed"


def test_scan_and_weekly_sized_gain_near_bond_are_ambiguous():
    data = run(
        [
            *common(),
            row(0, "SupercruiseDestinationDrop", Type=ZONE),
            row(4, "ShipTargeted", ScanStage=3, PilotRank="Elite", TargetLocked=True),
            row(5, "FactionKillBond", Reward=200),
            row(6, "PowerplayMerits", MeritsGained=2400, TotalMerits=2500),
            row(30, "SupercruiseEntry"),
        ]
    )
    gain = next(entry for entry in data["ledger"] if entry["event"] == "PowerplayMerits")
    assert gain["classification"] == "ambiguous"
    assert gain["candidate_event_ids"] and gain["competing_event_ids"]
    assert data["passages"][0]["merits"]["ambiguous"] == 2400
    assert data["passages"][0]["merits"]["assignment_probable"] == 0
    assert "PilotRank" not in json.dumps(data)


def test_future_donation_and_data_sale_are_competing_sources():
    data = run(
        [
            *common(),
            row(0, "SupercruiseDestinationDrop", Type=ZONE),
            row(10, "FactionKillBond", Reward=80),
            row(11, "PowerplayMerits", MeritsGained=19, TotalMerits=119),
            row(12, "MissionCompleted", Donated=1000000),
            row(13, "SellOrganicData", BioData=[]),
            row(40, "SupercruiseEntry"),
        ]
    )
    gain = next(entry for entry in data["ledger"] if entry["event"] == "PowerplayMerits")
    assert gain["classification"] == "ambiguous" and len(gain["competing_event_ids"]) == 2


def test_operation_has_no_galactic_location_and_does_not_end_at_jump():
    data = run(
        [
            *common(),
            row(0, "GameModeChange", GameMode="Operation"),
            row(5, "WingAdd", Name="Private Synthetic"),
            row(7, "LaunchFighter", PlayerControlled=False),
            row(10, "FSDJump", SystemAddress=200, StarSystem="Synthetic Beta"),
            row(12, "Bounty", Target="testenemy", TotalReward=300, SharedWithOthers=2),
            row(13, "PowerplayMerits", MeritsGained=21, TotalMerits=121),
            row(60, "GameModeChange", GameMode="MainGame"),
        ]
    )
    passage = data["passages"][0]
    assert passage["kind"] == "operation" and passage["system_address"] is None
    assert passage["star_system"] is None and passage["duration_seconds"] == 60
    assert passage["social_mode"] == "Solo" and passage["team_state"] == "mixed"
    assert passage["fighter_state"] == "mixed" and passage["shared_reward_count"] == 1
    assert passage["target_classes"] == {"testenemy": 1}
    assert "Private Synthetic" not in json.dumps(data)
    local = run(
        [
            *common(),
            row(0, "GameModeChange", GameMode="Operation"),
            row(30, "Bounty", TotalReward=3),
            row(60, "GameModeChange", GameMode="MainGame"),
        ],
        system_address=100,
    )
    assert not local["passages"] and not local["groups"] and not local["ledger"]


def test_reconnection_does_not_inherit_zone_or_team():
    data = run(
        [
            *common(),
            row(0, "WingJoin", Others=["Secret"]),
            row(1, "SupercruiseDestinationDrop", Type=ZONE),
            row(20, "LoadGame", Ship="testship", ShipID=7, GameMode="Open"),
            row(25, "FactionKillBond", Reward=10),
        ]
    )
    first, second = data["passages"]
    assert first["partial"] and first["duration_seconds"] is None
    assert second["kind"] == "unclassified" and second["zone_type"] is None
    assert second["team_state"] == "unknown"
    assert data["context"]["social_mode"] == "Open"


def test_explicit_adjacent_main_game_confirms_mode_boundary_only():
    data = run(
        [
            *common(),
            row(0, "GameModeChange", GameMode="Operation"),
            {**row(40, "LoadGame", Ship="testship", ShipID=7), "file_id": 1, "line_no": 50},
            {**row(41, "GameModeChange", GameMode="MainGame"), "file_id": 1, "line_no": 51},
        ]
    )
    passage = data["passages"][0]
    assert passage["closed"] and not passage["partial"]
    assert passage["duration_seconds"] == 40 and passage["end_reason"] == "main_game_after_load"
    assert "objective_completed" not in passage


def test_censored_and_clipped_passages_have_no_complete_rate():
    data = run(
        [
            *common(),
            row(-2, "SupercruiseDestinationDrop", Type=ZONE),
            row(10, "FactionKillBond", Reward=20),
            row(30, "SupercruiseEntry"),
            row(40, "SupercruiseDestinationDrop", Type=ZONE),
        ]
    )
    assert all(passage["duration_seconds"] is None for passage in data["passages"])
    assert data["passages"][1]["observed_duration_seconds"] == 80
    assert all(group["qualification"] == "partial_only" for group in data["groups"])


def test_configuration_epoch_and_missing_current_equipment():
    data = run(
        [
            *common(),
            row(0, "SupercruiseDestinationDrop", Type=ZONE),
            loadout(10, damage=20),
            row(30, "SupercruiseEntry"),
            row(40, "ShipyardSwap", ShipType="other", ShipID=8),
        ]
    )
    assert data["profiles"]["current"] is None
    assert len(data["profiles"]["history"]) == 2
    assert len(data["passages"][0]["build_signatures"]) == 2
    assert all(proposal["rate"] is None for proposal in data["proposals"])


def test_duplicates_and_counter_residual_are_not_distributed():
    data = run(
        [
            *common(),
            row(0, "SupercruiseDestinationDrop", Type=ZONE),
            row(5, "FactionKillBond", Reward=5),
            row(6, "PowerplayMerits", MeritsGained=12, TotalMerits=112),
            row(7, "PowerplayMerits", MeritsGained=12, TotalMerits=112),
            row(8, "Powerplay", Power=POWER, Merits=115),
            row(30, "SupercruiseEntry"),
        ]
    )
    assert data["passages"][0]["merits"]["reconciled"] == 12
    assert data["coverage"]["counter_checks"][-1]["residual"] == 3
    assert data["passages"][0]["merits"]["exclusive_combat"] is None


def test_complete_cycle_includes_delayed_payment_after_zone():
    data = run(
        [
            *common(),
            row(0, "Undocked"),
            row(10, "SupercruiseDestinationDrop", Type=ZONE),
            row(19, "FactionKillBond", Reward=10),
            row(20, "SupercruiseEntry"),
            row(21, "PowerplayMerits", MeritsGained=14, TotalMerits=114),
            row(60, "Docked"),
        ]
    )
    trip = data["cycles"][0]
    assert trip["closed"] and trip["duration_seconds"] == 60
    assert trip["merits"]["reconciled"] == 14
    assert trip["rates"]["passage_merits_per_hour"] == 840
    assert data["passages"][0]["merits"]["reconciled"] == 0


def test_unknown_zone_stays_unknown_and_activity_remains_known():
    data = run([*common(), row(0, "SupercruiseDestinationDrop", Type="$Unknown:#index=3;", Threat=0)])
    assert not data["passages"]
    assert {item["activity_key"] for item in data["proposals"]} == {"powerplay_cz", "combat_operations"}
    assert data["proposals"][0]["eligibility"] == "unknown"
    assert data["proposals"][0]["rate"] is None
    observed = run([*common(), row(0, "SupercruiseDestinationDrop", Type=ZONE)])
    assert observed["proposals"][0]["eligibility"] == "conditional"
    verified = combat.proposal(
        observed, kind="powerplay_cz", context={**observed["context"], "zone_current": True, "camp": "Synthetic choice"}
    )
    assert verified["eligibility"] == "applicable"


def test_fractional_dates_are_ordered_without_truncation():
    data = run(
        [
            *common(),
            row(0.25, "SupercruiseDestinationDrop", Type=ZONE),
            row(0.75, "FactionKillBond", Reward=20),
            row(1.25, "SupercruiseEntry"),
        ]
    )
    passage = data["passages"][0]
    assert passage["start"].endswith(".250000Z") and passage["duration_seconds"] == 1


def test_context_retained_without_private_membership_names():
    for event in combat.WING_EVENTS | combat.CREW_EVENTS | combat.FIGHTER_EVENTS:
        assert should_retain({"event": event}) and event in RETAINED_EVENTS
        cleaned = redact({"event": event, "Name": "A", "Others": ["B"], "Crew": "C", "Captain": "D"})
        if event == "WingAdd":
            assert "Name" not in cleaned
        if event == "WingJoin":
            assert "Others" not in cleaned
        if event in {
            "CrewMemberJoins",
            "CrewMemberQuits",
            "CrewMemberRoleChange",
            "CrewLaunchFighter",
            "KickCrewMember",
        }:
            assert "Crew" not in cleaned
        if event == "JoinACrew":
            assert "Captain" not in cleaned
    assert len(RETENTION_SIGNATURE) == 12
    original = {"event": "LoadGame", "Commander": "A", "FID": "B", "Credits": 30, "Loan": 2, "Group": "Kept"}
    assert redact(original) == {"event": "LoadGame", "Group": "Kept"}


def test_bounded_readonly_load_and_savepoint_snapshot():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE journal_events(event_id INTEGER PRIMARY KEY,file_id INTEGER,line_no INTEGER,"
        "timestamp TEXT,event TEXT,system_address INTEGER,star_system TEXT,payload TEXT)"
    )
    events = sequence(*common(), row(0, "SupercruiseDestinationDrop", Type=ZONE), row(30, "SupercruiseEntry"))
    conn.executemany(
        "INSERT INTO journal_events VALUES(?,?,?,?,?,?,?,?)",
        [
            (
                event["event_id"],
                1,
                event["event_id"],
                event["timestamp"],
                event["event"],
                None,
                None,
                json.dumps(event["payload"]),
            )
            for event in events
        ],
    )
    conn.commit()
    conn.execute("PRAGMA query_only=ON")
    before = conn.total_changes
    rules = load_rules()
    data = combat.load(
        conn, rules, start=START, end=START + timedelta(seconds=90), now=START + timedelta(seconds=90), power=POWER
    )
    assert data["passages"][0]["duration_seconds"] == 30
    assert data["profiles"]["current"] is not None
    assert conn.total_changes == before and not conn.in_transaction
    limited = replace(rules, combat=replace(rules.combat, max_events=1))
    data = combat.load(conn, limited, start=START, now=START + timedelta(seconds=90), power=POWER)
    assert data["coverage"]["truncated"] and "event_limit_reached" in data["coverage"]["reasons"]
    conn.close()


def test_reversed_bounds_fail_without_hidden_clock():
    with pytest.raises(ValueError, match="precedes"):
        combat.derive([], load_rules(), start=START, end=START - timedelta(seconds=1), now=START, power=POWER)


def test_load_keeps_old_ship_profile_historical_after_swap(tmp_path):
    conn = sqlite3.connect(tmp_path / "synthetic.sqlite3")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE journal_events(event_id INTEGER PRIMARY KEY,file_id INTEGER,line_no INTEGER,"
        "timestamp TEXT,event TEXT,system_address INTEGER,star_system TEXT,payload TEXT)"
    )
    conn.execute("CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT)")
    conn.execute("INSERT INTO meta VALUES('retention_signature',?)", (RETENTION_SIGNATURE,))
    events = sequence(
        loadout(-1000),
        loadout(-900, identity=8, damage=70),
        row(-800, "ShipyardSwap", ShipType="testship", ShipID=7),
        row(0, "GameModeChange", GameMode="Operation"),
        row(30, "GameModeChange", GameMode="MainGame"),
    )
    conn.executemany(
        "INSERT INTO journal_events VALUES(?,?,?,?,?,?,?,?)",
        [
            (
                event["event_id"],
                1,
                event["event_id"],
                event["timestamp"],
                event["event"],
                None,
                None,
                json.dumps(event["payload"]),
            )
            for event in events
        ],
    )
    conn.commit()
    conn.execute("PRAGMA query_only=ON")
    data = combat.load(conn, load_rules(), start=START, now=START + timedelta(seconds=90), power=POWER)
    assert data["profiles"]["current"] is None
    assert any(
        profile["ship_id"] == 7 and profile["total_nominal_dps"] == 40 for profile in data["profiles"]["history"]
    )
    assert data["passages"][0]["build_signatures"] == [None]
    assert data["coverage"]["retention_complete"]
    assert data["coverage"]["stored_retention_signature"] == RETENTION_SIGNATURE
    conn.close()


def test_load_uses_one_snapshot_during_interleaved_writer(tmp_path):
    path = tmp_path / "synthetic_snapshot.sqlite3"
    reader = sqlite3.connect(path, isolation_level=None)
    reader.row_factory = sqlite3.Row
    reader.execute("PRAGMA journal_mode=WAL")
    reader.execute(
        "CREATE TABLE journal_events(event_id INTEGER PRIMARY KEY,file_id INTEGER,line_no INTEGER,"
        "timestamp TEXT,event TEXT,system_address INTEGER,star_system TEXT,payload TEXT)"
    )
    events = sequence(
        loadout(-1000), row(0, "GameModeChange", GameMode="Operation"), row(30, "GameModeChange", GameMode="MainGame")
    )
    reader.executemany(
        "INSERT INTO journal_events VALUES(?,?,?,?,?,?,?,?)",
        [
            (
                event["event_id"],
                1,
                event["event_id"],
                event["timestamp"],
                event["event"],
                None,
                None,
                json.dumps(event["payload"]),
            )
            for event in events
        ],
    )
    writer = sqlite3.connect(path, isolation_level=None)
    changed = []

    def interleave(statement):
        if not changed and "event IN ('LoadGame')" in statement:
            changed.append(True)
            writer.execute("BEGIN IMMEDIATE")
            writer.execute(
                "UPDATE journal_events SET payload=? WHERE event='Loadout'",
                (json.dumps(loadout(-1000, damage=99)["payload"]),),
            )
            writer.execute("COMMIT")

    reader.set_trace_callback(interleave)
    reader.execute("PRAGMA query_only=ON")
    data = combat.load(reader, load_rules(), start=START, now=START + timedelta(seconds=90), power=POWER)
    assert changed
    assert data["profiles"]["current"]["total_nominal_dps"] == 40
    assert not reader.in_transaction
    reader.set_trace_callback(None)
    writer.close()
    reader.close()


def test_merit_partition_is_conserved_and_redemptions_are_separate():
    data = run(
        [
            *common(),
            row(0, "SupercruiseDestinationDrop", Type=ZONE),
            row(5, "FactionKillBond", Reward=30),
            row(6, "PowerplayMerits", MeritsGained=9, TotalMerits=109),
            row(40, "RedeemVoucher", Amount=30, Type="combatBond"),
            row(41, "PowerplayMerits", MeritsGained=7, TotalMerits=116),
            row(80, "PowerplayMerits", MeritsGained=13, TotalMerits=129),
            row(100, "SupercruiseEntry"),
        ]
    )
    passage = data["passages"][0]
    merits = passage["merits"]
    assert (
        merits["reconciled"]
        == sum(
            merits[key] for key in ("excluded", "assignment_probable", "ambiguous", "combat_candidate", "unattributed")
        )
        == 29
    )
    assert merits["combat_candidate"] == 9 and merits["excluded"] == 7 and merits["unattributed"] == 13
    assert passage["credits"] == 30
    voucher = next(entry for entry in data["ledger"] if entry["classification"] == "voucher")
    assert voucher["credits"] == 30 and voucher["reason"] == "redemption_not_new_reward"


def test_unknown_build_does_not_match_for_proposal():
    data = run(
        [
            *common(),
            row(0, "GameModeChange", GameMode="Operation"),
            row(5, "Bounty", TotalReward=10),
            row(6, "PowerplayMerits", MeritsGained=8, TotalMerits=108),
            row(30, "GameModeChange", GameMode="MainGame"),
        ]
    )
    data["profiles"]["current"]["signature"] = None
    data["groups"][0]["build_signatures"] = [None]
    proposed = combat.proposal(data, kind="operation")
    assert proposed["rate"] is None and not proposed["group_indexes"]
    assert "equipment_comparison_unknown" in proposed["reasons"]


def test_right_boundary_closes_passage_without_adding_payment_at_end():
    data = run(
        [
            *common(),
            row(0, "SupercruiseDestinationDrop", Type=ZONE),
            row(30, "SupercruiseEntry"),
            row(30, "PowerplayMerits", MeritsGained=4, TotalMerits=104),
        ],
        end=30,
    )
    assert data["passages"][0]["duration_seconds"] == 30
    assert data["passages"][0]["merits"]["observed_gain_count"] == 0
    assert not data["ledger"]


def test_repeated_departures_do_not_overlap_trip_payments():
    data = run(
        [
            *common(),
            row(0, "Undocked"),
            row(1, "SupercruiseDestinationDrop", Type=ZONE),
            row(5, "FactionKillBond", Reward=5),
            row(6, "PowerplayMerits", MeritsGained=9, TotalMerits=109),
            row(10, "SupercruiseEntry"),
            row(20, "Undocked"),
            row(21, "SupercruiseDestinationDrop", Type=ZONE),
            row(22, "FactionKillBond", Reward=3),
            row(23, "PowerplayMerits", MeritsGained=7, TotalMerits=116),
            row(30, "SupercruiseEntry"),
            row(50, "Docked"),
        ]
    )
    first, second = data["cycles"]
    assert first["partial"] and first["duration_seconds"] is None
    assert first["merits"]["reconciled"] == 9
    assert second["closed"] and second["duration_seconds"] == 30
    assert second["merits"]["reconciled"] == 7


def test_invalid_rows_and_naive_dates_are_explicit():
    events = sequence(*common(), row(0, "SupercruiseDestinationDrop", Type=ZONE), row(30, "SupercruiseEntry"))
    events.extend([{"event_id": 1000, "timestamp": "invalid", "event": "Loadout", "payload": {}}, None])
    data = combat.derive(
        events,
        load_rules(),
        start=START.replace(tzinfo=None),
        end=(START + timedelta(seconds=40)).replace(tzinfo=None),
        now=START + timedelta(seconds=40),
        power=POWER,
    )
    assert data["coverage"]["invalid_event_count"] == 2
    assert data["passages"][0]["duration_seconds"] == 30
    json.dumps(data, allow_nan=False)


def test_combat_checks_nonfinite_numbers_after_reserving_the_event_identity():
    events = []
    for index, token in enumerate(("NaN", "Infinity", "-Infinity", "1e400", "-1e400"), 101):
        invalid = {**row(0, "Loadout"), "event_id": index, "payload": '{"unused":[' + token + "]}"}
        events.extend((invalid, {**loadout(1), "event_id": index}))
    # The duplicate key replaces the invalid value. The ordinary string is also a valid counter receipt.
    events.extend(
        (
            {
                **row(8, "Loadout"),
                "event_id": 110,
                "payload": '{"Ship":"éclaireur","ShipID":7,"unused":NaN,"unused":0,"Modules":[]}',
            },
            {
                **row(9, "PowerplayMerits"),
                "event_id": 111,
                "payload": '{ "MeritsGained":5, "TotalMerits":100, "label":"Infinity" }',
            },
        )
    )
    data = run(events, end=30)
    assert data["coverage"]["invalid_event_count"] == 10
    assert [(p["source_event_id"], p["ship"]) for p in data["profiles"]["history"]] == [(110, "éclaireur")]
    assert [(r["event_id"], r["reconciled_merits"]) for r in data["ledger"]] == [(111, 5)]


def complete_operation():
    return [
        *common(),
        row(-5, "WingLeave"),
        row(-4, "QuitACrew"),
        row(-3, "LaunchFighter"),
        row(-2, "VehicleSwitch", To="Ship"),
        row(0, "GameModeChange", GameMode="Operation"),
        row(5, "Bounty", TotalReward=20),
        row(6, "PowerplayMerits", MeritsGained=8, TotalMerits=108),
        row(30, "GameModeChange", GameMode="MainGame"),
        row(90, "Powerplay", Power=POWER, Merits=108),
        row(100, "GameModeChange", GameMode="Operation"),
    ]


def test_known_context_and_closed_counter_allow_only_observed_rate():
    data = run(complete_operation())
    proposed = data["proposals"][1]
    assert data["coverage"]["counter_reconciliation_complete"]
    assert proposed["rate"] == 960 and proposed["rate_kind"] == "observed_passage"
    assert proposed["eligibility"] == "applicable"
    assert data["groups"][0]["state"] is None and data["groups"][0]["powers"] == []
    assert data["groups"][0]["system_address"] is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("social_mode", None),
        ("team_state", "unknown"),
        ("crew_state", "mixed"),
        ("fighter_state", "unknown"),
        ("player_role", None),
    ],
)
def test_missing_context_equality_does_not_establish_comparability(field, value):
    data = run(complete_operation())
    data["context"][field] = value
    data["groups"][0][field] = value
    proposed = combat.proposal(data, kind="operation")
    assert proposed["rate"] is None and "comparison_context_unknown" in proposed["reasons"]
    assert data["groups"][0]["rates"]["passage_merits_per_hour"] == 960


def test_power_cycle_and_observed_cz_context_are_required_for_comparison():
    data = run(complete_operation())
    for field, value in (("power", "Li Yong-Rui"), ("cycle", "different")):
        changed = {**data["context"], field: value}
        assert combat.proposal(data, kind="operation", context=changed)["rate"] is None
    # This independently constructed group models a future verified camp input;
    # the reducer never derives a camp from its reward factions.
    data["groups"][0].update(
        kind="powerplay_cz",
        system_address=100,
        zone_type=ZONE,
        camp="Verified synthetic choice",
        state="Unoccupied",
        powers=[POWER, "Li Yong-Rui"],
    )
    context = {**data["context"], "zone_type": ZONE, "zone_current": True, "camp": "Verified synthetic choice"}
    assert combat.proposal(data, kind="powerplay_cz", context=context)["rate"] == 960
    for field, value in (("state", "Fortified"), ("powers", [POWER]), ("camp", "Other choice")):
        assert combat.proposal(data, kind="powerplay_cz", context={**context, field: value})["rate"] is None
    proposed = combat.proposal(data, kind="powerplay_cz", context={**context, "camp": None})
    assert proposed["rate"] is None and "comparison_context_unknown" in proposed["reasons"]


def test_unarmed_current_profile_is_not_an_applicable_combat_proposal():
    empty = row(-1, "Loadout", Ship="testship", ShipID=7, Modules=[])
    data = run([*complete_operation(), empty])
    assert data["profiles"]["current"]["coverage_complete"]
    for proposed in data["proposals"]:
        assert proposed["eligibility"] == "unavailable" and proposed["rate"] is None
        assert "no_offensive_weapons" in proposed["reasons"]


@pytest.mark.parametrize("transition", ["LoadGame", "ShipyardSwap", "ShipyardNew"])
def test_same_ship_transition_requires_fresh_loadout(transition):
    data = run([*complete_operation(), row(105, transition, Ship="testship", ShipID=7)])
    assert data["profiles"]["current"] is None
    assert data["profiles"]["history"][0]["total_nominal_dps"] == 40
    refreshed = run([*complete_operation(), row(105, transition, Ship="testship", ShipID=7), loadout(106)])
    assert refreshed["profiles"]["current"]["at"].endswith("01:46Z")
    assert refreshed["context"]["equipment_state"] == "received"


def test_synthesis_does_not_recalculate_nominal_dps_or_leave_comparable_passage():
    data = run([*complete_operation(), row(10, "Synthesis", Name="Synthetic ammunition", Materials=[])])
    assert data["profiles"]["current"]["total_nominal_dps"] == 40
    assert data["context"]["equipment_state"] == "synthesis_unknown"
    assert None in data["passages"][0]["build_signatures"]
    assert "synthesis_effect_not_modelled" in data["passages"][0]["reasons"]
    assert data["proposals"][1]["rate"] is None
    refreshed = run([*complete_operation(), row(10, "Synthesis", Name="Synthetic"), loadout(95)])
    assert refreshed["context"]["equipment_state"] == "received"
    assert refreshed["proposals"][1]["rate"] is None  # old mixed passage stays uncertain


@pytest.mark.parametrize("value", [None, True, "8", -1, 1.25, 10**400])
def test_invalid_native_gain_is_not_a_measured_zero(value):
    events = [event for event in complete_operation() if event["event"] != "PowerplayMerits"]
    events.append(row(6, "PowerplayMerits", MeritsGained=value, TotalMerits=108))
    data = run(events)
    entry = next(entry for entry in data["ledger"] if entry["event"] == "PowerplayMerits")
    assert entry["classification"] == "invalid_gain" and entry["reconciled_merits"] is None
    merits = data["passages"][0]["merits"]
    assert merits["observed_gain_count"] == 0 and not merits["has_observed_payment"]
    assert data["passages"][0]["rates"]["passage_merits_per_hour"] is None
    assert data["coverage"]["counter_invalid_count"] == 1
    assert data["proposals"][1]["rate"] is None


def test_explicit_zero_notification_remains_a_measured_zero():
    events = [event for event in complete_operation() if event["event"] not in ("PowerplayMerits", "Powerplay")]
    data = run(
        [
            *events,
            row(-7, "Powerplay", Power=POWER, Merits=100),
            row(6, "PowerplayMerits", MeritsGained=0, TotalMerits=100),
            row(90, "Powerplay", Power=POWER, Merits=100),
        ]
    )
    assert data["passages"][0]["merits"]["has_observed_payment"]
    assert data["proposals"][1]["rate"] == 0


def test_incomplete_or_invalid_counter_suppresses_proposal_not_observation():
    events = complete_operation()
    incomplete = run(
        [event for event in events if not (event["event"] == "Powerplay" and event["timestamp"] > START.isoformat())]
    )
    assert incomplete["groups"][0]["rates"]["passage_merits_per_hour"] == 960
    assert incomplete["proposals"][1]["rate"] is None
    assert "counter_reconciliation_incomplete" in incomplete["proposals"][1]["reasons"]
    invalid = run(
        [event for event in events if event["event"] != "PowerplayMerits"]
        + [row(6, "PowerplayMerits", MeritsGained=8, TotalMerits=True)]
    )
    assert invalid["coverage"]["counter_invalid_count"] == 1
    assert invalid["proposals"][1]["rate"] is None
    residual = run(
        [event for event in events if not (event["event"] == "Powerplay" and event["payload"]["Merits"] == 108)]
        + [row(90, "Powerplay", Power=POWER, Merits=109)]
    )
    assert residual["coverage"]["counter_checks"][-1]["residual"] == 1
    assert residual["proposals"][1]["rate"] is None


def database(events, *, path=None):
    conn = sqlite3.connect(path if path is not None else ":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE journal_events(event_id INTEGER PRIMARY KEY,file_id INTEGER,line_no INTEGER,"
        "timestamp TEXT,event TEXT,system_address INTEGER,star_system TEXT,payload TEXT)"
    )
    conn.execute("CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT)")
    conn.execute("INSERT INTO meta VALUES('retention_signature',?)", (RETENTION_SIGNATURE,))
    conn.executemany(
        "INSERT INTO journal_events VALUES(?,?,?,?,?,?,?,?)",
        [
            (
                event["event_id"],
                1,
                event["event_id"],
                event["timestamp"],
                event["event"],
                None,
                None,
                json.dumps(event["payload"]),
            )
            for event in sequence(*events)
        ],
    )
    conn.commit()
    if path is not None:
        from emerit.storage.schema import migrate_v65

        conn.execute("PRAGMA user_version=64")
        migrate_v65(conn)
    conn.execute("PRAGMA query_only=ON")
    return conn


def test_sheets_share_closed_history_and_keep_each_systems_evidence(tmp_path, monkeypatch):
    from emerit.rules_snapshot import RulesOwner

    events = [
        *common(),
        row(0, "Undocked"),
        row(1, "SupercruiseDestinationDrop", Type=ZONE),
        row(4, "FactionKillBond", Reward=200),
        row(6, "PowerplayMerits", Power=POWER, MeritsGained=12),
        row(20, "SupercruiseEntry"),
        row(24, "FSDJump", StarSystem="Synthetic Beta", SystemAddress=200),
        row(27, "SupercruiseDestinationDrop", Type=ZONE),
        row(30, "Bounty", TotalReward=360),
        row(50, "Docked"),
        row(51, "Undocked"),
        row(52, "SupercruiseDestinationDrop", Type=ZONE),
        row(56, "Bounty", TotalReward=80),
        row(60, "Docked"),
    ]
    owner, rules = combat.LoadoutProfiles(), RulesOwner(load_rules(), None).rules
    selections = [(100, 70), (200, 90), (None, 75), (100, 80)]
    with closing(database(events, path=tmp_path / "multi.db")) as conn:

        def read(address, seconds):
            return combat.load(conn, rules, now=START + timedelta(seconds=seconds), power=POWER, system_address=address)

        expected = [read(*selection) for selection in selections]
        assert [len(item["cycles"]) for item in expected] == [0, 1, 2, 0]
        assert expected[0]["passages"][0]["merits"]["combat_candidate"] == 12
        calls = []
        normalise = combat._normalise

        def counted(*args):
            calls.append(1)
            return normalise(*args)

        def preserve_payloads(action, table, column, *_):
            if action == sqlite3.SQLITE_READ and (table, column) == ("journal_events", "payload"):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        monkeypatch.setattr(combat, "_normalise", counted)
        with owner.using():
            for index, (selection, original) in enumerate(zip(selections, expected, strict=True)):
                if index:
                    conn.set_authorizer(preserve_payloads)
                try:
                    value = read(*selection)
                finally:
                    conn.set_authorizer(None)
                assert value == original
                assert value["profiles"]["current"] is value["profiles"]["history"][-1]
                value["profiles"]["current"]["weapons"].clear()
                value["passages"].clear()
            assert len(calls) == 1
            conn.execute("PRAGMA query_only=OFF")
            conn.execute(
                "UPDATE journal_events SET payload=? WHERE event='Loadout'",
                (json.dumps(loadout(-9, damage=85)["payload"]),),
            )
            conn.commit()
            assert read(200, 90)["profiles"]["current"]["total_nominal_dps"] == 85
            assert len(calls) == 2


@pytest.mark.parametrize("clock_text", ["2026-01-01T12:00:25.750Z", "2026-01-01T14:00:25.750+02:00"])
def test_shared_history_rechecks_fractional_and_offset_events_in_the_same_second(tmp_path, clock_text):
    voucher = row(25.75, "PowerplayVoucher", Amount=100)
    voucher["timestamp"] = voucher["payload"]["timestamp"] = clock_text
    owner, rules = combat.LoadoutProfiles(), load_rules()
    times = [START + timedelta(seconds=offset) for offset in (25.5, 25.75, 25.875, 25.5)]
    with closing(database([*common(), voucher], path=tmp_path / "offset.db")) as conn:
        expected = [combat.load(conn, rules, now=when, power=POWER) for when in times]
        assert [len(data["ledger"]) for data in expected] == [0, 0, 1, 0]
        with owner.using():
            assert [combat.load(conn, rules, now=when, power=POWER) for when in times] == expected


def test_a_new_journal_event_invalidates_a_closed_history_at_the_same_instant(tmp_path):
    owner, rules = combat.LoadoutProfiles(), load_rules()
    now = START + timedelta(seconds=60)
    with closing(database(common(), path=tmp_path / "arrival.db")) as conn, owner.using():
        assert not combat.load(conn, rules, now=now, power=POWER)["ledger"]
        conn.execute("PRAGMA query_only=OFF")
        voucher = row(40, "PowerplayVoucher", Amount=100)
        conn.execute(
            "INSERT INTO journal_events (event_id,file_id,line_no,timestamp,event,payload) VALUES (50,1,50,?,?,?)",
            (voucher["timestamp"], voucher["event"], json.dumps(voucher["payload"])),
        )
        conn.commit()
        assert [entry["event"] for entry in combat.load(conn, rules, now=now, power=POWER)["ledger"]] == [
            "PowerplayVoucher"
        ]


def test_shared_history_tracks_inclusive_and_exclusive_edges_tick_and_open_passages(tmp_path):
    # A reward at the read instant is valid context but does not enter the half-open ledger until later.
    events = [
        *common(),
        row(0, "SupercruiseDestinationDrop", Type=ZONE),
        row(20, "Bounty", TotalReward=40),
        row(30, "SupercruiseEntry"),
        row(50, "PowerplayVoucher", Amount=100),
    ]
    owner, rules = combat.LoadoutProfiles(), load_rules()
    with closing(database(events, path=tmp_path / "edges.db")) as conn:

        def read(instant, **bounds):
            return combat.load(conn, rules, now=instant, power=POWER, system_address=100, **bounds)

        for offset in (10, 15, 20, 20.1, 30, 49.9, 50, 50.001, 50, 49.9, 51, 600000, 600010):
            instant = START + timedelta(seconds=offset)
            expected = read(instant)
            with owner.using():
                assert read(instant) == expected
        for seconds in (-1, 0, 1, 29, 30, 31):
            instant = START + timedelta(days=rules.combat.history_days, seconds=seconds)
            expected = read(instant)
            with owner.using():
                assert read(instant) == expected
        with owner.using():
            explicit = read(START + timedelta(seconds=75), start=START + timedelta(seconds=45))
            assert [entry["event"] for entry in explicit["ledger"]] == ["PowerplayVoucher"]
            assert not explicit["passages"]


def test_local_trip_keeps_a_payment_received_elsewhere_and_rechecks_schema(tmp_path):
    events = [
        *common(),
        row(0, "Undocked"),
        row(2, "SupercruiseDestinationDrop", Type=ZONE),
        row(10, "SupercruiseEntry"),
        row(20, "FSDJump", SystemAddress=200, StarSystem="Synthetic Beta"),
        row(30, "PowerplayMerits", Power=POWER, MeritsGained=30, TotalMerits=130),
        row(40, "Docked"),
    ]
    with closing(database(events, path=tmp_path / "trip.db")) as conn:
        conn.execute("PRAGMA query_only=OFF")
        conn.execute("ALTER TABLE journal_events ADD COLUMN commander_scope TEXT DEFAULT 'first'")
        owner, rules = combat.LoadoutProfiles(), load_rules()
        with owner.using():
            for scope in ("first", None):
                result = combat.load(conn, rules, now=START + timedelta(seconds=60), system_address=100, power=POWER)
                assert result["cycles"][0]["merits"]["raw"] == 30
                assert not result["ledger"]
                assert result["cycles"][0]["effort_evidence"]["commander_scopes"] == [scope]
                if scope:
                    conn.execute("ALTER TABLE journal_events RENAME COLUMN commander_scope TO former_scope")


def test_shared_history_checks_rules_file_identity_coverage_and_memory_limit(tmp_path, monkeypatch):
    events = [
        *common(),
        row(0, "SupercruiseDestinationDrop", Type=ZONE),
        row(7, "Bounty", TotalReward=80),
        row(30, "SupercruiseEntry"),
    ]
    owner, rules = combat.LoadoutProfiles(), load_rules()
    now = START + timedelta(seconds=99)
    with (
        closing(database(events, path=tmp_path / "one.db")) as first,
        closing(database(events, path=tmp_path / "two.db")) as second,
    ):

        def read(conn, policy=rules):
            return combat.load(conn, policy, now=now, power=POWER)

        first.execute("PRAGMA query_only=OFF")
        second.execute("PRAGMA query_only=OFF")
        second.execute(
            "UPDATE journal_events SET payload=? WHERE event='Loadout'",
            (json.dumps(loadout(-9, damage=99)["payload"]),),
        )
        # A copied database can share a revision with its source.
        second.execute(
            "UPDATE journal_event_revision SET token=?",
            first.execute("SELECT token FROM journal_event_revision").fetchone(),
        )
        second.commit()
        limited = replace(rules, combat=replace(rules.combat, max_payload_bytes=48))
        with owner.using():
            assert read(first)["profiles"]["current"]["total_nominal_dps"] == 40
            first.execute("DELETE FROM meta WHERE key='retention_signature'")
            first.commit()
            assert not read(first)["coverage"]["retention_complete"]
            assert read(second)["profiles"]["current"]["total_nominal_dps"] == 99
            assert read(first, limited)["coverage"]["payload_budget_exceeded"]
            assert read(first)["passages"][0]["kind"] == "powerplay_cz"
            untyped = replace(rules, combat=replace(rules.combat, cz_type_prefixes=()))
            assert read(first, untyped)["passages"][0]["kind"] == "unclassified"
        tiny = combat.LoadoutProfiles()
        monkeypatch.setattr(tiny, "max_history_bytes", 1)
        with tiny.using():
            assert read(first)["passages"] and tiny._history is None

            def left_sheet():
                raise RuntimeError("left sheet")

            with pytest.raises(RuntimeError, match="left sheet"):
                combat.load(first, rules, now=now, power=POWER, checkpoint=left_sheet)


def test_combat_history_rechecks_crime_and_scan_eligibility_when_rules_change(tmp_path):
    events = [
        *common(),
        row(1, "FSDJump", SystemAddress=200, ControllingPower="Li Yong-Rui", PowerplayState="Exploited"),
        row(2, "SupercruiseDestinationDrop", Type="$MULTIPLAYER_SCENARIO80_TITLE;"),
        row(6, "ShipTargeted", ScanStage=3),
        row(7, "CommitCrime", CrimeType="murder"),
        row(8, "PowerplayMerits", Power=POWER, MeritsGained=17, TotalMerits=117),
        row(40, "SupercruiseEntry"),
    ]
    rules = load_rules()
    scan = replace(rules.activities["scan_ships_wakes"], targets=("undermining",))
    changed = replace(rules, activities={**rules.activities, "scan_ships_wakes": scan})
    with closing(database(events, path=tmp_path / "crime.db")) as conn, combat.LoadoutProfiles().using():
        for policy, expected in ((rules, "crime_candidate"), (changed, "ambiguous")):
            data = combat.load(conn, policy, now=START + timedelta(seconds=90), power=POWER)
            assert data["ledger"][0]["classification"] == expected


def test_sql_fast_path_preserves_noncanonical_instants_and_calendar_errors():
    canonical = ("0001-01-01T00:00:00Z", "2024-02-29T23:59:59Z", "9999-12-31T23:59:59Z")
    other = (
        "2026-01-01T12:00:00.000001Z",
        "2026-01-01T13:00:00+01:00",
        "2026-01-01 12:00:00+00",
        "2025-02-29T12:00:00Z",
        "2026-01-01T24:00:00Z",
        "0000-01-01T00:00:00Z",
        None,
    )
    called = []

    def original(value):
        called.append(value)
        return combat._utc_key(value)

    with closing(sqlite3.connect(":memory:")) as conn:
        conn.create_function("combat_utc_key", 1, original)
        for value in (*canonical, *other):
            actual = conn.execute(f"SELECT {combat._SQL_UTC_KEY} FROM (SELECT ? AS timestamp)", (value,)).fetchone()[0]
            assert actual == combat._utc_key(value)
    assert called == list(other)


def test_repeated_equipment_keeps_each_observation_and_detached_weapon_details(monkeypatch):
    from emerit import ship_weapons

    events = [loadout(0), loadout(10), loadout(20, damage=65)]
    for index, event in enumerate(events):
        event["payload"]["Modules"][0].update(AmmoInClip=10 - index, On=index != 1)
    original = ship_weapons._engineering
    calls = []

    def observe(raw, present):
        calls.append(present)
        return original(raw, present)

    monkeypatch.setattr(ship_weapons, "_engineering", observe)
    profiles = run(events)["profiles"]["history"]
    assert len(calls) == 2
    for index, (profile, event) in enumerate(zip(profiles, events, strict=True), 1):
        assert profile == ship_weapons.profile_from_loadout(
            event["payload"], load_rules().combat, at=event["timestamp"], source_event_id=index
        )
    assert profiles[0]["signature"] == profiles[1]["signature"] != profiles[2]["signature"]
    profiles[0]["weapons"][0]["engineering"]["modifiers"][0]["Value"] = "0"
    profiles[0]["weapons"][0]["engineering"]["modifiers"].clear()
    assert profiles[1]["weapons"][0]["engineering"]["modifiers"][0]["Value"] == "40"


def test_history_reuses_detached_loadouts_but_rechecks_content_identity_and_rules(monkeypatch):
    cached = combat.LoadoutProfiles()
    rules = load_rules()
    calls = []
    decoded_loadouts = []
    decode = combat._payload

    def counted_decode(value, decoder=None):
        if isinstance(value, str) and '"Modules"' in value:
            decoded_loadouts.append(len(value))
        return decode(value, decoder)

    monkeypatch.setattr(combat, "_payload", counted_decode)
    observe = combat.profile_from_loadout

    def counted(payload, rules, **kwargs):
        calls.append(kwargs["source_event_id"])
        return observe(payload, rules, **kwargs)

    monkeypatch.setattr(combat, "profile_from_loadout", counted)
    events = [*common(), loadout(40, damage=64)]
    args = dict(now=START + timedelta(seconds=90), power=POWER, start=START)
    with closing(database(events)) as conn:
        expected = combat.load(conn, rules, system_address=42, **args)
        calls.clear()
        with cached.using():
            first = combat.load(conn, rules, system_address=43, **args)
            assert calls
            calls.clear()
            assert decoded_loadouts
            decoded_loadouts.clear()
            first["profiles"]["history"][-1]["weapons"].clear()
            assert combat.load(conn, rules, system_address=42, **args) == expected
            assert calls == []
            assert decoded_loadouts == []
            limited = replace(rules, combat=replace(rules.combat, max_payload_bytes=1))
            omitted = combat.load(conn, limited, system_address=42, **args)
            assert omitted["coverage"]["payload_budget_exceeded"]
            assert all(not profile["coverage_complete"] for profile in omitted["profiles"]["history"])
            calls.clear()
            different_rules = replace(rules, combat=replace(rules.combat, weapon_families=()))
            different = combat.load(conn, different_rules, system_address=42, **args)
            assert calls and different["profiles"] != expected["profiles"]

    calls.clear()
    with cached.using(), closing(database([*common(), loadout(40, damage=37)])) as corrected:
        current = combat.load(corrected, rules, system_address=42, **args)
        assert current["profiles"]["current"]["total_nominal_dps"] == 37
        assert len(calls) == 1


def test_cached_loadouts_keep_current_limits_future_events_and_malformed_rows():
    cache = combat.LoadoutProfiles()
    rules = load_rules()
    events = sequence(*common(), loadout(15, damage=25), loadout(60, damage=70), row(65, "Bounty", TotalReward=300))
    for event in events:
        if event["event"] == "Loadout":
            event["payload"]["ShipName"] = "Été"
        event["payload"] = json.dumps(event["payload"], ensure_ascii=False)
    later = dict(start=START, end=START + timedelta(seconds=90), now=START + timedelta(seconds=90), power=POWER)
    earlier = {**later, "end": START + timedelta(seconds=30), "now": START + timedelta(seconds=30)}
    fresh = combat.derive(events, rules, **later)
    with cache.using():
        assert combat.derive(events, rules, **earlier)["profiles"]["current"]["total_nominal_dps"] == 25
        assert combat.derive(events, rules, **later) == fresh
    assert fresh["profiles"]["current"]["total_nominal_dps"] == 70
    limits = replace(rules, combat=replace(rules.combat, max_total_payload_bytes=len(events[0]["payload"].encode())))
    limited = combat.derive(events, limits, **later)
    assert limited["coverage"]["payload_budget_exceeded"]
    broken = [dict(event) for event in events]
    corrected = next(event for event in broken if event["event"] == "Loadout")
    corrected["payload"] = corrected["payload"].replace('"Modules":', '"bad": NaN, "Modules":')
    malformed = combat.derive(broken, rules, **later)
    assert malformed["coverage"]["invalid_event_count"] > 0
    with cache.using():
        assert combat.derive(events, limits, **later) == limited
        assert combat.derive(broken, rules, **later) == malformed


@pytest.mark.parametrize("capacity", ["max_entries", "max_bytes"])
def test_small_loadout_cache_evicts_or_bypasses_without_losing_profiles(monkeypatch, capacity):
    cache = combat.LoadoutProfiles()
    monkeypatch.setattr(cache, capacity, 1)
    events = [loadout(0), loadout(10, damage=48), loadout(20, damage=64)]
    with closing(database(events)) as conn:
        args = dict(now=START + timedelta(seconds=90), power=POWER, start=START)
        direct = combat.load(conn, load_rules(), **args)
        with cache.using():
            assert combat.load(conn, load_rules(), **args) == direct
            assert combat.load(conn, load_rules(), **args) == direct
        assert len(cache._entries) <= cache.max_entries
        assert cache._bytes <= cache.max_bytes


def test_sql_seed_and_limit_use_real_utc_order_before_limit():
    events = [
        loadout(-1000, damage=40),
        loadout(-999.75, damage=90),
        loadout(-999.749999, damage=91),
        row(0, "GameModeChange", GameMode="Operation"),
        row(20, "Bounty", TotalReward=1),
        row(20.25, "Bounty", TotalReward=2),
        row(20.250001, "Bounty", TotalReward=3),
    ]
    events[2]["timestamp"] = events[2]["timestamp"].replace("Z", "+00:00")
    conn = database(events)
    data = combat.load(conn, load_rules(), start=START, now=START + timedelta(seconds=90), power=POWER)
    assert data["profiles"]["current"]["total_nominal_dps"] == 91
    limited = replace(load_rules(), combat=replace(load_rules().combat, max_events=1))
    data = combat.load(conn, limited, start=START, now=START + timedelta(seconds=90), power=POWER)
    assert data["ledger"][0]["credits"] == 3 and data["ledger"][0]["at"].endswith("20.250001Z")
    assert data["coverage"]["truncated"] and data["proposals"][1]["rate"] is None
    conn.close()


def test_sql_exact_fractional_bounds_and_offset_equality():
    events = [
        *common(),
        row(0, "GameModeChange", GameMode="Operation"),
        row(20.25, "Bounty", TotalReward=2),
        row(20.250001, "Bounty", TotalReward=3),
    ]
    events[2]["timestamp"] = events[2]["timestamp"].replace("Z", "+00:00")
    conn = database(events)
    boundary = START + timedelta(seconds=20.250001)
    data = combat.load(conn, load_rules(), start=START, end=boundary, now=boundary, power=POWER)
    assert [entry["credits"] for entry in data["ledger"]] == [2]
    assert combat._utc_key("invalid") is None
    assert combat._utc_key("2026-01-01T12:00:20.250001Z") == combat._utc_key("2026-01-01T12:00:20.250001+00:00")
    conn.close()


def test_loaded_truncation_degrades_final_proposals_after_derivation():
    conn = database(complete_operation())
    rules = load_rules()
    full = combat.load(conn, rules, start=START, now=START + timedelta(seconds=120), power=POWER)
    assert full["proposals"][1]["rate"] == 960
    limited = replace(rules, combat=replace(rules.combat, max_events=3))
    data = combat.load(conn, limited, start=START, now=START + timedelta(seconds=120), power=POWER)
    assert data["coverage"]["truncated"] and data["proposals"][1]["rate"] is None
    assert "event_limit_reached" in data["proposals"][1]["reasons"]
    conn.close()


def test_huge_number_does_not_break_reward_or_event_identity():
    events = sequence(
        *common(),
        row(0, "GameModeChange", GameMode="Operation"),
        row(5, "Bounty", TotalReward=10**400),
        row(30, "GameModeChange", GameMode="MainGame"),
    )
    events.append({**row(6, "Bounty", TotalReward=3), "event_id": 10**400})
    data = combat.derive(
        events,
        load_rules(),
        start=START,
        end=START + timedelta(seconds=40),
        now=START + timedelta(seconds=40),
        power=POWER,
    )
    assert data["ledger"][0]["credits"] is None
    assert data["coverage"]["invalid_event_count"] == 1


def test_dense_associations_are_bounded_before_materialisation():
    events = [*common(), row(0, "GameModeChange", GameMode="Operation")]
    events.extend(row(5 + index / 100, "Bounty", TotalReward=10) for index in range(10))
    events.extend(
        row(6 + index / 100, "PowerplayMerits", MeritsGained=1, TotalMerits=101 + index) for index in range(10)
    )
    events.extend([row(30, "GameModeChange", GameMode="MainGame"), row(90, "Powerplay", Power=POWER, Merits=110)])
    rules = load_rules()
    rules = replace(rules, combat=replace(rules.combat, max_association_links=8))
    data = combat.derive(
        sequence(*events),
        rules,
        start=START,
        end=START + timedelta(seconds=120),
        now=START + timedelta(seconds=120),
        power=POWER,
    )
    gains = [entry for entry in data["ledger"] if entry["event"] == "PowerplayMerits"]
    assert len(gains) == 10 and len(data["ledger"]) == 20
    assert data["coverage"]["association_links"] == 8
    assert data["coverage"]["association_truncated"]
    assert sum(len(entry["source_details"]) for entry in gains) <= 8
    assert all(not entry["association_complete"] for entry in gains)
    assert data["passages"][0]["merits"]["reconciled"] == 10
    assert "association_limit_reached" in data["proposals"][1]["reasons"]
    assert data["proposals"][1]["rate"] is None


def test_counter_block_limit_preserves_raw_gain_without_false_zero(monkeypatch):
    from emerit import trials

    calls = []
    real = trials.real_merits

    def observed(rows):
        calls.append(len(rows))
        return real(rows)

    monkeypatch.setattr(combat, "real_merits", observed)
    rules = load_rules()
    rules = replace(rules, combat=replace(rules.combat, max_counter_block_events=2))
    events = [
        *common(),
        row(0, "GameModeChange", GameMode="Operation"),
        row(5, "Bounty", TotalReward=10),
        row(6, "PowerplayMerits", MeritsGained=1, TotalMerits=101),
        row(7, "PowerplayMerits", MeritsGained=1, TotalMerits=102),
        row(30, "GameModeChange", GameMode="MainGame"),
        row(90, "Powerplay", Power=POWER, Merits=102),
    ]
    data = combat.derive(
        sequence(*events),
        rules,
        start=START,
        end=START + timedelta(seconds=120),
        now=START + timedelta(seconds=120),
        power=POWER,
    )
    assert calls and max(calls) <= 2
    gains = [entry for entry in data["ledger"] if entry["event"] == "PowerplayMerits"]
    assert all(
        entry["classification"] == "counter_unreconciled" and entry["reconciled_merits"] is None for entry in gains
    )
    merits = data["passages"][0]["merits"]
    assert merits["raw"] == 2 and merits["unreconciled_gain_count"] == 2
    assert not merits["has_observed_payment"] and merits["observed_gain_count"] == 0
    assert data["passages"][0]["rates"]["passage_merits_per_hour"] is None
    assert data["coverage"]["counter_truncated"]
    assert not data["coverage"]["counter_reconciliation_complete"]
    assert data["proposals"][1]["rate"] is None


def test_payload_per_event_budget_retains_event_metadata_in_pure_and_loaded_read():
    rules = load_rules()
    rules = replace(rules, combat=replace(rules.combat, max_payload_bytes=512))
    events = [
        *common(),
        row(0, "GameModeChange", GameMode="Operation"),
        row(5, "Bounty", TotalReward=10, SyntheticPadding="x" * 1024),
        row(6, "PowerplayMerits", MeritsGained=8, TotalMerits=108),
        row(30, "GameModeChange", GameMode="MainGame"),
    ]
    conn = database(events)
    pure = combat.derive(
        sequence(*events),
        rules,
        start=START,
        end=START + timedelta(seconds=120),
        now=START + timedelta(seconds=120),
        power=POWER,
    )
    loaded = combat.load(conn, rules, start=START, now=START + timedelta(seconds=120), power=POWER)
    for data in (pure, loaded):
        reward = next(entry for entry in data["ledger"] if entry["event"] == "Bounty")
        assert reward["credits"] is None and reward["payload_unavailable"]
        assert data["coverage"]["payload_budget_exceeded"]
        assert reward["event_id"] in data["coverage"]["payload_omitted_event_ids"]
        assert data["coverage"]["payload_bytes"] <= rules.combat.max_total_payload_bytes
        assert data["proposals"][1]["rate"] is None
        assert "x" * 1024 not in json.dumps(data)
    conn.close()


def test_aggregate_payload_budget_keeps_gain_occurrence_unknown():
    rules = load_rules()
    rules = replace(rules, combat=replace(rules.combat, max_total_payload_bytes=128))
    events = [
        *common(),
        row(0, "GameModeChange", GameMode="Operation"),
        row(5, "Bounty", TotalReward=10),
        row(6, "PowerplayMerits", MeritsGained=8, TotalMerits=108),
    ]
    conn = database(events)
    for data in (
        combat.derive(
            sequence(*events),
            rules,
            start=START,
            end=START + timedelta(seconds=120),
            now=START + timedelta(seconds=120),
            power=POWER,
        ),
        combat.load(conn, rules, start=START, now=START + timedelta(seconds=120), power=POWER),
    ):
        assert data["coverage"]["payload_bytes"] <= 128
        assert data["coverage"]["payload_budget_exceeded"]
        assert data["coverage"]["payload_omitted_events"]
        assert any(entry["event"] == "PowerplayMerits" for entry in data["ledger"])
        assert all(proposed["rate"] is None for proposed in data["proposals"])
    conn.close()


def test_invalid_gain_among_valid_payments_leaves_all_rates_unknown():
    data = run(
        [*complete_operation(), row(1, "Undocked"), row(7, "PowerplayMerits", TotalMerits=108), row(40, "Docked")]
    )
    first = data["passages"][0]
    assert first["merits"]["reconciled"] == 8 and first["merits"]["has_observed_payment"]
    assert first["merits"]["unreconciled_gain_count"] == 1
    assert first["rates"]["passage_merits_per_hour"] is None
    assert data["groups"][0]["rates"]["passage_merits_per_hour"] is None
    assert data["cycles"][0]["rates"]["passage_merits_per_hour"] is None
    assert "invalid_native_gain" in first["reasons"]


def test_pure_row_limit_is_explicit_and_stops_before_payload_work():
    rules = load_rules()
    rules = replace(rules, combat=replace(rules.combat, max_events=1))
    events = sequence(*(row(index, "Bounty", TotalReward=index) for index in range(30)))
    data = combat.derive(
        events, rules, start=START, end=START + timedelta(seconds=120), now=START + timedelta(seconds=120), power=POWER
    )
    assert data["coverage"]["truncated"]
    assert data["coverage"]["event_count"] == data["coverage"]["processed_row_limit"] < 30
    assert data["coverage"]["input_row_count"] == 30
    assert "event_limit_reached" in data["coverage"]["reasons"]
    assert all(proposed["rate"] is None for proposed in data["proposals"])


@pytest.mark.parametrize("combined", [False, True])
def test_finite_native_rewards_do_not_produce_infinite_json_totals(combined):
    rewards = (
        [row(5, "Bounty", Rewards=[{"Reward": 1e308}, {"Reward": 1e308}])]
        if combined
        else [row(5, "Bounty", TotalReward=1e308), row(6, "Bounty", TotalReward=1e308)]
    )
    data = run(
        [
            *common(),
            row(0, "GameModeChange", GameMode="Operation"),
            *rewards,
            row(30, "GameModeChange", GameMode="MainGame"),
        ]
    )
    assert data["passages"][0]["credits"] is None
    assert "credit_total_not_representable" in data["passages"][0]["reasons"]
    assert data["passages"][0]["credit_known_count"] == (0 if combined else 2)
    json.dumps(data, allow_nan=False)


def test_unrepresentable_merit_rate_is_unknown_not_infinite():
    huge = 10**308
    data = run(
        [
            *common(),
            row(0, "GameModeChange", GameMode="Operation"),
            row(5, "Bounty", TotalReward=10),
            row(6, "PowerplayMerits", MeritsGained=huge, TotalMerits=huge + 100),
            row(30, "GameModeChange", GameMode="MainGame"),
            row(90, "Powerplay", Power=POWER, Merits=huge + 100),
        ]
    )
    gain = next(entry for entry in data["ledger"] if entry["event"] == "PowerplayMerits")
    assert gain["raw_merits"] == huge and gain["reconciled_merits"] == huge
    assert data["passages"][0]["rates"]["passage_merits_per_hour"] is None
    assert data["groups"][0]["rates"]["passage_merits_per_hour"] is None
    json.dumps(data, allow_nan=False)
