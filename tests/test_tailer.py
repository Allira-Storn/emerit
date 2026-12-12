# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
import json
import threading
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from emerit.config import Settings
from emerit.journal import tailer as tailer_module
from emerit.journal.tailer import JournalTailer
from emerit.storage import db
from emerit.storage.writer import Writer
from tests.conftest import sample_events, write_journal


class RecordingSnapshotter:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int | None, str | None]] = []

    def capture(
        self, trigger: str, expected_market_id: int | None = None, expected_timestamp: str | None = None
    ) -> bool:
        self.calls.append((trigger, expected_market_id, expected_timestamp))
        return True


def _writer(settings: Settings) -> Writer:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    writer = Writer(settings.db_path, flush_interval=0.05)
    writer.start()
    assert writer.wait_ready(10)
    return writer


def test_initial_import_resumes_committed_chunks_and_completes_an_oversized_tail(settings, monkeypatch):
    monkeypatch.setattr(tailer_module, "MAX_PENDING_LINES", 1)
    monkeypatch.setattr(tailer_module, "MAX_PENDING_BYTES", 64)
    first, following = sample_events()[2], sample_events()[-1]
    following["padding"] = "x" * 2048
    line = json.dumps(following)
    path = write_journal(settings.journal_dir, "Journal.synthetic.01.log", [first], partial=line)
    writer = _writer(settings)
    try:
        original = JournalTailer(settings, writer)
        with db.connect(settings.db_path) as conn, db.write_transaction(conn):
            marker = tailer_module.begin_initial_import(conn, settings)
        assert marker
        original.load_state()
        assert original._read_file(path) == 1 and writer.barrier(10)
    finally:
        writer.stop()
    writer = _writer(settings)
    try:
        with db.connect(settings.db_path) as conn, db.write_transaction(conn):
            assert tailer_module.begin_initial_import(conn, settings) == marker
        observed = []
        reader = JournalTailer(settings, writer, on_rows=lambda rows: observed.extend(row.event for row in rows))
        assert reader._import_existing() and not observed
        with monkeypatch.context() as patch:

            def no_read(*args):
                raise AssertionError("An unchanged partial line was read again")

            patch.setattr(tailer_module, "_next_line", no_read)
            assert reader.run_once() == 0
        with path.open("ab") as handle:
            handle.write(b"\n")
        assert reader.run_once() == 1 and writer.barrier(10)
        assert observed == ["PowerplayMerits"]
        with db.connect_readonly(settings.db_path) as conn:
            assert conn.execute("SELECT count(*) FROM journal_events").fetchone()[0] == 2
            event = conn.execute(
                "SELECT system_address,payload FROM journal_events WHERE event='PowerplayMerits'"
            ).fetchone()
            assert event[0] == first["SystemAddress"] and json.loads(event[1])["padding"] == following["padding"]
    finally:
        writer.stop()


def test_initial_import_waits_for_unreadable_predecessor_and_its_own_writes(settings, monkeypatch):
    first = write_journal(settings.journal_dir, "Journal.synthetic.01.log", [sample_events()[2]])
    write_journal(settings.journal_dir, "Journal.synthetic.02.log", [sample_events()[-1]])
    writer = _writer(settings)
    reader = JournalTailer(settings, writer)
    try:
        original = type(first).open
        with monkeypatch.context() as patch:

            def unreadable(path, *args, **kwargs):
                if path == first:
                    raise PermissionError("synthetic busy file")
                return original(path, *args, **kwargs)

            patch.setattr(type(first), "open", unreadable)
            assert not reader._import_existing()
        with db.connect_readonly(settings.db_path) as conn:
            assert not conn.execute("SELECT 1 FROM journal_files").fetchone()
        with monkeypatch.context() as patch:

            def reject(*args, **kwargs):
                ticket = tailer_module.WriteReceipt()
                ticket.finish(False)
                return ticket

            patch.setattr(writer, "submit_many_receipt", reject)
            assert not reader._import_existing()
        assert reader._import_existing()
        with db.connect_readonly(settings.db_path) as conn:
            row = conn.execute("SELECT system_address FROM journal_events WHERE event='PowerplayMerits'").fetchone()
            assert row[0] == 1001
    finally:
        writer.stop()


