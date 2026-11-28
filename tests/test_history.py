# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Historique des factions : zone suivie, relevés compactés, rattrapage par les archives quotidiennes d'EDDN.

Décisions de l'utilisateur (25 septembre 2026) : ta puissance est suivie d'office, toute autre sur confirmation, et
cesser d'en suivre une n'efface rien ; deux semaines d'archive suffisent à lire les tendances.
"""

from __future__ import annotations

import bz2
import json
import logging
import os
import sqlite3
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from itertools import permutations
from pathlib import Path
from threading import Event
from typing import Any

import pytest

from emerit import archive_index, archive_zones, history
from emerit.cli import cmd_history
from emerit.collector import prepare_database
from emerit.config import Settings
from emerit.net import ALLOWED_HOSTS, HttpClient
from emerit.observations import ops_from_journal_event, pp_observation_from_event
from emerit.rules import load_rules
from emerit.storage import db, repo, schema
from tests.test_net import _RangeResponse

RULES = load_rules()
ALD = "Arissa Lavigny-Duval"
NOW = datetime(2026, 9, 25, 12, 0, tzinfo=UTC)
HOME, NEIGHBOUR, FAR, RIVAL = 1001, 1002, 1003, 1004


def _database(settings: Settings) -> sqlite3.Connection:
    """Quatre systèmes sur une ligne : chez Arissa (0), un voisin non occupé (25 al), un lointain (40 al) et un
    système de Li Yong-Rui (10 al)."""
    prepare_database(settings)
    conn = db.connect(settings.db_path)
    for address, name, x, power in (
        (HOME, "Chez Nous", 0.0, ALD),
        (NEIGHBOUR, "Voisin", 25.0, None),
        (FAR, "Lointain", 40.0, None),
        (RIVAL, "Rival", 10.0, "Li Yong-Rui"),
    ):
        repo.upsert_system(conn, address, name, x, 0.0, 0.0, "2026-09-20T00:00:00Z", 1_000_000)
        conn.execute("UPDATE systems SET controlling_power = ? WHERE system_address = ?", (power, address))
    return conn


def _factions(first: float, second: float, *, pending: list[str] | None = None) -> list[dict[str, Any]]:
    return [
        {
            "name": "M.A. Faction Corp.",
            "influence": first,
            "state": "Boom",
            "active": ["Boom"],
            "pending": pending or [],
        },
        {"name": "Rivale", "influence": second, "state": "None", "active": [], "pending": []},
    ]


def test_the_zone_is_the_power_and_its_neighbours(settings: Settings) -> None:
    conn = _database(settings)
    zone = history.compute_zone(conn, ALD, history.zone_radius(RULES))
    assert history.zone_radius(RULES) == 30.0  # la portée d'acquisition depuis un Bastion
    assert zone == {HOME: 0.0, NEIGHBOUR: 25.0, RIVAL: 10.0}  # le lointain, à 40 al, n'en est pas
    conn.close()


def test_history_keeps_one_line_per_run_of_identical_readings(settings: Settings) -> None:
    """Un relevé identique prolonge la ligne ; un changement en ouvre une ; un relevé ancien identique fait
    commencer la ligne plus tôt ; un relevé qui contredit la suite où il tombe est ignoré (cache périmé)."""
    conn = _database(settings)
    history.track(conn, ALD, settings, RULES, NOW)

    def record(at: str, first: float, second: float) -> None:
        repo.record_faction_history(conn, HOME, _factions(first, second), "Rivale", [], at, "eddn")

    record("2026-09-24T10:00:00Z", 0.40, 0.60)
    record("2026-09-24T18:00:00Z", 0.40, 0.60)  # même tick : la ligne s'allonge
    record("2026-09-25T09:00:00Z", 0.41, 0.59)  # tick du 25 : nouvelle ligne
    record("2026-09-24T06:00:00Z", 0.40, 0.60)  # archive rejouée après le direct : la ligne commence plus tôt
    record("2026-09-24T12:00:00Z", 0.38, 0.62)  # contredit la ligne où il tombe : ignoré
    rows = conn.execute(
        "SELECT influence, controlling, first_seen_at, last_seen_at FROM faction_history"
        " WHERE faction = 'M.A. Faction Corp.' ORDER BY first_seen_at"
    ).fetchall()
    assert [tuple(row) for row in rows] == [
        (0.4, 0, "2026-09-24T06:00:00Z", "2026-09-24T18:00:00Z"),
        (0.41, 0, "2026-09-25T09:00:00Z", "2026-09-25T09:00:00Z"),
    ]
    controller = conn.execute("SELECT DISTINCT controlling FROM faction_history WHERE faction = 'Rivale'").fetchall()
    assert [row[0] for row in controller] == [1]
    # hors de la zone suivie, rien n'entre
    repo.record_faction_history(conn, FAR, _factions(0.5, 0.5), None, [], "2026-09-24T10:00:00Z", "eddn")
    assert conn.execute("SELECT COUNT(*) FROM faction_history WHERE system_address = ?", (FAR,)).fetchone()[0] == 0
    conn.close()


def _jump(address: int, name: str, at: str, first: float, won: int) -> dict[str, Any]:
    """Un saut tel que le journal (et EDDN) l'écrit : factions, faction contrôlante, conflit et état Powerplay."""
    return {
        "timestamp": at,
        "event": "FSDJump",
        "StarSystem": name,
        "SystemAddress": address,
        "StarPos": [0.0, 0.0, 0.0],
        "SystemFaction": {"Name": "M.A. Faction Corp."},
        "Factions": [
            {"Name": "M.A. Faction Corp.", "Influence": first, "FactionState": "Election"},
            {"Name": "Voisine Corp", "Influence": round(1 - first, 6), "FactionState": "Election"},
        ],
        "Conflicts": [
            {
                "WarType": "election",
                "Status": "active",
                "Faction1": {"Name": "Voisine Corp", "Stake": "Port Voisin", "WonDays": 1},
                "Faction2": {"Name": "M.A. Faction Corp.", "Stake": "", "WonDays": won},
            }
        ],
        "ControllingPower": "A. Lavigny-Duval",
        "Powers": ["A. Lavigny-Duval"],
        "PowerplayState": "Exploited",
        "PowerplayStateControlProgress": 0.25,
        "PowerplayStateReinforcement": 1000,
        "PowerplayStateUndermining": 400,
    }


def test_the_live_stream_records_history_and_conflicts_in_the_zone(settings: Settings) -> None:
    conn = _database(settings)
    history.track(conn, ALD, settings, RULES, NOW)
    for jump in (
        _jump(HOME, "Chez Nous", "2026-09-24T10:00:00Z", 0.45, 1),
        _jump(HOME, "Chez Nous", "2026-09-25T10:00:00Z", 0.47, 2),
        _jump(FAR, "Lointain", "2026-09-25T10:00:00Z", 0.30, 0),
    ):
        repo.apply_many(
            conn, ops_from_journal_event(jump, source="eddn", gateway_at=None, settings=settings, enforce_scope=False)
        )
    conflicts = conn.execute(
        "SELECT faction1, faction2, won_days1, won_days2, stake1, stake2 FROM conflict_history ORDER BY first_seen_at"
    ).fetchall()
    # les camps sont rangés par nom : un même conflit garde sa clé d'un relevé à l'autre
    assert [tuple(row) for row in conflicts] == [
        ("M.A. Faction Corp.", "Voisine Corp", 1, 1, None, "Port Voisin"),
        ("M.A. Faction Corp.", "Voisine Corp", 2, 1, None, "Port Voisin"),
    ]
    systems = {row[0] for row in conn.execute("SELECT DISTINCT system_address FROM faction_history")}
    assert systems == {HOME}
    conn.close()


def _archive(path: Path, jumps: list[dict[str, Any]]) -> bytes:
    lines = [
        json.dumps(
            {
                "$schemaRef": "https://eddn.edcd.io/schemas/journal/1",
                "header": {"gameversion": "4.4.1.1", "gatewayTimestamp": jump["timestamp"]},
                "message": jump,
            }
        )
        for jump in jumps
    ]
    data = bz2.compress(("\n".join(lines) + "\n").encode("utf-8"))
    path.write_bytes(data)
    return data


def test_archive_replay_uses_both_the_relay_clock_and_the_day_without_losing_old_reports(
    settings: Settings, tmp_path: Path
) -> None:
    path = tmp_path / "Journal.Location-2026-09-24.jsonl.bz2"
    lines = []
    for at, gateway in (
        ("2198-09-24T02:41:44Z", "2026-09-24T17:00:00Z"),
        ("2198-09-24T02:41:44Z", "2198-09-24T02:41:45Z"),
        ("2198-09-24T02:41:44Z", None),
        ("2026-09-24T19:05:01Z", "2026-09-24T19:00:00Z"),
        ("2026-09-23T06:00:00Z", "2026-09-24T19:00:00Z"),
        ("2026-09-24T19:05:00Z", "2026-09-24T19:00:00Z"),
        ("2026-09-24T20:00:00Z", "unreadable"),
    ):
        jump = _jump(HOME, "Test", at, 0.45, 1)
        jump["event"] = "Location"
        lines.append(json.dumps({"header": {"gatewayTimestamp": gateway}, "message": jump}))
    path.write_bytes(bz2.compress("\n".join(lines).encode()))
    with closing(_database(settings)) as conn:
        assert history.replay(conn, [path], {HOME}, settings) == (7, 3, False)
        for table, column in (
            ("systems", "pp_observed_at"),
            ("system_factions", "observed_at"),
            ("faction_history", "last_seen_at"),
            ("conflict_history", "last_seen_at"),
        ):
            assert (
                conn.execute(f"SELECT MAX({column}) FROM {table} WHERE system_address=?", (HOME,)).fetchone()[0]
                == "2026-09-24T20:00:00Z"
            )


def test_time_repair_restores_one_observation_then_replays_the_complete_faction_roster(
    settings: Settings, tmp_path: Path
) -> None:
    from emerit.observations import conflicts_list, factions_list
    from emerit.storage import archive_repair

    good = "2026-09-24T09:00:00Z"
    newer = "2026-09-24T17:30:00Z"
    future = "2198-09-24T02:41:44Z"
    first = _jump(HOME, "Test", good, 0.45, 1)
    broken = _jump(HOME, "Test", future, 0.45, 1)
    current = _jump(HOME, "Test", newer, 0.57, 2)
    for event in (first, broken, current):
        for faction in event["Factions"]:
            faction["Government"] = "Democracy"
    broken["Factions"].append({"Name": "Future only", "Government": "Corporate"})
    current["Factions"] = current["Factions"][:1]
    current["PowerplayStateReinforcement"] = 789
    with closing(_database(settings)) as conn:
        history.track(conn, ALD, settings, RULES, NOW)
        repo.record_archive_day(conn, "2026-09-24", ALD, "2026-09-25T02:00:00Z", 3, 3)
        for event, source in ((first, "eddn"), (broken, "archive"), (current, "eddn")):
            at = event["timestamp"]
            obs = pp_observation_from_event(event, source=source, gateway_at=good if event is broken else at)
            assert obs is not None
            repo.record_pp_observation(conn, obs)
            factions = factions_list(event)
            repo.set_system_factions(conn, HOME, factions, at, source)
            repo.record_faction_history(conn, HOME, factions, None, conflicts_list(event), at, source, True)
        assert (
            conn.execute("SELECT pp_observed_at FROM systems WHERE system_address=?", (HOME,)).fetchone()[0] == future
        )
        conn.execute("PRAGMA user_version=76")
        schema.initialize(conn)
        assert tuple(
            conn.execute(
                "SELECT pp_observed_at,pp_source,reinforcement,last_seen_at FROM systems WHERE system_address=?",
                (HOME,),
            ).fetchone()
        ) == (newer, "eddn", 789, newer)
        assert not conn.execute("SELECT 1 FROM factions WHERE name='Future only'").fetchone()
        assert not conn.execute("SELECT 1 FROM system_factions WHERE system_address=?", (HOME,)).fetchone()
        assert (
            conn.execute(
                "SELECT last_seen_at FROM conflict_history WHERE system_address=? AND first_seen_at=?", (HOME, good)
            ).fetchone()[0]
            == good
        )
        assert any(
            HOME in json.loads(r[0])
            for r in conn.execute("SELECT addresses FROM archive_zone_replays WHERE addresses IS NOT NULL")
        )
        path = tmp_path / "Journal.FSDJump-2026-09-24.jsonl.bz2"
        _archive(path, [current])
        assert history.replay(conn, [path], {HOME}, settings) == (1, 1, False)
        assert [
            tuple(row)
            for row in conn.execute("SELECT faction,observed_at FROM system_factions WHERE system_address=?", (HOME,))
        ] == [(current["Factions"][0]["Name"], newer)]
        before = conn.total_changes
        with db.write_transaction(conn):
            archive_repair.repair(conn, NOW)
        assert conn.total_changes == before


def test_time_repair_preserves_historical_relay_offsets_and_newer_confirmed_counters(settings: Settings) -> None:
    from emerit.storage import archive_repair

    at = "2026-09-24T10:00:00Z"
    later = "2026-09-24T10:10:00Z"
    with closing(_database(settings)) as conn:
        jump = _jump(HOME, "Test", at, 0.4, 1)
        obs = pp_observation_from_event(jump, source="archive", gateway_at=at)
        assert obs is not None
        repo.record_pp_observation(conn, obs)
        repo.record_faction_history(conn, HOME, _factions(0.4, 0.6), None, [], at, "journal", True)
        invalid = replace(obs, gateway_at="2026-09-24T09:00:00Z", reinforcement=999)
        repo.record_pp_observation(conn, replace(invalid, powerplay_state="Stronghold"))
        repo.record_pp_observation(
            conn, replace(obs, source="journal", observed_at=later, powerplay_state="Stronghold", reinforcement=654)
        )
        future = "2198-09-24T10:00:00Z"
        repo._insert_pp_row(conn, replace(obs, observed_at=future, gateway_at=at), "archive")
        conn.execute("UPDATE systems SET pp_last_sample_at=? WHERE system_address=?", (future, HOME))
        with db.write_transaction(conn):
            archive_repair.repair(conn, NOW)
        assert conn.execute("SELECT pp_last_sample_at FROM systems WHERE system_address=?", (HOME,)).fetchone()[0] == at
        assert [
            tuple(row)
            for row in conn.execute(
                "SELECT gateway_at,reinforcement FROM pp_observations WHERE system_address=? AND observed_at=?",
                (HOME, at),
            )
        ] == [(at, obs.reinforcement), (invalid.gateway_at, 999)]
        assert tuple(
            conn.execute(
                "SELECT pp_observed_at,pp_source,reinforcement FROM systems WHERE system_address=?", (HOME,)
            ).fetchone()
        ) == (later, "journal", 654)
        assert conn.execute("SELECT count(*) FROM faction_history WHERE system_address=?", (HOME,)).fetchone()[0] == 2


