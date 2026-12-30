# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Schedule local work and spaced community collection.

The automatic loop runs the global destination ranking alongside one serial
queue for the remaining jobs. Network intervals, boundaries and minimum gaps
apply to that queue. Direct ticks run due jobs synchronously.
"""

from __future__ import annotations

import logging
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from emerit.app import ranking_diagnostics as ranking_log
from emerit.mineral_search import SearchFailure
from emerit.net import HttpError
from emerit.ship_role_reader import RoleReadFailure
from emerit.storage.collection_pass import CollectionUnavailable

if TYPE_CHECKING:
    from emerit.storage.repo import CollectionResult

log = logging.getLogger(__name__)

JobFunction = Callable[[], str]
ERROR_RETRY = timedelta(minutes=30)
# plancher entre deux passages d'une même tâche réseau, quel que soit ce qui la demande (intervalle, tick,
# événement, ligne de commande) : les services communautaires ne reçoivent jamais plus que ce rythme (D168)
NETWORK_FLOORS: dict[str, timedelta] = {
    "markets": timedelta(minutes=30),
    "powerplay": timedelta(minutes=30),
    "sites": timedelta(hours=24),
    "enrich": timedelta(minutes=5),
    "history": timedelta(minutes=30),
    "update": timedelta(hours=6),
    "discord": timedelta(minutes=15),
}


class JobInputsRejected(RuntimeError):
    """A deterministic refusal that waits for a source or settings change."""

    def __init__(self, message: str, *, reason: str | None = None):
        if reason not in (None, "capacity", "invalid_data"):
            raise ValueError("Unsupported job refusal reason")
        super().__init__(message)
        self.reason = reason


class JobStorageFailure(RuntimeError):
    """A local preparation failure that follows the ordinary retry policy."""


class JobDeferred(RuntimeError):
    """Postpone a pass without recording a success or failure."""

    def __init__(
        self,
        delay: timedelta,
        *,
        fallback_trigger: str | None = None,
        reset_started: bool = False,
        resume_interval: bool = False,
    ):
        super().__init__(fallback_trigger or "shared floor")
        self.delay = delay
        self.fallback_trigger = fallback_trigger
        self.reset_started = reset_started
        self.resume_interval = resume_interval


class RoleRetryDeferred(RuntimeError):
    """A role-context dispatch that did not begin a read."""

    def __init__(self, delay: timedelta | None):
        super().__init__("roles_pending")
        self.delay = delay


class RoleRetryPending(SearchFailure):
    """A calculation needs a role receipt that is still being retried."""


def floor_wait(last_finished_at: datetime | None, floor: timedelta | None, now: datetime) -> timedelta | None:
    """Ce qu'il reste à attendre avant qu'un nouveau passage soit permis ; None quand il l'est déjà."""
    if last_finished_at is None or floor is None:
        return None
    wait = last_finished_at + floor - now
    return wait if wait > timedelta(0) else None


@dataclass(slots=True)
class DispatchInput:
    """One initial input reserved for this execution of a job."""

    thread_id: int = field(default_factory=threading.get_ident)
    revision: object | None = None
    trigger: str = ""
    recorded: bool = False


