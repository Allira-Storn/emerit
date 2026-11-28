# SPDX-License-Identifier: GPL-3.0-or-later
"""Local presence coverage is complete, dated and independent of followed targets."""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import UTC, datetime
from threading import Event

import pytest

from emerit import i18n, strategy
from emerit.app import faction_preview, settings_view

NOW = datetime(2026, 10, 26, 12, tzinfo=UTC)
RAW = "  SYNTH Local Group  "
FACTION = "SYNTH. Local Group"


def populate(conn):
    conn.executescript(
        "CREATE TABLE systems(system_address INTEGER PRIMARY KEY, name TEXT);"
        "CREATE TABLE system_factions(system_address INTEGER, faction TEXT, observed_at TEXT, source TEXT,"
        " PRIMARY KEY(system_address, faction));"
    )
    conn.executemany("INSERT INTO systems VALUES(?, ?)", [(1, "Same name"), (2, "Same name"), (4, "Other system")])
    conn.executemany(
        "INSERT INTO system_factions VALUES(?, ?, ?, ?)",
        [
            (1, FACTION, "2026-10-26T10:00:00Z", "synthetic"),
            (2, FACTION, "2026-10-27T10:00:00Z", "synthetic"),
            (2**53 + 1, FACTION, "invalid date", "synthetic"),
            (4, "Different followed faction", "2026-10-26T11:00:00Z", "synthetic"),
        ],
    )
    conn.commit()
    return conn


@pytest.fixture
def local():
    conn = populate(sqlite3.connect(":memory:"))
    yield conn
    conn.close()


def read(conn, typed=RAW, **kwargs):
    return faction_preview.read(
        conn,
        typed,
        resolve=kwargs.pop("resolve", strategy.resolve_faction),
        clock=lambda: NOW,
        cancelled=kwargs.pop("cancelled", lambda: False),
        **kwargs,
    )


def test_local_presence_uses_the_typed_canonical_faction_and_keeps_unknown_names(local):
    result = read(local)
    assert result.status == "received" and result.typed == RAW and result.resolved == FACTION
    assert result.count == 3 and result.read_at == NOW
    assert [(row.address, row.name) for row in result.rows] == [(1, "Same name"), (2, "Same name"), (2**53 + 1, None)]
    assert result.rows[0].age_seconds == 7200
    assert result.rows[1].observed is None and result.rows[1].age_seconds is None
    assert result.rows[2].observed is None and result.rows[2].age_seconds is None
    assert faction_preview.valid(result, RAW)
    assert local.total_changes == 7


def test_empty_and_unrecognized_do_not_become_known_zero(local):
    statements = []
    local.set_trace_callback(statements.append)
    empty = read(local, "  ")
    assert empty.status == "empty" and empty.count is None and statements == []
    missing = read(local, "SYNTH Unknown")
    assert missing.status == "unrecognized" and missing.count is None and not missing.rows
    assert faction_preview.valid(missing, "SYNTH Unknown")


def test_known_resolved_name_with_no_local_rows_is_known_zero(local):
    result = read(local, resolve=lambda _conn, _text: "SYNTH Resolved without rows")
    assert result.status == "received" and result.count == 0 and result.rows == ()
    assert faction_preview.valid(result, RAW)


def test_complete_list_limit_refuses_a_partial_total(local, monkeypatch):
    monkeypatch.setattr(faction_preview, "ROW_LIMIT", 2)
    result = read(local)
    assert result.status == "unavailable" and result.count is None and result.rows == ()


def test_cancellation_before_or_after_resolution_never_yields_a_partial_total(local):
    cancelled = Event()
    cancelled.set()
    statements = []
    local.set_trace_callback(statements.append)
    assert read(local, cancelled=cancelled.is_set).status == "unavailable"
    assert statements == []
    cancelled.clear()

    def resolve(conn, typed):
        answer = strategy.resolve_faction(conn, typed)
        cancelled.set()
        return answer

    assert read(local, resolve=resolve, cancelled=cancelled.is_set).count is None
    assert not any("LEFT JOIN" in statement for statement in statements)


def test_cooperative_budget_after_opening_refuses_late_resolution(local, monkeypatch):
    elapsed = [0.0]
    monkeypatch.setattr(faction_preview.time, "monotonic", lambda: elapsed[0])

    def resolve(conn, typed):
        answer = strategy.resolve_faction(conn, typed)
        elapsed[0] = 4.0
        return answer

    assert read(local, resolve=resolve).status == "unavailable"
    assert local.execute("SELECT COUNT(*) FROM system_factions").fetchone()[0] == 4


