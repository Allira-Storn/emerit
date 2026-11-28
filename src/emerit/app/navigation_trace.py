# SPDX-License-Identifier: GPL-3.0-or-later
"""Track window visits, first-content reads and their events in the local rotating application log."""

from __future__ import annotations

import itertools
import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

log = logging.getLogger("emerit.navigation")
_session = uuid4().hex[:12]
_origin = time.monotonic_ns()
_numbers = itertools.count(1)
_sequence = itertools.count(1)
_stamp_lock = threading.Lock()
_active_read: ContextVar[Read | None] = ContextVar("navigation_read", default=None)
_guide_inputs: ContextVar[tuple[threading.Event | None, threading.Event | None]] = ContextVar(
    "guide_inputs", default=(None, None)
)

_SCREEN_READS = {
    "candidates": {"table", "table_first_paint", "choices"},
    "squad": {"squad"},
    "strategy": {"strategy", "strategy_factions", "strategy_activity"},
    "rules": {"rules_document", "rules_combat"},
    "settings": {"profile_roles"},
    "activity": {"activity", "health"},
}


def _write(
    visit: Visit,
    event: str,
    *,
    request: int = 0,
    component: str = "-",
    state: str = "-",
    since: int = 0,
    cpu_start: int | None = None,
) -> None:
    try:
        if not log.isEnabledFor(logging.INFO):
            return
        with _stamp_lock:
            sequence = next(_sequence)
            now = time.monotonic_ns()
            wall_ms = time.time_ns() // 1_000_000
        cpu_field = "" if cpu_start is None else f" thread_cpu_ms={(time.thread_time_ns() - cpu_start) / 1e6:.3f}"
        log.info(
            "session=%s seq=%d mono_us=%d wall_ms=%d thread=%d visit=%d screen=%s facet=%s system_id=%d event=%s "
            "request=%d component=%s state=%s visit_ms=%.3f duration_ms=%.3f%s",
            _session,
            sequence,
            (now - _origin) // 1000,
            wall_ms,
            threading.get_ident(),
            visit.number,
            visit.screen,
            visit.facet,
            visit.address,
            event,
            request,
            component,
            state,
            (now - visit.start) / 1e6,
            (now - since) / 1e6 if since else 0,
            cpu_field,
        )
    except Exception:
        pass  # Diagnostic handlers cannot own navigation or delivery.


class ReadDeferred(RuntimeError):
    """A bounded wait expired and the visible view can try again."""


class ReadCancelled(RuntimeError):
    """A screen, system or input revision no longer owns this read."""

    @property
    def reason(self) -> str:
        return (
            self.args[0]
            if self.args in (("screen_left",), ("source_revision",), ("document_replaced",))
            else "system_left"
        )


def guide_stop_reason(visit: Visit | None) -> str | None:
    if visit is not None and visit.target_left.is_set():
        return "system_left"
    source, document = _guide_inputs.get()
    if document is not None and document.is_set():
        return "document_replaced"
    if source is not None and source.is_set():
        return "source_revision"
    return None


def check_guide(visit: Visit | None = None) -> None:
    if reason := guide_stop_reason(visit):
        raise ReadCancelled(reason)


def guide_interrupt(visit: Visit | None) -> Callable[[], bool] | None:
    if visit is None and _guide_inputs.get() == (None, None):
        return None
    return lambda: guide_stop_reason(visit) is not None


@contextmanager
def watching_guide_source(
    changed: threading.Event | None, document_replaced: threading.Event | None = None
) -> Iterator[None]:
    """Observe the captured source and document from a worker without touching the window."""
    token = _guide_inputs.set((changed, document_replaced))
    try:
        check_guide()
        yield
        check_guide()
    finally:
        _guide_inputs.reset(token)


