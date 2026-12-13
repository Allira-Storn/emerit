# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Abonnement ZeroMQ au relais public EDDN.

Connexion sortante uniquement (SUB vers tcp://eddn.edcd.io:9500), jamais d'émission. Les messages
sont décompressés, normalisés et confiés à l'écrivain sans blocage : sous pression, ce sont les
messages EDDN qui sont abandonnés, jamais les journaux du joueur.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import zlib
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from functools import partial
from typing import Any

from emerit.config import Settings
from emerit.eddn.normalize import Deduper, normalize_eddn
from emerit.powerplay import iso_utc
from emerit.rare_eddn_watch import Scope, apply_batch, prepare_batch
from emerit.rare_pp_impact import PpBatchImpact, apply_pp_batch
from emerit.storage import repo
from emerit.storage.writer import Writer

log = logging.getLogger(__name__)
STATS_FLUSH_SECONDS = 60.0
RECONNECT_BACKOFF_SECONDS = (2.0, 5.0, 10.0, 30.0, 60.0)


class EddnListener(threading.Thread):
    def __init__(
        self,
        settings: Settings,
        writer: Writer,
        stop_event: threading.Event,
        *,
        rare_pp_begin: Callable[..., Callable[[bool | None], None] | None] | None = None,
        rare_data_begin: Callable[..., Callable[[bool | None], None] | None] | None = None,
        body_committed: Callable[[int], None] | None = None,
    ) -> None:
        super().__init__(name="emerit-eddn", daemon=True)
        self.settings = settings
        self.writer = writer
        self.stop = stop_event
        self._rare_pp_begin = rare_pp_begin
        self._rare_data_begin = rare_data_begin
        self._body_committed = body_committed
        self.deduper = Deduper()
        self.received = 0
        self.kept = 0
        self.dropped_backpressure = 0
        self.reconnects = 0
        self._stats: dict[tuple[str, str], Counter[str]] = {}
        self._last_flush = time.monotonic()

    # --- boucle -------------------------------------------------------------------------------------

    def run(self) -> None:
        try:
            import zmq
        except ImportError:
            log.error("pyzmq est absent : écoute EDDN impossible")
            return
        context = zmq.Context.instance()
        attempt = 0
        while not self.stop.is_set():
            try:
                attempt = self._session(zmq, context, attempt)
            except Exception:  # noqa: BLE001 - l'écoute ne doit jamais mourir silencieusement
                log.exception("erreur inattendue dans l'écoute EDDN")
            if self.stop.is_set():
                break
            self.reconnects += 1
            delay = RECONNECT_BACKOFF_SECONDS[min(attempt, len(RECONNECT_BACKOFF_SECONDS) - 1)]
            attempt += 1
            self.stop.wait(delay)
        self._flush_stats()

    def _session(self, zmq: Any, context: Any, attempt: int) -> int:
        """Une connexion au relais ; renvoie le compteur de tentatives (remis à zéro dès qu'un message arrive)."""
        socket = context.socket(zmq.SUB)
        socket.setsockopt(zmq.SUBSCRIBE, b"")
        socket.setsockopt(zmq.RCVHWM, 5000)
        socket.setsockopt(zmq.LINGER, 0)
        poller = zmq.Poller()
        poller.register(socket, zmq.POLLIN)
        try:
            socket.connect(self.settings.eddn_relay)
            log.info("connexion au relais EDDN %s", self.settings.eddn_relay)
            last_message = time.monotonic()
            while not self.stop.is_set():
                ready = dict(poller.poll(1000))
                now = time.monotonic()
                if socket in ready:
                    raw = socket.recv(zmq.NOBLOCK)
                    last_message = now
                    attempt = 0
                    self.process_message(raw)
                elif now - last_message > self.settings.eddn_idle_reconnect_seconds:
                    log.warning("aucun message EDDN depuis %.0f s : reconnexion", now - last_message)
                    break
                if now - self._last_flush >= STATS_FLUSH_SECONDS:
                    self._flush_stats()
        except zmq.ZMQError as exc:
            log.warning("erreur ZeroMQ : %s", exc)
        finally:
            poller.unregister(socket)
            socket.close()
        return attempt

    # --- traitement ---------------------------------------------------------------------------------

    def process_message(self, raw: bytes) -> None:
        """Décompresse, normalise et soumet un message brut du relais. Ne lève jamais."""
        try:
            self._process(raw)
        except Exception:  # noqa: BLE001
            log.exception("message EDDN non traité")

    def _submit_observations(self, ops: Sequence[repo.Op]) -> bool:
        # Scan and signal messages describe one system. Notify only after the actual write.
        notify = self._body_committed
        if notify is not None:
            for operation, args in ops:
                if operation in (repo.upsert_body, repo.upsert_body_mining_locations):
                    return self.writer.submit_many_receipt(
                        ops, timeout=0, on_committed=partial(notify, args[0])
                    ).accepted
        return self.writer.submit_many_nowait(ops)

    def _process(self, raw: bytes) -> None:
        received_at = datetime.now(UTC)
        hour = iso_utc(received_at)[:13]
        self.received += 1
        try:
            msg = json.loads(zlib.decompress(raw).decode("utf-8"))
        except (zlib.error, ValueError, UnicodeDecodeError):
            self._count(hour, "(illisible)", received=1, bytes=len(raw), dropped_malformed=1)
            return
        if not isinstance(msg, dict):
            self._count(hour, "(illisible)", received=1, bytes=len(raw), dropped_malformed=1)
            return
        outcome = normalize_eddn(msg, received_at, self.settings, self.deduper)
        counters: dict[str, int] = {"received": 1, "bytes": len(raw)}
        if outcome.kept:
            accepted = True
            if (
                outcome.ops
                and (self._rare_pp_begin is not None or self._rare_data_begin is not None)
                and any(operation is repo.record_pp_observation for operation, _args in outcome.ops)
            ):
                impact = PpBatchImpact(now=received_at)
                if self._rare_data_begin is not None:
                    batch = prepare_batch(outcome.ops)
                    scope = batch.scope if batch.scope is not None else Scope.receive(unknown=True)
                    # The PP projection does not yet include station type and
                    # stronghold-carrier fields used by the nearby reader.
                    has_station = any(operation is repo.upsert_station for operation, _args in batch.ops)
                    try:
                        terminal = self._rare_data_begin(
                            self.writer, scope=scope, impact=None if has_station else impact
                        )
                    except Exception:  # noqa: BLE001 - a failed reservation is a counted EDDN drop
                        log.exception("Rare-input EDDN reservation failed")
                        terminal = None
                    submitted = tuple(batch.ops)
                else:
                    submitted = tuple(outcome.ops)
                    has_station = any(operation is repo.upsert_station for operation, _args in submitted)
                    terminal = self._rare_pp_begin(self.writer, impact=None if has_station else impact)
                if terminal is None:
                    accepted = False
                else:
                    try:
                        received = self.writer.submit_receipt(
                            apply_pp_batch, submitted, impact, timeout=0, on_terminal=terminal
                        )
                    except BaseException:
                        terminal(None)
                        raise
                    accepted = received.accepted
            elif outcome.ops and self._rare_data_begin is not None:
                batch = prepare_batch(outcome.ops)
                if batch.scope is None:
                    accepted = self._submit_observations(batch.ops)
                else:
                    try:
                        terminal = self._rare_data_begin(self.writer, scope=batch.scope, impact=batch.commodity_impact)
                    except Exception:  # noqa: BLE001 - a failed reservation is a counted EDDN drop
                        log.exception("Rare-input EDDN reservation failed")
                        terminal = None
                    if terminal is None:
                        accepted = False
                    else:
                        try:
                            received = self.writer.submit_receipt(apply_batch, batch, timeout=0, on_terminal=terminal)
                        except BaseException:
                            terminal(None)
                            raise
                        accepted = received.accepted
            elif outcome.ops:
                accepted = self._submit_observations(outcome.ops)
            if not accepted:
                self.dropped_backpressure += 1
                counters["dropped_backpressure"] = 1
            else:
                self.kept += 1
                counters["kept"] = 1
        else:
            counters[f"dropped_{outcome.dropped}"] = 1
        self._count(hour, outcome.schema, **counters)

    def _count(self, hour: str, schema: str, **counters: int) -> None:
        bucket = self._stats.setdefault((hour, schema), Counter())
        bucket.update(counters)

    def _flush_stats(self) -> None:
        self._last_flush = time.monotonic()
        if not self._stats:
            return
        pending = self._stats
        self._stats = {}
        ops = [(repo.add_eddn_stats, (hour, schema, dict(counter))) for (hour, schema), counter in pending.items()]
        if not self.writer.submit_many_nowait(ops):
            log.warning("statistiques EDDN perdues : file d'écriture saturée")
