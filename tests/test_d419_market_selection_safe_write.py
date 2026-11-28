"""A scoped market choice cannot normalise damaged metadata on write."""

from __future__ import annotations

import dataclasses
import threading

import pytest

from emerit import market_selection
from emerit.app.engine import AppEngine
from emerit.storage import repo
from tests.test_contribution import NOW


@pytest.fixture
def owner(settings, conn, request):
    quiet = dataclasses.replace(settings, jobs_enabled=False, offline_mode=True, update_check=False)
    engine = AppEngine(quiet, enable_journal=False, enable_eddn=False, clock=lambda: NOW, background_writes=True)
    engine.start()
    request.addfinalizer(engine.stop)
    return engine


def _seed(conn, raw, revision=None):
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, market_selection.META_KEY, raw)
    if revision is None:
        repo.delete_meta(conn, market_selection.REVISION_KEY)
    else:
        repo.set_meta(conn, market_selection.REVISION_KEY, revision)
    conn.commit()


def _meta(conn):
    return tuple(
        conn.execute(
            "SELECT key, value FROM meta WHERE key IN (?, ?) ORDER BY key",
            (market_selection.META_KEY, market_selection.REVISION_KEY),
        ).fetchall()
    )


@pytest.mark.parametrize(
    "raw", ["{bad", '{"1":[2],"9":[true]}', " " * 262_145], ids=["bad-json", "partial-map", "oversized"]
)
def test_corrupt_map_refuses_write_without_normalising_other_systems(owner, conn, raw):
    _seed(conn, raw, "1")
    before = _meta(conn)
    events = []
    owner.subscribe(lambda kind, _data: events.append(kind))
    handle = owner.set_markets_excluded(1, {3})
    with pytest.raises(ValueError, match="Choix de marché indisponible"):
        handle.result(10)
    assert handle.committed is not True and _meta(conn) == before
    assert "ground" not in events and "market_selection" not in events
    assert owner.scheduler.get("candidates").requested is None


@pytest.mark.parametrize("legacy", [False, True])
def test_valid_initial_or_legacy_choice_commits_and_preserves_other_systems(owner, conn, legacy):
    if legacy:
        _seed(conn, '{"9":[22]}')
    handle = owner.set_markets_excluded(1, {3})
    handle.result(10)
    assert handle.committed is True
    selection = market_selection.load(conn)
    assert selection.excluded(1) == frozenset({3})
    assert selection.excluded(9) == (frozenset({22}) if legacy else frozenset())


@pytest.mark.parametrize("repair_before", [False, True])
def test_queued_intent_checks_the_state_when_its_transaction_starts(owner, conn, repair_before):
    _seed(conn, '{"9":[true]}')
    entered, release = threading.Event(), threading.Event()

    def held(_conn):
        entered.set()
        assert release.wait(8)

    blocker = owner._writes.submit("synthetic hold", held)
    try:
        assert entered.wait(8)
        if repair_before:

            def repair(writer):
                repo.set_meta(writer, market_selection.META_KEY, '{"9":[22]}')

            owner._writes.submit("synthetic repair", repair)
        handle = owner.set_markets_excluded(1, {3})
        release.set()
        blocker.result(10)
        if repair_before:
            handle.result(10)
            assert handle.committed is True
            assert market_selection.load(conn).excluded(9) == frozenset({22})
        else:
            with pytest.raises(ValueError, match="Choix de marché indisponible"):
                handle.result(10)
            assert handle.committed is not True
            assert repo.get_meta(conn, market_selection.META_KEY) == '{"9":[true]}'
    finally:
        release.set()


def test_transaction_started_before_reservation_is_not_retroactively_cancelled(owner, conn, monkeypatch):
    _seed(conn, '{"9":[22]}')
    entered, release = threading.Event(), threading.Event()
    original = market_selection.initial_stamp_strict

    def held(reader):
        result = original(reader)
        entered.set()
        assert release.wait(8)
        return result

    monkeypatch.setattr(market_selection, "initial_stamp_strict", held)
    try:
        handle = owner.set_markets_excluded(1, {3})
        assert entered.wait(8)
        # A later in-memory reservation does not revoke this already-started transaction.
        reservation = True
        release.set()
        handle.result(10)
        assert reservation and handle.committed is True
        selection = market_selection.load(conn)
        assert selection.excluded(1) == frozenset({3}) and selection.excluded(9) == frozenset({22})
    finally:
        release.set()
