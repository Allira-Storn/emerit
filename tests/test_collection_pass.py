# SPDX-License-Identifier: GPL-3.0-or-later
"""The window and CLI share a community deadline, including interrupted transfers."""

import bz2
import json
import multiprocessing
import os
import sqlite3
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from io import BytesIO
from threading import Event
from unittest.mock import patch

import pytest

from emerit import cli, i18n, net
from emerit.app import collection_jobs_view
from emerit.app.engine import AppEngine
from emerit.app.jobs import NETWORK_FLOORS, JobDeferred
from emerit.collector import prepare_database
from emerit.powerplay import iso_utc
from emerit.sources import ardent, community, spansh
from emerit.storage import db, repo

NOW = datetime(2026, 1, 20, 12, tzinfo=UTC)
TEST_SITES = (("sample", "https://raw.githubusercontent.com/example/example/main/sites", lambda *_: []),)


class Response(BytesIO):
    status = 200


def _clock(monkeypatch):
    current = [NOW]

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return current[0]

    monkeypatch.setattr(cli, "datetime", Frozen)
    monkeypatch.setattr(spansh, "now_iso", lambda: iso_utc(current[0]))
    return current


def _sources(monkeypatch):
    monkeypatch.setattr(community, "SOURCES", TEST_SITES)
    monkeypatch.setattr(community, "BINARY_SOURCES", ())
    monkeypatch.setattr(ardent, "market_commodities", lambda _methods: ("platinum",))


def _run_cli(settings, name):
    return cli.cmd_sites(settings, False) if name == "sites" else cli.cmd_markets(settings, None, "platinum")


@pytest.mark.parametrize("name", ["sites", "markets"])
@pytest.mark.parametrize("first", ["cli", "window"])
def test_only_one_collector_sends_and_pass_completion_sets_the_next_deadline(settings, conn, monkeypatch, name, first):
    settings = replace(settings, offline_mode=False, http_min_interval_seconds=0)
    current = _clock(monkeypatch)
    _sources(monkeypatch)
    with db.write_transaction(conn):
        repo.upsert_system(conn, 42, settings.reference_system, 0, 0, 0, iso_utc(NOW))
    entered, release, seen = Event(), Event(), []

    def opener(request, _timeout):
        seen.append(request.full_url)
        if len(seen) == 1:
            entered.set()
            assert release.wait(10)
        return Response(b"[]")

    monkeypatch.setattr(net, "_default_opener", opener)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: current[0])
    try:
        engine._register_jobs()
        window = engine._job_sites if name == "sites" else engine._job_markets
        with ThreadPoolExecutor(1) as pool:
            work = pool.submit(_run_cli, settings, name) if first == "cli" else pool.submit(window)
            try:
                assert entered.wait(5)
                current[0] += timedelta(days=2)
                if first == "window":
                    assert _run_cli(settings, name) == cli.EXIT_PACED
                else:
                    with pytest.raises(JobDeferred):
                        window()
                assert _run_cli(settings, name) == cli.EXIT_PACED and len(seen) == 1
            finally:
                release.set()
            work.result(10)
        assert len(seen) == 1
        current[0] += NETWORK_FLOORS[name] - timedelta(microseconds=1)
        assert _run_cli(settings, name) == cli.EXIT_PACED and len(seen) == 1
        current[0] += timedelta(microseconds=1)
        assert _run_cli(settings, name) == 0 and len(seen) == 2
        assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 2
    finally:
        engine.stop()


@pytest.mark.parametrize("name", ["sites", "markets"])
def test_failed_command_preserves_last_success_and_paces_window_retries(settings, conn, monkeypatch, name):
    settings = replace(settings, offline_mode=False, http_min_interval_seconds=0)
    current = _clock(monkeypatch)
    _sources(monkeypatch)
    previous = NOW - timedelta(days=3)
    with db.write_transaction(conn):
        repo.record_job_finish(conn, name, iso_utc(previous))

    def fail(req, _timeout):
        raise urllib.error.HTTPError(req.full_url, 400, "synthetic", {}, BytesIO())

    monkeypatch.setattr(net, "_default_opener", fail)
    with pytest.raises(net.HttpError):
        _run_cli(settings, name)
    result = repo.collection_result(conn, name)
    assert (result.finished, result.status, result.succeeded) == (NOW, "erreur", previous)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: current[0])
    try:
        engine._register_jobs()
        assert engine.scheduler.get(name).last_ok_at == previous
        engine.scheduler.request(name, trigger="test")
        assert engine.scheduler.get(name).due_at == NOW + NETWORK_FLOORS[name]
        assert _run_cli(settings, name) == cli.EXIT_PACED
        assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 1
    finally:
        engine.stop()


