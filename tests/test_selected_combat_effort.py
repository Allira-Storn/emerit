# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Whole-trip effort uses native ownership and a post-guide snapshot control."""

from __future__ import annotations

import sys
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from emerit import activity_scenario_present, activity_scenarios, combat, sheet, ship_activity_estimates
from emerit.app import engine as engine_module
from emerit.app import local_activities, present
from emerit.app.engine import AppEngine
from emerit.collector import prepare_database
from emerit.config import Settings
from emerit.journal.events import RETENTION_SIGNATURE
from emerit.storage import db, repo
from tests.test_fleet import add, outfit
from tests.test_selected_combat_rewards import ADDRESS, POWER, native_history

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)
BASE = NOW - timedelta(minutes=30)


def raw_event(second, kind, **values):
    return kind, {"event": kind, "timestamp": (BASE + timedelta(seconds=second)).isoformat(), **values}


def raw_history():
    """Twenty-five raw records, ordered before their single native insertion."""
    events = native_history()
    events.extend(
        [
            raw_event(112, "Docked", StationName="Synthetic departure", MarketID=812112),
            raw_event(115, "Undocked", StationName="Synthetic departure", MarketID=812112),
            raw_event(235, "Docked", StationName="Synthetic arrival", MarketID=812235),
        ]
    )
    return sorted(events, key=lambda item: datetime.fromisoformat(item[1]["timestamp"]))


@pytest.fixture
def native_engine(tmp_path, monkeypatch):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

    for name, module in tuple(sys.modules.items()):
        if name.startswith("emerit.") and getattr(module, "datetime", None) is datetime:
            monkeypatch.setattr(module, "datetime", Frozen)
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.isoformat())
    engines = []

    def create(events=None):
        root = tmp_path / f"profile-{len(engines)}"
        journals = root / "synthetic-journals"
        journals.mkdir(parents=True)
        settings = Settings(
            journal_dir=journals,
            data_dir=root / "synthetic-data",
            power=POWER,
            reference_system="Synthetic CZ site",
            offline_mode=True,
            eddn_enabled=False,
            jobs_enabled=False,
            update_check=False,
            journal_backfill=False,
        )
        prepare_database(settings)
        conn = db.connect(settings.db_path)
        try:
            rows = add(conn, raw_history() if events is None else events, file="Journal.effort.synthetic.log")
            conn.execute("BEGIN IMMEDIATE")
            repo.upsert_system(conn, ADDRESS, "Synthetic CZ site", 0, 0, 0, NOW.isoformat())
            conn.execute(
                "UPDATE systems SET controlling_power=?,powerplay_state='Unoccupied' WHERE system_address=?",
                (POWER, ADDRESS),
            )
            repo.set_meta(conn, "retention_signature", RETENTION_SIGNATURE)
            repo.set_chosen_activities(conn, frozenset({"sell_mined_resources"}))
            conn.commit()
        finally:
            conn.close()
        owner = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
        engines.append(owner)
        owner.live.feed_rows(rows)
        owner._on_fleet_committed(rows)
        owner._job_role_context()
        return owner

    yield create
    for owner in engines:
        owner.stop()
        assert not any(owner.settings.journal_dir.iterdir())
        conn = db.connect(owner.settings.db_path)
        try:
            assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
        finally:
            conn.close()


def receive(owner):
    guide = owner.guide(ADDRESS, "Synthetic CZ site", allow_enrichment=False)
    facts = next(item for item in guide["local_activities"] if item["activity_key"] == "powerplay_cz")
    evaluation = next(item for item in guide["local_activity_evaluations"] if item["activity_key"] == "powerplay_cz")
    return guide, facts, evaluation


