# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Observe journal names without confusing missing, partial and completed scans."""

from __future__ import annotations

import builtins
import io
import os
import socket
import sqlite3
import stat
import threading
from collections.abc import Callable, Iterable, Iterator
from dataclasses import replace
from datetime import UTC, datetime
from itertools import repeat
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from emerit.app import engine as engine_module
from emerit.app.engine import JOURNAL_FILE_COUNT_ENTRY_LIMIT, AppEngine
from emerit.config import Settings
from emerit.journal import identity
from emerit.journal.tailer import JournalTailer
from emerit.net import HttpClient
from emerit.storage import db

NOW = datetime(2026, 10, 23, 12, tzinfo=UTC)
UNSET = object()


@pytest.fixture
def engine(settings: Settings) -> AppEngine:
    return AppEngine(
        replace(settings, offline_mode=True, jobs_enabled=False, update_check=False),
        enable_journal=False,
        enable_eddn=False,
        clock=lambda: NOW,
    )


class Entry:
    """A directory name with observable, no-follow metadata access."""

    def __init__(
        self,
        name: str = "Journal.1.log",
        *,
        mode: int = stat.S_IFREG,
        attributes: int = 0,
        after_stat: Callable[[], None] | None = None,
    ) -> None:
        self.name = name
        self.metadata: Any = SimpleNamespace(st_mode=mode, st_file_attributes=attributes)
        self.after_stat = after_stat
        self.stat_calls = 0

    def stat(self, *, follow_symlinks: bool = True) -> Any:
        assert follow_symlinks is False
        self.stat_calls += 1
        if self.after_stat is not None:
            self.after_stat()
        return self.metadata


