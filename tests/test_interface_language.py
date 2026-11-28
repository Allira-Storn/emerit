# SPDX-License-Identifier: GPL-3.0-or-later
"""One interface-language choice receives the existing writer's real commit."""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from emerit.app.engine import AppEngine
from emerit.app.interface_language import Receipt, Refused, confirmed
from emerit.storage import repo

NOW = datetime(2026, 10, 26, 17, tzinfo=UTC)


@pytest.fixture
def engine(settings, conn):
    value = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    yield value
    value.stop()


@pytest.mark.parametrize("code,token", [("xx", 1), ("EN", 1), (" en ", 1), ("en", True), ("en", 0), ("en", -1)])
def test_invalid_request_is_certainly_refused_before_submit(engine, settings, monkeypatch, code, token):
    monkeypatch.setattr(engine._writes, "submit", lambda *_a, **_k: pytest.fail("Invalid request reached writer"))
    with pytest.raises(Refused):
        engine.save_interface_language(code, expected_settings=settings, token=token)


@pytest.mark.parametrize("change", ["settings", "stopped", "writer_path"])
def test_foreign_or_stopped_context_is_refused_without_admission(engine, settings, monkeypatch, change):
    expected = replace(settings) if change == "settings" else settings
    if change == "stopped":
        engine.stop_event.set()
    elif change == "writer_path":
        monkeypatch.setattr(engine._writes, "db_path", settings.db_path.with_name("not-owned.sqlite3"))
    monkeypatch.setattr(engine._writes, "submit", lambda *_a, **_k: pytest.fail("Foreign context reached writer"))
    with pytest.raises(Refused):
        engine.save_interface_language("en", expected_settings=expected, token=1)


def test_foreground_engine_returns_a_handle_before_its_queued_write_can_commit(engine, settings, conn, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def previous(_conn):
        entered.set()
        assert release.wait(5)

    blocker = engine._writes.submit("synthetic preceding request", previous)
    submit = engine._writes.submit
    writes = []
    submissions = []
    set_meta = repo.set_meta

    def counted_submit(*args, **kwargs):
        submissions.append(args[0])
        return submit(*args, **kwargs)

    def counted_meta(connection, key, value):
        writes.append((key, value))
        return set_meta(connection, key, value)

    monkeypatch.setattr(engine._writes, "submit", counted_submit)
    monkeypatch.setattr(repo, "set_meta", counted_meta)
    monkeypatch.setattr(engine, "_write", lambda *_a, **_k: pytest.fail("Language must not use a foreground wait"))
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("Language save must not reread preferences"))
    before = dict(conn.execute("SELECT key,value FROM meta WHERE key LIKE 'ui:%'"))
    try:
        assert entered.wait(2)
        started = time.monotonic()
        handle = engine.save_interface_language("en", expected_settings=settings, token=7)
        assert time.monotonic() - started < 1.0
        assert not handle.done.is_set() and handle.committed is False and handle.receipt is None
        assert not confirmed(handle, token=7, code="en")
        release.set()
        assert blocker.done.wait(5) and handle.done.wait(5)
        assert handle.committed is True and handle.error is None
        assert handle.receipt == Receipt(7, "en")
        assert confirmed(handle, token=7, code="en")
        assert len(submissions) == 1 and writes == [("ui:language", "en")]
        assert dict(conn.execute("SELECT key,value FROM meta WHERE key LIKE 'ui:%'")) == {**before, "ui:language": "en"}
    finally:
        release.set()


def test_committed_language_is_confirmed_despite_post_commit_callback_failure(engine, settings, conn, monkeypatch):
    def fail():
        raise RuntimeError("Synthetic projection failure")

    monkeypatch.setattr(engine._writes, "on_ok", fail)
    handle = engine.save_interface_language("en", expected_settings=settings, token=9)
    assert handle.done.wait(5)
    assert handle.committed is True and handle.error is None
    assert isinstance(handle.callback_error, RuntimeError)
    assert confirmed(handle, token=9, code="en") and repo.get_meta(conn, "ui:language") == "en"


@pytest.mark.parametrize("change", ["settings", "stopped"])
def test_context_revoked_after_admission_never_writes_the_language(engine, settings, conn, change):
    entered, release = threading.Event(), threading.Event()

    def previous(_conn):
        entered.set()
        assert release.wait(5)

    engine._writes.submit("synthetic preceding request", previous)
    try:
        assert entered.wait(2)
        handle = engine.save_interface_language("en", expected_settings=settings, token=11)
        if change == "settings":
            engine.settings = replace(settings)
        else:
            engine.stop_event.set()
        release.set()
        assert handle.done.wait(5)
        assert not confirmed(handle, token=11, code="en")
        assert handle.error is not None and handle.committed is False
        assert repo.get_meta(conn, "ui:language") is None
    finally:
        release.set()


@pytest.mark.parametrize("failure_type", [RuntimeError, Refused])
def test_submit_that_admits_then_raises_is_not_a_certain_refusal_or_a_retry(
    engine, settings, conn, monkeypatch, failure_type
):
    submit = engine._writes.submit
    admitted = []

    def ambiguous(*args, **kwargs):
        admitted.append(submit(*args, **kwargs))
        raise failure_type("Synthetic failure after admission")

    monkeypatch.setattr(engine._writes, "submit", ambiguous)
    with pytest.raises(RuntimeError) as caught:
        engine.save_interface_language("en", expected_settings=settings, token=13)
    assert not isinstance(caught.value, Refused) and len(admitted) == 1
    assert admitted[0].done.wait(5)
    assert confirmed(admitted[0], token=13, code="en")
    assert repo.get_meta(conn, "ui:language") == "en"
