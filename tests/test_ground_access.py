# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Local ground access preserves the observed session and range identities without side effects."""

from __future__ import annotations

import copy
from dataclasses import FrozenInstanceError, replace
from typing import Any

import pytest

from emerit.app import present
from emerit.journal.status import SurfaceStatus
from emerit.rules import load_rules

RULES = load_rules()
ADDRESS = 6101
SYSTEM = "Synthetic Survey Sector AA-A a1-1"
BODY = SYSTEM + " A 1 a"
OTHER_BODY = SYSTEM + " B 2"
STAMP = "2026-10-08T10:00:00Z"
RHINO = next(iter(RULES.rhino.vehicles))
BODY_UNCERTAIN = "Au sol indisponible : corps incertain"
SYSTEM_UNKNOWN = "Au sol indisponible : système inconnu"


def live_session(**session_fields: Any) -> dict[str, Any]:
    """A closed Rhino session remains visible during a newer sortie on another body."""
    return {
        "system_address": ADDRESS,
        "star_system": SYSTEM,
        "vehicle": {"vehicle": RHINO, "body": OTHER_BODY, "capacity": 72, "count": 12},
        "visit": {},
        "session": {
            "vehicle": RHINO,
            "body_name": BODY,
            "started_at": STAMP,
            "open": False,
            "duration_s": 600,
            "tons": 36,
            "tons_per_hour": 216.0,
            "refined": {"iridium": 36},
            "ejected": {"iridium": 2},
            **session_fields,
        },
    }


def sortie(**fields: Any) -> dict[str, Any]:
    return {"vehicle": RHINO, "system_address": ADDRESS, "body": BODY, "launched_at": STAMP, **fields}


def position(**fields: Any) -> SurfaceStatus:
    return replace(SurfaceStatus(STAMP, BODY, 12.0, -23.0, 0.0, 80.0, 1_000_000.0, "srv"), **fields)


def rig_access(**fields: Any) -> present.GroundAccess | None:
    args = {
        "snapshot": live_session(),
        "sortie": sortie(),
        "status": position(),
        "shown_address": ADDRESS,
        "system_name": SYSTEM,
        "rules": RULES,
    }
    args.update(fields)
    return present.rig_ground_access(**args)


@pytest.mark.parametrize("opened", [True, False])
def test_a_session_keeps_its_own_body_when_a_newer_sortie_is_elsewhere(opened: bool) -> None:
    live = live_session(open=opened)
    original = copy.deepcopy(live)
    access = present.session_ground_access(live, RULES)
    assert access == present.GroundAccess(present.GroundTaskAction(ADDRESS, SYSTEM, BODY))
    assert live == original
    assert access.action is not None
    descriptor = access.action.describe()
    assert descriptor["system_address"] == ADDRESS and descriptor["body_name"] == BODY
    assert descriptor["context"] == BODY and BODY in descriptor["tip"]
    assert descriptor["action"] == "open_ground" and "step" not in descriptor
    live["system_address"] = 9999
    live["session"]["body_name"] = OTHER_BODY
    assert access.action.system_address == ADDRESS and access.action.body_name == BODY
    with pytest.raises(FrozenInstanceError):
        access.reason = "changed"
    with pytest.raises(FrozenInstanceError):
        access.action.body_name = OTHER_BODY


@pytest.mark.parametrize("vehicle", [None, "", "test_scarab", "test_scorpion"])
def test_other_sessions_do_not_gain_a_ground_access_from_the_active_rhino(vehicle: str | None) -> None:
    assert present.session_ground_access(live_session(vehicle=vehicle), RULES) is None
    assert rig_access(sortie=sortie(vehicle=vehicle)) is None


def test_vehicle_membership_comes_from_rules_in_both_factories() -> None:
    rules = replace(RULES, rhino=replace(RULES.rhino, vehicles={"synthetic_miner": 17}))
    assert present.session_ground_access(live_session(), rules) is None
    assert rig_access(rules=rules) is None
    assert present.session_ground_access(live_session(vehicle="SYNTHETIC_MINER"), rules).action is not None
    assert rig_access(sortie=sortie(vehicle="SYNTHETIC_MINER"), rules=rules).action is not None


@pytest.mark.parametrize("address", [None, "invalid", "", 0, -4, True, ADDRESS + 0.5])
def test_an_invalid_address_has_no_fallback_to_a_name_or_other_live_fields(address: Any) -> None:
    live = live_session()
    live["system_address"] = address
    live["vehicle"]["system_address"] = ADDRESS
    assert present.session_ground_access(live, RULES) == present.GroundAccess(None, SYSTEM_UNKNOWN)
    assert rig_access(sortie=sortie(system_address=address)) == present.GroundAccess(None, SYSTEM_UNKNOWN)


@pytest.mark.parametrize("body", [None, "", "  ", 8])
def test_an_incomplete_session_does_not_borrow_the_new_sorties_body(body: Any) -> None:
    assert present.session_ground_access(live_session(body_name=body), RULES) == present.GroundAccess(
        None, BODY_UNCERTAIN
    )


def test_unknown_system_takes_precedence_when_both_identities_are_missing() -> None:
    live = live_session(body_name=None)
    live["system_address"] = None
    assert present.session_ground_access(live, RULES) == present.GroundAccess(None, SYSTEM_UNKNOWN)
    assert rig_access(snapshot=None, status=None) == present.GroundAccess(None, SYSTEM_UNKNOWN)


def test_no_observation_produces_no_ground_access() -> None:
    assert present.session_ground_access(None, RULES) is None
    assert present.session_ground_access({}, RULES) is None
    assert rig_access(sortie=None) is None


