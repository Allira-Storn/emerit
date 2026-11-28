# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Exercise application shutdown with simulated workers and windows."""

from __future__ import annotations

import logging
import threading
import time
import urllib.error
from dataclasses import replace
from typing import Any

import pytest

from emerit import update
from emerit.app import engine as engine_module
from emerit.app.engine import AppEngine
from emerit.app.jobs import Job, Scheduler
from emerit.config import Settings
from emerit.net import Cancelled, HttpClient, HttpError

LATEST = "https://allira.space/emerit/latest.json"


class _Refused:
    """Un serveur qui refuse chaque connexion, et compte les tentatives."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, request: Any, timeout: float) -> Any:
        self.calls += 1
        raise urllib.error.URLError("[WinError 10061] connexion refusée")


def test_a_stopped_engine_sends_no_request_and_cuts_a_wait_short(settings: Settings) -> None:
    """Emerit qui s'arrête : une requête ne part plus, et l'attente entre deux tentatives s'interrompt aussitôt (avant,
    1, 2 puis 4 s d'attente entre des tentatives de 23 s chacune)."""
    stop = threading.Event()
    refused = _Refused()
    client = HttpClient(replace(settings, http_min_interval_seconds=0.0), opener=refused, cancel=stop)
    stop.set()
    with pytest.raises(Cancelled):
        client.get_json(LATEST)
    assert refused.calls == 0
    # posé pendant l'attente d'une nouvelle tentative : elle s'interrompt
    stop.clear()
    timer = threading.Timer(0.2, stop.set)
    timer.start()
    started = time.monotonic()
    try:
        with pytest.raises(Cancelled):
            client.request("GET", LATEST, retries=3)
    finally:
        timer.cancel()
    assert time.monotonic() - started < 1.5 and refused.calls == 1
    assert isinstance(Cancelled(), HttpError)  # une tâche l'arrête comme une erreur réseau


