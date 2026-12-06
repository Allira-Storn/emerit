"""Disposable, isolated storage for a complete local destination result.

The local owner has no global ranking identity. Its row identifiers belong
only to its private database.
"""

from __future__ import annotations

import json
import math
import shutil
import sqlite3
import tempfile
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from emerit import candidates, local_ranking_scope
from emerit.app import destination_inspection, views
from emerit.storage import repo


class LocalStoreRefused(ValueError):
    """A complete local result cannot be held within its declared budgets."""


class LocalResourceLimit(LocalStoreRefused):
    """A specific resource limit was reached; not a general read failure."""


class LocalCleanupPending(LocalStoreRefused):
    """A failed build still owns a resource that needs a later cleanup attempt."""

    def __init__(self, handle: Any):
        super().__init__("Local temporary cleanup is pending")
        self.handle = handle


class _PendingCleanup:
    def __init__(self, connection: sqlite3.Connection | None, directory: tempfile.TemporaryDirectory[str]):
        self._connection = connection
        self._directory = directory

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None
        self._directory.cleanup()


@dataclass(frozen=True)
class Limits:
    rows: int
    row_bytes: int
    total_bytes: int
    database_bytes: int
    free_reserve: int
    page_rows: int
    page_input_bytes: int
    choices_input_bytes: int


