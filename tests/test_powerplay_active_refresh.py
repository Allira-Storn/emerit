# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Active system readings share the existing Powerplay job and its durable network floor."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from emerit.app.engine import (
    POWERPLAY_GENERAL_META_KEY,
    POWERPLAY_GENERAL_OK_META_KEY,
    POWERPLAY_GENERAL_STATUS_META_KEY,
    AppEngine,
    tick_boundary,
)
from emerit.app.jobs import NETWORK_FLOORS, Job
from emerit.powerplay import cycle_id, iso_utc
from emerit.records import EventRow, PPObservation
from emerit.sources import spansh
from emerit.storage import repo

NOW = datetime(2026, 10, 10, 1, tzinfo=UTC)


class FakeClient:
    def __init__(self, clock: list[datetime]) -> None:
        self.clock = clock
        self.before_request = None
        self.calls: list[int] = []
        self.updated_at: datetime | None = None
        self.error = False
        self.empty = False
        self.invalid_time = False
        self.after_first: Any = None

    def get_json(self, url: str, *, before_send=None) -> dict[str, Any]:
        if before_send:
            before_send()
        if self.before_request:
            self.before_request()
        assert url.startswith(spansh.BASE + "/system/")
        address = int(url.rsplit("/", 1)[1])
        self.calls.append(address)
        if self.after_first is not None and len(self.calls) == 1:
            self.after_first()
        if self.error:
            raise RuntimeError("synthetic provider failure")
        if self.empty:
            return {}
        return {
            "record": {
                "id64": address,
                "name": f"Synthetic {address}",
                "updated_at": "invalid" if self.invalid_time else iso_utc(self.updated_at or self.clock[0]),
                "controlling_power": "Arissa Lavigny-Duval",
                "power_state": "Exploited",
                "power": ["Arissa Lavigny-Duval"],
                "power_state_control_progress": 0.5,
                "power_state_reinforcement": 0,
                "power_state_undermining": 0,
            }
        }


@pytest.fixture
def active(settings, conn, monkeypatch):
    clock = [NOW]
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: clock[0])
    client = FakeClient(clock)

    def make_client(_conn, *, before_request=None, **_kwargs):
        client.before_request = before_request
        return client

    monkeypatch.setattr(engine, "_client", make_client)
    engine.scheduler.add(
        Job(
            "powerplay",
            "synthetic Powerplay",
            engine._job_powerplay,
            interval=timedelta(hours=12),
            network=True,
            min_gap=NETWORK_FLOORS["powerplay"],
            boundary=tick_boundary,
        )
    )
    engine.scheduler.add(Job("candidates", "synthetic candidates", lambda: "ok"))
    engine.scheduler.add(Job("discord", "synthetic Discord", lambda: "ok"))
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, POWERPLAY_GENERAL_META_KEY, iso_utc(NOW - timedelta(hours=1)))
    conn.commit()
    yield engine, conn, clock, client
    if engine._job_conn is not None:
        engine._job_conn.close()
        engine._job_conn = None


def _live(engine, monkeypatch, address: int | None, *, stamp: Any = NOW, in_game: bool = True) -> None:
    monkeypatch.setattr(
        engine.live,
        "snapshot",
        lambda _now=None: {
            "system_address": address,
            "last_journal_at": iso_utc(stamp) if isinstance(stamp, datetime) else stamp,
            "in_game": in_game,
        },
    )


def _observation(conn, address: int, at: datetime) -> None:
    obs = PPObservation(
        address,
        f"Synthetic {address}",
        iso_utc(at),
        None,
        "eddn",
        "FSDJump",
        "Arissa Lavigny-Duval",
        "Exploited",
        powers=["Arissa Lavigny-Duval"],
        control_progress=0.4,
        reinforcement=100,
        undermining=50,
        cycle_id=cycle_id(at),
    )
    conn.execute("BEGIN IMMEDIATE")
    repo.record_pp_observation(conn, obs)
    conn.commit()


