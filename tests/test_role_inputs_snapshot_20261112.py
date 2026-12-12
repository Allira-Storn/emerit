# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Job role reads preserve a whole snapshot and their caller's transaction."""

import sqlite3
from dataclasses import replace
from threading import Event, Thread

import pytest

from emerit import ship_role_reader
from emerit.app import engine as engine_module
from emerit.app.engine import AppEngine, RoleContextChanged
from emerit.storage import db, repo, usage
from tests.test_fleet_context_snapshot_20261112 import _commit, _seed
from tests.test_ship_roles_engine import NOW
from tests.test_ship_roles_engine import owner as owner


@pytest.mark.parametrize("commits", [0, 1, 2])
def test_unrelated_commits_admit_a_current_whole_snapshot(owner, monkeypatch, commits):
    engine, settings, _requests = owner
    _seed(engine, settings)
    original = ship_role_reader.read_document
    calls, clocks, trace = [], [], []

    def document(connection):
        assert connection.in_transaction
        result = original(connection)
        calls.append(connection)
        if len(calls) <= commits:
            foreign = db.connect(settings.db_path)
            try:
                foreign.execute("BEGIN IMMEDIATE")
                repo.set_meta(foreign, "synthetic:noise", str(len(calls)))
                foreign.execute("COMMIT")
            finally:
                foreign.close()
        return result

    monkeypatch.setattr(ship_role_reader, "read_document", document)
    monkeypatch.setattr(engine, "clock", lambda: clocks.append(True) or NOW)
    connection = engine._read()
    connection.set_trace_callback(trace.append)
    try:
        snapshot, legacy, version = engine._read_role_inputs(connection)
        assert snapshot.document.status == "valid" and legacy[1] is None
        assert not connection.in_transaction and type(version) is int
        assert set(map(id, calls)) == {id(connection)}
        assert clocks == [True]
        assert trace.count("SAVEPOINT role_inputs") == len(calls)
        assert trace.count("RELEASE role_inputs") == len(calls)
        assert connection.execute("PRAGMA data_version").fetchone()[0] == version
    finally:
        connection.close()


def _repeat_fleet_input(connection):
    # A real A -> B -> A moves the fleet revision without changing the final book.
    before = repo.get_meta(connection, repo.MINING_CAPACITY_META_KEY)
    repo.set_meta(connection, repo.MINING_CAPACITY_META_KEY, "101")
    if before is None:
        connection.execute("DELETE FROM meta WHERE key=?", (repo.MINING_CAPACITY_META_KEY,))
    else:
        repo.set_meta(connection, repo.MINING_CAPACITY_META_KEY, before)


def test_role_receipt_refuses_relevant_commit_during_second_snapshot(owner, monkeypatch):
    engine, settings, requests = owner
    _seed(engine, settings)
    requests.clear()
    original = ship_role_reader.read_document
    calls = []

    def document(connection):
        result = original(connection)
        calls.append(True)
        if len(calls) == 1:
            other = db.connect(settings.db_path)
            try:
                with db.write_transaction(other):
                    _repeat_fleet_input(other)
            finally:
                other.close()
        elif len(calls) == 2:
            _commit(settings, "legacy")
        return result

    monkeypatch.setattr(ship_role_reader, "read_document", document)
    with pytest.raises(ship_role_reader.RoleReadFailure, match="role_source_changed"):
        engine._job_role_context()
    assert engine.role_snapshot() is None
    assert any(request[0] == "role_context" for request in requests)


def test_repeated_unrelated_commits_do_not_prevent_a_role_receipt(owner, monkeypatch):
    engine, settings, requests = owner
    _seed(engine, settings)
    requests.clear()
    original = ship_role_reader.read_document
    calls = []

    def document(connection):
        result = original(connection)
        calls.append(True)
        if len(calls) <= 3:
            foreign = db.connect(settings.db_path)
            try:
                foreign.execute("BEGIN IMMEDIATE")
                repo.set_meta(foreign, "synthetic:noise", str(len(calls)))
                foreign.execute("COMMIT")
            finally:
                foreign.close()
        return result

    monkeypatch.setattr(ship_role_reader, "read_document", document)
    engine._job_role_context()
    assert len(calls) == 1 and engine.role_snapshot() is not None


