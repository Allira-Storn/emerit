# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic native refusal and physical-source binding for rare reads."""

from types import SimpleNamespace

import pytest

from emerit import rare_ship_plan
from emerit.app import engine as engine_module
from emerit.storage import db, repo
from tests.test_rare_circuit_reader import _prepare, _read
from tests.test_ship_roles_engine import owner as owner


def _commit_metadata(settings):
    writer = db.connect(settings.db_path)
    try:
        writer.execute("BEGIN IMMEDIATE")
        repo.set_meta(writer, "synthetic:rare_retry", "committed")
        writer.execute("COMMIT")
    finally:
        writer.close()


def _conflicting_read(monkeypatch, settings):
    original = rare_ship_plan.load

    def changed(conn, *args, **kwargs):
        result = original(conn, *args, **kwargs)
        _commit_metadata(settings)
        return result

    monkeypatch.setattr(rare_ship_plan, "load", changed)
    return original


def test_actual_foreign_commit_is_typed_only_after_close_and_retry_is_source_bound(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    original_load = _conflicting_read(monkeypatch, settings)
    original_read = engine._read
    lifecycle = []

    class Reader:
        def __init__(self):
            self.connection = original_read()
            lifecycle.append("open")

        def close(self):
            self.connection.close()
            lifecycle.append("closed")

        def __getattr__(self, name):
            return getattr(self.connection, name)

    monkeypatch.setattr(engine, "_read", Reader)
    with pytest.raises(engine_module.RareReadVersionChanged) as refusal:
        _read(engine)
    source = settings.db_path.stat()
    assert refusal.value.database_identity == (source.st_dev, source.st_ino)
    assert lifecycle == ["open", "closed"]

    monkeypatch.setattr(rare_ship_plan, "load", original_load)
    result = engine.rare_circuit_plan(
        1,
        request=("synthetic retry",),
        context_stamp=engine.rare_circuit_context_stamp,
        expected_database_identity=refusal.value.database_identity,
    )
    assert result["database_identity"] == refusal.value.database_identity
    assert result["plan"]["proposals"]
    assert lifecycle == ["open", "closed", "open", "closed"]


def test_expected_source_mismatch_is_nonretryable_before_open(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    identity = settings.db_path.stat()
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("mismatched source opened"))
    with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged) as refusal:
        engine.rare_circuit_plan(
            1,
            request=("synthetic retry",),
            context_stamp=engine.rare_circuit_context_stamp,
            expected_database_identity=(identity.st_dev, identity.st_ino + 1),
        )
    assert not isinstance(refusal.value, engine_module.RareReadVersionChanged)


@pytest.mark.parametrize("invalidate", ["source", "stop"])
def test_conflicting_commit_with_changed_source_or_stop_is_not_retryable(owner, monkeypatch, invalidate):
    engine, settings, _requests = _prepare(owner)
    _conflicting_read(monkeypatch, settings)
    original_read = engine._read
    original_settings = engine.settings

    class Reader:
        def __init__(self):
            self.connection = original_read()

        def close(self):
            self.connection.close()
            if invalidate == "source":
                identity = settings.db_path.stat()
                other_path = SimpleNamespace(
                    stat=lambda: SimpleNamespace(st_dev=identity.st_dev, st_ino=identity.st_ino + 1)
                )
                engine.settings = SimpleNamespace(db_path=other_path)
            else:
                engine.stop_event.set()

        def __getattr__(self, name):
            return getattr(self.connection, name)

    monkeypatch.setattr(engine, "_read", Reader)
    try:
        with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged) as refusal:
            _read(engine)
        assert not isinstance(refusal.value, engine_module.RareReadVersionChanged)
    finally:
        engine.settings = original_settings
        engine.stop_event.clear()


def test_close_failure_cannot_become_a_retryable_version_refusal(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    _conflicting_read(monkeypatch, settings)
    original_read = engine._read

    class Reader:
        def __init__(self):
            self.connection = original_read()

        def close(self):
            self.connection.close()
            raise RuntimeError("synthetic cleanup failure")

        def __getattr__(self, name):
            return getattr(self.connection, name)

    monkeypatch.setattr(engine, "_read", Reader)
    with pytest.raises(RuntimeError, match="synthetic cleanup failure"):
        _read(engine)