def _exit_during_fake_request(settings, name):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW - timedelta(days=5)

    with (
        patch.object(cli, "datetime", Frozen),
        patch.object(community, "SOURCES", TEST_SITES),
        patch.object(community, "BINARY_SOURCES", ()),
        patch.object(net, "_default_opener", lambda *_: os._exit(37)),
    ):
        if name == "sites":
            cli.cmd_sites(settings, False)
        elif name == "enrich":
            cli.cmd_enrich(settings, ["Named system"])
        elif name == "powerplay":
            cli.cmd_powerplay_refresh(settings, 1, 48)
        elif name == "history":
            cli.cmd_history(settings, "catch-up")
        else:
            engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: Frozen.now(UTC))
            engine._register_jobs()
            engine.scheduler.run_job(engine.scheduler.get("powerplay"))


@pytest.mark.parametrize("route", ["sites", "enrich", "powerplay", "general_powerplay", "history"])
def test_interrupted_process_is_recovered_once_and_the_window_keeps_the_previous_success(
    settings, conn, monkeypatch, route
):
    name = "powerplay" if route == "general_powerplay" else route
    settings = replace(settings, offline_mode=False, http_min_interval_seconds=0, jobs_enabled=True, archive_days=1)
    current = _clock(monkeypatch)
    _sources(monkeypatch)
    previous = NOW - timedelta(days=9)
    with db.write_transaction(conn):
        repo.record_job_run(conn, name, "interval", iso_utc(previous), iso_utc(previous), "ok", None)
        repo.record_job_finish(conn, name, iso_utc(previous))
        repo.upsert_system(conn, 42, "Named system", 0, 0, 0, iso_utc(previous))
        if name == "powerplay":
            _powerplay_site(conn, 42)
            repo.record_general_powerplay_check(conn, iso_utc(previous), "ok")
    child = multiprocessing.get_context("spawn").Process(target=_exit_during_fake_request, args=(settings, route))
    child.start()
    child.join(15)
    if child.is_alive():
        child.terminate()
        child.join(5)
    assert child.exitcode == 37

    def window_state():
        engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: current[0])
        try:
            engine._register_jobs()
            job = engine.scheduler.get(name)
            engine.scheduler.request(name, trigger="test")
            return job.last_status, job.last_ok_at, job.due_at
        finally:
            engine.stop()

    def command():
        if name == "sites":
            return cli.cmd_sites(settings, False)
        if name == "enrich":
            return cli.cmd_enrich(settings, ["Named system"])
        if name == "history":
            return cli.cmd_history(settings, "catch-up")
        return cli.cmd_powerplay_refresh(settings, 1, 48)

    due = NOW + NETWORK_FLOORS[name]
    assert window_state() == ("erreur", previous, due)
    if name == "powerplay":
        assert repo.get_meta(conn, repo.POWERPLAY_GENERAL_META_KEY) == iso_utc(
            NOW if route == "general_powerplay" else previous
        )
        assert repo.get_meta(conn, repo.POWERPLAY_GENERAL_OK_META_KEY) == iso_utc(previous)
    current[0] += NETWORK_FLOORS[name] / 2
    assert window_state() == ("erreur", previous, due)
    assert command() == cli.EXIT_PACED
    assert conn.execute("SELECT count(*) FROM job_runs WHERE job=? AND trigger='recovery'", (name,)).fetchone()[0] == 1
    monkeypatch.setattr(net, "_default_opener", lambda *_: Response(bz2.compress(b"") if name == "history" else b"[]"))
    current[0] = due
    assert command() == 0
    assert repo.collection_result(conn, name).succeeded == due


@pytest.mark.parametrize("origin", ["cli", "window"])
def test_unknown_ardent_reference_keeps_the_previous_market_success(settings, conn, monkeypatch, origin):
    settings = replace(settings, offline_mode=False, http_min_interval_seconds=0)
    current = _clock(monkeypatch)
    previous = NOW - timedelta(days=3)
    with db.write_transaction(conn):
        repo.record_job_finish(conn, "markets", iso_utc(previous))

    def missing(req, _timeout):
        raise urllib.error.HTTPError(req.full_url, 404, "synthetic", {}, BytesIO())

    monkeypatch.setattr(net, "_default_opener", missing)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: current[0])
    try:
        engine._register_jobs()
        if origin == "cli":
            assert cli.cmd_markets(settings, None, "platinum") == 1
        else:
            assert engine.scheduler.run_job(engine.scheduler.get("markets")) == "erreur"
        assert repo.collection_result(conn, "markets") == repo.CollectionResult(NOW, "erreur", previous)
        assert conn.execute("SELECT count(*) FROM job_runs WHERE job='markets'").fetchone()[0] == 1
    finally:
        engine.stop()


