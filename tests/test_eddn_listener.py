# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
import json
import threading
import zlib
from datetime import UTC, datetime

from emerit.config import Settings
from emerit.eddn import listener as listener_module
from emerit.eddn.listener import EddnListener
from emerit.eddn.normalize import SCHEMA_JOURNAL
from emerit.storage import db
from emerit.storage.writer import Writer

NOW = datetime(2026, 9, 14, 22, 0, 2, tzinfo=UTC)


class Frozen(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


def _packed(message: dict, gameversion: str = "4.4.1.1", timestamp: str = "2026-09-14T22:00:00Z") -> bytes:
    envelope = {
        "$schemaRef": SCHEMA_JOURNAL,
        "header": {
            "uploaderID": "x",
            "softwareName": "t",
            "softwareVersion": "0",
            "gameversion": gameversion,
            "gatewayTimestamp": timestamp,
        },
        "message": {"timestamp": timestamp, **message},
    }
    return zlib.compress(json.dumps(envelope).encode("utf-8"))


def test_listener_processes_messages_and_flushes_stats(settings: Settings, monkeypatch) -> None:
    monkeypatch.setattr(listener_module, "datetime", Frozen)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    writer = Writer(settings.db_path, flush_interval=0.05)
    writer.start()
    assert writer.wait_ready(10)
    listener = EddnListener(settings, writer, threading.Event())
    jump = {
        "event": "FSDJump",
        "StarSystem": "Chnouk",
        "SystemAddress": 11665802143169,
        "StarPos": [1.0, 2.0, 3.0],
        "ControllingPower": "Jerome Archer",
        "Powers": ["Jerome Archer"],
        "PowerplayState": "Stronghold",
    }
    packed = _packed(jump)
    listener.process_message(packed)
    listener.process_message(packed)  # doublon
    listener.process_message(_packed(jump, gameversion="3.8.0.0"))  # Legacy
    listener.process_message(b"pas du zlib")
    listener._flush_stats()
    assert writer.barrier(10)
    writer.stop()
    assert listener.received == 4 and listener.kept == 1 and listener.dropped_backpressure == 0
    conn = db.connect_readonly(settings.db_path)
    try:
        system = conn.execute("SELECT powerplay_state, pp_source FROM systems").fetchone()
        assert tuple(system) == ("Stronghold", "eddn")
        stats = {row["schema_ref"]: dict(row) for row in conn.execute("SELECT * FROM eddn_stats").fetchall()}
        journal = stats["journal/1"]
        assert journal["received"] == 3 and journal["kept"] == 1
        assert journal["dropped_duplicate"] == 1 and journal["dropped_legacy"] == 1
        assert stats["(illisible)"]["dropped_malformed"] == 1
    finally:
        conn.close()


def test_listener_keeps_same_system_events_at_distinct_times(settings: Settings, monkeypatch) -> None:
    monkeypatch.setattr(listener_module, "datetime", Frozen)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    writer = Writer(settings.db_path, flush_interval=0.05)
    writer.start()
    assert writer.wait_ready(10)
    try:
        listener = EddnListener(settings, writer, threading.Event())
        jump = {
            "event": "FSDJump",
            "StarSystem": "Synthetic",
            "SystemAddress": 1234567,
            "StarPos": [1.0, 2.0, 3.0],
            "ControllingPower": "Jerome Archer",
            "Powers": ["Jerome Archer"],
            "PowerplayState": "Stronghold",
        }
        listener.process_message(_packed(jump, timestamp="2026-09-14T22:00:00Z"))
        listener.process_message(_packed(jump, timestamp="2026-09-14T22:00:01Z"))
        assert writer.barrier(10) and listener.received == listener.kept == 2
    finally:
        writer.stop()
