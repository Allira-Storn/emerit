# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Selected CZ reward references use native fleet and bounded combat evidence."""

from __future__ import annotations

import sys
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from emerit import activity_scenario_present, activity_scenarios, combat, fleet, sheet, ship_activity_estimates
from emerit.app import local_activities
from emerit.journal.events import RETENTION_SIGNATURE
from emerit.rules import load_rules
from emerit.storage import repo
from tests.test_combat_local_estimate import ADDRESS, POWER, ZONE, _row
from tests.test_fleet import add, outfit

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)
BASE = NOW - timedelta(minutes=30)


class FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch):
    for name, module in tuple(sys.modules.items()):
        if name.startswith("emerit.") and getattr(module, "datetime", None) is datetime:
            monkeypatch.setattr(module, "datetime", FrozenDateTime)
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.isoformat())


def native_history():
    """Raw journals only; native UI tests may lengthen names before insertion."""
    events = []

    def event(seconds, kind, **values):
        payload = _row(seconds, kind, **values)["payload"]
        payload["timestamp"] = (BASE + timedelta(seconds=seconds)).isoformat()
        events.append((kind, payload))

    event(0, "LoadGame", ShipID=1, Ship="anaconda", GameMode="Solo")
    event(1, "GameModeChange", GameMode="MainGame")
    event(2, "Loadout", **outfit(1, name="Earlier identical hull", damage=24))
    event(
        3,
        "Location",
        SystemAddress=ADDRESS,
        StarSystem="Synthetic CZ site",
        Powers=[POWER, "Li Yong-Rui"],
        PowerplayState="Unoccupied",
    )
    event(4, "Powerplay", Power=POWER, Merits=0)
    event(10, "WingJoin", Others=["Synthetic wing participant"])
    event(20, "SupercruiseDestinationDrop", Type=ZONE)
    event(25, "FactionKillBond", Reward=123)
    event(26, "PowerplayMerits", Power=POWER, MeritsGained=7, TotalMerits=7)
    event(50, "SupercruiseEntry")
    event(55, "WingLeave")
    event(60, "Loadout", **outfit(2, name="Selected hull", damage=55))
    event(70, "SupercruiseDestinationDrop", Type=ZONE)
    event(75, "FactionKillBond", Reward=123)
    event(76, "PowerplayMerits", Power=POWER, MeritsGained=13, TotalMerits=20)
    event(100, "SupercruiseEntry")
    event(110, "Loadout", **outfit(2, name="Selected hull", damage=24))
    event(120, "SupercruiseDestinationDrop", Type=ZONE)
    event(125, "FactionKillBond", Reward=123)
    event(150, "SupercruiseEntry")
    event(160, "SupercruiseDestinationDrop", Type=ZONE)
    event(190, "SupercruiseEntry")
    return events


def persist_native_history(conn, events=None):
    """Persist native rows with their normal fleet identity and retention proof."""
    rows = add(conn, native_history() if events is None else events, file="Journal.p3c.synthetic.01.log")
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, "retention_signature", RETENTION_SIGNATURE)
    conn.commit()
    return rows


def read_native(conn, *, rules=None, selection=None):
    rules = rules or load_rules()
    ships = fleet.load(conn, rules, NOW, selection)
    data = combat.load(conn, rules, start=BASE, end=NOW, now=NOW, power=POWER, system_address=ADDRESS)
    native = combat.local_estimate(data, system_address=ADDRESS, power=POWER)
    native.update(detail_data=data, power=POWER)
    projected = ship_activity_estimates.selected_references(
        [native], ships, rules, system_address=ADDRESS, power=POWER
    )[0]
    evaluations = local_activities.evaluations(
        [projected],
        rules,
        now=NOW,
        power=POWER,
        system_address=ADDRESS,
        current=data["context"],
        candidate={},
        fleet_snapshot=ships,
    )
    evaluation = next(item for item in evaluations if item["activity_key"] == "powerplay_cz")
    return ships, data, projected, evaluation