@dataclass(slots=True)
class Visit:
    screen: str
    facet: str
    address: int
    number: int = field(default_factory=lambda: next(_numbers))
    start: int = field(default_factory=time.monotonic_ns)
    available: tuple[Any, ...] | None = None
    painted: tuple[Any, ...] | None = None
    cache_states: dict[str, str] = field(default_factory=dict)
    surfaces: dict[str, tuple[Any, str, int]] = field(default_factory=dict, repr=False)
    surface_paints: dict[str, Any] = field(default_factory=dict, repr=False)
    _condition: threading.Condition = field(default_factory=threading.Condition, init=False, repr=False, compare=False)
    _running: int = field(default=0, init=False, repr=False, compare=False)
    _retained_guide: RetainedGuideRead | None = field(default=None, init=False, repr=False, compare=False)
    _board_reads: set[int] = field(default_factory=set, init=False, repr=False, compare=False)
    _board_request_floor: int = field(default=0, init=False, repr=False, compare=False)
    _waiting: bool = field(default=True, init=False, repr=False, compare=False)
    _visible: bool = field(default=False, init=False, repr=False, compare=False)

    target_left: threading.Event = field(default_factory=threading.Event, repr=False, compare=False)

    def check_target(self) -> None:
        check_guide(self)

    @property
    def waiting_for_content(self) -> bool:
        with self._condition:
            return self._waiting

    def first_read(self, compute: Callable[[], Any]) -> Any:
        """Only running readers can borrow time from a ranking batch."""
        with self._condition:
            self._running += 1
        try:
            return compute()
        finally:
            with self._condition:
                self._running -= 1
                self._condition.notify_all()

    def _track_retained_guide(self, reader: RetainedGuideRead, *, running: bool) -> None:
        with self._condition:
            if running:
                self._retained_guide = reader
            elif self._retained_guide is reader:
                self._retained_guide = None
            self._condition.notify_all()

    def window_visible(self, visible: bool) -> None:
        with self._condition:
            if self._visible == visible:
                return
            self._visible = visible
            self._condition.notify_all()
        self.note("visibility", "window", "shown" if visible else "hidden")

    @property
    def is_strategy_board(self) -> bool:
        return self.screen == "strategy" and self.facet in ("now", "plan")

    def supersede_board_reads(self) -> None:
        """Queued and running requests for the previous board context can no longer contribute cards."""
        with self._condition:
            self._board_request_floor = next(_numbers)
            self._board_reads.clear()
            self._condition.notify_all()

    def board_read_superseded(self, request: int) -> bool:
        with self._condition:
            return request < self._board_request_floor

    @contextmanager
    def board_work(self, request: int) -> Iterator[None]:
        """Lend time only while this request is actually reading the visible board's inputs and cards."""
        with self._condition:
            if request >= self._board_request_floor:
                self._board_reads.add(request)
        try:
            yield
        finally:
            with self._condition:
                self._board_reads.discard(request)
                self._condition.notify_all()

    def yield_to_priority_read(self, seconds: float) -> bool:
        """Release the ranking thread for up to one batch budget while the open view needs it."""

        with self._condition:
            request = next(iter(self._board_reads), 0)
            retained = self._retained_guide

            def released() -> bool:
                if not self._visible:
                    return True
                if request:
                    return self.target_left.is_set() or request not in self._board_reads
                return not (
                    self._waiting and (self._running or (retained is not None and self._retained_guide is retained))
                )

            if released():
                return False
            start = time.monotonic_ns()
            released_early = self._condition.wait_for(released, timeout=seconds)
        if retained is not None and not request:
            request = retained.request or 0
        _write(
            self,
            "ranking_yield",
            request=request,
            component="candidates",
            state="released" if released_early else "budget",
            since=start,
        )
        return True

    def end_first_read(self) -> None:
        """Release the ranking when the visit no longer needs a first read."""
        with self._condition:
            self._waiting = False
            self._condition.notify_all()

    def leave(self, reason: str, *, same_system: bool = False) -> None:
        if not same_system:
            self.target_left.set()
        self.end_first_read()
        self.note("leave", "navigation", reason)

    def owns(self, name: str) -> bool:
        if self.screen in ("guide", "consulted"):
            owner, _, component = name.rpartition(":")
            return owner == ("consulted" if self.screen == "consulted" else "") and component in {
                "guide",
                "guide_origin",
                "mining_inputs",
                "here",
                "here_focus",
                "here_gauge",
                "fleet",
                "here_powerplay",
                "bgs_consignes",
                "markets",
                "markets_around",
                "markets_selection",
                "physical_rigs",
                "combat",
            }
        return name in _SCREEN_READS.get(self.screen, ())

    def cache(self, component: str, state: str) -> None:
        if self.cache_states.get(component) != state:
            self.cache_states[component] = state
            self.note("cache", component, state)

    def note(self, event: str, component: str, state: str, *, request: int = 0) -> None:
        _write(self, event, component=component, state=state, request=request)

    def prepare_surface(self, component: str, revision: Any, state: str, request: int) -> None:
        """Keep the source of a rendered surface even while it is outside the viewport."""
        previous = self.surfaces.get(component)
        if previous is None or previous[0] != revision:
            self.surfaces[component] = revision, state, request
            self.note("surface_ready", component, state, request=request)

    def paint_surface(self, component: str) -> None:
        ready = self.surfaces.get(component)
        if ready is not None and self.surface_paints.get(component) != ready[0]:
            revision, state, request = ready
            self.surface_paints[component] = revision
            self.note("surface_paint", component, state, request=request)

    def content(
        self,
        state: str,
        generation: Any,
        request: int,
        *,
        painted: bool,
        component: str | None = None,
        complete: bool = True,
    ) -> None:
        token = state, generation
        if self._waiting and complete:
            self.end_first_read()
        if self.available != token:
            self.available = token
            _write(self, "ready", request=request, component=component or self.facet, state=state)
        if painted and self.painted != token:
            self.painted = token
            _write(self, "paint", request=request, component=component or self.facet, state=state)