def test_the_update_check_tries_once_outside_the_job_lock(
    settings: Settings, conn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La vérification de mise à jour : une tentative courte, sans tenir le verrou des tâches (les autres tâches et la
    fermeture ne l'attendent plus), sa requête journalisée après coup."""
    refused = _Refused()
    client = HttpClient(replace(settings, http_min_interval_seconds=0.0), opener=refused)
    with pytest.raises(HttpError):
        update.read_latest(client, LATEST)
    assert refused.calls == 1  # une seule tentative : la suivante attend l'intervalle de la tâche
    engine = AppEngine(replace(settings, update_url=LATEST), enable_journal=False, enable_eddn=False)
    seen: dict[str, Any] = {}

    def check(_settings: Settings, given: HttpClient) -> None:
        seen["free"] = engine._job_lock.acquire(blocking=False)
        if seen["free"]:
            engine._job_lock.release()
        seen["timeout"] = given.timeout
        seen["cancel"] = given.cancel
        return None

    monkeypatch.setattr(update, "check", check)
    try:
        assert engine._job_update().startswith("à jour")
    finally:
        engine.stop()
    assert seen == {"free": True, "timeout": engine_module.UPDATE_TIMEOUT, "cancel": engine.stop_event}


def test_the_engine_stops_without_waiting_for_a_running_job(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    """Une tâche qui tient le verrou des tâches (une boucle de requêtes Spansh, une page qui ne répond pas) : l'arrêt ne
    l'attend que quelques secondes, puis la laisse partir avec le processus (son fil est un démon)."""
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    held = threading.Event()
    release = threading.Event()

    def busy() -> None:
        with engine._job_lock:
            held.set()
            release.wait(30)

    worker = threading.Thread(target=busy, daemon=True)
    worker.start()
    assert held.wait(5)
    started = time.monotonic()
    caplog.set_level(logging.INFO, logger="emerit.app.engine")
    try:
        engine.stop()
        elapsed = time.monotonic() - started
    finally:
        release.set()
        worker.join(5)
    assert elapsed < engine_module.STOP_JOB_WAIT + 2.0
    assert any("tourne encore" in record.getMessage() for record in caplog.records)


@pytest.fixture
def released_ownership(monkeypatch):
    from emerit.app import lock

    released = threading.Event()
    original = lock.release

    def observed(*args, **kwargs):
        original(*args, **kwargs)
        released.set()

    monkeypatch.setattr(lock, "release", observed)
    return released


def test_timed_out_job_keeps_collection_ownership_until_its_writer_is_closed(settings, monkeypatch, released_ownership):
    from contextlib import closing

    from emerit.app import lock
    from emerit.collector import prepare_database
    from emerit.storage import db
    from tests.test_trials import NOW

    prepare_database(settings)
    engine = AppEngine(settings, clock=lambda: NOW, enable_journal=False, enable_eddn=False)
    monkeypatch.setattr(engine_module, "STOP_JOB_WAIT", 0.05)
    started, release = threading.Event(), threading.Event()
    engine.collecting = True
    lock.write_heartbeat(settings.data_dir, "app", now=NOW)

    def working():
        with engine._job_lock:
            engine._connection()
            started.set()
            assert release.wait(5)
        return "done"

    engine.scheduler.add(Job("candidates", "Ranking", working), run_at_start=True)
    engine.scheduler.start()
    try:
        assert started.wait(5)
        engine.stop()
        assert lock.other_collector(settings.data_dir, pid=1, now=NOW) is not None
    finally:
        release.set()
    assert released_ownership.wait(5)
    assert lock.read_heartbeat(settings.data_dir) is None and engine._job_conn is None
    with closing(db.connect_readonly(settings.db_path)) as reader:
        assert reader.execute("SELECT COUNT(*) FROM job_runs WHERE job = 'candidates'").fetchone()[0] == 0


def test_collector_heartbeat_survives_a_writer_that_is_still_draining(settings, monkeypatch, released_ownership):
    from datetime import timedelta

    from emerit.app import lock
    from emerit.collector import prepare_database
    from emerit.storage.writer import Writer
    from tests.test_trials import NOW

    prepare_database(settings)
    clock = [NOW]
    engine = AppEngine(settings, clock=lambda: clock[0], enable_journal=False, enable_eddn=False)
    entered, release, renewed = (threading.Event() for _ in range(3))
    heartbeat = lock.write_heartbeat

    def observe(*args, now):
        heartbeat(*args, now=now)
        if now > NOW:
            renewed.set()

    monkeypatch.setattr(lock, "write_heartbeat", observe)
    monkeypatch.setattr(engine_module, "HEARTBEAT_SECONDS", 0.01)
    engine.collecting = True
    lock.write_heartbeat(settings.data_dir, "app", now=NOW)
    engine._heartbeat_thread = threading.Thread(target=engine._heartbeat_loop, daemon=True)
    engine._heartbeat_thread.start()
    writer = engine.writer = Writer(settings.db_path)
    writer.start()

    def operation(_conn):
        entered.set()
        assert release.wait(10)

    writer.submit(operation)
    original = writer.stop

    def bounded_stop(timeout):
        clock[0] += timedelta(seconds=181)
        assert renewed.wait(5)
        assert lock.other_collector(settings.data_dir, pid=1, now=clock[0]) is not None
        original(timeout=0.01)

    monkeypatch.setattr(writer, "stop", bounded_stop)
    try:
        assert entered.wait(5)
        engine.stop()
        assert writer.is_alive() and lock.other_collector(settings.data_dir, pid=1, now=clock[0]) is not None
    finally:
        release.set()
        writer.join(5)
    engine._heartbeat_thread.join(5)
    assert released_ownership.wait(5)
    assert lock.read_heartbeat(settings.data_dir) is None


def test_a_network_error_of_a_job_is_one_line(caplog: pytest.LogCaptureFixture) -> None:
    """Un service injoignable est un fait attendu : la tâche est en erreur, le journal le dit en une ligne, sans la pile
    d'appels (avant, trente lignes à chaque vérification de mise à jour, toutes les demi-heures)."""

    def unreachable() -> str:
        raise HttpError(0, f"GET {LATEST} : connexion refusée")

    scheduler = Scheduler()
    job = scheduler.add(Job("update", "mise à jour", unreachable))
    caplog.set_level(logging.WARNING, logger="emerit.app.jobs")
    scheduler.run_job(job)
    assert job.last_status == "erreur" and "connexion refusée" in job.last_summary
    (record,) = [r for r in caplog.records if "tâche update" in r.getMessage()]
    assert record.levelno == logging.WARNING and "Traceback" not in record.getMessage()