def test_native_trip_is_distinct_from_the_existing_notification_cohort(native_engine):
    _, facts, evaluation = receive(native_engine())
    effort = facts["selected_effort_reference"]
    reward = evaluation["automatic"]["reward_reference"]
    assert effort == evaluation["automatic"]["effort_reference"]
    assert effort["status"] == "received" and effort["coverage"]["complete"] is True
    assert effort["elapsed_seconds"] == 120 and effort["in_zone_seconds"] == 60
    assert effort["started_at"] == (BASE + timedelta(seconds=115)).isoformat().replace("+00:00", "Z")
    assert effort["ended_at"] == (BASE + timedelta(seconds=235)).isoformat().replace("+00:00", "Z")
    assert [item["seconds"] for item in effort["zone_intervals"]] == [30, 30]
    assert reward["reward_events_per_hour"] == 60 and reward["duration"]["zero_reward_count"] == 1
    assert facts["historical_reference"]["value"] == 1560 and facts["current_estimate"]["value"] is None
    assert evaluation["automatic"]["merits_per_hour"] is None
    assert not {"merits_per_hour", "reward_events_per_hour", "kills_per_hour"}.intersection(effort)
    assert effort["search_interdiction"] is effort["unique_victims"] is None
    assert effort["context"]["scope"] == "received_zone_passages"
    assert effort["context"]["outside_zones"] == "unknown"
    assert [item["passage_id"] for item in effort["context"]["passages"]] == reward["passage_ids"]
    assert all(item["system_address"] == ADDRESS and item["power"] == POWER for item in effort["context"]["passages"])


def test_a_configuration_restored_after_the_zones_does_not_erase_its_change(native_engine):
    events = raw_history() + [
        raw_event(195, "Loadout", **outfit(2, damage=99)),
        raw_event(205, "Loadout", **outfit(2, damage=24)),
    ]
    _, facts, evaluation = receive(native_engine(sorted(events, key=lambda item: item[1]["timestamp"])))
    effort = facts["selected_effort_reference"]
    assert effort["elapsed_seconds"] is None
    assert "effort_configuration_changed_or_unknown" in effort["coverage"]["reason_codes"]
    assert evaluation["automatic"]["reward_reference"]["reward_events_per_hour"] == 60


def test_repeated_unchanged_loadout_is_evidence_not_a_configuration_change(native_engine):
    events = raw_history() + [raw_event(200, "Loadout", **outfit(2, damage=24))]
    _, facts, _ = receive(native_engine(sorted(events, key=lambda item: item[1]["timestamp"])))
    effort = facts["selected_effort_reference"]
    assert effort["elapsed_seconds"] == 120 and len(effort["profile_event_ids"]) == 2


def test_a_zone_started_before_departure_has_no_exhaustive_in_zone_duration(native_engine):
    events = raw_history()
    for kind, values in events:
        if kind == "SupercruiseDestinationDrop" and values["timestamp"] == (BASE + timedelta(seconds=120)).isoformat():
            values["timestamp"] = (BASE + timedelta(seconds=114)).isoformat()
    _, facts, evaluation = receive(native_engine(sorted(events, key=lambda item: item[1]["timestamp"])))
    effort = facts["selected_effort_reference"]
    assert effort["elapsed_seconds"] == 120 and effort["in_zone_seconds"] is None
    assert effort["status"] == "partial" and effort["coverage"]["complete"] is False
    assert evaluation["automatic"]["reward_reference"]["duration"]["seconds"] == 66


@pytest.mark.parametrize("changed_hold", [False, True])
def test_a_real_commit_after_the_guide_select_is_detected_only_after_release(native_engine, monkeypatch, changed_hold):
    owner = native_engine()
    original = combat.load
    observations = []

    def intercalate(reader, *args, **kwargs):
        assert reader.in_transaction is True
        count_before = reader.execute("SELECT count(*) FROM journal_events").fetchone()[0]
        version_inside = reader.execute("PRAGMA data_version").fetchone()[0]
        writer = db.connect(owner.settings.db_path)
        try:
            event = (
                raw_event(200, "Loadout", **outfit(2, capacity=112))
                if changed_hold
                else raw_event(200, "SupercruiseEntry")
            )
            add(writer, [event], file="Journal.intercalated.synthetic.log")
            assert writer.in_transaction is False
        finally:
            writer.close()
        count_after = reader.execute("SELECT count(*) FROM journal_events").fetchone()[0]
        observations.append(
            (
                id(reader),
                count_before,
                count_after,
                version_inside,
                reader.execute("PRAGMA data_version").fetchone()[0],
                reader.in_transaction,
            )
        )
        return original(reader, *args, **kwargs)

    monkeypatch.setattr(combat, "load", intercalate)
    if changed_hold:
        with pytest.raises(engine_module.RoleContextChanged):
            receive(owner)
        return
    _, facts, evaluation = receive(owner)
    assert len(observations) == 1 and observations[0][1:3] == (25, 25)
    assert observations[0][3] == observations[0][4] and observations[0][5] is True
    effort = facts["selected_effort_reference"]
    capture = effort["coverage"]["capture"]
    assert capture["before"] != capture["after"]
    assert effort["elapsed_seconds"] is None and "effort_source_changed" in effort["coverage"]["reason_codes"]
    assert evaluation["automatic"]["reward_reference"]["reward_events_per_hour"] == 60


