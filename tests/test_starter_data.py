# SPDX-License-Identifier: GPL-3.0-or-later
"""Starter-data traces keep their raw presence and never acquire current provenance."""

from __future__ import annotations

import copy
import sqlite3
import threading
from dataclasses import replace
from datetime import UTC, datetime
from queue import Queue
from types import SimpleNamespace

import pytest

from emerit import collector, i18n, seed
from emerit.app import engine as engine_module
from emerit.app import frame_view
from emerit.app.engine import AppEngine
from emerit.storage import db, repo

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)
INSTALLED, DECLINED = seed.INSTALLED_META_KEY, seed.DECLINED_META_KEY


@pytest.fixture
def app_engine(settings):
    quiet = replace(settings, jobs_enabled=False, offline_mode=True, update_check=False)
    collector.prepare_database(quiet)
    engine = AppEngine(quiet, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    try:
        yield engine
    finally:
        engine.stop()


@pytest.mark.parametrize(
    ("markers", "expected_markers"),
    [
        ({}, {}),
        ({INSTALLED: ""}, {INSTALLED: ""}),
        ({INSTALLED: b"\xffopaque"}, {INSTALLED: b"\xffopaque"}),
        ({INSTALLED: 123}, {INSTALLED: "123"}),
        ({INSTALLED: 1.25}, {INSTALLED: "1.25"}),
        ({DECLINED: "invalid"}, {DECLINED: "invalid"}),
        (
            {INSTALLED: "2024-02-03T04:05:06+01:00", DECLINED: "2023-01-02T00:00:00Z"},
            {INSTALLED: "2024-02-03T04:05:06+01:00", DECLINED: "2023-01-02T00:00:00Z"},
        ),
    ],
)
def test_start_reads_only_the_two_markers_on_its_existing_connection(
    app_engine, markers, expected_markers, monkeypatch
):
    engine = app_engine
    conn = engine._connection()
    for key, value in {**markers, "import:galaxy_dump:at": "UNRELATED", "private:ignored": "IGNORED"}.items():
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, key, value)
        conn.execute("COMMIT")
    queries = []
    conn.set_trace_callback(queries.append)
    assert engine.health()["starter_data"] is None
    engine.start()
    assert engine._job_conn is conn and engine._job_conn_path == str(engine.settings.db_path)
    marker_reads = [query for query in queries if "SELECT key, value FROM meta" in query]
    assert len(marker_reads) == 1
    assert all(key in marker_reads[0] for key in (INSTALLED, DECLINED))
    assert "UNRELATED" not in marker_reads[0] and "private:ignored" not in marker_reads[0]
    expected = {"path": str(engine.settings.db_path), "markers": expected_markers}
    queries.clear()

    def forbidden(*_args, **_kwargs):
        raise AssertionError("Health must not acquire a connection")

    with monkeypatch.context() as guard:
        guard.setattr(engine, "_connection", forbidden)
        guard.setattr(engine, "_read", forbidden)
        guard.setattr(db, "connect", forbidden)
        guard.setattr(db, "connect_readonly", forbidden)
        first = engine.health()
        assert first["starter_data"] == expected
        first["starter_data"]["markers"].clear()
        first["starter_data"]["path"] = "Foreign"
        assert engine.health()["starter_data"] == expected
    assert not queries
    conn.set_trace_callback(None)


@pytest.mark.parametrize("value", [None, 0, 1.25])
def test_raw_sql_cursor_values_are_not_coerced_into_absence_or_strings(app_engine, monkeypatch, value):
    """Exercise defensive cursor types without changing the current TEXT NOT NULL schema."""
    conn = app_engine._connection()
    original = conn.execute

    def execute(statement, *args, **kwargs):
        if statement == "SELECT key, value FROM meta WHERE key IN (?, ?)":
            return SimpleNamespace(fetchall=lambda: [(INSTALLED, value)])
        return original(statement, *args, **kwargs)

    monkeypatch.setattr(conn, "execute", execute)
    app_engine.start()
    assert app_engine.health()["starter_data"]["markers"] == {INSTALLED: value}


def test_failed_informational_read_is_unknown_without_blocking_start(app_engine, monkeypatch):
    conn = app_engine._connection()
    original = conn.execute
    attempts = []

    def execute(statement, *args, **kwargs):
        if statement == "SELECT key, value FROM meta WHERE key IN (?, ?)":
            attempts.append(True)
            raise sqlite3.OperationalError("Synthetic marker failure")
        return original(statement, *args, **kwargs)

    monkeypatch.setattr(conn, "execute", execute)
    app_engine.start()
    assert attempts == [True] and app_engine.started_at == NOW
    assert app_engine.health()["starter_data"] is None
    assert app_engine.health()["starter_data"] is None and attempts == [True]


