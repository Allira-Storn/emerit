# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""A current ship inventory must not contain transfers from cargo already sold (D254)."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from emerit import i18n, markets
from emerit.app import markets_view, present
from emerit.app.live import LiveTracker
from emerit.config import Settings
from emerit.journal.cargo import parse_cargo_snapshot
from emerit.rules import load_rules

BASE = datetime(2026, 10, 7, 10, tzinfo=UTC)
NOW = BASE + timedelta(hours=1)
RULES = load_rules()


def event(second: int, name: str, **fields: Any) -> dict[str, Any]:
    return {"timestamp": (BASE + timedelta(seconds=second)).strftime("%Y-%m-%dT%H:%M:%SZ"), "event": name, **fields}


def cargo(second: int, count: int, *, vessel: str = "Ship", inventory: bool = True) -> dict[str, Any]:
    fields: dict[str, Any] = {"Vessel": vessel, "Count": count}
    if inventory:
        fields["Inventory"] = [{"Name": "iridium", "Count": count, "Stolen": 0}] if count else []
    return event(second, "Cargo", **fields)


def transfer(second: int, count: int, direction: str = "toship") -> dict[str, Any]:
    return event(second, "CargoTransfer", Transfers=[{"Type": "iridium", "Count": count, "Direction": direction}])


def file_snapshot(settings: Settings, snapshot: dict[str, Any]) -> None:
    (settings.journal_dir / "Cargo.json").write_text(json.dumps(snapshot), encoding="utf-8")


def tracker(settings: Settings) -> LiveTracker:
    return LiveTracker(settings, RULES, clock=lambda: NOW)


def history() -> list[dict[str, Any]]:
    events = [
        event(0, "Loadout", Ship="lakonminer", ShipID=1, CargoCapacity=214, Modules=[]),
        event(1, "Location", StarSystem="Synthetic", SystemAddress=1, Docked=False),
        cargo(2, 0),
    ]
    for index in range(10):
        start = 10 + index * 20
        events += [
            event(start, "LaunchSRV", SRVType="mev_rhino"),
            transfer(start + 1, 72),
            transfer(start + 2, 72),
            event(start + 3, "DockSRV"),
            cargo(start + 4, 144),
            event(start + 5, "Docked", StarSystem="Synthetic", MarketID=1, StationName="Synthetic dock"),
            event(
                start + 6,
                "MarketSell",
                MarketID=1,
                Type="iridium",
                Count=144,
                SellPrice=1000,
                TotalSale=144000,
                AvgPricePaid=0,
            ),
            cargo(start + 7, 0, inventory=False),
            event(start + 8, "Undocked", MarketID=1),
        ]
    return events + [
        event(220, "LaunchSRV", SRVType="mev_rhino"),
        transfer(221, 72),
        transfer(222, 72),
        transfer(223, 41),
        cargo(224, 19, vessel="SRV"),
    ]


def test_warm_replay_does_not_add_ten_previously_sold_cargoes(settings: Settings, conn: sqlite3.Connection) -> None:
    events = history()
    file_snapshot(settings, events[-1])
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "INSERT INTO journal_files(file_id, file_name, first_seen_at) VALUES(1, 'synthetic.log', ?)",
        (events[0]["timestamp"],),
    )
    for index, item in enumerate(events, 1):
        conn.execute(
            "INSERT INTO journal_events(file_id, line_no, byte_offset, timestamp, event, payload, ingested_at)"
            " VALUES(1, ?, 0, ?, ?, ?, ?)",
            (index, item["timestamp"], item["event"], json.dumps(item), item["timestamp"]),
        )
    conn.commit()
    live = tracker(settings)
    assert live.seed_from_database(conn) == len(events)
    state = live.snapshot(NOW)
    assert state["hold"] == {"iridium": 185}  # Previously 1,625: ten sold holds of 144 plus the current 185.
    assert state["hold_known"] is True
    assert state["cargo_count"] == state["vehicle"]["ship_count"] == 185
    assert state["vehicle"]["count"] == 19 and state["vehicle"]["room"] == 10
    lines = markets.board([], [], now=NOW, max_age_hours=720, required_pad="L", hold=state["hold"])
    shown = markets_view.table(lines, None, side="sell", ores=True, means={}, now=NOW, max_age_hours=720)
    assert shown["rows"][0]["cells"][shown["columns"].index(markets_view.HOLD)][0] == "185 t"