def _general_at(conn, at: datetime) -> None:
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, POWERPLAY_GENERAL_META_KEY, iso_utc(at))
    conn.commit()


def _run(engine) -> Job:
    job = engine.scheduler.get("powerplay")
    engine.scheduler.run_job(job)
    return job


@pytest.mark.parametrize("current,consulted,expected", [(1, 2, [1, 2]), (1, 1, [1]), (None, 2, [2]), (None, None, [])])
def test_active_pass_is_limited_to_two_distinct_systems(active, monkeypatch, current, consulted, expected):
    engine, conn, _clock, client = active
    _live(engine, monkeypatch, current)
    engine.set_powerplay_interest(consulted)
    _run(engine)
    assert client.calls == expected
    assert repo.get_meta(conn, POWERPLAY_GENERAL_META_KEY) == iso_utc(NOW - timedelta(hours=1))


@pytest.mark.parametrize("minutes,expected", [(29 + 59 / 60, []), (30, [2]), (61, [2])])
def test_recent_eddn_readings_avoid_active_requests_at_the_same_floor(active, minutes, expected):
    engine, conn, _clock, client = active
    _observation(conn, 2, NOW - timedelta(minutes=minutes))
    engine.set_powerplay_interest(2)
    _run(engine)
    assert client.calls == expected


@pytest.mark.parametrize(
    "stamp,in_game,expected",
    [
        (NOW - timedelta(minutes=15), True, [1]),
        (NOW - timedelta(minutes=15, seconds=1), True, []),
        (NOW + timedelta(minutes=15), True, [1]),
        (NOW + timedelta(minutes=15, seconds=1), True, []),
        (NOW, False, []),
        ("invalid", True, []),
        (None, True, []),
    ],
)
def test_only_a_recent_open_game_session_is_active(active, monkeypatch, stamp, in_game, expected):
    engine, _conn, _clock, client = active
    _live(engine, monkeypatch, 1, stamp=stamp, in_game=in_game)
    _run(engine)
    assert client.calls == expected


def test_visible_interest_is_event_only_and_never_waits_for_the_job_lock(active, monkeypatch):
    engine, _conn, _clock, client = active
    requests = []
    real = type(engine.scheduler).request

    class ForbiddenLock:
        def __enter__(self):
            raise AssertionError("visible interest must not enter the job lock")

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(engine, "_job_lock", ForbiddenLock())
    monkeypatch.setattr(engine, "_connection", lambda: pytest.fail("interest must not read SQLite"))

    def record(scheduler, *args, **kwargs):
        requests.append((args, kwargs))
        return real(scheduler, *args, **kwargs)

    monkeypatch.setattr(type(engine.scheduler), "request", record)
    engine.set_powerplay_interest(2)
    engine.set_powerplay_interest(2)
    engine.set_powerplay_interest(None)
    assert len(requests) == 1 and requests[0][0] == ("powerplay",)
    assert engine.scheduler.get("powerplay").due_at == NOW + timedelta(seconds=2)
    assert client.calls == []


@pytest.mark.parametrize("blocked", ["offline", "jobs", "disabled", "stopped"])
def test_blocked_engines_do_not_request_fetch_or_rearm(active, blocked):
    engine, _conn, _clock, client = active
    if blocked == "offline":
        engine.settings = replace(engine.settings, offline_mode=True)
    elif blocked == "jobs":
        engine.settings = replace(engine.settings, jobs_enabled=False)
    elif blocked == "disabled":
        engine.scheduler.get("powerplay").enabled = False
    else:
        engine.stop_event.set()
    job = engine.scheduler.get("powerplay")
    due = job.due_at
    engine.set_powerplay_interest(2)
    engine._job_powerplay()
    engine._job_done(job, "ok")
    assert client.calls == [] and job.due_at == due


