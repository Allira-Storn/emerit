# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Orchestration du collecteur : écrivain unique, tailer de journaux, capture de marché, écoute EDDN."""

from __future__ import annotations

import logging
import signal
import threading
import time
from contextlib import closing
from types import EllipsisType

from emerit import __version__
from emerit.app import lock
from emerit.config import Settings
from emerit.eddn.listener import EddnListener
from emerit.journal.events import RETENTION_SIGNATURE
from emerit.journal.market_snapshot import MarketSnapshotter
from emerit.journal.tailer import RETENTION_META_KEY, JournalTailer
from emerit.storage import db, repo, usage
from emerit.storage.writer import Writer

log = logging.getLogger(__name__)
REPORT_INTERVAL_SECONDS = 60.0


def prepare_database(
    settings: Settings, *, expected_identity: tuple[int, int] | None | EllipsisType = ...
) -> tuple[int, int]:
    """Close maintenance before opening the choice transaction on this same file."""
    path = settings.db_path
    with closing(db.connect_initialized(path, expected_identity=expected_identity)):
        identity = usage.database_identity(path)
        if identity is None:
            raise usage.DatabaseChanged("The prepared database disappeared")
        return identity


def start_writer(settings: Settings) -> Writer:
    writer = Writer(settings.db_path)
    try:
        writer.start()
        ready = writer.wait_ready(15.0)
        if isinstance(writer.startup_error, db.MigrationBusy):
            raise writer.startup_error
        if not ready or writer.startup_error is not None:
            raise RuntimeError(f"écrivain SQLite indisponible : {writer.startup_error}")
        return writer
    except BaseException:
        writer.cancel_startup()
        raise


def _install_signal_handlers(stop: threading.Event) -> None:
    def handler(signum: int, frame: object) -> None:  # noqa: ARG001
        log.info("arrêt demandé (signal %s)", signum)
        stop.set()

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, handler)
        except (ValueError, OSError):
            pass


def _report(writer: Writer, tailer: JournalTailer | None, listener: EddnListener | None) -> None:
    parts = [f"écritures {writer.applied} (échecs {writer.failures}, en attente {writer.backlog})"]
    if tailer is not None:
        parts.append(f"journaux {tailer.lines_total} lignes lues, {tailer.events_total} événements retenus")
    if listener is not None:
        parts.append(
            f"EDDN {listener.received} reçus, {listener.kept} gardés, {listener.dropped_backpressure} rejetés"
            f" par saturation, {listener.reconnects} reconnexions"
        )
    log.info(" ; ".join(parts))


def run_collector(
    settings: Settings,
    *,
    duration: float | None = None,
    enable_eddn: bool = True,
    enable_journal: bool = True,
) -> int:
    if enable_journal and not settings.journal_dir.is_dir():
        log.error("dossier des journaux introuvable : %s", settings.journal_dir)
        return 2
    with closing(db.connect_initialized(settings.db_path)):
        other = lock.other_collector(settings.data_dir)
        if other is not None:
            log.error(
                "un autre collecteur tourne déjà (PID %s, %s) : arrêtez-le d'abord", other.get("pid"), other.get("role")
            )
            return 4
        lock.write_heartbeat(settings.data_dir, "collect")
        stop = threading.Event()
        try:
            writer = start_writer(settings)
        except BaseException:
            lock.release(settings.data_dir)
            raise
    run_ids: dict[str, int] = {}

    def begin(conn: object) -> None:
        run_ids["id"] = repo.begin_run(conn, __version__, settings.describe())  # type: ignore[arg-type]

    writer.submit(begin)
    writer.barrier(30.0)

    threads: list[threading.Thread] = []
    tailer: JournalTailer | None = None
    listener: EddnListener | None = None
    if enable_journal:
        snapshotter = MarketSnapshotter(settings.journal_dir, writer)
        snapshotter.capture(trigger="startup")
        tailer = JournalTailer(settings, writer, snapshotter, stop)
        tailer.load_state()
        thread = threading.Thread(target=tailer.run, name="emerit-journal", daemon=True)
        thread.start()
        threads.append(thread)
    if enable_eddn and settings.eddn_enabled and not settings.offline_mode:
        listener = EddnListener(settings, writer, stop)
        listener.start()
        threads.append(listener)
    else:
        log.info("écoute EDDN désactivée")

    _install_signal_handlers(stop)
    log.info("collecteur Emerit %s démarré, base %s", __version__, settings.db_path)
    started = time.monotonic()
    last_report = started
    try:
        while not stop.is_set():
            if duration is not None and time.monotonic() - started >= duration:
                log.info("durée demandée atteinte")
                break
            stop.wait(1.0)
            if time.monotonic() - last_report >= REPORT_INTERVAL_SECONDS / 2:
                lock.write_heartbeat(settings.data_dir, "collect")
            if time.monotonic() - last_report >= REPORT_INTERVAL_SECONDS:
                _report(writer, tailer, listener)
                last_report = time.monotonic()
    except KeyboardInterrupt:
        log.info("interruption clavier")
    stop.set()
    for thread in threads:
        thread.join(timeout=30.0)
    _report(writer, tailer, listener)
    if "id" in run_ids:
        writer.submit(repo.end_run, run_ids["id"], None)
    writer.stop(timeout=300.0)
    lock.release(settings.data_dir)
    log.info("collecteur arrêté")
    return 0