def test_window_receives_cli_success_and_failure_on_a_shared_deadline(settings, conn, monkeypatch):
    settings = replace(settings, offline_mode=False, http_min_interval_seconds=0)
    current = _clock(monkeypatch)
    _sources(monkeypatch)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: current[0])
    try:
        engine._register_jobs()
        job = engine.scheduler.get("sites")
        assert job.last_ok_at is None
        monkeypatch.setattr(net, "_default_opener", lambda *_: Response(b"[]"))
        assert cli.cmd_sites(settings, False) == 0
        assert engine.scheduler.run_job(job) == "deferred"
        assert (job.last_ok_at, job.last_status, job.due_at) == (NOW, "ok", NOW + NETWORK_FLOORS["sites"])
        current[0] += NETWORK_FLOORS["sites"]

        def fail(req, _timeout):
            raise urllib.error.HTTPError(req.full_url, 400, "synthetic", {}, BytesIO())

        monkeypatch.setattr(net, "_default_opener", fail)
        with pytest.raises(net.HttpError):
            cli.cmd_sites(settings, False)
        assert engine.scheduler.run_job(job) == "deferred"
        assert (job.last_finished_at, job.last_ok_at, job.last_status) == (current[0], NOW, "erreur")
    finally:
        engine.stop()


@pytest.mark.parametrize("symbols", [" , , ", ""])
def test_empty_commodity_list_does_not_consume_a_market_pass(settings, conn, monkeypatch, symbols):
    settings = replace(settings, offline_mode=False, http_min_interval_seconds=0)
    with db.write_transaction(conn):
        repo.upsert_system(conn, 42, settings.reference_system, 0, 0, 0, iso_utc(NOW))
    assert cli.cmd_markets(settings, None, symbols) == 1
    assert repo.collection_result(conn, "markets").finished is None
    monkeypatch.setattr(net, "_default_opener", lambda *_: Response(b"[]"))
    assert cli.cmd_markets(settings, None, "platinum") == 0
    assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 1


@pytest.mark.parametrize("retire", ["shutdown", "profile"])
@pytest.mark.parametrize("more_requests", [False, True])
@pytest.mark.parametrize("name", ["sites", "powerplay"])
def test_window_stores_its_final_outcome_in_the_original_profile(
    settings, conn, monkeypatch, retire, more_requests, name
):
    settings = replace(settings, offline_mode=False, http_min_interval_seconds=0)
    current = _clock(monkeypatch)
    _sources(monkeypatch)
    if name == "powerplay":
        with db.write_transaction(conn):
            for address in range(42, 44 if more_requests else 43):
                repo.upsert_system(conn, address, f"System {address}", 0, 0, 0, iso_utc(NOW))
                _powerplay_site(conn, address)
    elif more_requests:
        monkeypatch.setattr(community, "SOURCES", TEST_SITES * 2)
    other = replace(settings, data_dir=settings.data_dir.with_name("second_profile"))
    prepare_database(other)
    entered, release = Event(), Event()
    calls = []

    def opener(request, _timeout):
        calls.append(request.full_url)
        entered.set()
        assert release.wait(10)
        return Response(b"{}" if name == "powerplay" else b"[]")

    monkeypatch.setattr(net, "_default_opener", opener)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: current[0])
    try:
        engine._register_jobs()
        job = engine.scheduler.get(name)
        engine.scheduler.request(name, trigger="test")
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
            status = "erreur" if more_requests else "ok"
            assert work.result(10) == ("deferred" if retire == "profile" else status)
        if retire == "profile":
            assert job.last_finished_at is None and job.last_ok_at is None and job.due_at == NOW
        assert len(calls) == 1
        assert repo.collection_result(conn, name) == repo.CollectionResult(NOW, status, None if more_requests else NOW)
        assert conn.execute("SELECT count(*) FROM job_runs WHERE job=?", (name,)).fetchone()[0] == 1
        with closing(db.connect_readonly(other.db_path)) as reader:
            assert repo.collection_result(reader, name).finished is None
            assert repo.get_meta(reader, repo.POWERPLAY_GENERAL_META_KEY) is None
        if name == "powerplay":
            assert repo.get_meta(conn, repo.POWERPLAY_GENERAL_META_KEY) == iso_utc(NOW)
    finally:
        engine.stop()


@pytest.mark.parametrize("name", ["sites", "powerplay"])
def test_switch_before_the_first_request_does_not_date_either_profile(settings, conn, monkeypatch, name):
    settings = replace(settings, offline_mode=False, http_min_interval_seconds=0)
    other = replace(settings, data_dir=settings.data_dir.with_name("second_profile"))
    prepare_database(other)
    _sources(monkeypatch)
    current = _clock(monkeypatch)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: current[0])

    def switch_once(_client):
        if engine.settings is settings:
            with engine._job_lock:
                engine._close_job_writer()
                engine.settings = other
                engine._connection()

    seen = []

    def opener(req, _timeout):
        seen.append(req.full_url)
        return Response(b"{}" if name == "powerplay" else b"[]")

    monkeypatch.setattr(net.HttpClient, "_pace", switch_once)
    monkeypatch.setattr(net, "_default_opener", opener)
    try:
        engine._register_jobs()
        if name == "powerplay":
            engine.set_powerplay_interest(73)
        job = engine.scheduler.get(name)
        assert engine.scheduler.run_job(job) == "deferred" and seen == []
        assert job.last_finished_at is None and job.last_started_at is None and job.due_at == NOW
        assert repo.collection_result(conn, name).finished is None
        with closing(db.connect_readonly(other.db_path)) as reader:
            assert repo.collection_result(reader, name).finished is None
        if name == "powerplay":
            engine.set_powerplay_interest(74)
        assert engine.scheduler.run_job(job) == "ok" and len(seen) == 1
        with closing(db.connect_readonly(other.db_path)) as reader:
            assert repo.collection_result(reader, name).succeeded == NOW
    finally:
        engine.stop()