def test_range_access_captures_the_position_not_the_hud_target_or_session_body() -> None:
    live = live_session(body_name=OTHER_BODY)
    active = sortie()
    status = position(destination="Foreign target", destination_body=98, destination_system=9900)
    original = copy.deepcopy((live, active, status))
    access = rig_access(snapshot=live, sortie=active, status=status)
    assert access == present.GroundAccess(present.GroundTaskAction(ADDRESS, SYSTEM, BODY))
    assert (live, active, status) == original
    live["system_address"] = 9900
    active["body"] = OTHER_BODY
    assert access.action.system_address == ADDRESS and access.action.body_name == BODY


@pytest.mark.parametrize("place", ["snapshot", "sortie", "shown_address"])
@pytest.mark.parametrize("address", [None, 9900, True, ADDRESS + 0.5])
def test_range_requires_the_sheet_snapshot_and_sortie_to_agree(place: str, address: Any) -> None:
    changes: dict[str, Any] = {place: address}
    if place == "snapshot":
        changes[place] = {**live_session(), "system_address": address}
    elif place == "sortie":
        changes[place] = sortie(system_address=address)
    assert rig_access(**changes) == present.GroundAccess(None, SYSTEM_UNKNOWN)


@pytest.mark.parametrize(
    "status",
    [None, position(body=None), position(body=" "), position(body=OTHER_BODY), position(vehicle="ship")],
)
def test_missing_or_contradictory_position_never_guesses_a_body(status: SurfaceStatus | None) -> None:
    assert rig_access(status=status) == present.GroundAccess(None, BODY_UNCERTAIN)


@pytest.mark.parametrize("body", [None, ""])
def test_a_known_position_remains_usable_when_the_sortie_has_no_body(body: str | None) -> None:
    assert rig_access(sortie=sortie(body=body)).action.body_name == BODY


@pytest.mark.parametrize("at", ["2026-01-01T00:00:00Z", ""])
def test_age_and_missing_geometry_do_not_prevent_reading_known_recovered_rigs(at: str) -> None:
    live = live_session()
    live["vehicle"].update(rigs=0, rigs_recovered=True)
    access = rig_access(snapshot=live, status=position(at=at, latitude=None, longitude=None, radius=None))
    assert access == present.GroundAccess(present.GroundTaskAction(ADDRESS, SYSTEM, BODY))


def test_numeric_text_addresses_are_normalized_without_changing_the_complete_names() -> None:
    live = live_session()
    live["system_address"] = str(ADDRESS)
    expected = present.GroundAccess(present.GroundTaskAction(ADDRESS, SYSTEM, BODY))
    assert present.session_ground_access(live, RULES) == expected
    assert rig_access(snapshot=live, sortie=sortie(system_address=str(ADDRESS))) == expected


def test_the_session_row_keeps_its_existing_content_rank_and_count(monkeypatch: pytest.MonkeyPatch) -> None:
    live = live_session()
    tasks = present._live_tasks(live, RULES, {}, frozenset(), ADDRESS)
    current = next(task for task in tasks if task.kind == "session")
    assert current.actions == (present.GroundTaskAction(ADDRESS, SYSTEM, BODY),) and not current.notice
    with monkeypatch.context() as patch:
        patch.setattr(present, "session_ground_access", lambda *_args: None)
        previous = present._live_tasks(live, RULES, {}, frozenset(), ADDRESS)
    assert [replace(task, actions=(), notice="") for task in tasks] == previous
    assert current.label == "Session de minage" and current.state == present.INFO and current.group == "done"
    assert "36 t" in current.detail and "216 t/h" in current.detail and "2 t larguées" in current.detail
    new_groups = present.here_todo(tasks, [])["groups"]
    old_groups = present.here_todo(previous, [])["groups"]
    assert [(group["key"], group["count"]) for group in new_groups] == [
        (group["key"], group["count"]) for group in old_groups
    ]
    row = next(row for group in new_groups for row in group["tasks"] if row["kind"] == "session")
    assert row["links"] == [current.actions[0].describe()] and "notice" not in row


def test_the_incomplete_session_exports_one_visible_notice_and_no_link() -> None:
    tasks = present._live_tasks(live_session(body_name=None), RULES, {}, frozenset(), ADDRESS)
    rows = [row for group in present.here_todo(tasks, [])["groups"] for row in group["tasks"]]
    session = next(row for row in rows if row["kind"] == "session")
    assert session["notice"] == BODY_UNCERTAIN and "links" not in session
    assert all("notice" not in row for row in rows if row["kind"] != "session")


def test_folding_keeps_notices_once_without_changing_which_task_wins() -> None:
    best = present.HereTask("First", present.TODO, "First detail", "todo", "prospect", 1)
    other = present.HereTask("Other", present.TODO, "Other detail", "todo", "prospect", 8, notice=BODY_UNCERTAIN)
    folded = present._fold([best, other, replace(other, rank=9)])
    assert len(folded) == 1 and folded[0].label == best.label and folded[0].rank == best.rank
    assert folded[0].notice == BODY_UNCERTAIN


def test_translated_reasons_do_not_change_identity_or_action_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def translated(message: str) -> str:
        seen.append(message)
        return "Translated: " + message

    monkeypatch.setattr(present, "tr", translated)
    expected = present.GroundAccess(present.GroundTaskAction(ADDRESS, SYSTEM, BODY))
    assert present.session_ground_access(live_session(), RULES) == expected
    assert rig_access() == expected
    assert present.session_ground_access(live_session(body_name=None), RULES).reason == "Translated: " + BODY_UNCERTAIN
    assert rig_access(shown_address=None).reason == "Translated: " + SYSTEM_UNKNOWN
    assert seen == [BODY_UNCERTAIN, SYSTEM_UNKNOWN]