def test_active_pass_rearms_even_when_the_provider_keeps_an_old_reading(active):
    engine, conn, _clock, client = active
    _observation(conn, 2, NOW - timedelta(hours=2))
    client.updated_at = NOW - timedelta(hours=1)
    engine.set_powerplay_interest(2)
    job = _run(engine)
    assert client.calls == [2]
    assert conn.execute("SELECT pp_observed_at FROM systems WHERE system_address=2").fetchone()[0] == iso_utc(
        client.updated_at
    )
    assert repo.get_meta(conn, "job:powerplay:finished_at") == iso_utc(NOW)
    assert job.due_at == NOW + timedelta(minutes=30)


def _targets(conn, count: int) -> None:
    conn.execute("BEGIN IMMEDIATE")
    for address in range(10, 10 + count):
        repo.upsert_system(conn, address, f"Synthetic {address}", None, None, None, iso_utc(NOW))
        repo.set_strategy_target(
            conn, "squad", str(address), f"Synthetic {address}", iso_utc(NOW), system_address=address
        )
    conn.commit()


def test_general_pass_retains_its_deadline_and_total_cap_after_active_passes(active, monkeypatch):
    engine, conn, clock, client = active
    _general_at(conn, NOW - timedelta(hours=11, minutes=45))
    _targets(conn, 105)
    _live(engine, monkeypatch, 1)
    engine.set_powerplay_interest(2)
    job = _run(engine)
    assert client.calls == [1, 2]
    assert job.due_at == NOW + timedelta(minutes=30)  # the general deadline still respects the shared floor
    clock[0] += timedelta(minutes=30)
    client.calls.clear()
    _live(engine, monkeypatch, 1, stamp=clock[0])
    _run(engine)
    assert len(client.calls) == 100 and client.calls[:2] == [1, 2]
    assert client.calls[2:] == sorted(range(10, 115), key=str)[:98]
    assert repo.get_meta(conn, POWERPLAY_GENERAL_META_KEY) == iso_utc(clock[0])
    assert repo.get_meta(conn, POWERPLAY_GENERAL_OK_META_KEY) == iso_utc(clock[0])


def test_closing_interest_returns_to_the_original_general_deadline(active):
    engine, conn, clock, client = active
    _general_at(conn, NOW - timedelta(hours=10))
    engine.set_powerplay_interest(2)
    _run(engine)
    engine.set_powerplay_interest(None)
    clock[0] += timedelta(minutes=30)
    client.calls.clear()
    job = _run(engine)
    assert client.calls == [] and job.due_at == NOW + timedelta(hours=2)
    assert repo.get_meta(conn, POWERPLAY_GENERAL_META_KEY) == iso_utc(NOW - timedelta(hours=10))


def test_a_legacy_general_marker_is_preserved_before_any_active_finished_time(active):
    engine, conn, _clock, client = active
    old = NOW - timedelta(hours=10)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("DELETE FROM meta WHERE key = ?", (POWERPLAY_GENERAL_META_KEY,))
    repo.set_meta(conn, "job:powerplay:finished_at", iso_utc(old))
    conn.commit()
    engine.set_powerplay_interest(2)
    _run(engine)
    assert client.calls == [2]
    assert repo.get_meta(conn, POWERPLAY_GENERAL_META_KEY) == iso_utc(old)
    assert repo.get_meta(conn, "job:powerplay:finished_at") == iso_utc(NOW)


def test_the_weekly_tick_requests_a_general_pass_before_its_normal_deadline(active):
    engine, conn, _clock, client = active
    _general_at(conn, tick_boundary(NOW) - timedelta(seconds=1))
    _targets(conn, 1)
    _run(engine)
    assert client.calls == [10]
    assert repo.get_meta(conn, POWERPLAY_GENERAL_META_KEY) == iso_utc(NOW)


