# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Identity is captured only from synthetic raw journals and committed per file."""

import json
import math
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest

from emerit import candidates, fleet, ground
from emerit.journal.events import RETAINED_EVENTS
from emerit.journal.status import SurfaceStatus
from emerit.journal.tailer import JournalTailer
from emerit.storage import db, repo
from emerit.storage.writer import Writer, WriteReceipt

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)
COLLECTION = "7c495baf-14d4-4b0f-a22c-e4c303cc55fa"


def journal(settings, name, events, *, append=False):
    path = settings.journal_dir / name
    with path.open("a" if append else "w", encoding="utf-8") as handle:
        for index, (kind, values) in enumerate(events, 1):
            handle.write(
                json.dumps({"event": kind, "timestamp": (NOW + timedelta(seconds=index)).isoformat(), **values}) + "\n"
            )
    return path


def writer_for(settings):
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    writer = Writer(settings.db_path, flush_interval=60)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    receipt = writer.submit_receipt(repo.set_meta, fleet.DATASET_KEY, COLLECTION)
    assert writer.barrier(10) and receipt.wait(0)
    return writer


def test_scope_redaction_committed_feed_and_file_isolation(settings):
    journal(
        settings,
        "Journal.synthetic.01.log",
        [
            ("Commander", {"Name": "Invented pilot", "FID": "F_SYNTHETIC"}),
            ("LoadGame", {"Commander": "Invented pilot", "FID": "F_SYNTHETIC", "ShipID": 0}),
            ("Loadout", {"ShipID": 0, "Ship": "anaconda", "Modules": []}),
            ("NewCommander", {"Name": "Invented pilot", "Commander": "Invented pilot", "FID": "F_SYNTHETIC"}),
        ],
    )
    journal(settings, "Journal.synthetic.02.log", [("Loadout", {"ShipID": 0, "Ship": "anaconda", "Modules": []})])
    writer = writer_for(settings)
    received = []
    tailer = JournalTailer(settings, writer, clock=lambda: NOW, on_committed=lambda rows: received.extend(rows))
    tailer.run_once()
    # The first file can already be committed before the second is composed.
    assert all(row.event != "Commander" for row in received)
    assert writer.barrier(10)
    assert received and all(row.event != "Commander" for row in received)
    writer.stop()
    with db.connect_readonly(settings.db_path) as conn:
        payloads = [row[0] for row in conn.execute("SELECT payload FROM journal_events")]
        assert not any("Invented pilot" in value or "F_SYNTHETIC" in value for value in payloads)
        rows = list(
            conn.execute(
                "SELECT f.file_name,e.commander_scope,e.fleet_ship_id FROM journal_events e"
                " JOIN journal_files f ON e.file_id=f.file_id WHERE event='Loadout' ORDER BY f.file_name"
            )
        )
        assert rows[0][1] == fleet.scope_for(COLLECTION, "F_SYNTHETIC") and rows[0][2] == 0
        assert rows[1][1] is None


def test_restart_uses_only_committed_file_cursor(settings):
    name = "Journal.synthetic.01.log"
    journal(settings, name, [("LoadGame", {"FID": "F_SYNTHETIC", "ShipID": 1})])
    writer = writer_for(settings)
    tailer = JournalTailer(settings, writer, clock=lambda: NOW)
    tailer.run_once()
    assert writer.barrier(10)
    writer.stop()
    journal(settings, name, [("Loadout", {"ShipID": 1, "Ship": "anaconda", "Modules": []})], append=True)
    writer = writer_for(settings)
    resumed = JournalTailer(settings, writer, clock=lambda: NOW)
    resumed.run_once()
    assert writer.barrier(10)
    writer.stop()
    with db.connect_readonly(settings.db_path) as conn:
        scope = conn.execute("SELECT commander_scope FROM journal_events WHERE event='Loadout'").fetchone()[0]
        assert scope == fleet.scope_for(COLLECTION, "F_SYNTHETIC")