def test_native_exact_configuration_reward_reference_preserves_parent_merits(conn):
    rows = persist_native_history(conn)
    ships, data, projected, evaluation = read_native(conn)
    reference = evaluation["automatic"]["reward_reference"]
    assert len(rows) == 22 and len(ships["ships"]) == 2
    assert projected["historical_reference"]["value"] == 1560
    assert projected["current_estimate"]["value"] is None
    assert evaluation["automatic"]["merits_per_hour"] is None
    assert reference["native_group_index"] == 2
    assert reference["passage_ids"] == data["groups"][2]["passage_ids"] == [18, 21]
    assert reference["profile_event_ids"] == [17] and reference["reward_event_ids"] == [19]
    assert reference["loadout_ref"]["event_id"] == 17
    assert reference["reward_event_count"] == 1 and reference["reward_events_per_hour"] == 60
    assert reference["duration"]["seconds"] == 60 and reference["duration"]["zero_reward_count"] == 1
    assert reference["duration"]["complete_count"] == 2 and reference["duration"]["partial_count"] == 0
    assert reference["coverage"]["complete"] is True
    assert data["coverage"]["counter_reconciliation_complete"] is False
    assert reference["unique_victims"] is reference["kills_per_hour"] is None
    assert reference["effort"] == {
        "in_zone": "received",
        "search_interdiction": "unknown",
        "departure_docking": "unknown",
    }
    figure, source, _ = activity_scenario_present.summary(evaluation)
    assert figure == "Cadence de mérites inconnue" and "60/h" in source
    text = "\n".join(
        str(value) for section in activity_scenario_present.details([evaluation]) for _, value in section.blocks
    )
    assert "2 passages complets, dont 1 sans notification" in text
    assert "Temps de recherche : inconnu." in text
    assert conn.in_transaction is False


@pytest.mark.parametrize(
    "variant,rate,count,seconds", [("zero", 0, 0, 60), ("partial", None, 0, 0), ("mixed", 120, 1, 30)]
)
def test_zero_partial_and_complete_denominators_are_distinct(conn, variant, rate, count, seconds):
    events = native_history()
    if variant == "zero":
        events = [item for index, item in enumerate(events, 1) if index != 19]
    elif variant == "partial":
        events = events[:18]
    else:
        events = events[:-1]
    persist_native_history(conn, events)
    _, _, _, evaluation = read_native(conn)
    reference = evaluation["automatic"]["reward_reference"]
    assert reference["reward_events_per_hour"] == rate
    assert reference["reward_event_count"] == count
    assert reference["duration"]["seconds"] == seconds


@pytest.mark.parametrize("budget", ["max_counter_block_events", "max_association_links"])
def test_payment_limits_do_not_erase_received_reward_cadence(conn, budget):
    persist_native_history(conn)
    rules = load_rules()
    rules = replace(rules, combat=replace(rules.combat, **{budget: 1}))
    _, _, _, evaluation = read_native(conn, rules=rules)
    assert evaluation["automatic"]["reward_reference"]["reward_events_per_hour"] == 60


@pytest.mark.parametrize("gap", ["events", "payload", "retention"])
def test_actual_capture_gaps_keep_counts_but_withhold_rate(conn, gap):
    persist_native_history(conn)
    rules = load_rules()
    if gap == "retention":
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, "retention_signature", "synthetic-obsolete")
        conn.commit()
    else:
        field, limit = ("max_events", 18) if gap == "events" else ("max_payload_bytes", 64)
        rules = replace(rules, combat=replace(rules.combat, **{field: limit}))
    ships, data, _, _ = read_native(conn, rules=rules)
    reference = combat.selected_reward_reference(data, ships["selected"], system_address=ADDRESS, power=POWER)
    # A payload budget can remove the loadout/zone itself, which cannot become a zero.
    assert reference is None or (
        reference["coverage"]["complete"] is False and reference["reward_events_per_hour"] is None
    )


def test_identical_armament_on_another_hull_uses_its_own_native_proof(conn):
    persist_native_history(conn)
    ships, _, _, _ = read_native(conn)
    other = next(item["key"] for item in ships["ships"] if item["ship_id"] == 1)
    _, _, _, evaluation = read_native(conn, selection=other)
    reference = evaluation["automatic"]["reward_reference"]
    assert reference["native_group_index"] == 0 and reference["profile_event_ids"] == [3]
    assert reference["reward_events_per_hour"] == 120


@pytest.mark.parametrize("reason", ["scenario_context_changed", "reader_failed"])
def test_stale_references_remove_both_new_projection_paths(conn, reason):
    persist_native_history(conn)
    _, _, projected, evaluation = read_native(conn)
    projected["automatic"] = evaluation["automatic"]
    stale = local_activities.historical_references([projected], reason=reason)[0]
    assert "selected_reward_reference" not in stale and "reward_reference" not in stale["automatic"]
    assert projected["selected_reward_reference"] and evaluation["automatic"]["reward_reference"]


def test_stale_presenter_never_reuses_a_reward_reference(conn):
    persist_native_history(conn)
    _, _, _, evaluation = read_native(conn)
    evaluation["automatic"]["stale"] = True
    assert "60/h" not in " ".join(activity_scenario_present.summary(evaluation))
    text = "\n".join(
        str(value) for section in activity_scenario_present.details([evaluation]) for _, value in section.blocks
    )
    assert "Notifications : journaux" not in text