def test_current_ship_file_already_includes_older_transfers(settings: Settings) -> None:
    file_snapshot(settings, cargo(300, 185))
    live = tracker(settings)
    live.feed_events(history())
    state = live.snapshot(NOW)
    assert state["hold"] == {"iridium": 185} and state["cargo_count"] == 185
    live.feed_events([transfer(301, 5)])
    assert live.snapshot(NOW)["hold"] == {"iridium": 190}
    # Cargo.json still contains the same 185 t; another batch must not reset the later movement.
    live.feed_events([transfer(302, 4, "tosrv")])
    assert live.snapshot(NOW)["hold"] == {"iridium": 186}


def test_journal_inventory_and_transfers_in_the_same_second_keep_their_order(settings: Settings) -> None:
    live = tracker(settings)
    live.feed_events(
        [cargo(1, 20), event(1, "LaunchSRV", SRVType="mev_rhino"), transfer(1, 12), transfer(1, 2, "tosrv")]
    )
    assert live.snapshot(NOW)["hold"] == {"iridium": 30}
    file_snapshot(settings, cargo(0, 999))  # An older file cannot undo these journal events.
    live.feed_events([cargo(2, 5, vessel="SRV")])
    assert live.snapshot(NOW)["hold"] == {"iridium": 30}


def test_snapshot_reread_does_not_undo_same_second_deltas(settings: Settings) -> None:
    file_snapshot(settings, cargo(1, 20))
    live = tracker(settings)
    live.feed_events([event(2, "LaunchSRV", SRVType="mev_rhino"), transfer(2, 12), transfer(2, 2, "tosrv")])
    live.feed_events([cargo(2, 5, vessel="SRV")])
    assert live.snapshot(NOW)["hold"] == {"iridium": 30}


def test_a_movement_at_the_file_timestamp_is_uncertain_until_an_ordered_cargo(settings: Settings) -> None:
    file_snapshot(settings, cargo(1, 20))
    live = tracker(settings)
    live.feed_events([event(0, "LaunchSRV", SRVType="mev_rhino")])
    file_snapshot(settings, cargo(1, 0, vessel="SRV"))
    live.feed_events([transfer(1, 12)])
    state = live.snapshot(NOW)
    assert state["hold"] is None and state["hold_known"] is False and state["cargo_count"] is None
    live.feed_events([cargo(1, 32), transfer(1, 5)])
    state = live.snapshot(NOW)
    assert state["hold"] == {"iridium": 37} and state["cargo_count"] == 37


def test_an_ordered_cargo_anchor_permits_a_later_batch_in_the_same_second(settings: Settings) -> None:
    file_snapshot(settings, cargo(1, 20))
    live = tracker(settings)
    live.feed_events([cargo(1, 20), event(1, "LaunchSRV", SRVType="mev_rhino")])
    file_snapshot(settings, cargo(1, 0, vessel="SRV"))
    live.feed_events([transfer(1, 12)])
    state = live.snapshot(NOW)
    assert state["hold"] == {"iridium": 32} and state["cargo_count"] == 32


@pytest.mark.parametrize("bad", [{"timestamp": "not-a-date"}, {"timestamp": "2027-01-01T00:00:00Z"}])
def test_invalid_or_future_file_cannot_replace_a_known_inventory(settings: Settings, bad: dict[str, str]) -> None:
    live = tracker(settings)
    live.feed_events([cargo(1, 17)])
    file_snapshot(settings, {**cargo(2, 999), **bad})
    live.feed_events([event(3, "Music", MusicTrack="NoTrack")])
    assert live.snapshot(NOW)["hold"] == {"iridium": 17}