def test_change_during_third_snapshot_is_included_by_the_reserved_read(owner, monkeypatch):
    engine, settings, requests = owner
    _seed(engine, settings)
    requests.clear()
    original = ship_role_reader.read_document
    elapsed = [1000.0]
    calls = []
    monkeypatch.setattr(engine_module.time, "monotonic", lambda: elapsed[0])

    def document(connection):
        result = original(connection)
        calls.append(True)
        if len(calls) < 3:
            foreign = db.connect(settings.db_path)
            try:
                foreign.execute("BEGIN IMMEDIATE")
                _repeat_fleet_input(foreign)
                foreign.execute("COMMIT")
            finally:
                foreign.close()
        elif len(calls) == 3:
            _commit(settings, "legacy")
        return result

    monkeypatch.setattr(ship_role_reader, "read_document", document)
    engine._job_role_context()
    assert engine.role_snapshot() is not None and engine._role_legacy_profile[1] == 55


def test_waiting_writer_resumes_after_role_receipt(owner, monkeypatch):
    engine, settings, _requests = owner
    _seed(engine, settings)
    original = ship_role_reader.read_document
    entered, attempted, finished = Event(), Event(), Event()
    calls, errors = [], []

    def writer():
        try:
            assert entered.wait(5)
            attempted.set()
            connection = db.connect(settings.db_path)
            try:
                connection.execute("BEGIN IMMEDIATE")
                repo.set_meta(connection, "synthetic:writer", "done")
                connection.execute("COMMIT")
            finally:
                connection.close()
        except BaseException as exc:
            errors.append(exc)
        finally:
            finished.set()

    thread = Thread(target=writer)
    thread.start()

    def document(connection):
        result = original(connection)
        calls.append(True)
        if len(calls) <= 3:
            other = db.connect(settings.db_path)
            try:
                other.execute("BEGIN IMMEDIATE")
                _repeat_fleet_input(other)
                other.execute("COMMIT")
            finally:
                other.close()
        elif len(calls) == 4:
            entered.set()
            assert attempted.wait(5)
            assert not finished.wait(0.05)
        return result

    monkeypatch.setattr(ship_role_reader, "read_document", document)
    try:
        engine._job_role_context()
        assert len(calls) == 4 and engine.role_snapshot() is not None
    finally:
        entered.set()
        thread.join(5)
    assert not thread.is_alive() and finished.is_set() and not errors


def test_reserved_role_read_refuses_an_old_unfinished_cursor(owner, monkeypatch):
    engine, settings, _requests = owner
    _seed(engine, settings)
    reader = engine._read()
    original = engine._read_role_inputs
    attempted = []
    try:
        cursor = reader.execute("SELECT name FROM sqlite_schema")
        assert cursor.fetchone() is not None and not reader.in_transaction
        _commit(settings, "legacy")

        def unstable_once(connection):
            if connection is reader and not attempted:
                attempted.append(True)
                raise ship_role_reader.RoleReadFailure("role_source_unstable")
            return original(connection)

        monkeypatch.setattr(engine, "_read_role_inputs", unstable_once)
        with pytest.raises(RoleContextChanged):
            engine._read_role_inputs_resilient(reader)
        cursor.close()
    finally:
        reader.close()


def test_reserved_worker_read_rechecks_a_later_role_change_on_a_fresh_connection(owner, monkeypatch):
    engine, settings, _requests = owner
    _seed(engine, settings)
    engine._job_role_context()
    reader = engine._read()
    original = engine._read_role_inputs
    attempted = []

    def unstable_once(connection):
        if connection is reader and not attempted:
            attempted.append(True)
            raise ship_role_reader.RoleReadFailure("role_source_unstable")
        return original(connection)

    monkeypatch.setattr(engine, "_read_role_inputs", unstable_once)
    try:
        inputs = engine._worker_role_inputs(reader)
        _commit(settings, "legacy")
        with pytest.raises(RoleContextChanged):
            engine._admit_worker_roles(reader, inputs)
        assert engine.role_snapshot() is None
    finally:
        reader.close()