@pytest.mark.parametrize("has_suffix", [False, True])
def test_rescan_repairs_only_null_proof_and_keeps_offsets(settings, monkeypatch, has_suffix):
    path = journal(
        settings,
        "Journal.synthetic.01.log",
        [
            ("LoadGame", {"FID": "F_SYNTHETIC", "ShipID": 1}),
            ("Loadout", {"ShipID": 1, "Ship": "anaconda", "Modules": []}),
        ],
    )
    writer = writer_for(settings)
    tailer = JournalTailer(settings, writer, clock=lambda: NOW)
    tailer.run_once()
    assert writer.barrier(10)

    def erase_scope(conn):
        conn.execute("UPDATE journal_events SET commander_scope=NULL,fleet_ship_id=NULL")
        conn.execute("UPDATE journal_files SET commander_scope=NULL")

    receipt = writer.submit_receipt(erase_scope)
    assert writer.barrier(10) and receipt.wait(0)
    with db.connect_readonly(settings.db_path) as conn:
        before = list(conn.execute("SELECT event_id,payload FROM journal_events"))
        offset = conn.execute("SELECT offset_bytes FROM journal_files").fetchone()[0]
    if has_suffix:
        journal(settings, path.name, [("LoadGame", {"FID": "F_SECOND", "ShipID": 3})], append=True)
    complete = path.read_bytes()
    with path.open("ab") as stream:
        stream.write(b'{"event":"unfinished')
    chunks = []
    process = tailer._process

    def observe(chunk, state, context):
        chunks.append(bytes(chunk))
        return process(chunk, state, context)

    monkeypatch.setattr(tailer, "_process", observe)
    for _ in range(2):
        chunks.clear()
        tailer.rescan()
        assert tailer.wait_rescan(10)
        assert b"".join(chunks) == complete
    writer.stop()
    with db.connect_readonly(settings.db_path) as conn:
        assert [tuple(row) for row in before] == [
            tuple(row)
            for row in conn.execute("SELECT event_id,payload FROM journal_events WHERE byte_offset < ?", (offset,))
        ]
        if has_suffix:
            row = conn.execute(
                "SELECT line_no,byte_offset,commander_scope FROM journal_events WHERE line_no=3"
            ).fetchone()
            assert tuple(row) == (3, offset, fleet.scope_for(COLLECTION, "F_SECOND"))
        assert conn.execute("SELECT offset_bytes FROM journal_files").fetchone()[0] == offset
        assert conn.execute("SELECT commander_scope FROM journal_files").fetchone()[0] == fleet.scope_for(
            COLLECTION, "F_SYNTHETIC"
        )


def test_failed_replay_is_not_received_by_an_unrelated_barrier(settings, monkeypatch):
    journal(settings, "Journal.synthetic.01.log", [("LoadGame", {"FID": "F_SYNTHETIC"})])
    writer = writer_for(settings)

    def fail(conn, *args):
        raise ValueError("invented replay failure")

    monkeypatch.setattr(repo, "insert_journal_rows", fail)
    tailer = JournalTailer(settings, writer, clock=lambda: NOW)
    tailer.rescan()
    assert writer.barrier(10)
    assert not tailer.wait_rescan(10)
    writer.stop()


def test_retention_includes_only_needed_fleet_and_save_boundaries():
    assert {
        "StoredShips",
        "ShipyardBuy",
        "ShipyardSell",
        "ShipyardTransfer",
        "SetUserShipName",
        "SellShipOnRebuy",
        "NewCommander",
        "ClearSavedGame",
    } <= RETAINED_EVENTS
    assert "Commander" not in RETAINED_EVENTS