@pytest.mark.parametrize("skip", [False, True])
def test_unrelated_cli_cursor_revokes_the_pending_initial_import(settings, tmp_path, skip):
    directory = settings.journal_dir if skip else tmp_path / "other-journals"
    directory.mkdir(exist_ok=True)
    other = replace(settings, journal_dir=directory, journal_backfill=not skip)
    write_journal(directory, "Journal.synthetic.01.log", sample_events()[:2])
    writer = _writer(settings)
    try:
        with db.connect(settings.db_path) as conn, db.write_transaction(conn):
            assert tailer_module.begin_initial_import(conn, settings)
        reader = JournalTailer(other, writer)
        reader.run_once()
        assert writer.barrier(10)
        with db.connect(settings.db_path) as conn, db.write_transaction(conn):
            assert tailer_module.begin_initial_import(conn, settings) is None
    finally:
        writer.stop()


def test_initial_import_waits_for_the_rest_of_a_file_after_a_late_receipt(settings, monkeypatch):
    monkeypatch.setattr(tailer_module, "MAX_PENDING_LINES", 1)
    path = write_journal(settings.journal_dir, "Journal.synthetic.01.log", sample_events()[:2])
    writer = _writer(settings)
    try:
        reader = JournalTailer(settings, writer)
        reader.load_state()
        assert reader._read_file(path) == 1 and writer.barrier(10)
        # A poll that returned zero while waiting can receive its committed chunk just afterwards.
        with monkeypatch.context() as patch:
            patch.setattr(reader, "_read_file", lambda _path: 0)
            assert not reader._import_existing()
        assert 0 < reader.files[path.name].offset < path.stat().st_size
        assert reader._import_existing()
        assert reader.files[path.name].line_count == 2
    finally:
        writer.stop()


def test_local_combat_signals_are_site_sightings_without_claiming_a_visit(settings):
    observed = [
        ("NavBeacon", "$MULTIPLAYER_SCENARIO80_TITLE;"),
        ("Combat", "$Warzone_PointRace_Med:#index=3;"),
        ("Combat", "$Warzone_PointRace_Other:#index=4;"),
        ("NavBeacon", "$Warzone_PointRace_Low:#index=5;"),
    ]
    events = [
        dict(
            timestamp="2026-09-14T18:31:00Z",
            event="FSSSignalDiscovered",
            SystemAddress=4321,
            SignalName=name,
            SignalType=kind,
        )
        for kind, name in observed
    ]
    write_journal(settings.journal_dir, "Journal.synthetic.01.log", events)
    writer = _writer(settings)
    try:
        reader = JournalTailer(settings, writer)
        assert reader.run_once() == len(events) and writer.barrier(10)
        assert reader.run_once() == 0
        with db.connect_readonly(settings.db_path) as conn:
            assert {
                tuple(row)
                for row in conn.execute("SELECT signal_class,sightings FROM signal_sightings WHERE system_address=4321")
            } == {("compromised_nav_beacon", 1), ("bgs_cz_med", 1)}
            assert not conn.execute("SELECT 1 FROM journal_events").fetchone()
    finally:
        writer.stop()


def test_tailer_ingests_retained_events_and_resumes(settings: Settings) -> None:
    events = sample_events()
    path = write_journal(
        settings.journal_dir,
        "Journal.2026-09-14T175900.01.log",
        events[:-2],
        partial='{"timestamp":"2026-09-14T18:31:00Z","event":"MarketSell","Mar',
    )
    writer = _writer(settings)
    snapshotter = RecordingSnapshotter()
    clock = lambda: datetime(2026, 9, 14, 18, 31, 0, tzinfo=UTC)  # noqa: E731
    tailer = JournalTailer(settings, writer, snapshotter, threading.Event(), clock=clock)
    consumed = tailer.run_once()
    assert consumed == len(events) - 2
    assert writer.barrier(10)
    conn = db.connect_readonly(settings.db_path)
    try:
        retained = [r[0] for r in conn.execute("SELECT event FROM journal_events ORDER BY line_no").fetchall()]
        assert "Music" not in retained and "Fileheader" in retained and "Market" in retained
        assert (
            conn.execute("SELECT COUNT(*) FROM journal_events WHERE event = 'FSSSignalDiscovered'").fetchone()[0] == 2
        )
        file_row = conn.execute("SELECT offset_bytes, line_count, game_version, part FROM journal_files").fetchone()
        assert (
            file_row["line_count"] == len(events) - 2
            and file_row["game_version"] == "4.4.1.1"
            and file_row["part"] == 1
        )
        assert file_row["offset_bytes"] < path.stat().st_size  # la ligne partielle n'est pas consommée
        payload = json.loads(conn.execute("SELECT payload FROM journal_events WHERE event = 'LoadGame'").fetchone()[0])
        assert "Commander" not in payload
    finally:
        conn.close()
    assert snapshotter.calls == [("journal:Market", 555, "2026-09-14T18:30:30Z")]
    assert tailer.run_once() == 0

    # la ligne partielle se complète, puis un nouvel événement arrive
    with path.open("a", encoding="utf-8") as handle:
        handle.write('ketID":555,"Type":"platinum","Count":10,"SellPrice":57520,"TotalSale":575200,"AvgPricePaid":0}\n')
        handle.write(json.dumps(events[-1]) + "\n")
    assert tailer.run_once() == 2
    assert writer.barrier(10)
    writer.stop()
    conn = db.connect_readonly(settings.db_path)
    try:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM journal_events WHERE event IN ('MarketSell', 'PowerplayMerits')"
            ).fetchone()[0]
            == 2
        )
        assert conn.execute("SELECT offset_bytes FROM journal_files").fetchone()[0] == path.stat().st_size
        assert (
            conn.execute("SELECT system_address FROM journal_events WHERE event = 'PowerplayMerits'").fetchone()[0]
            == 1002
        )
    finally:
        conn.close()

    # un nouveau tailer reprend depuis l'offset persistant sans relire
    writer2 = _writer(settings)
    tailer2 = JournalTailer(settings, writer2, None, threading.Event(), clock=clock)
    tailer2.load_state()
    assert tailer2.context.system_address == 1002
    assert tailer2.run_once() == 0
    writer2.stop()


