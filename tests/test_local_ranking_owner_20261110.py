"""Synthetic ownership, resource and race-policy checks for local results."""

import threading

import pytest

from emerit.app.local_ranking_owner import LocalOwner, LocalOwnerRefused
from emerit.storage.ranking_origin import WriterTimeline


class Disposable:
    def __init__(self, failures=0):
        self.failures = failures
        self.closed = False

    def close(self):
        if self.failures:
            self.failures -= 1
            raise OSError("synthetic cleanup failure")
        self.closed = True


A, B = b"a" * 32, b"b" * 32
ORIGIN = object()
SOURCE, LATER = WriterTimeline(ORIGIN, 1, 1), WriterTimeline(ORIGIN, 2, 1)


def _owner(slots):
    authority = object()
    return LocalOwner(slots, authority), authority


def test_old_a_cannot_publish_after_a_b_a():
    owner, authority = _owner(4)
    ga = owner.transition(authority, A)
    old_a = owner.begin(authority, ga)
    gb = owner.transition(authority, B)
    old_b = owner.begin(authority, gb)
    ga2 = owner.transition(authority, A)
    new_a = owner.begin(authority, ga2)
    stale, fresh = Disposable(), Disposable()
    assert not owner.publish(old_a, stale, context_digest=A, source_timeline=SOURCE)
    owner.fail(old_b)
    assert owner.publish(new_a, fresh, context_digest=A, source_timeline=SOURCE)
    with owner.acquire(ga2, A, SOURCE) as current:
        assert current.value is fresh
    with owner.acquire(ga, A, SOURCE) as current:
        assert current is None
    assert owner.cleanup() == 0
    assert stale.closed and not fresh.closed


def test_full_budget_transition_still_revokes_a_and_rejects_stale_worker():
    owner, authority = _owner(2)
    ga = owner.transition(authority, A)
    old, in_flight = Disposable(), Disposable()
    assert owner.publish(owner.begin(authority, ga), old, context_digest=A, source_timeline=SOURCE)
    ticket = owner.begin(authority, ga)
    gb = owner.transition(authority, B)
    with pytest.raises(LocalOwnerRefused, match="budget"):
        owner.begin(authority, gb)
    ga2 = owner.transition(authority, A)
    with owner.acquire(ga2, A, SOURCE) as current:
        assert current is None
    assert not owner.publish(ticket, in_flight, context_digest=A, source_timeline=SOURCE)
    assert owner.cleanup() == 0 and old.closed and in_flight.closed
    owner.fail(owner.begin(authority, ga2))


def test_transition_requires_authority_and_cannot_be_forged_by_worker():
    owner, authority = _owner(2)
    ga = owner.transition(authority, A)
    with pytest.raises(LocalOwnerRefused, match="authorized"):
        owner.transition(object(), B)
    with pytest.raises(LocalOwnerRefused, match="authorized"):
        owner.begin(object(), ga)
    with pytest.raises(LocalOwnerRefused, match="authorized"):
        owner.invalidate(object())
    with pytest.raises(LocalOwnerRefused, match="authorized"):
        owner.close(object())
    ticket = owner.begin(authority, ga)
    owner.fail(ticket)


def test_source_freshness_is_requalified_on_each_read():
    owner, authority = _owner(2)
    generation = owner.transition(authority, A)
    result = Disposable()
    assert owner.publish(owner.begin(authority, generation), result, context_digest=A, source_timeline=SOURCE)
    with owner.acquire(generation, A, SOURCE) as current:
        assert current.source_state == "current"
    with owner.acquire(generation, A, LATER) as current:
        assert current.source_state == "dated"


def test_changed_context_refuses_and_does_not_reuse_ticket():
    owner, authority = _owner(3)
    generation = owner.transition(authority, A)
    ticket = owner.begin(authority, generation)
    stale = Disposable()
    assert not owner.publish(ticket, stale, context_digest=B, source_timeline=SOURCE)
    with pytest.raises(LocalOwnerRefused, match="not reserved"):
        owner.publish(ticket, Disposable(), context_digest=A, source_timeline=SOURCE)
    with owner.acquire(generation, A, SOURCE) as current:
        assert current is None
    assert owner.cleanup() == 0 and stale.closed