def test_failed_live_chunk_retries_before_advancing_ram_and_feed_is_not_duplicated(settings, monkeypatch):
    journal(
        settings,
        "Journal.synthetic.01.log",
        [
            ("LoadGame", {"FID": "F_SYNTHETIC", "ShipID": 1}),
            ("GameModeChange", {"GameMode": "MainGame"}),
            ("Loadout", {"ShipID": 1, "Ship": "anaconda", "Modules": []}),
        ],
    )
    writer = writer_for(settings)
    original = repo.ingest_journal_batch
    failures = [True]

    def fail_once(conn, *args):
        if failures[0]:
            failures[0] = False
            raise ValueError("invented single live batch failure")
        return original(conn, *args)

    monkeypatch.setattr(repo, "ingest_journal_batch", fail_once)
    submitted = []
    tailer = JournalTailer(settings, writer, clock=lambda: NOW, on_rows=lambda rows: submitted.extend(rows))
    assert tailer.run_once() == 3
    assert writer.barrier(10)
    assert "Journal.synthetic.01.log" not in tailer.files
    with db.connect_readonly(settings.db_path) as conn:
        assert conn.execute("SELECT count(*) FROM journal_events").fetchone()[0] == 0
    assert tailer.run_once() == 3
    assert writer.barrier(10)
    assert tailer.run_once() == 0
    assert len(submitted) == 3 and tailer.events_total == 3 and tailer.lines_total == 3
    writer.stop()
    with db.connect_readonly(settings.db_path) as conn:
        assert conn.execute("SELECT count(*) FROM journal_events").fetchone()[0] == 3
        assert conn.execute("SELECT offset_bytes FROM journal_files").fetchone()[0] > 0


def ground_reader(settings, writer):
    submitted, committed = [], []
    tailer = JournalTailer(
        settings,
        writer,
        clock=lambda: NOW,
        on_rows=lambda rows: submitted.extend(rows),
        on_committed=lambda rows: committed.extend(rows),
    )
    tailer.status.poll = lambda: SurfaceStatus(NOW.isoformat(), "Synthetic 1", 10.0, 20.0, 0.0, 0.0, 1000000.0, "srv")
    return tailer, submitted, committed


def fail_next_ingest(monkeypatch):
    original = repo.ingest_journal_batch
    failed = [False]

    def fail_once(conn, *args):
        if not failed[0]:
            failed[0] = True
            raise ValueError("invented ground batch rollback")
        return original(conn, *args)

    monkeypatch.setattr(repo, "ingest_journal_batch", fail_once)


@pytest.mark.parametrize("tons", [1, 3])
def test_original_ground_insert_and_multirow_updates_survive_rollback(settings, monkeypatch, tons):
    journal(settings, "Journal.synthetic.01.log", [("MiningRefined", {"Type": "iridium", "SystemAddress": 123})] * tons)
    writer = writer_for(settings)
    fail_next_ingest(monkeypatch)
    tailer, submitted, committed = ground_reader(settings, writer)
    assert tailer.run_once() == tons and writer.barrier(10)
    with db.connect_readonly(settings.db_path) as conn:
        assert conn.execute("SELECT count(*) FROM ground_samples").fetchone()[0] == 0

    def never_poll_again():
        raise AssertionError("The retry must preserve the original ground observation")

    tailer.status.poll = never_poll_again
    assert tailer.run_once() == tons and writer.barrier(10)
    assert tailer.run_once() == 0
    assert len(submitted) == len(committed) == tailer.events_total == tons
    writer.stop()
    with db.connect_readonly(settings.db_path) as conn:
        samples = list(conn.execute("SELECT tonnes,latitude,longitude FROM ground_samples"))
        assert [tuple(row) for row in samples] == [(tons, 10.0, 20.0)]


def test_an_extra_harvest_ton_is_applied_once_after_rollback(settings, monkeypatch):
    name = "Journal.synthetic.01.log"
    journal(settings, name, [("MiningRefined", {"Type": "iridium", "SystemAddress": 123})])
    writer = writer_for(settings)
    tailer, submitted, committed = ground_reader(settings, writer)
    assert tailer.run_once() == 1 and writer.barrier(10) and tailer.run_once() == 0
    journal(
        settings,
        name,
        [
            (
                "MiningRefined",
                {"Type": "iridium", "SystemAddress": 123, "timestamp": (NOW + timedelta(seconds=2)).isoformat()},
            )
        ],
        append=True,
    )
    fail_next_ingest(monkeypatch)
    assert tailer.run_once() == 1 and writer.barrier(10)
    with db.connect_readonly(settings.db_path) as conn:
        assert conn.execute("SELECT tonnes FROM ground_samples").fetchone()[0] == 1
    assert tailer.run_once() == 1 and writer.barrier(10) and tailer.run_once() == 0
    writer.stop()
    assert len(submitted) == len(committed) == 2
    with db.connect_readonly(settings.db_path) as conn:
        assert [row[0] for row in conn.execute("SELECT tonnes FROM ground_samples")] == [2]