def test_backfill_disabled_skips_existing_content(settings: Settings) -> None:
    no_backfill = replace(settings, journal_backfill=False)
    path = write_journal(no_backfill.journal_dir, "Journal.2026-09-14T175900.01.log", sample_events()[:5])
    writer = _writer(no_backfill)
    tailer = JournalTailer(no_backfill, writer, None, threading.Event())
    assert tailer.run_once() == 0
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(sample_events()[-1]) + "\n")
    assert tailer.run_once() == 1
    assert writer.barrier(10)
    writer.stop()
    conn = db.connect_readonly(no_backfill.db_path)
    try:
        events = [r[0] for r in conn.execute("SELECT event FROM journal_events").fetchall()]
        assert events == ["PowerplayMerits"]
        assert conn.execute("SELECT line_count FROM journal_files").fetchone()[0] == 6
    finally:
        conn.close()


def test_rescan_adds_newly_retained_events_without_replaying(settings: Settings, monkeypatch) -> None:
    from emerit.journal import events as events_module

    honk = {
        "timestamp": "2026-09-14T18:32:00Z",
        "event": "FSSDiscoveryScan",
        "Progress": 1.0,
        "BodyCount": 3,
        "NonBodyCount": 1,
        "SystemName": "Test Beta",
        "SystemAddress": 1002,
    }
    write_journal(settings.journal_dir, "Journal.2026-09-14T175900.01.log", [*sample_events(), honk])
    # première ingestion par une version qui ne retenait pas FSSDiscoveryScan
    monkeypatch.setattr(events_module, "RETAINED_EVENTS", events_module.RETAINED_EVENTS - {"FSSDiscoveryScan"})
    writer = _writer(settings)
    tailer = JournalTailer(settings, writer, None, threading.Event())
    assert tailer.run_once() == len(sample_events()) + 1
    assert writer.barrier(10)
    writer.stop()
    monkeypatch.undo()
    conn = db.connect_readonly(settings.db_path)
    try:
        before = conn.execute("SELECT COUNT(*) FROM journal_events").fetchone()[0]
        pp_before = conn.execute("SELECT COUNT(*) FROM pp_observations").fetchone()[0]
        file_before = tuple(conn.execute("SELECT offset_bytes, line_count FROM journal_files").fetchone())
    finally:
        conn.close()
    writer2 = _writer(settings)
    tailer2 = JournalTailer(settings, writer2, None, threading.Event())
    tailer2.load_state()
    lines, submitted = tailer2.rescan()
    assert writer2.barrier(10)
    assert lines == len(sample_events()) + 1 and submitted == before + 1
    assert tailer2.run_once() == 0
    writer2.stop()
    conn = db.connect_readonly(settings.db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM journal_events").fetchone()[0] == before + 1
        row = conn.execute(
            "SELECT system_address, star_system FROM journal_events WHERE event = 'FSSDiscoveryScan'"
        ).fetchone()
        assert row["system_address"] == 1002 and row["star_system"] == "Test Beta"
        assert conn.execute("SELECT COUNT(*) FROM pp_observations").fetchone()[0] == pp_before
        assert tuple(conn.execute("SELECT offset_bytes, line_count FROM journal_files").fetchone()) == file_before
    finally:
        conn.close()
