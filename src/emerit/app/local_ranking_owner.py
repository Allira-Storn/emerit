"""Own bounded, explicitly local results independently of the global ranking.

This experimental owner is not wired to Engine. The caller must validate source
and context under its authoritative lock before publication and each lease.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from emerit.storage.ranking_display import DisplaySample
from emerit.storage.ranking_origin import WriterTimeline


class LocalOwnerRefused(ValueError):
    """A request, result, or lease cannot be admitted."""


@dataclass(frozen=True, eq=False)
class Generation:
    owner: object
    context_digest: bytes


@dataclass(frozen=True, eq=False)
class Ticket:
    owner: object
    serial: int
    generation: Generation


@dataclass(frozen=True)
class Lease:
    value: Any
    source_state: str


@dataclass(frozen=True)
class _Stored:
    value: Any
    generation: Generation
    source_timeline: WriterTimeline


def _digest(value: object) -> bool:
    return type(value) is bytes and len(value) == 32


def _timeline(value: object) -> bool:
    return (
        type(value) is WriterTimeline
        and value.origin is not None
        and type(value.data_version) is int
        and value.data_version >= 0
        and type(value.total_changes) is int
        and value.total_changes >= 0
        and (value.display is None or type(value.display) is DisplaySample)
    )


class LocalOwner:
    """Reserve resource slots before work and defer closing leased results."""

    def __init__(self, max_slots: int, transition_authority: object) -> None:
        if type(max_slots) is not int or max_slots < 1:
            raise LocalOwnerRefused("Invalid local resource budget")
        if transition_authority is None:
            raise LocalOwnerRefused("Local transition authority is required")
        self._max_slots = max_slots
        self._authority = transition_authority
        self._lock = threading.Lock()
        self._identity = object()
        self._serial = 0
        self._generation: Generation | None = None
        self._pending: Ticket | None = None
        self._inflight: set[Ticket] = set()
        self._current: _Stored | None = None
        self._retired: list[Any] = []
        self._cleaning: set[int] = set()
        self._leases: dict[int, int] = {}
        self._closed = False

    def transition(self, authority: object, context_digest: bytes) -> Generation:
        """Only the engine owner may revoke and establish a fresh context generation."""
        if authority is not self._authority or not _digest(context_digest):
            raise LocalOwnerRefused("Local transition is not authorized")
        with self._lock:
            if self._closed:
                raise LocalOwnerRefused("Local owner is closed")
            self._pending = None
            if self._current is not None:
                self._retired.append(self._current.value)
                self._current = None
            generation = Generation(self._identity, context_digest)
            self._generation = generation
            return generation

    def begin(self, authority: object, generation: Generation) -> Ticket:
        """Reserve a slot before constructing any result or temporary database."""
        if authority is not self._authority:
            raise LocalOwnerRefused("Local reservation is not authorized")
        with self._lock:
            if self._closed:
                raise LocalOwnerRefused("Local owner is closed")
            if type(generation) is not Generation or generation is not self._generation:
                raise LocalOwnerRefused("Local generation is not current")
            used = len(self._inflight) + len(self._retired) + len(self._cleaning) + int(self._current is not None)
            if used >= self._max_slots:
                raise LocalOwnerRefused("Local resource budget is full")
            self._serial += 1
            ticket = Ticket(self._identity, self._serial, generation)
            self._pending = ticket
            self._inflight.add(ticket)
            return ticket

    def publish(self, ticket: Ticket, value: Any, *, context_digest: bytes, source_timeline: WriterTimeline) -> bool:
        """Transfer a reserved result under the caller's authoritative context lock."""
        if not callable(getattr(value, "close", None)) or not _digest(context_digest) or not _timeline(source_timeline):
            raise LocalOwnerRefused("Invalid local result")
        with self._lock:
            if type(ticket) is not Ticket or ticket.owner is not self._identity or ticket not in self._inflight:
                raise LocalOwnerRefused("Local ticket is not reserved")
            if (
                (self._current is not None and self._current.value is value)
                or any(old is value for old in self._retired)
                or id(value) in self._cleaning
            ):
                raise LocalOwnerRefused("Local result is already owned")
            self._inflight.remove(ticket)
            accepted = (
                not self._closed
                and ticket is self._pending
                and ticket.generation is self._generation
                and ticket.generation.context_digest == context_digest
            )
            if accepted:
                old = self._current
                self._current = _Stored(value, ticket.generation, source_timeline)
                self._pending = None
                if old is not None:
                    self._retired.append(old.value)
            else:
                if ticket is self._pending:
                    self._pending = None
                self._retired.append(value)
            return accepted

    def fail(self, ticket: Ticket) -> None:
        """Release a reservation only after the worker has removed its own temporary files."""
        with self._lock:
            if type(ticket) is not Ticket or ticket.owner is not self._identity or ticket not in self._inflight:
                raise LocalOwnerRefused("Local ticket is not reserved")
            self._inflight.remove(ticket)
            if self._pending is ticket:
                self._pending = None

    def discard(self, ticket: Ticket, value: Any) -> None:
        """Keep a failed worker's completed store in its reserved cleanup slot."""
        if not callable(getattr(value, "close", None)):
            raise LocalOwnerRefused("Invalid local result")
        with self._lock:
            if type(ticket) is not Ticket or ticket.owner is not self._identity or ticket not in self._inflight:
                raise LocalOwnerRefused("Local ticket is not reserved")
            if (
                (self._current is not None and self._current.value is value)
                or any(old is value for old in self._retired)
                or id(value) in self._cleaning
            ):
                raise LocalOwnerRefused("Local result is already owned")
            self._inflight.remove(ticket)
            if ticket is self._pending:
                self._pending = None
            self._retired.append(value)

    def is_current(self, generation: Generation) -> bool:
        with self._lock:
            return not self._closed and generation is self._generation

    def owns_current(self, generation: Generation, value: Any) -> bool:
        with self._lock:
            return (
                not self._closed
                and generation is self._generation
                and self._current is not None
                and self._current.generation is generation
                and self._current.value is value
            )

    @contextmanager
    def acquire(
        self, generation: Generation, context_digest: bytes, source_timeline: WriterTimeline
    ) -> Iterator[Lease | None]:
        """Lease a result; caller revalidates context and writer timeline under its own lock."""
        if not _digest(context_digest) or not _timeline(source_timeline):
            raise LocalOwnerRefused("Invalid local read context")
        stored = None
        with self._lock:
            if (
                not self._closed
                and type(generation) is Generation
                and generation is self._generation
                and generation.context_digest == context_digest
                and self._current is not None
                and self._current.generation is generation
            ):
                stored = self._current
                key = id(stored.value)
                self._leases[key] = self._leases.get(key, 0) + 1
        try:
            yield (
                None
                if stored is None
                else Lease(stored.value, "current" if stored.source_timeline.same_sources(source_timeline) else "dated")
            )
        finally:
            if stored is not None:
                with self._lock:
                    key = id(stored.value)
                    self._leases[key] -= 1
                    if not self._leases[key]:
                        del self._leases[key]

    def invalidate(self, authority: object) -> None:
        """Retire current state; an A→B→A change cannot resurrect an old A."""
        if authority is not self._authority:
            raise LocalOwnerRefused("Local invalidation is not authorized")
        with self._lock:
            self._pending = None
            self._generation = None
            if self._current is not None:
                self._retired.append(self._current.value)
                self._current = None

    def close(self, authority: object) -> None:
        if authority is not self._authority:
            raise LocalOwnerRefused("Local close is not authorized")
        with self._lock:
            self._closed = True
            self._pending = None
            self._generation = None
            if self._current is not None:
                self._retired.append(self._current.value)
                self._current = None

    def cleanup(self) -> int:
        """Close unleased retired results outside the lock; retain any failed handles."""
        with self._lock:
            pending = [value for value in self._retired if id(value) not in self._leases]
            self._retired = [value for value in self._retired if id(value) in self._leases]
            self._cleaning.update(id(value) for value in pending)
        failed: list[Any] = []
        try:
            for _index, value in enumerate(pending):
                try:
                    value.close()
                except Exception:
                    failed.append(value)
        except BaseException:
            failed.extend(pending[_index:])
            raise
        finally:
            with self._lock:
                self._cleaning.difference_update(id(value) for value in pending)
                self._retired.extend(failed)
        with self._lock:
            return len(self._retired) + len(self._cleaning) + len(self._inflight)