def test_time_repair_releases_unknown_system_dates_and_older_future_factions(settings: Settings) -> None:
    from emerit.storage import archive_repair

    at = "2026-09-24T10:00:00Z"
    bad = "2198-09-24T02:41:44Z"
    later = "2199-01-01T00:00:00Z"
    with closing(_database(settings)) as conn:
        for future, faction in ((bad, "Old future faction"), (later, "New future faction")):
            members = [{"name": faction, "state": "None", "government": "Democracy"}]
            repo.set_system_factions(conn, HOME, members, future, "archive")
            repo.record_faction_history(conn, HOME, members, None, [], future, "archive", True)
        obs = pp_observation_from_event(_jump(8888, "Only report", bad, 0.5, 1), source="archive", gateway_at=at)
        assert obs is not None
        repo.record_pp_observation(conn, obs)
        midnight = "2026-09-26T00:01:00Z"
        repo.record_faction_history(conn, HOME, [{"name": "Direct reading"}], None, [], midnight, "eddn", True)
        with db.write_transaction(conn):
            archive_repair.repair(conn, NOW.replace(hour=23, minute=58))
        assert tuple(
            conn.execute(
                "SELECT first_seen_at,last_seen_at FROM faction_history WHERE faction='Direct reading'"
            ).fetchone()
        ) == (midnight, midnight)
        assert not conn.execute("SELECT 1 FROM factions WHERE observed_at>?", (bad[:4],)).fetchone()
        assert not conn.execute(
            "SELECT 1 FROM faction_history WHERE system_address=? AND source='archive'", (HOME,)
        ).fetchone()
        assert tuple(
            conn.execute(
                "SELECT pp_observed_at,first_seen_at,last_seen_at FROM systems WHERE system_address=8888"
            ).fetchone()
        ) == (None, "", "")
        repo.upsert_system(conn, 8888, "Only report", None, None, None, at)
        assert tuple(
            conn.execute("SELECT first_seen_at,last_seen_at FROM systems WHERE system_address=8888").fetchone()
        ) == (at, at)


def test_an_archive_day_is_replayed_for_the_zone_only(settings: Settings, tmp_path: Path) -> None:
    conn = _database(settings)
    history.track(conn, ALD, settings, RULES, NOW)
    path = tmp_path / "Journal.FSDJump-2026-09-24.jsonl.bz2"
    _archive(
        path,
        [
            _jump(HOME, "Chez Nous", "2026-09-24T10:00:00Z", 0.45, 1),
            _jump(FAR, "Lointain", "2026-09-24T10:05:00Z", 0.30, 0),
            _jump(HOME, "Chez Nous", "2026-09-24T10:20:00Z", 0.45, 1),  # même heure : pas un second échantillon
        ],
    )
    messages, kept, stopped = history.replay(conn, [path], repo.zone_addresses(conn, [ALD]), settings)
    assert (messages, kept, stopped) == (3, 2, False)
    runs = conn.execute(
        "SELECT first_seen_at, last_seen_at, source FROM faction_history WHERE faction = 'M.A. Faction Corp.'"
    )
    assert [tuple(row) for row in runs] == [("2026-09-24T10:00:00Z", "2026-09-24T10:20:00Z", "archive")]
    samples = conn.execute("SELECT observed_at FROM pp_observations WHERE system_address = ?", (HOME,)).fetchall()
    assert [row[0] for row in samples] == ["2026-09-24T10:00:00Z"]
    # l'état courant des factions suit le relevé le plus récent
    current = conn.execute(
        "SELECT influence FROM system_factions WHERE system_address = ? AND faction = 'M.A. Faction Corp.'", (HOME,)
    ).fetchone()
    assert current[0] == 0.45
    conn.close()


def test_an_archive_with_no_matching_system_stops_while_the_file_is_being_read(settings, tmp_path, monkeypatch):
    path = tmp_path / "outside-zone.bz2"
    path.write_bytes(bz2.compress((json.dumps({"message": {"SystemAddress": FAR}}) + "\n").encode() * 1200))
    stop = Event()
    opened = bz2.open

    @contextmanager
    def reading(*args, **kwargs):
        with opened(*args, **kwargs) as handle:

            def lines():
                for index, line in enumerate(handle):
                    if index == 9:
                        stop.set()
                    yield line

            yield lines()

    monkeypatch.setattr(history.bz2, "open", reading)
    with closing(_database(settings)) as conn:
        messages, kept, stopped = history.replay(conn, [path], {HOME}, settings, should_stop=stop.is_set)
        assert stopped and kept == 0 and 10 <= messages < 1200
        assert not conn.in_transaction


