# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Current cargo has one owner and never inherits a previous sortie's mining evidence."""

from __future__ import annotations

from copy import deepcopy
from datetime import timedelta
from typing import Any

import pytest

from emerit import i18n
from emerit.app import present
from emerit.app.live import LiveTracker
from emerit.config import Settings
from tests.test_ground_access import live_session
from tests.test_here_screen import _candidate
from tests.test_rhino import RULES, START, _at, _ev, _full_ship_loop

NOW = START + timedelta(hours=3)


def current_live(**fields: Any) -> dict[str, Any]:
    live = live_session(open=True)
    live.update(cargo_count=144, hold={"iridium": 144}, hold_known=True)
    live["vehicle"].update(
        launched_at=live["session"]["started_at"],
        session_started_at=live["session"]["started_at"],
        ejected={"iridium": 2},
    )
    live.update(fields)
    return live


def session_row(live: dict[str, Any], candidate: dict[str, Any] | None = None) -> present.HereTask:
    return next(
        row
        for row in present._live_tasks(live, RULES, candidate or {}, frozenset(), live["system_address"])
        if row.kind == "session"
    )


@pytest.mark.parametrize("vehicle", ["mev_rhino", "testbuggy"])
def test_a_new_sortie_before_any_harvest_does_not_inherit_the_closed_session(settings: Settings, vehicle: str) -> None:
    events, _full, docked = _full_ship_loop()
    tracker = LiveTracker(settings, RULES, clock=lambda: START + timedelta(hours=3))
    tracker.feed_events([event for event in events if event["timestamp"] <= _at(docked)])
    historical = tracker.snapshot(NOW)["session"]
    assert historical["ejected"] and not historical["open"]
    tracker.feed_events([_ev(docked + 60, "LaunchSRV", SRVType=vehicle, ID=99, PlayerControlled=True)])
    state = tracker.snapshot(NOW)
    assert state["session"] == historical
    current = state["vehicle"]
    assert current["vehicle"] == vehicle and current["count"] == 0
    assert current["rigs"] is None and current["hold_full_at"] is None
    assert current["ejected"] == {} and current["session_started_at"] is None
    assert "38 t larguées pendant cette session" in session_row(state).detail
    if vehicle == "testbuggy":
        assert present.rhino_phrase(current) is None
    if vehicle == "mev_rhino":
        tracker.feed_events([_ev(docked + 70, "MiningRefined", Type="iridium")])
        first = tracker.snapshot(NOW)
        assert first["session"]["open"] and first["session"]["tons"] == 1
        assert first["session"]["started_at"] == _at(docked + 60)
        assert first["vehicle"]["session_started_at"] == first["session"]["started_at"]
        assert first["vehicle"]["ejected"] == {}
        # The already-full ship legitimately makes the first harvest mark this new session as full.
        assert first["vehicle"]["hold_full_at"] == _at(docked + 70)
        assert first["vehicle"]["hold_full_at"] != historical["hold_full_at"]


