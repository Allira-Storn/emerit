# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Synthetic local agent units never provide a foreign ship cadence."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from emerit import agent_ship_plan
from emerit.rules import load_rules

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)
AT = "2026-09-14T18:00:00Z"
COLLECTION = "00000000-0000-0000-0000-000000000001"
RULES = load_rules()
CANDIDATE = {
    "pp_activity": "reinforcement",
    "controlling_power": "Arissa Lavigny-Duval",
    "powerplay_state": "Exploited",
    "population": 1000,
}


def selected(**changes):
    return {
        "status": "received",
        "selection_key": (COLLECTION, "owner", 1, "save"),
        "loadout_ref": {"sha256": "synthetic", "event_id": 1},
        "at": AT,
        "weapon_profile": {"known_nominal_dps": 50, "coverage_complete": True},
        **changes,
    }


def fixture(conn):
    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES ('fleet:dataset_id',?)", (COLLECTION,))
    conn.execute(
        "INSERT INTO journal_files(file_id,file_name,first_seen_at,last_read_at,offset_bytes,line_count)"
        " VALUES (1,'synthetic',?,?,0,0)",
        (AT, AT),
    )


def bounty(
    conn,
    event=10,
    *,
    owner="owner",
    at=AT,
    gain=300,
    victim="Li Yong-Rui",
    effect="reinforcement",
    state="Exploited",
    rank="Expert",
):
    conn.execute(
        "INSERT INTO journal_events(event_id,file_id,line_no,byte_offset,timestamp,event,system_address,payload,"
        "commander_scope,ingested_at) VALUES (?,1,?,0,?,'Bounty',1,'{}',?,?)",
        (event, event, at, owner, at),
    )
    conn.execute(
        "INSERT INTO bounties(bounty_id,event_id,killed_at,system_address,controlling_power,powerplay_state,"
        "pp_activity,victim_faction,victim_rank,amount,merits,merits_event_id)"
        " VALUES (?,?,?,1,'Arissa Lavigny-Duval',?,?,?,?,0,?,?)",
        (event, event, at, state, effect, victim, rank, gain, event + 1000),
    )


def run(conn, ship=None, candidate=CANDIDATE):
    return agent_ship_plan.load(
        conn, RULES, now=NOW, system_address=1, selected=ship or selected(), candidate=candidate
    )


def test_local_unit_gives_per_rank_rewards_without_foreign_cadence(conn):
    fixture(conn)
    bounty(conn)
    result = run(conn)
    assert result["unit"] == 60
    assert next(row for row in result["ranks"] if row["rank"] == "Expert")["merits"] == 300
    assert result["confidence"] == "C" and result["unit_at"] == AT
    assert result["merits_per_hour"] is result["kills_per_hour"] is None
    assert result["unit_sources"][0]["event_id"] == 10
    assert result["weapon_profile"] == selected()["weapon_profile"]


def test_other_ship_can_share_unit_but_not_its_weapon_profile_or_cadence(conn):
    fixture(conn)
    bounty(conn)
    other = selected(
        selection_key=(COLLECTION, "owner", 99, "other"),
        weapon_profile={"known_nominal_dps": 12, "coverage_complete": False},
    )
    result = run(conn, other)
    assert result["unit"] == 60 and result["selected_key"] == other["selection_key"]
    assert result["weapon_profile"]["known_nominal_dps"] == 12
    assert result["merits_per_hour"] is None


@pytest.mark.parametrize(
    "changes",
    [
        {"owner": "foreign"},
        {"state": "Fortified"},
        {"effect": "undermining"},
        {"at": "2026-09-02T18:00:00Z"},
        {"at": "2026-09-14T21:00:00Z"},
        {"victim": "Minor Faction"},
        {"victim": "Arissa Lavigny-Duval"},
        {"rank": "unknown"},
        {"gain": 0},
    ],
)
def test_foreign_context_or_unpaid_evidence_does_not_supply_unit(conn, changes):
    fixture(conn)
    bounty(conn, **changes)
    result = run(conn)
    assert result["unit"] is None and result["ranks"] == []


def test_no_history_keeps_selected_armament_and_unknown_gain(conn):
    fixture(conn)
    result = run(conn)
    assert result["weapon_profile"]["known_nominal_dps"] == 50
    assert result["unit"] is None and result["merits_per_hour"] is None
    assert "local_unit_unavailable" in result["reasons"]


def test_dataset_change_and_missing_identity_refuse_old_evidence(conn):
    fixture(conn)
    bounty(conn)
    conn.execute("UPDATE meta SET value='other' WHERE key='fleet:dataset_id'")
    assert run(conn)["unit"] is None
    assert run(conn, selected(selection_key=None))["reasons"] == ["selected_owner_unknown"]


def test_pending_selection_and_uninhabited_target_are_explicit(conn):
    fixture(conn)
    bounty(conn)
    assert run(conn, selected(status="pending"))["status"] == "unavailable"
    assert run(conn, candidate={**CANDIDATE, "population": 0})["status"] == "ineligible"


def test_unit_read_budget_does_not_use_a_truncated_median(conn):
    fixture(conn)
    for event in range(10, 10 + agent_ship_plan.MAX_UNIT_ROWS + 1):
        bounty(conn, event)
    result = run(conn)
    assert result["unit"] is None and result["coverage"]["complete"] is False
    assert result["reasons"] == ["local_unit_row_limit"]


def test_unmeasured_rank_is_qualified_not_promoted_to_measured(conn):
    fixture(conn)
    bounty(conn)
    result = run(conn)
    elite = next(row for row in result["ranks"] if row["rank"] == "Elite")
    assert elite["measured_rank"] is False
    assert "agent_law_not_power_cz_or_operations" in result["reasons"]


def test_read_does_not_mutate_private_data(conn):
    fixture(conn)
    bounty(conn)
    before = conn.total_changes
    run(conn)
    assert conn.total_changes == before