def test_reserved_old_worker_does_not_retire_a_new_role_receipt(owner, monkeypatch):
    engine, settings, requests = owner
    _seed(engine, settings)
    engine._job_role_context()
    reader = engine._read()
    original = engine._read_role_inputs
    attempted = []

    def unstable_once(connection):
        if connection is reader and not attempted:
            attempted.append(True)
            raise ship_role_reader.RoleReadFailure("role_source_unstable")
        return original(connection)

    monkeypatch.setattr(engine, "_read_role_inputs", unstable_once)
    try:
        inputs = engine._worker_role_inputs(reader)
        _commit(settings, "legacy")
        engine._role_inputs_changed("synthetic change")
        engine._job_role_context()
        received = engine.role_snapshot()
        requests.clear()
        with pytest.raises(RoleContextChanged):
            engine._admit_worker_roles(reader, inputs)
        assert received is not None and engine.role_snapshot() is received
        assert not any(request[0] == "role_context" for request in requests)
    finally:
        reader.close()


def test_reserved_worker_refuses_a_different_database_setting(owner, monkeypatch, tmp_path):
    engine, settings, _requests = owner
    _seed(engine, settings)
    engine._job_role_context()
    reader = engine._read()
    original = engine._read_role_inputs
    attempted = []

    def unstable_once(connection):
        if connection is reader and not attempted:
            attempted.append(True)
            raise ship_role_reader.RoleReadFailure("role_source_unstable")
        return original(connection)

    monkeypatch.setattr(engine, "_read_role_inputs", unstable_once)
    try:
        inputs = engine._worker_role_inputs(reader)
        engine.settings = replace(settings, data_dir=tmp_path / "another-database")
        with pytest.raises(RoleContextChanged):
            engine._admit_worker_roles(reader, inputs)
    finally:
        engine.settings = settings
        reader.close()


def test_market_commits_during_fleet_verification_admit_the_sheet_on_the_first_read(owner, monkeypatch):
    engine, settings, requests = owner
    _seed(engine, settings)
    engine._job_role_context()
    expected, stamp = engine._role_retry_context(), engine.role_context_stamp()
    before = engine.role_snapshot()
    requests.clear()
    original = ship_role_reader.read_document
    reads = []

    def read(connection):
        document = original(connection)
        reads.append(connection)
        writer = db.connect(settings.db_path)
        try:
            writer.execute("BEGIN IMMEDIATE")
            repo.upsert_market(writer, 101, "Synthetic", "Market", False, NOW.isoformat(), "synthetic")
            writer.commit()
        finally:
            writer.close()
        return document

    with monkeypatch.context() as patch:
        patch.setattr(ship_role_reader, "read_document", read)
        engine._admit_sheet_roles(settings, expected, stamp)
    assert len(reads) == 1 and before is engine.role_snapshot() and not requests


def test_capacity_changed_during_final_fleet_read_refuses_the_sheet(owner, monkeypatch):
    engine, settings, _requests = owner
    _seed(engine, settings)
    engine._job_role_context()
    expected, stamp = engine._role_retry_context(), engine.role_context_stamp()
    original = ship_role_reader.read_document
    reads = []

    def read(connection):
        document = original(connection)
        reads.append(True)
        if len(reads) == 1:
            _commit(settings, "legacy")
        return document

    monkeypatch.setattr(ship_role_reader, "read_document", read)
    with pytest.raises(RoleContextChanged):
        engine._admit_sheet_roles(settings, expected, stamp)
    assert len(reads) == 2 and engine.role_snapshot() is None


def test_late_sheet_cannot_revoke_an_equivalent_replacement_receipt(owner):
    engine, settings, requests = owner
    _seed(engine, settings)
    engine._job_role_context()
    expected, stamp = engine._role_retry_context(), engine.role_context_stamp()
    engine._role_inputs_changed("synthetic change")
    engine._job_role_context()
    current = engine.role_snapshot()
    assert engine.role_context_stamp() == stamp
    requests.clear()
    with pytest.raises(RoleContextChanged):
        engine._admit_sheet_roles(settings, expected, stamp)
    assert engine.role_snapshot() is current and not requests


def test_role_reservation_waits_only_briefly_for_an_existing_writer(owner, monkeypatch):
    engine, settings, requests = owner
    _seed(engine, settings)
    writer = db.connect(settings.db_path)
    writer.execute("BEGIN IMMEDIATE")
    monkeypatch.setattr(
        engine,
        "_read_role_inputs",
        lambda _conn: (_ for _ in ()).throw(ship_role_reader.RoleReadFailure("role_source_unstable")),
    )
    errors = []

    def run():
        try:
            engine._job_role_context()
        except BaseException as exc:
            errors.append(exc)

    thread = Thread(target=run)
    thread.start()
    try:
        thread.join(3)
        assert not thread.is_alive()
        assert len(errors) == 1 and isinstance(errors[0], ship_role_reader.RoleReadFailure)
        assert errors[0].args == ("role_source_unstable",)
        assert engine.role_snapshot() is None and any(request[0] == "role_context" for request in requests)
    finally:
        writer.rollback()
        writer.close()
        thread.join(5)


