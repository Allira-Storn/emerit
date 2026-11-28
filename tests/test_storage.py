# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
import json
import sqlite3
from dataclasses import replace
from pathlib import Path

from emerit.records import MarketItem, MarketSnapshot, PPObservation, SignalSighting, StationSighting
from emerit.storage import db, repo, schema
from emerit.storage.schema import STATS_COLUMNS


def _item(price: int, demand: int) -> MarketItem:
    return MarketItem(commodity="platinum", sell_price=price, buy_price=0, demand=demand, supply=0)


def test_market_observations_only_record_changes(conn: sqlite3.Connection) -> None:
    assert repo.record_market_observations(conn, 1, "2026-09-14T10:00:00Z", None, "eddn", [_item(100, 5)], None) == (
        1,
        0,
    )
    assert repo.record_market_observations(conn, 1, "2026-09-14T11:00:00Z", None, "eddn", [_item(100, 5)], None) == (
        0,
        1,
    )
    latest = conn.execute(
        "SELECT observed_at, last_confirmed_at FROM market_observations WHERE is_latest = 1"
    ).fetchone()
    assert latest["observed_at"] == "2026-09-14T10:00:00Z" and latest["last_confirmed_at"] == "2026-09-14T11:00:00Z"
    assert repo.record_market_observations(conn, 1, "2026-09-14T12:00:00Z", None, "eddn", [_item(120, 5)], None) == (
        1,
        0,
    )
    rows = conn.execute("SELECT sell_price, is_latest, change_kind FROM market_observations ORDER BY obs_id").fetchall()
    assert [tuple(r) for r in rows] == [(100, 0, "first"), (120, 1, "change")]
    # une observation plus ancienne qui arrive après reste de l'historique, sans toucher la ligne courante
    assert repo.record_market_observations(conn, 1, "2026-09-14T09:00:00Z", None, "eddn", [_item(90, 1)], None) == (
        1,
        0,
    )
    assert conn.execute("SELECT COUNT(*) FROM market_observations WHERE is_latest = 1").fetchone()[0] == 1
    assert conn.execute("SELECT change_kind FROM market_observations WHERE sell_price = 90").fetchone()[0] == "late"


def test_market_watchlist_filters_commodities(conn: sqlite3.Connection) -> None:
    items = [_item(100, 5), MarketItem(commodity="beer", sell_price=10, buy_price=12, demand=0, supply=500)]
    assert repo.record_market_observations(
        conn, 2, "2026-09-14T10:00:00Z", None, "eddn", items, frozenset({"platinum"})
    ) == (1, 0)
    assert repo.record_market_observations(conn, 3, "2026-09-14T10:00:00Z", None, "local", items, None) == (2, 0)


def test_late_order_cannot_revive_or_remove_a_more_recently_confirmed_quote(conn):
    def record(hour, price, demand, bracket=None):
        item = replace(_item(price, demand), demand_bracket=bracket)
        return repo.record_market_observations(conn, 1, f"2026-09-14T{hour}:00:00Z", None, "eddn", [item], None)

    def head():
        row = conn.execute(
            "SELECT sell_price, demand, demand_bracket, observed_at, last_confirmed_at FROM market_observations"
            " WHERE is_latest = 1"
        ).fetchone()
        return [*tuple(row)[:3], row["observed_at"][11:13], row["last_confirmed_at"][11:13]]

    assert record("10", 250000, 1000, 3) == (1, 0)
    assert record("14", 250000, 1000) == (0, 1)
    assert record("11", 0, 0, 0) == (1, 0)
    assert record("12", 250000, 1000, 1) == (1, 0)
    assert record("13", 250000, 1000, 3) == (0, 1)
    assert head() == [250000, 1000, 3, "10", "14"]
    assert record("15", 260000, 1000) == (1, 0)
    assert head() == [260000, 1000, 3, "15", "15"]
    assert record("16", 260000, 1000, 2) == (1, 0)
    assert record("17", 260000, 1000) == (0, 1)
    assert head() == [260000, 1000, 2, "16", "17"]
    assert record("18", 0, 0) == (1, 0)
    assert record("20", 0, 0) == (0, 1)
    assert record("19", 260000, 1000) == (1, 0)
    assert head() == [0, 0, None, "18", "20"]
    assert conn.execute("SELECT COUNT(*) FROM market_observations WHERE change_kind='late'").fetchone()[0] == 3