def run_backfill(settings: Settings) -> int:
    if not settings.journal_dir.is_dir():
        log.error("dossier des journaux introuvable : %s", settings.journal_dir)
        return 2
    with closing(db.connect_initialized(settings.db_path)):
        writer = start_writer(settings)
    tailer = JournalTailer(settings, writer, None, threading.Event())
    tailer.load_state()
    consumed = tailer.catch_up()
    writer.barrier(600.0)
    writer.stop(timeout=300.0)
    log.info("rattrapage terminé : %d lignes lues, %d événements retenus", consumed, tailer.events_total)
    return 0


def run_rescan(settings: Settings) -> int:
    """Relecture complète des journaux pour compléter `journal_events` sans rejouer les observations."""
    if not settings.journal_dir.is_dir():
        log.error("dossier des journaux introuvable : %s", settings.journal_dir)
        return 2

    def count_events() -> int:
        conn = db.connect_readonly(settings.db_path)
        try:
            return int(conn.execute("SELECT COUNT(*) FROM journal_events").fetchone()[0])
        finally:
            conn.close()

    with closing(db.connect_initialized(settings.db_path)):
        before = count_events()
        writer = start_writer(settings)
    tailer = JournalTailer(settings, writer, None, threading.Event())
    tailer.load_state()
    lines, submitted = tailer.rescan()
    if not tailer.wait_rescan(600.0):
        writer.stop(timeout=300.0)
        log.error("Journal replay did not commit completely; retention remains pending")
        return 1
    signature = writer.submit_receipt(repo.set_meta, RETENTION_META_KEY, RETENTION_SIGNATURE)
    if not writer.barrier(60.0) or not signature.wait(0):
        writer.stop(timeout=300.0)
        log.error("Journal retention signature did not commit")
        return 1
    writer.stop(timeout=300.0)
    added = count_events() - before
    log.info("relecture terminée : %d lignes lues, %d événements retenus, %d nouveaux", lines, submitted, added)
    print(f"relecture : {lines} lignes lues, {submitted} événements retenus, {added} nouveaux en base")
    return 0


def run_market_snapshot(settings: Settings) -> int:
    with closing(db.connect_initialized(settings.db_path)):
        writer = start_writer(settings)
    snapshotter = MarketSnapshotter(settings.journal_dir, writer)
    captured = snapshotter.capture(trigger="manual")
    writer.barrier(60.0)
    writer.stop(timeout=60.0)
    if not captured:
        log.warning("aucun Market.json exploitable dans %s", settings.journal_dir)
        return 1
    return 0