@pytest.mark.parametrize(
    "rows",
    [
        [(INSTALLED, ""), (INSTALLED, "duplicate")],
        [("foreign-key", "")],
        [(INSTALLED, "", "extra-column")],
        [(INSTALLED, [])],
        [(INSTALLED, True)],
    ],
)
def test_malformed_informational_rows_are_unknown_without_blocking_start(app_engine, monkeypatch, rows):
    conn = app_engine._connection()
    original = conn.execute

    def execute(statement, *args, **kwargs):
        if statement == "SELECT key, value FROM meta WHERE key IN (?, ?)":
            return SimpleNamespace(fetchall=lambda: rows)
        return original(statement, *args, **kwargs)

    monkeypatch.setattr(conn, "execute", execute)
    app_engine.start()
    assert app_engine.health()["starter_data"] is None


def test_later_start_failure_does_not_publish_an_acquired_candidate(app_engine, monkeypatch):
    events = []
    app_engine.subscribe(lambda kind, payload: events.append(kind))

    def fail():
        raise RuntimeError("Synthetic job-registration failure")

    monkeypatch.setattr(app_engine, "_register_jobs", fail)
    with pytest.raises(RuntimeError, match="job-registration"):
        app_engine.start()
    assert "started" not in events and app_engine.health()["starter_data"] is None


def test_a_preexisting_connection_is_not_relabelled_with_foreign_settings(app_engine):
    engine = app_engine
    original = engine.settings
    conn = engine._connection()
    path = engine._job_conn_path
    engine.settings = replace(original, data_dir=original.data_dir.parent / "foreign-data")
    try:
        engine.start()
        assert engine._job_conn is conn and engine._job_conn_path == path
        assert engine.health()["starter_data"] is None
    finally:
        engine.settings = original
    assert engine.health()["starter_data"] is None


@pytest.mark.parametrize("change", ["settings", "connection"])
def test_observed_owner_change_invalidates_permanently_without_reloading(app_engine, change):
    engine = app_engine
    engine.start()
    settings, conn = engine.settings, engine._job_conn
    assert engine.health()["starter_data"]["markers"] == {}
    if change == "settings":
        engine.settings = replace(settings, data_dir=settings.data_dir.parent / "foreign-data")
    else:
        engine._job_conn = None
    assert engine.health()["starter_data"] is None
    engine.settings, engine._job_conn = settings, conn
    assert engine.health()["starter_data"] is None


@pytest.mark.parametrize("change", ["path", "stop"])
def test_context_change_during_marker_read_never_publishes(app_engine, monkeypatch, change):
    engine = app_engine
    conn = engine._connection()
    original, settings = conn.execute, engine.settings

    def execute(statement, *args, **kwargs):
        result = original(statement, *args, **kwargs)
        if statement == "SELECT key, value FROM meta WHERE key IN (?, ?)":
            if change == "path":
                engine.settings = replace(settings, data_dir=settings.data_dir.parent / "foreign-data")
            else:
                engine.stop_event.set()
        return result

    monkeypatch.setattr(conn, "execute", execute)
    try:
        engine.start()
        assert engine.health()["starter_data"] is None
    finally:
        engine.settings = settings
    assert engine.health()["starter_data"] is None


def test_stop_invalidates_before_waiting_even_when_the_job_lock_is_unavailable(app_engine, monkeypatch):
    engine = app_engine
    engine.start()
    conn = engine._job_conn
    assert conn is not None and engine.health()["starter_data"] is not None
    deferred = Queue()
    scheduler_type = type(engine.scheduler)
    stop_jobs = scheduler_type.stop

    def observe_wait(scheduler, timeout):
        if timeout is None:
            deferred.put(threading.current_thread())
        else:
            assert engine.health()["starter_data"] is None
        return stop_jobs(scheduler, timeout=timeout)

    monkeypatch.setattr(engine_module, "STOP_JOB_WAIT", 0)
    monkeypatch.setattr(scheduler_type, "stop", observe_wait)
    with engine._job_lock:
        engine.stop()
        closer = deferred.get(timeout=5)
        assert engine._job_conn is conn
    closer.join(timeout=5)
    assert not closer.is_alive() and engine._job_conn is None
    assert engine.health()["starter_data"] is None


@pytest.fixture(params=["fr", "en"])
def language(request):
    i18n.install(request.param)
    try:
        yield request.param
    finally:
        i18n.install("fr")


def record(markers):
    return {"starter_data": {"path": "Synthetic database", "markers": markers}}


