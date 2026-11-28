# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Planetary acquisition support survives the owner-to-Here presentation path."""

from __future__ import annotations

import copy
import json
import sqlite3
import sys
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from emerit import candidates, collector, sheet, trials
from emerit.app import present
from emerit.config import Settings
from emerit.rules import MINING_ACTIVITY, load_rules
from emerit.storage import repo
from tests.conftest import write_journal
from tests.test_candidates import _ago, _market, _ring, _station, _system

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)
STAMP = "2026-09-14T20:00:00Z"
TARGET, SUPPORT, MARKET, BODY_ID = 9102, 9101, 91021, 4
TARGET_NAME, SUPPORT_NAME, BODY_NAME = "Cible", "Appui", "Appui 2 a"
RULES = load_rules()
METHODS = frozenset({"planetary"})
ACTIVITIES = frozenset({MINING_ACTIVITY})


class FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)


@pytest.fixture(autouse=True)
def frozen_clocks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fix owner clocks before the synthetic Settings/database fixtures run."""
    for name, module in tuple(sys.modules.items()):
        if name == "emerit" or name.startswith("emerit."):
            if getattr(module, "datetime", None) is datetime:
                monkeypatch.setattr(module, "datetime", FrozenDateTime)
    monkeypatch.setattr(repo, "now_iso", lambda: STAMP)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")


def setup_world(conn: sqlite3.Connection, settings: Settings, *, support_body: bool = True) -> None:
    """Populate owner facts; no injected Candidate or derived-table write."""
    _system(conn, TARGET, TARGET_NAME, None, "Unoccupied", x=0.0)
    _system(conn, SUPPORT, SUPPORT_NAME, settings.power, "Fortified", x=17.0)
    if support_body:
        repo.upsert_body(
            conn,
            SUPPORT,
            SUPPORT_NAME,
            BODY_ID,
            BODY_NAME,
            "Rocky body",
            "rocky",
            True,
            850.0,
            0.31,
            _ago(4),
            "journal",
        )
        repo.upsert_body_mining_locations(conn, SUPPORT, SUPPORT_NAME, BODY_ID, BODY_NAME, 3, _ago(3), "journal")
    _station(conn, MARKET, TARGET, "Cible Landing", "L")
    _market(conn, MARKET, "bastnasite", 90000, 3000, 2)


def evaluate(conn: sqlite3.Connection, settings: Settings, **kwargs: Any) -> candidates.Candidate:
    return candidates.evaluate_one(
        conn,
        TARGET,
        TARGET_NAME,
        settings,
        RULES,
        now=NOW,
        methods=kwargs.pop("methods", METHODS),
        activities=kwargs.pop("activities", ACTIVITIES),
        **kwargs,
    )


def document(conn: sqlite3.Connection, selected: candidates.Candidate, settings: Settings) -> dict[str, Any]:
    return json.loads(json.dumps(sheet.build(conn, selected, NOW, settings=settings, rules=RULES)))


def live_target() -> dict[str, Any]:
    return {"system_address": TARGET, "star_system": TARGET_NAME, "visit": {}, "session": None}


def ground_actions(tasks: Any) -> list[dict[str, Any]]:
    return [action.describe() for task in tasks for action in task.actions]


@pytest.fixture
def world(conn: sqlite3.Connection, settings: Settings) -> tuple[sqlite3.Connection, Settings]:
    setup_world(conn, settings)
    return conn, settings


def test_real_owner_support_body_reaches_routine_here_live_and_serialized_action(world) -> None:
    conn, settings = world
    selected = evaluate(conn, settings)
    data = document(conn, selected, settings)
    row = data["candidate"]
    source = row["evidence"]["acquisition_source"]
    options = row["evidence"]["alternatives"]
    assert selected.pp_activity == "acquisition" and selected.status != "exclu"
    assert source["address"] == SUPPORT and source["name"] == SUPPORT_NAME and source["distance_ly"] == 17.0
    assert selected.landable_bodies == 0 and selected.needs_enrichment
    assert not repo.landable_bodies(conn, TARGET) and len(repo.landable_bodies(conn, SUPPORT)) == 1
    assert (
        selected.best_method == "planetary"
        and selected.site_kind == "body"
        and selected.mining_methods == ["planetary"]
    )
    assert len(options) == 1 and options[0]["usable"] is True
    best = options[0]
    assert (best["commodity"], best["station"], best["method"]) == (
        selected.best_commodity,
        selected.best_station,
        selected.best_method,
    )
    assert best["body"] == sheet.ground_task_body(row) == row["evidence"]["bodies"][0]
    assert best["body"]["name"] == BODY_NAME and best["body"]["body_id"] == BODY_ID
    before = copy.deepcopy(data)
    assert any(key == "ground" for key, _text in sheet.routine_items(data, RULES))
    assert present.site_known(row) and not present.rings_known(row)
    for tasks in (
        present.here_tasks(data, None, RULES),
        present.here_tasks(data, live_target(), RULES),
        present._live_tasks(live_target(), RULES, row, ACTIVITIES, TARGET),
    ):
        (action,) = ground_actions(tasks)
        assert action["action"] == "open_ground" and action["system_address"] == SUPPORT
        assert action["system_name"] == SUPPORT_NAME and action["body_name"] == BODY_NAME
        todo = json.loads(json.dumps(present.here_todo(tasks, [], row)))
        assert [link for group in todo["groups"] for task in group["tasks"] for link in task.get("links", [])] == [
            action
        ]
    assert data == before and json.loads(json.dumps(selected.as_row())) == row


@pytest.mark.parametrize(
    "change",
    [
        "source_missing",
        "source_not_mapping",
        "source_address_missing",
        "source_address_bool",
        "source_address_zero",
        "source_address_float",
        "source_address_target",
        "source_name_blank",
        "other_effect",
        "other_method",
        "other_site",
        "method_not_evaluated",
        "body_missing",
        "body_not_in_evidence",
        "best_unusable",
        "usable_numeric",
        "other_best_station",
        "other_best_commodity",
        "best_body_differs",
        "first_body_differs",
        "body_name_blank",
        "body_id_missing",
        "body_id_bool",
        "body_id_negative",
    ],
)
def test_serialized_guard_rejects_unproven_support_without_mutating_owner(world, change: str) -> None:
    conn, settings = world
    original = evaluate(conn, settings).as_row()
    row = copy.deepcopy(original)
    evidence = row["evidence"]
    source = evidence["acquisition_source"]
    best = evidence["alternatives"][0]
    if change == "source_missing":
        del evidence["acquisition_source"]
    elif change == "source_not_mapping":
        evidence["acquisition_source"] = "Appui"
    elif change.startswith("source_address_"):
        source["address"] = {"missing": None, "bool": True, "zero": 0, "float": float(SUPPORT), "target": TARGET}[
            change.removeprefix("source_address_")
        ]
    elif change == "source_name_blank":
        source["name"] = " "
    elif change == "other_effect":
        row["pp_activity"] = "reinforcement"
    elif change == "other_method":
        row["best_method"] = "laser"
    elif change == "other_site":
        row["site_kind"] = "ring"
    elif change == "method_not_evaluated":
        row["mining_methods"] = ["laser"]
    elif change == "body_missing":
        best["body"] = {}
    elif change == "body_not_in_evidence":
        evidence["bodies"] = []
    elif change == "best_unusable":
        best["usable"] = False
    elif change == "usable_numeric":
        best["usable"] = 1
    elif change == "other_best_station":
        row["best_station"] = "Other buyer"
    elif change == "other_best_commodity":
        row["best_commodity"] = "platinum"
    elif change == "best_body_differs":
        best["body"] = {**best["body"], "name": "Appui 3"}
    elif change.startswith("body_name_") or change.startswith("body_id_"):
        body = dict(best["body"])
        if change == "body_name_blank":
            body["name"] = " "
        else:
            body["body_id"] = {"body_id_missing": None, "body_id_bool": True, "body_id_negative": -1}[change]
        best["body"] = body
        evidence["bodies"] = [body]
    else:
        other = {**best, "station": "Other buyer", "body": {**best["body"], "name": "Appui 3"}}
        evidence["alternatives"].insert(0, other)
    assert not present.site_known(row)
    assert original == evaluate(conn, settings).as_row()


def test_other_best_activity_does_not_erase_site_knowledge(world) -> None:
    conn, settings = world
    row = evaluate(conn, settings).as_row()
    row["best_activity"] = "bounty_hunting"
    assert present.site_known(row)


@pytest.mark.parametrize("case", ["no_support_body", "method_disabled", "activity_disabled", "unusable_buyer"])
def test_owner_refusals_do_not_create_a_ground_order(conn, settings, case: str) -> None:
    setup_world(conn, settings, support_body=case != "no_support_body")
    kwargs = {}
    if case == "method_disabled":
        kwargs["methods"] = frozenset({"laser"})
    elif case == "activity_disabled":
        kwargs["activities"] = frozenset({"bounty_hunting"})
    elif case == "unusable_buyer":
        _station(conn, MARKET, TARGET, "Cible Landing", "S")
    selected = evaluate(conn, settings, **kwargs)
    data = document(conn, selected, settings)
    for live in (None, live_target()):
        assert not ground_actions(present.here_tasks(data, live, RULES))
    if case != "activity_disabled":
        assert not present.site_known(data["candidate"])


def test_target_body_and_ring_paths_keep_their_existing_site_knowledge(world) -> None:
    conn, settings = world
    repo.upsert_body(conn, TARGET, TARGET_NAME, 8, "Cible 1", "Icy body", "icy", True, 400, 0.1, _ago(1), "journal")
    target_body = evaluate(conn, settings).as_row()
    assert target_body["landable_bodies"] == 1 and present.site_known(target_body)
    _ring(conn, SUPPORT, SUPPORT_NAME, 7, "Appui 4", [("Appui 4 A Ring", "eRingClass_Metalic")])
    _market(conn, MARKET, "platinum", 60000, 3000, 2)
    ring = evaluate(conn, settings, methods=frozenset({"laser"})).as_row()
    assert ring["best_method"] == "laser" and present.rings_known(ring) and present.site_known(ring)


def test_noted_support_ore_keeps_site_knowledge_without_repeating_the_ground_task(world) -> None:
    conn, settings = world
    repo.save_ground_spot(
        conn, None, SUPPORT, BODY_NAME, 1, None, None, '[{"commodity":"bastnasite"}]', None, None, STAMP
    )
    data = document(conn, evaluate(conn, settings), settings)
    row = data["candidate"]
    assert "bastnasite" in sheet.ground_task_body(row)["noted"] and present.site_known(row)
    assert sheet.ground_task(row) is None
    for live in (None, live_target()):
        assert not ground_actions(present.here_tasks(data, live, RULES))


def test_refined_support_ore_uses_real_journal_derivation_and_keeps_site_knowledge(world) -> None:
    conn, settings = world
    settings = replace(settings, offline_mode=True, eddn_enabled=False, jobs_enabled=False, update_check=False)
    events = [
        {
            "timestamp": "2026-09-14T19:20:00Z",
            "event": "LoadGame",
            "Commander": "Synthetic",
            "FID": "F1",
            "Ship": "LakonMiner",
            "ShipID": 23,
            "Credits": 1,
            "Loan": 0,
        },
        {
            "timestamp": "2026-09-14T19:20:01Z",
            "event": "Location",
            "StarSystem": SUPPORT_NAME,
            "SystemAddress": SUPPORT,
            "StarPos": [17.0, 0, 0],
            "Docked": False,
            "ControllingPower": settings.power,
            "Powers": [settings.power],
            "PowerplayState": "Fortified",
        },
        {
            "timestamp": "2026-09-14T19:21:00Z",
            "event": "SupercruiseExit",
            "StarSystem": SUPPORT_NAME,
            "SystemAddress": SUPPORT,
            "Body": BODY_NAME,
            "BodyID": BODY_ID,
            "BodyType": "Planet",
        },
        {
            "timestamp": "2026-09-14T19:22:00Z",
            "event": "LaunchSRV",
            "SRVType": "mev_rhino",
            "ID": 28,
            "PlayerControlled": True,
        },
        {"timestamp": "2026-09-14T19:23:00Z", "event": "MiningRefined", "Type": "$bastnasite_name;"},
        {"timestamp": "2026-09-14T19:24:00Z", "event": "DockSRV", "SRVType": "mev_rhino", "ID": 28},
        {"timestamp": "2026-09-14T19:24:01Z", "event": "Shutdown"},
    ]
    write_journal(settings.journal_dir, "Journal.synthetic-planetary.log", events)
    assert collector.run_backfill(settings) == 0
    trials.rebuild(conn, settings, RULES)
    data = document(conn, evaluate(conn, settings), settings)
    row = data["candidate"]
    assert sheet.ground_task_body(row)["refined"]["bastnasite"] == 1 and present.site_known(row)
    assert sheet.ground_task(row) is None
    for live in (None, live_target()):
        assert not ground_actions(present.here_tasks(data, live, RULES))


def test_real_headquarters_exclusion_keeps_the_routine_excluded(world) -> None:
    conn, settings = world
    headquarters = RULES.headquarters[settings.power]
    _system(conn, TARGET, headquarters, None, "Unoccupied", x=0.0)
    selected = evaluate(conn, settings)
    data = document(conn, selected, settings)
    assert selected.status == "exclu"
    assert not sheet.routine_items(data, RULES)
    assert not ground_actions(present.here_tasks(data, None, RULES))
    # Evaluation retains a usable support even for this excluded headquarters.
    # Only the new support branch refuses it; the old local paths stay intact.
    row = data["candidate"]
    assert row["evidence"]["acquisition_source"]["address"] == SUPPORT
    assert row["evidence"]["alternatives"][0]["usable"] is True
    assert not present.site_known(row)
    assert not ground_actions(present.here_tasks(data, live_target(), RULES))
    assert not ground_actions(present._live_tasks(live_target(), RULES, row, ACTIVITIES, TARGET))