class Scan(Iterator[Entry]):
    """Inject failures or context changes at filesystem return boundaries."""

    def __init__(
        self,
        entries: Iterable[Entry],
        *,
        on_entry: Callable[[], None] | None = None,
        on_eof: Callable[[], None] | None = None,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        self.entries = iter(entries)
        self.on_entry = on_entry
        self.on_eof = on_eof
        self.on_close = on_close
        self.next_calls = self.entries_seen = self.close_calls = 0

    def __next__(self) -> Entry:
        self.next_calls += 1
        try:
            entry = next(self.entries)
        except StopIteration:
            if self.on_eof is not None:
                self.on_eof()
            raise
        self.entries_seen += 1
        if self.on_entry is not None:
            self.on_entry()
        return entry

    def close(self) -> None:
        self.close_calls += 1
        if self.on_close is not None:
            self.on_close()


def install_scan(
    monkeypatch: pytest.MonkeyPatch, scan: Scan, *, on_open: Callable[[], None] | None = None
) -> list[Path]:
    calls: list[Path] = []

    def open_scan(path: Path) -> Scan:
        calls.append(path)
        if on_open is not None:
            on_open()
        return scan

    monkeypatch.setattr(engine_module.os, "scandir", open_scan)
    return calls


def read_count(
    engine: AppEngine,
    monkeypatch: pytest.MonkeyPatch,
    *,
    expected_path: Any = UNSET,
    cancelled: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Guard forbidden resource entry points after synthetic construction/setup."""
    attempts: list[str] = []

    def forbidden(*_args: Any, **_kwargs: Any) -> None:
        attempts.append("unexpected resource access")
        raise RuntimeError("SYNTHETIC_FORBIDDEN_RESOURCE")

    if expected_path is UNSET:
        expected_path = str(engine.settings.journal_dir)
    with monkeypatch.context() as guard:
        for owner, names in (
            (engine, ("_read", "commander_name", "clock")),
            (db, ("connect", "connect_readonly")),
            (sqlite3, ("connect",)),
            (identity, ("commander_name",)),
            (JournalTailer, ("__init__", "_read_file", "discover")),
            (HttpClient, ("request",)),
            (socket, ("socket", "create_connection")),
            (builtins, ("open",)),
            (io, ("open",)),
            (os, ("open",)),
            (
                Path,
                ("open", "read_bytes", "read_text", "stat", "iterdir", "glob", "rglob", "exists", "is_file", "resolve"),
            ),
        ):
            for name in names:
                guard.setattr(owner, name, forbidden)
        result = engine.journal_file_count(expected_path=expected_path, cancelled=cancelled or (lambda: False))
    assert attempts == []
    return result


def expected(engine: AppEngine, status: str, count: int | None = None) -> dict[str, Any]:
    return {"path": str(engine.settings.journal_dir), "status": status, "count": count}


@pytest.mark.parametrize("count", [0, 1, 2])
def test_real_regular_files_count_without_content_access(
    engine: AppEngine, monkeypatch: pytest.MonkeyPatch, count: int
) -> None:
    root = engine.settings.journal_dir
    for index in range(count):
        (root / f"Journal.{index}.log").write_bytes(b"not journal content")
    (root / "Market.json").write_bytes(b"not auxiliary content")
    subdirectory = root / "Journal.directory.log"
    subdirectory.mkdir()
    (subdirectory / "Journal.nested.log").write_bytes(b"not scanned")
    original = os.scandir
    calls: list[Path] = []

    def observe(path: Path) -> Any:
        calls.append(path)
        return original(path)

    with monkeypatch.context() as scan_patch:
        scan_patch.setattr(engine_module.os, "scandir", observe)
        result = read_count(engine, monkeypatch)
    assert result == expected(engine, "received", count)
    assert type(result["count"]) is int
    assert calls == [root]


@pytest.mark.parametrize(
    ("name", "count"),
    [
        ("Journal.1.log", 1),
        ("Journal..log", 1),
        ("journal.1.LOG", int(os.name == "nt")),
        ("Journal.1.LOG", int(os.name == "nt")),
        ("Journal.log", 0),
        ("Journalx.log", 0),
        ("Journal.1.log.bak", 0),
        ("Market.json", 0),
        (".Journal.1.log", 0),
    ],
)
def test_exact_name_pattern_uses_native_case_without_statting_other_names(
    engine: AppEngine, monkeypatch: pytest.MonkeyPatch, name: str, count: int
) -> None:
    entry = Entry(name)
    scan = Scan([entry])
    calls = install_scan(monkeypatch, scan)
    assert read_count(engine, monkeypatch) == expected(engine, "received", count)
    assert calls == [engine.settings.journal_dir]
    assert entry.stat_calls == count
    assert scan.next_calls == 2 and scan.close_calls == 1


@pytest.mark.parametrize("kind", ["missing", "not-directory"])
def test_root_absence_and_non_directory_are_not_a_received_zero(
    engine: AppEngine, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    root = engine.settings.journal_dir
    root.rmdir()
    if kind == "not-directory":
        root.write_bytes(b"not a folder")
    assert read_count(engine, monkeypatch) == expected(engine, "missing" if kind == "missing" else "unavailable")


@pytest.mark.parametrize(
    ("mode", "attributes"),
    [
        (stat.S_IFDIR, 0),
        (stat.S_IFLNK, 0),
        (stat.S_IFIFO, 0),
        (stat.S_IFSOCK, 0),
        (stat.S_IFCHR, 0),
        (stat.S_IFBLK, 0),
        (stat.S_IFREG, None),
    ],
    ids=["directory", "symlink", "fifo", "socket", "character-device", "block-device", "regular-reparse"],
)
def test_links_specials_and_reparse_entries_are_excluded_from_the_same_nofollow_stat(
    engine: AppEngine, monkeypatch: pytest.MonkeyPatch, mode: int, attributes: int | None
) -> None:
    if attributes is None:
        attributes = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", None)
        if attributes is None:
            pytest.skip("The Windows reparse-point flag is unavailable on this interpreter")
    entry = Entry(mode=mode, attributes=attributes)
    scan = Scan([entry])
    install_scan(monkeypatch, scan)
    assert read_count(engine, monkeypatch) == expected(engine, "received", 0)
    assert entry.stat_calls == 1 and scan.close_calls == 1


def test_posix_metadata_without_windows_attributes_is_regular(
    engine: AppEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = Entry()
    entry.metadata = SimpleNamespace(st_mode=stat.S_IFREG)
    scan = Scan([entry])
    install_scan(monkeypatch, scan)
    assert read_count(engine, monkeypatch) == expected(engine, "received", 1)
    assert entry.stat_calls == scan.close_calls == 1


def test_regular_posix_entries_do_not_require_the_windows_reparse_constant(
    engine: AppEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", raising=False)
    without_flags, zero_flags = Entry("Journal.posix.log"), Entry("Journal.zero.log")
    without_flags.metadata = SimpleNamespace(st_mode=stat.S_IFREG)
    scan = Scan([without_flags, zero_flags])
    install_scan(monkeypatch, scan)
    assert read_count(engine, monkeypatch) == expected(engine, "received", 2)
    assert without_flags.stat_calls == zero_flags.stat_calls == scan.close_calls == 1


def test_nonzero_file_attributes_without_a_known_reparse_mask_are_unavailable(
    engine: AppEngine, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.delattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", raising=False)
    first, unknown_flags = Entry(), Entry("Journal.unknown.log", attributes=1)
    scan = Scan([first, unknown_flags])
    install_scan(monkeypatch, scan)
    assert read_count(engine, monkeypatch) == expected(engine, "unavailable")
    assert first.stat_calls == unknown_flags.stat_calls == scan.close_calls == 1
    assert caplog.records == []


def test_hardlinks_are_counted_by_matching_name_not_unique_inode(
    engine: AppEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = Entry("Journal.first.log"), Entry("Journal.second.log")
    first.metadata = second.metadata = SimpleNamespace(st_mode=stat.S_IFREG, st_ino=17, st_dev=42)
    scan = Scan([first, second])
    install_scan(monkeypatch, scan)
    assert read_count(engine, monkeypatch) == expected(engine, "received", 2)
    assert first.stat_calls == second.stat_calls == scan.close_calls == 1


@pytest.mark.parametrize(
    "metadata",
    [
        None,
        SimpleNamespace(),
        SimpleNamespace(st_mode=True),
        SimpleNamespace(st_mode=float(stat.S_IFREG)),
        SimpleNamespace(st_mode=str(stat.S_IFREG)),
        SimpleNamespace(st_mode=-1),
        SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=True),
        SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=-1),
        SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes="0"),
    ],
    ids=[
        "none",
        "no-mode",
        "bool-mode",
        "float-mode",
        "text-mode",
        "negative-mode",
        "bool-flags",
        "negative-flags",
        "text-flags",
    ],
)
def test_malformed_metadata_discards_an_already_counted_entry(
    engine: AppEngine, monkeypatch: pytest.MonkeyPatch, metadata: Any
) -> None:
    first, broken = Entry(), Entry("Journal.broken.log")
    broken.metadata = metadata
    scan = Scan([first, broken])
    install_scan(monkeypatch, scan)
    assert read_count(engine, monkeypatch) == expected(engine, "unavailable")
    assert first.stat_calls == broken.stat_calls == scan.close_calls == 1


@pytest.mark.parametrize("phase", ["open", "next", "stat", "close"])
@pytest.mark.parametrize("error", [FileNotFoundError, PermissionError, OSError, RuntimeError])
def test_filesystem_failures_have_no_partial_count_private_detail_or_log(
    engine: AppEngine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    phase: str,
    error: type[Exception],
) -> None:
    def fail() -> None:
        raise error("SYNTHETIC_PRIVATE_FAILURE")

    first, second = Entry(), Entry("Journal.second.log")
    if phase == "stat":
        second.after_stat = fail

    def entries() -> Iterator[Entry]:
        yield first
        if phase == "next":
            fail()
        yield second

    scan = Scan(entries(), on_close=fail if phase == "close" else None)
    calls = install_scan(monkeypatch, scan, on_open=fail if phase == "open" else None)
    status = "missing" if phase == "open" and error is FileNotFoundError else "unavailable"
    assert read_count(engine, monkeypatch) == expected(engine, status)
    assert calls == [engine.settings.journal_dir]
    assert scan.close_calls == (0 if phase == "open" else 1)
    if phase != "open":
        assert first.stat_calls == 1
    assert caplog.records == []


@pytest.mark.parametrize("state", ["cancelled", "stopped"])
def test_preexisting_cancellation_or_engine_stop_never_opens_a_scan(
    engine: AppEngine, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    event = threading.Event()
    if state == "cancelled":
        event.set()
    else:
        engine.stop_event.set()
    scan = Scan([Entry()])
    calls = install_scan(monkeypatch, scan)
    assert read_count(engine, monkeypatch, cancelled=event.is_set) == expected(engine, "interrupted")
    assert calls == [] and scan.next_calls == scan.close_calls == 0


@pytest.mark.parametrize("path_kind", ["different", "path-object", "none", "bool"])
def test_expected_path_is_only_a_strict_guard_and_never_selects_another_root(
    engine: AppEngine, monkeypatch: pytest.MonkeyPatch, path_kind: str
) -> None:
    path = engine.settings.journal_dir
    supplied = {
        "different": str(path / "another"),
        "path-object": path,
        "none": None,
        "bool": True,
    }[path_kind]
    scan = Scan([Entry()])
    calls = install_scan(monkeypatch, scan)
    assert read_count(engine, monkeypatch, expected_path=supplied) == expected(engine, "interrupted")
    assert calls == [] and scan.next_calls == scan.close_calls == 0


@pytest.mark.parametrize("phase", ["open", "next", "match", "stat", "eof", "close"])
@pytest.mark.parametrize("cause", ["cancelled", "stopped", "path-changed"])
def test_context_is_checked_around_calls_and_after_eof_and_close(
    engine: AppEngine, monkeypatch: pytest.MonkeyPatch, phase: str, cause: str
) -> None:
    original_path = engine.settings.journal_dir
    replacement = replace(engine.settings, journal_dir=original_path / "changed")
    event = threading.Event()

    def interrupt() -> None:
        if cause == "cancelled":
            event.set()
        elif cause == "stopped":
            engine.stop_event.set()
        else:
            engine.settings = replacement

    entry = Entry(after_stat=interrupt if phase == "stat" else None)
    scan = Scan(
        [entry],
        on_entry=interrupt if phase == "next" else None,
        on_eof=interrupt if phase == "eof" else None,
        on_close=interrupt if phase == "close" else None,
    )
    calls = install_scan(monkeypatch, scan, on_open=interrupt if phase == "open" else None)
    if phase == "match":
        original_match = Path.match

        def match(path: Path, pattern: str) -> bool:
            result = original_match(path, pattern)
            interrupt()
            return result

        monkeypatch.setattr(Path, "match", match)
    result = read_count(engine, monkeypatch, expected_path=str(original_path), cancelled=event.is_set)
    assert result == {"path": str(original_path), "status": "interrupted", "count": None}
    assert calls == [original_path] and scan.close_calls == 1
    assert scan.next_calls == {"open": 0, "next": 1, "match": 1, "stat": 1, "eof": 2, "close": 2}[phase]
    assert entry.stat_calls == (1 if phase in {"stat", "eof", "close"} else 0)


@pytest.mark.parametrize(
    ("total", "matching", "status", "count"),
    [
        (100_000, False, "received", 0),
        (100_001, False, "interrupted", None),
        (100_000, True, "received", 100_000),
        (100_001, True, "interrupted", None),
    ],
)
def test_budget_counts_all_entries_and_needs_eof_after_exactly_one_hundred_thousand(
    engine: AppEngine,
    monkeypatch: pytest.MonkeyPatch,
    total: int,
    matching: bool,
    status: str,
    count: int | None,
) -> None:
    assert JOURNAL_FILE_COUNT_ENTRY_LIMIT == 100_000
    entry = Entry("Journal.1.log" if matching else "Market.json")
    scan = Scan(repeat(entry, total))
    calls = install_scan(monkeypatch, scan)
    assert read_count(engine, monkeypatch) == expected(engine, status, count)
    assert calls == [engine.settings.journal_dir]
    assert scan.entries_seen == total and scan.next_calls == 100_001 and scan.close_calls == 1
    assert entry.stat_calls == (100_000 if matching else 0)


def test_disappearing_metadata_property_is_not_a_missing_root(
    engine: AppEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    class BrokenMetadata:
        @property
        def st_mode(self) -> int:
            raise FileNotFoundError("SYNTHETIC_DISAPPEARING_METADATA")

    entry = Entry()
    entry.metadata = BrokenMetadata()
    scan = Scan([entry])
    install_scan(monkeypatch, scan)
    assert read_count(engine, monkeypatch) == expected(engine, "unavailable")
    assert entry.stat_calls == scan.close_calls == 1


def test_final_cancellation_takes_priority_over_a_close_failure(
    engine: AppEngine, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    event = threading.Event()

    def fail_close() -> None:
        event.set()
        raise PermissionError("SYNTHETIC_PRIVATE_CLOSE_FAILURE")

    scan = Scan([Entry()], on_close=fail_close)
    install_scan(monkeypatch, scan)
    assert read_count(engine, monkeypatch, cancelled=event.is_set) == expected(engine, "interrupted")
    assert scan.close_calls == 1 and caplog.records == []


def test_path_restored_during_close_does_not_revive_an_invalidated_observation(
    engine: AppEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = engine.settings

    def change() -> None:
        engine.settings = replace(original, journal_dir=original.journal_dir / "other")

    def restore() -> None:
        engine.settings = original

    scan = Scan([Entry()], on_eof=change, on_close=restore)
    install_scan(monkeypatch, scan)
    assert read_count(engine, monkeypatch) == expected(engine, "interrupted")
    assert engine.settings is original and scan.close_calls == 1


def test_replacing_an_event_does_not_uncancel_its_captured_predicate(
    engine: AppEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    event = threading.Event()
    original_event = event
    cancelled = event.is_set

    def replace_event() -> None:
        nonlocal event
        event.set()
        event = threading.Event()

    entry = Entry(after_stat=replace_event)
    scan = Scan([entry, Entry("Journal.later.log")])
    install_scan(monkeypatch, scan)
    assert read_count(engine, monkeypatch, cancelled=cancelled) == expected(engine, "interrupted")
    assert original_event.is_set() and not event.is_set()
    assert entry.stat_calls == scan.next_calls == scan.close_calls == 1


def test_failed_cancellation_predicate_is_unavailable_without_resource_access_or_log(
    engine: AppEngine, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def fail() -> bool:
        raise RuntimeError("SYNTHETIC_PRIVATE_CANCEL_FAILURE")

    scan = Scan([Entry()])
    calls = install_scan(monkeypatch, scan)
    assert read_count(engine, monkeypatch, cancelled=fail) == expected(engine, "unavailable")
    assert calls == [] and scan.close_calls == 0 and caplog.records == []