@pytest.mark.parametrize("first", ["named", "ranked", "window"])
def test_named_ranked_and_open_sheet_share_one_enrichment_and_keep_waiting_sheets(settings, conn, monkeypatch, first):
    from tests.test_d419_cli_ranking import _fake_generate

    settings = replace(settings, offline_mode=False, http_min_interval_seconds=0, enrich_per_run=1)
    current = _clock(monkeypatch)
    _fake_generate(monkeypatch)
    with db.write_transaction(conn):
        repo.upsert_system(conn, 42, "Named system", 0, 0, 0, iso_utc(NOW))
    entered, release, calls = Event(), Event(), []

    def opener(request, _timeout):
        calls.append(int(request.full_url.rsplit("/", 1)[1]))
        if len(calls) == 1:
            entered.set()
            assert release.wait(10)
        return Response(b"{}")

    monkeypatch.setattr(net, "_default_opener", opener)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: current[0])
    try:
        engine._register_jobs()
        job = engine.scheduler.get("enrich")
        assert engine.request_enrichment(73, "Opened sheet")

        def ranked():
            return cli.cmd_candidates(settings, 5, False, False, enrich_top=1)

        def named():
            return cli.cmd_enrich(settings, ["Named system"])

        def window():
            return engine.scheduler.run_job(job)

        with ThreadPoolExecutor(1) as pool:
            pending = pool.submit({"named": named, "ranked": ranked, "window": window}[first])
            try:
                assert entered.wait(6)
                assert named() == cli.EXIT_PACED
                assert ranked() == 0
                if first != "window":
                    assert window() == "deferred"
                    assert engine._enrich_first == [(73, "Opened sheet")]
                assert calls == [{"named": 42, "ranked": 1, "window": 73}[first]]
            finally:
                release.set()
            assert pending.result(10) in (0, "ok")
        assert named() == cli.EXIT_PACED
        assert repo.collection_result(conn, "enrich") == repo.CollectionResult(NOW, "ok", NOW)
        assert conn.execute("SELECT COUNT(*) FROM job_runs WHERE job='enrich'").fetchone()[0] == 1
    finally:
        engine.stop()


@pytest.mark.parametrize(("change_at", "log_failure"), [(1, False), (2, False), (2, True), (None, False)])
def test_ranked_enrichment_rechecks_after_pacing_and_allows_its_own_retry_receipt(
    settings, conn, monkeypatch, change_at, log_failure
):
    from tests.test_d419_cli_ranking import _fake_generate

    settings = replace(settings, offline_mode=False, http_min_interval_seconds=0)
    _clock(monkeypatch)
    _fake_generate(monkeypatch)
    calls = []
    attempts = []

    def pace(_client):
        attempts.append(None)
        if len(attempts) == change_at:
            with db.write_transaction(conn):
                repo.set_meta(conn, "synthetic:changed", "yes")

    def opener(request, _timeout):
        calls.append(int(request.full_url.rsplit("/", 1)[1]))
        if len(calls) == 1:
            raise urllib.error.HTTPError(request.full_url, 503, "simulated", {}, BytesIO())
        return Response(b"{}")

    monkeypatch.setattr(net.HttpClient, "_pace", pace)
    monkeypatch.setattr(net.HttpClient, "_wait", lambda *_: None)
    monkeypatch.setattr(net, "_default_opener", opener)
    if log_failure:

        def fail_log(*_args):
            raise OSError("synthetic receipt failure")

        monkeypatch.setattr(repo, "record_source_request", fail_log)
    cli.cmd_candidates(settings, 5, True, False, enrich_top=2)
    expected = {1: [], 2: [1], None: [1, 1, 2]}[change_at]
    assert calls == expected
    assert conn.execute("SELECT COUNT(*) FROM source_requests").fetchone()[0] == (0 if log_failure else len(expected))
    result = repo.collection_result(conn, "enrich")
    assert (result.finished == NOW) is bool(expected)
    assert result.status == {1: None, 2: "erreur", None: "ok"}[change_at]
    assert (result.succeeded == NOW) is (change_at is None)