def _obs(
    observed_at: str, state: str = "Exploited", power: str | None = "Arissa Lavigny-Duval", cycle: int = 10
) -> PPObservation:
    return PPObservation(
        system_address=42,
        star_system="Test",
        observed_at=observed_at,
        gateway_at=None,
        source="eddn",
        event="FSDJump",
        controlling_power=power,
        powerplay_state=state,
        powers=[power] if power else [],
        control_progress=0.5,
        reinforcement=10,
        undermining=20,
        conflict_progress=None,
        cycle_id=cycle,
    )


def test_pp_observation_history_records_changes_and_samples(conn: sqlite3.Connection) -> None:
    assert repo.record_pp_observation(conn, _obs("2026-09-14T10:00:00Z"), 60) == "first"
    assert repo.record_pp_observation(conn, _obs("2026-09-14T10:30:00Z"), 60) == "confirmed"
    assert repo.record_pp_observation(conn, _obs("2026-09-14T11:30:00Z"), 60) == "sample"
    assert repo.record_pp_observation(conn, _obs("2026-09-14T12:00:00Z", state="Fortified"), 60) == "change"
    assert repo.record_pp_observation(conn, _obs("2026-09-14T09:00:00Z"), 60) == "late"
    assert repo.record_pp_observation(conn, _obs("2026-09-14T12:10:00Z", state="Fortified", cycle=11), 60) == "sample"
    kinds = [r[0] for r in conn.execute("SELECT change_kind FROM pp_observations ORDER BY obs_id").fetchall()]
    assert kinds == ["first", "sample", "change", "late", "sample"]
    system = conn.execute(
        "SELECT powerplay_state, pp_state_since, pp_observed_at, cycle_id, powers FROM systems"
    ).fetchone()
    assert system["powerplay_state"] == "Fortified"
    assert system["pp_state_since"] == "2026-09-14T12:00:00Z"
    assert system["pp_observed_at"] == "2026-09-14T12:10:00Z"
    assert system["cycle_id"] == 11
    assert json.loads(system["powers"]) == ["Arissa Lavigny-Duval"]


def test_signal_sightings_accumulate(conn: sqlite3.Connection) -> None:
    sighting = SignalSighting(
        1002,
        "Test Beta",
        "$MULTIPLAYER_SCENARIO79_TITLE;",
        "ResourceExtraction",
        None,
        "res_hazardous",
        "2026-09-14T10:00:00Z",
        "eddn",
    )
    repo.upsert_signal_sighting(conn, sighting)
    later = SignalSighting(
        1002,
        None,
        "$MULTIPLAYER_SCENARIO79_TITLE;",
        "ResourceExtraction",
        None,
        "res_hazardous",
        "2026-09-14T12:00:00Z",
        "journal",
        threat_level=3,
    )
    repo.upsert_signal_sighting(conn, later)
    row = conn.execute(
        "SELECT sightings, first_seen_at, last_seen_at, last_source, threat_level, star_system FROM signal_sightings"
    ).fetchone()
    assert tuple(row) == (2, "2026-09-14T10:00:00Z", "2026-09-14T12:00:00Z", "journal", 3, "Test Beta")


def test_station_flags_are_sticky(conn: sqlite3.Connection) -> None:
    first = StationSighting(
        9,
        1002,
        "Test Beta",
        "Stronghold Carrier",
        "SurfaceStation",
        {"Small": 4, "Medium": 4, "Large": 2},
        405.5,
        None,
        None,
        False,
        True,
        "2026-09-14T10:00:00Z",
        "journal",
    )
    repo.upsert_station(conn, first)
    again = StationSighting(
        9,
        None,
        None,
        "Stronghold Carrier",
        None,
        None,
        None,
        "$economy_HighTech;",
        ["dock"],
        False,
        False,
        "2026-09-14T11:00:00Z",
        "eddn",
    )
    repo.upsert_station(conn, again)
    row = conn.execute(
        "SELECT is_stronghold_carrier, station_type, station_economy, last_source, landing_pads FROM stations"
    ).fetchone()
    assert row["is_stronghold_carrier"] == 1 and row["station_type"] == "SurfaceStation"
    assert row["station_economy"] == "$economy_HighTech;" and row["last_source"] == "eddn"
    assert json.loads(row["landing_pads"]) == {"Small": 4, "Medium": 4, "Large": 2}


