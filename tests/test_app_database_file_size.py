# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""The local main-file measurement uses one stat and no other resource access."""

from __future__ import annotations

import builtins
import io
import socket
import sqlite3
import stat
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from emerit.app.engine import AppEngine
from emerit.config import Settings
from emerit.journal import identity
from emerit.journal.tailer import JournalTailer
from emerit.net import HttpClient
from emerit.storage import db

NOW = datetime(2026, 10, 23, 12, tzinfo=UTC)


@pytest.fixture
def engine(settings: Settings) -> AppEngine:
    return AppEngine(
        replace(settings, offline_mode=True, jobs_enabled=False, update_check=False),
        enable_journal=False,
        enable_eddn=False,
        clock=lambda: NOW,
    )


def read_size(engine: AppEngine, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Guard actual resource entry points only after the synthetic constructor."""
    attempts: list[str] = []

    def forbidden(*_args: Any, **_kwargs: Any) -> None:
        attempts.append("unexpected resource access")
        raise RuntimeError("SYNTHETIC_FORBIDDEN_RESOURCE")

    with monkeypatch.context() as guard:
        for owner, names in (
            (engine, ("_read", "commander_name", "clock")),
            (db, ("connect", "connect_readonly")),
            (sqlite3, ("connect",)),
            (identity, ("commander_name",)),
            (JournalTailer, ("__init__", "_read_file")),
            (HttpClient, ("request",)),
            (socket, ("socket", "create_connection")),
            (builtins, ("open",)),
            (io, ("open",)),
            (Path, ("open", "iterdir", "glob", "rglob", "exists", "is_file", "resolve")),
        ):
            for name in names:
                guard.setattr(owner, name, forbidden)
        result = engine.database_file_size()
    assert attempts == []
    return result


@pytest.mark.parametrize("size", [0, 1, 2, 1_000_003])
def test_regular_main_file_has_its_exact_size_from_one_stat(
    engine: AppEngine, monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    path = engine.settings.db_path
    path.parent.mkdir(parents=True)
    with path.open("wb") as handle:
        handle.truncate(size)
    path.with_name(path.name + "-wal").write_bytes(b"W" * 4096)
    path.with_name(path.name + "-shm").write_bytes(b"S" * 128)
    archive = path.parent / "archives"
    archive.mkdir()
    (archive / "unrelated.bin").write_bytes(b"A" * 256)
    original = Path.stat
    calls: list[Path] = []

    def observed(candidate: Path, *args: Any, **kwargs: Any) -> Any:
        calls.append(candidate)
        return original(candidate, *args, **kwargs)

    with monkeypatch.context() as stat_patch:
        stat_patch.setattr(Path, "stat", observed)
        result = read_size(engine, monkeypatch)
    assert result == {"path": str(path), "status": "received", "size_bytes": size}
    assert calls == [path]


@pytest.mark.parametrize("kind", ["missing", "directory"])
def test_missing_file_and_directory_are_distinct_from_zero(
    engine: AppEngine, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    path = engine.settings.db_path
    path.parent.mkdir(parents=True)
    if kind == "directory":
        path.mkdir()
    original = Path.stat
    calls: list[Path] = []

    def observed(candidate: Path, *args: Any, **kwargs: Any) -> Any:
        calls.append(candidate)
        return original(candidate, *args, **kwargs)

    with monkeypatch.context() as stat_patch:
        stat_patch.setattr(Path, "stat", observed)
        result = read_size(engine, monkeypatch)
    assert result == {
        "path": str(path),
        "status": "missing" if kind == "missing" else "unavailable",
        "size_bytes": None,
    }
    assert calls == [path]


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (FileNotFoundError, "missing"),
        (PermissionError, "unavailable"),
        (OSError, "unavailable"),
        (RuntimeError, "unavailable"),
        (ValueError, "unavailable"),
    ],
)
def test_stat_failures_do_not_expose_exception_details_or_log(
    engine: AppEngine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: type[Exception],
    status: str,
) -> None:
    calls: list[Path] = []

    def fail(candidate: Path) -> None:
        calls.append(candidate)
        raise error("SYNTHETIC_PRIVATE_EXCEPTION")

    with monkeypatch.context() as stat_patch:
        stat_patch.setattr(Path, "stat", fail)
        result = read_size(engine, monkeypatch)
    assert result == {
        "path": str(engine.settings.db_path),
        "status": status,
        "size_bytes": None,
    }
    assert calls == [engine.settings.db_path]
    assert caplog.records == []


@pytest.mark.parametrize(
    "source",
    [
        None,
        SimpleNamespace(),
        SimpleNamespace(st_mode=stat.S_IFREG),
        SimpleNamespace(st_mode=None, st_size=1),
        SimpleNamespace(st_mode=True, st_size=1),
        SimpleNamespace(st_mode=float(stat.S_IFREG), st_size=1),
        SimpleNamespace(st_mode=str(stat.S_IFREG), st_size=1),
        SimpleNamespace(st_mode=stat.S_IFDIR, st_size=1),
        SimpleNamespace(st_mode=stat.S_IFIFO, st_size=1),
        SimpleNamespace(st_mode=stat.S_IFREG, st_size=True),
        SimpleNamespace(st_mode=stat.S_IFREG, st_size=-1),
        SimpleNamespace(st_mode=stat.S_IFREG, st_size=1.0),
        SimpleNamespace(st_mode=stat.S_IFREG, st_size="1"),
        SimpleNamespace(st_mode=stat.S_IFREG, st_size=None),
    ],
    ids=[
        "no-result",
        "no-fields",
        "no-size",
        "no-mode",
        "bool-mode",
        "float-mode",
        "text-mode",
        "directory-mode",
        "fifo-mode",
        "bool-size",
        "negative-size",
        "float-size",
        "text-size",
        "none-size",
    ],
)
def test_invalid_metadata_is_unavailable_without_another_stat(
    engine: AppEngine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    source: Any,
) -> None:
    calls: list[Path] = []

    def observed(candidate: Path) -> Any:
        calls.append(candidate)
        return source

    with monkeypatch.context() as stat_patch:
        stat_patch.setattr(Path, "stat", observed)
        result = read_size(engine, monkeypatch)
    assert result == {
        "path": str(engine.settings.db_path),
        "status": "unavailable",
        "size_bytes": None,
    }
    assert calls == [engine.settings.db_path]
    assert caplog.records == []


def test_missing_metadata_attribute_is_not_a_missing_file(
    engine: AppEngine, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class BrokenMetadata:
        @property
        def st_mode(self) -> int:
            raise FileNotFoundError("SYNTHETIC_PRIVATE_METADATA_FAILURE")

    calls: list[Path] = []

    def observed(candidate: Path) -> Any:
        calls.append(candidate)
        return BrokenMetadata()

    with monkeypatch.context() as stat_patch:
        stat_patch.setattr(Path, "stat", observed)
        result = read_size(engine, monkeypatch)
    assert result == {
        "path": str(engine.settings.db_path),
        "status": "unavailable",
        "size_bytes": None,
    }
    assert calls == [engine.settings.db_path]
    assert caplog.records == []


def test_large_integer_metadata_keeps_precision(engine: AppEngine, monkeypatch: pytest.MonkeyPatch) -> None:
    size = 2**63 + 17
    calls: list[Path] = []

    def observed(candidate: Path) -> Any:
        calls.append(candidate)
        return SimpleNamespace(st_mode=stat.S_IFREG, st_size=size)

    with monkeypatch.context() as stat_patch:
        stat_patch.setattr(Path, "stat", observed)
        result = read_size(engine, monkeypatch)
    assert result == {
        "path": str(engine.settings.db_path),
        "status": "received",
        "size_bytes": size,
    }
    assert calls == [engine.settings.db_path]


def test_reported_path_is_captured_before_the_stat(engine: AppEngine, monkeypatch: pytest.MonkeyPatch) -> None:
    original_path = engine.settings.db_path
    replacement = replace(engine.settings, data_dir=original_path.parent / "replacement")
    calls: list[Path] = []

    def observed(candidate: Path) -> Any:
        calls.append(candidate)
        engine.settings = replacement
        return SimpleNamespace(st_mode=stat.S_IFREG, st_size=2)

    with monkeypatch.context() as stat_patch:
        stat_patch.setattr(Path, "stat", observed)
        first = read_size(engine, monkeypatch)
        first_calls = list(calls)
        calls.clear()
        second = read_size(engine, monkeypatch)
    assert first == {
        "path": str(original_path),
        "status": "received",
        "size_bytes": 2,
    }
    assert first_calls == [original_path]
    assert second == {
        "path": str(replacement.db_path),
        "status": "received",
        "size_bytes": 2,
    }
    assert calls == [replacement.db_path]