@pytest.mark.parametrize("quota", [0, 1])
def test_local_enrichment_inspection_keeps_the_next_open_sheet_eligible(settings, conn, monkeypatch, quota):
    settings = replace(settings, offline_mode=False, http_min_interval_seconds=0, enrich_per_run=quota)
    current = _clock(monkeypatch)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: current[0])
    seen = []
    monkeypatch.setattr(
        net, "_default_opener", lambda request, _timeout: seen.append(request.full_url) or Response(b"{}")
    )
    try:
        engine._register_jobs()
        job = engine.scheduler.get("enrich")
        assert engine.scheduler.run_job(job) == "deferred"
        assert not seen and repo.collection_result(conn, "enrich").finished is None
        assert job.last_finished_at is None and job.last_started_at is None
        engine.settings = replace(settings, enrich_per_run=1)
        assert engine.request_enrichment(73, "Opened sheet")
        current[0] += timedelta(seconds=2)
        assert job.due_at == current[0]
        assert engine.scheduler.run_job(job) == "ok"
        assert len(seen) == 1 and seen[0].endswith("/dump/73")
        assert repo.collection_result(conn, "enrich").succeeded == current[0]
    finally:
        engine.stop()


@pytest.mark.parametrize("already_sent", [False, True])
def test_named_dump_received_locally_during_pacing_is_immediately_available(
    settings, conn, monkeypatch, capsys, already_sent
):
    settings = replace(settings, offline_mode=False, http_min_interval_seconds=0)
    _clock(monkeypatch)
    with db.write_transaction(conn):
        repo.upsert_system(conn, 42, "Named system", 0, 0, 0, iso_utc(NOW))

    sends = []

    def pace(_client):
        if not already_sent or sends:
            with db.write_transaction(conn):
                repo.mark_enriched(conn, 42, iso_utc(NOW))

    def opener(req, _timeout):
        sends.append(req.full_url)
        assert already_sent and len(sends) == 1
        raise urllib.error.HTTPError(req.full_url, 503, "simulated", {}, BytesIO())

    monkeypatch.setattr(net.HttpClient, "_pace", pace)
    monkeypatch.setattr(net.HttpClient, "_wait", lambda *_: None)
    monkeypatch.setattr(net, "_default_opener", opener)
    assert cli.cmd_enrich(settings, ["Named system"]) == 0
    assert "disponible localement" in capsys.readouterr().out
    assert conn.execute("SELECT COUNT(*) FROM source_requests").fetchone()[0] == len(sends) == int(already_sent)
    result = repo.collection_result(conn, "enrich")
    assert result.status == ("erreur" if already_sent else None)
    assert result.succeeded is None


@pytest.mark.parametrize("timeout", [False, True])
def test_an_open_sheet_after_a_failed_transfer_keeps_other_open_sheets_ahead_of_its_retry(
    settings, conn, monkeypatch, timeout
):
    settings = replace(settings, offline_mode=False, http_min_interval_seconds=0, enrich_per_run=1)
    current = _clock(monkeypatch)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: current[0])
    calls = []

    def opener(request, _timeout):
        address = int(request.full_url.rsplit("/", 1)[1])
        calls.append(address)
        if len(calls) == 1:
            assert engine.request_enrichment(74, "Second sheet")
        if current[0] == NOW:
            if timeout:
                raise TimeoutError("simulated connection timeout")
            raise urllib.error.HTTPError(request.full_url, 503, "simulated", {}, BytesIO())
        return Response(b"{}")

    monkeypatch.setattr(net, "_default_opener", opener)
    monkeypatch.setattr(net.HttpClient, "_wait", lambda *_: None)
    try:
        engine._register_jobs()
        job = engine.scheduler.get("enrich")
        assert engine.request_enrichment(73, "First sheet")
        assert engine.scheduler.run_job(job) == "erreur" and set(calls) == {73}
        assert engine._enrich_first == [(74, "Second sheet"), (73, "First sheet")]
        assert engine.scheduler.run_job(job) == "deferred"
        for address in (74, 73):
            current[0] += NETWORK_FLOORS["enrich"]
            assert engine.scheduler.run_job(job) == "ok" and calls[-1] == address
        assert not engine._enrich_first
    finally:
        engine.stop()


def test_local_enrichment_read_failure_leaves_the_network_available(settings, conn, monkeypatch):
    settings = replace(settings, offline_mode=False, http_min_interval_seconds=0, enrich_per_run=1)
    current = _clock(monkeypatch)
    with db.write_transaction(conn):
        repo.upsert_system(conn, 42, "Named system", 0, 0, 0, iso_utc(NOW))
    seen = []
    monkeypatch.setattr(net, "_default_opener", lambda req, _: seen.append(req.full_url) or Response(b"{}"))
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: current[0])

    def fail_local(*_args):
        raise sqlite3.OperationalError("simulated local planner failure")

    try:
        engine._register_jobs()
        monkeypatch.setattr(engine, "_ensure_derived", fail_local)
        job = engine.scheduler.get("enrich")
        assert engine.scheduler.run_job(job) == "deferred"
        assert job.due_at > NOW and repo.collection_result(conn, "enrich").finished is None
        assert cli.cmd_enrich(settings, ["Named system"]) == 0
        assert len(seen) == 1 and seen[0].endswith("/dump/42")
    finally:
        engine.stop()