def test_replaying_earlier_rosters_preserves_the_current_factions_and_each_distinct_boundary(settings, tmp_path):
    at = "2026-09-24T10:00:00Z"
    later = "2026-09-24T11:00:00Z"
    first = _jump(HOME, "Chez Nous", at, 0.45, 1)
    second = _jump(HOME, "Chez Nous", at, 0.55, 2)
    extended = _jump(HOME, "Chez Nous", later, 0.55, 2)
    earlier = _jump(HOME, "Chez Nous", "2026-09-24T09:00:00Z", 0.45, 1)
    archive = tmp_path / "factions.jsonl.bz2"
    _archive(archive, [extended, first, second, earlier])
    with closing(_database(settings)) as conn:
        history.track(conn, ALD, settings, RULES, NOW)
        newest = _jump(HOME, "Chez Nous", "2026-09-25T08:00:00Z", 0.65, 3)
        newest["Factions"] = newest["Factions"][:1]
        newest["Conflicts"] = []
        repo.apply_many(
            conn, ops_from_journal_event(newest, source="eddn", gateway_at=None, settings=settings, enforce_scope=False)
        )
        snapshots = []
        for _ in range(3):
            assert history.replay(conn, [archive], {HOME}, settings) == (4, 4, False)
            snapshots.append(
                tuple(
                    [tuple(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2")]
                    for table in ("system_factions", "faction_history", "conflict_history", "pp_observations")
                )
            )
        assert snapshots[0] == snapshots[1] == snapshots[2]
        assert [tuple(r) for r in conn.execute("SELECT faction, influence FROM system_factions")] == [
            ("M.A. Faction Corp.", 0.65)
        ]
        assert {
            r[0]
            for r in conn.execute(
                "SELECT influence FROM faction_history WHERE faction=? AND first_seen_at<=? AND last_seen_at>=?",
                ("M.A. Faction Corp.", at, at),
            )
        } == {0.45, 0.55}
        assert {
            r[0]
            for r in conn.execute(
                "SELECT won_days1 FROM conflict_history WHERE first_seen_at<=? AND last_seen_at>=?", (at, at)
            )
        } == {1, 2}
        repo.set_system_factions(conn, HOME, [{"name": "Departed", "government": "Democracy"}], at, "archive")
        assert repo.faction_details(conn, ["Departed"]) == {"Departed": (None, "Democracy")}
        assert not conn.execute("SELECT 1 FROM system_factions WHERE faction='Departed'").fetchone()


def test_retry_keeps_powerplay_samples_and_fills_a_gap_or_a_distinct_state_or_cycle(settings):
    def observation(clock):
        stamp = f"2026-09-24T{clock}:00Z"
        reading = pp_observation_from_event(_jump(HOME, "Chez Nous", stamp, 0.45, 1), source="archive", gateway_at=None)
        assert reading is not None
        return reading

    stream = [observation(clock) for clock in ("10:00", "10:45", "11:30", "14:30")]
    with closing(_database(settings)) as conn:
        assert [repo.record_pp_archive(conn, o) for o in stream] == ["first", "confirmed", "sample", "sample"]
        current = tuple(conn.execute("SELECT * FROM systems WHERE system_address=?", (HOME,)).fetchone())
        assert [repo.record_pp_archive(conn, o) for o in stream] == ["known"] * 4
        extra = [
            observation("12:30"),
            replace(observation("10:15"), powerplay_state="Fortified"),
            replace(observation("10:16"), cycle_id=stream[0].cycle_id + 1),
            replace(observation("10:16"), powerplay_state="Stronghold"),
        ]
        assert [repo.record_pp_archive(conn, o) for o in extra] == ["archive"] * 4
        # The newly recovered state and cycle changes make 10:45 a return to its
        # previous state, where it was previously an ordinary confirmation.
        assert [repo.record_pp_archive(conn, o) for o in stream] == ["known", "archive", "known", "known"]
        assert [repo.record_pp_archive(conn, o) for o in extra + stream] == ["known"] * 8
        assert conn.execute("SELECT COUNT(*) FROM pp_observations").fetchone()[0] == 8
        assert tuple(conn.execute("SELECT * FROM systems WHERE system_address=?", (HOME,)).fetchone()) == current
        assert repo.record_pp_archive(conn, stream[0], 0) == "known"


def test_archive_files_keep_a_return_to_a_previous_state_even_when_the_middle_reading_arrives_last(settings, tmp_path):
    early = _jump(HOME, "Chez Nous", "2026-09-24T10:00:00Z", 0.45, 1)
    returned = dict(early, timestamp="2026-09-24T10:20:00Z")
    middle = dict(early, timestamp="2026-09-24T10:10:00Z", PowerplayState="Fortified")
    files = [tmp_path / f"{name}.bz2" for name in ("jumps", "locations")]
    _archive(files[0], [early, returned])
    _archive(files[1], [middle])
    with closing(_database(settings)) as conn:
        latest = pp_observation_from_event(
            dict(early, timestamp="2026-09-24T12:00:00Z", PowerplayState="Stronghold"), source="eddn", gateway_at=None
        )
        assert latest is not None
        repo.record_pp_observation(conn, latest)
        for _ in range(2):
            assert history.replay(conn, files, {HOME}, settings) == (3, 3, False)
            samples = [
                tuple(r)
                for r in conn.execute("SELECT observed_at,powerplay_state FROM pp_observations ORDER BY observed_at")
            ]
            assert samples == [
                (early["timestamp"], early["PowerplayState"]),
                (middle["timestamp"], middle["PowerplayState"]),
                (returned["timestamp"], returned["PowerplayState"]),
                (latest.observed_at, latest.powerplay_state),
            ]


def test_incomplete_archive_roster_at_the_same_time_preserves_the_direct_reading(settings):
    with closing(_database(settings)) as conn:
        stamp = "2026-09-24T10:00:00Z"
        repo.set_system_factions(conn, HOME, _factions(0.45, 0.55), stamp, "journal")
        before = tuple(conn.execute("SELECT * FROM system_factions WHERE faction='M.A. Faction Corp.'").fetchone())
        repo.set_system_factions(
            conn, HOME, [{"name": "M.A. Faction Corp."}, {"name": "New at this time"}], stamp, "archive"
        )
        assert (
            tuple(conn.execute("SELECT * FROM system_factions WHERE faction='M.A. Faction Corp.'").fetchone()) == before
        )
        assert conn.execute("SELECT 1 FROM system_factions WHERE faction='New at this time'").fetchone()


@pytest.mark.parametrize("reverse", [False, True])
def test_current_factions_follow_one_complete_packet_and_keep_partial_presences(settings, tmp_path, reverse):
    at = "2026-09-24T10:00:00Z"
    live = _jump(HOME, "Test", at, 0.45, 1)
    archived = _jump(HOME, "Test", at, 0.6, 1)
    archived["Factions"][1]["Name"] = "Archive only"
    partial = _jump(HOME, "Test", at, 0.3, 1)
    partial["Factions"] = [{"Name": "Positive only"}, {"Government": "Unknown"}]
    archive = tmp_path / "Journal.FSDJump-2026-09-24.jsonl.bz2"
    _archive(archive, [archived])
    with closing(_database(settings)) as conn:

        def direct(event):
            repo.apply_many(
                conn,
                ops_from_journal_event(
                    event, source="journal", gateway_at=None, settings=settings, enforce_scope=False
                ),
            )

        def replay():
            assert history.replay(conn, [archive], {HOME}, settings) == (1, 1, False)

        def names():
            return {
                row[0] for row in conn.execute("SELECT faction FROM system_factions WHERE system_address=?", (HOME,))
            }

        for _ in range(2):
            if reverse:
                replay()
                direct(partial)
                direct(live)
            else:
                direct(live)
                direct(partial)
                replay()
            assert names() == {"M.A. Faction Corp.", "Voisine Corp", "Positive only"}
        later = _jump(HOME, "Test", "2026-09-24T11:00:00Z", 0.5, 1)
        direct(later)
        replay()
        assert names() == {"M.A. Faction Corp.", "Voisine Corp"}


def test_complete_and_partial_factions_keep_the_same_values_and_state_evidence_in_any_order(conn):
    from emerit.storage import faction_states

    at = "2026-09-24T10:00:00Z"
    faction = {"name": "Shared", "state": "Boom", "active": ["Boom"], "active_observed": True}
    shared = {"name": "Outside", "state": "Bust", "active": ["Bust"], "active_observed": True, "influence": 0.4}
    partial = dict(shared, state="War", active=["War"], influence=0.1)
    packets = [
        ([faction, {"name": "Other"}], "journal", True),
        ([faction, shared], "eddn", True),
        ([partial], "archive", False),
    ]
    for address, ordering in enumerate(permutations(packets), start=200):
        for sequence in (ordering, tuple(reversed(ordering))):
            for rows, source, complete in sequence:
                repo.set_system_factions(conn, address, rows, at, source, complete)
            stored = conn.execute(
                "SELECT faction,source,influence,state FROM system_factions WHERE system_address=? ORDER BY faction",
                (address,),
            ).fetchall()
            assert [tuple(row) for row in stored] == [
                ("Other", "journal", None, "None"),
                ("Outside", "archive", 0.1, "War"),
                ("Shared", "journal", None, "Boom"),
            ]
            proof = faction_states.retained(conn, address)[("Outside", 0, at)]
            assert proof.contested and proof.states == {"Bust", "War"}, [packet[1] for packet in sequence]


def test_equal_source_rosters_and_unknown_legacy_dates(conn):
    at = "2026-09-24T10:00:00Z"
    for address, order in enumerate((("C", "B"), ("B", "C")), start=200):
        conn.execute(
            "INSERT INTO system_factions(system_address,faction,state,observed_at) VALUES(?,'A','War','unknown')",
            (address,),
        )
        repo.set_system_factions(conn, address, [{"name": "False"}], "invalid", "journal", True)
        for name in order * 2:
            repo.set_system_factions(conn, address, [{"name": "A", "state": "Boom"}, {"name": name}], at, "eddn", True)
        assert [
            tuple(row)
            for row in conn.execute(
                "SELECT faction,state FROM system_factions WHERE system_address=? ORDER BY faction", (address,)
            )
        ] == [("A", "Boom"), ("B", "None")]


def test_partial_reports_preserve_individual_chronology_and_duplicate_state_claims(conn):
    from emerit.storage import faction_states

    first, middle, last = (f"2026-09-24T{hour}:00:00Z" for hour in (10, 11, 12))
    for address, reverse in ((200, False), (201, True)):
        repo.set_system_factions(conn, address, [{"name": "Home"}, {"name": "Departing"}], first, "journal", True)
        readings = [
            {"name": "Visitor", "state": state, "active": [state], "active_observed": True} for state in ("Boom", "War")
        ]
        repo.set_system_factions(conn, address, readings[::-1] if reverse else readings, last, "archive", False)
        repo.set_system_factions(conn, address, [{"name": "Home"}, {"name": "Newcomer"}], middle, "eddn", True)
        assert [
            tuple(row)
            for row in conn.execute(
                "SELECT faction,observed_at FROM system_factions WHERE system_address=? ORDER BY faction", (address,)
            )
        ] == [("Home", middle), ("Newcomer", middle), ("Visitor", last)]
        proof = faction_states.retained(conn, address)[("Visitor", 0, last)]
        assert proof.contested and proof.states == {"Boom", "War"}


def test_system_controller_and_roster_are_projected_from_the_same_packet(settings):
    from emerit.sources import spansh

    at = "2026-09-24T10:00:00Z"
    with closing(_database(settings)) as conn:
        for address, reverse in ((HOME, False), (NEIGHBOUR, True)):
            event = _jump(address, "Test", at, 0.45, 1)
            live = ops_from_journal_event(
                event, source="journal", gateway_at=None, settings=settings, enforce_scope=False
            )
            source = dict(
                id64=address,
                name="Test",
                date=at,
                controllingFaction={"name": "Outside", "state": "Bust"},
                factions=[{"name": "Outside", "state": "Bust"}, {"name": "Peer"}],
            )
            dump = spansh.dump_ops(source, settings)
            for ops in (dump, live) if reverse else (live, dump):
                repo.apply_many(conn, ops)
            assert (
                conn.execute("SELECT controlling_faction FROM systems WHERE system_address=?", (address,)).fetchone()[0]
                == event["SystemFaction"]["Name"]
            )
            assert {
                r[0] for r in conn.execute("SELECT faction FROM system_factions WHERE system_address=?", (address,))
            } == {f["Name"] for f in event["Factions"]}


@pytest.mark.parametrize("has_economy", (True, False))
def test_incomplete_controller_cannot_replace_a_tied_complete_controller_or_redate_a_newer_economy(
    settings, has_economy
):
    from emerit.observations import faction_ops

    at = "2026-09-24T10:00:00Z"
    earlier = "2026-09-24T08:00:00Z"
    direct = dict(
        SystemFaction={"Name": "A"},
        Factions=[{"Name": "A", "FactionState": "Boom"}],
        SystemEconomy="$economy_Industrial;",
    )
    partial = dict(
        SystemFaction={"Name": "B", "FactionState": "War"}, Factions=[{"Name": "C"}], SystemEconomy="$economy_Tourism;"
    )
    if not has_economy:
        del direct["SystemEconomy"]
    with closing(_database(settings)) as conn:
        for address, reverse in ((HOME, False), (NEIGHBOUR, True)):
            native = faction_ops(direct, address, at, "journal")
            other = faction_ops(partial, address, at, "eddn")
            for ops in (other, native) if reverse else (native, other):
                repo.apply_many(conn, ops)
            assert tuple(
                conn.execute(
                    "SELECT controlling_faction,faction_state,economy FROM systems WHERE system_address=?", (address,)
                ).fetchone()
            ) == ("A", "Boom", "Industrial" if has_economy else "Tourism")
        repo.apply_many(conn, faction_ops(partial, FAR, at, "eddn"))
        repo.apply_many(
            conn,
            faction_ops(dict(Factions=[{"Name": "C"}], SystemEconomy="$economy_Industrial;"), FAR, earlier, "journal"),
        )
        assert tuple(
            conn.execute("SELECT controlling_faction,economy FROM systems WHERE system_address=?", (FAR,)).fetchone()
        ) == ("B", "Tourism")
        repo.set_system_factions(conn, RIVAL, [{"name": "A"}], "2026-09-24 10:00:00+02", "journal", True)
        repo.set_system_factions(conn, RIVAL, [{"name": "B"}], at, "eddn", True)
        assert tuple(
            conn.execute("SELECT faction,observed_at FROM system_factions WHERE system_address=?", (RIVAL,)).fetchone()
        ) == ("B", at)


@pytest.mark.parametrize("simultaneous", (True, False))
def test_first_archive_confirmation_keeps_a_return_after_a_direct_reading(settings, tmp_path, simultaneous):
    base = _jump(HOME, "Chez Nous", "2026-09-24T10:00:00Z", 0.45, 1)
    with closing(_database(settings)) as conn:

        def direct(clock, state):
            event = dict(base, timestamp=f"2026-09-24T{clock}:00Z", PowerplayState=state)
            reading = pp_observation_from_event(event, source="journal", gateway_at=None)
            assert reading is not None
            repo.record_pp_observation(conn, reading)

        direct("10:00", "Fortified" if simultaneous else "Exploited")
        direct("10:00" if simultaneous else "10:22", "Exploited")
        returned = dict(base, timestamp=f"2026-09-24T10:{'01' if simultaneous else '59'}:00Z")
        older = dict(base, timestamp="2026-09-24T10:07:00Z", PowerplayState="Fortified")
        path = tmp_path / "readings.bz2"
        _archive(path, [returned] if simultaneous else [returned, older])
        for _ in range(2):
            history.replay(conn, [path], {HOME}, settings)
            assert conn.execute("SELECT COUNT(*) FROM pp_observations").fetchone()[0] == 3
            assert (
                conn.execute("SELECT pp_last_sample_at FROM systems WHERE system_address=?", (HOME,)).fetchone()[0]
                == returned["timestamp"]
            )
            assert (
                conn.execute(
                    "SELECT powerplay_state FROM pp_observations WHERE observed_at=?", (returned["timestamp"],)
                ).fetchone()[0]
                == "Exploited"
            )


def test_upgrade_preserves_superseded_archive_presences_and_only_moves_proven_departures(tmp_path, monkeypatch):
    with closing(db.connect(tmp_path / "history.sqlite3")) as conn:
        with monkeypatch.context() as old:
            old.setattr(schema, "SCHEMA_VERSION", 66)
            schema.initialize(conn)
        first, last = "2026-09-23T10:00:00Z", "2026-09-24T10:00:00Z"
        members = [
            (1, "Departed", first, "archive"),
            (1, "Current", last, "journal"),
            (1, "Also current", last, "archive"),
            (2, "Uncertain", first, "archive"),
            (2, "Unknown source", last, "unknown"),
            (3, "Uncertain date", "unknown", "archive"),
            (3, "Current", last, "eddn"),
            (4, "Uncertain origin", first, None),
            (4, "Current", last, "spansh"),
        ]
        conn.executemany(
            "INSERT INTO system_factions (system_address,faction,observed_at,source,influence,state,"
            " active_states,pending_states,recovering_states,active_states_observed,faction_key)"
            " VALUES (?,?,?,?,0.123456789,NULL,'[ ]','[]',NULL,NULL,'legacy-key')",
            members,
        )
        original = sorted(tuple(row) for row in conn.execute("SELECT * FROM system_factions"))

        def deny_move(action, table, *_):
            return (
                sqlite3.SQLITE_DENY
                if action == sqlite3.SQLITE_DELETE and table == "system_factions"
                else sqlite3.SQLITE_OK
            )

        conn.set_authorizer(deny_move)
        try:
            with pytest.raises(sqlite3.DatabaseError):
                schema.initialize(conn)
        finally:
            conn.set_authorizer(None)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 66
        assert not conn.execute("SELECT 1 FROM sqlite_schema WHERE name='superseded_faction_presences'").fetchone()
        assert sorted(tuple(row) for row in conn.execute("SELECT * FROM system_factions")) == original
        schema.migrate_v67(conn)
        schema.migrate_v67(conn)
        schema.initialize(conn)
        moved = [tuple(row) for row in conn.execute("SELECT * FROM superseded_faction_presences")]
        assert moved == [row for row in original if row[1] == "Departed"]
        assert sorted(moved + [tuple(row) for row in conn.execute("SELECT * FROM system_factions")]) == original
        assert not conn.execute("SELECT 1 FROM faction_history").fetchone()


def test_catch_up_fetches_each_missing_day_once(settings: Settings) -> None:
    conn = _database(settings)
    settings = replace(settings, archive_days=2, http_min_interval_seconds=0.0)
    history.track(conn, ALD, settings, RULES, NOW)
    payload = bz2.compress(
        (
            json.dumps({"message": _jump(HOME, "Chez Nous", "2026-09-23T10:00:00Z", 0.45, 1), "header": {}}) + "\n"
        ).encode("utf-8")
    )
    requested: list[str] = []

    def opener(request: Any, _timeout: float) -> Any:
        requested.append(request.full_url)
        if "2026-09-24" in request.full_url:  # la veille n'est pas encore publiée
            raise urllib.error.HTTPError(request.full_url, 404, "absent", {}, None)  # type: ignore[arg-type]
        return _RangeResponse(request, payload)

    log: list[dict[str, Any]] = []
    client = HttpClient(settings, opener=opener, request_log=log.append, sleep=lambda _s: None)
    report = history.catch_up(conn, client, settings, today=date(2026, 9, 25))
    assert report.days == ["2026-09-23"] and report.missing == ["2026-09-24"]
    assert requested[0] == "https://edgalaxydata.space/EDDN/2026-09/Journal.FSDJump-2026-09-23.jsonl.bz2"
    assert len(requested) == 4  # trois fichiers du 23, puis le premier du 24, absent
    assert all(entry["host"] == "edgalaxydata.space" for entry in log)
    # au passage suivant, la journée faite ne se retélécharge pas ; celle qui manquait est retentée
    requested.clear()
    history.catch_up(conn, client, settings, today=date(2026, 9, 25))
    assert requested == ["https://edgalaxydata.space/EDDN/2026-09/Journal.FSDJump-2026-09-24.jsonl.bz2"]
    assert "1 journée d’archives rejouée" in report.summary() and "2026-09-24" in report.summary()
    assert "edgalaxydata.space" in ALLOWED_HOSTS
    conn.close()


def _cached_file(settings, day, event, messages):
    folder = settings.data_dir / history.ARCHIVE_DIR / day.isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / history.archive_url(day, event).rsplit("/", 1)[-1]
    _archive(path, messages)
    return path


def _no_download(*_args, **_kwargs):
    pytest.fail("An admitted day must use local files only")


def _opened_archives(monkeypatch):
    opened = []
    read = history._archive_lines

    def opening(path, unreadable, checks):
        opened.append(path.name)
        return read(path, unreadable, checks)

    monkeypatch.setattr(history, "_archive_lines", opening)
    return opened


def test_a_new_zone_skips_disjoint_files_and_combines_matching_siblings(settings, monkeypatch):
    settings = replace(settings, archive_days=1)
    day = NOW.date() - timedelta(days=1)
    client = HttpClient(settings, opener=_no_download)
    with closing(_database(settings)) as conn:
        history.track(conn, ALD, settings, RULES, NOW)
        paths = []
        for minute, event in enumerate(history.ARCHIVE_EVENTS):
            messages = [_jump(HOME, "Home", f"{day}T10:00:00Z", 0.5, 1)]
            if minute < 2:
                messages.append(_jump(FAR, "Far", f"{day}T11:0{minute}:00Z", 0.6, 1))
            paths.append(_cached_file(settings, day, event, messages))
        first = history.catch_up(conn, client, settings, today=NOW.date())
        assert (first.messages, first.kept, first.days) == (5, 3, [day.isoformat()])
        opened = _opened_archives(monkeypatch)
        history.update_zone(conn, ALD, RULES, NOW, extra=(FAR,))
        partial = history.catch_up(conn, client, settings, today=NOW.date())
        assert opened == [p.name for p in paths[:2]]
        assert (partial.local_files, partial.local_kept, partial.pending_days) == (3, 2, 0)
        assert conn.execute("SELECT COUNT(*) FROM faction_history WHERE system_address=?", (FAR,)).fetchone()[0] == 2
        history.update_zone(conn, ALD, RULES, NOW, extra=(FAR, 9001))
        opened.clear()
        second = history.catch_up(conn, client, settings, today=NOW.date())
        assert (opened, second.local_files, second.local_kept, second.pending_days) == ([], 3, 0, 0)
        assert tuple(conn.execute("SELECT messages,kept FROM archive_days").fetchone()) == (5, 3)
        conn.execute("DELETE FROM archive_days")
        ordinary = history.catch_up(conn, client, settings, today=NOW.date())
        assert (opened, ordinary.messages, ordinary.kept) == ([p.name for p in paths], 5, 5)


@pytest.mark.parametrize("failure", ("damaged", "oversized", "capacity", "unwritable", "unreadable"))
def test_an_unavailable_or_damaged_archive_index_falls_back_to_the_file(settings, monkeypatch, failure):
    import zlib

    settings = replace(settings, archive_days=1)
    day = NOW.date() - timedelta(days=1)
    client = HttpClient(settings, opener=_no_download)
    with closing(_database(settings)) as conn:
        history.track(conn, ALD, settings, RULES, NOW)
        for event in history.ARCHIVE_EVENTS:
            messages = [_jump(address, "System", f"{day}T11:00:00Z", 0.6, 1) for address in (HOME, FAR)]
            path = _cached_file(settings, day, event, messages if event == "FSDJump" else [])
            if event == "FSDJump":
                first_path = path
        if failure == "unwritable":
            conn.execute(
                "CREATE TEMP TRIGGER fail_index BEFORE INSERT ON archive_file_indexes"
                " BEGIN SELECT raise(ROLLBACK,'index unavailable'); END"
            )
        if failure == "capacity":
            monkeypatch.setattr(archive_index, "MAX_ADDRESSES", 1)
        assert history.catch_up(conn, client, settings, today=NOW.date()).days == [day.isoformat()]
        if failure == "unreadable":

            def deny_index(action, table, *_):
                if table == "archive_file_indexes" and action == sqlite3.SQLITE_READ:
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            conn.set_authorizer(deny_index)
        if failure == "damaged":
            conn.execute(
                "UPDATE archive_file_indexes SET payload=? WHERE name=?", (zlib.compress(b""), first_path.name)
            )
        elif failure == "oversized":
            monkeypatch.setattr(archive_index, "MAX_ADDRESSES", 2)
            source = archive_index.file_digest(first_path)
            payload = zlib.compress(b"0" * 24)
            conn.execute(
                "UPDATE archive_file_indexes SET payload=?,seal=? WHERE name=?",
                (payload, archive_index._seal(source, payload), first_path.name),
            )
        opened = _opened_archives(monkeypatch)
        history.update_zone(conn, ALD, RULES, NOW, extra=(FAR,))
        check = history.catch_up(conn, client, settings, today=NOW.date())
        assert first_path.name in opened and (check.local_files, check.local_kept, check.pending_days) == (3, 1, 0)
        assert conn.execute("SELECT COUNT(*) FROM faction_history WHERE system_address=?", (FAR,)).fetchone()[0] == 2


@pytest.mark.parametrize("replacement", ("between_passes", "before_receipt", "at_receipt"))
def test_replacing_archive_content_with_the_same_size_and_date_keeps_the_new_reading_due(
    settings, replacement, monkeypatch
):
    settings = replace(settings, archive_days=1)
    day = NOW.date() - timedelta(days=1)
    client = HttpClient(settings, opener=_no_download)
    with closing(_database(settings)) as conn:
        history.track(conn, ALD, settings, RULES, NOW)
        repo.record_archive_day(conn, day.isoformat(), ALD, NOW.isoformat(), 10, 1)
        history.update_zone(conn, ALD, RULES, NOW, extra=(FAR,))
        path = _cached_file(settings, day, "FSDJump", [])

        def pad():
            with path.open("ab") as stream:
                stream.write(b"#" * (4096 - path.stat().st_size))

        pad()
        stamp = path.stat()
        first = history.catch_up(conn, client, settings, today=NOW.date())
        assert (first.local_files, first.local_kept, first.pending_days) == (1, 0, 1)

        def change():
            _archive(path, [_jump(FAR, "Far", f"{day}T12:00:00Z", 0.5, 1)])
            pad()
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            assert (path.stat().st_size, path.stat().st_mtime_ns) == (stamp.st_size, stamp.st_mtime_ns)

        if replacement == "between_passes":
            change()
            new = history.catch_up(conn, client, settings, today=NOW.date())
            assert (new.local_kept, new.pending_days) == (1, 1)
        for event in history.ARCHIVE_EVENTS[1:]:
            _cached_file(settings, day, event, [])
        if replacement == "before_receipt":
            verify = archive_index.hold_verified

            def replace_before_read(handles, candidate, digest):
                if candidate == path:
                    change()
                return verify(handles, candidate, digest)

            with monkeypatch.context() as replacing:
                replacing.setattr(archive_index, "hold_verified", replace_before_read)
                outdated = history.catch_up(conn, client, settings, today=NOW.date())
            assert (outdated.local_files, outdated.local_kept, outdated.pending_days) == (2, 0, 1)
        if replacement == "at_receipt":

            @contextmanager
            def replacing_writer(stage):
                if stage == "zone_receipt":
                    if os.name == "nt":
                        with pytest.raises(PermissionError):
                            change()
                    else:
                        change()
                yield conn

            outdated = history.catch_up(conn, client, settings, today=NOW.date(), writer=replacing_writer)
            if os.name == "nt":
                assert (outdated.local_files, outdated.local_kept, outdated.pending_days) == (3, 0, 0)
                change()
                archive_zones.schedule(conn, ALD, day.isoformat(), {FAR})
            else:
                assert (outdated.local_files, outdated.local_kept, outdated.pending_days) == (2, 0, 1)
        complete = history.catch_up(conn, client, settings, today=NOW.date())
        assert (complete.local_files, complete.local_kept, complete.pending_days) == (3, 1, 0)
        assert conn.execute("SELECT COUNT(*) FROM faction_history WHERE system_address=?", (FAR,)).fetchone()[0] == 2


@pytest.mark.parametrize("entry", ("window", "command"))
def test_a_zone_added_offline_recovers_its_local_files_after_restart(settings, monkeypatch, capsys, caplog, entry):
    from emerit.app.engine import AppEngine
    from emerit.cli import EXIT_OFFLINE

    settings = replace(settings, archive_days=1, jobs_enabled=False, update_check=False, eddn_enabled=False)
    day = NOW.date() - timedelta(days=1)
    with closing(_database(settings)) as conn:
        history.track(conn, ALD, settings, RULES, NOW)
        repo.record_archive_day(conn, day.isoformat(), ALD, NOW.isoformat(), 20, 3)
        repo.set_strategy_target(conn, "perso", str(FAR), "Lointain", NOW.isoformat(), system_address=FAR)
    for event in history.ARCHIVE_EVENTS:
        _cached_file(
            settings, day, event, [_jump(FAR, "Lointain", f"{day}T11:00:00Z", 0.4, 1)] if event == "Location" else []
        )
    monkeypatch.setattr(HttpClient, "download", _no_download)
    assert cmd_history(replace(settings, offline_mode=True), "catch-up", now=NOW) == EXIT_OFFLINE
    with closing(db.connect_readonly(settings.db_path)) as conn:
        assert json.loads(conn.execute("SELECT addresses FROM archive_zone_replays").fetchone()[0]) == [FAR]
        assert not conn.execute("SELECT 1 FROM faction_history WHERE system_address=?", (FAR,)).fetchone()
    caplog.set_level(logging.INFO, logger="emerit.history")
    if entry == "command":
        assert cmd_history(replace(settings, offline_mode=False), "catch-up", now=NOW) == 0
        summary = capsys.readouterr().out
    else:
        engine = AppEngine(
            replace(settings, offline_mode=False), enable_journal=False, enable_eddn=False, clock=lambda: NOW
        )
        engine.start()
        try:
            summary = engine._job_history()
        finally:
            engine.stop()
    assert "3" in summary
    batches = [r.getMessage() for r in caplog.records if r.msg.startswith("archive_batch ")]
    if entry == "window":
        assert batches and all("status=committed" in line for line in batches)
        assert len({line.split()[1] for line in batches}) == 1
    else:
        assert not batches
    with closing(db.connect_readonly(settings.db_path)) as conn:
        assert not conn.execute("SELECT 1 FROM archive_zone_replays").fetchone()
        assert conn.execute("SELECT COUNT(*) FROM faction_history WHERE system_address=?", (FAR,)).fetchone()[0] == 2
        assert tuple(conn.execute("SELECT messages,kept FROM archive_days").fetchone()) == (20, 3)


def test_an_upgraded_partial_zone_receipt_verifies_its_old_file_before_reusing_it(settings, monkeypatch):
    settings = replace(settings, archive_days=1)
    day = NOW.date() - timedelta(days=1)
    with closing(db.connect(settings.db_path)) as conn:
        with monkeypatch.context() as old:
            old.setattr(schema, "SCHEMA_VERSION", 70)
            schema.initialize(conn)
        repo.set_tracked_power(conn, ALD, "selected", True, NOW.isoformat())
        repo.replace_tracked_zone(conn, ALD, {FAR: 0.0}, NOW.isoformat())
        repo.record_archive_day(conn, day.isoformat(), ALD, NOW.isoformat(), 10, 0)
        archive_zones.schedule(conn, ALD, day.isoformat(), {FAR})
        conn.execute("UPDATE archive_zone_replays SET read_mask=1")
        _cached_file(settings, day, "FSDJump", [_jump(FAR, "Far", f"{day}T11:00:00Z", 0.6, 1)])
        schema.migrate_v71(conn)
        client = HttpClient(settings, opener=_no_download)
        first = history.catch_up(conn, client, settings, today=NOW.date())
        assert (first.local_files, first.local_kept, first.pending_days) == (1, 1, 1)
        schema.migrate_v71(conn)
        schema.initialize(conn)
        second = history.catch_up(conn, client, settings, today=NOW.date())
        assert (second.local_files, second.local_kept, second.pending_days) == (0, 0, 1)
        assert conn.execute("SELECT COUNT(*) FROM archive_file_indexes").fetchone()[0] == 1


@pytest.mark.parametrize("failure", ("begin", "apply", "commit"))
def test_archive_batch_diagnostics_follow_the_transaction_and_release_the_writer(settings, failure, caplog):
    from emerit.app import ranking_diagnostics

    with closing(db.connect(settings.db_path)) as conn, closing(db.connect(settings.db_path)) as other:
        conn.execute("CREATE TABLE allowed (value INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO allowed VALUES (2)")
        conn.execute("CREATE TABLE readings (value INTEGER UNIQUE REFERENCES allowed DEFERRABLE INITIALLY DEFERRED)")
        conn.execute("PRAGMA busy_timeout=0")
        active = []

        @contextmanager
        def writing():
            active.append(conn.in_transaction)
            try:
                yield
            finally:
                active.append(conn.in_transaction)

        def write(target, value):
            target.execute("INSERT INTO readings VALUES (?)", (value,))

        caplog.set_level(logging.INFO, logger="emerit.history")
        with history.monitor_batches("synthetic", writing, ranking_diagnostics.info):
            if failure == "begin":
                other.execute("BEGIN IMMEDIATE")
            with pytest.raises(sqlite3.Error):
                history._apply(conn, [(write, (1,))] * (2 if failure == "apply" else 1))
            if other.in_transaction:
                other.execute("ROLLBACK")
            assert active == ([] if failure == "begin" else [True, False])
            assert conn.execute("SELECT COUNT(*) FROM readings").fetchone()[0] == 0
            history._apply(conn, [(write, (2,))])
        assert active[-2:] == [True, False]
        assert conn.execute("SELECT value FROM readings").fetchone()[0] == 2
        events = [
            dict(v.split("=", 1) for v in r.getMessage().split()[1:])
            for r in caplog.records
            if r.msg.startswith("archive_batch ")
        ]
        assert [e["batch"] for e in events] == ["1", "2"]
        assert events[0]["failed_phase"] == failure
        assert events[0]["status"] == ("failed" if failure == "begin" else "rolled_back")
        assert events[1]["status"] == "committed" and events[1]["admitted"] == events[1]["offered"] == "1"
        assert all(float(events[1][phase + "_ms"]) >= 0 for phase in ("begin", "admission", "apply", "commit"))


def test_a_failed_diagnostic_handler_preserves_the_archive_result(settings, monkeypatch):
    from contextlib import nullcontext

    from emerit.app import ranking_diagnostics

    def unavailable(*_args):
        raise OSError("synthetic unavailable log")

    monkeypatch.setattr(ranking_diagnostics.log, "info", unavailable)
    with (
        closing(db.connect(settings.db_path)) as conn,
        history.monitor_batches("synthetic", nullcontext, ranking_diagnostics.info),
    ):
        conn.execute("CREATE TABLE readings (value INTEGER UNIQUE)")
        ops = [(lambda target: target.execute("INSERT INTO readings VALUES (1)"), ())]
        history._apply(conn, ops)
        with pytest.raises(sqlite3.IntegrityError):
            history._apply(conn, ops)
        assert not conn.in_transaction
        assert conn.execute("SELECT COUNT(*) FROM readings").fetchone()[0] == 1


def test_local_siblings_share_game_time_and_an_unreadable_file_stays_due(settings):
    from emerit import i18n

    day = NOW.date() - timedelta(days=1)
    settings = replace(settings, archive_days=1)
    client = HttpClient(settings, opener=_no_download)
    with closing(_database(settings)) as conn:
        history.track(conn, ALD, settings, RULES, NOW)
        repo.record_archive_day(conn, day.isoformat(), ALD, NOW.isoformat(), 10, 1)
        history.update_zone(conn, ALD, RULES, NOW, extra=(FAR,))

        def reading(minute, state):
            return _jump(FAR, "Lointain", f"{day}T10:{minute}:00Z", 0.5, 1) | {"PowerplayState": state}

        _cached_file(settings, day, "FSDJump", [reading("00", "Exploited"), reading("20", "Exploited")])
        broken = _cached_file(settings, day, "Location", [])
        broken.write_bytes(b"truncated")
        carrier = broken.with_name(history.archive_url(day, "CarrierJump").rsplit("/", 1)[-1])
        carrier.with_name(carrier.name + ".part").write_bytes(b"partial")
        first = history.catch_up(conn, client, settings, today=NOW.date())
        assert (first.local_files, first.pending_days, first.downloaded) == (1, 1, 0)
        assert "archive" in first.summary(i18n.lang("en")).lower()
        assert conn.execute("SELECT read_mask FROM archive_zone_replays").fetchone()[0] == 1
        _cached_file(settings, day, "Location", [reading("10", "Fortified")])
        second = history.catch_up(conn, client, settings, today=NOW.date())
        assert (second.local_files, second.pending_days) == (2, 1)
        stable = history.catch_up(conn, client, settings, today=NOW.date())
        assert (stable.local_files, stable.pending_days) == (0, 1)
        assert stable.summary() != history.CatchUpReport().summary()
        _cached_file(settings, day, "CarrierJump", [])
        last = history.catch_up(conn, client, settings, today=NOW.date())
        assert (last.local_files, last.pending_days) == (3, 0)
        assert [
            row[0]
            for row in conn.execute(
                "SELECT powerplay_state FROM pp_observations WHERE system_address=? ORDER BY observed_at", (FAR,)
            )
        ] == ["Exploited", "Fortified", "Exploited"]


@pytest.mark.parametrize("original_day", (True, False))
def test_a_zone_change_during_replay_keeps_the_new_member_due(settings, original_day):
    day = NOW.date() - timedelta(days=1)
    settings = replace(settings, archive_days=1)
    client = HttpClient(settings, opener=_no_download)
    newcomer = 9001
    with closing(_database(settings)) as owner, closing(db.connect_readonly(settings.db_path)) as reader:
        history.track(owner, ALD, settings, RULES, NOW)
        if not original_day:
            repo.record_archive_day(owner, day.isoformat(), ALD, NOW.isoformat(), 1, 1)
            history.update_zone(owner, ALD, RULES, NOW, extra=(FAR,))
        for event in history.ARCHIVE_EVENTS:
            _cached_file(
                settings,
                day,
                event,
                [_jump(address, "System", f"{day}T11:00:00Z", 0.4, 1) for address in (HOME, FAR, newcomer)]
                if event == "FSDJump"
                else [],
            )
        stage_to_change = "complete_day" if original_day else "zone_receipt"

        @contextmanager
        def writer(stage):
            if stage == stage_to_change:
                history.update_zone(owner, ALD, RULES, NOW, extra=(FAR, newcomer))
            yield owner

        first = history.catch_up(reader, client, settings, today=NOW.date(), writer=writer)
        assert first.pending_days == 1
        assert not reader.execute("SELECT 1 FROM faction_history WHERE system_address=?", (newcomer,)).fetchone()
        assert json.loads(reader.execute("SELECT addresses FROM archive_zone_replays").fetchone()[0]) == [FAR, newcomer]
        second = history.catch_up(owner, client, settings, today=NOW.date())
        assert second.pending_days == 0 and second.local_files == 3
        assert (
            reader.execute("SELECT COUNT(*) FROM faction_history WHERE system_address=?", (newcomer,)).fetchone()[0]
            == 2
        )


def test_old_archive_days_are_replayed_then_dropped(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """Trente journées lues pour l'historique, mais seules les plus récentes restent en cache (D156)."""
    conn = _database(settings)
    settings = replace(settings, archive_days=4, http_min_interval_seconds=0.0)
    monkeypatch.setattr(history, "CACHE_DAYS", 2)
    history.track(conn, ALD, settings, RULES, NOW)
    payload = bz2.compress(
        (
            json.dumps({"message": _jump(HOME, "Chez Nous", "2026-09-21T10:00:00Z", 0.45, 1), "header": {}}) + "\n"
        ).encode("utf-8")
    )
    client = HttpClient(
        settings, opener=lambda request, _timeout: _RangeResponse(request, payload), sleep=lambda _s: None
    )
    report = history.catch_up(conn, client, settings, today=date(2026, 9, 25))
    assert report.days == ["2026-09-21", "2026-09-22", "2026-09-23", "2026-09-24"]
    cache = settings.data_dir / history.ARCHIVE_DIR
    assert sorted(folder.name for folder in cache.iterdir()) == ["2026-09-23", "2026-09-24"]
    assert repo.archive_days_done(conn, ALD) == {"2026-09-21", "2026-09-22", "2026-09-23", "2026-09-24"}
    kept = conn.execute("SELECT COUNT(*) FROM faction_history WHERE system_address = ?", (HOME,)).fetchone()[0]
    assert kept >= 1  # rejouées avant d'être effacées
    conn.close()


def test_a_file_fetched_for_one_power_also_covers_another_powers_new_system_before_expiry(settings):
    settings = replace(settings, archive_days=1, http_min_interval_seconds=0)
    other = "Li Yong-Rui"
    day = NOW.date() - timedelta(days=1)
    addition = 9010
    payload = bz2.compress(
        (json.dumps({"message": _jump(addition, "Outside", f"{day}T10:00:00Z", 0.5, 1)}) + "\n").encode()
    )
    calls = []

    def opener(request, _timeout):
        calls.append(request.full_url)
        return _RangeResponse(request, payload)

    with closing(_database(settings)) as conn:
        history.track(conn, ALD, settings, RULES, NOW)
        history.track(conn, other, settings, RULES, NOW, confirmed=True)
        repo.record_archive_day(conn, day.isoformat(), ALD, NOW.isoformat(), 100, 1)
        history.update_zone(conn, ALD, RULES, NOW, extra=(addition,))
        report = history.catch_up(conn, HttpClient(settings, opener=opener), settings, today=NOW.date())
        assert report.days == [day.isoformat()] and report.pending_days == 0
        assert len(calls) == 3 and len(set(calls)) == 3
        assert (
            conn.execute("SELECT COUNT(*) FROM faction_history WHERE system_address=?", (addition,)).fetchone()[0] == 2
        )
        receipts = {r["power"]: r["kept"] for r in conn.execute("SELECT power,kept FROM archive_days")}
        assert receipts == {ALD: 1, other: 0}


def test_an_earlier_partial_receipt_cannot_undo_a_later_one_or_close_disjoint_files(settings):
    settings = replace(settings, archive_days=1)
    client = HttpClient(settings, opener=_no_download)
    day = NOW.date() - timedelta(days=1)
    with closing(_database(settings)) as conn:
        history.track(conn, ALD, settings, RULES, NOW)
        repo.record_archive_day(conn, day.isoformat(), ALD, NOW.isoformat(), 10, 1)
        history.update_zone(conn, ALD, RULES, NOW, extra=(FAR,))
        first = _cached_file(settings, day, "FSDJump", [])

        @contextmanager
        def second_reader(stage):
            if stage == "zone_receipt":
                _cached_file(settings, day, "Location", [])
                result = history.catch_up(conn, client, settings, today=NOW.date())
                assert result.local_files == 2 and result.pending_days == 1
            yield conn

        history.catch_up(conn, client, settings, today=NOW.date(), writer=second_reader)
        assert conn.execute("SELECT read_mask FROM archive_zone_replays").fetchone()[0] == 3
        first.unlink()
        _cached_file(settings, day, "CarrierJump", [])
        assert history.catch_up(conn, client, settings, today=NOW.date()).pending_days == 1
        assert conn.execute("SELECT read_mask FROM archive_zone_replays").fetchone()[0] == 7
        _cached_file(settings, day, "FSDJump", [])
        last = history.catch_up(conn, client, settings, today=NOW.date())
        assert last.local_files == 3 and last.pending_days == 0


@pytest.mark.parametrize("stop_stage", ("observations", "zone_receipt"))
def test_a_partially_written_local_replay_survives_shutdown_and_resumes_without_downloading(settings, stop_stage):
    settings = replace(settings, archive_days=1)
    day = NOW.date() - timedelta(days=1)
    client = HttpClient(settings, opener=_no_download)
    with closing(_database(settings)) as conn:
        history.track(conn, ALD, settings, RULES, NOW)
        repo.record_archive_day(conn, day.isoformat(), ALD, NOW.isoformat(), 10, 1)
        history.update_zone(conn, ALD, RULES, NOW, extra=(FAR,))
        for event in history.ARCHIVE_EVENTS:
            _cached_file(settings, day, event, [_jump(FAR, "Test", f"{day}T10:00:00Z", 0.5, 1)])
        stop = Event()

        @contextmanager
        def writer(stage):
            if stage == stop_stage:
                stop.set()
            yield conn

        partial = history.catch_up(conn, client, settings, today=NOW.date(), writer=writer, should_stop=stop.is_set)
        assert partial.interrupted and partial.pending_days == 1
        assert conn.execute("SELECT read_mask FROM archive_zone_replays").fetchone()[0] == 0
    with closing(db.connect(settings.db_path)) as conn:
        final = history.catch_up(conn, client, settings, today=NOW.date())
        assert final.pending_days == 0 and final.local_files == 3
        assert conn.execute("SELECT COUNT(*) FROM pp_observations WHERE system_address=?", (FAR,)).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM faction_history WHERE system_address=?", (FAR,)).fetchone()[0] == 2


def test_retiring_a_power_stops_further_downloads_and_preserves_previous_history(settings):
    settings = replace(settings, archive_days=3, http_min_interval_seconds=0)
    other = "Li Yong-Rui"
    payload = bz2.compress(b"")
    calls = []
    with closing(_database(settings)) as conn:
        history.track(conn, other, settings, RULES, NOW, confirmed=True)
        repo.record_faction_history(conn, RIVAL, _factions(0.4, 0.6), "Rivale", [], "2026-09-20T00:00:00Z", "eddn")

        def opener(request, _timeout):
            calls.append(request.full_url)
            history.untrack(conn, other, settings, NOW)
            return _RangeResponse(request, payload)

        report = history.catch_up(conn, HttpClient(settings, opener=opener), settings, today=NOW.date(), powers=[other])
        assert not report.days and not report.missing and len(calls) == 1
        assert not repo.archive_days_done(conn, other)
        assert conn.execute("SELECT count(*) FROM faction_history").fetchone()[0] == 2


def test_two_collectors_share_one_partial_download_and_publish_one_complete_day(settings):
    settings = replace(settings, archive_days=1, http_min_interval_seconds=0)
    day = NOW.date() - timedelta(days=1)
    with closing(_database(settings)) as conn:
        history.track(conn, ALD, settings, RULES, NOW)
    first_file, resume = Event(), Event()
    requests = []
    payload = bz2.compress((json.dumps({"message": _jump(HOME, "Home", f"{day}T11:00:00Z", 0.5, 1)}) + "\n").encode())

    def download(request, _timeout):
        requests.append(request.full_url)
        if len(requests) == 1:
            first_file.set()
            assert resume.wait(15)
        return _RangeResponse(request, payload)

    def run(opener):
        with closing(db.connect(settings.db_path)) as conn:
            return history.catch_up(conn, HttpClient(settings, opener=opener), settings, today=NOW.date())

    with ThreadPoolExecutor(max_workers=1) as pool:
        active = pool.submit(run, download)
        try:
            assert first_file.wait(15)
            waiting = run(_no_download)
            assert waiting.pending_days == 1 and not waiting.days
        finally:
            resume.set()
        assert active.result(timeout=15).days == [day.isoformat()]
    assert len(requests) == len(set(requests)) == 3
    assert not run(_no_download).pending_days


def test_a_retired_scope_cannot_write_through_another_powers_overlapping_zone(settings):
    settings = replace(settings, archive_days=1)
    day = NOW.date() - timedelta(days=1)
    other = "Li Yong-Rui"
    with closing(_database(settings)) as conn:
        history.track(conn, ALD, settings, RULES, NOW)
        history.track(conn, other, settings, RULES, NOW, confirmed=True)
        repo.record_archive_day(conn, day.isoformat(), ALD, NOW.isoformat(), 100, 1)
        history.update_zone(conn, ALD, RULES, NOW, extra=(FAR,))
        assert FAR in repo.zone_addresses(conn, [other])
        for event in history.ARCHIVE_EVENTS:
            _cached_file(settings, day, event, [_jump(FAR, "Test", f"{day}T10:00:00Z", 0.5, 1)])

        @contextmanager
        def writer(stage):
            if stage == "observations":
                history.update_zone(conn, ALD, RULES, NOW)
            yield conn

        result = history.catch_up(
            conn, HttpClient(settings, opener=_no_download), settings, today=NOW.date(), powers=[ALD], writer=writer
        )
        assert result.pending_days == 0
        for table in ("pp_observations", "faction_history", "conflict_history", "system_factions"):
            assert conn.execute(f"SELECT count(*) FROM {table} WHERE system_address=?", (FAR,)).fetchone()[0] == 0


def test_an_older_zone_computation_cannot_overwrite_a_same_second_reactivation(settings, monkeypatch):
    other = "Li Yong-Rui"
    with closing(_database(settings)) as conn:
        history.track(conn, other, settings, RULES, NOW, confirmed=True)
        real_compute = history.compute_zone

        def superseded(*args):
            with monkeypatch.context() as nested:
                nested.setattr(history, "compute_zone", lambda *_: {RIVAL: 0.0, NEIGHBOUR: 10.0})
                history.untrack(conn, other, settings, NOW)
                history.track(conn, other, settings, RULES, NOW, confirmed=True)
            return real_compute(*args)

        monkeypatch.setattr(history, "compute_zone", superseded)
        assert history.update_zone(conn, other, RULES, NOW) == (2, set())
        assert repo.zone_addresses(conn, [other]) == {RIVAL, NEIGHBOUR}


def test_upgrading_previous_receipts_limits_repair_to_active_computed_powers_and_the_current_window(
    tmp_path, monkeypatch
):
    from emerit import archive_zones

    with closing(db.connect(tmp_path / "zones.sqlite3")) as conn:
        with monkeypatch.context() as old:
            old.setattr(schema, "SCHEMA_VERSION", 67)
            schema.initialize(conn)
        for power, active, computed in (
            (ALD, 1, NOW.isoformat()),
            ("untracked", 0, NOW.isoformat()),
            ("uncomputed", 1, None),
        ):
            conn.execute(
                "INSERT INTO tracked_powers(power,origin,active,tracked_since,zone_computed_at) VALUES (?,?,?,?,?)",
                (power, "selected", active, NOW.isoformat(), computed),
            )
            for delta in range(1, 31):
                repo.record_archive_day(
                    conn, (NOW.date() - timedelta(days=delta)).isoformat(), power, NOW.isoformat(), 100, 0
                )

        def deny_queue(action, name, *_):
            return (
                sqlite3.SQLITE_DENY
                if action == sqlite3.SQLITE_INSERT and name == "archive_zone_replays"
                else sqlite3.SQLITE_OK
            )

        conn.set_authorizer(deny_queue)
        try:
            with pytest.raises(sqlite3.DatabaseError):
                schema.initialize(conn)
        finally:
            conn.set_authorizer(None)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 67
        assert not conn.execute(
            "SELECT 1 FROM pragma_table_info('tracked_powers') WHERE name='zone_revision'"
        ).fetchone()
        schema.migrate_v68(conn)
        rows = conn.execute("SELECT power,addresses,read_mask,generation FROM archive_zone_replays").fetchall()
        assert len(rows) == 14 and all(tuple(r)[:3] == (ALD, None, 0) for r in rows)
        assert len({r[3] for r in rows}) == 14
        conn.execute("UPDATE archive_zone_replays SET addresses='[1001]',read_mask=1 WHERE power=?", (ALD,))
        partial = list(conn.execute("SELECT * FROM archive_zone_replays ORDER BY power,day"))
        conn.execute("PRAGMA user_version=67")
        schema.migrate_v68(conn)
        assert list(conn.execute("SELECT * FROM archive_zone_replays ORDER BY power,day")) == partial
        assert (
            len(
                archive_zones.pending(conn, [ALD], (NOW.date() - timedelta(days=2)).isoformat(), NOW.date().isoformat())
            )
            == 2
        )
        conn.execute("DELETE FROM archive_zone_replays")
        schema.migrate_v68(conn)
        schema.initialize(conn)
        assert not conn.execute("SELECT 1 FROM archive_zone_replays").fetchone()
        assert conn.execute("SELECT COUNT(*) FROM archive_days").fetchone()[0] == 90


def test_upgrading_price_evidence_queues_cached_days_once_and_revokes_an_older_reader(settings, monkeypatch):
    from emerit import archive_zones

    with closing(db.connect(settings.db_path)) as conn:
        with monkeypatch.context() as old:
            old.setattr(schema, "SCHEMA_VERSION", 68)
            schema.initialize(conn)
        conn.execute(
            "INSERT INTO tracked_powers(power,origin,active,tracked_since,zone_computed_at)"
            " VALUES (?,'selected',1,?,?)",
            (ALD, NOW.isoformat(), NOW.isoformat()),
        )
        conn.execute("INSERT INTO tracked_zone VALUES (?,?,0)", (ALD, HOME))
        stamp = NOW.isoformat()
        for hour in (1, 2):
            repo.record_faction_history(
                conn,
                HOME,
                [{"name": "Faction", "state": "Boom", "active_observed": False}],
                None,
                [],
                f"2026-09-24T0{hour}:00:00Z",
                "archive",
                True,
            )
        days = [(NOW.date() - timedelta(days=n)).isoformat() for n in range(1, 21)]
        for day in days:
            repo.record_archive_day(conn, day, ALD, stamp, 12, 2)
        for day, added in zip(days[:2], (None, {HOME}), strict=True):
            archive_zones.schedule(conn, ALD, day, added)
        old_generation = conn.execute("SELECT generation FROM archive_zone_replays WHERE day=?", (days[0],)).fetchone()[
            0
        ]
        schema.initialize(conn)
        rows = list(conn.execute("SELECT day,addresses,read_mask FROM archive_zone_replays"))
        assert {r[0] for r in rows} == set(days[:14]) and all(tuple(r)[1:] == (None, 0) for r in rows)
        assert (
            conn.execute(
                "DELETE FROM archive_zone_replays WHERE day=? AND generation=?", (days[0], old_generation)
            ).rowcount
            == 0
        )
        conn.execute("DELETE FROM archive_zone_replays")
        schema.initialize(conn)
        assert not conn.execute("SELECT 1 FROM archive_zone_replays").fetchone()
        assert conn.execute("SELECT COUNT(*) FROM archive_days").fetchone()[0] == 20


@pytest.mark.parametrize("order", [(0.4, 0.5), (0.5, 0.4)])
def test_a_disputed_run_never_hides_a_later_dated_influence_reading(conn, order):
    from emerit import contribution, strategy
    from emerit.powerplay import parse_timestamp

    def ts(hour):
        return f"2026-09-24T{hour:02d}:00:00Z"

    def record(hour, amount):
        repo.record_faction_history(
            conn, HOME, [{"name": "Faction", "influence": amount}], None, [], ts(hour), "archive", True
        )

    for amount in order:
        record(8, amount)
    record(10, 0.4)
    record(11, 0.6)
    assert contribution._influence_delta(conn, HOME, "Faction", parse_timestamp(ts(9))) is None
    for _ in range(2):
        record(9, 0.5)
        record(10, 0.4)
        record(11, 0.6)
        assert contribution._influence_delta(conn, HOME, "Faction", parse_timestamp(ts(9))) == pytest.approx(0.1)
        reads = [
            strategy.Run(parse_timestamp(first), parse_timestamp(last), amount, [], [], False)
            for first, last, amount in conn.execute("SELECT first_seen_at,last_seen_at,influence FROM faction_history")
        ]
        system = strategy.FactionSystem(HOME, "Test", None, None, None, None, None, None, [], runs={"Faction": reads})
        assert strategy.tick_intervals(system) == {
            (parse_timestamp(ts(9)), parse_timestamp(ts(10))),
            (parse_timestamp(ts(10)), parse_timestamp(ts(11))),
        }


def test_upgrade_recovers_a_delayed_faction_observation_from_cache_and_merges_pending_scopes(settings, monkeypatch):
    from emerit import archive_zones
    from emerit.storage.faction_states import StateReading, jump_readings

    settings = replace(settings, archive_days=1)
    faction = "M.A. Faction Corp."
    days = [(NOW.date() - timedelta(days=n)).isoformat() for n in range(1, 17)]
    observed = "2026-08-01T10:00:00Z"
    with closing(db.connect(settings.db_path)) as conn:
        with monkeypatch.context() as old:
            old.setattr(schema, "SCHEMA_VERSION", 72)
            schema.initialize(conn)
        conn.execute(
            "INSERT INTO tracked_powers(power,origin,active,tracked_since,zone_computed_at) VALUES (?,'selected',1,?,?)",
            (ALD, observed, observed),
        )
        conn.executemany("INSERT INTO tracked_zone VALUES (?,?,0)", [(ALD, a) for a in (HOME, NEIGHBOUR, RIVAL)])
        for day in days:
            repo.record_archive_day(conn, day, ALD, observed, 10, 3)
        for address in (HOME, FAR, NEIGHBOUR, RIVAL):
            partial = address in (HOME, FAR)
            member = {"name": faction, "influence": 0.4, "state": "War" if partial else "None", "active": []}
            for hour in (8, 12):
                repo.record_faction_history(
                    conn, address, [member], faction, [], f"2026-08-01T{hour:02d}:00:00Z", "eddn", True
                )
            if address == NEIGHBOUR:
                repo.record_faction_history(
                    conn, address, [{**member, "influence": 0.5}], faction, [], "2026-08-01T12:00:00Z", "eddn", True
                )
        archive_zones.schedule(conn, ALD, days[1], None)
        archive_zones.schedule(conn, ALD, days[2], {RIVAL})
        old_generation = conn.execute("SELECT generation FROM archive_zone_replays WHERE day=?", (days[2],)).fetchone()[
            0
        ]
        schema.apply_migration(conn, 73)
        tasks = {r["day"]: r for r in conn.execute("SELECT * FROM archive_zone_replays")}
        assert set(tasks) == set(days[:14])
        assert tasks[days[1]]["addresses"] is None
        assert set(json.loads(tasks[days[2]]["addresses"])) == {HOME, NEIGHBOUR, RIVAL}
        assert tasks[days[2]]["generation"] != old_generation
        assert set(json.loads(tasks[days[0]]["addresses"])) == {HOME, NEIGHBOUR}
        schema.migrate_v73(conn)
        assert (
            conn.execute("SELECT generation FROM archive_zone_replays WHERE day=?", (days[0],)).fetchone()[0]
            == (tasks[days[0]]["generation"])
        )
        schema.initialize(conn)
        message = _jump(HOME, "Home", observed, 0.4, 1)
        message["Factions"] = [{"Name": faction, "Influence": 0.4, "FactionState": "None", "ActiveStates": []}]
        for event in history.ARCHIVE_EVENTS:
            _cached_file(settings, date.fromisoformat(days[0]), event, [message] if event == "FSDJump" else [])
        report = history.catch_up(conn, HttpClient(settings, opener=_no_download), settings, today=NOW.date())
        assert report.local_files == 3 and report.local_kept == 1
        assert jump_readings(conn, HOME, faction, observed) == {StateReading(frozenset(), True)}
        assert not conn.execute("SELECT 1 FROM archive_zone_replays").fetchone()
        assert conn.execute("SELECT COUNT(*) FROM archive_days").fetchone()[0] == 16


def _partial_boom_interval(conn, faction):
    partial = {"name": faction, "influence": 0.4, "state": "Boom", "active": ["Boom"], "active_observed": False}
    for hour in (8, 16):
        repo.record_faction_history(conn, HOME, [partial], faction, [], f"2026-09-10T{hour:02d}:00:00Z", "eddn", True)


def _archived_faction_state(faction, at, *, neutral):
    member = {"Name": faction, "Influence": 0.4, "FactionState": "Boom"}
    if neutral:
        member.update(FactionState="None", ActiveStates=[])
    return {**_jump(HOME, "Home", at, 0.4, 1), "Factions": [member], "Conflicts": []}


@pytest.mark.parametrize("later_job", [False, True])
def test_a_new_dispute_recovers_an_earlier_compressed_date_within_or_after_a_job(settings, later_job):
    from emerit import archive_zones
    from emerit.storage.faction_states import StateReading, jump_readings

    settings = replace(settings, archive_days=2)
    faction = "M.A. Faction Corp."
    client = HttpClient(settings, opener=_no_download)
    days = [NOW.date() - timedelta(days=n) for n in (2, 1)]

    def stamp(hour):
        return f"2026-09-10T{hour:02d}:00:00Z"

    with closing(_database(settings)) as conn:
        history.track(conn, ALD, settings, RULES, NOW)
        _partial_boom_interval(conn, faction)
        for index, day in enumerate(days):
            repo.record_archive_day(conn, day.isoformat(), ALD, stamp(16), 1, 1)
            archive_zones.schedule(conn, ALD, day.isoformat(), {HOME})
            for event in history.ARCHIVE_EVENTS:
                packets = []
                if event == "FSDJump" and (index == 0 or not later_job):
                    packets = [_archived_faction_state(faction, stamp(9 if index == 0 else 11), neutral=index == 1)]
                _cached_file(settings, day, event, packets)
        report = history.catch_up(conn, client, settings, today=NOW.date())
        assert report.local_files == 6
        if later_job:
            assert not jump_readings(conn, HOME, faction, stamp(9))
            repo.record_faction_history(
                conn,
                HOME,
                [{"name": faction, "influence": 0.4, "state": "None", "active": []}],
                faction,
                [],
                stamp(11),
                "eddn",
                True,
            )
            assert list(map(tuple, conn.execute("SELECT system_address FROM archive_faction_rechecks"))) == [(HOME,)]
            assert history.catch_up(conn, client, settings, today=NOW.date()).local_files == 6
        assert jump_readings(conn, HOME, faction, stamp(9)) == {StateReading(frozenset({"Boom"}), False)}
        assert jump_readings(conn, HOME, faction, stamp(11)) == {StateReading(frozenset(), True)}
        assert not jump_readings(conn, HOME, faction, stamp(10))
        rows = list(map(tuple, conn.execute("SELECT * FROM faction_history ORDER BY history_id")))
        history.catch_up(conn, client, settings, today=NOW.date())
        assert list(map(tuple, conn.execute("SELECT * FROM faction_history ORDER BY history_id"))) == rows
        assert not conn.execute("SELECT 1 FROM archive_faction_rechecks").fetchone()


def test_a_replaced_file_cannot_supply_a_hidden_date_when_a_later_day_becomes_disputed(settings, monkeypatch):
    from emerit import archive_zones
    from emerit.storage.faction_states import jump_readings

    settings = replace(settings, archive_days=2)
    faction = "M.A. Faction Corp."
    days = [NOW.date() - timedelta(days=n) for n in (2, 1)]
    with closing(_database(settings)) as conn:
        history.track(conn, ALD, settings, RULES, NOW)
        _partial_boom_interval(conn, faction)
        for index, day in enumerate(days):
            stamp = "2026-09-10T09:00:00Z" if index == 0 else "2026-09-10T11:00:00Z"
            message = _archived_faction_state(faction, stamp, neutral=index == 1)
            repo.record_archive_day(conn, day.isoformat(), ALD, stamp, 1, 1)
            archive_zones.schedule(conn, ALD, day.isoformat(), {HOME})
            for event in history.ARCHIVE_EVENTS:
                path = _cached_file(settings, day, event, [message] if event == "FSDJump" else [])
                if index == 0 and event == "FSDJump":
                    replaced = path
        verified = history.archive_index.still_held
        with monkeypatch.context() as changed:
            changed.setattr(
                history.archive_index, "still_held", lambda path, stamp: path != replaced and verified(path, stamp)
            )
            report = history.catch_up(conn, HttpClient(settings, opener=_no_download), settings, today=NOW.date())
        assert report.pending_days == 1 and report.local_files == 5
        assert jump_readings(conn, HOME, faction, "2026-09-10T11:00:00Z")
        assert not jump_readings(conn, HOME, faction, "2026-09-10T09:00:00Z")
        _cached_file(settings, days[0], "FSDJump", [])
        history.catch_up(conn, HttpClient(settings, opener=_no_download), settings, today=NOW.date())
        assert not jump_readings(conn, HOME, faction, "2026-09-10T09:00:00Z")


def test_an_expiring_archive_needs_a_valid_receipt_before_its_packet_can_support_another_day(settings, monkeypatch):
    from emerit.storage.faction_states import jump_readings

    settings = replace(settings, archive_days=16)
    faction = "M.A. Faction Corp."
    first, later = "2026-09-01T09:00:00Z", "2026-09-01T11:00:00Z"
    with closing(_database(settings)) as conn:
        history.track(conn, ALD, settings, RULES, NOW)
        for hour in (8, 16):
            repo.record_faction_history(
                conn,
                HOME,
                [{"name": faction, "influence": 0.4, "state": "Boom", "active": ["Boom"], "active_observed": False}],
                faction,
                [],
                f"2026-09-01T{hour:02d}:00:00Z",
                "eddn",
                True,
            )
        for offset in range(1, 17):
            day = NOW.date() - timedelta(days=offset)
            if offset <= history.CACHE_DAYS:
                repo.record_archive_day(conn, day.isoformat(), ALD, later, 1, 1)
                continue
            message = _archived_faction_state(faction, first if offset == 16 else later, neutral=offset == 15)
            for event in history.ARCHIVE_EVENTS:
                path = _cached_file(settings, day, event, [message] if event == "FSDJump" else [])
                if offset == 16 and event == "FSDJump":
                    replaced = path
        held = history.archive_index.still_held
        monkeypatch.setattr(
            history.archive_index, "still_held", lambda path, stamp: path != replaced and held(path, stamp)
        )
        report = history.catch_up(conn, HttpClient(settings, opener=_no_download), settings, today=NOW.date())
        assert report.days == [(NOW.date() - timedelta(days=15)).isoformat()] and report.pending_days == 1
        assert not conn.execute("SELECT 1 FROM archive_file_indexes").fetchone()
        assert jump_readings(conn, HOME, faction, later)
        assert not jump_readings(conn, HOME, faction, first)


def test_an_unadmitted_packet_cannot_be_recovered_through_another_power_or_a_later_rejoin(settings):
    from emerit import archive_factions, archive_zones
    from emerit.storage.faction_states import jump_readings

    faction = "M.A. Faction Corp."
    first, later = "2026-09-10T09:00:00Z", "2026-09-10T11:00:00Z"
    with closing(_database(settings)) as conn, archive_factions.buffering():
        _partial_boom_interval(conn, faction)
        history.track(conn, "Li Yong-Rui", settings, RULES, NOW, confirmed=True)
        previously_requested = archive_zones.ReplayScope({ALD: {HOME}})
        path = _cached_file(settings, NOW.date(), "FSDJump", [_archived_faction_state(faction, first, neutral=False)])
        checks = history.archive_index.FileChecks()
        history.replay(conn, [path], {HOME}, settings, scope=previously_requested, checks=checks)
        archive_factions.confirm_files(checks, {path: history.archive_index.file_digest(path)})
        assert previously_requested.skipped == {HOME}
        history.track(conn, ALD, settings, RULES, NOW)
        other = archive_zones.ReplayScope({"Li Yong-Rui": {HOME}})
        path = _cached_file(settings, NOW.date(), "Location", [_archived_faction_state(faction, later, neutral=True)])
        history.replay(conn, [path], {HOME}, settings, scope=other)
        assert jump_readings(conn, HOME, faction, later)
        assert not jump_readings(conn, HOME, faction, first)


def test_old_contested_intervals_accept_an_intermediate_archive_observation(conn):
    from emerit import influence
    from emerit.powerplay import parse_timestamp

    def ts(hour):
        return f"2026-09-24T{hour:02d}:00:00Z"

    for first, last, value in ((8, 10, 0.4), (8, 8, 0.5), (11, 11, 0.6)):
        conn.execute(
            "INSERT INTO faction_history(system_address,faction,influence,state,active_states,pending_states,"
            "recovering_states,controlling,active_states_observed,first_seen_at,last_seen_at,source)"
            " VALUES (?,'Faction',?,'None','[]','[]','[]',0,1,?,?,'archive')",
            (HOME, value, ts(first), ts(last)),
        )

    def readings():
        return [
            influence.Period(parse_timestamp(first), parse_timestamp(last), value)
            for first, last, value in conn.execute("SELECT first_seen_at,last_seen_at,influence FROM faction_history")
        ]

    assert influence.at(readings(), parse_timestamp(ts(9))) is None
    for _ in range(2):
        repo.record_faction_history(
            conn,
            HOME,
            [{"name": "Faction", "influence": 0.5, "state": "None", "active": []}],
            None,
            [],
            ts(9),
            "archive",
            True,
        )
        assert len(readings()) == 4 and influence.at(readings(), parse_timestamp(ts(9))) == 0.5
        assert influence.at(readings(), parse_timestamp(ts(10))) == 0.4
        assert [p.influence for p in influence.periods(readings())] == [None, 0.5, 0.4, 0.6]


@pytest.mark.parametrize("missing_amount", [False, True])
def test_a_partial_interval_cannot_grow_across_another_rosters_influence_or_pending_states(conn, missing_amount):
    def record(at, state, amount, pending, full):
        faction = {
            "name": "Faction",
            "influence": amount,
            "state": state,
            "active": [state] if state != "None" else [],
            "active_observed": full,
            "pending": pending,
        }
        repo.record_faction_history(conn, HOME, [faction], None, [], f"2026-09-24T{at:02d}:00:00Z", "archive", True)

    for at in (3, 7):
        record(at, "War", None if missing_amount else 0.5, [] if missing_amount else ["Expansion"], not missing_amount)
    prior = None
    for _ in range(2):
        record(4, "War", 0.5, [], True)
        record(9, "None", 0.5, [], False)
        record(3, "None", 0.5, [], False)
        rows = list(map(tuple, conn.execute("SELECT * FROM faction_history ORDER BY history_id")))
        assert not conn.execute(
            "SELECT 1 FROM faction_history WHERE state='None' AND first_seen_at<last_seen_at"
        ).fetchone()
        if prior is not None:
            assert rows == prior
        prior = rows


def test_a_confirmed_state_inside_a_partial_run_only_establishes_its_own_dates(conn):
    def ts(hour):
        return f"2026-09-24T{hour:02d}:00:00Z"

    def record(hour, full):
        member = {
            "name": "Faction",
            "influence": 0.4,
            "state": "Boom",
            "active": ["Boom", "Expansion"] if full else ["Boom"],
            "active_observed": full,
        }
        repo.record_faction_history(conn, HOME, [member], None, [], ts(hour), "archive", True)

    record(8, False)
    record(12, False)
    record(9, True)
    assert repo.state_periods(conn, HOME, "Faction", ["Boom", "Expansion"]) == (None, None)
    for _ in range(2):
        record(12, True)
        record(9, True)
        assert repo.state_periods(conn, HOME, "Faction", ["Expansion", "Boom"]) == (ts(9), None)
        assert list(
            map(
                tuple,
                conn.execute("SELECT first_seen_at,last_seen_at FROM faction_history WHERE active_states_observed=0"),
            )
        ) == [(ts(8), ts(12))]


@pytest.mark.parametrize("primary", ["War", "Expansion"])
@pytest.mark.parametrize("hours", [(9, 12), (12, 9)])
def test_a_complete_neutral_reading_inside_a_partial_run_survives_the_first_pass(conn, primary, hours):
    from emerit import strategy
    from emerit.powerplay import parse_timestamp
    from emerit.storage.faction_states import StateReading, jump_readings

    def ts(hour):
        return f"2026-09-24T{hour:02d}:00:00Z"

    conn.execute(
        "INSERT INTO faction_history(system_address,faction,influence,state,active_states,pending_states,"
        "recovering_states,controlling,first_seen_at,last_seen_at,source)"
        " VALUES (?,'Faction',0.4,?,'[]','[]','[]',0,?,?,'archive')",
        (HOME, primary, ts(8), ts(12)),
    )
    neutral = {"name": "Faction", "influence": 0.4, "state": "None", "active": [], "active_observed": True}

    def replay():
        for hour in hours:
            repo.record_faction_history(conn, HOME, [neutral], None, [], ts(hour), "archive", True)
        return [
            tuple(row)
            for row in conn.execute(
                "SELECT history_id,first_seen_at,last_seen_at,influence,state,active_states_observed "
                "FROM faction_history ORDER BY history_id"
            )
        ]

    first = replay()
    assert jump_readings(conn, HOME, "Faction", ts(9)) == {StateReading(frozenset(), True)}
    assert StateReading.merged(jump_readings(conn, HOME, "Faction", ts(12))).contested
    assert first[0][1:3] == (ts(8), ts(12))
    assert repo.state_periods(conn, HOME, "Faction", []) == (None, None)
    runs = [
        strategy.Run(parse_timestamp(start), parse_timestamp(end), amount, [], [], False)
        for _, start, end, amount, _, _ in first
    ]
    system = strategy.FactionSystem(HOME, "Test", None, None, None, None, None, None, [], runs={"Faction": runs})
    assert strategy.tick_intervals(system) == set()
    assert replay() == first


@pytest.mark.parametrize("matching_first", [True, False])
def test_an_overlapping_partial_run_with_another_pending_state_cannot_hide_dated_evidence(conn, matching_first):
    from emerit.storage.faction_states import StateReading, jump_readings

    spans = [("08", "13", "[]"), ("09", "12", '["Expansion"]')]
    for start, end, pending in spans if matching_first else reversed(spans):
        conn.execute(
            "INSERT INTO faction_history(system_address,faction,influence,state,active_states,pending_states,"
            "recovering_states,controlling,first_seen_at,last_seen_at,source)"
            " VALUES (?,'Faction',0.4,'War','[]',?,'[]',0,?,?,'archive')",
            (HOME, pending, f"2026-09-24T{start}:00:00Z", f"2026-09-24T{end}:00:00Z"),
        )
    at = "2026-09-24T10:00:00Z"
    for _ in range(2):
        repo.record_faction_history(
            conn,
            HOME,
            [{"name": "Faction", "influence": 0.4, "state": "None", "active": []}],
            None,
            [],
            at,
            "archive",
            True,
        )
        assert jump_readings(conn, HOME, "Faction", at) == {StateReading(frozenset(), True)}
        assert conn.execute("SELECT COUNT(*) FROM faction_history").fetchone()[0] == 3


@pytest.mark.parametrize("hours", [(13, 16, 11), (11, 13, 16)])
def test_a_full_run_does_not_extend_backwards_across_a_competing_partial_interval(conn, hours):
    def ts(hour):
        return f"2026-09-24T{hour:02d}:00:00Z"

    for hour in (10, 12):
        repo.record_faction_history(conn, HOME, [{"name": "Faction", "state": "War"}], None, [], ts(hour), "eddn", True)
    for _ in range(2):
        for hour in hours:
            repo.record_faction_history(
                conn, HOME, [{"name": "Faction", "state": "None", "active": []}], None, [], ts(hour), "archive", True
            )
        periods = conn.execute(
            "SELECT first_seen_at,last_seen_at FROM faction_history WHERE active_states_observed=1 ORDER BY first_seen_at"
        )
        assert list(map(tuple, periods)) == [(ts(11), ts(11)), (ts(13), ts(16))]


def test_another_power_is_followed_only_on_confirmation(settings: Settings) -> None:
    conn = _database(settings)
    history.ensure_selected(conn, settings, NOW)
    with pytest.raises(history.ConfirmationRequired):
        history.track(conn, "Li Yong-Rui", settings, RULES, NOW)
    assert (
        history.track(conn, "Li Yong-Rui", settings, RULES, NOW, confirmed=True) == 4
    )  # Rival, Chez Nous, Voisin, Lointain à 30 al pile
    repo.record_faction_history(conn, RIVAL, _factions(0.5, 0.5), "Rivale", [], "2026-09-25T10:00:00Z", "eddn")
    history.untrack(conn, "Li Yong-Rui", settings, NOW)
    # plus suivie : sa zone ne reçoit plus rien de neuf, mais rien de ce qui a été relevé ne disparaît
    assert conn.execute("SELECT COUNT(*) FROM tracked_zone WHERE power = 'Li Yong-Rui'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM faction_history WHERE system_address = ?", (RIVAL,)).fetchone()[0] == 2
    with pytest.raises(ValueError):
        history.untrack(conn, ALD, settings, NOW)
    states = {
        row["power"]: (row["origin"], bool(row["active"])) for row in repo.tracked_powers(conn, active_only=False)
    }
    assert states == {ALD: ("selected", True), "Li Yong-Rui": ("confirmed", False)}
    conn.close()


def test_a_new_pledge_is_followed_at_once_and_the_old_one_kept(settings: Settings) -> None:
    conn = _database(settings)
    history.ensure_selected(conn, settings, NOW)
    history.ensure_selected(conn, replace(settings, power="Li Yong-Rui"), NOW)
    states = {row["power"]: bool(row["active"]) for row in repo.tracked_powers(conn, active_only=False)}
    assert states == {ALD: False, "Li Yong-Rui": True}
    conn.close()


def test_the_command_asks_before_following_another_power(settings: Settings, capsys: Any) -> None:
    _database(settings).close()
    assert cmd_history(settings, "track", "Li Yong-Rui", ask=lambda _question: "n") == 0
    assert "rien n'a été téléchargé" in capsys.readouterr().out
    assert cmd_history(settings, "track", "Li Yong-Rui", ask=lambda _question: "o") == 0
    conn = db.connect(settings.db_path)
    assert [row["power"] for row in repo.tracked_powers(conn)] == ["Li Yong-Rui"]
    conn.close()
    assert cmd_history(settings, "status") == 0
    assert "Li Yong-Rui : suivie (sur confirmation), zone de 4 systèmes" in capsys.readouterr().out


def test_old_history_is_pruned(settings: Settings) -> None:
    conn = _database(settings)
    history.track(conn, ALD, settings, RULES, NOW)
    repo.record_faction_history(conn, HOME, _factions(0.4, 0.6), "Rivale", [], "2026-08-01T10:00:00Z", "eddn")
    repo.record_faction_history(conn, HOME, _factions(0.5, 0.5), "Rivale", [], "2026-09-24T10:00:00Z", "eddn")
    assert repo.prune_history(conn, 30, now=NOW) == 2  # les deux factions du 1er août
    assert conn.execute("SELECT COUNT(*) FROM faction_history").fetchone()[0] == 2
    conn.close()


def test_the_history_job_waits_for_the_live_writer(settings: Settings) -> None:
    """Le 25/09/2026 à 15:53, la tâche a échoué sur « database is locked » : sa transaction lisait avant d'écrire
    pendant que l'écrivain du direct tenait le verrou, et SQLite (WAL) n'attend pas dans ce cas. Elle prend désormais
    le verrou d'entrée (`BEGIN IMMEDIATE`) et attend son tour."""
    import threading

    conn = _database(settings)
    other = db.connect(settings.db_path, check_same_thread=False)
    other.execute("BEGIN IMMEDIATE")
    other.execute("INSERT INTO meta (key, value) VALUES ('direct', 'en cours')")
    release = threading.Timer(0.5, lambda: other.execute("COMMIT"))
    release.start()
    assert history.ensure_selected(conn, settings, NOW) == ALD
    release.join()
    assert [row["power"] for row in repo.tracked_powers(conn)] == [ALD]
    other.close()
    conn.close()


def test_destinations_publish_while_a_downloaded_archive_is_being_read(settings: Settings, monkeypatch) -> None:
    from emerit import candidates, net
    from emerit.app.engine import AppEngine
    from tests.test_candidates import _res, _system

    settings = replace(
        settings,
        archive_days=1,
        jobs_enabled=False,
        update_check=False,
        http_min_interval_seconds=0,
        offline_mode=False,
        reference_system="Chez Nous",
    )
    with closing(_database(settings)) as seed:
        _system(seed, 9501, "Test target", "Edmund Mahon", "Fortified", 5)
        _res(seed, 9501, "res_hazardous", "eddn", 3)

    jump = _jump(HOME, "Chez Nous", "2026-09-24T10:00:00Z", 0.45, 1)
    payload = bz2.compress((json.dumps({"message": jump}) + "\n").encode())
    empty = bz2.compress(b"")

    def serve(request, _timeout):
        return _RangeResponse(request, payload if "FSDJump-" in request.full_url else empty)

    monkeypatch.setattr(net, "_default_opener", serve)
    entered, resume = Event(), Event()
    original = history.archive_ops

    def read(*args):
        entered.set()
        assert resume.wait(30)
        return original(*args)

    monkeypatch.setattr(history, "archive_ops", read)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    engine.start()
    try:
        engine._job_role_context()
        engine.prepare_ranking_origin()
        ranked = Event()
        completed = engine.scheduler.on_run

        def finished(job, status):
            if completed is not None:
                completed(job, status)
            if job.name == "candidates":
                ranked.set()

        engine.scheduler.on_run = finished
        prepare = candidates.prepare_ranking_store

        def ready(*args, **kwargs):
            result = prepare(*args, **kwargs)
            assert entered.wait(15)
            return result

        monkeypatch.setattr(candidates, "prepare_ranking_store", ready)
        for job in engine.scheduler.jobs:
            job.enabled = job.name in {"candidates", "history"}
            if job.enabled:
                job.due_at = NOW
        with ThreadPoolExecutor(max_workers=1) as pool:
            jobs = pool.submit(engine.scheduler.tick, background_ranking=True)
            try:
                assert entered.wait(15) and ranked.wait(15)
                assert engine.scheduler.get("candidates").last_status == "ok"
                with closing(db.connect_readonly(settings.db_path)) as reader:
                    run = repo.latest_candidate_run(reader)
                    assert run is not None and run["candidate_count"] > 0
                    assert repo.archive_days_done(reader, ALD) == set()
                    assert [row[0] for row in reader.execute("SELECT host FROM source_requests")] == [
                        "edgalaxydata.space"
                    ] * 3
                guide = engine.guide(
                    HOME, "Chez Nous", allow_enrichment=False, include_rare_plan=False, include_activity_history=False
                )
                assert guide["system_address"] == HOME
            finally:
                resume.set()
            assert jobs.result(timeout=15) == 2
            assert engine.scheduler.get("history").last_status == "ok"
        with closing(db.connect_readonly(settings.db_path)) as reader:
            assert repo.archive_days_done(reader, ALD) == {"2026-09-24"}
            assert (
                reader.execute("SELECT COUNT(*) FROM faction_history WHERE system_address=?", (HOME,)).fetchone()[0]
                == 2
            )
    finally:
        engine.stop()


@pytest.mark.parametrize("during_powerplay", (False, True))
def test_a_partially_committed_archive_keeps_the_day_open_for_retry(
    settings: Settings, monkeypatch, during_powerplay
) -> None:
    settings = replace(settings, archive_days=1)
    done = NOW.date() - timedelta(days=1)
    folder = settings.data_dir / history.ARCHIVE_DIR / done.isoformat()
    folder.mkdir(parents=True)
    for event in history.ARCHIVE_EVENTS:
        observations = (
            [
                _jump(HOME, "Chez Nous", "2026-09-24T10:00:00Z", 0.45, 1),
                _jump(NEIGHBOUR, "Voisin", "2026-09-24T11:00:00Z", 0.47, 2),
            ]
            if event == "FSDJump"
            else []
        )
        _archive(folder / history.archive_url(done, event).rsplit("/", 1)[-1], observations)
    monkeypatch.setattr(history, "BATCH_OPS", 1)

    def offline(*_args):
        pytest.fail("All three archives are already on disk")

    client = HttpClient(settings, opener=offline)
    with closing(_database(settings)) as owner, closing(db.connect_readonly(settings.db_path)) as reader:
        history.track(owner, ALD, settings, RULES, NOW)
        interrupted = Event()

        @contextmanager
        def writer(stage):
            yield owner
            assert not owner.in_transaction
            if stage == "observations" and (
                not during_powerplay or reader.execute("SELECT 1 FROM pp_observations LIMIT 1").fetchone()
            ):
                interrupted.set()

        first = history.catch_up(
            reader, client, settings, today=NOW.date(), should_stop=interrupted.is_set, writer=writer
        )
        assert first.interrupted and not first.days and first.kept == (2 if during_powerplay else 1)
        assert not repo.archive_days_done(reader, ALD)
        assert reader.execute("SELECT COUNT(*) FROM faction_history").fetchone()[0] == (4 if during_powerplay else 2)
        assert reader.execute("SELECT COUNT(*) FROM pp_observations").fetchone()[0] == int(during_powerplay)
        second = history.catch_up(reader, client, settings, today=NOW.date(), writer=writer)
        assert second.days == [done.isoformat()] and second.kept == 2
        assert reader.execute("SELECT COUNT(*) FROM faction_history").fetchone()[0] == 4
        assert reader.execute("SELECT COUNT(*) FROM pp_observations").fetchone()[0] == 2
        assert repo.archive_days_done(reader, ALD) == {done.isoformat()}


@pytest.mark.parametrize("entry", ["command", "window"])
def test_archive_floor_replays_a_complete_later_day_then_resumes_only_the_missing_day(settings, monkeypatch, entry):
    from emerit import cli, net
    from emerit.app.engine import AppEngine
    from emerit.app.jobs import NETWORK_FLOORS
    from emerit.powerplay import iso_utc

    settings = replace(settings, archive_days=2, jobs_enabled=True, offline_mode=False, http_min_interval_seconds=0)
    current = [NOW]
    recent = NOW.date() - timedelta(days=1)
    earlier = recent - timedelta(days=1)
    deadline = NOW + NETWORK_FLOORS["history"]
    sent = []

    def serve(req, _timeout):
        sent.append(req.full_url)
        return _RangeResponse(req, bz2.compress(b""))

    monkeypatch.setattr(net, "_default_opener", serve)
    with closing(_database(settings)) as conn:
        history.track(conn, ALD, settings, RULES, NOW)
        with db.write_transaction(conn):
            repo.record_job_finish(conn, "history", iso_utc(NOW))
        for event in history.ARCHIVE_EVENTS:
            _cached_file(settings, recent, event, [])
        if entry == "command":
            assert cmd_history(settings, "catch-up", now=NOW) == cli.EXIT_PACED
        else:
            engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: current[0])
            try:
                engine._register_jobs()
                job = engine.scheduler.get("history")
                engine._request_safely("history", "cible", timedelta(seconds=5))
                current[0] += timedelta(seconds=5)
                assert job.due_at == current[0] and engine.scheduler.run_job(job) == "deferred"
                assert recent.isoformat() in repo.archive_days_done(conn, ALD)
                assert job.due_at == deadline and job.last_ok_at == NOW
                assert "1" in job.last_summary
            finally:
                engine.stop()
            restarted = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: current[0])
            try:
                restarted._register_jobs()
                assert restarted.scheduler.get("history").due_at == deadline
            finally:
                restarted.stop()
        assert not sent
        assert repo.archive_days_done(conn, ALD) == {recent.isoformat()}
        assert repo.collection_result(conn, "history") == repo.CollectionResult(NOW, "ok", NOW)
        assert cmd_history(settings, "catch-up", now=deadline) == 0
        assert len(sent) == 3 and all(earlier.isoformat() in url for url in sent)
        assert repo.archive_days_done(conn, ALD) == {earlier.isoformat(), recent.isoformat()}
        assert repo.collection_result(conn, "history").succeeded == deadline


@pytest.mark.parametrize("arrival", ["receipt", "file"])
def test_archive_rechecks_day_and_local_file_after_transport_wait(settings, monkeypatch, arrival):
    settings = replace(settings, archive_days=1, offline_mode=False)
    day = NOW.date() - timedelta(days=1)
    with closing(_database(settings)) as conn:
        history.track(conn, ALD, settings, RULES, NOW)
        for event in history.ARCHIVE_EVENTS[1:]:
            _cached_file(settings, day, event, [])

        def pace(_client):
            if arrival == "file":
                _cached_file(settings, day, history.ARCHIVE_EVENTS[0], [])
            else:
                with db.write_transaction(conn):
                    repo.record_archive_day(conn, day.isoformat(), ALD, NOW.isoformat(), 0, 0)

        monkeypatch.setattr(HttpClient, "_pace", pace)
        report = history.catch_up(conn, HttpClient(settings, opener=_no_download), settings, today=NOW.date())
        assert report.days == ([day.isoformat()] if arrival == "file" else [])
        assert report.downloaded == 0 and report.pending_days == 0


def test_an_old_partial_archive_keeps_its_siblings_and_resumes_at_the_same_byte(settings):
    settings = replace(settings, archive_days=16, offline_mode=False, http_min_interval_seconds=0)
    day = NOW.date() - timedelta(days=16)
    sent = []
    body = bz2.compress(b"")

    def serve(req, _timeout):
        sent.append((req.full_url, req.get_header("Range")))
        if len(sent) == 1:
            raise urllib.error.HTTPError(req.full_url, 404, "simulated", {}, None)
        return _RangeResponse(req, body)

    with closing(_database(settings)) as conn:
        history.track(conn, ALD, settings, RULES, NOW)
        with db.write_transaction(conn):
            for age in range(1, 16):
                repo.record_archive_day(
                    conn, (NOW.date() - timedelta(days=age)).isoformat(), ALD, NOW.isoformat(), 0, 0
                )
        for event in history.ARCHIVE_EVENTS[:-1]:
            _cached_file(settings, day, event, [])
        last_url = history.archive_url(day, history.ARCHIVE_EVENTS[-1])
        folder = settings.data_dir / history.ARCHIVE_DIR / day.isoformat()
        partial = folder / (last_url.rsplit("/", 1)[-1] + ".part")
        partial.write_bytes(body[:3])
        client = HttpClient(settings, opener=serve)
        assert history.catch_up(conn, client, settings, today=NOW.date()).missing == [day.isoformat()]
        assert history.catch_up(conn, None, settings, today=NOW.date()).pending_days == 1
        assert partial.read_bytes() == body[:3] and len(list(folder.iterdir())) == 3
        assert history.catch_up(conn, client, settings, today=NOW.date()).days == [day.isoformat()]
        assert sent == [(last_url, "bytes=3-")] * 2 and not folder.exists()


@pytest.mark.parametrize("first", ["window", "command"])
def test_history_replays_a_local_day_while_another_collector_downloads_the_previous_one(settings, monkeypatch, first):
    from emerit import cli, net
    from emerit.app.engine import AppEngine

    settings = replace(settings, archive_days=2, offline_mode=False, jobs_enabled=True, http_min_interval_seconds=0)
    recent = NOW.date() - timedelta(days=1)
    early = recent - timedelta(days=1)
    entered, release, sent = Event(), Event(), []
    with closing(_database(settings)) as conn:
        history.track(conn, ALD, settings, RULES, NOW)
        for event in history.ARCHIVE_EVENTS:
            _cached_file(settings, recent, event, [])

        def serve(req, _timeout):
            sent.append(req.full_url)
            if len(sent) == 1:
                entered.set()
                assert release.wait(10)
            return _RangeResponse(req, bz2.compress(b""))

        monkeypatch.setattr(net, "_default_opener", serve)
        engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
        try:
            engine._register_jobs()
            job = engine.scheduler.get("history")

            def command():
                return cmd_history(settings, "catch-up", now=NOW)

            def window():
                return engine.scheduler.run_job(job)

            with ThreadPoolExecutor(1) as pool:
                pending = pool.submit(window if first == "window" else command)
                try:
                    assert entered.wait(5)
                    assert (command() if first == "window" else window()) == (
                        cli.EXIT_PACED if first == "window" else "deferred"
                    )
                    assert len(sent) == 1
                    assert repo.archive_days_done(conn, ALD) == {recent.isoformat()}
                finally:
                    release.set()
                assert pending.result(10) in ("ok", 0)
            assert len(sent) == 3 and all(early.isoformat() in url for url in sent)
            assert repo.archive_days_done(conn, ALD) == {recent.isoformat(), early.isoformat()}
            assert conn.execute("SELECT count(*) FROM job_runs WHERE job='history'").fetchone()[0] == 1
        finally:
            engine.stop()


@pytest.mark.parametrize("when", ["pace", "response"])
@pytest.mark.parametrize("retire", ["profile", "shutdown"])
def test_archive_transfer_keeps_its_original_profile_when_retired(settings, monkeypatch, when, retire):
    from emerit import net
    from emerit.app.engine import AppEngine

    settings = replace(settings, archive_days=1, offline_mode=False, jobs_enabled=True, http_min_interval_seconds=0)
    other = replace(settings, data_dir=settings.data_dir.with_name("other-profile"))
    prepare_database(other)
    entered, release, sent = Event(), Event(), []
    with closing(_database(settings)) as conn:
        history.track(conn, ALD, settings, RULES, NOW)
        engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)

        def hold():
            entered.set()
            assert release.wait(10)

        def receive(req, _timeout):
            sent.append(req.full_url)
            if when == "response":
                hold()
            return _RangeResponse(req, bz2.compress(b""))

        monkeypatch.setattr(HttpClient, "_pace", lambda _client: hold() if when == "pace" else None)
        monkeypatch.setattr(net, "_default_opener", receive)
        try:
            engine._register_jobs()
            job = engine.scheduler.get("history")
            with ThreadPoolExecutor(1) as pool:
                work = pool.submit(engine.scheduler.run_job, job)
                try:
                    assert entered.wait(5)
                    if retire == "shutdown":
                        engine.stop()
                    else:
                        with engine._job_lock:
                            engine._close_job_writer()
                            engine.settings = other
                            engine._connection()
                finally:
                    release.set()
                outcome = work.result(10)
            assert len(sent) == int(when == "response")
            result = repo.collection_result(conn, "history")
            assert result.succeeded is None
            assert result.status == ("erreur" if sent else None)
            assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == len(sent)
            assert len(list((settings.data_dir / history.ARCHIVE_DIR).glob("*/*.bz2"))) == len(sent)
            assert not repo.archive_days_done(conn, ALD)
            with closing(db.connect_readonly(other.db_path)) as reader:
                assert repo.collection_result(reader, "history").finished is None
                assert reader.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
            if retire == "profile":
                assert outcome == "deferred" and job.last_finished_at is None and job.due_at == NOW
        finally:
            engine.stop()