def test_general_failure_records_an_attempt_without_an_invented_success_and_retries_at_the_floor(active):
    engine, conn, clock, client = active
    old = NOW - timedelta(hours=13)
    _general_at(conn, old)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, POWERPLAY_GENERAL_OK_META_KEY, iso_utc(old))
    conn.commit()
    _targets(conn, 1)
    client.error = True
    job = _run(engine)
    assert job.last_status == "erreur" and job.due_at == NOW + timedelta(minutes=30)
    assert repo.get_meta(conn, "job:powerplay:finished_at") == iso_utc(NOW)
    assert repo.get_meta(conn, POWERPLAY_GENERAL_META_KEY) == iso_utc(NOW)
    assert repo.get_meta(conn, POWERPLAY_GENERAL_STATUS_META_KEY) == "erreur"
    assert repo.get_meta(conn, POWERPLAY_GENERAL_OK_META_KEY) == iso_utc(old)
    clock[0] += timedelta(minutes=30)
    client.error = False
    client.calls.clear()
    _run(engine)
    assert client.calls == [10]
    assert repo.get_meta(conn, POWERPLAY_GENERAL_OK_META_KEY) == iso_utc(clock[0])


def test_failed_powerplay_floor_survives_restart_without_changing_other_jobs(active):
    engine, conn, clock, client = active
    old = NOW - timedelta(hours=1)
    conn.execute("BEGIN IMMEDIATE")
    repo.record_job_run(conn, "powerplay", "synthetic", iso_utc(old), iso_utc(old), "ok", "synthetic success")
    repo.set_meta(conn, "job:markets:finished_at", iso_utc(old))
    conn.commit()
    client.error = True
    engine.set_powerplay_interest(2)
    _run(engine)
    clock[0] += timedelta(minutes=10)
    restarted = AppEngine(engine.settings, enable_journal=False, enable_eddn=False, clock=lambda: clock[0])
    try:
        restarted._register_jobs()
        restarted.set_powerplay_interest(2)
        job = restarted.scheduler.get("powerplay")
        assert job.last_finished_at == NOW and job.last_status == "erreur"
        assert job.last_ok_at == old and job.due_at == NOW + timedelta(minutes=30)
        assert restarted.scheduler.get("markets").last_finished_at == old
        assert restarted.scheduler.get("powerplay").boundary is tick_boundary
        assert restarted.scheduler.get("powerplay").interval == timedelta(hours=12)
    finally:
        if restarted._job_conn is not None:
            restarted._job_conn.close()
    market = engine.scheduler.add(Job("markets", "synthetic markets", lambda: "ok"))
    engine._record_job(market, "synthetic", NOW, NOW, "erreur", "synthetic failure")
    assert repo.get_meta(conn, "job:markets:finished_at") == iso_utc(old)


def test_changing_visible_interest_during_a_pass_skips_the_departed_sheet(active, monkeypatch):
    engine, _conn, clock, client = active
    _live(engine, monkeypatch, 1)
    engine.set_powerplay_interest(2)
    client.after_first = lambda: engine.set_powerplay_interest(3)
    job = _run(engine)
    assert client.calls == [1] and job.due_at == NOW + timedelta(minutes=30)
    clock[0] += timedelta(minutes=30)
    client.calls.clear()
    client.after_first = None
    _run(engine)
    assert client.calls == [3]


def _row(event: str, at: datetime, address: int | None = None) -> EventRow:
    payload = {"event": event, "timestamp": iso_utc(at)}
    if address is not None:
        payload.update(SystemAddress=address, StarSystem=f"Synthetic {address}", StarPos=[0, 0, 0])
    return EventRow(1, 0, iso_utc(at), event, address, payload.get("StarSystem"), None, None, json.dumps(payload))


def test_arrival_and_session_requests_are_bounded_events_and_never_fetch_immediately(active):
    engine, _conn, _clock, client = active
    engine.scheduler.add(Job("derive", "synthetic derive", lambda: "ok"))
    engine.scheduler.add(Job("markets", "synthetic markets", lambda: "ok"))
    engine._on_rows([_row("Location", NOW, 1)])
    job = engine.scheduler.get("powerplay")
    assert job.requested == "système suivi" and job.due_at == NOW + timedelta(seconds=2)
    job.requested, job.due_at = None, None
    engine._on_rows([_row("PowerplayMerits", NOW)])
    assert job.requested is None  # activity in the same live system does not ask on every row
    engine._on_rows([_row("LoadGame", NOW)])
    assert job.requested == "système suivi" and client.calls == []