def test_market_snapshot_is_deduplicated_by_hash(conn: sqlite3.Connection) -> None:
    snapshot = MarketSnapshot(
        555, "Test Terminal", "Test Beta", "Outpost", "2026-09-14T18:30:30Z", None, "abc", 2, b"x", "startup"
    )
    assert repo.insert_market_snapshot(conn, snapshot) is True
    assert repo.insert_market_snapshot(conn, snapshot) is False
    assert conn.execute("SELECT COUNT(*) FROM market_snapshots").fetchone()[0] == 1


def test_eddn_stats_accumulate_and_status_summary(conn: sqlite3.Connection) -> None:
    repo.add_eddn_stats(
        conn, "2026-09-14T19", "journal/1", {"received": 5, "kept": 3, "bytes": 100, "dropped_scope": 2}
    )
    repo.add_eddn_stats(conn, "2026-09-14T19", "journal/1", {"received": 1, "kept": 1, "bytes": 10})
    row = conn.execute("SELECT received, kept, bytes, dropped_scope FROM eddn_stats").fetchone()
    assert tuple(row) == (6, 4, 110, 2)
    summary = repo.status_summary(conn)
    assert summary["journal_events"] == 0 and summary["market_snapshots"] == 0
    assert set(STATS_COLUMNS) >= {"received", "kept", "bytes"}


def test_prune_keeps_latest_rows(conn: sqlite3.Connection) -> None:
    repo.record_market_observations(conn, 1, "2020-01-01T00:00:00Z", None, "eddn", [_item(1, 1)], None)
    repo.record_market_observations(conn, 1, "2020-01-02T00:00:00Z", None, "eddn", [_item(2, 1)], None)
    assert repo.prune_market_observations(conn, 30) == 1
    assert conn.execute("SELECT COUNT(*) FROM market_observations").fetchone()[0] == 1


def test_write_transactions_take_the_lock_at_once() -> None:
    """Toute transaction d'écriture commence par `BEGIN IMMEDIATE` : en mode WAL, une transaction différée qui a lu
    échoue sans attendre (« database is locked ») dès qu'une autre connexion écrit (tâche d'historique, 25/09/2026)."""
    root = Path(__file__).resolve().parents[1] / "src" / "emerit"
    deferred = [
        f"{path.relative_to(root)}:{number}"
        for path in root.rglob("*.py")
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if 'execute("BEGIN")' in line or "execute('BEGIN')" in line
    ]
    assert deferred == []


def test_the_writer_waits_for_a_lock_held_by_another_connection(tmp_path: Path) -> None:
    """Une tâche tient le verrou d'écriture : le lot du direct attend son tour au lieu d'être rejeté."""
    import threading

    from emerit.storage.writer import Writer

    path = tmp_path / "emerit.sqlite3"
    conn = db.connect(path)
    schema.initialize(conn)
    writer = Writer(path, flush_interval=0.05)
    writer.start()
    assert writer.wait_ready()
    other = db.connect(path, check_same_thread=False)
    other.execute("PRAGMA busy_timeout=0")
    other.execute("BEGIN IMMEDIATE")
    other.execute("INSERT INTO meta (key, value) VALUES ('tache', 'longue')")
    release = threading.Timer(0.6, lambda: other.execute("COMMIT"))
    release.start()
    writer.submit(repo.set_meta, "direct", "écrit")
    assert writer.barrier(timeout=20)
    release.join()
    writer.stop()
    assert writer.failures == 0
    assert repo.get_meta(conn, "direct") == "écrit" and repo.get_meta(conn, "tache") == "longue"
    other.close()
    conn.close()
