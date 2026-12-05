# SPDX-License-Identifier: GPL-3.0-or-later
"""Locally dated squadron choices survive replay without reassigning old earnings."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest

from emerit import observations
from emerit.candidates import squadron_effects
from emerit.journal.tailer import JournalTailer
from emerit.rules import load_rules, plan_squadron_change
from emerit.storage import db, repo
from tests.conftest import write_journal
from tests.test_fleet_tailer import writer_for

RULES = load_rules()
ABSENT = datetime(2026, 9, 15, 12, 0, 0, 500000, UTC)
AFTER = datetime(2026, 9, 16, 12, tzinfo=UTC)
JOIN = "2026-09-15T13:00:00.500001+01:00"
OLD = "2026-09-13T12:00:00Z"
FACTION = "Synthetic Cooperative"


def event(kind, stamp, name="Synthetic Wings", identifier=32):
    return {"event": kind, "timestamp": stamp, "SquadronName": name, "SquadronID": identifier}


def operations(settings, record, source="journal"):
    return observations.ops_from_journal_event(
        record, source=source, gateway_at="2030-01-01T00:00:00Z", settings=settings, enforce_scope=False
    )


def configure(conn, settings):
    repo.apply_many(conn, operations(settings, event("JoinedSquadron", OLD)))
    plan = plan_squadron_change(
        repo.squadron_state(conn),
        {"principal": "powerplay_merits", "faction_advantage": "mining", "faction": FACTION},
        datetime(2026, 9, 14, tzinfo=UTC),
    )
    repo.apply_squadron_change(conn, plan)


@pytest.mark.parametrize(
    "name,identifier,same",
    [
        ("Synthetic Wings", 32, True),
        ("Renamed Wings", 32, True),
        ("Renamed Wings", "0032", True),
        ("Synthetic Wings", None, True),
        ("Synthetic Wings", 43, False),
        ("Other Wings", None, False),
    ],
)
def test_only_a_subsequent_native_join_reactivates_known_matching_perks(conn, settings, name, identifier, same):
    configure(conn, settings)
    assert "declared_absent_at" not in repo.squadron_state(conn)
    repo.declare_no_squadron(conn, ABSENT)
    absent = repo.squadron_state(conn)
    assert absent["declared_absent_at"] == "2026-09-15T12:00:00.500000Z"
    assert not any(absent[key] for key in repo.SQUADRON_META_KEYS)
    repo.declare_no_squadron(conn, AFTER)
    for ignored in (
        event("JoinedSquadron", OLD),  # replay
        event("JoinedSquadron", ABSENT.isoformat()),  # equal is not later
        event("SquadronStartup", ABSENT.isoformat()),
        event("LeftSquadron", ABSENT.isoformat()),
        event("SquadronStartup", AFTER.isoformat()),
        event("JoinedSquadron", JOIN, name=" "),
        event("JoinedSquadron", None),
        event("JoinedSquadron", "2026-09-18"),
    ):
        repo.apply_many(conn, operations(settings, ignored))
    repo.apply_many(conn, operations(settings, event("JoinedSquadron", JOIN), source="eddn"))
    assert repo.squadron_state(conn) == absent
    repo.apply_many(conn, operations(settings, event("JoinedSquadron", JOIN, name, identifier)))
    state = repo.squadron_state(conn)
    assert "declared_absent_at" not in state
    assert (state["name"], state["joined_at"]) == (name, "2026-09-15T12:00:00.500001Z")
    assert state["faction"] == (FACTION if same else "")
    for when, active in (("2026-09-14T12:00:00Z", True), (ABSENT, False), (JOIN, same), (AFTER, same)):
        assert RULES.merit_advantage(state, when, system_faction=FACTION) == pytest.approx(0.10 if active else 0)
        assert RULES.fragments_advantage(state, when, system_faction=FACTION) == pytest.approx(0.20 if active else 0)
    current = squadron_effects(state, RULES, system_faction=FACTION)
    assert (current.merits, current.fragments) == pytest.approx((0.10, 0.20) if same else (0, 0))
    # All three old journal kinds and the duplicate join are harmless to a new current setup.
    for ignored in (
        event("JoinedSquadron", JOIN, name, identifier),
        event("JoinedSquadron", OLD),
        event("SquadronStartup", OLD),
        event("LeftSquadron", OLD),
    ):
        repo.apply_many(conn, operations(settings, ignored))
    assert repo.squadron_state(conn) == state


def test_withdrawing_a_declaration_is_idempotent_and_does_not_restore_perks(conn, settings):
    configure(conn, settings)
    stale = plan_squadron_change(repo.squadron_state(conn), {"principal": "mapping"}, AFTER)
    repo.declare_no_squadron(conn, ABSENT)
    repo.apply_squadron_change(conn, stale)
    assert repo.squadron_state(conn)["principal"] == ""
    repo.clear_declared_squadron_absence(conn, AFTER)
    unknown = repo.squadron_state(conn)
    assert not unknown.get("declared_absent_at") and not unknown["name"]
    assert repo.get_meta(conn, repo.SQUADRON_PREVIOUS_META_KEY) is None
    repo.clear_declared_squadron_absence(conn, AFTER)
    repo.apply_many(conn, operations(settings, event("JoinedSquadron", JOIN)))
    assert repo.squadron_state(conn) == unknown
    repo.apply_squadron_change(conn, plan_squadron_change(unknown, {"faction": "New choice"}, AFTER))
    assert repo.squadron_state(conn)["faction"] == "New choice"
    assert RULES.merit_advantage(
        repo.squadron_state(conn), "2026-09-14T12:00:00Z", system_faction=FACTION
    ) == pytest.approx(0.10)
    assert RULES.merit_advantage(repo.squadron_state(conn), AFTER, system_faction=FACTION) == 0


def test_window_changes_membership_without_a_power_or_changes_to_other_profile_choices(conn, settings, monkeypatch):
    from dataclasses import replace

    from emerit.app.engine import AppEngine

    configure(conn, settings)
    repo.set_mining_methods(conn, {"laser"})
    repo.set_meta(conn, "ui:journal_dir", "synthetic journal folder")
    engine = AppEngine(replace(settings, power=""), enable_journal=False, enable_eddn=False, clock=lambda: ABSENT)
    unrelated = dict(conn.execute("SELECT key,value FROM meta WHERE key NOT LIKE 'squadron:%'"))
    requests = []
    monkeypatch.setattr(engine, "_request_safely", lambda name, *args: requests.append(name))
    try:
        old_epoch = engine.ranking_epoch()
        observed = engine.squadron()
        first = engine.set_squadron_absence(True, observed)
        first.result(5)
        assert first.committed and first.receipt is True and requests == ["candidates"]
        assert engine.ranking_epoch() != old_epoch
        absent = engine.squadron()
        assert absent["declared_absent_at"] == "2026-09-15T12:00:00.500000Z"
        assert RULES.fragments_advantage(
            absent, ABSENT - timedelta(seconds=1), system_faction=FACTION
        ) == pytest.approx(0.20)
        repo.apply_many(conn, operations(settings, event("JoinedSquadron", JOIN)))
        rejoined = engine.squadron()
        assert not rejoined.get("declared_absent_at") and rejoined["principal"] == "powerplay_merits"
        stale = engine.set_squadron_absence(False, absent)
        stale.result(5)
        assert stale.committed and stale.receipt is False and engine.squadron() == rejoined
        assert requests == ["candidates"]
        engine.clock = lambda: AFTER
        engine.set_squadron_absence(True, rejoined).result(5)
        correction = engine.set_squadron_absence(False, engine.squadron())
        correction.result(5)
        assert correction.committed and correction.receipt is True
        assert not engine.squadron().get("declared_absent_at") and not engine.squadron()["principal"]
        assert dict(conn.execute("SELECT key,value FROM meta WHERE key NOT LIKE 'squadron:%'")) == unrelated
    finally:
        engine.stop()


def test_startup_of_a_different_team_does_not_inherit_any_perk(conn, settings):
    configure(conn, settings)
    stale = plan_squadron_change(repo.squadron_state(conn), {"principal": "mapping"}, AFTER)
    repo.declare_no_squadron(conn, ABSENT)
    repo.apply_many(conn, operations(settings, event("JoinedSquadron", JOIN)))
    # The same text with a different ID belongs to someone else.
    repo.apply_many(conn, operations(settings, event("SquadronStartup", AFTER.isoformat(), identifier=66)))
    repo.apply_squadron_change(conn, stale)
    state = repo.squadron_state(conn)
    assert state["id"] == "66" and state["name"] == "Synthetic Wings" and not state["joined_at"]
    assert not any(state[key] for key in ("principal", "faction_advantage", "faction"))
    assert RULES.merit_advantage(state, JOIN, system_faction=FACTION) == pytest.approx(0.10)
    assert RULES.merit_advantage(state, AFTER, system_faction=FACTION) == 0
    assert squadron_effects(state, RULES, system_faction=FACTION).merits == 0


def test_replay_after_startup_only_backfills_the_matching_join(conn, settings):
    repo.declare_no_squadron(conn, ABSENT)
    repo.clear_declared_squadron_absence(conn, ABSENT)
    repo.apply_many(conn, operations(settings, event("SquadronStartup", AFTER.isoformat(), name="Renamed Wings")))
    for record in (
        event("LeftSquadron", JOIN),
        event("SquadronStartup", JOIN, identifier=47),
        event("JoinedSquadron", JOIN, identifier=47),
    ):
        repo.apply_many(conn, operations(settings, record))
        state = repo.squadron_state(conn)
        assert (state["name"], state["id"], state["joined_at"]) == ("Renamed Wings", "32", "")
    repo.apply_many(conn, operations(settings, event("JoinedSquadron", JOIN)))
    state = repo.squadron_state(conn)
    assert (state["name"], state["joined_at"]) == ("Renamed Wings", "2026-09-15T12:00:00.500001Z")
    assert not any(state[key] for key in ("principal", "faction_advantage", "faction"))


def test_a_replayed_departure_cannot_erase_membership_confirmed_by_a_later_startup(conn, settings):
    configure(conn, settings)
    repo.apply_many(conn, operations(settings, event("SquadronStartup", AFTER.isoformat())))
    repo.apply_many(conn, operations(settings, event("LeftSquadron", JOIN)))
    state = repo.squadron_state(conn)
    assert state["joined_at"] == OLD
    assert RULES.merit_advantage(state, AFTER, system_faction=FACTION) == pytest.approx(0.10)


def test_join_before_an_observed_switch_ends_former_perks_at_the_actual_join(conn, settings):
    configure(conn, settings)
    old_observation = "2026-09-15T11:00:00Z"
    repo.apply_many(conn, operations(settings, event("SquadronStartup", old_observation)))
    old_team_update = "2026-09-15T18:00:00Z"
    repo.record_squadron_period(conn, old_team_update, "mining", "", FACTION)
    repo.apply_many(conn, operations(settings, event("SquadronStartup", AFTER.isoformat(), name="New", identifier=54)))
    new_team_update = "2026-09-17T11:00:00Z"
    repo.record_squadron_period(conn, new_team_update, "mining", "", "New faction")
    repo.apply_many(conn, operations(settings, event("JoinedSquadron", old_observation, name="New", identifier=54)))
    assert not repo.squadron_state(conn)["joined_at"]
    repo.apply_many(conn, operations(settings, event("JoinedSquadron", JOIN, name="New", identifier=54)))
    state = repo.squadron_state(conn)
    assert state["joined_at"] == "2026-09-15T12:00:00.500001Z"
    assert RULES.merit_advantage(state, old_observation, system_faction=FACTION) == pytest.approx(0.10)
    assert RULES.merit_advantage(state, JOIN, system_faction=FACTION) == 0
    assert RULES.fragments_advantage(state, old_team_update) == 0
    assert RULES.merit_advantage(state, AFTER, system_faction=FACTION) == 0
    assert RULES.fragments_advantage(state, new_team_update) == pytest.approx(0.20)


def test_changed_perks_at_same_instant_as_departure_are_closed(conn, settings):
    configure(conn, settings)
    repo.record_squadron_period(conn, AFTER.isoformat(), "mining", "", FACTION)
    repo.apply_many(conn, operations(settings, event("LeftSquadron", AFTER.isoformat())))
    state = repo.squadron_state(conn)
    assert not state["principal"] and squadron_effects(state, RULES, system_faction=FACTION).fragments == 0
    repo.apply_many(conn, operations(settings, event("LeftSquadron", AFTER.isoformat())))
    assert repo.squadron_state(conn) == state


def test_replay_preserves_perks_chosen_after_rejoining_and_ignores_departure_from_another_team_at_join(conn, settings):
    configure(conn, settings)
    repo.declare_no_squadron(conn, ABSENT)
    repo.apply_many(conn, operations(settings, event("JoinedSquadron", JOIN, "New Wings", 66)))
    change = plan_squadron_change(repo.squadron_state(conn), {"principal": "mining"}, AFTER)
    repo.apply_squadron_change(conn, change)
    expected = repo.squadron_state(conn)
    for record in (event("LeftSquadron", JOIN), event("JoinedSquadron", JOIN, "New Wings", 66)):
        repo.apply_many(conn, operations(settings, record))
    assert repo.squadron_state(conn) == expected
    assert RULES.fragments_advantage(expected, AFTER) == pytest.approx(0.20)


@pytest.mark.parametrize("corrupt", ["broken", "[]", '{"id":32}'])
def test_an_unusable_saved_identity_never_blocks_a_real_new_membership(conn, settings, corrupt):
    configure(conn, settings)
    repo.declare_no_squadron(conn, ABSENT)
    repo.set_meta(conn, repo.SQUADRON_PREVIOUS_META_KEY, corrupt)
    repo.apply_many(conn, operations(settings, event("JoinedSquadron", JOIN)))
    state = repo.squadron_state(conn)
    assert state["joined_at"] == "2026-09-15T12:00:00.500001Z" and not state.get("declared_absent_at")
    assert not any(state[key] for key in ("principal", "faction_advantage", "faction"))


def test_queued_journal_operation_checks_the_committed_declaration(conn, settings):
    configure(conn, settings)
    already_queued = operations(settings, event("SquadronStartup", AFTER.isoformat(), name="Other Wings"))
    ready = threading.Event()

    def write_after_commit():
        other = db.connect(settings.db_path)
        try:
            ready.set()
            other.execute("BEGIN IMMEDIATE")
            repo.apply_many(other, already_queued)
            other.commit()
        finally:
            other.close()

    conn.execute("BEGIN IMMEDIATE")
    repo.declare_no_squadron(conn, ABSENT)
    with ThreadPoolExecutor(max_workers=1) as worker:
        future = worker.submit(write_after_commit)
        try:
            assert ready.wait(5)
        finally:
            conn.commit()
        future.result(timeout=10)
    assert repo.squadron_state(conn).get("declared_absent_at") and not repo.squadron_state(conn)["name"]


def test_real_rescan_preserves_the_active_join_and_its_history(settings):
    name = "Journal.2026-09-16T000000.01.log"
    write_journal(settings.journal_dir, name, [event("JoinedSquadron", OLD)])
    writer = writer_for(settings)
    try:
        tailer = JournalTailer(settings, writer, clock=lambda: AFTER)
        tailer.run_once()
        assert writer.barrier(10)
        with closing(db.connect(settings.db_path)) as conn:
            assert repo.squadron_state(conn)["joined_at"] == OLD
            conn.execute("BEGIN IMMEDIATE")
            configure(conn, settings)
            repo.declare_no_squadron(conn, ABSENT)
            conn.commit()
        with (settings.journal_dir / name).open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event("JoinedSquadron", JOIN)) + "\n")
        tailer.run_once()
        assert writer.barrier(10)
        with closing(db.connect_readonly(settings.db_path)) as conn:
            expected = repo.squadron_state(conn)
        assert expected["joined_at"] == "2026-09-15T12:00:00.500001Z" and expected["principal"] == "powerplay_merits"
        tailer.rescan()
        assert tailer.wait_rescan(10) and writer.barrier(10)
        with closing(db.connect_readonly(settings.db_path)) as conn:
            assert repo.squadron_state(conn) == expected
    finally:
        writer.stop()