def refuse_next_submission(writer, monkeypatch):
    original = writer.submit_many_receipt
    refused = [False]

    def refuse_once(*args, **kwargs):
        if not refused[0]:
            refused[0] = True
            ticket = WriteReceipt()
            ticket.finish(False)
            return ticket
        return original(*args, **kwargs)

    monkeypatch.setattr(writer, "submit_many_receipt", refuse_once)


def test_queue_refusal_keeps_original_ground_ops_and_defers_feed_until_acceptance(settings, monkeypatch):
    journal(settings, "Journal.synthetic.01.log", [("MiningRefined", {"Type": "iridium", "SystemAddress": 123})])
    writer = writer_for(settings)
    refuse_next_submission(writer, monkeypatch)
    tailer, submitted, committed = ground_reader(settings, writer)
    assert tailer.run_once() == 0 and submitted == committed == []

    def never_poll_again():
        raise AssertionError("Rejected submissions also retain their original operations")

    tailer.status.poll = never_poll_again
    assert tailer.run_once() == 1 and writer.barrier(10) and tailer.run_once() == 0
    assert len(submitted) == len(committed) == tailer.lines_total == 1
    writer.stop()
    with db.connect_readonly(settings.db_path) as conn:
        assert [tuple(row) for row in conn.execute("SELECT tonnes,latitude,longitude FROM ground_samples")] == [
            (1, 10.0, 20.0)
        ]


def test_two_files_compose_harvest_only_after_the_original_predecessor_commits(settings, monkeypatch):
    journal(
        settings,
        "Journal.synthetic.01.log",
        [("MiningRefined", {"Type": "iridium", "SystemAddress": 123, "timestamp": NOW.isoformat()})],
    )
    journal(
        settings,
        "Journal.synthetic.02.log",
        [
            (
                "MiningRefined",
                {"Type": "iridium", "SystemAddress": 123, "timestamp": (NOW + timedelta(seconds=2)).isoformat()},
            )
        ],
    )
    writer = writer_for(settings)
    original = repo.ingest_journal_batch
    attempts = []

    def fail_first(conn, name, *args):
        attempts.append(name)
        if len(attempts) == 1:
            raise ValueError("invented predecessor rollback")
        return original(conn, name, *args)

    monkeypatch.setattr(repo, "ingest_journal_batch", fail_first)
    tailer, submitted, committed = ground_reader(settings, writer)
    for _ in range(4):
        tailer.run_once()
        assert writer.barrier(10)
    assert attempts == ["Journal.synthetic.01.log", "Journal.synthetic.01.log", "Journal.synthetic.02.log"]
    assert len(submitted) == len(committed) == tailer.events_total == tailer.lines_total == 2
    assert not tailer._pending_files and len(tailer.files) == 2
    writer.stop()
    with db.connect_readonly(settings.db_path) as conn:
        assert [row[0] for row in conn.execute("SELECT tonnes FROM ground_samples")] == [2]
        assert conn.execute("SELECT count(*) FROM journal_events").fetchone()[0] == 2
        assert all(row[0] > 0 for row in conn.execute("SELECT offset_bytes FROM journal_files"))


def refined(ore, second=0, system=123):
    return "MiningRefined", {
        "timestamp": (NOW + timedelta(seconds=second)).isoformat(),
        "Type": ore,
        "SystemAddress": system,
    }


def harvests(settings, system=123):
    with closing(db.connect_readonly(settings.db_path)) as conn:
        return [
            ground.sample_from_row(dict(row))
            for row in repo.ground_samples(conn, system, all_scopes=True)
            if row["reason"] == "harvest"
        ]


