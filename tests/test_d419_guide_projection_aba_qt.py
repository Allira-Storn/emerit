"""Keep guide replies correlated across a projection ABA through the real Qt bridge."""

from __future__ import annotations

import json
import threading
import time

import pytest

from emerit import i18n
from emerit.app.qt import ViewWorker
from tests import test_sheet_cache_qt as cache_cases

native = cache_cases.native
source_native = cache_cases.source_native


@pytest.mark.parametrize("transition,old_raises", ((True, False), (True, True), (False, False)))
def test_real_guide_reply_order_fences_aba_but_accepts_an_identical_request(
    native, monkeypatch, transition, old_raises
):
    app, _engine, main = native
    panel = main.consulted
    old_key = panel._cache_projection_key()
    assert old_key is not None and panel._cache_active_key == old_key and main.views is None
    before_navigation = panel._document_navigation
    before_admitted = panel._guide_admitted_seq
    started, release_old = threading.Event(), threading.Event()
    old_posted, next_started, release_next, next_posted = (threading.Event() for _ in range(4))
    calls, deliveries = [], []
    actual_compute = panel._compute_guide
    guide_name = panel._view("guide")

    def controlled(*args, **kwargs):
        calls.append(args[2])
        number = len(calls)
        if number == 1:
            result = None if old_raises else actual_compute(*args, **kwargs)
            started.set()
            assert release_old.wait(10)
            if old_raises:
                raise RuntimeError("synthetic previous projection failure")
            return result
        next_started.set()
        assert release_next.wait(10)
        return actual_compute(*args, **kwargs)

    def deliver(name, result):
        main._deliver_view(name, result)
        if name == guide_name:
            deliveries.append(name)
            (old_posted if len(deliveries) == 1 else next_posted).set()

    worker = ViewWorker(deliver, thread_name="synthetic-guide-aba")
    main.views = worker
    monkeypatch.setattr(panel, "_compute_guide", controlled)
    try:
        panel.refresh_guide()
        assert started.wait(10)
        a1_seq = panel._guide_seq
        if transition:
            i18n.install("en")
            panel.refresh_guide()
            assert panel._cache_projection_key() != old_key
            i18n.install("fr")
        panel.refresh_guide()
        a2_seq = panel._guide_seq
        assert panel._cache_projection_key() == old_key
        assert panel._document_navigation == before_navigation
        release_old.set()
        assert old_posted.wait(10)
        assert next_started.wait(10)
        app.processEvents()
        after_old = {
            "admitted_seq": panel._guide_admitted_seq,
            "initial_admitted_seq": before_admitted,
            "a1_seq": a1_seq,
            "a2_seq": a2_seq,
            "old_admitted": panel._guide_admitted_seq == a1_seq,
            "guide_stale": panel._guide_stale,
            "commands_current": panel._cache_commands_current,
            "navigation_unchanged": panel._document_navigation == before_navigation,
            "key_returned": panel._cache_projection_key() == old_key,
            "pending": panel._cache_guide_pending is not None,
        }
        if transition:
            assert after_old["admitted_seq"] == before_admitted
            assert not after_old["old_admitted"]
        else:
            assert after_old["old_admitted"]
        release_next.set()
        assert next_posted.wait(10)
        app.processEvents()
        after_next = {
            "admitted_seq": panel._guide_admitted_seq,
            "a2_admitted": panel._guide_admitted_seq == a2_seq,
            "guide_stale": panel._guide_stale,
            "commands_current": panel._cache_commands_current,
        }
        assert after_next["a2_admitted"]
        assert not after_next["guide_stale"]
        print(
            "GUIDE_ABA_WITNESS "
            + json.dumps(
                {"transition": transition, "old_raises": old_raises, "after_old": after_old, "after_next": after_next},
                sort_keys=True,
            )
        )
    finally:
        release_old.set()
        release_next.set()
        main.views = None
        worker.stop()
        assert not worker._thread.is_alive()
        i18n.install("fr")


def test_old_pending_a_does_not_prevent_refresh_after_a_cached_projection_aba(native, monkeypatch):
    app, _engine, main = native
    panel = main.consulted
    key = panel._cache_active_key
    assert key is not None and key == panel._cache_projection_key() and main.views is None
    received = main.sheet_cache.get(key, "guide")
    assert received is not None
    assert main.sheet_cache.put(
        key, "guide", received.value, admission=received.admission, received_at=time.monotonic() - 3600
    )
    started, release_old = threading.Event(), threading.Event()
    old_posted, next_started, release_next, next_posted = (threading.Event() for _ in range(4))
    actual_compute = panel._compute_guide
    calls, deliveries = [], []
    guide_name = panel._view("guide")

    def controlled(*args, **kwargs):
        calls.append(args[2])
        if len(calls) == 1:
            result = actual_compute(*args, **kwargs)
            started.set()
            assert release_old.wait(10)
            return result
        next_started.set()
        assert release_next.wait(10)
        return actual_compute(*args, **kwargs)

    def deliver(name, result):
        main._deliver_view(name, result)
        if name == guide_name:
            deliveries.append(name)
            (old_posted if len(deliveries) == 1 else next_posted).set()

    worker = ViewWorker(deliver, thread_name="synthetic-guide-cache-aba")
    main.views = worker
    monkeypatch.setattr(panel, "_compute_guide", controlled)
    try:
        panel.refresh_guide()
        assert started.wait(10)
        old_seq = panel._guide_seq
        old_generation = panel._cache_context_generation
        i18n.install("en")
        assert not panel._try_cached_guide()
        i18n.install("fr")
        assert panel._try_cached_guide()
        assert panel._guide_seq > old_seq
        assert panel._cache_guide_pending[4] == panel._cache_context_generation != old_generation
        expected_seq = panel._guide_seq

        release_old.set()
        assert old_posted.wait(10) and next_started.wait(10)
        app.processEvents()
        assert panel._guide_admitted_seq != old_seq
        release_next.set()
        assert next_posted.wait(10)
        app.processEvents()
        assert panel._guide_admitted_seq == expected_seq
        assert not panel._guide_stale
    finally:
        release_old.set()
        release_next.set()
        main.views = None
        worker.stop()
        assert not worker._thread.is_alive()
        i18n.install("fr")