def test_unavailable_selection_and_new_configuration_do_not_borrow_cadence(conn):
    events = native_history()
    payload = {"event": "Loadout", "timestamp": (BASE + timedelta(seconds=200)).isoformat(), **outfit(2, damage=99)}
    persist_native_history(conn, events + [("Loadout", payload)])
    ships, data, _, evaluation = read_native(conn)
    assert "reward_reference" not in evaluation["automatic"]
    selected = deepcopy(ships["selected"])
    selected["status"] = "unavailable"
    assert combat.selected_reward_reference(data, selected, system_address=ADDRESS, power=POWER) is None


def test_multiple_native_rewards_are_notifications_not_unique_victims(conn):
    events = native_history()
    payload = {"event": "Bounty", "timestamp": (BASE + timedelta(seconds=126)).isoformat(), "TotalReward": 123}
    events.insert(19, ("Bounty", payload))
    persist_native_history(conn, events)
    _, _, _, evaluation = read_native(conn)
    reference = evaluation["automatic"]["reward_reference"]
    assert reference["reward_event_count"] == 2 and reference["reward_events_per_hour"] == 120
    assert reference["unique_victims"] is None


def test_invalid_payment_counter_alone_preserves_notification_coverage(conn):
    events = native_history()
    events.append(
        (
            "Powerplay",
            {
                "event": "Powerplay",
                "timestamp": (BASE + timedelta(seconds=200)).isoformat(),
                "Power": POWER,
                "Merits": False,
            },
        )
    )
    persist_native_history(conn, events)
    _, data, _, evaluation = read_native(conn)
    assert data["coverage"]["counter_invalid_count"] > 0
    reference = evaluation["automatic"]["reward_reference"]
    assert reference["coverage"]["complete"] is True and reference["reward_events_per_hour"] == 60


def test_native_continuity_reset_does_not_adopt_the_old_hulls_rewards(conn):
    events = native_history()
    events.extend(
        [
            ("ClearSavedGame", {"event": "ClearSavedGame", "timestamp": (BASE + timedelta(seconds=200)).isoformat()}),
            ("LoadGame", {"event": "LoadGame", "timestamp": (BASE + timedelta(seconds=201)).isoformat(), "ShipID": 2}),
            (
                "GameModeChange",
                {
                    "event": "GameModeChange",
                    "timestamp": (BASE + timedelta(seconds=202)).isoformat(),
                    "GameMode": "MainGame",
                },
            ),
            (
                "Loadout",
                {"event": "Loadout", "timestamp": (BASE + timedelta(seconds=203)).isoformat(), **outfit(2, damage=24)},
            ),
        ]
    )
    persist_native_history(conn, events)
    _, _, _, evaluation = read_native(conn)
    assert "reward_reference" not in evaluation["automatic"]


def test_real_sheet_ram_stale_path_removes_reward_projection(conn, monkeypatch):
    from emerit import rare_local
    from emerit.app import present
    from emerit.app.system_sheet import SystemSheet

    persist_native_history(conn)
    _, data, projected, evaluation = read_native(conn)
    rare = rare_local.load(
        conn, load_rules(), now=NOW, power=POWER, system_address=ADDRESS, current=data["context"], include_baskets=True
    )
    memory = activity_scenarios.ScenarioMemory()
    memory.invalidate(("synthetic-admitted-context",))
    captured = []

    def activities(*args, **kwargs):
        captured.extend(kwargs["evaluations"])
        return sheet.Section("Synthetic activities", key="activities")

    monkeypatch.setattr(present, "activities_section", activities)
    monkeypatch.setattr(present, "here_facets", lambda *args, **kwargs: {"todo": None})
    monkeypatch.setattr(present, "facet_html", lambda *args, **kwargs: "synthetic projected document")
    owner = SimpleNamespace(
        main=SimpleNamespace(_market_strict_verification_required=False),
        _scenario_synthesis=sheet.Document("Synthetic", "", [], []),
        _local_activity_evaluations=[evaluation],
        _scenario_memory=memory,
        _scenario_live_context=lambda: ("changed-context",),
        _current_rare_activity_display=lambda: None,
        _local_activity_data=[rare, projected],
        _guide_candidate={},
        _documents={},
        _local_consignes_projection=None,
        _show_facet=lambda *args: None,
    )
    SystemSheet._render_scenarios(owner)
    assert captured[0]["automatic"]["stale"] is True
    assert "reward_reference" not in captured[0]["automatic"]
    assert evaluation["automatic"]["reward_reference"]["reward_events_per_hour"] == 60