@pytest.mark.parametrize(
    ("ores", "expected"),
    [
        (["iridium", "$Iridium_Name;", "IRIDIUM"], {"iridium": 3}),
        (["iridium", "monazite", "iridium"], {"iridium": 2, "monazite": 1}),
        (["iridium", None, ""], {"iridium": 1}),
        ([None, "monazite", 7], {"monazite": 1}),
        ([None, " ", 7], {}),
    ],
    ids=["homogeneous", "mixed", "unknown-after", "unknown-first", "unknown-only"],
)
@pytest.mark.parametrize("step", [0, 1], ids=["same-time", "successive"])
def test_surface_burst_attributes_each_tonne_to_its_own_mineral(settings, ores, expected, step):
    journal(settings, "Journal.synthetic.01.log", [refined(ore, index * step) for index, ore in enumerate(ores)])
    writer = writer_for(settings)
    try:
        tailer, _, _ = ground_reader(settings, writer)
        assert tailer.run_once() == len(ores) and writer.barrier(10)
        assert tailer.run_once() == 0
    finally:
        writer.stop()
    samples = harvests(settings)
    summary = ground.harvest_summary(samples, None)
    assert summary["tonnes"] == len(ores)
    assert dict(summary["commodities"]) == expected
    assert summary["harvests"] == summary["drills"] == 1
    assert samples[0].at == NOW.isoformat() == summary["drills_at"]
    rows = ground.body_rows([], samples)
    assert ground.seen_commodities(rows) == set(expected)
    if sum(expected.values()) == len(ores) and len(expected) == 1:
        assert ground.working_rigs_by_commodity(rows, None, 4) == {"iridium": 1}
    else:
        assert not ground.working_rigs_by_commodity(rows, None, 4)
        assert rows[0]["children"][0]["commodity"] is None


@pytest.mark.parametrize("boundary", ["commander", "body", "system"])
@pytest.mark.parametrize("step", [0, 1], ids=["same-time", "successive"])
def test_surface_burst_cannot_span_an_observation_boundary(settings, boundary, step):
    name = "Journal.synthetic.01.log"
    journal(settings, name, [("Commander", {"FID": "F_FIRST", "timestamp": NOW.isoformat()}), refined("iridium")])
    writer = writer_for(settings)
    try:
        tailer, _, _ = ground_reader(settings, writer)
        assert tailer.run_once() == 2 and writer.barrier(10)
        assert tailer.run_once() == 0
        second = 456 if boundary == "system" else 123
        body = "Synthetic 2" if boundary == "body" else "Synthetic 1"
        tailer.status.poll = lambda: SurfaceStatus(NOW.isoformat(), body, 11.0, 21.0, 0.0, 0.0, 1000000.0, "srv")
        events = [refined("iridium", step, second)]
        if boundary == "commander":
            events.insert(0, ("Commander", {"FID": "F_SECOND", "timestamp": NOW.isoformat()}))
        journal(settings, name, events, append=True)
        assert tailer.run_once() == len(events) and writer.barrier(10)
    finally:
        writer.stop()
    samples = harvests(settings) + harvests(settings, 456)
    assert sorted((s.at, s.body, s.latitude, s.tonnes) for s in samples) == [
        (NOW.isoformat(), "Synthetic 1", 10.0, 1),
        ((NOW + timedelta(seconds=step)).isoformat(), body, 11.0, 1),
    ]
    if boundary == "system":
        assert len(harvests(settings, 456)) == 1


@pytest.mark.parametrize("resume", ["live", "refused", "rollback", "restart"])
@pytest.mark.parametrize("next_ore", ["iridium", "monazite"])
def test_surface_burst_keeps_minerals_once_across_committed_chunks(settings, monkeypatch, resume, next_ore):
    name = "Journal.synthetic.01.log"
    journal(settings, name, [refined("iridium")])
    writer = writer_for(settings)
    try:
        tailer, _, _ = ground_reader(settings, writer)
        assert tailer.run_once() == 1 and writer.barrier(10)
        assert tailer.run_once() == 0
        if resume == "restart":
            tailer, _, _ = ground_reader(settings, writer)
        journal(settings, name, [refined(next_ore), refined(next_ore, 1)], append=True)
        if resume == "refused":
            refuse_next_submission(writer, monkeypatch)
            assert tailer.run_once() == 0
        elif resume == "rollback":
            fail_next_ingest(monkeypatch)
            assert tailer.run_once() == 2 and writer.barrier(10)
        if resume in {"refused", "rollback"}:
            assert ground.harvest_summary(harvests(settings), None)["commodities"] == [("iridium", 1)]
            tailer.status.poll = lambda: pytest.fail("Retry must keep the original position")
        assert tailer.run_once() == 2 and writer.barrier(10)
        assert tailer.run_once() == 0
        tailer.rescan()
        assert tailer.wait_rescan(10)
    finally:
        writer.stop()
    samples = harvests(settings)
    summary = ground.harvest_summary(samples, None)
    assert summary["tonnes"] == 3
    assert dict(summary["commodities"]) == ({"iridium": 3} if next_ore == "iridium" else {"monazite": 2, "iridium": 1})
    assert {sample.at for sample in samples} == {NOW.isoformat()}
    assert len(samples) == 1


