# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
import json
import zlib

from emerit.config import Settings
from emerit.journal.market_snapshot import MarketSnapshotter
from emerit.storage import db
from emerit.storage.writer import Writer
from tests.conftest import market_json


def _writer(settings: Settings) -> Writer:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    writer = Writer(settings.db_path, flush_interval=0.05)
    writer.start()
    assert writer.wait_ready(10)
    return writer


def test_capture_stores_snapshot_and_local_observations(settings: Settings) -> None:
    payload = json.dumps(market_json(), ensure_ascii=False).encode("utf-8")
    (settings.journal_dir / "Market.json").write_bytes(payload)
    writer = _writer(settings)
    snapshotter = MarketSnapshotter(settings.journal_dir, writer, sleep=lambda _: None)
    assert snapshotter.capture("journal:Market", expected_market_id=555, expected_timestamp="2026-09-14T18:30:30Z")
    assert snapshotter.capture("startup")  # même contenu : pas de doublon de capture
    assert writer.barrier(10)
    writer.stop()
    conn = db.connect_readonly(settings.db_path)
    try:
        snapshots = conn.execute("SELECT market_id, item_count, trigger, payload_zlib FROM market_snapshots").fetchall()
        assert len(snapshots) == 1 and snapshots[0]["item_count"] == 2 and snapshots[0]["trigger"] == "journal:Market"
        assert json.loads(zlib.decompress(snapshots[0]["payload_zlib"]))["MarketID"] == 555
        rows = conn.execute(
            "SELECT commodity, sell_price, demand, source FROM market_observations ORDER BY commodity"
        ).fetchall()
        assert [tuple(r) for r in rows] == [("beer", 180, 0, "local"), ("platinum", 57520, 2742, "local")]
        market = conn.execute("SELECT system_name, station_name, is_carrier FROM markets").fetchone()
        assert tuple(market) == ("Test Beta", "Test Terminal", 0)
    finally:
        conn.close()


def test_capture_refuses_mismatching_market(settings: Settings) -> None:
    (settings.journal_dir / "Market.json").write_text(json.dumps(market_json(market_id=999)), encoding="utf-8")
    writer = _writer(settings)
    sleeps: list[float] = []
    snapshotter = MarketSnapshotter(settings.journal_dir, writer, retries=3, sleep=sleeps.append)
    assert not snapshotter.capture("journal:Market", expected_market_id=555)
    assert len(sleeps) == 2
    assert not snapshotter.capture("journal:Market", expected_market_id=999, expected_timestamp="2026-09-14T12:00:00Z")
    writer.stop()


def test_capture_tolerates_partial_file(settings: Settings) -> None:
    path = settings.journal_dir / "Market.json"
    path.write_text(
        '{"timestamp":"2026-09-14T18:30:30Z","event":"Market","MarketID":555,"Items":[{"Name":', encoding="utf-8"
    )
    writer = _writer(settings)

    def complete(_: float) -> None:
        path.write_text(json.dumps(market_json()), encoding="utf-8")

    snapshotter = MarketSnapshotter(settings.journal_dir, writer, retries=3, sleep=complete)
    assert snapshotter.capture("startup")
    writer.stop()
    assert not MarketSnapshotter(settings.journal_dir / "absent", writer, sleep=lambda _: None).capture("startup")
