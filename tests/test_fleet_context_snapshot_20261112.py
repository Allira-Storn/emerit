# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""The profile receives one coherent fleet and refuses an older generation."""

import sqlite3
from dataclasses import replace

import pytest

from emerit import ship_role_reader, ship_roles
from emerit.app import engine as engine_module
from emerit.storage import db, repo
from tests.test_fleet import add, base, outfit
from tests.test_ship_roles_engine import _store
from tests.test_ship_roles_engine import owner as owner
from tests.test_ship_roles_profile_qt import main_owner as main_owner
from tests.test_ship_roles_profile_qt import native as native


def _seed(engine, settings):
    connection = db.connect(settings.db_path)
    try:
        add(connection, base() + [("Loadout", outfit(2, capacity=240))])
    finally:
        connection.close()
    _store(engine, ship_roles.convert_legacy())


def _commit(settings, kind):
    connection = db.connect(settings.db_path)
    try:
        if kind == "fleet":
            add(connection, [("Loadout", outfit(2, capacity=333))], file="Journal.synthetic.02.log", start=10)
            return
        connection.execute("BEGIN IMMEDIATE")
        if kind == "document":
            document = ship_role_reader.read_document(connection)
            role = ship_roles.RoleConfig(
                "long_range_cargo", "custom", overrides=(("capacity", ship_roles.EvidenceValue(777, "user", "t")),)
            )
            document = replace(document, roles=tuple(role if r.role == role.role else r for r in document.roles))
            repo.set_meta(connection, ship_role_reader.META_KEY, ship_roles.dump_roles(document))
        elif kind == "legacy":
            repo.set_meta(connection, "ui:mining_capacity", "55")
        else:
            repo.set_meta(connection, "synthetic:unrelated", "changed")
        connection.execute("COMMIT")
    finally:
        connection.close()


def _watch_reader(engine, monkeypatch):
    readers, trace = [], []
    original = engine._read

    def read():
        connection = original()
        connection.set_trace_callback(trace.append)
        readers.append(connection)
        return connection

    monkeypatch.setattr(engine, "_read", read)
    return readers, trace


def _closed(readers):
    assert len(readers) == 1
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        readers[0].execute("SELECT 1")


@pytest.mark.parametrize("foreign_commit", [False, True])
def test_coherent_form_accepts_unchanged_inputs_with_at_most_two_snapshots(owner, monkeypatch, foreign_commit):
    engine, settings, _requests = owner
    _seed(engine, settings)
    readers, trace = _watch_reader(engine, monkeypatch)
    original = ship_role_reader.read_document
    commits = []

    def document(connection):
        result = original(connection)
        assert connection.in_transaction
        if foreign_commit and not commits:
            _commit(settings, "unrelated")
            commits.append(True)
        return result

    monkeypatch.setattr(ship_role_reader, "read_document", document)
    result = engine.role_editor_context()
    assert result["status"] == "valid" and result["fleet_status"] == "received"
    assert len(result["choices"]) == 2
    assert {choice["key"][2] for choice in result["choices"]} == {1, 2}
    assert {choice["reference"].event_id for choice in result["choices"]} == {3, 4}
    assert result["expected"] == ship_roles.dump_roles(ship_roles.convert_legacy())
    assert result["legacy_profile"]["capacity"] is None
    boundaries = [sql for sql in trace if sql.startswith(("SAVEPOINT", "RELEASE", "SELECT rootpage"))]
    assert boundaries == [
        "SAVEPOINT role_editor_context",
        "SELECT rootpage FROM sqlite_schema LIMIT 1",
        "RELEASE role_editor_context",
    ] * (2 if foreign_commit else 1)
    assert not any(sql.startswith(("INSERT", "UPDATE", "DELETE", "BEGIN")) for sql in trace)
    _closed(readers)


@pytest.mark.parametrize("kind", ["document", "legacy", "fleet"])
def test_relevant_commit_during_first_snapshot_refuses_the_whole_form(owner, monkeypatch, kind):
    engine, settings, _requests = owner
    _seed(engine, settings)
    before = engine.role_context_stamp()
    readers, trace = _watch_reader(engine, monkeypatch)
    original = engine._role_editor_inputs
    reached = []

    def inputs(connection, moment):
        # The real read remains pinned while the other connection commits.
        load = ship_role_reader.read_document

        def document(conn):
            result = load(conn)
            if not reached:
                reached.append(True)
                _commit(settings, kind)
            return result

        with monkeypatch.context() as patch:
            patch.setattr(ship_role_reader, "read_document", document)
            return original(connection, moment)

    monkeypatch.setattr(engine, "_role_editor_inputs", inputs)
    with pytest.raises(engine_module.RoleEditorReadFailure, match="inputs_changed"):
        engine.role_editor_context()
    assert engine.role_context_stamp() == before
    assert trace.count("RELEASE role_editor_context") == 2
    _closed(readers)