def test_unknown_ship_composition_is_not_invented_from_an_srv_transfer(settings: Settings) -> None:
    file_snapshot(settings, cargo(10, 19, vessel="SRV"))
    live = tracker(settings)
    live.feed_events([cargo(1, 100, inventory=False), event(2, "LaunchSRV", SRVType="mev_rhino"), transfer(3, 12)])
    assert live.snapshot(NOW)["hold"] is None
    assert live.snapshot(NOW)["hold_known"] is False
    assert live.snapshot(NOW)["cargo_count"] == 112
    live.feed_events(
        [event(4, "DockSRV"), cargo(5, 0, inventory=False), event(6, "LaunchSRV", SRVType="mev_rhino"), transfer(7, 3)]
    )
    assert live.snapshot(NOW)["hold"] == {"iridium": 3}


def test_ship_changes_refining_sales_purchases_collection_and_ejection_follow_the_baseline(settings: Settings) -> None:
    live = tracker(settings)
    live.feed_events(
        [
            event(0, "Loadout", Ship="lakonminer", ShipID=1, CargoCapacity=214, Modules=[]),
            cargo(1, 10),
            event(2, "MiningRefined", Type="iridium"),
            event(3, "MarketSell", Type="iridium", Count=4),
            event(4, "MarketBuy", Type="iridium", Count=8),
            event(5, "CollectCargo", Type="iridium"),
            event(6, "EjectCargo", Type="iridium", Count=2),
        ]
    )
    assert live.snapshot(NOW)["hold"] == {"iridium": 14}
    assert live.snapshot(NOW)["cargo_count"] == 14
    live.feed_events([event(7, "Loadout", Ship="python", ShipID=2, CargoCapacity=100, Modules=[])])
    assert live.snapshot(NOW)["hold"] is None and live.snapshot(NOW)["cargo_count"] is None


def test_srv_refining_ejection_and_collection_do_not_change_ship_contents(settings: Settings) -> None:
    live = tracker(settings)
    live.feed_events(
        [
            cargo(1, 14),
            event(2, "LaunchSRV", SRVType="mev_rhino"),
            cargo(3, 8, vessel="SRV"),
            event(4, "MiningRefined", Type="iridium"),
            event(5, "CollectCargo", Type="iridium"),
            event(6, "EjectCargo", Type="iridium", Count=2),
        ]
    )
    assert live.snapshot(NOW)["hold"] == {"iridium": 14}
    live.feed_events([event(7, "DockSRV")])
    assert live.snapshot(NOW)["hold"] is None  # Do not substitute lifetime SRV refining for its contents.
    file_snapshot(settings, cargo(8, 22))
    live.feed_events([cargo(8, 22, inventory=False)])
    assert live.snapshot(NOW)["hold"] == {"iridium": 22}


def test_refinery_cannot_put_a_tonne_into_a_full_ship(settings: Settings) -> None:
    live = tracker(settings)
    live.feed_events(
        [
            event(0, "Loadout", Ship="lakonminer", ShipID=1, CargoCapacity=214, Modules=[]),
            cargo(1, 214),
            event(2, "MiningRefined", Type="iridium"),
        ]
    )
    assert live.snapshot(NOW)["hold"] == {"iridium": 214}
    assert live.snapshot(NOW)["cargo_count"] == 214


def test_dated_reader_distinguishes_a_total_from_a_complete_inventory() -> None:
    assert parse_cargo_snapshot(cargo(1, 12, inventory=False)) is None
    empty = parse_cargo_snapshot(cargo(1, 0, inventory=False))
    assert empty is not None and empty.hold == {} and empty.count == 0
    assert parse_cargo_snapshot(cargo(1, 0, vessel="SRV")) is None