@dataclass(slots=True)
class Job:
    name: str
    label: str
    fn: JobFunction
    interval: timedelta | None = None
    network: bool = False
    # Minimum time after a completed attempt, including one that failed.
    min_gap: timedelta | None = None
    # limite : le dernier moment (au plus tard maintenant) après lequel un passage est à refaire, par exemple une
    # heure après le tick du jeudi ; une tâche finie avant cette limite est demandée (déclencheur « tick »)
    boundary: Callable[[datetime], datetime] | None = None
    enabled: bool = True
    last_started_at: datetime | None = None
    last_finished_at: datetime | None = None
    # la dernière réussite : elle date ce que la tâche a apporté (la santé permanente de la fenêtre), là où
    # `last_finished_at` date le dernier passage, réussi ou non (le plancher)
    last_ok_at: datetime | None = None
    last_status: str | None = None
    last_summary: str | None = None
    last_outcome: str | None = None
    due_at: datetime | None = None
    requested: str | None = None
    running: bool = False
    dispatch_input: DispatchInput | None = field(default=None, init=False, repr=False, compare=False)
    runs: int = 0
    failures: int = 0
    inputs_revision: int = 0
    blocked_inputs_revision: int | None = None
    not_before: datetime | None = None
    # These bounded events can use cached data while the transfer itself still enforces its floor.
    local_triggers: frozenset[str] = frozenset()
    local_checked_at: datetime | None = None

    def __post_init__(self) -> None:
        # un intervalle réglé sous le plancher (EMERIT_*_INTERVAL_*) vaut le plancher : rien ne passe dessous
        if self.interval is not None and self.min_gap is not None and self.interval < self.min_gap:
            self.interval = self.min_gap

    def retry_interval(self, *, failed: bool) -> timedelta:
        """Delay for an interval-triggered job, before applying its network floor."""
        assert self.interval is not None
        return min(self.interval, ERROR_RETRY) if failed else self.interval

    def describe(self, now: datetime) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "network": self.network,
            "enabled": self.enabled,
            "running": self.running,
            "interval_seconds": int(self.interval.total_seconds()) if self.interval else None,
            "min_gap_seconds": int(self.min_gap.total_seconds()) if self.min_gap else None,
            "last_started_at": self.last_started_at.isoformat() if self.last_started_at else None,
            "last_finished_at": self.last_finished_at.isoformat() if self.last_finished_at else None,
            "last_ok_at": self.last_ok_at.isoformat() if self.last_ok_at else None,
            "boundary": self.boundary is not None,
            # la dernière limite passée (le tick du jeudi plus une heure) : ce qui a été collecté avant elle est à
            # refaire (`Scheduler.next_due`), et la santé de la fenêtre le compte en retard
            "boundary_at": self.boundary(now).isoformat() if self.boundary is not None else None,
            "last_status": self.last_status,
            "last_summary": self.last_summary,
            "last_outcome": self.last_outcome,
            "due_at": self.due_at.isoformat() if self.due_at else None,
            "due_in_seconds": int((self.due_at - now).total_seconds()) if self.due_at else None,
            "requested": self.requested,
            "runs": self.runs,
            "failures": self.failures,
            "inputs_blocked": self.blocked_inputs_revision is not None,
        }


def _never_started(worker: threading.Thread) -> bool:
    """A failed start can still leave a registered worker waiting for its ident."""
    try:
        # Check registration first. Even a worker that finishes during this
        # check keeps its ident after leaving the live thread list.
        return (
            all(active is not worker for active in threading.enumerate())
            and worker.ident is None
            and worker.is_alive() is False
        )
    except BaseException:  # noqa: BLE001 - retain ownership and the original start error
        return False