@pytest.mark.parametrize("phase", [1, 2])
@pytest.mark.parametrize("broken", ["bool", "error"])
def test_invalid_version_never_admits_a_form_and_closes_reader(owner, monkeypatch, phase, broken):
    engine, settings, _requests = owner
    _seed(engine, settings)
    readers = []
    original = engine._read

    class Reader:
        def __init__(self):
            self.connection = original()
            self.calls = 0

        def execute(self, sql, *args):
            if sql == "PRAGMA data_version":
                # Internal role/fleet versions remain real; inject at the form boundary.
                self.calls += 1
                if self.calls == phase:
                    if broken == "error":
                        raise sqlite3.OperationalError("private database path must stay private")
                    return type("Cursor", (), {"fetchone": lambda _self: (True,)})()
            return self.connection.execute(sql, *args)

        def __getattr__(self, key):
            return getattr(self.connection, key)

    def read():
        reader = Reader()
        readers.append(reader.connection)
        return reader

    monkeypatch.setattr(engine, "_read", read)
    if phase == 2:
        # Skip internal calls without changing their values or shared readers.
        version = engine._role_editor_version
        calls = []

        def boundary(reader):
            calls.append(True)
            reader.calls = phase - 1 if len(calls) == phase else -1000
            return version(reader)

        monkeypatch.setattr(engine, "_role_editor_version", boundary)
    with pytest.raises(engine_module.RoleEditorReadFailure, match="version_unavailable"):
        engine.role_editor_context()
    _closed(readers)


@pytest.mark.parametrize("phase", [1, 2])
def test_materialization_exception_releases_snapshot_and_closes_reader(owner, monkeypatch, phase):
    engine, settings, _requests = owner
    _seed(engine, settings)
    readers, trace = _watch_reader(engine, monkeypatch)
    original = ship_role_reader.read_document
    calls = []

    def document(connection):
        calls.append(True)
        if len(calls) == phase:
            raise RuntimeError("synthetic materialization failure")
        result = original(connection)
        _commit(settings, "unrelated")
        return result

    monkeypatch.setattr(ship_role_reader, "read_document", document)
    with pytest.raises(RuntimeError, match="synthetic materialization failure"):
        engine.role_editor_context()
    assert trace.count("RELEASE role_editor_context") == phase
    _closed(readers)


@pytest.mark.parametrize("change", ["settings", "generation", "aba", "database_identity"])
def test_form_refuses_changed_owner_before_return(owner, monkeypatch, change):
    engine, settings, _requests = owner
    _seed(engine, settings)
    readers, _trace = _watch_reader(engine, monkeypatch)
    original = engine._role_editor_inputs

    def inputs(connection, moment):
        result = original(connection, moment)
        if change == "settings":
            engine.settings = replace(settings)
        elif change == "database_identity":
            engine._role_database_identity = (-1, -1)
        else:
            engine._role_inputs_changed("synthetic change")
            if change == "aba":
                engine._role_inputs_changed("synthetic return")
            # Receive the same immutable facts with a newer generation, without another read.
            engine._role_received_revision = engine._role_input_revision
        return result

    monkeypatch.setattr(engine, "_role_editor_inputs", inputs)
    expected = "identity_changed" if change in ("settings", "database_identity") else "generation_changed"
    with pytest.raises(engine_module.RoleEditorReadFailure, match=expected):
        engine.role_editor_context()
    _closed(readers)


@pytest.mark.parametrize("aba", [False, True])
def test_held_success_with_same_stamp_is_refused_then_retried_once(main_owner, monkeypatch, caplog, aba):
    _app, engine, main, settings = main_owner
    _seed(engine, settings)
    pending = []
    monkeypatch.setattr(main, "_request_view", lambda name, compute, receive: pending.append((compute, receive)))
    main.open_profile_editor()
    old = pending[0][0]()
    stamp = engine.role_context_stamp()
    main.profile_editor.capacity_box.setValue(64)
    _commit(settings, "document")
    engine._role_inputs_changed("synthetic document")
    engine._job_role_context()
    if aba:
        _store(engine, ship_roles.convert_legacy())
    assert engine.role_context_stamp() == stamp
    pending[0][1](old)
    assert not main.profile_editor._roles_received and len(pending) == 2
    assert main.profile_editor.capacity_box.value() == 64
    assert "reason=generation_changed" in caplog.text
    assert "777" not in caplog.text and "Journal.synthetic" not in caplog.text
    pending[1][1](pending[1][0]())
    assert main.profile_editor._roles_received and len(pending) == 2
    assert main.profile_editor.capacity_box.value() == 64
    received = main.profile_editor._roles_context
    if aba:
        assert received["expected"] == ship_roles.dump_roles(ship_roles.convert_legacy())
    else:
        assert received["resolved"]["long_range_cargo"].field("capacity").value == 777