def test_concurrent_commit_invalidates_the_whole_received_list(tmp_path):
    path = tmp_path / "synthetic.sqlite3"
    writer = populate(sqlite3.connect(path))
    reader = sqlite3.connect(path)
    try:

        def resolve(conn, typed):
            answer = strategy.resolve_faction(conn, typed)
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE system_factions SET observed_at='2026-10-26T11:00:00Z' WHERE system_address=1")
            writer.commit()
            return answer

        result = read(reader, resolve=resolve)
        assert result.status == "unavailable" and result.count is None and result.rows == ()
    finally:
        reader.close()
        writer.close()


def test_missing_schema_is_unavailable_and_resets_progress_handler():
    conn = sqlite3.connect(":memory:")
    try:
        result = read(conn)
        assert result.status == "unavailable" and result.count is None
        assert conn.execute("SELECT 1").fetchone()[0] == 1
    finally:
        conn.close()


@pytest.mark.parametrize("stamp", [None, "", "bad", "2026-10-26T11:00:00", "2026-10-27T12:00:00Z"])
def test_invalid_naive_and_future_observation_dates_are_unknown(stamp):
    assert faction_preview.observation(stamp, NOW) == (None, None)


@pytest.mark.parametrize("language", ["fr", "en"])
def test_ram_presentation_has_exact_rows_and_never_invents_dates(local, language):
    snapshot = read(local)
    lang = i18n.lang(language, strict=True)
    compact = settings_view.faction_preview_view(snapshot, lang)
    details = settings_view.faction_preview_view(snapshot, lang, include_rows=True)
    assert compact["rows"] == [] and len(details["rows"]) == snapshot.count == 3
    assert compact["name"] == details["name"] and compact["read_at"] == details["read_at"]
    assert not any("⟦" in str(value) for value in details.values())
    assert "9007199254740993" in details["rows"][2]["cells"][0][0]
    for row in details["rows"][1:]:
        assert row["cells"][1][0] == lang.tr("Date inconnue")
        assert row["cells"][2][0] == lang.tr("Âge inconnu")
    assert details["rows"][0]["cells"][2][0] == lang.tr("{0} h").format("2")


@pytest.mark.parametrize(
    "change",
    [
        {"resolved": None},
        {"read_at": None},
        {"rows": ["bad"]},
        {"status": "unknown"},
        {"rows": ("bad",)},
        {"rows": (), "resolved": ""},
    ],
)
def test_malformed_received_snapshot_is_rejected_before_projection(local, change):
    assert not faction_preview.valid(replace(read(local), **change), RAW)


def test_presence_identity_and_age_cannot_be_forged_by_a_worker_payload(local):
    snapshot = read(local)
    for row in (
        replace(snapshot.rows[0], address=True),
        replace(snapshot.rows[0], age_seconds=0),
        replace(snapshot.rows[0], observed_at="bad"),
    ):
        assert not faction_preview.valid(replace(snapshot, rows=(row,)), RAW)
    assert not faction_preview.valid(replace(snapshot, rows=(snapshot.rows[0], snapshot.rows[0])), RAW)


def test_engine_adapter_refuses_changed_settings_before_opening(settings, monkeypatch):
    from emerit.app.engine import AppEngine

    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("Changed context must not open a database"))
    assert (
        engine.squadron_faction_preview(RAW, expected_settings=replace(settings), cancelled=lambda: False).status
        == "unavailable"
    )
    assert engine.squadron_faction_preview(" ", expected_settings=settings, cancelled=lambda: False).status == "empty"


def test_engine_adapter_closes_its_reader_on_private_error(settings, monkeypatch):
    from emerit.app.engine import AppEngine

    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    closed = []

    class Reader:
        def set_progress_handler(self, *_args):
            pass

        def execute(self, *_args):
            raise sqlite3.OperationalError("Private synthetic path must not escape")

        def close(self):
            closed.append(True)

    monkeypatch.setattr(engine, "_read", Reader)
    result = engine.squadron_faction_preview(RAW, expected_settings=settings, cancelled=lambda: False)
    assert result.status == "unavailable" and closed == [True]