_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE candidate_runs (
 run_id INTEGER PRIMARY KEY, generated_at TEXT NOT NULL, power TEXT NOT NULL, mode TEXT NOT NULL,
 reference_system TEXT, parameters TEXT NOT NULL, candidate_count INTEGER NOT NULL
);
CREATE TABLE candidates (
 candidate_id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, rank INTEGER, system_address INTEGER,
 system_name TEXT NOT NULL, status TEXT NOT NULL, score REAL, controlling_power TEXT, powerplay_state TEXT,
 pp_observed_at TEXT, best_commodity TEXT, best_sell_price INTEGER, best_demand INTEGER, best_station TEXT,
 best_station_pad TEXT, best_price_observed_at TEXT, res_level TEXT, carrier_status TEXT, distance_ly REAL,
 reasons TEXT NOT NULL, checklist TEXT NOT NULL, evidence TEXT NOT NULL
);
CREATE INDEX local_candidates_run ON candidates (run_id, rank);
CREATE INDEX local_candidates_system ON candidates (system_address, run_id);
CREATE TABLE systems (system_address INTEGER PRIMARY KEY, x REAL, y REAL, z REAL);
COMMIT;
"""


class LocalResult:
    """A complete result. Call close() when no page is using it."""

    def __init__(
        self,
        directory: tempfile.TemporaryDirectory[str],
        path: Path,
        center: tuple[float, float, float],
        limits: Limits,
        max_frame_bytes: int,
        total_frame_bytes: int,
    ):
        self._directory = directory
        self._path = path
        self._center = center
        self._limits = limits
        self._max_frame_bytes = max_frame_bytes
        self._total_frame_bytes = total_frame_bytes
        self._local_identity = f"local:{uuid4().hex}"
        self._lock = threading.Lock()
        self._closed = False
        self._closing = False

    def _reader(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._path.as_uri() + "?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        return conn

    def page(self, spec: Any, sort: Any, limit: int, *, now: Any, offset: int = 0) -> dict[str, Any]:
        with self._lock:
            if self._closed or self._closing:
                raise LocalStoreRefused("Local result is closed")
            if type(limit) is not int or not 1 <= limit <= self._limits.page_rows:
                raise LocalResourceLimit("Local page exceeds its row limit")
            if type(offset) is not int or not 0 <= offset <= 2**31 - 1:
                raise LocalResourceLimit("Local page offset is invalid")
            if self._max_frame_bytes * limit > self._limits.page_input_bytes:
                raise LocalResourceLimit("Local page exceeds its input byte limit")
            conn = self._reader()
            try:
                page = views.candidates_page(conn, spec, sort, limit, now=now, reference=self._center, offset=offset)
                if page.get("run") is not None:
                    page["run"]["run_id"] = self._local_identity
                for row in page["rows"]:
                    row.pop("candidate_id", None)
                    row.pop("run_id", None)
                page["local_result_id"] = self._local_identity
                return page
            finally:
                conn.close()

    def choices(self) -> dict[str, Any]:
        with self._lock:
            if self._closed or self._closing:
                raise LocalStoreRefused("Local result is closed")
            if self._total_frame_bytes > self._limits.choices_input_bytes:
                raise LocalResourceLimit("Local choices exceed their input byte limit")
            conn = self._reader()
            try:
                return views.candidate_choices(conn)
            finally:
                conn.close()

    def inspect(self, systems, filters, now, rules, context):
        with self._lock:
            if self._closed or self._closing:
                raise LocalStoreRefused("Local result is closed")
            if self._max_frame_bytes * len(systems) > self._limits.page_input_bytes:
                raise LocalResourceLimit("Selected local rows exceed the page input limit")
            conn = self._reader()
            try:
                run = repo.latest_candidate_run(conn)
                rows = destination_inspection.inspect(
                    conn,
                    run["run_id"],
                    systems,
                    filters,
                    now,
                    rules,
                    context.lang,
                    context.terms_code,
                    self._center,
                    local=True,
                )
                return {"rows": rows, "at": run["generated_at"]}
            finally:
                conn.close()

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closing = True
                self._directory.cleanup()
                self._closed = True


def _bounded_frame_size(values: tuple[Any, ...], maximum: int) -> int:
    """Count canonical frame bytes in small chunks before allocating the encoded frame."""
    if type(values) is not tuple or len(values) != 20:
        raise LocalStoreRefused("Invalid local row")
    size = 2 + len(values) - 1
    for value in values:
        if type(value) is str:
            size += 2
            for start in range(0, len(value), 4096):
                try:
                    size += len(json.dumps(value[start : start + 4096], ensure_ascii=False).encode("utf-8")) - 2
                except (UnicodeError, ValueError, RecursionError) as exc:
                    raise LocalStoreRefused("Invalid local row") from exc
                if size > maximum:
                    raise LocalResourceLimit("Local row exceeds its byte limit")
        else:
            if value is not None and type(value) not in (int, float):
                raise LocalStoreRefused("Invalid local row")
            if type(value) is int and not -(2**63) <= value < 2**63:
                raise LocalStoreRefused("Invalid local integer")
            try:
                size += len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"))
            except (ValueError, UnicodeError) as exc:
                raise LocalStoreRefused("Invalid local row") from exc
        if size > maximum:
            raise LocalResourceLimit("Local row exceeds its byte limit")
    return size + 8


def build(
    rows: Iterable[tuple[Any, ...]],
    selection: local_ranking_scope.Selection,
    scope: local_ranking_scope.Scope,
    *,
    temp_root: Path,
    journal_dir: Path,
    generated_at: str,
    power: str,
    center_name: str,
    limits: Limits,
    pace: Callable[[], None] | None = None,
    projection_version: int | None = None,
) -> LocalResult:
    """Build offscreen and expose only a full result; never open the principal database."""
    projection_parameters = {}
    catalogue = getattr(rows, "ship_catalogue", None)
    if catalogue is not None:
        if candidates.received_ship_catalogue(catalogue) is None:
            raise LocalStoreRefused("Invalid local ship catalogue")
        projection_parameters[candidates.FLEET_CATALOGUE_PARAMETER] = catalogue
    if projection_version is not None:
        projection_parameters[repo.CANDIDATE_PROJECTION_PARAMETER] = projection_version
    try:
        repo.candidate_projection_version(projection_parameters)
    except repo.CandidateWriteError as exc:
        raise LocalStoreRefused("Unsupported local projection version") from exc
    sizes = (
        limits.rows,
        limits.row_bytes,
        limits.total_bytes,
        limits.database_bytes,
        limits.page_rows,
        limits.page_input_bytes,
        limits.choices_input_bytes,
    )
    if any(type(value) is not int or value <= 0 for value in sizes):
        raise LocalStoreRefused("Invalid local resource limits")
    if type(limits.free_reserve) is not int or limits.free_reserve < 0:
        raise LocalStoreRefused("Invalid local disk reserve")
    root, journal = temp_root.resolve(), journal_dir.resolve()
    if root == journal or root.is_relative_to(journal) or not root.is_dir():
        raise LocalStoreRefused("Invalid local storage directory")
    if shutil.disk_usage(root).free < limits.database_bytes + limits.free_reserve:
        raise LocalResourceLimit("Insufficient local storage")
    if len(selection.systems) > limits.rows or len(selection.positions) > limits.rows:
        raise LocalResourceLimit("Local selection exceeds its row limit")
    systems = dict(selection.systems)
    positions = dict(selection.positions)
    if set(systems) != set(positions):
        raise LocalStoreRefused("Local positions are incomplete")
    center = local_ranking_scope._position(scope.center)
    radius = scope.radius_ly
    if center is None or type(radius) not in (int, float) or not math.isfinite(radius) or radius < 0:
        raise LocalStoreRefused("Invalid local scope")
    if type(selection.unknown_position) is not int or selection.unknown_position < 0:
        raise LocalStoreRefused("Invalid local coverage")
    for position in positions.values():
        valid = local_ranking_scope._position(position)
        if valid is None or math.dist(center, valid) > radius:
            raise LocalStoreRefused("Position outside local scope")
    directory = tempfile.TemporaryDirectory(prefix="emerit-local-ranking-", dir=root)
    path = Path(directory.name) / "result.sqlite3"
    conn: sqlite3.Connection | None = None
    try:
        # The failed-builder handle may be transferred for exclusive cleanup on another thread.
        # No thread may use this connection concurrently or after the transfer.
        conn = sqlite3.connect(path, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=OFF")  # disposable file, never visible until complete
        page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
        pages = limits.database_bytes // page_size
        if pages <= 0 or int(conn.execute(f"PRAGMA max_page_count={pages}").fetchone()[0]) > pages:
            raise LocalResourceLimit("Local database size limit is too small")
        conn.executescript(_SCHEMA)
        conn.execute("BEGIN IMMEDIATE")
        parameters = json.dumps(
            {
                "scope": "local_partial",
                "radius_ly": scope.radius_ly,
                "unknown_positions": selection.unknown_position,
                **projection_parameters,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        conn.execute(
            "INSERT INTO candidate_runs VALUES (1, ?, ?, 'local_partial', ?, ?, ?)",
            (generated_at, power, center_name, parameters, len(systems)),
        )
        total = max_frame = 0
        seen: set[int] = set()
        for index, values in enumerate(rows, 1):
            if pace is not None and index % 16 == 1:
                pace()
            predicted = _bounded_frame_size(values, limits.row_bytes)
            if index > limits.rows or total + predicted > limits.total_bytes:
                raise LocalResourceLimit("Local result exceeds its limits")
            frame = repo.encoded_candidate_bytes(values)
            evidence = json.loads(values[-1])
            packed = evidence.get("mining_ship_options")
            if isinstance(packed, dict) and not candidates.recorded_ship_options(packed, catalogue):
                raise LocalStoreRefused("Local row belongs to a different ship catalogue")
            if repo.candidate_projection_version(evidence) != projection_version:
                raise LocalStoreRefused("Local row projection differs from its result")
            if len(frame) != predicted:
                raise LocalStoreRefused("Local frame length changed")
            address = values[1]
            total += len(frame)
            max_frame = max(max_frame, len(frame))
            if (
                index > limits.rows
                or values[0] != index
                or type(address) is not int
                or address not in systems
                or address in seen
                or len(frame) - 8 > limits.row_bytes
                or total > limits.total_bytes
            ):
                raise LocalStoreRefused("Local result exceeds its limits or selection")
            seen.add(address)
            conn.execute(
                "INSERT INTO candidates (run_id, rank, system_address, system_name, status, score, controlling_power,"
                " powerplay_state, pp_observed_at, best_commodity, best_sell_price, best_demand, best_station,"
                " best_station_pad, best_price_observed_at, res_level, carrier_status, distance_ly, reasons, checklist,"
                " evidence) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                values,
            )
            conn.execute("INSERT INTO systems VALUES (?, ?, ?, ?)", (address, *positions[address]))
            if index % 32 == 0 and shutil.disk_usage(root).free < limits.free_reserve:
                raise LocalResourceLimit("Insufficient local storage")
        if seen != set(systems):
            raise LocalStoreRefused("Local result is incomplete")
        if pace is not None:
            pace()
        if shutil.disk_usage(root).free < limits.free_reserve:
            raise LocalResourceLimit("Insufficient local storage")
        conn.commit()
        conn.close()
        conn = None
        return LocalResult(directory, path, center, limits, max_frame, total)
    except BaseException as exc:
        pending = _PendingCleanup(conn, directory)
        try:
            pending.close()
        except Exception:
            raise LocalCleanupPending(pending) from exc
        if isinstance(exc, sqlite3.Error) and getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL:
            raise LocalResourceLimit("Local database capacity reached") from exc
        raise