def test_shared_native_time_and_coordinates_do_not_mix_commanders_or_reuse_letters(settings):
    name = "Journal.synthetic.01.log"
    rows = []
    for owner, ore in [("F_FIRST", "iridium"), ("F_SECOND", "monazite")]:
        rows.extend([("LoadGame", {"FID": owner, "timestamp": NOW.isoformat()}), refined(ore)])
    journal(settings, name, rows)
    writer = writer_for(settings)
    try:
        tailer, _, _ = ground_reader(settings, writer)
        assert tailer.run_once() == len(rows) and writer.barrier(10)
    finally:
        writer.stop()
    first, second = harvests(settings)
    assert first.commander_scope and second.commander_scope and first.commander_scope != second.commander_scope
    assert first.at == second.at == NOW.isoformat() and first.key != second.key
    assert first.minerals == (("iridium", 1),) and second.minerals == (("monazite", 1),)
    with closing(db.connect_readonly(settings.db_path)) as conn:
        assert [row["commodity"] for row in repo.ground_samples(conn, 123)] == ["monazite"]
        assert candidates.ground_seen_by_body(conn, 123) == {"synthetic 1": {"monazite"}}
        letters = repo.ground_letters(conn, 123)
        assert {row["anchor"] for row in letters} == {f"harvest:{first.key}", f"harvest:{second.key}"}
        assert len({row["letter"] for row in letters}) == 2


def test_resumed_ride_without_launch_rejects_a_foreign_body_id(settings):
    journal(
        settings,
        "Journal.synthetic.01.log",
        [
            ("LoadGame", {"Ship": "mev_rhino", "FID": "F_FIRST"}),
            ("Location", {"InSRV": True, "Docked": False, "SystemAddress": 123, "Body": "Synthetic 1", "BodyID": 1}),
            ("MiningRefined", dict(refined("monazite", 3)[1], BodyID=2)),
            refined("iridium", 4),
        ],
    )
    writer = writer_for(settings)
    try:
        tailer, _, _ = ground_reader(settings, writer)
        assert tailer.run_once() == 4 and writer.barrier(10)
        assert tailer._sortie and tailer._sortie.active and tailer._sortie.launched_at is None
    finally:
        writer.stop()
    assert [(s.body_id, s.commodity, s.tonnes) for s in harvests(settings)] == [(1, "iridium", 1)]


def test_distinct_body_identifiers_and_explicit_status_conflicts_in_one_batch(settings):
    events = [
        ("MiningRefined", dict(refined(ore)[1], BodyID=body_id)) for body_id, ore in [(1, "iridium"), (2, "monazite")]
    ]
    events.append(("MiningRefined", dict(refined("gold")[1], Body="Synthetic 2")))
    journal(settings, "Journal.synthetic.01.log", events)
    writer = writer_for(settings)
    try:
        tailer, _, _ = ground_reader(settings, writer)
        assert tailer.run_once() == len(events) and writer.barrier(10)
    finally:
        writer.stop()
    samples = harvests(settings)
    assert [(s.body_id, s.commodity, s.tonnes) for s in samples] == [(1, "iridium", 1), (2, "monazite", 1)]
    assert len(ground.harvest_deposits(samples, None)) == 2


def test_rewind_then_append_counts_only_new_native_lines(settings):
    name = "Journal.synthetic.01.log"
    journal(
        settings,
        name,
        [("LoadGame", {"FID": "F_FIRST", "timestamp": NOW.isoformat()}), refined("iridium"), refined("monazite")],
    )
    writer = writer_for(settings)
    try:
        tailer, _, _ = ground_reader(settings, writer)
        assert tailer.run_once() == 3 and writer.barrier(10)

        def rewind(conn):
            conn.execute("UPDATE journal_files SET offset_bytes=0, line_count=0")

        assert writer.submit_receipt(rewind).accepted and writer.barrier(10)
        journal(settings, name, [refined("iridium")], append=True)
        tailer, _, _ = ground_reader(settings, writer)
        assert tailer.run_once() == 4 and writer.barrier(10)
    finally:
        writer.stop()
    (sample,) = harvests(settings)
    assert sample.tonnes == 3 and dict(sample.minerals) == {"iridium": 2, "monazite": 1}