def test_open_sheet_survives_failure_to_date_its_first_request(settings, conn, monkeypatch):
    from emerit.storage import collection_pass

    settings = replace(settings, offline_mode=False, http_min_interval_seconds=0, enrich_per_run=1)
    current = _clock(monkeypatch)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: current[0])
    calls = []
    monkeypatch.setattr(net, "_default_opener", lambda req, _: calls.append(req.full_url) or Response(b"{}"))

    def unavailable(*_args):
        raise PermissionError("simulated marker failure")

    try:
        engine._register_jobs()
        job = engine.scheduler.get("enrich")
        assert engine.request_enrichment(73, "First sheet")
        with monkeypatch.context() as failure:
            failure.setattr(collection_pass, "_write", unavailable)
            assert engine.scheduler.run_job(job) == "deferred"
        assert engine._enrich_first == [(73, "First sheet")]
        assert calls == [] and repo.collection_result(conn, "enrich").finished is None
        current[0] = job.due_at
        assert engine.scheduler.run_job(job) == "ok"
        assert len(calls) == 1 and calls[0].endswith("/dump/73")
    finally:
        engine.stop()


def _powerplay_site(conn, address):
    repo.upsert_site(
        conn,
        source="synthetic",
        system_name=f"System {address}",
        ring_name="A Ring",
        material="platinum",
        res_level=None,
        overlap="",
        note=None,
        source_url=None,
        fetched_at=iso_utc(NOW),
        system_address=address,
    )


@pytest.mark.parametrize("first", ["window", "cli"])
def test_general_powerplay_sweep_and_command_share_the_entire_transfer(settings, conn, monkeypatch, first):
    settings = replace(settings, offline_mode=False, jobs_enabled=True, http_min_interval_seconds=0)
    current = _clock(monkeypatch)
    previous = NOW - timedelta(days=5)
    with db.write_transaction(conn):
        repo.upsert_system(conn, 42, "System 42", 0, 0, 0, iso_utc(previous))
        _powerplay_site(conn, 42)
        repo.record_general_powerplay_check(conn, iso_utc(previous), "ok")
    entered, release, seen = Event(), Event(), []

    def receive(req, _timeout):
        seen.append(req.full_url)
        entered.set()
        assert release.wait(8)
        return Response(b"{}")

    monkeypatch.setattr(net, "_default_opener", receive)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: current[0])
    try:
        engine._register_jobs()
        job = engine.scheduler.get("powerplay")
        with ThreadPoolExecutor(1) as pool:
            work = (
                pool.submit(engine.scheduler.run_job, job)
                if first == "window"
                else pool.submit(cli.cmd_powerplay_refresh, settings, 1, 48)
            )
            try:
                assert entered.wait(6)
                current[0] += timedelta(hours=2)
                assert cli.cmd_powerplay_refresh(settings, 1, 48) == cli.EXIT_PACED
                if first == "cli":
                    assert engine.scheduler.run_job(job) == "deferred"
                assert len(seen) == 1
            finally:
                release.set()
            assert work.result(10) in (0, "ok")
        assert cli.cmd_powerplay_refresh(settings, 1, 48) == cli.EXIT_PACED
        assert repo.collection_result(conn, "powerplay") == repo.CollectionResult(current[0], "ok", current[0])
        assert conn.execute("SELECT COUNT(*) FROM job_runs WHERE job='powerplay'").fetchone()[0] == 1
        assert repo.get_meta(conn, repo.POWERPLAY_GENERAL_META_KEY) == iso_utc(
            current[0] if first == "window" else previous
        )
    finally:
        engine.stop()


@pytest.mark.parametrize("after_error", [True, False])
def test_powerplay_skips_a_departed_sheet_at_the_transport_and_keeps_the_new_interest(
    settings, conn, monkeypatch, after_error
):
    settings = replace(settings, offline_mode=False, jobs_enabled=True, http_min_interval_seconds=0)
    current = _clock(monkeypatch)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: current[0])
    sent = []
    with db.write_transaction(conn):
        repo.record_general_powerplay_check(conn, iso_utc(NOW), "ok")

    def change(_client):
        if sent or not after_error:
            engine.set_powerplay_interest(74)

    def opener(req, _timeout):
        address = int(req.full_url.rsplit("/", 1)[-1])
        sent.append(address)
        if address == 73:
            raise urllib.error.HTTPError(req.full_url, 503, "simulated", {}, BytesIO())
        return Response(b"{}")

    monkeypatch.setattr(net.HttpClient, "_pace", change)
    monkeypatch.setattr(net.HttpClient, "_wait", lambda *_: None)
    monkeypatch.setattr(net, "_default_opener", opener)
    try:
        engine._register_jobs()
        engine.set_powerplay_interest(73)
        job = engine.scheduler.get("powerplay")
        assert engine.scheduler.run_job(job) == ("erreur" if after_error else "deferred")
        result = repo.collection_result(conn, "powerplay")
        assert result.status == ("erreur" if after_error else None) and result.succeeded is None
        assert sent == ([73] if after_error else [])
        current[0] = job.due_at
        assert engine.scheduler.run_job(job) == "ok" and sent[-1] == 74
        assert repo.get_meta(conn, repo.POWERPLAY_GENERAL_META_KEY) == iso_utc(NOW)
    finally:
        engine.stop()