@pytest.mark.parametrize("failure", ["outer_snapshot", "unavailable_token"])
def test_missing_capture_qualification_only_refuses_effort(native_engine, monkeypatch, failure):
    owner = native_engine()
    if failure == "outer_snapshot":
        original = owner._read

        def reader():
            conn = original()
            conn.execute("SAVEPOINT synthetic_outer_snapshot")
            conn.execute("SELECT event_id FROM journal_events LIMIT 1").fetchone()
            return conn

        monkeypatch.setattr(owner, "_read", reader)
    else:
        monkeypatch.setattr(engine_module, "_effort_read_token", lambda conn: None)
    _, facts, evaluation = receive(owner)
    assert facts["selected_effort_reference"]["elapsed_seconds"] is None
    assert "effort_capture_unknown" in facts["selected_effort_reference"]["coverage"]["reason_codes"]
    assert evaluation["automatic"]["reward_reference"]["reward_events_per_hour"] == 60


def test_chosen_hull_cannot_borrow_another_hulls_trip(native_engine):
    owner = native_engine()
    guide, _, _ = receive(owner)
    other = next(item["key"] for item in guide["fleet"]["ships"] if item["ship_id"] == 1)
    owner.select_estimate_ship(other)
    _, facts, evaluation = receive(owner)
    assert facts["selected_effort_reference"]["elapsed_seconds"] is None
    assert evaluation["automatic"]["reward_reference"]["reward_events_per_hour"] == 120


@pytest.mark.parametrize("reason", ["scenario_context_changed", "reader_failed"])
def test_stale_current_fields_are_retired_without_changing_the_received_source(native_engine, reason):
    _, facts, evaluation = receive(native_engine())
    facts = {**facts, "automatic": evaluation["automatic"]}
    historical = local_activities.historical_references([facts], reason=reason)[0]
    assert "selected_effort_reference" not in historical and "effort_reference" not in historical["automatic"]
    assert facts["selected_effort_reference"]["elapsed_seconds"] == 120


def test_real_system_sheet_ram_path_retires_effort_before_presenting(native_engine, monkeypatch):
    from emerit.app.system_sheet import SystemSheet

    guide, facts, evaluation = receive(native_engine())
    memory = activity_scenarios.ScenarioMemory()
    memory.invalidate(("received-context",))
    captured = []

    def activities(*args, **kwargs):
        captured.extend(kwargs["evaluations"])
        return sheet.Section("Synthetic activities", key="activities")

    monkeypatch.setattr(present, "activities_section", activities)
    monkeypatch.setattr(present, "here_facets", lambda *args, **kwargs: {"todo": None})
    monkeypatch.setattr(present, "facet_html", lambda *args, **kwargs: "synthetic document")
    panel = SimpleNamespace(
        main=SimpleNamespace(_market_strict_verification_required=False),
        _scenario_synthesis=sheet.Document("Synthetic", "", [], []),
        _local_activity_evaluations=[evaluation],
        _scenario_memory=memory,
        _scenario_live_context=lambda: ("changed-context",),
        _current_rare_activity_display=lambda: None,
        _local_activity_data=guide["local_activities"],
        _guide_candidate={},
        _documents={},
        _local_consignes_projection=None,
        _show_facet=lambda *args: None,
    )
    SystemSheet._render_scenarios(panel)
    assert captured[0]["automatic"]["stale"] is True
    assert "effort_reference" not in captured[0]["automatic"]
    assert facts["selected_effort_reference"]["elapsed_seconds"] == 120