def test_a_slow_reserved_read_is_interrupted_and_releases_the_writer(owner):
    engine, settings, _requests = owner
    _seed(engine, settings)
    reader = engine._read()
    try:
        with pytest.raises(ship_role_reader.RoleReadFailure, match="role_source_unstable"):
            with engine._role_read_reservation(reader):
                with engine._reserved_role_reader(settings, 0, engine._role_retry_context()) as fresh:
                    fresh.execute(
                        "WITH RECURSIVE n(x) AS (VALUES(0) UNION ALL SELECT x+1 FROM n WHERE x<100000000) "
                        "SELECT sum(x) FROM n"
                    ).fetchone()
        writer = db.connect(settings.db_path)
        try:
            writer.execute("BEGIN IMMEDIATE")
            writer.rollback()
        finally:
            writer.close()
    finally:
        reader.close()


def test_expired_verification_cannot_hide_a_completed_read_of_changed_ship_inputs(owner, monkeypatch):
    engine, settings, _requests = owner
    _seed(engine, settings)
    engine._job_role_context()
    reader = engine._read()
    read = engine._read_role_inputs
    elapsed = [1000.0]
    first = True

    def changed_while_reserving(conn):
        nonlocal first
        if first:
            first = False
            raise ship_role_reader.RoleReadFailure("role_source_unstable")
        result = read(conn)
        if conn is reader:
            _commit(settings, "legacy")
        else:
            assert result[1][1] == 55
            elapsed[0] += engine_module.ROLE_RESERVATION_SECONDS + 1
        return result

    monkeypatch.setattr(engine_module.time, "monotonic", lambda: elapsed[0])
    monkeypatch.setattr(engine, "_read_role_inputs", changed_while_reserving)
    try:
        with pytest.raises(ship_role_reader.RoleReadFailure) as failure:
            engine._worker_role_inputs(reader)
        assert not isinstance(failure.value, engine_module.RoleReadBusy)
    finally:
        reader.close()


@pytest.mark.parametrize("kind", ["document", "legacy", "fleet"])
def test_relevant_change_refuses_the_complete_job_context(owner, monkeypatch, kind):
    engine, settings, _requests = owner
    _seed(engine, settings)
    original = ship_role_reader.read_document
    calls = []

    connection = engine._read()

    def document(current):
        result = original(current)
        if current is not connection:
            return result
        calls.append(True)
        if len(calls) == 1:
            _commit(settings, kind)
        return result

    monkeypatch.setattr(ship_role_reader, "read_document", document)
    try:
        with pytest.raises(ship_role_reader.RoleReadFailure, match="role_source_changed"):
            engine._read_role_inputs(connection)
        assert len(calls) == 2 and not connection.in_transaction
    finally:
        connection.close()


@pytest.mark.parametrize("write_owner", [False, True])
def test_existing_transaction_remains_owned_by_caller(owner, write_owner):
    engine, settings, _requests = owner
    _seed(engine, settings)
    connection = db.connect(settings.db_path) if write_owner else engine._read()
    trace = []
    try:
        connection.execute("BEGIN IMMEDIATE" if write_owner else "SAVEPOINT caller_read")
        connection.execute("SELECT rootpage FROM sqlite_schema LIMIT 1").fetchone()
        connection.set_trace_callback(trace.append)
        result = engine._read_role_inputs(connection)
        assert result[0].document.status == "valid" and connection.in_transaction
        assert not any(sql.startswith(("SAVEPOINT", "RELEASE", "BEGIN", "COMMIT", "ROLLBACK")) for sql in trace)
    finally:
        connection.rollback()
        connection.close()


