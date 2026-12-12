"""Isolated local-ranking coordinator for the Destinations window."""

from __future__ import annotations

import copy
import hashlib
import math
import shutil
import threading
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import uuid4

from emerit import candidates, i18n, local_ranking_scope, market_selection, rank_prose, ranking_admission, terms, trials
from emerit.app import local_ranking_owner, local_ranking_store
from emerit.powerplay import iso_utc
from emerit.storage.ranking_origin import open_origin


class LocalRankingRefused(ValueError):
    """The local calculation cannot safely be started or admitted."""


@dataclass(frozen=True, eq=False)
class ObservedScope:
    generation: local_ranking_owner.Generation
    context: bytes
    center_name: str
    radius_ly: float
    departure_revision: int | None


@dataclass(frozen=True, eq=False)
class Request:
    generation: local_ranking_owner.Generation
    ticket: local_ranking_owner.Ticket
    context: bytes
    center_name: str
    radius_ly: float
    departure_revision: int | None
    cancel_fence: tuple[Any, ...]
    calculation_key: bytes


class Coordinator:
    """Own local jobs and results; the Engine job lock is always acquired first."""

    def __init__(self, engine: Any, *, max_slots: int, scope_authority: object) -> None:
        self._engine = engine
        self._authority = object()
        self._scope_authority = scope_authority
        self._scope_lock = threading.Lock()
        self._owner = local_ranking_owner.LocalOwner(max_slots, self._authority)
        self._context: bytes | None = None
        self._generation: local_ranking_owner.Generation | None = None
        self._scope: ObservedScope | None = None
        self._last_scope_receipt = 0
        self._issued_scope_receipt = 0
        self._admitted: tuple[local_ranking_owner.Generation, local_ranking_owner.Ticket, Any, str] | None = None
        self._origin = None
        self._reserved: local_ranking_owner.Ticket | None = None
        self._running: local_ranking_owner.Ticket | None = None

    def _key_locked(self, center_name: str, radius_ly: float) -> bytes:
        engine = self._engine
        if (
            engine.stop_event.is_set()
            or type(center_name) is not str
            or not center_name
            or center_name != engine.reference_system
            or type(radius_ly) not in (int, float)
            or not math.isfinite(radius_ly)
            or radius_ly < 0
        ):
            raise LocalRankingRefused("Local center or radius is unavailable")
        versions = engine._ranking_job_versions()
        # Individual live events are source changes, not a settings transition.
        # Their durable changes remain covered by the writer timeline.
        # A candidate publication or a derivation advances the global epoch,
        # but neither changes the selected configuration. Source changes are
        # qualified by the snapshot's writer timeline instead.
        owner_versions = (engine._local_inputs_revision, *versions[1:7], *versions[8:])
        departure_revision = (
            engine.live.departure_revision() if not (engine._reference_override or "").strip() else None
        )
        return bytes.fromhex(
            ranking_admission.input_digest(
                (
                    center_name,
                    float(radius_ly),
                    owner_versions,
                    engine.settings,
                    engine.activities,
                    engine.mining_methods,
                    engine.mining_capacity,
                    departure_revision,
                )
            )
        )

    def context_stamp(self) -> tuple[Any, ...]:
        """Cheap RAM-only revocation hint; final admission still checks full context."""
        engine = self._engine
        return (
            engine._local_inputs_revision,
            engine._configuration_source_generation,
            engine._configuration_term_generation,
            engine._role_input_revision if candidates.requires_fleet(engine.activities) else 0,
            engine._role_database_revision,
            engine._role_received_revision if candidates.requires_fleet(engine.activities) else 0,
            engine.settings,
            frozenset(engine.activities),
            frozenset(engine.mining_methods),
            engine.mining_capacity,
            engine._reference_override,
            i18n.current(),
            terms.current(),
        )

    def issue_scope_receipt(self, authority: object) -> int:
        """Allocate a non-recycled UI receipt without opening SQLite or waiting for Engine."""
        if authority is not self._scope_authority:
            raise LocalRankingRefused("Local scope transition is not authorized")
        with self._scope_lock:
            if self._engine.stop_event.is_set():
                raise LocalRankingRefused("Local ranking owner is stopped")
            self._issued_scope_receipt += 1
            # Revoke immediately: a newer UI event need not finish observing
            # before an older worker becomes unable to publish.
            self._owner.invalidate(self._authority)
            self._scope = None
            self._generation = None
            self._context = None
            return self._issued_scope_receipt

    def observe(self, authority: object, receipt: int, center_name: str, radius_ly: float) -> ObservedScope:
        """Revoke in RAM only; the UI never waits for the writer or opens SQLite."""
        if authority is not self._scope_authority:
            raise LocalRankingRefused("Local scope transition is not authorized")
        engine = self._engine
        if type(receipt) is not int or receipt <= 0:
            raise LocalRankingRefused("Local scope receipt is invalid")
        valid = (
            type(center_name) is str
            and bool(center_name)
            and type(radius_ly) in (int, float)
            and math.isfinite(radius_ly)
            and radius_ly >= 0
        )
        if engine.stop_event.is_set():
            raise LocalRankingRefused("Local center or radius is unavailable")
        # An integer assignment/read is atomic under the interpreter; every
        # worker checks it again against the locked live source before admission.
        revision = engine.live._departure_revision if not (engine._reference_override or "").strip() else None
        with self._scope_lock:
            if engine.stop_event.is_set():
                raise LocalRankingRefused("Local ranking owner is stopped")
            if receipt != self._issued_scope_receipt or receipt <= self._last_scope_receipt:
                raise LocalRankingRefused("Local scope receipt is stale")
            self._last_scope_receipt = receipt
            if not valid:
                self._owner.invalidate(self._authority)
                self._scope = None
                self._generation = None
                self._context = None
                raise LocalRankingRefused("Local center or radius is unavailable")
            token = hashlib.sha256(uuid4().bytes).digest()
            self._generation = self._owner.transition(self._authority, token)
            self._context = token
            self._scope = ObservedScope(self._generation, token, center_name, float(radius_ly), revision)
            return self._scope

    def request(self, scope: ObservedScope) -> Request:
        """Reserve a bounded slot before a worker or a temporary file is created."""
        engine = self._engine
        self._owner.cleanup()  # worker only; cleanup may perform filesystem I/O
        with engine._job_lock:
            with self._scope_lock:
                if type(scope) is not ObservedScope or scope is not self._scope:
                    raise LocalRankingRefused("Local context changed before reservation")
            writer = engine._connection()
            if self._origin is None:
                self._origin = open_origin(writer)
            if self._origin.writer is not writer:
                raise LocalRankingRefused("Local source owner changed")
            key = self._key_locked(scope.center_name, scope.radius_ly)
            revision = engine.live.departure_revision() if not (engine._reference_override or "").strip() else None
            fence = self.context_stamp()
            with self._scope_lock:
                if (
                    scope is not self._scope
                    or scope.departure_revision != revision
                    or not self._owner.is_current(scope.generation)
                ):
                    raise LocalRankingRefused("Local context changed before reservation")
                if self._reserved is not None:
                    raise LocalRankingRefused("A local calculation is already pending")
                ticket = self._owner.begin(self._authority, scope.generation)
                self._reserved = ticket
            return Request(
                scope.generation,
                ticket,
                scope.context,
                scope.center_name,
                scope.radius_ly,
                scope.departure_revision,
                fence,
                key,
            )

    def abandon(self, request: Request) -> bool:
        """Release an exact reservation only if its worker has not started."""
        with self._engine._job_lock:
            if self._reserved is not request.ticket or self._running is request.ticket:
                return False
            self._owner.fail(request.ticket)
            self._reserved = None
            return True

    def compute(self, request: Request, limits: local_ranking_store.Limits) -> bool:
        """Compute from a real snapshot and publish only to the private local owner."""
        engine = self._engine
        store = None
        transferred = False
        with engine._job_lock:
            if self._reserved is not request.ticket or self._running is not None:
                raise LocalRankingRefused("Local request is not reserved")
            self._running = request.ticket
        try:
            with ExitStack() as scope_stack:
                with engine._job_lock:
                    if (
                        self._key_locked(request.center_name, request.radius_ly) != request.calculation_key
                        or not self._owner.is_current(request.generation)
                        or self._origin is None
                        or self._origin.writer is not engine._job_conn
                    ):
                        raise LocalRankingRefused("Local source or context changed")
                    origin = self._origin
                    reader = scope_stack.enter_context(origin.open_reader())
                source = reader.connection
                baseline = reader.baseline
                moment = engine.clock()
                roles, legacy, role_stamp, role_version = role_inputs = engine._ranking_worker_inputs(source)
                roles, legacy = copy.deepcopy((roles, legacy))
                settings = copy.deepcopy(engine._role_worker_settings(roles, legacy))
                rules, rules_source = engine._plain_ranking_rules()
                projection = rank_prose.RankProseContext(i18n.interface(), terms.current())
                selection = market_selection.load(source)
                methods, used_roles, _ = engine._ranking_evaluation_inputs(
                    source, roles, legacy, settings, rules, moment
                )
                context = engine._ranking_context(
                    source,
                    roles,
                    legacy,
                    used_roles,
                    settings,
                    rules,
                    rules_source,
                    request.center_name,
                    projection,
                    selection,
                )
                row = source.execute(
                    "SELECT CASE WHEN length(CAST(value AS BLOB)) <= ? THEN value END FROM meta WHERE key = ?",
                    (candidates.RANKING_MAX_PARAMETERS_BYTES, trials.META_KEY),
                ).fetchone()
                if (
                    trials.DERIVE_VERSION != ranking_admission.DERIVE_VERSION
                    or row is None
                    or row[0] != trials.fingerprint(source, settings, rules)
                ):
                    raise LocalRankingRefused("Local derived source is not ready")
                reference = candidates._reference_position(source, request.center_name)
                if reference is None:
                    raise LocalRankingRefused("Local center coordinates are unavailable")
                local_scope = local_ranking_scope.Scope(reference, request.radius_ly)
                required = 2 * limits.total_bytes + limits.database_bytes + limits.free_reserve
                if shutil.disk_usage(settings.data_dir).free < required:
                    raise local_ranking_store.LocalResourceLimit("Insufficient local temporary storage")
                incremental = scope_stack.enter_context(
                    candidates.incremental_ranking(projection, settings=settings, summary=True)
                )
                selected: list[local_ranking_scope.Selection] = []

                def capture(candidate):
                    incremental.add(candidate)
                    if len(incremental._offsets) > limits.rows or incremental._total > limits.total_bytes:
                        raise local_ranking_store.LocalResourceLimit("Local ranking exceeds its capture limits")

                def check_cancel():
                    if (
                        engine.stop_event.is_set()
                        or not self._owner.is_current(request.generation)
                        or self.context_stamp() != request.cancel_fence
                        or (
                            request.departure_revision is not None
                            and engine.live.departure_revision() != request.departure_revision
                        )
                    ):
                        raise LocalRankingRefused("Local calculation was cancelled")

                def pace():
                    check_cancel()
                    engine._pace()

                result = candidates.generate_messages(
                    source,
                    settings,
                    rules,
                    now=moment,
                    methods=methods,
                    pace=pace,
                    reference_system=request.center_name,
                    terms_lang=projection.terms_code,
                    selection=selection,
                    rules_source=rules_source,
                    role_snapshot=used_roles,
                    _stream_sink=capture,
                    _local_scope=local_scope,
                    _local_selection=selected.append,
                )
                if result or len(selected) != 1:
                    raise LocalRankingRefused("Local capture is incomplete")
                engine._admit_worker_roles(source, role_inputs)
                frames = incremental.finish(pace=check_cancel)
                reader.check()
                store = local_ranking_store.build(
                    frames,
                    selected[0],
                    local_scope,
                    temp_root=settings.data_dir,
                    journal_dir=settings.journal_dir,
                    generated_at=iso_utc(moment),
                    power=settings.power,
                    center_name=request.center_name,
                    limits=limits,
                    pace=check_cancel,
                    projection_version=candidates.RANKING_PROJECTION_VERSION,
                )
                reader.check()
                scope_stack.close()
                with engine._job_lock:
                    if (
                        engine.stop_event.is_set()
                        or self._origin is not origin
                        or engine._job_conn is not origin.writer
                        or self._key_locked(request.center_name, request.radius_ly) != request.calculation_key
                    ):
                        raise LocalRankingRefused("Local context changed before publication")
                    writer = engine._job_conn
                    current = origin.check_writer(writer)
                    current_roles, current_legacy, current_stamp, current_version = engine._ranking_worker_inputs(
                        writer
                    )
                    if current_stamp != role_stamp:
                        raise LocalRankingRefused("Local role context changed")
                    engine._admit_worker_roles(writer, (current_roles, current_legacy, current_stamp, current_version))
                    current_settings = engine._role_worker_settings(current_roles, current_legacy)
                    current_rules, current_source = engine._plain_ranking_rules()
                    current_projection = rank_prose.RankProseContext(i18n.interface(), terms.current())
                    _, current_used, _ = engine._ranking_evaluation_inputs(
                        writer, current_roles, current_legacy, current_settings, current_rules, moment
                    )
                    fresh = engine._ranking_context(
                        writer,
                        current_roles,
                        current_legacy,
                        current_used,
                        current_settings,
                        current_rules,
                        current_source,
                        engine.reference_system,
                        current_projection,
                        market_selection.load(writer),
                    )
                    if fresh != context or frozenset(engine.activities) != frozenset(fresh["activities"]):
                        raise LocalRankingRefused("Local calculation inputs changed")
                    if not origin.check_writer(writer).same_sources(current):
                        raise LocalRankingRefused("Local source changed during admission")
                    with self._scope_lock:
                        accepted = self._owner.publish(
                            request.ticket, store, context_digest=request.context, source_timeline=baseline
                        )
                        if accepted:
                            self._admitted = (request.generation, request.ticket, store, selection.stamp)
                    transferred = True
                    store = None
                return accepted
        except local_ranking_store.LocalCleanupPending as exc:
            self._owner.discard(request.ticket, exc.handle)
            transferred = True
            raise
        finally:
            try:
                if not transferred:
                    if store is not None:
                        self._owner.discard(request.ticket, store)
                        store = None
                        transferred = True
                    if not transferred:
                        self._owner.fail(request.ticket)
            finally:
                with engine._job_lock:
                    if self._reserved is request.ticket:
                        self._reserved = None
                    if self._running is request.ticket:
                        self._running = None
                self._owner.cleanup()

    def _read(self, request: Request, fn: Any) -> tuple[Any, str]:
        """Revalidate before and after a private-store read, without holding the writer lock during it."""
        engine = self._engine
        lease_context = None
        try:
            with engine._job_lock:
                if (
                    self._key_locked(request.center_name, request.radius_ly) != request.calculation_key
                    or self._origin is None
                    or self._origin.writer is not engine._job_conn
                    or self._admitted is None
                    or self._admitted[0] is not request.generation
                    or self._admitted[1] is not request.ticket
                    or not self._owner.is_current(request.generation)
                ):
                    raise LocalRankingRefused("Local result is no longer admitted")
                origin = self._origin
                writer = engine._job_conn
                expected_store, expected_selection = self._admitted[2:]
                if market_selection.load(writer).stamp != expected_selection:
                    raise LocalRankingRefused("Local market selection changed")
                before = origin.check_writer(writer)
                lease_context = self._owner.acquire(request.generation, request.context, before)
                lease = lease_context.__enter__()
                if lease is None or lease.value is not expected_store:
                    raise LocalRankingRefused("Local result is no longer available")
            value = fn(lease.value)
            with engine._job_lock:
                if (
                    self._origin is not origin
                    or engine._job_conn is not writer
                    or self._key_locked(request.center_name, request.radius_ly) != request.calculation_key
                    or not self._owner.owns_current(request.generation, lease.value)
                    or market_selection.load(writer).stamp != expected_selection
                ):
                    raise LocalRankingRefused("Local result changed during reading")
                after = origin.check_writer(writer)
                freshness = "current" if lease.source_state == "current" and before.same_sources(after) else "dated"
            return value, freshness
        finally:
            if lease_context is not None:
                lease_context.__exit__(None, None, None)
            self._owner.cleanup()

    def page(
        self, request: Request, spec: Any, sort: Any, limit: int, *, offset: int = 0, filter_at: datetime | None = None
    ) -> dict[str, Any]:
        page, freshness = self._read(
            request, lambda store: store.page(spec, sort, limit, now=filter_at or self._engine.clock(), offset=offset)
        )
        return {**page, "local_source_state": freshness}

    def choices(self, request: Request) -> tuple[dict[str, Any], str]:
        return self._read(request, lambda store: store.choices())

    def inspect(self, request, systems, filters, now, rules, context):
        data, _freshness = self._read(request, lambda store: store.inspect(systems, filters, now, rules, context))
        return data

    def requalify(self, request: Request) -> str:
        """Recheck identity and source timeline without reading or sorting local rows."""
        _value, freshness = self._read(request, lambda _store: None)
        return freshness

    def is_request_current(self, request: Request) -> bool:
        """Fast RAM-only UI fence; it does not prove source freshness."""
        with self._scope_lock:
            admitted = self._admitted
            scope = self._scope
            return bool(
                not self._engine.stop_event.is_set()
                and scope is not None
                and scope.generation is request.generation
                and scope.context == request.context
                and admitted is not None
                and admitted[0] is request.generation
                and admitted[1] is request.ticket
                and self._owner.is_current(request.generation)
                and self.context_stamp() == request.cancel_fence
                and (
                    request.departure_revision is None
                    or self._engine.live._departure_revision == request.departure_revision
                )
            )

    def cleanup_retired(self) -> int:
        """Retry bounded retirement off the UI thread; keep any failed handles owned."""
        remaining = self._owner.cleanup()
        return self._owner.cleanup() if remaining else 0

    def begin_shutdown(self) -> None:
        """Revoke local work in RAM without waiting for the engine job lock."""
        with self._scope_lock:
            self._owner.close(self._authority)
            self._scope = None

    def finish_shutdown_locked(self) -> None:
        """Finish bookkeeping while the caller owns the engine job lock."""
        with self._scope_lock:
            if self._reserved is not None and self._running is None:
                self._owner.fail(self._reserved)
                self._reserved = None
        self._admitted = None
        if self._origin is not None:
            self._origin.invalidate()
            self._origin = None

    def shutdown(self) -> int:
        self.begin_shutdown()
        with self._engine._job_lock:
            self.finish_shutdown_locked()
        return self._owner.cleanup()