class RetainedGuideRead:
    """Let a later tab wait for this exact guide while its worker is running."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._visit: Visit | None = None
        self.request: int | None = None
        self._closed = False

    def follow(self, visit: Visit) -> bool:
        with self._lock:
            if self._closed:
                return False
            if self._visit is visit:
                return True
            request = self.request
            if self._visit is not None and request is not None:
                self._visit._track_retained_guide(self, running=False)
            self._visit = visit
            if request is not None:
                visit._track_retained_guide(self, running=True)
        if request is not None:
            visit.note("reuse", "guide", "running_for_tab", request=request)
        return True

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._visit is not None and self.request is not None:
                self._visit._track_retained_guide(self, running=False)
            self._visit = None

    @contextmanager
    def working(self) -> Iterator[None]:
        with self._lock:
            read = _active_read.get()
            self.request = read.number if read is not None else 0
            visit = self._visit
            if visit is not None:
                visit._track_retained_guide(self, running=True)
        if visit is not None:
            visit.note("reuse", "guide", "running_for_tab", request=self.request)
        try:
            yield
        finally:
            self.close()


def select(previous: Visit | None, screen: str, facet: str = "-", address: int | None = None) -> Visit:
    target = address if type(address) is int and address > 0 else 0
    if previous is not None and (previous.screen, previous.facet, previous.address) == (screen, facet, target):
        return previous
    shared = previous.target_left if previous is not None and target and previous.address == target else None
    if previous is not None:
        previous.leave("closed", same_system=shared is not None)
    visit = Visit(screen, facet, target)
    if shared is not None:
        visit.target_left = shared
    visit.note("open", "navigation", "selected")
    return visit


@dataclass(slots=True)
class Read:
    visit: Visit
    component: str
    compute: Callable[[], Any]
    number: int = field(default_factory=lambda: next(_numbers))
    queued: int = field(default_factory=time.monotonic_ns)
    finished: int = 0

    def note(self, event: str, state: str, since: int = 0, *, cpu_start: int | None = None) -> None:
        _write(
            self.visit,
            event,
            request=self.number,
            component=self.component,
            state=state,
            since=since,
            cpu_start=cpu_start,
        )

    def __call__(self) -> Any:
        start, cpu_start = time.monotonic_ns(), time.thread_time_ns()
        self.note("start", "running", self.queued)
        token = _active_read.set(self)
        state = "error"
        try:
            result = self.compute()
            state = "returned"
            return result
        finally:
            self.finished = time.monotonic_ns()
            _active_read.reset(token)
            self.note("finish", state, start, cpu_start=cpu_start)


@dataclass(slots=True)
class Reply:
    read: Read
    value: Any


def deliver(read: Read, callback: Callable[[str, Any], None], name: str, value: Any) -> None:
    token = _active_read.set(read)
    try:
        callback(name, value)
    finally:
        _active_read.reset(token)


def for_bridge(value: Any) -> Any:
    read = _active_read.get()
    return Reply(read, value) if read is not None else value


def apply(read: Read, callback: Callable[[Any], Any], value: Any) -> None:
    token = _active_read.set(read)
    start, cpu_start = time.monotonic_ns(), time.thread_time_ns()
    state = "error"
    try:
        callback(value)
        state = "returned"
    finally:
        _active_read.reset(token)
        read.note("callback_end", state, start, cpu_start=cpu_start)


@contextmanager
def job_delivery(visit: Visit | None, name: str | None, running: bool) -> Iterator[None]:
    """Date the window's handling of a named scheduler notification without its payload."""
    if visit is None or name is None:
        yield
        return
    state = "running" if running else "finished"
    start, cpu = time.monotonic_ns(), time.thread_time_ns()
    visit.note("job", name, state)
    try:
        yield
    finally:
        _write(visit, "job_handled", component=name, state=state, since=start, cpu_start=cpu)