def test_an_old_read_snapshot_cannot_retire_a_newer_received_role(owner):
    engine, settings, requests = owner
    _seed(engine, settings)
    engine._job_role_context()
    old = engine._read()
    try:
        old.execute("SAVEPOINT caller_read")
        old.execute("SELECT rootpage FROM sqlite_schema LIMIT 1").fetchone()
        _commit(settings, "legacy")
        engine._role_inputs_changed("synthetic committed change")
        engine._job_role_context()
        current = engine.role_snapshot()
        assert current is not None
        generation, stamp = engine.role_editor_generation(), engine.role_context_stamp()
        requests.clear()
        with pytest.raises(RoleContextChanged):
            engine._worker_role_inputs(old)
        assert engine.role_snapshot() is current
        assert engine.role_editor_generation() == generation and engine.role_context_stamp() == stamp
        assert not any(item[0] == "role_context" for item in requests)
    finally:
        old.rollback()
        old.close()


def test_a_fresh_read_that_differs_still_retires_the_old_role(owner):
    engine, settings, requests = owner
    _seed(engine, settings)
    engine._job_role_context()
    _commit(settings, "legacy")
    connection = engine._read()
    try:
        connection.execute("SAVEPOINT caller_read")
        connection.execute("SELECT rootpage FROM sqlite_schema LIMIT 1").fetchone()
        requests.clear()
        with pytest.raises(RoleContextChanged):
            engine._worker_role_inputs(connection)
        assert engine.role_snapshot() is None
        assert any(item[0] == "role_context" for item in requests)
    finally:
        connection.rollback()
        connection.close()


@pytest.mark.parametrize("phase", ["open", "close"])
def test_failed_fresh_proof_stays_pending_and_requests_recovery(owner, monkeypatch, phase):
    engine, settings, requests = owner
    _seed(engine, settings)
    engine._job_role_context()
    old = engine._read()
    try:
        old.execute("SAVEPOINT caller_read")
        old.execute("SELECT rootpage FROM sqlite_schema LIMIT 1").fetchone()
        _commit(settings, "legacy")
        engine._role_inputs_changed("synthetic committed change")
        engine._job_role_context()
        original_read = engine._read

        class CloseFailure:
            def __init__(self, reader):
                self.reader = reader

            def __getattr__(self, name):
                return getattr(self.reader, name)

            def close(self):
                self.reader.close()
                raise usage.UsageError("synthetic close failure")

        def failed_read():
            if phase == "open":
                raise usage.UsageError("synthetic open failure")
            return CloseFailure(original_read())

        monkeypatch.setattr(engine, "_read", failed_read)
        requests.clear()
        with pytest.raises(RoleContextChanged):
            engine._worker_role_inputs(old)
        assert engine.role_snapshot() is None
        assert any(item[0] == "role_context" for item in requests)
    finally:
        old.rollback()
        old.close()


def test_changed_database_settings_during_fresh_proof_cannot_preserve_receipt(owner, monkeypatch, tmp_path):
    engine, settings, requests = owner
    _seed(engine, settings)
    engine._job_role_context()
    old = engine._read()
    try:
        old.execute("SAVEPOINT caller_read")
        old.execute("SELECT rootpage FROM sqlite_schema LIMIT 1").fetchone()
        _commit(settings, "legacy")
        engine._role_inputs_changed("synthetic committed change")
        engine._job_role_context()
        original = engine._read_role_inputs

        def move_settings_after_read(connection):
            result = original(connection)
            if connection is not old:
                engine.settings = replace(settings, data_dir=tmp_path / "another-synthetic-database")
            return result

        monkeypatch.setattr(engine, "_read_role_inputs", move_settings_after_read)
        requests.clear()
        with pytest.raises(RoleContextChanged):
            engine._worker_role_inputs(old)
        assert engine.role_snapshot() is None
        assert any(item[0] == "role_context" for item in requests)
    finally:
        engine.settings = settings
        old.rollback()
        old.close()


def test_newer_role_received_during_fresh_proof_is_not_retired(owner, monkeypatch):
    engine, settings, requests = owner
    _seed(engine, settings)
    engine._job_role_context()
    old = engine._read()
    try:
        old.execute("SAVEPOINT caller_read")
        old.execute("SELECT rootpage FROM sqlite_schema LIMIT 1").fetchone()
        _commit(settings, "legacy")
        engine._role_inputs_changed("first synthetic change")
        engine._job_role_context()
        original = engine._read_role_inputs
        received = []

        def newer_during_proof(connection):
            result = original(connection)
            if connection is not old and not received:
                received.append(None)
                _commit(settings, "document")
                engine._role_inputs_changed("second synthetic change")
                engine._job_role_context()
                received[0] = engine.role_snapshot()
            return result

        monkeypatch.setattr(engine, "_read_role_inputs", newer_during_proof)
        requests.clear()
        with pytest.raises(RoleContextChanged):
            engine._worker_role_inputs(old)
        assert received[0] is not None and engine.role_snapshot() is received[0]
        assert sum(item[0] == "role_context" for item in requests) == 2
    finally:
        old.rollback()
        old.close()