def test_powerplay_command_uses_a_reading_that_arrives_while_the_request_is_paced(settings, conn, monkeypatch):
    settings = replace(settings, offline_mode=False, jobs_enabled=True, http_min_interval_seconds=0)
    _clock(monkeypatch)
    with db.write_transaction(conn):
        repo.upsert_system(conn, 42, "System 42", 0, 0, 0, iso_utc(NOW))
        _powerplay_site(conn, 42)

    def pace(_client):
        with db.write_transaction(conn):
            conn.execute("UPDATE systems SET pp_observed_at=? WHERE system_address=42", (iso_utc(NOW),))

    def forbidden(*_args):
        raise AssertionError("The requested system already has a fresh state")

    monkeypatch.setattr(net.HttpClient, "_pace", pace)
    monkeypatch.setattr(net, "_default_opener", forbidden)
    assert cli.cmd_powerplay_refresh(settings, 1, 48) == 0
    assert repo.collection_result(conn, "powerplay").finished is None
    assert conn.execute("SELECT COUNT(*) FROM source_requests").fetchone()[0] == 0


def test_powerplay_failed_pass_keeps_the_prior_legacy_success_when_job_history_is_pruned(settings, conn, monkeypatch):
    settings = replace(settings, offline_mode=False, jobs_enabled=True, http_min_interval_seconds=0)
    current = _clock(monkeypatch)
    previous = NOW - timedelta(days=2)
    with db.write_transaction(conn):
        repo.record_job_finish(conn, "powerplay", iso_utc(previous))
        repo.upsert_system(conn, 42, "System 42", 0, 0, 0, iso_utc(previous))
        _powerplay_site(conn, 42)

    def missing(req, _timeout):
        raise urllib.error.HTTPError(req.full_url, 404, "simulated", {}, BytesIO())

    monkeypatch.setattr(net, "_default_opener", missing)
    with pytest.raises(net.HttpError):
        cli.cmd_powerplay_refresh(settings, 1, 48)
    with db.write_transaction(conn):
        conn.execute("DELETE FROM job_runs WHERE job='powerplay'")
    assert repo.collection_result(conn, "powerplay") == repo.CollectionResult(NOW, "erreur", previous)
    current[0] += NETWORK_FLOORS["powerplay"]
    monkeypatch.setattr(net, "_default_opener", lambda *_: Response(b"{}"))
    assert cli.cmd_powerplay_refresh(settings, 1, 48) == 0
    assert repo.collection_result(conn, "powerplay").succeeded == current[0]


def test_general_powerplay_check_with_no_targets_keeps_network_and_previous_success_available(
    settings, conn, monkeypatch
):
    settings = replace(settings, jobs_enabled=True, offline_mode=False, http_min_interval_seconds=0)
    current = _clock(monkeypatch)
    previous = NOW - timedelta(days=2)
    with db.write_transaction(conn):
        repo.record_general_powerplay_check(conn, iso_utc(previous), "ok")
        repo.record_job_finish(conn, "powerplay", iso_utc(previous))
    monkeypatch.setattr(net, "_default_opener", lambda *_: Response(b"{}"))
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: current[0])
    try:
        engine._register_jobs()
        job = engine.scheduler.get("powerplay")
        assert engine.scheduler.run_job(job) == "deferred"
        assert repo.collection_result(conn, "powerplay") == repo.CollectionResult(previous, "ok", previous)
        assert repo.get_meta(conn, repo.POWERPLAY_GENERAL_META_KEY) == iso_utc(NOW)
        assert repo.get_meta(conn, repo.POWERPLAY_GENERAL_OK_META_KEY) == iso_utc(previous)
        assert job.due_at == NOW + timedelta(hours=settings.powerplay_interval_hours)
        engine.set_powerplay_interest(73)
        current[0] += timedelta(seconds=2)
        assert job.due_at == current[0]
        assert engine.scheduler.run_job(job) == "ok"
        assert repo.collection_result(conn, "powerplay").succeeded == current[0]
    finally:
        engine.stop()