def guide_visit(address: int) -> Visit | None:
    """Only the guide for this physical system can be stopped by its departure."""
    read = _active_read.get()
    if read is not None and read.component == "guide" and read.visit.address == address:
        return read.visit
    return None


def _board_read() -> Read | None:
    read = _active_read.get()
    if read is not None and read.component == "strategy" and read.visit.is_strategy_board:
        return read
    return None


def check_board() -> None:
    if (read := _board_read()) is not None and read.visit.board_read_superseded(read.number):
        raise ReadCancelled("source_revision")


@contextmanager
def dashboard_work(reader: sqlite3.Connection) -> Iterator[None]:
    """Release the board's private reader once a newer input context has retired this request."""
    read = _board_read()
    if read is None:
        yield
        return
    check_board()
    with read.visit.board_work(read.number):
        reader.set_progress_handler(lambda: read.visit.board_read_superseded(read.number), 8000)
        try:
            yield
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
                check_board()
            raise
        finally:
            reader.set_progress_handler(None, 0)
        check_board()


def refused(reason: str) -> None:
    if read := _active_read.get():
        read.note("reject", reason)


def current_request(visit: Visit | None = None) -> int:
    """Identify the callback that changed a document, if it originated in a traced read."""
    read = _active_read.get()
    return read.number if read is not None and (visit is None or read.visit is visit) else 0


def admitted(component: str) -> int:
    read = _active_read.get()
    if read is None:
        return 0
    _write(read.visit, "admit", request=read.number, component=component, state="received")
    return read.number


@contextmanager
def phase(component: str) -> Iterator[None]:
    read = _active_read.get()
    if read is None:
        yield
        return
    start, cpu_start = time.monotonic_ns(), time.thread_time_ns()
    _write(read.visit, "phase_start", request=read.number, component=component)
    state = "error"
    try:
        yield
        state = "done"
    except ReadCancelled as exc:
        state = exc.reason
        raise
    except ReadDeferred:
        state = "deferred"
        raise
    except sqlite3.OperationalError as exc:
        if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
            if (
                read.component == "strategy"
                and read.visit.is_strategy_board
                and read.visit.board_read_superseded(read.number)
            ):
                state = "source_revision"
            else:
                state = guide_stop_reason(read.visit) or state
        raise
    finally:
        _write(
            read.visit,
            "phase_end",
            request=read.number,
            component=component,
            state=state,
            since=start,
            cpu_start=cpu_start,
        )