def test_local_archive_interval_yields_to_tick_and_a_committed_target_survives_restart(settings, monkeypatch):
    from emerit import net
    from emerit.app.engine import AppEngine, tick_boundary

    settings = replace(settings, archive_days=1, offline_mode=False, jobs_enabled=True, http_min_interval_seconds=0)
    edge = tick_boundary(NOW)
    current = [edge - timedelta(minutes=3)]
    recent = edge.date() - timedelta(days=1)
    monkeypatch.setattr(net, "_default_opener", _no_download)
    with closing(_database(settings)) as conn:
        history.track(conn, ALD, settings, RULES, current[0])
        for event in history.ARCHIVE_EVENTS:
            _cached_file(settings, recent, event, [])
        engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: current[0])
        try:
            engine._register_jobs()
            job = engine.scheduler.get("history")
            assert engine.scheduler.run_job(job) == "deferred"
            assert job.requested is None and job.due_at == current[0] + timedelta(hours=12)
            current[0] = edge
            engine.scheduler.next_due()
            assert job.requested == "tick" and job.due_at == edge
            assert engine.scheduler.run_job(job) == "deferred" and job.last_ok_at is None
            engine.target_system("Lointain", "perso", FAR)
            assert repo.get_meta(conn, "job:history:zone_request")
        finally:
            engine.stop()
        resumed = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: current[0])
        try:
            resumed._register_jobs()
            job = resumed.scheduler.get("history")
            assert job.requested == "cible" and job.due_at == edge + timedelta(seconds=30)
            current[0] = job.due_at
            assert resumed.scheduler.run_job(job) == "deferred"
            assert FAR in repo.zone_addresses(conn, [ALD])
            assert repo.get_meta(conn, "job:history:zone_request") is None
            assert repo.collection_result(conn, "history").finished is None
            assert job.due_at == current[0] + timedelta(hours=12)
        finally:
            resumed.stop()