@pytest.mark.parametrize(("name", "limit"), [("cli", 1), ("window", 100)])
def test_powerplay_uses_the_next_site_if_earlier_targets_become_fresh_during_pacing(
    settings, conn, monkeypatch, name, limit
):
    settings = replace(settings, offline_mode=False, jobs_enabled=True, http_min_interval_seconds=0)
    current = _clock(monkeypatch)
    with db.write_transaction(conn):
        for address in range(1, limit + 2):
            repo.upsert_system(conn, address, f"System {address}", 0, 0, 0, iso_utc(NOW))
            _powerplay_site(conn, address)

    def fresh(_client):
        with db.write_transaction(conn):
            conn.execute("UPDATE systems SET pp_observed_at=? WHERE system_address<=?", (iso_utc(NOW), limit))

    sent = []
    monkeypatch.setattr(net.HttpClient, "_pace", fresh)
    monkeypatch.setattr(net, "_default_opener", lambda req, _: sent.append(req.full_url) or Response(b"{}"))
    if name == "cli":
        assert cli.cmd_powerplay_refresh(settings, 1, 48) == 0
    else:
        engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: current[0])
        try:
            engine._register_jobs()
            assert engine.scheduler.run_job(engine.scheduler.get("powerplay")) == "ok"
        finally:
            engine.stop()
    assert len(sent) == 1 and sent[0].endswith(f"/{limit + 1}")
    assert repo.collection_result(conn, "powerplay").succeeded == NOW


def test_local_powerplay_check_recovers_general_interval_and_shows_latest_command_success(settings, conn, monkeypatch):
    settings = replace(settings, offline_mode=False, jobs_enabled=True, http_min_interval_seconds=0)
    current = _clock(monkeypatch)
    old = iso_utc(NOW - timedelta(hours=1))
    with db.write_transaction(conn):
        repo.upsert_system(conn, 42, "System 42", 0, 0, 0, old)
        _powerplay_site(conn, 42)
        repo.finish_collection(conn, "powerplay", "window", old, old, "erreur", "", general_powerplay=True)
    sent = []
    monkeypatch.setattr(net, "_default_opener", lambda req, _: sent.append(req.full_url) or Response(b"{}"))
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: current[0])
    try:
        engine._register_jobs()
        job = engine.scheduler.get("powerplay")
        assert job.last_status == "erreur"
        assert cli.cmd_powerplay_refresh(settings, 1, 48) == 0
        with db.write_transaction(conn):
            conn.execute("UPDATE systems SET pp_observed_at=? WHERE system_address=42", (iso_utc(NOW),))
        current[0] += NETWORK_FLOORS["powerplay"]
        assert engine.scheduler.run_job(job) == "deferred"
        assert (job.last_ok_at, job.last_finished_at, job.last_status) == (NOW, NOW, "ok")
        assert job.due_at == current[0] + timedelta(hours=settings.powerplay_interval_hours)
        assert len(sent) == 1 and conn.execute("SELECT count(*) FROM job_runs WHERE job='powerplay'").fetchone()[0] == 2
    finally:
        engine.stop()


@pytest.mark.parametrize(
    ("code", "counts", "expected"),
    [
        ("en", (2, 3, 2), "7 orders for 3 commodities"),
        ("fr", (2, 3, 2), "7 ordres pour 3 marchandises"),
        ("en", (1,), "1 order for 1 commodity"),
        ("fr", (0,), "0 ordre pour 1 marchandise"),
        ("en", (1234,), "1,234 orders for 1 commodity"),
        ("fr", (1234,), "1\u202f234 ordres pour 1 marchandise"),
    ],
)
def test_market_pass_summary_reaches_the_collection_row_tooltip_and_detail(
    settings, conn, monkeypatch, code, counts, expected
):
    lang = i18n.lang(code)
    monkeypatch.setattr(i18n, "interface", lambda: lang)
    settings = replace(settings, offline_mode=False, http_min_interval_seconds=0)
    commodities = ("gold", "silver", "platinum")[: len(counts)]
    monkeypatch.setattr(ardent, "market_commodities", lambda _methods: commodities)
    replies = iter(json.dumps([{}] * count).encode() for count in counts)
    monkeypatch.setattr(net, "_default_opener", lambda *_: Response(next(replies)))
    with db.write_transaction(conn):
        repo.upsert_system(conn, 42, settings.reference_system, 0, 0, 0, iso_utc(NOW))
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    try:
        engine._register_jobs()
        job = engine.scheduler.get("markets")
        assert engine.scheduler.run_job(job) == "ok"
        facts = job.describe(NOW)
        row = collection_jobs_view.job_rows([facts], NOW, lang=lang)[0]
        assert row["cells"][4][0] == collection_jobs_view.job_detail(facts, NOW, lang=lang)["summary"] == expected
        assert all(cell[2].endswith(expected) for cell in row["cells"])
        assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == len(counts)
    finally:
        engine.stop()
