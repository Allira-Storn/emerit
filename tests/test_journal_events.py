# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
import json

from emerit.journal.events import JournalContext, build_row, redact, should_retain
from tests.conftest import sample_events


def test_retention_rules() -> None:
    by_event = {}
    for event in sample_events():
        by_event.setdefault(event["event"], []).append(event)
    assert should_retain(by_event["Fileheader"][0])
    assert not should_retain(by_event["Music"][0])
    assert should_retain(by_event["Scan"][0])
    assert not should_retain({"event": "Scan", "BodyName": "x"})
    assert should_retain({"event": "Scan", "BodyName": "x", "Landable": True, "PlanetClass": "Rocky body"})
    assert not should_retain({"event": "Scan", "BodyName": "x", "Landable": False})
    assert should_retain({"event": "FSSBodySignals", "BodyName": "x", "Signals": []})
    res, carrier, stronghold = by_event["FSSSignalDiscovered"]
    assert should_retain(res) and not should_retain(carrier) and should_retain(stronghold)
    assert should_retain(by_event["PowerplayMerits"][0]) and should_retain(by_event["MarketSell"][0])


def test_loadgame_is_redacted() -> None:
    load_game = next(e for e in sample_events() if e["event"] == "LoadGame")
    cleaned = redact(load_game)
    assert "Commander" not in cleaned and "FID" not in cleaned and "Credits" not in cleaned
    assert cleaned["Ship"] == "Type11"
    assert redact({"event": "Docked", "StationName": "x"}) == {"event": "Docked", "StationName": "x"}


def test_build_row_uses_context_for_events_without_position() -> None:
    context = JournalContext()
    events = sample_events()
    context.update(events[2])  # Location Test Alpha
    row = build_row(events[1], 2, 10, context)  # LoadGame
    assert row.system_address == 1001 and row.star_system == "Test Alpha"
    assert "Commander" not in json.loads(row.payload)
    context.update(events[4])  # FSDJump Test Beta
    sale = build_row(next(e for e in events if e["event"] == "MarketSell"), 14, 900, context)
    assert sale.system_address == 1002 and sale.market_id == 555 and sale.event == "MarketSell"
    restored = JournalContext.from_meta(context.to_meta())
    assert restored.system_address == 1002 and restored.star_system == "Test Beta"


def test_community_goal_player_fields_are_redacted() -> None:
    event = {
        "event": "CommunityGoal",
        "CurrentGoals": [
            {
                "CGID": 1,
                "Title": "t",
                "MarketName": "m",
                "PlayerContribution": 9,
                "PlayerPercentileBand": 10,
                "PlayerInTopRank": False,
            }
        ],
    }
    cleaned = redact(event)
    assert cleaned["CurrentGoals"] == [{"CGID": 1, "Title": "t", "MarketName": "m"}]
    assert should_retain(event)