@pytest.mark.parametrize(
    ("markers", "fr", "en", "fr_dates", "en_dates"),
    [
        ({}, "Aucune trace locale enregistrée", "No local record", "", ""),
        (
            {INSTALLED: ""},
            "Trace d'installation enregistrée",
            "Installation record found",
            "Date de construction inconnue",
            "Build date unknown",
        ),
        (
            {DECLINED: None},
            "Refus enregistré",
            "Decline recorded",
            "Refus enregistré, date inconnue",
            "Decline recorded; date unknown",
        ),
        (
            {INSTALLED: "2024-02-03T04:05:06+01:00", DECLINED: "2023-01-02T00:00:00Z"},
            "Traces d'installation et de refus enregistrées",
            "Installation and decline records found",
            "Date de construction déclarée : 03/02/2024 03:05 UTC\nRefus enregistré le 02/01/2023 00:00 UTC",
            "Declared build date: 3 Feb 2024 03:05 UTC\nDeclined on 2 Jan 2023 00:00 UTC",
        ),
    ],
)
def test_local_presence_keeps_construction_and_decline_distinct(language, markers, fr, en, fr_dates, en_dates):
    health = record(markers)
    before = copy.deepcopy(health)
    result = frame_view.starter_data_view(health)
    assert health == before
    assert result["status_text"] == (fr if language == "fr" else en)
    assert result["dates_text"] == (fr_dates if language == "fr" else en_dates)
    assert set(result) == {"status_text", "dates_text", "cause_text", "definition_text", "limits_text"}
    assert "installation" in result["limits_text"]
    assert result["definition_text"] == (
        "Les données de départ fournissent des données publiques sur les systèmes, stations et marchés pour commencer."
        if language == "fr"
        else "Starter data provides public information about systems, stations and markets to get started."
    )


@pytest.mark.parametrize("value", [None, b"2024-02-03T00:00:00Z", 0, 1.5, "broken <&é>", "2" * 65])
def test_invalid_marker_dates_keep_presence_without_displaying_raw_values(language, value):
    result = frame_view.starter_data_view(record({INSTALLED: value, DECLINED: value}))
    assert result["dates_text"] == (
        "Date de construction inconnue\nRefus enregistré, date inconnue"
        if language == "fr"
        else "Build date unknown\nDecline recorded; date unknown"
    )
    assert result["status_text"] == (
        "Traces d'installation et de refus enregistrées"
        if language == "fr"
        else "Installation and decline records found"
    )


@pytest.mark.parametrize(
    "snapshot",
    [
        None,
        {},
        {"starter_data": {}},
        {"starter_data": {"path": 1, "markers": {}}},
        record({"unknown": "x"}),
        record([]),
    ],
)
def test_unacquired_or_malformed_records_are_unknown_not_absent(language, snapshot):
    result = frame_view.starter_data_view(snapshot)
    assert result["status_text"] == (
        "Informations locales indisponibles" if language == "fr" else "Local information unavailable"
    )
    assert result["dates_text"] == ""


@pytest.mark.parametrize(
    ("flags", "markers", "fr", "en"),
    [
        (
            {"offline": True, "starter_data_configured": False},
            {INSTALLED: ""},
            "Aucune proposition au lancement en mode hors ligne.",
            "Starter data is not offered at startup in offline mode.",
        ),
        (
            {"offline": False, "starter_data_configured": False},
            {DECLINED: ""},
            "Aucune proposition au lancement : aucune adresse configurée.",
            "Starter data is not offered at startup: no address is configured.",
        ),
        (
            {"offline": False, "starter_data_configured": True},
            {INSTALLED: None},
            "Une trace locale empêche la proposition automatique au lancement.",
            "A local record prevents starter data from being offered automatically at startup.",
        ),
        (
            {"offline": 1, "starter_data_configured": 0},
            {},
            "Proposition au lancement non évaluée ici.",
            "Whether starter data will be offered at startup is not assessed here.",
        ),
        (
            {"offline": False, "starter_data_configured": True},
            {},
            "Proposition au lancement non évaluée ici.",
            "Whether starter data will be offered at startup is not assessed here.",
        ),
    ],
)
def test_only_strict_local_causes_are_described_without_assessing_eligibility(language, flags, markers, fr, en):
    result = frame_view.starter_data_view({**record(markers), **flags})
    assert result["cause_text"] == (fr if language == "fr" else en)


def test_the_projection_acquires_no_resources_or_business_clock(monkeypatch):
    from tests.test_journal_details_view import project

    # Reuse the existing strict acquisition guard around the new pure projection.
    i18n.install("fr")
    monkeypatch.setattr(frame_view, "journal_details_view", frame_view.starter_data_view)
    result = project(record({INSTALLED: "2024-02-03T00:00:00Z"}), monkeypatch)
    assert result["dates_text"] == "Date de construction déclarée : 03/02/2024 00:00 UTC"
