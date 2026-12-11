# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Synthetic retained mission rows, never a player's database or game files."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any

import pytest

from emerit import contribution
from emerit.rules import load_rules

NOW = datetime(2026, 10, 25, 12, tzinfo=UTC)
RULES = load_rules()
POWER = "Arissa Lavigny-Duval"


def seed(conn: sqlite3.Connection, events: list[dict[str, Any]]) -> None:
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "INSERT INTO journal_files(file_id,file_name,first_seen_at) VALUES(1,'Synthetic.log',?)", (NOW.isoformat(),)
    )
    location = {"event": "Location", "SystemAddress": 100, "StarSystem": "Origin"}
    for index, event in enumerate([location, *events], 1):
        moment = f"2026-10-25T10:{index // 60:02}:{index % 60:02}Z"
        conn.execute(
            "INSERT INTO journal_events(event_id,file_id,line_no,byte_offset,timestamp,event,payload,ingested_at)"
            " VALUES(?,1,?,0,?,?,?,?)",
            (index, index, moment, event["event"], json.dumps(event), NOW.isoformat()),
        )
    for address, name in ((11, "Eleven"), (12, "Twelve"), (100, "Origin")):
        conn.execute(
            "INSERT INTO systems(system_address,name,first_seen_at,last_seen_at) VALUES(?,?,?,?)",
            (address, name, NOW.isoformat(), NOW.isoformat()),
        )
    conn.execute("COMMIT")


def effect(name: Any, *entries: Any) -> dict[str, Any]:
    return {"Faction": name, "Influence": list(entries)}


def influence(address: Any = 11, trend: Any = "UpGood", amount: Any = "++") -> dict[str, Any]:
    return {"SystemAddress": address, "Trend": trend, "Influence": amount}


def mission(*effects: Any, giver: str = "Giver") -> dict[str, Any]:
    return {"event": "MissionCompleted", "Faction": giver, "FactionEffects": list(effects)}


def acquire(conn: sqlite3.Connection, faction: str | None = None) -> dict[str, Any]:
    return contribution.load_recap(
        conn, RULES, power=POWER, faction=faction, squad=(), period="today", now=NOW, local=UTC
    )


def test_distinct_handins_per_faction_preserve_every_effect_and_do_not_allocate_to_giver(conn) -> None:
    seed(
        conn,
        [
            mission(
                effect("A Corp.", influence(), influence(12)),
                effect("A Corp", influence(12, "DownBad", "+")),
                effect("B Corp", influence(12)),
                giver="Other Giver",
            ),
            mission(effect("B Corp", influence(11, "UpGood", "")), giver="A Corp"),
        ],
    )
    facts = acquire(conn)["mission_facts"]
    a, b = facts["factions"]
    assert (a["key"], a["name"], a["completed_count"], a["mission_keys"]) == ("acorp", "A Corp", 1, [2])
    assert a["up"] == {"known": 4, "unknown_entries": 0}
    assert a["down"] == {"known": 1, "unknown_entries": 0}
    assert a["system_addresses"] == [11, 12]
    assert (b["completed_count"], b["mission_keys"], b["up"]["known"]) == (2, [2, 3], 2)
    assert facts["coverage"]["completed_events"] == 2
    assert sum(item["completed_count"] for item in facts["factions"]) == 3
    assert {item["key"] for item in facts["factions"]} == {"acorp", "bcorp"}
    assert facts["missions"][0]["giver"] == "Other Giver"


@pytest.mark.parametrize("reverse", [False, True])
def test_display_name_is_independent_of_received_effect_order(conn, reverse: bool) -> None:
    effects = [effect("A. Corp", influence()), effect("A Corp", influence())]
    seed(conn, [mission(*(list(reversed(effects)) if reverse else effects))])
    assert acquire(conn)["mission_facts"]["factions"][0]["name"] == "A Corp"


def test_unknown_dimensions_are_independent_and_never_use_the_handin_system(conn) -> None:
    seed(
        conn,
        [
            mission(
                effect(
                    "A",
                    influence(None, "UpGood", "+++"),
                    influence(12, "Unrecognised", "++"),
                    influence(True, "DownBad", None),
                    influence(11, "UpGood", "++ "),
                ),
                effect(None, influence(12)),
                {"Faction": "A"},
            )
        ],
    )
    facts = acquire(conn)["mission_facts"]
    a = facts["factions"][0]
    assert a["up"] == {"known": 3, "unknown_entries": 1}
    assert a["down"] == {"known": 0, "unknown_entries": 1}
    assert a["undirected"] == {"known": 2, "unknown_entries": 0}
    assert (a["unlocated_entries"], a["incomplete_effects"]) == (2, 1)
    entries = facts["missions"][0]["effects"][0]["influence"]
    assert entries[0]["system_address"] is None and entries[0]["amount"] == 3
    assert entries[1]["system_name"] == "Twelve" and entries[1]["direction"] is None
    assert facts["coverage"]["unnamed_effect_items"] == 1
    assert facts["coverage"]["named_effect_events"] == 1
    assert facts["coverage"]["events_without_named_effect"] == 0