def test_a_new_seen_line_reactivates_an_old_session_once(active):
    engine, _conn, _clock, client = active
    engine.scheduler.add(Job("derive", "synthetic derive", lambda: "ok"))
    engine._on_rows([_row("Location", NOW - timedelta(minutes=16), 1)])
    job = engine.scheduler.get("powerplay")
    assert job.requested is None
    engine._on_seen(iso_utc(NOW))
    assert job.requested == "système suivi"
    job.requested, job.due_at = None, None
    engine._on_seen(iso_utc(NOW + timedelta(seconds=1)))
    assert job.requested is None and client.calls == []


def test_general_first_pass_retains_the_direct_call_contract(active):
    engine, conn, _clock, client = active
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("DELETE FROM meta WHERE key = ?", (POWERPLAY_GENERAL_META_KEY,))
    conn.commit()
    _targets(conn, 1)
    engine.scheduler.jobs = [job for job in engine.scheduler.jobs if job.name != "powerplay"]
    summary = engine._job_powerplay()
    assert client.calls == [10] and summary.startswith("1 fiche Spansh appliquée")


def test_general_filters_keep_the_existing_48_hour_and_6_hour_boundaries(active):
    engine, conn, _clock, client = active
    _general_at(conn, NOW - timedelta(hours=13))
    for address, age in [(10, timedelta(hours=48)), (11, timedelta(hours=48, seconds=1))]:
        _observation(conn, address, NOW - age)
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO site_catalog(source, system_name, fetched_at, system_address) VALUES(?, ?, ?, ?)",
            ("synthetic", f"Synthetic {address}", iso_utc(NOW), address),
        )
        conn.commit()
    for address, age in [(20, timedelta(hours=6)), (21, timedelta(hours=6, seconds=1))]:
        _observation(conn, address, NOW - age)
        conn.execute("BEGIN IMMEDIATE")
        repo.set_strategy_target(
            conn, "perso", str(address), f"Synthetic {address}", iso_utc(NOW), system_address=address
        )
        conn.commit()
    _run(engine)
    assert client.calls == [21, 11]  # historical targets still precede the ordinary stale catalogue


def test_restart_after_a_first_failed_pass_has_no_last_success(active):
    engine, _conn, clock, client = active
    engine.set_powerplay_interest(2)
    client.error = True
    _run(engine)
    clock[0] += timedelta(minutes=1)
    restarted = AppEngine(engine.settings, enable_journal=False, enable_eddn=False, clock=lambda: clock[0])
    try:
        restarted._register_jobs()
        restarted.set_powerplay_interest(2)
        job = restarted.scheduler.get("powerplay")
        assert job.last_finished_at == NOW and job.last_ok_at is None
        assert job.due_at == NOW + timedelta(minutes=30)
    finally:
        if restarted._job_conn is not None:
            restarted._job_conn.close()


def test_a_new_cli_floor_is_read_after_scheduler_registration_without_inventing_an_attempt(active):
    engine, conn, clock, client = active
    old = NOW - timedelta(hours=13)
    _general_at(conn, old)
    _targets(conn, 1)
    engine.set_powerplay_interest(2)
    job = engine.scheduler.get("powerplay")
    job.last_finished_at = old
    cli_finished = NOW - timedelta(minutes=10)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, "job:powerplay:finished_at", iso_utc(cli_finished))
    conn.commit()
    _run(engine)
    assert client.calls == [] and repo.get_meta(conn, POWERPLAY_GENERAL_META_KEY) == iso_utc(old)
    assert repo.get_meta(conn, "job:powerplay:finished_at") == iso_utc(cli_finished)
    assert repo.get_meta(conn, POWERPLAY_GENERAL_META_KEY) == iso_utc(old)
    assert repo.get_meta(conn, POWERPLAY_GENERAL_OK_META_KEY) is None
    assert conn.execute("SELECT COUNT(*) FROM job_runs WHERE job = 'powerplay'").fetchone()[0] == 0
    assert job.last_finished_at == cli_finished and job.last_ok_at == cli_finished
    assert job.last_status == "ok" and job.due_at == cli_finished + NETWORK_FLOORS["powerplay"]
    clock[0] = job.due_at
    _run(engine)
    assert client.calls == [2, 10]
    assert repo.get_meta(conn, POWERPLAY_GENERAL_META_KEY) == iso_utc(clock[0])