def test_actual_current_losses_are_owned_by_the_hold_then_return_to_the_closed_session(settings: Settings) -> None:
    events, _full, docked = _full_ship_loop()
    tracker = LiveTracker(settings, RULES, clock=lambda: START + timedelta(hours=3))
    tracker.feed_events([event for event in events if event["timestamp"] < _at(docked)])
    state = tracker.snapshot(NOW)
    guide = {"candidate": _candidate(evidence={"cargo_capacity": 202})}
    hold = present.here_banner(guide, state, RULES)["hold"]
    assert "Rhino 0/72 t" in hold["text"] and "38 t larguées" in hold["text"]
    row = session_row(state, guide["candidate"])
    assert "240 t" in row.detail and "larguées" not in row.detail and "Rhino 0/72 t" not in row.detail
    tracker.feed_events([event for event in events if event["timestamp"] == _at(docked)])
    returned = tracker.snapshot(NOW)
    assert returned["vehicle"] is None
    assert "38 t larguées pendant cette session" in session_row(returned).detail
    assert "larguées" not in present.here_banner(guide, returned, RULES)["hold"]["text"]


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("guide_kind", ["evaluated", "unevaluated", "no_guide"])
@pytest.mark.parametrize("inventory", ["known", "unknown", "unknown_contents", "known_contents_without_total"])
def test_current_cargo_and_losses_have_one_visible_owner_even_without_a_ship_inventory(
    language: str, guide_kind: str, inventory: str
) -> None:
    i18n.install(language)
    try:
        live = current_live()
        if inventory == "known_contents_without_total":
            live["cargo_count"] = None
        elif inventory != "known":
            live.update(hold=None, hold_known=False, cargo_count=None if inventory == "unknown" else 144)
        guide = {
            "evaluated": {"candidate": _candidate(evidence={"cargo_capacity": 214})},
            "unevaluated": {},
            "no_guide": None,
        }[guide_kind]
        before = deepcopy(live)
        banner = present.here_banner(guide, live, RULES)
        hold = banner["hold"]
        assert hold is not None and "Rhino 12/72 t" in hold["text"]
        loss_word = "2 t larguées" if language == "fr" else "2 t jettisoned"
        assert loss_word in hold["text"]
        row = session_row(live, (guide or {}).get("candidate"))
        assert "Rhino 12/72 t" not in row.detail and loss_word not in row.detail
        assert "36 t en" in row.detail if language == "fr" else "36 t in" in row.detail
        assert row.actions and row.actions[0].body_name == live["session"]["body_name"]
        assert live == before
        if inventory == "unknown":
            assert hold["used"] is None and hold["capacity"] is None
            assert "inconnue" in hold["text"] if language == "fr" else "unknown" in hold["text"]
    finally:
        i18n.install("fr")


@pytest.mark.parametrize(
    "change",
    ["closed", "missing_proof", "other_session", "no_vehicle_capacity", "other_launch", "other_vehicle", "other_ore"],
)
@pytest.mark.parametrize("language", ["fr", "en"])
def test_historical_or_unproven_losses_stay_with_their_session(change: str, language: str) -> None:
    i18n.install(language)
    try:
        live = current_live()
        if change == "closed":
            live["session"]["open"] = False
        elif change == "missing_proof":
            live["vehicle"].pop("session_started_at")
        elif change == "other_session":
            live["vehicle"]["session_started_at"] = "2026-10-08T11:00:00Z"
        elif change == "no_vehicle_capacity":
            live["vehicle"]["capacity"] = None
        elif change == "other_launch":
            live["vehicle"]["launched_at"] = "2026-10-08T11:00:00Z"
        elif change == "other_vehicle":
            live["vehicle"]["vehicle"] = "testbuggy"
        else:
            live["vehicle"]["ejected"] = {"platinum": 2}
        losses = "2 t larguées pendant cette session" if language == "fr" else "2 t jettisoned during this session"
        assert losses in session_row(live).detail
        assert "Rhino 12/72 t" not in session_row(live).detail
    finally:
        i18n.install("fr")


@pytest.mark.parametrize("guide", [None, {}])
def test_the_loss_owner_follows_the_actual_banner_visibility(guide: dict[str, Any] | None) -> None:
    live = current_live(star_system=None)
    banner = present.here_banner(guide, live, RULES)
    row = next(task for task in present.here_tasks(guide, live, RULES) if task.kind == "session")
    if guide is None:
        assert banner is None
        assert "2 t larguées pendant cette session" in row.detail
    else:
        assert banner["hold"] is not None and "2 t larguées" in banner["hold"]["text"]
        assert "larguées" not in row.detail


@pytest.mark.parametrize("capacity", [None, 0, -1, 72.0, True, False])
@pytest.mark.parametrize("room", [0, 10])
def test_rhino_advice_requires_the_mining_capacity_proved_by_the_sortie(capacity: Any, room: int) -> None:
    assert present.rhino_phrase({"capacity": capacity, "count": 72, "room": room, "rigs": 2, "rig_tons": 12}) is None