class UnprintableError(Exception):
    def __str__(self):
        raise RuntimeError("synthetic formatting failure")


def test_legacy_direct_guide_exception_still_displays_error(native):
    _app, _engine, main = native
    panel = main.consulted
    panel._apply_guide(RuntimeError("synthetic direct error"))
    assert "synthetic direct error" in panel._facet_html["todo"]


@pytest.mark.parametrize("error", (RuntimeError("synthetic current failure"), UnprintableError()))
def test_current_guide_error_keeps_identity_through_real_worker(native, monkeypatch, error):
    app, _engine, main = native
    panel = main.consulted
    original = panel._guide_admitted_seq
    old_started, release_old, old_posted, new_posted = (threading.Event() for _ in range(4))
    actual_compute = panel._compute_guide
    calls, receipts = [], []
    guide_name = panel._view("guide")

    def controlled(*args, **kwargs):
        calls.append(args[2])
        if len(calls) == 1:
            value = actual_compute(*args, **kwargs)
            old_started.set()
            assert release_old.wait(10)
            return value
        raise error

    def deliver(name, result):
        main._deliver_view(name, result)
        if name == guide_name:
            receipts.append(result)
            (old_posted if len(receipts) == 1 else new_posted).set()

    worker = ViewWorker(deliver, thread_name="synthetic-guide-current-error")
    main.views = worker
    monkeypatch.setattr(panel, "_compute_guide", controlled)
    try:
        panel.refresh_guide()
        assert old_started.wait(10)
        a1_seq = panel._guide_seq
        i18n.install("en")
        panel.refresh_guide()
        i18n.install("fr")
        panel.refresh_guide()
        a2_seq = panel._guide_seq
        release_old.set()
        assert old_posted.wait(10) and new_posted.wait(10)
        assert isinstance(receipts[1], dict) and receipts[1]["seq"] == a2_seq
        assert receipts[1]["cache_context_generation"] == panel._cache_context_generation
        assert receipts[1]["error"] == ("UnprintableError" if isinstance(error, UnprintableError) else str(error))
        app.processEvents()
        assert panel._guide_admitted_seq == a2_seq != a1_seq != original
        assert panel._cache_guide_pending is None
        assert not panel._cache_commands_current
    finally:
        release_old.set()
        main.views = None
        worker.stop()
        assert not worker._thread.is_alive()
        i18n.install("fr")


@pytest.mark.parametrize("second_already_queued", (True, False))
def test_unidentified_raw_worker_failure_preserves_sheet_until_poll_retry(native, monkeypatch, second_already_queued):
    app, _engine, main = native
    panel = main.consulted
    old_started, release_old, old_posted, new_started, release_new, new_posted = (threading.Event() for _ in range(6))
    actual_compute = panel._compute_guide
    calls, deliveries = [], []
    guide_name = panel._view("guide")
    original_documents = panel._documents
    original_admission = panel._guide_admitted_seq

    def controlled(*args, **kwargs):
        calls.append(args[2])
        value = actual_compute(*args, **kwargs)
        if len(calls) == 1:
            old_started.set()
            assert release_old.wait(10)
        else:
            new_started.set()
            assert release_new.wait(10)
        return value

    def deliver(name, result):
        if name == guide_name:
            deliveries.append(result)
            # The real bridge may receive a bare ViewWorker exception when an
            # unexpected exception escapes a computation before its envelope.
            main._deliver_view(name, RuntimeError("unidentified synthetic failure") if len(deliveries) == 1 else result)
            (old_posted if len(deliveries) == 1 else new_posted).set()
        else:
            main._deliver_view(name, result)

    worker = ViewWorker(deliver, thread_name="synthetic-guide-raw-error")
    main.views = worker
    monkeypatch.setattr(panel, "_compute_guide", controlled)
    try:
        panel.refresh_guide()
        assert old_started.wait(10)
        if second_already_queued:
            panel.refresh_guide()
            a2_seq = panel._guide_seq
        release_old.set()
        assert old_posted.wait(10)
        if second_already_queued:
            assert new_started.wait(10)
        app.processEvents()
        assert panel._documents is original_documents and panel._guide_admitted_seq == original_admission
        assert panel._guide_stale and not panel._cache_commands_current
        assert len(calls) == (2 if second_already_queued else 1)  # no immediate retry loop
        if not second_already_queued:
            main.tabs.setCurrentWidget(panel)
            main.refresh_periodic()
            assert new_started.wait(10)
            a2_seq = panel._guide_seq
        assert panel._cache_guide_pending[2] == a2_seq
        release_new.set()
        assert new_posted.wait(10)
        app.processEvents()
        assert panel._guide_admitted_seq == a2_seq and not panel._guide_stale
    finally:
        release_old.set()
        release_new.set()
        main.views = None
        worker.stop()
        assert not worker._thread.is_alive()