@dataclass(slots=True)
class Scheduler:
    """Boucle de tâches ; `tick()` est appelé par le thread, ou directement par les tests."""

    jobs: list[Job] = field(default_factory=list)
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    offline: bool = False
    on_run: Callable[[Job, str], None] | None = None
    # prévenue au DÉPART d'une tâche : la fenêtre peut dire ce qui tourne, pas seulement ce qui a fini
    on_start: Callable[[Job, str], None] | None = None
    record: Callable[[Job, str, datetime, datetime | None, str | None, str | None], None] | None = None
    ranking_observations: frozenset[str] = frozenset()
    _ranking_observations_after: datetime | None = field(default=None, init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _wake: threading.Event = field(default_factory=threading.Event)
    _stop: threading.Event = field(default_factory=threading.Event)
    _thread: threading.Thread | None = None
    _loop_joinable: threading.Event = field(default_factory=threading.Event, init=False)
    _ranking_thread: threading.Thread | None = None

    def add(
        self,
        job: Job,
        *,
        last_finished_at: datetime | None = None,
        previous: CollectionResult | None = None,
        run_at_start: bool = False,
    ) -> Job:
        with self._lock:
            if previous is None:
                job.last_finished_at = job.last_ok_at = last_finished_at
            else:
                job.last_finished_at, job.last_status, job.last_ok_at = (
                    previous.finished,
                    previous.status,
                    previous.succeeded,
                )
            if run_at_start:
                job.due_at = self._floored(job, self.clock())
            elif job.interval is not None:
                job.due_at = (
                    job.last_finished_at + job.retry_interval(failed=job.last_status == "erreur")
                    if job.last_finished_at
                    else self.clock() + timedelta(seconds=15)
                )
                job.due_at = self._floored(job, job.due_at)
            self.jobs.append(job)
        return job

    @staticmethod
    def _floored(job: Job, when: datetime, *, trigger: str | None = None) -> datetime:
        """Apply the task's minimum gap after a completed attempt."""
        if trigger in job.local_triggers:
            return when
        if job.not_before is not None:
            when = max(when, job.not_before)
        if job.min_gap is None or job.last_finished_at is None:
            return when
        return max(when, job.last_finished_at + job.min_gap)

    def get(self, name: str) -> Job:
        for job in self.jobs:
            if job.name == name:
                return job
        raise KeyError(name)

    def request(
        self,
        name: str,
        *,
        trigger: str = "manuel",
        delay: timedelta | None = None,
        inputs_changed: bool = False,
        advance_only: bool = False,
        keep_pending: bool = False,
        join_running: tuple[JobFunction, object] | None = None,
    ) -> None:
        """Demande une exécution ; une demande en attente n'est pas dupliquée, et le plancher de la tâche s'applique."""
        with self._lock:
            job = self.get(name)
            if (
                join_running is not None
                and job.running
                and job.fn == join_running[0]
                and job.dispatch_input is not None
                and job.dispatch_input.revision is None
            ):
                job.dispatch_input.revision = join_running[1]
                if name == "candidates":
                    ranking_log.info("input_received trigger=%s pass=%d", ranking_log.trigger(trigger), job.runs + 1)
                return
            pending_before = job.requested is not None
            if keep_pending and pending_before:
                return
            if inputs_changed:
                job.inputs_revision += 1
                job.blocked_inputs_revision = None
            elif job.blocked_inputs_revision is not None:
                if name == "candidates":
                    ranking_log.info("request trigger=%s result=blocked", ranking_log.trigger(trigger))
                return
            now = self.clock()
            when = self._floored(job, now + (delay or timedelta(0)), trigger=trigger)
            if name == "candidates" and trigger in self.ranking_observations:
                if self._ranking_observations_after is not None:
                    when = max(when, self._ranking_observations_after)
                if job.requested is not None and job.requested not in self.ranking_observations:
                    advance_only = True
            if advance_only and job.due_at is not None and job.due_at <= when:
                # The earlier interval or pending event still owns this run.
                when = job.due_at
            else:
                if job.requested is None or job.due_at is None or when < job.due_at:
                    job.due_at = when
                job.requested = trigger
            running = job.running
        if name == "candidates":
            ranking_log.info(
                "request trigger=%s pending_before=%s running=%s inputs_changed=%s wait_seconds=%.1f",
                ranking_log.trigger(trigger),
                pending_before,
                running,
                bool(inputs_changed),
                max(0.0, (when - now).total_seconds()),
            )
        self._wake.set()

    def space_pending_ranking(self, published: datetime, spacing: timedelta) -> None:
        """Space observations on either side of publication, preserving explicit changes."""
        with self._lock:
            job = next((item for item in self.jobs if item.name == "candidates"), None)
            if job is None:
                return
            delay = min(spacing, job.interval) if job.interval is not None else spacing
            self._ranking_observations_after = published + delay
            if job.requested in self.ranking_observations and job.due_at is not None:
                job.due_at = max(job.due_at, self._ranking_observations_after)

    def set_enabled(self, name: str, enabled: bool) -> None:
        with self._lock:
            self.get(name).enabled = enabled

    def describe(self) -> list[dict[str, Any]]:
        now = self.clock()
        with self._lock:
            return [job.describe(now) for job in self.jobs]

    # --- exécution --------------------------------------------------------------------------------------

    def next_due(self) -> Job | None:
        now = self.clock()
        with self._lock:
            for job in self.jobs:
                # une limite passée (le tick) : la tâche finie avant est à refaire, derrière son plancher
                if job.boundary is None or not job.enabled or job.running:
                    continue
                last_check = max((date for date in (job.last_finished_at, job.local_checked_at) if date), default=None)
                edge = job.boundary(now)
                pending = job.requested is not None or (job.due_at is not None and job.due_at <= now)
                if last_check is not None and last_check < edge <= now and not pending:
                    job.due_at = self._floored(job, now)
                    job.requested = "tick"
            candidates = [
                job
                for job in self.jobs
                if job.enabled
                and not (job.name == "candidates" and self._ranking_thread is not None)
                and not job.running
                and job.blocked_inputs_revision is None
                and job.due_at is not None
                and job.due_at <= now
                and not (job.network and self.offline)
            ]
        if not candidates:
            return None
        candidates.sort(key=lambda job: (job.requested is None, job.due_at))
        return candidates[0]

    def dispatch_input_for(self, name: str, worker: JobFunction) -> tuple[Job, DispatchInput] | None:
        """Only the job's own worker may accept its initial input."""
        with self._lock:
            try:
                job = self.get(name)
            except KeyError:
                return None
            dispatch = job.dispatch_input
            if (
                job.running
                and job.fn == worker
                and dispatch is not None
                and dispatch.thread_id == threading.get_ident()
            ):
                return job, dispatch
            return None

    def close_dispatch_input(self, job: Job, received: DispatchInput) -> object | None:
        """Detach the exact dispatch, including when the job returns without publishing."""
        with self._lock:
            if job.dispatch_input is received:
                job.dispatch_input = None
            return received.revision

    def run_job(self, job: Job) -> str:
        started = self.clock()
        diagnostic = job.name in ("candidates", "markets", "discord", "derive")
        monotonic_start = time.monotonic() if diagnostic else 0.0
        with self._lock:
            trigger = job.requested or "intervalle"
            inputs_revision = job.inputs_revision
            previous_started = job.last_started_at
            job.running = True
            dispatch = job.dispatch_input = DispatchInput(trigger=trigger)
            job.last_started_at = started
            job.requested = None
            job.due_at = None
        if diagnostic:
            ranking_log.info(
                "task_start job=%s pass=%d trigger=%s", job.name, job.runs + 1, ranking_log.trigger(trigger)
            )
        if self.on_start is not None:
            try:
                self.on_start(job, trigger)
            except Exception:  # noqa: BLE001
                log.exception("annonce du départ de la tâche %s impossible", job.name)
        status, summary, inputs_rejected, outcome = "ok", "", False, None
        try:
            summary = job.fn() or ""
        except JobDeferred as exc:
            with self._lock:
                job.running = False
                job.last_started_at = None if exc.reset_started else previous_started
                # A floor may advance the earliest eligible time. A superseded calculation
                # only needs a fallback when a subsequent pass has not already been requested.
                if (
                    (exc.fallback_trigger is None and not exc.resume_interval)
                    or job.requested is None
                    or job.due_at is None
                ):
                    eligible = self._floored(job, self.clock() + exc.delay)
                    job.due_at = max(job.due_at or eligible, eligible)
                if not exc.resume_interval:
                    job.requested = job.requested or exc.fallback_trigger or trigger
            if self.on_run is not None:
                try:
                    self.on_run(job, "deferred")
                except Exception:  # noqa: BLE001
                    log.exception("notification de la tâche %s impossible", job.name)
            if diagnostic:
                ranking_log.info(
                    "task_end job=%s pass=%d status=deferred seconds=%.3f",
                    job.name,
                    job.runs + 1,
                    time.monotonic() - monotonic_start,
                )
            return "deferred"
        except RoleRetryDeferred as exc:
            if job.name != "role_context":
                status, summary = "erreur", "RoleRetryDeferred: unexpected job"
            else:
                with self._lock:
                    job.running = False
                    job.last_started_at = previous_started
                    if exc.delay is None:
                        job.due_at, job.requested = None, None
                    else:
                        eligible = self.clock() + exc.delay
                        job.due_at = max(job.due_at or eligible, eligible)
                        job.requested = job.requested or trigger
                if self.on_run is not None:
                    try:
                        self.on_run(job, "roles_pending")
                    except Exception:  # noqa: BLE001
                        log.exception("notification de la tâche %s impossible", job.name)
                if diagnostic:
                    ranking_log.info(
                        "task_end job=%s status=roles_pending seconds=%.3f",
                        job.name,
                        time.monotonic() - monotonic_start,
                    )
                return "roles_pending"
        except RoleReadFailure as exc:
            if (
                job.name in ("role_context", "candidates")
                and not job.network
                and job.min_gap is None
                and exc.args == ("role_source_unstable",)
            ):
                # A read happened, but its source never settled within the
                # bounded budget. Keep the armed retry and the last success.
                status, summary, outcome = "roles_pending", "", "role_source_unstable"
                log.info("role source observation is unstable (%s)", job.name)
            else:
                status = "erreur"
                summary = f"{type(exc).__name__}: {exc}"
                log.error("tâche %s en erreur : %s\n%s", job.name, exc, traceback.format_exc())
            if diagnostic:
                ranking_log.info("task_error job=%s category=role_read", job.name)
        except RoleRetryPending as exc:
            if job.name == "candidates" and not job.network and job.min_gap is None:
                status, summary, outcome = "roles_pending", "", "roles_pending"
            else:
                status = "erreur"
                summary = f"{type(exc).__name__}: {exc}"
                log.error("tâche %s en erreur : %s\n%s", job.name, exc, traceback.format_exc())
            if diagnostic:
                ranking_log.info("task_error job=%s category=roles_pending", job.name)
        except JobInputsRejected as exc:
            status, inputs_rejected = "erreur", True
            outcome = exc.reason
            summary = f"{type(exc).__name__}: {exc}"
            log.warning("tâche %s en attente de nouvelles entrées : %s", job.name, exc)
            if diagnostic:
                ranking_log.info(
                    "task_error job=%s category=inputs_rejected reason=%s", job.name, exc.reason or "unknown"
                )
        except JobStorageFailure as exc:
            status, outcome = "erreur", "storage"
            summary = f"{type(exc).__name__}: {exc}"
            log.warning("tâche %s en erreur : %s", job.name, exc)
            if diagnostic:
                ranking_log.info("task_error job=%s category=storage", job.name)
        except CollectionUnavailable as exc:
            status, summary = "erreur", str(exc)
            log.warning("job %s: %s", job.name, exc)
        except HttpError as exc:
            # un service injoignable, une page absente, Emerit qui s'arrête : un fait attendu, une ligne suffit (D218)
            status = "erreur"
            summary = f"{type(exc).__name__}: {exc}"
            log.warning("tâche %s en erreur : %s", job.name, exc)
            if diagnostic:
                http_status = exc.status if type(exc.status) is int and 0 <= exc.status <= 999 else 0
                ranking_log.info("task_error job=%s category=http status=%d", job.name, http_status)
        except Exception as exc:  # noqa: BLE001 - une tâche ne doit pas tuer l'ordonnanceur
            status = "erreur"
            summary = f"{type(exc).__name__}: {exc}"
            log.error("tâche %s en erreur : %s\n%s", job.name, exc, traceback.format_exc())
            if diagnostic:
                ranking_log.info("task_error job=%s category=%s", job.name, ranking_log.error(exc))
        finished = self.clock()
        with self._lock:
            job.running = False
            preserve_error = status == "roles_pending" and job.last_status == "erreur"
            if not preserve_error:
                job.last_finished_at = finished
                job.last_status = status
                job.last_summary = summary
                job.last_outcome = outcome
            job.runs += 1
            if status == "ok":
                job.last_ok_at = finished
                job.blocked_inputs_revision = None
            elif status == "erreur":
                job.failures += 1
            if inputs_rejected and inputs_revision == job.inputs_revision:
                job.blocked_inputs_revision = inputs_revision
                job.due_at, job.requested = None, None
            elif job.interval is not None and job.due_at is None:
                # une tâche en erreur (verrou, réseau) retente au bout d'une demi-heure, pas d'un intervalle entier :
                # l'historique des factions attendait douze heures après un « database is locked » (25/09/2026)
                wait = job.retry_interval(failed=status != "ok")
                job.due_at = self._floored(job, finished + wait)
            elif job.due_at is not None:
                # une demande arrivée pendant le passage : derrière le plancher de ce passage, pas du précédent
                job.due_at = self._floored(job, job.due_at, trigger=job.requested)
        if self.record is not None and not dispatch.recorded:
            try:
                self.record(job, trigger, started, finished, status, summary)
            except Exception:  # noqa: BLE001
                log.exception("enregistrement de la tâche %s impossible", job.name)
        if self.on_run is not None:
            try:
                self.on_run(job, status)
            except Exception:  # noqa: BLE001
                log.exception("notification de la tâche %s impossible", job.name)
        if diagnostic:
            ranking_log.info(
                "task_end job=%s pass=%d status=%s seconds=%.3f pending=%s",
                job.name,
                job.runs,
                status,
                time.monotonic() - monotonic_start,
                job.requested is not None,
            )
        return status

    def _start_ranking(self, job: Job) -> None:
        def run() -> None:
            try:
                self.run_job(job)
            finally:
                with self._lock:
                    self._ranking_thread = None
                self._wake.set()

        with self._lock:
            if self._stop.is_set() or self._ranking_thread is not None:
                return
            # The slot includes recording and notifications, which follow job.running.
            self._ranking_thread = threading.Thread(target=run, name="emerit-ranking", daemon=True)
            try:
                self._ranking_thread.start()
            except BaseException:
                self._ranking_thread = None
                raise

    def tick(self, *, background_ranking: bool = False) -> int:
        """Run due jobs on the caller, except for the automatic loop's reserved ranking slot."""
        count = 0
        while not self._stop.is_set():
            job = self.next_due()
            if job is None:
                break
            if background_ranking and job.name == "candidates":
                self._start_ranking(job)
            else:
                self.run_job(job)
            count += 1
        return count

    def _loop(self) -> None:
        self._loop_joinable.set()
        while not self._stop.is_set():
            try:
                self.tick(background_ranking=True)
            except Exception:  # noqa: BLE001
                log.exception("erreur dans l'ordonnanceur")
            self._wake.wait(1.0)
            self._wake.clear()

    def start(self) -> None:
        with self._lock:
            if self._thread is not None or self._stop.is_set():
                return
            worker = threading.Thread(target=self._loop, name="emerit-jobs", daemon=True)
            try:
                self._thread = worker
                worker.start()
                self._loop_joinable.set()
            except BaseException:
                if _never_started(worker):
                    self._thread = None
                raise

    def stop(self, timeout: float | None = 30.0) -> bool:
        """Return whether all scheduled work, including its receipts, has stopped."""
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._lock:
            self._stop.set()
            workers = self._thread, self._ranking_thread
        self._wake.set()
        for worker in workers:
            if worker is not None and worker is not threading.current_thread():
                if worker is workers[0] and not self._loop_joinable.is_set():
                    # Only the deferred closer waits for an interrupted launch.
                    if deadline is not None:
                        return False
                    self._loop_joinable.wait()
                worker.join(timeout=None if deadline is None else max(0.0, deadline - time.monotonic()))
        with self._lock:
            if self._thread is not None and not self._thread.is_alive():
                self._thread = None
            return self._thread is None and self._ranking_thread is None