def test_one_write_per_chunk_no_resurvey_for_homogeneous_continuation(settings, monkeypatch):
    from unittest.mock import Mock

    from emerit.storage import ground_harvests

    name = "Journal.synthetic.01.log"
    journal(settings, name, [refined("iridium")] * 100)
    writer = writer_for(settings)
    try:
        record = Mock(wraps=ground_harvests.record)
        freeze = Mock(wraps=repo.freeze_ground_letters)
        monkeypatch.setattr(ground_harvests, "record", record)
        monkeypatch.setattr(repo, "freeze_ground_letters", freeze)
        tailer, _, _ = ground_reader(settings, writer)
        assert tailer.run_once() == 100 and writer.barrier(10) and tailer.run_once() == 0
        journal(settings, name, [refined("iridium")] * 100, append=True)
        assert tailer.run_once() == 100 and writer.barrier(10)
        assert record.call_count == 2 and freeze.call_count == 1
    finally:
        writer.stop()
    assert harvests(settings)[0].tonnes == 200


def test_late_rollback_reverts_mixed_tonnes_cursor_letters_and_native_line(settings, monkeypatch):
    from emerit.journal import tailer as module
    from emerit.storage import ground_harvests

    name = "Journal.synthetic.01.log"
    journal(settings, name, [refined("iridium"), refined("monazite")])
    writer = writer_for(settings)
    try:
        reader, _, _ = ground_reader(settings, writer)
        original = module._check_import_cursor
        attempted = []

        def fail_late(conn, marker):
            if not attempted:
                attempted.append(conn.execute("SELECT tonnes FROM ground_samples").fetchone()[0])
                raise ValueError("synthetic interrupt after harvest")
            original(conn, marker)

        monkeypatch.setattr(module, "_check_import_cursor", fail_late)
        assert reader.run_once() == 2 and writer.barrier(10)
        assert attempted == [2]
        with closing(db.connect_readonly(settings.db_path)) as conn:
            assert repo.get_meta(conn, ground_harvests.CURSOR) is None
            for table in ("ground_samples", "ground_letters", "journal_files"):
                assert not conn.execute(f"SELECT 1 FROM {table}").fetchall()
        assert reader.run_once() == 2 and writer.barrier(10)
    finally:
        writer.stop()
    (sample,) = harvests(settings)
    assert sample.tonnes == 2 and dict(sample.minerals) == {"iridium": 1, "monazite": 1}


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("drift, expected", [(5, 1), (350, 2)])
def test_burst_position_across_chunks_uses_deposit_range(settings, restart, drift, expected):
    name = "Journal.synthetic.01.log"
    journal(settings, name, [refined("iridium")])
    writer = writer_for(settings)
    try:
        reader, _, _ = ground_reader(settings, writer)
        assert reader.run_once() == 1 and writer.barrier(10) and reader.run_once() == 0
        if restart:
            reader, _, _ = ground_reader(settings, writer)
        second = (NOW + timedelta(seconds=2)).isoformat()
        reader.status.poll = lambda: SurfaceStatus(
            second, "Synthetic 1", 10 + math.degrees(drift / 1000000), 20, 0, 0, 1000000, "srv"
        )
        journal(settings, name, [refined("monazite", 2)], append=True)
        assert reader.run_once() == 1 and writer.barrier(10)
    finally:
        writer.stop()
    samples = harvests(settings)
    assert len(samples) == expected
    assert samples[0].latitude == 10 and samples[0].at == NOW.isoformat()
    if expected == 2:
        assert samples[1].at == second and samples[1].commodity == "monazite"
        assert samples[0].commodity == "iridium"
    else:
        assert dict(samples[0].minerals) == {"iridium": 1, "monazite": 1}