def test_a_paced_refusal_preserves_the_actual_failed_pass_and_previous_success(active):
    engine, conn, clock, client = active
    old = NOW - timedelta(hours=13)
    _general_at(conn, old)
    conn.execute("BEGIN IMMEDIATE")
    repo.record_job_run(conn, "powerplay", "synthetic", iso_utc(old), iso_utc(old), "ok", "synthetic success")
    conn.commit()
    engine.set_powerplay_interest(2)
    client.error = True
    job = _run(engine)
    clock[0] += timedelta(minutes=10)
    client.calls.clear()
    _run(engine)
    assert client.calls == [] and job.last_status == "erreur"
    assert job.last_finished_at == NOW and job.last_ok_at == old
    assert job.due_at == NOW + NETWORK_FLOORS["powerplay"]
    assert repo.get_meta(conn, "job:powerplay:finished_at") == iso_utc(NOW)
    assert conn.execute("SELECT COUNT(*) FROM job_runs WHERE job = 'powerplay'").fetchone()[0] == 2


@pytest.mark.parametrize("empty,invalid_time", [(True, False), (False, True)])
def test_the_total_request_cap_counts_unusable_provider_responses_too(active, monkeypatch, empty, invalid_time):
    engine, conn, _clock, client = active
    _general_at(conn, NOW - timedelta(hours=13))
    _targets(conn, 105)
    _live(engine, monkeypatch, 1)
    engine.set_powerplay_interest(2)
    client.empty, client.invalid_time = empty, invalid_time
    _run(engine)
    assert len(client.calls) == 100 and client.calls[:2] == [1, 2]
    assert client.calls[2:] == sorted(range(10, 115), key=str)[:98]
    assert conn.execute("SELECT COUNT(*) FROM pp_observations").fetchone()[0] == 0
    assert repo.get_meta(conn, POWERPLAY_GENERAL_META_KEY) == iso_utc(NOW)


def test_a_more_recent_successful_cli_pass_takes_precedence_over_an_old_engine_error_on_restart(active):
    engine, conn, clock, _client = active
    old = NOW - timedelta(hours=1)
    cli_finished = NOW - timedelta(minutes=10)
    conn.execute("BEGIN IMMEDIATE")
    repo.record_job_run(conn, "powerplay", "synthetic", iso_utc(old), iso_utc(old), "erreur", "synthetic failure")
    repo.set_meta(conn, "job:powerplay:finished_at", iso_utc(cli_finished))
    conn.commit()
    restarted = AppEngine(engine.settings, enable_journal=False, enable_eddn=False, clock=lambda: clock[0])
    try:
        restarted._register_jobs()
        restarted.set_powerplay_interest(2)
        job = restarted.scheduler.get("powerplay")
        assert job.last_status == "ok" and job.last_ok_at == cli_finished
        assert job.last_finished_at == cli_finished
        assert job.due_at == cli_finished + NETWORK_FLOORS["powerplay"]
    finally:
        if restarted._job_conn is not None:
            restarted._job_conn.close()


@pytest.mark.parametrize(("maximum", "expected"), [(2, [10, 11]), (0, []), (-1, []), (10**24, [10, 11, 12])])
def test_powerplay_request_limit_counts_empty_records_without_consuming_an_extra_address(
    settings, conn, maximum, expected
):
    client = FakeClient([NOW])
    client.empty = True
    yielded = []

    def targets():
        for address in (10, 11, 12):
            yielded.append(address)
            yield address

    assert spansh.refresh_powerplay(conn, client, settings, targets(), max_requests=maximum) == 0
    assert client.calls == yielded == expected