def test_local_archive_resume_preserves_the_fractional_network_deadline(settings, monkeypatch):
    from emerit import net
    from emerit.app.engine import AppEngine
    from emerit.app.jobs import NETWORK_FLOORS

    settings = replace(settings, archive_days=1, offline_mode=False, jobs_enabled=True, http_min_interval_seconds=0)
    finished = NOW + timedelta(microseconds=250000)
    current = finished + timedelta(microseconds=350000)
    with closing(_database(settings)) as conn:
        history.track(conn, ALD, settings, RULES, NOW)
        monkeypatch.setattr(net, "_default_opener", lambda req, _: _RangeResponse(req, bz2.compress(b"")))
        assert cmd_history(settings, "catch-up", now=finished) == 0
        assert repo.collection_result(conn, "history").succeeded == finished
        expanded = replace(settings, archive_days=2)
        for restart in (False, True):
            engine = AppEngine(expanded, enable_journal=False, enable_eddn=False, clock=lambda: current)
            try:
                engine._register_jobs()
                job = engine.scheduler.get("history")
                if not restart:
                    assert engine.scheduler.run_job(job) == "deferred"
                assert job.last_finished_at == finished
                assert job.due_at == finished + NETWORK_FLOORS["history"]
            finally:
                engine.stop()


@pytest.mark.parametrize("changed_by", ["older-zone", "new-target"])
def test_scheduled_archive_zone_rechecks_a_concurrent_commit_before_acknowledging_the_target(
    settings, monkeypatch, changed_by
):
    from emerit import cli, net
    from emerit.app.engine import AppEngine

    settings = replace(settings, archive_days=0, offline_mode=False, jobs_enabled=True, http_min_interval_seconds=0)
    monkeypatch.setattr(net, "_default_opener", _no_download)
    with closing(_database(settings)) as conn:
        history.track(conn, ALD, settings, RULES, NOW)
        engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
        try:
            engine._register_jobs()
            if changed_by == "older-zone":
                engine.target_system("Lointain", "perso", FAR)
            entered, release = Event(), Event()
            real_compute = history.compute_zone

            def held(*args):
                result = real_compute(*args)
                if not entered.is_set():
                    entered.set()
                    assert release.wait(8)
                return result

            monkeypatch.setattr(history, "compute_zone", held)
            with ThreadPoolExecutor(1) as pool:
                job = engine.scheduler.get("history")
                pending = pool.submit(engine.scheduler.run_job, job)
                try:
                    assert entered.wait(5)
                    if changed_by == "older-zone":
                        history.update_zone(conn, ALD, RULES, NOW)
                    else:
                        assert cli.cmd_strategy(settings, "perso", "Lointain", now=NOW) == 0
                finally:
                    release.set()
                assert pending.result(8) == "deferred"
            assert FAR in repo.zone_addresses(conn, [ALD])
            request = repo.get_meta(conn, archive_zones.REQUEST_KEY)
            if changed_by == "older-zone":
                assert request is None
            else:
                assert archive_zones.requested_check(request) == (
                    NOW + timedelta(seconds=30),
                    archive_zones.SYSTEM_TARGET,
                )
                assert job.requested == archive_zones.SYSTEM_TARGET and job.due_at == NOW + timedelta(seconds=30)
                assert engine.scheduler.run_job(job) == "deferred"
                assert repo.get_meta(conn, archive_zones.REQUEST_KEY) is None
        finally:
            engine.stop()


def test_rechecking_an_unchanged_zone_only_updates_the_check_time_and_revision(settings):
    with closing(_database(settings)) as conn:
        history.track(conn, ALD, settings, RULES, NOW)
        original = repo.zone_addresses(conn, [ALD])
        before = conn.total_changes
        assert history.update_zone(conn, ALD, RULES, NOW) == (len(original), set())
        assert conn.total_changes - before == 1
        before = conn.total_changes
        assert history.update_zone(conn, ALD, RULES, NOW, extra=[FAR]) == (len(original) + 1, {FAR})
        assert conn.total_changes - before == 2
        assert history.update_zone(conn, ALD, RULES, NOW) == (len(original), set())
        assert repo.zone_addresses(conn, [ALD]) == original
