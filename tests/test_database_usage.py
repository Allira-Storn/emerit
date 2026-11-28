# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic connection and native replacement exclusion; no game or configuration reads."""

from __future__ import annotations

import os
import queue
import sqlite3
import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest

from emerit.storage import db, usage


def _database(path, marker="old"):
    conn = db.connect(path)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("CREATE TABLE marker(value TEXT)")
    conn.execute("INSERT INTO marker VALUES(?)", (marker,))
    conn.execute("COMMIT")
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.close()


@contextmanager
def _external(path, *, readonly):
    source = """
import os, sqlite3, sys, threading
timer=threading.Timer(20,lambda:os._exit(99));timer.daemon=True;timer.start()
path=sys.argv[1]
conn=sqlite3.connect('file:'+path+'?mode=ro',uri=True) if sys.argv[2]=='ro' else sqlite3.connect(path)
conn.execute('SELECT * FROM marker').fetchone()
print(os.getpid(),flush=True)
sys.stdin.readline()
conn.close();timer.cancel()
"""
    child = subprocess.Popen(
        [sys.executable, "-I", "-c", source, str(path), "ro" if readonly else "rw"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    lines = queue.Queue()
    reader = threading.Thread(target=lambda: lines.put(child.stdout.readline()), daemon=True)
    reader.start()
    try:
        assert int(lines.get(timeout=5)) > 0
        yield child
    finally:
        if child.poll() is None:
            child.stdin.write("close\n")
            child.stdin.flush()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.terminate()
                try:
                    child.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=2)
        child.stdin.close()
        child.stdout.close()
        reader.join(timeout=1)


def test_connection_lease_is_held_until_close_and_context_is_not_close(tmp_path):
    path = tmp_path / "synthetic.sqlite"
    conn = db.connect(path)
    with conn:
        conn.execute("SELECT 1").fetchone()
    with pytest.raises(usage.UsageError, match="in use"):
        usage.Lease(path, exclusive=True, timeout=0)
    other = db.connect_readonly(path)
    conn.close()
    with pytest.raises(usage.UsageError):
        usage.Lease(path, exclusive=True, timeout=0)
    other.close()
    with usage.Lease(path, exclusive=True, timeout=0):
        pass
    conn.close()
    assert path.with_name(path.name + ".usage.lock").exists()


def test_open_cursor_is_closed_before_the_connection_releases_its_lease(tmp_path):
    path = tmp_path / "synthetic.sqlite"
    conn = db.connect(path)
    cursor = conn.execute("SELECT 1 UNION ALL SELECT 2")
    assert cursor.fetchone()[0] == 1
    conn.close()
    with usage.Lease(path, exclusive=True, timeout=0):
        if os.name == "nt":
            with usage.NativeGuard(path, delete=True):
                pass
    with pytest.raises(sqlite3.ProgrammingError):
        cursor.fetchone()
    conn.close()


def test_failed_close_from_the_wrong_thread_keeps_the_lease(tmp_path):
    path = tmp_path / "synthetic.sqlite"
    conn = db.connect(path)
    failures = []

    def wrong():
        try:
            conn.close()
        except sqlite3.ProgrammingError:
            failures.append(True)

    child = threading.Thread(target=wrong)
    child.start()
    child.join(timeout=5)
    assert not child.is_alive() and failures == [True]
    with pytest.raises(usage.UsageError):
        usage.Lease(path, exclusive=True, timeout=0)
    conn.close()
    with usage.Lease(path, exclusive=True, timeout=0):
        pass


def test_exclusive_token_only_opens_its_exact_database(tmp_path):
    path = tmp_path / "synthetic.sqlite"
    conn = db.connect(path)
    conn.close()
    with usage.Lease(path, exclusive=True, timeout=0) as token:
        controlled = db.connect_readonly(path, _lease=token)
        controlled.close()
        with pytest.raises(usage.UsageError, match="Invalid"):
            db.connect(tmp_path / "other.sqlite", _lease=token)
    with pytest.raises(usage.UsageError, match="Invalid"):
        db.connect_readonly(path, _lease=token)


def test_failed_pragma_closes_the_connection_before_releasing_its_lease(tmp_path, monkeypatch):
    path = tmp_path / "synthetic.sqlite"
    real = db._Connection.execute

    def broken(conn, sql, *args, **kwargs):
        if sql == "PRAGMA foreign_keys=ON":
            raise sqlite3.OperationalError("SYNTHETIC_PRAGMA_FAILURE")
        return real(conn, sql, *args, **kwargs)

    monkeypatch.setattr(db._Connection, "execute", broken)
    with pytest.raises(sqlite3.OperationalError, match="SYNTHETIC_PRAGMA_FAILURE"):
        db.connect(path)
    with usage.Lease(path, exclusive=True, timeout=0):
        if os.name == "nt":
            with usage.NativeGuard(path, delete=True):
                pass


def test_closed_custom_cursor_does_not_prevent_idempotent_connection_close(tmp_path):
    path = tmp_path / "synthetic.sqlite"
    conn = db.connect(path)
    cursor = conn.cursor(factory=sqlite3.Cursor)
    cursor.execute("SELECT 1")
    cursor.close()
    conn.close()
    conn.close()
    with usage.Lease(path, exclusive=True, timeout=0):
        pass


def test_hardlinked_database_is_refused_without_touching_either_name(tmp_path):
    path, alias = tmp_path / "synthetic.sqlite", tmp_path / "alias.sqlite"
    _database(path)
    os.link(path, alias)
    before = path.read_bytes()
    with pytest.raises(usage.UsageError, match="single regular"):
        db.connect_readonly(alias)
    assert path.read_bytes() == alias.read_bytes() == before


@pytest.mark.skipif(os.name != "nt", reason="Win32 non-cooperative exclusion")
@pytest.mark.parametrize("readonly", [False, True])
def test_native_guards_refuse_external_sqlite_clients_without_heartbeat(tmp_path, readonly):
    path = tmp_path / "synthetic.sqlite"
    _database(path)
    with _external(path, readonly=readonly):
        if readonly:
            with usage.NativeGuard(path):
                with pytest.raises(usage.UsageError):
                    usage.NativeGuard(path, delete=True)
        else:
            with pytest.raises(usage.UsageError):
                usage.NativeGuard(path)


@pytest.mark.skipif(os.name != "nt", reason="Native Windows rename receipt")
def test_native_exchange_excludes_writes_until_its_irreversible_receipt(tmp_path):
    path, stage = tmp_path / "synthetic.sqlite", tmp_path / "stage.sqlite"
    _database(path, "old")
    _database(stage, "new")
    receipts = []

    def received():
        with pytest.raises(sqlite3.OperationalError):
            sqlite3.connect(f"file:{path}?mode=rw", uri=True)
        receipts.append(True)

    with usage.NativeGuard(path) as frozen:
        usage.install(stage, path, frozen=frozen, received=received)
    assert receipts == [True] and not stage.exists()
    conn = db.connect_readonly(path)
    assert conn.execute("SELECT value FROM marker").fetchone()[0] == "new"
    conn.close()


def test_absent_install_never_overwrites_a_concurrently_created_target(tmp_path):
    path, stage = tmp_path / "synthetic.sqlite", tmp_path / "stage.sqlite"
    _database(stage, "new")
    _database(path, "concurrent")
    received = []
    with pytest.raises((usage.UsageError, FileExistsError)):
        usage.install(stage, path, frozen=None, received=lambda: received.append(True))
    assert received == [] and stage.exists()
    conn = db.connect_readonly(path)
    assert conn.execute("SELECT value FROM marker").fetchone()[0] == "concurrent"
    conn.close()


def test_shared_connection_lease_is_respected_by_another_process(tmp_path):
    path = tmp_path / "synthetic.sqlite"
    _database(path)
    module = Path(usage.__file__).resolve()
    source = """
import importlib.util,sys,threading,os
timer=threading.Timer(20,lambda:os._exit(99));timer.daemon=True;timer.start()
spec=importlib.util.spec_from_file_location('owned_usage',sys.argv[1])
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
with module.Lease(__import__('pathlib').Path(sys.argv[2])):
    print(os.getpid(),flush=True)
    sys.stdin.readline()
timer.cancel()
"""
    child = subprocess.Popen(
        [sys.executable, "-I", "-c", source, str(module), str(path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    lines = queue.Queue()
    reader = threading.Thread(target=lambda: lines.put(child.stdout.readline()), daemon=True)
    reader.start()
    try:
        assert int(lines.get(timeout=5)) > 0
        normal = db.connect_readonly(path)
        normal.close()
        with pytest.raises(usage.UsageError, match="in use"):
            usage.Lease(path, exclusive=True, timeout=0)
    finally:
        if child.poll() is None:
            child.stdin.write("close\n")
            child.stdin.flush()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.terminate()
                child.wait(timeout=2)
        child.stdin.close()
        child.stdout.close()
        reader.join(timeout=1)
    assert child.returncode == 0
    with usage.Lease(path, exclusive=True, timeout=0):
        pass