def test_reader_lease_defers_close_across_replacement():
    owner, authority = _owner(3)
    generation = owner.transition(authority, A)
    old, new = Disposable(), Disposable()
    assert owner.publish(owner.begin(authority, generation), old, context_digest=A, source_timeline=SOURCE)
    with owner.acquire(generation, A, SOURCE) as lease:
        assert lease.value is old
        assert owner.publish(owner.begin(authority, generation), new, context_digest=A, source_timeline=SOURCE)
        assert owner.cleanup() == 1 and not old.closed
        with owner.acquire(generation, A, SOURCE) as newest:
            assert newest.value is new
    assert owner.cleanup() == 0 and old.closed and not new.closed


def test_cross_thread_reader_survives_invalidation_until_release():
    owner, authority = _owner(2)
    generation = owner.transition(authority, A)
    result = Disposable()
    assert owner.publish(owner.begin(authority, generation), result, context_digest=A, source_timeline=SOURCE)
    started, release = threading.Event(), threading.Event()
    observed = []

    def read():
        with owner.acquire(generation, A, SOURCE) as lease:
            observed.append(lease.value is result)
            started.set()
            assert release.wait(2)
            observed.append(not result.closed)

    thread = threading.Thread(target=read)
    thread.start()
    try:
        assert started.wait(2)
        owner.transition(authority, B)
        assert owner.cleanup() == 1 and not result.closed
        with owner.acquire(generation, A, SOURCE) as current:
            assert current is None
    finally:
        release.set()
        thread.join(2)
    assert not thread.is_alive() and observed == [True, True]
    assert owner.cleanup() == 0 and result.closed


def test_cleanup_budget_blocks_new_work_and_retries_failure():
    owner, authority = _owner(2)
    generation = owner.transition(authority, A)
    old, new = Disposable(failures=1), Disposable()
    assert owner.publish(owner.begin(authority, generation), old, context_digest=A, source_timeline=SOURCE)
    assert owner.publish(owner.begin(authority, generation), new, context_digest=A, source_timeline=SOURCE)
    with pytest.raises(LocalOwnerRefused, match="budget"):
        owner.begin(authority, generation)
    assert owner.cleanup() == 1 and not old.closed
    with pytest.raises(LocalOwnerRefused, match="budget"):
        owner.begin(authority, generation)
    assert owner.cleanup() == 0 and old.closed
    ticket = owner.begin(authority, generation)
    owner.fail(ticket)
    owner.close(authority)
    assert owner.cleanup() == 0 and new.closed
    with pytest.raises(LocalOwnerRefused, match="closed"):
        owner.begin(authority, generation)


def test_inflight_reservations_stay_counted_after_transition():
    owner, authority = _owner(1)
    ga = owner.transition(authority, A)
    ticket = owner.begin(authority, ga)
    gb = owner.transition(authority, B)
    with pytest.raises(LocalOwnerRefused, match="budget"):
        owner.begin(authority, gb)
    stale = Disposable()
    assert not owner.publish(ticket, stale, context_digest=A, source_timeline=SOURCE)
    with pytest.raises(LocalOwnerRefused, match="budget"):
        owner.begin(authority, gb)
    assert owner.cleanup() == 0 and stale.closed
    owner.fail(owner.begin(authority, gb))


def test_close_keeps_owner_outstanding_until_inflight_worker_finishes():
    owner, authority = _owner(1)
    generation = owner.transition(authority, A)
    ticket = owner.begin(authority, generation)
    owner.close(authority)
    assert owner.cleanup() == 1
    stale = Disposable()
    assert not owner.publish(ticket, stale, context_digest=A, source_timeline=SOURCE)
    assert owner.cleanup() == 0 and stale.closed


def test_cleanup_outside_lock_and_cannot_republish_closing_result():
    started, release = threading.Event(), threading.Event()

    class BlockingDisposable(Disposable):
        def close(self):
            started.set()
            assert release.wait(2)
            super().close()

    owner, authority = _owner(3)
    generation = owner.transition(authority, A)
    old, new = BlockingDisposable(), Disposable()
    assert owner.publish(owner.begin(authority, generation), old, context_digest=A, source_timeline=SOURCE)
    assert owner.publish(owner.begin(authority, generation), new, context_digest=A, source_timeline=SOURCE)
    thread = threading.Thread(target=owner.cleanup)
    thread.start()
    try:
        assert started.wait(2)
        ticket = owner.begin(authority, generation)
        with pytest.raises(LocalOwnerRefused, match="already owned"):
            owner.publish(ticket, old, context_digest=A, source_timeline=SOURCE)
        owner.fail(ticket)
        with owner.acquire(generation, A, SOURCE) as current:
            assert current.value is new
    finally:
        release.set()
        thread.join(2)
    assert not thread.is_alive() and old.closed and not new.closed
