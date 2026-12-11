# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Identity is captured only from synthetic raw journals and committed per file."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from emerit import fleet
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


def test_queue_refusal_keeps_original_ground_ops_and_defers_feed_until_acceptance(settings, monkeypatch):
    journal(settings, "Journal.synthetic.01.log", [("MiningRefined", {"Type": "iridium", "SystemAddress": 123})])
    writer = writer_for(settings)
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