def test_a_late_selection_change_keeps_the_existing_guide_admission_guard(native_engine, monkeypatch):
    owner = native_engine()
    original = engine_module.views.guide_view

    def change(*args, **kwargs):
        result = original(*args, **kwargs)
        owner.select_estimate_ship(("unknown", "owner", 99, "continuity"))
        return result

    monkeypatch.setattr(engine_module.views, "guide_view", change)
    with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged):
        receive(owner)


def test_pure_effort_without_a_received_capture_cannot_certify_a_trip(native_engine):
    guide, facts, _ = receive(native_engine())
    selected = deepcopy(guide["fleet"]["selected"])
    effort = combat.selected_effort_reference(facts["detail_data"], selected, system_address=ADDRESS, power=POWER)
    assert effort["elapsed_seconds"] is None and effort["coverage"]["complete"] is False


@pytest.mark.parametrize("invalid", ["boolean_ship", "empty_owner", "boolean_loadout", "unknown_signature"])
def test_pure_admission_requires_typed_native_identity_and_a_known_signature(native_engine, invalid):
    guide, facts, _ = receive(native_engine())
    selected = deepcopy(guide["fleet"]["selected"])
    if invalid == "unknown_signature":
        selected["weapon_profile"]["signature"] = None
    elif invalid == "boolean_loadout":
        selected["admissible_loadout_ids"] = (True,)
    else:
        key = list(selected["selection_key"])
        key[2 if invalid == "boolean_ship" else 1] = True if invalid == "boolean_ship" else ""
        selected["selection_key"] = key
    reference = combat.selected_effort_reference(
        facts["detail_data"],
        selected,
        system_address=ADDRESS,
        power=POWER,
        capture=facts["selected_effort_reference"]["coverage"]["capture"],
    )
    if invalid == "unknown_signature":
        assert reference["elapsed_seconds"] is None
        assert "effort_configuration_unknown" in reference["coverage"]["reason_codes"]
    else:
        assert reference is None


def test_received_configuration_refusal_has_its_own_visible_reason(native_engine):
    events = raw_history() + [
        raw_event(195, "Loadout", **outfit(2, damage=99)),
        raw_event(205, "Loadout", **outfit(2, damage=24)),
    ]
    _, _, evaluation = receive(native_engine(sorted(events, key=lambda item: item[1]["timestamp"])))
    text = "\n".join(
        str(value) for section in activity_scenario_present.details([evaluation]) for _, value in section.blocks
    )
    assert "Une même configuration n'est pas établie sur toute la sortie." in text
    assert "Identité, configuration, bornes ou couverture de lecture insuffisantes" not in text


def test_reprojection_of_received_ram_retires_old_effort_on_absent_selection_or_reader_failure(native_engine):
    guide, facts, evaluation = receive(native_engine())
    assert facts["selected_effort_reference"]["elapsed_seconds"] == 120
    for failure in ("selection_unavailable", "reader_failed"):
        received, ships = deepcopy(facts), deepcopy(guide["fleet"])
        if failure == "reader_failed":
            received["reason_codes"] = [*received.get("reason_codes", []), "reader_failed"]
        else:
            ships["selected"]["status"] = "unavailable"
        native, automatic = ship_activity_estimates.with_selected_effort(
            [received],
            [evaluation],
            ships,
            system_address=ADDRESS,
            power=POWER,
            capture=facts["selected_effort_reference"]["coverage"]["capture"],
        )
        assert "selected_effort_reference" not in native[0]
        assert "effort_reference" not in automatic[0]["automatic"]
        assert received["selected_effort_reference"]["elapsed_seconds"] == 120
    assert evaluation["automatic"]["effort_reference"]["elapsed_seconds"] == 120