def test_equivalent_new_receipt_does_not_hide_a_real_source_change(owner, monkeypatch):
    engine, settings, requests = owner
    _seed(engine, settings)
    engine._job_role_context()
    _commit(settings, "legacy")
    connection = engine._read()
    try:
        connection.execute("SAVEPOINT caller_read")
        connection.execute("SELECT rootpage FROM sqlite_schema LIMIT 1").fetchone()
        original = engine._read_role_inputs
        swapped = []

        def replace_equal_receipt(reader):
            result = original(reader)
            if reader is not connection and not swapped:
                with engine._role_lock:
                    current = engine._role_snapshot
                    assert current is not None
                    engine._role_snapshot = replace(current)
                    swapped.append(True)
            return result

        monkeypatch.setattr(engine, "_read_role_inputs", replace_equal_receipt)
        requests.clear()
        with pytest.raises(RoleContextChanged):
            engine._worker_role_inputs(connection)
        assert swapped and engine.role_snapshot() is None
        assert any(item[0] == "role_context" for item in requests)
    finally:
        connection.rollback()
        connection.close()


@pytest.mark.parametrize("phase", [1, 2, 3])
def test_materialization_failure_releases_only_owned_snapshot(owner, monkeypatch, phase):
    engine, settings, _requests = owner
    _seed(engine, settings)
    original = ship_role_reader.read_document
    calls = []
    failure = RuntimeError("synthetic read failure")

    def document(connection):
        calls.append(True)
        if len(calls) == phase:
            raise failure
        result = original(connection)
        foreign = db.connect(settings.db_path)
        try:
            foreign.execute("BEGIN IMMEDIATE")
            _repeat_fleet_input(foreign)
            foreign.execute("COMMIT")
        finally:
            foreign.close()
        return result

    monkeypatch.setattr(ship_role_reader, "read_document", document)
    connection = engine._read()
    try:
        with pytest.raises(RuntimeError) as error:
            engine._read_role_inputs(connection)
        assert error.value is failure and len(calls) == phase
        assert not connection.in_transaction
    finally:
        connection.close()


@pytest.mark.parametrize("bad", [None, (None,), (True,), ("1",)])
def test_invalid_version_refuses_without_reading_context(bad):
    statements = []

    class Connection:
        in_transaction = False

        def execute(self, statement):
            statements.append(statement)
            return type("Cursor", (), {"fetchone": lambda _self: bad})()

    with pytest.raises(ship_role_reader.RoleReadFailure, match="role_source_incomplete"):
        AppEngine._coherent_role_read(Connection(), lambda: pytest.fail("invalid version admitted"))
    assert statements[-1] == "RELEASE role_inputs"


def test_sqlite_failure_keeps_existing_transaction_and_exception(owner):
    engine, _settings, _requests = owner
    connection = engine._read()
    connection.execute("SAVEPOINT caller_read")
    failure = sqlite3.OperationalError("synthetic failure")

    def read():
        raise failure

    try:
        with pytest.raises(sqlite3.OperationalError) as error:
            engine._coherent_role_read(connection, read)
        assert error.value is failure and connection.in_transaction
    finally:
        connection.rollback()
        connection.close()


def test_absent_document_ranking_reloads_under_a_coherent_snapshot(owner, monkeypatch):
    engine, settings, _requests = owner
    connection = engine._read()
    try:
        roles, legacy, _version = engine._read_role_inputs(connection)
        assert roles.document.status == "absent"
        original = ship_role_reader.read_document
        calls = []

        def document(conn):
            assert conn.in_transaction
            result = original(conn)
            calls.append(True)
            if len(calls) == 1:
                _commit(settings, "unrelated")
            return result

        monkeypatch.setattr(ship_role_reader, "read_document", document)
        methods, used, effective = engine._ranking_evaluation_inputs(
            connection, roles, legacy, engine._role_initial_settings, engine.rules, NOW
        )
        assert methods == legacy[0] and used.document.status == "absent"
        assert effective == settings.mining_methods
        assert len(calls) == 1 and not connection.in_transaction
    finally:
        connection.close()