def test_inconsistent_file_inventory_cannot_replace_a_known_hold(settings: Settings) -> None:
    broken = {**cargo(2, 10), "Count": 0}
    assert parse_cargo_snapshot(broken) is None
    live = tracker(settings)
    live.feed_events([cargo(1, 17)])
    file_snapshot(settings, broken)
    live.feed_events([event(3, "Music", MusicTrack="NoTrack")])
    assert live.snapshot(NOW)["hold"] == {"iridium": 17} and live.snapshot(NOW)["cargo_count"] == 17


@pytest.mark.parametrize("total", [5, 20])
def test_unexplained_total_change_invalidates_composition_even_when_it_fits(settings: Settings, total: int) -> None:
    live = tracker(settings)
    live.feed_events([cargo(1, 10), cargo(2, total, inventory=False)])
    assert live.snapshot(NOW)["hold"] is None
    assert live.snapshot(NOW)["cargo_count"] == total


@pytest.mark.parametrize("broken", [1, "partial", {"Type": "iridium"}])
def test_partial_inventory_or_transfer_payloads_do_not_crash(settings: Settings, broken: Any) -> None:
    assert parse_cargo_snapshot({**cargo(1, 10), "Inventory": broken}) is None
    empty = parse_cargo_snapshot({**cargo(1, 0), "Inventory": broken})
    assert empty is not None and empty.hold == {}
    live = tracker(settings)
    live.feed_events(
        [cargo(1, 10), event(2, "LaunchSRV", SRVType="mev_rhino"), event(3, "CargoTransfer", Transfers=broken)]
    )
    assert live.snapshot(NOW)["hold"] == {"iridium": 10}


def test_an_explicit_empty_ship_is_known_even_though_legacy_hold_is_none(settings: Settings) -> None:
    live = tracker(settings)
    live.feed_events([cargo(1, 0, inventory=False)])
    assert live.snapshot(NOW)["hold"] is None and live.snapshot(NOW)["hold_known"] is True


@pytest.mark.parametrize("language", ["fr", "en"])
def test_unknown_contents_keep_the_total_without_inventing_limpets_or_a_sale(language: str) -> None:
    from tests.test_here_screen import _candidate

    i18n.install(language)
    try:
        guide = {
            "candidate": _candidate(evidence={"cargo_capacity": 214}),
            "sale_plan": {
                "items": [
                    {
                        "commodity": "iridium",
                        "tons": 1625,
                        "best": {"station": "Wrong old offer", "sellable": 1625, "merits": 999999},
                    }
                ],
                "stations": ["Wrong old offer"],
                "total_merits": 999999,
            },
        }
        # Also reject an old populated inventory explicitly marked unusable, during asynchronous view updates.
        live = {"hold_known": False, "hold": {"iridium": 1625}, "cargo_count": 173, "system_address": 42}
        hold = present.hold_state(guide, live)
        assert hold["hold"] == {} and hold["held"] == 0 and hold["drones"] is None
        phrase = present.hold_line(hold, guide["sale_plan"])
        expected = "173 t en soute · contenu inconnu" if language == "fr" else "173 t in hold · contents unknown"
        assert expected in phrase and "1625" not in phrase and "999" not in phrase
        assert "limpet" not in phrase and "drone" not in phrase
        banner = present.here_banner(guide, live, RULES)
        assert banner is not None and banner["hold"]["text"].startswith(expected)
        assert banner["hold"]["used"] == 173 and banner["hold"]["capacity"] == 214
        assert banner["sale"] is None
        assert "drones" not in banner["phrase"] and "limpets" not in banner["phrase"]
        document = present.synthesis(guide, live, RULES)
        assert document is not None
        section = next(section for section in document.sections if section.key == "hold")
        assert not any(kind == "table" for kind, _payload in section.blocks)
        assert expected in str(section.blocks)
        no_total = present.here_banner(guide, {**live, "cargo_count": None}, RULES)
        assert no_total is not None and no_total["hold"]["used"] is None
        assert "None" not in no_total["hold"]["text"]
    finally:
        i18n.install("fr")
