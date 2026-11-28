# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""A cache owner must not admit a reply from an earlier market context."""

from __future__ import annotations

import threading

import pytest

from emerit import i18n, market_selection
from emerit.app.qt import ViewWorker
from tests import test_sheet_cache_qt as cache_cases

native = cache_cases.native
source_native = cache_cases.source_native


@pytest.mark.parametrize("section", ("recap", "here_gauge", "here_focus"))
def test_local_reply_before_a_selection_aba_cannot_replace_current_data(native, monkeypatch, section):
    _app, _engine, main = native
    panel = main.consulted
    original_key = panel._cache_active_key
    assert original_key is not None and panel._cache_projection_key() == original_key
    start_generation = panel._cache_context_generation
    delivered = []
    callbacks = []
    monkeypatch.setattr(main, "_request_view", lambda _name, compute, apply: callbacks.append((compute, apply)))
    panel._request_cached_local("synthetic-held-reply", section, original_key.address, lambda: None, delivered.append)
    assert len(callbacks) == 1

    original_stamp = main._market_selection_stamp
    revision = int(original_stamp.split(":")[1])
    changed = market_selection.Snapshot({original_key.address: {42}}, revision + 1)
    returned = market_selection.Snapshot({}, revision + 2)
    assert main._receive_market_selection_stamp(changed.stamp)
    assert not panel._cache_commands_current
    assert main._receive_market_selection_stamp(returned.stamp)
    assert panel._cache_context_generation == start_generation + 2
    assert panel._cache_active_key == original_key
    assert panel._cache_projection_key() != original_key

    compute, receive = callbacks[0]
    receive(compute())
    assert delivered == []
    assert panel._cache_active_key == original_key


def test_repeating_the_identical_selection_does_not_wake_a_clean_sheet(native, monkeypatch):
    app, _engine, main = native
    panel = main.consulted
    app.processEvents()
    before_generation = panel._cache_context_generation
    calls = []
    monkeypatch.setattr(panel, "refresh_guide", lambda: calls.append("guide"))
    assert main._receive_market_selection_stamp(main._market_selection_stamp)
    app.processEvents()
    assert panel._cache_context_generation == before_generation
    assert calls == []


def test_local_reply_before_a_language_aba_is_refused_even_when_the_key_returns(native, monkeypatch):
    _app, _engine, main = native
    panel = main.consulted
    original_key = panel._cache_active_key
    assert original_key is not None and panel._cache_projection_key() == original_key
    panel._observe_cache_context(original_key)
    callbacks = []
    delivered = []
    monkeypatch.setattr(main, "_request_view", lambda _name, compute, apply: callbacks.append((compute, apply)))
    panel._request_cached_local("synthetic-held-reply", "recap", original_key.address, lambda: None, delivered.append)
    held_compute, held_receive = callbacks[0]
    generation = panel._cache_context_generation

    i18n.install("en")
    panel.refresh_guide()
    assert panel._cache_projection_key() != original_key
    i18n.install("fr")
    panel.refresh_guide()
    assert panel._cache_projection_key() == original_key
    assert panel._cache_active_key == original_key
    assert panel._cache_context_generation == generation + 2

    held_receive(held_compute())
    assert delivered == []


@pytest.mark.parametrize("section", ("recap", "here_gauge", "here_focus"))
@pytest.mark.parametrize("old_raises", (False, True))
@pytest.mark.parametrize("current_raises", (False, True))
def test_queued_worker_reply_cannot_be_delivered_to_a_new_context_callback(native, section, old_raises, current_raises):
    app, _engine, main = native
    panel = main.consulted
    original = panel._cache_active_key
    assert original is not None and main.views is None
    posted = threading.Event()
    completed = threading.Event()
    old_applied = []
    new_applied = []
    deliveries = []

    def deliver(name, result):
        main._deliver_view(name, result)
        deliveries.append(name)
        (posted if len(deliveries) == 1 else completed).set()

    worker = ViewWorker(deliver, thread_name="synthetic-cache-receipt")
    main.views = worker
    try:

        def old_compute():
            if old_raises:
                raise RuntimeError("synthetic previous-context failure")
            return {"synthetic": "previous"}

        panel._request_cached_local("synthetic-cache-held", section, original.address, old_compute, old_applied.append)
        assert posted.wait(5)  # The real worker has queued K1; Qt has not yet processed it.

        i18n.install("en")
        main.views = None
        try:
            panel.refresh_guide()  # The normal owner admits the K2 guide synchronously.
        finally:
            main.views = worker
        assert panel._cache_active_key is not None and panel._cache_active_key != original
        assert panel._cache_active_key == panel._cache_projection_key()

        def new_compute():
            if current_raises:
                raise RuntimeError("synthetic current-context failure")
            return {"synthetic": "current"}

        panel._request_cached_local("synthetic-cache-held", section, original.address, new_compute, new_applied.append)
        assert completed.wait(5)  # Both replies are queued before the real Qt bridge dispatch.
        app.processEvents()
        assert old_applied == []
        if current_raises:
            assert len(new_applied) == 1 and isinstance(new_applied[0], RuntimeError)
            assert str(new_applied[0]) == "synthetic current-context failure"
        else:
            assert new_applied == [{"synthetic": "current"}]
    finally:
        main.views = None
        worker.stop()
        assert not worker._thread.is_alive()
        i18n.install("fr")