@pytest.mark.parametrize(
    "fields,state",
    [
        ({}, "absent"),
        ({"FactionEffects": None}, "invalid"),
        ({"FactionEffects": 7}, "invalid"),
        ({"FactionEffects": []}, "empty"),
    ],
)
def test_missing_invalid_and_empty_effect_lists_are_not_invented_entries(conn, fields, state) -> None:
    seed(conn, [{"event": "MissionCompleted", **fields}])
    facts = acquire(conn)["mission_facts"]
    assert facts["missions"][0]["effects_state"] == state
    assert facts["missions"][0]["effects"] == []
    assert facts["factions"] == []
    assert facts["coverage"]["events_without_named_effect"] == 1
    assert facts["coverage"]["unknown_amount_entries"] == 0


def test_invalid_items_keep_their_original_positions_and_do_not_borrow_faction(conn) -> None:
    seed(conn, [mission(9, effect("A", 8, influence()), effect("", influence()))])
    facts = acquire(conn)["mission_facts"]
    effects = facts["missions"][0]["effects"]
    assert [item["index"] for item in effects] == [0, 1, 2]
    assert effects[0]["faction_key"] is None and effects[0]["reasons"] == ["invalid_effect_item"]
    assert [item["index"] for item in effects[1]["influence"]] == [0, 1]
    assert facts["coverage"]["invalid_effect_items"] == 1
    assert facts["coverage"]["invalid_influence_items"] == 1
    assert facts["coverage"]["unnamed_effect_items"] == 1
    assert facts["factions"][0]["completed_count"] == 1


@pytest.mark.parametrize("bad", [1, True, "++x", " ++", None])
def test_invalid_amount_is_unknown_while_empty_string_is_known_zero(conn, bad) -> None:
    seed(conn, [mission(effect("A", influence(amount=bad), influence(amount="")))])
    facts = acquire(conn)["mission_facts"]
    assert [row["amount"] for row in facts["missions"][0]["effects"][0]["influence"]] == [None, 0]
    assert facts["factions"][0]["up"] == {"known": 0, "unknown_entries": 1}


def test_huge_exact_address_does_not_break_other_system_names(conn) -> None:
    seed(conn, [mission(effect("A", influence(2**63 + 1), influence(11)))])
    facts = acquire(conn)["mission_facts"]
    entries = facts["missions"][0]["effects"][0]["influence"]
    assert entries[0]["system_address"] == 2**63 + 1
    assert entries[0]["system_name"] is None
    assert entries[0]["reasons"] == ["unqueryable_system_address"]
    assert entries[1]["system_name"] == "Eleven"


@pytest.mark.parametrize("faction", [None, "A", "Other"])
def test_opt_in_preserves_the_complete_legacy_activity_with_repeated_effects(conn, faction) -> None:
    seed(
        conn,
        [
            mission(effect("A", influence(), influence(None)), effect("A", influence())),
            {"event": "RedeemVoucher", "Type": "bounty", "Faction": "A", "Amount": 1250},
        ],
    )
    before = contribution.load(conn, RULES, power=POWER, faction=faction, squad=(), period="today", now=NOW, local=UTC)
    after = acquire(conn, faction)
    assert after["activity"] == before
    if faction == "A":
        assert before["totals"]["faction"]["missions"] == 2
        assert after["mission_facts"]["factions"][0]["completed_count"] == 1


@pytest.mark.parametrize("raw", [{"FactionEffects": 7}, {"FactionEffects": [{"Faction": "A", "Influence": 7}]}])
def test_truthy_noniterable_legacy_failure_is_not_hidden_by_opt_in(conn, raw) -> None:
    seed(conn, [{"event": "MissionCompleted", **raw}])
    with pytest.raises(TypeError):
        contribution.load(conn, RULES, power=POWER, faction="A", squad=(), period="today", now=NOW, local=UTC)
    with pytest.raises(TypeError):
        acquire(conn, "A")
    assert acquire(conn)["mission_facts"]["coverage"]["completed_events"] == 1


def test_opt_out_never_allocates_collector_and_opt_in_scans_events_only_once(conn, monkeypatch) -> None:
    seed(conn, [mission(effect(f"Faction {index}", influence())) for index in range(12)])
    seen: list[str] = []
    conn.set_trace_callback(seen.append)
    acquire(conn)
    conn.set_trace_callback(None)
    scans = [
        query
        for query in seen
        if query.startswith("SELECT event_id, event, timestamp, payload")
        and " FROM journal_events WHERE timestamp >=" in query
    ]
    assert len(scans) == 1
    assert len([query for query in seen if query.startswith("SELECT system_address, name FROM systems")]) == 1

    def forbidden():
        pytest.fail("the legacy load must not allocate the new collector")

    monkeypatch.setattr(contribution, "_MissionFacts", forbidden)
    contribution.load(conn, RULES, power=POWER, faction=None, squad=(), period="today", now=NOW, local=UTC)
