# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Independent native refusals for whole-trip attribution and SQLite capture."""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime, timedelta

import pytest

from emerit import combat
from emerit.app import engine as engine_module
from emerit.storage import db
from tests.test_fleet import add, outfit
from tests.test_selected_combat_effort import BASE, raw_event, raw_history, receive
from tests.test_selected_combat_effort import native_engine as native_engine


def _write_evidence(tmp_path, **facts):
    (tmp_path / "independent_evidence.json").write_text(
        json.dumps(facts, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )


def _ordered(events):
    return sorted(events, key=lambda item: datetime.fromisoformat(item[1]["timestamp"]))


def test_commit_inside_the_real_snapshot_cannot_certify_effort(native_engine, monkeypatch, tmp_path):
    owner = native_engine()
    _, before, before_evaluation = receive(owner)
    assert before["selected_effort_reference"]["elapsed_seconds"] == 120
    real_token, real_load = engine_module._effort_read_token, combat.load
    tokens, snapshots = [], []

    def token(conn):
        value = real_token(conn)
        tokens.append({"connection": id(conn), "in_transaction": conn.in_transaction, "value": value})
        return value

    def load(conn, *args, **kwargs):
        assert conn.in_transaction is True
        count_before = conn.execute("SELECT count(*) FROM journal_events").fetchone()[0]
        version_before = conn.execute("PRAGMA data_version").fetchone()[0]
        writer = db.connect(owner.settings.db_path)
        try:
            rows = add(
                writer,
                [raw_event(200, "SupercruiseEntry")],
                file="Journal.independent-commit.synthetic.log",
            )
            assert writer.in_transaction is False
            committed_count = writer.execute("SELECT count(*) FROM journal_events").fetchone()[0]
        finally:
            writer.close()
        snapshots.append(
            {
                "connection": id(conn),
                "in_transaction": conn.in_transaction,
                "before_count": count_before,
                "after_count": conn.execute("SELECT count(*) FROM journal_events").fetchone()[0],
                "before_version": version_before,
                "after_version": conn.execute("PRAGMA data_version").fetchone()[0],
                "committed_count": committed_count,
                "committed_timestamp": rows[0].timestamp,
            }
        )
        return real_load(conn, *args, **kwargs)

    monkeypatch.setattr(engine_module, "_effort_read_token", token)
    monkeypatch.setattr(combat, "load", load)
    _, facts, evaluation = receive(owner)
    effort = facts["selected_effort_reference"]
    _write_evidence(tmp_path, tokens=tokens, snapshots=snapshots, effort=effort, automatic=evaluation["automatic"])
    assert len(tokens) == 2 and len(snapshots) == 1
    assert {item["connection"] for item in tokens} == {snapshots[0]["connection"]}
    assert [item["in_transaction"] for item in tokens] == [False, False]
    assert tokens[0]["value"] != tokens[1]["value"]
    assert snapshots[0]["before_count"] == snapshots[0]["after_count"] == 25
    assert snapshots[0]["committed_count"] == 26
    assert snapshots[0]["before_version"] == snapshots[0]["after_version"]
    assert effort["elapsed_seconds"] is None and effort["coverage"]["complete"] is False
    assert "effort_source_changed" in effort["coverage"]["reason_codes"]
    assert evaluation["automatic"]["reward_reference"] == before_evaluation["automatic"]["reward_reference"]


def test_non_weapon_change_and_restoration_outside_zones_refuse_the_trip(native_engine, tmp_path):
    changed = outfit(2, damage=24)
    next(module for module in changed["Modules"] if module["Slot"] == "Slot01")["Item"] = "int_hyperdrive_size4_class3"
    events = raw_history() + [
        raw_event(195, "Loadout", **changed),
        raw_event(205, "Loadout", **outfit(2, damage=24)),
    ]
    guide, facts, evaluation = receive(native_engine(_ordered(events)))
    selected = guide["fleet"]["selected"]
    effort = facts["selected_effort_reference"]
    trip = next(item for item in facts["detail_data"]["cycles"] if item["duration_seconds"] == 120)
    _write_evidence(tmp_path, selected=selected, effort=effort, evidence=trip["effort_evidence"])
    assert selected["weapon_profile"]["total_nominal_dps"] == 24
    assert len(trip["effort_evidence"]["signatures"]) == 2
    assert effort["elapsed_seconds"] is None
    assert "effort_configuration_changed_or_unknown" in effort["coverage"]["reason_codes"]
    assert evaluation["automatic"]["reward_reference"]["reward_events_per_hour"] == 60
    assert evaluation["automatic"]["merits_per_hour"] is None


def test_a_new_owner_with_the_same_hull_and_equipment_cannot_borrow_the_trip(native_engine, tmp_path):
    owner = native_engine()
    previous, _, previous_evaluation = receive(owner)
    old = deepcopy(previous["fleet"]["selected"])
    conn = db.connect(owner.settings.db_path)
    try:
        rows = add(
            conn,
            [
                raw_event(195, "LoadGame", ShipID=2, Ship="anaconda", GameMode="Solo"),
                raw_event(196, "GameModeChange", GameMode="MainGame"),
                raw_event(205, "Loadout", **outfit(2, damage=24)),
            ],
            fid="F_SYNTHETIC_INDEPENDENT_OWNER",
            file="Journal.independent-owner.synthetic.log",
        )
    finally:
        conn.close()
    owner.live.feed_rows(rows)
    owner._on_fleet_committed(rows)
    owner._job_role_context()
    guide, facts, evaluation = receive(owner)
    selected = guide["fleet"]["selected"]
    effort = facts.get("selected_effort_reference")
    _write_evidence(tmp_path, previous=old, selected=selected, effort=effort, automatic=evaluation["automatic"])
    assert old["status"] == selected["status"] == "received"
    assert old["selection_key"][0] == selected["selection_key"][0]
    assert old["selection_key"][1] != selected["selection_key"][1]
    assert old["selection_key"][2] == selected["selection_key"][2] == 2
    assert old["weapon_profile"]["signature"] == selected["weapon_profile"]["signature"]
    assert not set(old["admissible_loadout_ids"]).intersection(selected["admissible_loadout_ids"])
    assert effort is None or effort["elapsed_seconds"] is None
    assert evaluation["automatic"].get("reward_reference") is None
    assert previous_evaluation["automatic"]["reward_reference"]["reward_events_per_hour"] == 60


def test_a_zone_crossing_departure_does_not_become_an_exhaustive_total(native_engine, tmp_path):
    events = raw_history()
    start = (BASE + timedelta(seconds=120)).isoformat()
    for kind, values in events:
        if kind == "SupercruiseDestinationDrop" and values["timestamp"] == start:
            values["timestamp"] = (BASE + timedelta(seconds=114)).isoformat()
    _, facts, evaluation = receive(native_engine(_ordered(events)))
    effort = facts["selected_effort_reference"]
    reward = evaluation["automatic"]["reward_reference"]
    _write_evidence(tmp_path, effort=effort, reward_reference=reward)
    assert effort["elapsed_seconds"] == 120 and effort["in_zone_seconds"] is None
    assert effort["status"] == "partial" and effort["coverage"]["complete"] is False
    assert "effort_zone_interval_incomplete" in effort["coverage"]["reason_codes"]
    assert [item["seconds"] for item in effort["zone_intervals"]] == [36, 30]
    assert effort["zone_intervals"][0]["started_at"] < effort["started_at"]
    assert reward["duration"]["seconds"] == 66 and reward["duration"]["complete_count"] == 2
    assert reward["duration"]["zero_reward_count"] == 1
    assert reward["reward_events_per_hour"] == pytest.approx(3600 / 66)
    assert evaluation["automatic"]["merits_per_hour"] is None


def test_raw_unknown_configuration_never_certifies_a_selected_trip(native_engine, tmp_path):
    events = raw_history()
    exact = (BASE + timedelta(seconds=110)).isoformat()
    changed = 0
    for kind, values in events:
        if kind == "Loadout" and values["timestamp"] == exact:
            next(module for module in values["Modules"] if module["Slot"] == "LargeHardpoint1").pop("Engineering")
            changed += 1
    assert changed == 1
    guide, facts, evaluation = receive(native_engine(events))
    selected = guide["fleet"]["selected"]
    profile = selected["weapon_profile"]
    effort = facts.get("selected_effort_reference")
    _write_evidence(tmp_path, selected=selected, effort=effort, automatic=evaluation["automatic"])
    assert selected["status"] == "received" and profile["signature"] is None
    assert profile["coverage_complete"] is False and profile["unknown_weapon_slots"]
    assert evaluation["automatic"].get("reward_reference") is None
    assert effort is None or (effort["elapsed_seconds"] is None and effort["coverage"]["complete"] is False)
