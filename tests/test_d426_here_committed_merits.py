"""Local personal recap follows durable merits without waiting for a guide."""

from __future__ import annotations

import json
import threading
import time
from datetime import timedelta

import pytest

from emerit import i18n
from emerit.app.sheet_cache import ProjectionKey
from emerit.app.system_sheet import SystemSheet
from emerit.journal.tailer import JournalTailer
from tests.test_committed_merits import NOW, anchor, commit, event, submit
from tests.test_committed_merits import counter_engine as counter_engine
from tests.test_committed_merits_qt import native_counter as native_counter
from tests.test_committed_merits_qt import pump
from tests.test_here_recap_context import deliver, harness


@pytest.mark.parametrize("ui,client", [("fr", "en"), ("en", "fr")])
def test_pending_second_and_unsettled_read_keep_waiting(ui, client, monkeypatch):
    key = ProjectionKey(42, "unit", language=ui, terms_language=client)
    owner, queue, seen = harness(monkeypatch, key=key)
    now = [NOW]
    owner.engine.clock = lambda: now[0]
    owner._here_merits_eligible_at = NOW + timedelta(seconds=1)
    raw = {
        "address": 42,
        "period": "tick",
        "end": "2026-10-16T10:00:02Z",
        "system": {"total_merits": 4},
        "settled": True,
    }
    owner.engine.activity_here = lambda *_args: raw
    owner.refresh_here(force=True, recap_only=True)
    deliver(owner, queue.pending.pop("unit:here")())
    assert owner.results == [] and seen == [] and owner._here_stale
    now[0] += timedelta(seconds=1)
    raw["settled"] = False
    owner.refresh_here(force=True, recap_only=True)
    deliver(owner, queue.pending.pop("unit:here")())
    assert owner.results == [] and seen == [] and owner._here_stale
    raw["settled"] = True
    owner.refresh_here(force=True, recap_only=True)
    deliver(owner, queue.pending.pop("unit:here")())
    assert len(seen) == 1 and seen[0][1].code == ui and seen[0][2] == client
    assert len(owner.results) == 1 and owner._here_merits_eligible_at is None


def test_commit_revokes_an_older_recap_packet(monkeypatch):
    key = ProjectionKey(42, "unit", language="en", terms_language="fr")
    owner, queue, seen = harness(monkeypatch, key=key)
    owner.refresh_here(force=True, recap_only=True)
    old = queue.pending.pop("unit:here")()
    owner.main.sheet_cache.invalidate(None, sections=("recap",))
    deliver(owner, old)
    assert owner.results == [] and seen == [] and owner._here_stale
    owner.refresh_here(force=True, recap_only=True)
    deliver(owner, queue.pending.pop("unit:here")())
    assert len(owner.results) == 1 and len(seen) == 1


def test_a_loading_target_changed_before_delivery_cannot_paint_the_old_result(monkeypatch):
    owner, queue, seen = harness(monkeypatch, key=None)
    target = [42]
    owner._here_recap_target = lambda: target[0]
    owner.refresh_here(force=True, recap_only=True, target_address=42)
    old = queue.pending.pop("unit:here")()
    target[0] = 43
    deliver(owner, old)
    assert owner.results == [] and seen == []


def test_a_snapshot_started_before_the_boundary_is_refused_even_if_delivered_later(monkeypatch):
    owner, queue, seen = harness(monkeypatch, key=None)
    now = [NOW]
    owner.engine.clock = lambda: now[0]
    owner._here_merits_eligible_at = NOW + timedelta(seconds=1)
    owner.engine.activity_here = lambda *_args: {
        "address": 42,
        "period": "tick",
        "end": "2026-10-16T10:00:02Z",
        "settled": True,
    }
    owner.refresh_here(force=True, recap_only=True)
    old = queue.pending.pop("unit:here")()
    now[0] += timedelta(seconds=2)
    deliver(owner, old)
    assert owner.results == [] and seen == [] and owner._here_stale
    assert owner._here_merits_eligible_at == NOW + timedelta(seconds=1)
    owner.refresh_here(force=True, recap_only=True)
    deliver(owner, queue.pending.pop("unit:here")())
    assert len(owner.results) == len(seen) == 1 and owner._here_merits_eligible_at is None


def test_the_canonical_open_period_end_must_also_cover_the_eligible_second(monkeypatch):
    owner, queue, seen = harness(monkeypatch, key=None)
    owner.engine.clock = lambda: NOW + timedelta(seconds=2)
    owner._here_merits_eligible_at = NOW + timedelta(seconds=1)
    raw = {"address": 42, "period": "tick", "end": "2026-10-16T10:00:00Z", "settled": True}
    owner.engine.activity_here = lambda *_args: raw
    owner.refresh_here(force=True, recap_only=True)
    deliver(owner, queue.pending.pop("unit:here")())
    assert owner.results == [] and seen == [] and owner._here_stale
    raw["end"] = "2026-10-16T10:00:02Z"
    owner.refresh_here(force=True, recap_only=True)
    deliver(owner, queue.pending.pop("unit:here")())
    assert len(owner.results) == len(seen) == 1


@pytest.mark.parametrize("ui,expected", [("fr", "calcul…"), ("en", "computing…")])
def test_waiting_uses_the_sheet_language_not_the_global_language(ui, expected, monkeypatch):
    key = ProjectionKey(42, "unit", language=ui, terms_language="fr")
    owner, _queue, _seen = harness(monkeypatch, key=key)
    before = i18n.current()
    try:
        i18n.install("en" if ui == "fr" else "fr")
        SystemSheet._show_here_pending(owner)
        assert owner.results[-1]["empty"] == expected
    finally:
        i18n.install(before)


def test_a_current_reader_failure_stays_explicit_while_waiting(monkeypatch):
    key = ProjectionKey(42, "unit", language="en", terms_language="fr")
    owner, queue, seen = harness(monkeypatch, key=key)
    owner.engine.clock = lambda: NOW
    owner._here_merits_eligible_at = NOW + timedelta(seconds=1)

    def fail(*_args):
        raise RuntimeError("Synthetic local failure")

    owner.engine.activity_here = fail
    owner.refresh_here(force=True, recap_only=True)
    deliver(owner, queue.pending.pop("unit:here")())
    assert seen == [] and "Synthetic local failure" in owner.results[-1]["empty"]
    assert owner.results[-1]["total"] == ""


def test_a_closed_period_is_admitted_by_read_time_not_its_end(monkeypatch):
    owner, queue, seen = harness(monkeypatch, key=None)
    owner.period = "previous"
    owner.engine.clock = lambda: NOW + timedelta(seconds=2)
    owner._here_key = owner._here_key_for(42)
    owner._here_merits_eligible_at = NOW + timedelta(seconds=1)
    owner.engine.activity_here = lambda *_args: {
        "address": 42,
        "period": "previous",
        "end": "2020-01-01T00:00:00Z",
        "settled": True,
    }
    owner.refresh_here(force=True, recap_only=True)
    deliver(owner, queue.pending.pop("unit:here")())
    assert len(seen) == len(owner.results) == 1


def test_a_warm_cached_recap_cannot_replace_pending_with_an_old_number(monkeypatch):
    key = ProjectionKey(42, "unit", language="en", terms_language="fr")
    owner, queue, _seen = harness(monkeypatch, key=key)
    owner.refresh_here(force=True, recap_only=True)
    deliver(owner, queue.pending.pop("unit:here")())
    owner.main.sheet_cache.invalidate(None, sections=("recap",))
    cached = owner.main.sheet_cache.get(key, "recap", allow_dirty=True)
    assert cached is not None and cached.dirty and owner.results[-1]["total"] == "Synthetic rendered total"
    owner._here_merits_eligible_at = NOW + timedelta(seconds=1)
    owner._restore_cached_recap()
    assert owner.results[-1]["empty"] == "computing…" and owner.results[-1]["total"] == ""
    assert owner._here_stale and owner.main.sheet_cache.get(key, "recap", allow_dirty=True) == cached


def test_recap_only_keeps_later_guide_gauge_and_focus_refresh(monkeypatch):
    key = ProjectionKey(42, "unit", language="en", terms_language="fr")
    owner, queue, _seen = harness(monkeypatch, key=key)
    owner.refresh_here(force=True, recap_only=True)
    assert set(queue.pending) == {"unit:here"} and owner._here_auxiliary_due
    owner.refresh_here()
    assert set(queue.pending) == {"unit:here", "unit:here_gauge", "unit:here_focus"}
    assert not owner._here_auxiliary_due


@pytest.mark.parametrize("field,value", [("address", 43), ("period", "7d")])
def test_other_context_cannot_consume_the_waiting_boundary(field, value, monkeypatch):
    owner, _queue, seen = harness(monkeypatch, key=None)
    owner.engine.clock = lambda: NOW + timedelta(seconds=2)
    owner._here_merits_eligible_at = NOW + timedelta(seconds=1)
    raw = {"address": 42, "period": "tick", "settled": True}
    raw[field] = value
    owner._apply_here(raw)
    assert owner._here_merits_eligible_at == NOW + timedelta(seconds=1)
    assert owner.results == [] and seen == []


def test_actual_commit_refreshes_visible_recap_while_guide_is_blocked(native_counter, monkeypatch):
    app, main, engine = native_counter
    sheet = main.here
    main.tabs.blockSignals(True)
    main.tabs.setCurrentWidget(sheet)
    main.tabs.blockSignals(False)
    initial = commit(
        engine,
        [
            event("Location", -70, SystemAddress=17, StarSystem="Synthetic merits"),
            anchor(),
            event("PowerplayMerits", MeritsGained=100, TotalMerits=1100),
        ],
        name="Journal.local.baseline.log",
    )
    engine._on_rows(initial)
    pump(app, lambda: sheet.guide_address == 17 and sheet._loading is None, timeout=35)
    main._cancel_merits_retry()
    now = [NOW]
    engine.clock = lambda: now[0]
    received = []
    original = engine.activity_here
    hold_first = [False]
    early_entered, early_release = threading.Event(), threading.Event()

    def read(period, address):
        result = original(period, address)
        received.append((threading.current_thread().name, result))
        if hold_first[0]:
            hold_first[0] = False
            early_entered.set()
            assert early_release.wait(8)
        return result

    monkeypatch.setattr(engine, "activity_here", read)
    sheet.refresh_here(force=True, recap_only=True)
    pump(app, lambda: bool(received), timeout=20)
    entered, release = threading.Event(), threading.Event()

    def blocked_guide():
        entered.set()
        assert release.wait(30)
        return None

    main.guide_views.request("synthetic_blocked_guide", blocked_guide)
    assert entered.wait(5)
    before = len(received)
    try:
        ticket, rows = submit(
            engine,
            [event("PowerplayMerits", 0, MeritsGained=70, TotalMerits=1170)],
            name="Journal.local.new.log",
        )
        engine._on_rows(rows)
        assert engine.writer.barrier(10) and ticket.wait(0)
        pump(app, lambda: main._merits_retry_armed_for is not None, timeout=5)
        assert sheet.here_total.text() == "calcul…"
        assert not release.is_set()
        hold_first[0] = True
        pump(app, early_entered.is_set, timeout=10)
        now[0] = NOW + timedelta(seconds=1, milliseconds=1)
        pump(app, lambda: not main._merits_retry.isActive(), timeout=5)
        early_release.set()
        pump(app, lambda: len(received) > before + 1 and sheet._here_merits_eligible_at is None, timeout=20)
        assert now[0] > NOW + timedelta(seconds=1)
        assert received[-1][0] == "emerit-here-recap"
        assert received[-1][1]["settled"] is True
        assert received[-1][1]["system"]["total_merits"] == 170
        assert "170" in sheet.here_total.text() and not release.is_set()
        assert main.merits_views is not main.here_recap_views
    finally:
        early_release.set()
        release.set()


def test_hidden_recap_waits_for_return_and_bursts_are_coalesced(native_counter, monkeypatch):
    app, main, engine = native_counter
    sheet = main.here
    main.tabs.setCurrentWidget(sheet)
    initial = commit(
        engine,
        [
            event("Location", -70, SystemAddress=17, StarSystem="Synthetic merits"),
            anchor(),
            event("PowerplayMerits", MeritsGained=100, TotalMerits=1100),
        ],
        name="Journal.local.hidden.log",
    )
    engine._on_rows(initial)
    pump(app, lambda: sheet.guide_address == 17 and sheet._loading is None, timeout=35)
    main.tabs.setCurrentWidget(main.settings_page)
    app.processEvents()
    main.coalesce.stop()
    main.pending.clear()
    main._cancel_merits_retry()
    now = [NOW]
    engine.clock = lambda: now[0]
    requested = []
    original = main._request_here_recap

    def record(name, compute, apply):
        requested.append(name)
        original(name, compute, apply)

    monkeypatch.setattr(main, "_request_here_recap", record)
    for _ in range(3):
        main.on_engine_event("merits_committed", {"revision": 1})
    assert sheet._here_stale and "here_merits" in main.pending
    assert sum(name == "here_merits" for name in main.pending) == 1
    deadline = time.monotonic() + 0.8
    while time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert requested == []
    now[0] = NOW + timedelta(seconds=1, milliseconds=1)
    main.tabs.setCurrentWidget(sheet)
    pump(app, lambda: bool(requested) and sheet._here_merits_eligible_at is None, timeout=20)
    assert requested[0] == sheet._view("here")


def test_owned_recap_worker_stops_with_the_window(native_counter):
    _app, main, _engine = native_counter
    worker = main.here_recap_views
    assert worker is not None and worker._thread.is_alive()
    main.stop_views()
    assert not worker._thread.is_alive()


def test_unrelated_stale_recap_keeps_its_existing_cadence(native_counter, monkeypatch):
    app, main, _engine = native_counter
    sheet = main.here
    sheet._here_stale = True
    sheet._here_merits_eligible_at = None
    sheet._guide_stale = False
    sheet._guide_requested_at = time.monotonic()
    monkeypatch.setattr(sheet, "_here_recap_target", lambda: 17)
    monkeypatch.setattr(sheet, "refresh_observed_banner", lambda: None)
    calls = []
    monkeypatch.setattr(sheet, "refresh_here", lambda *args, **kwargs: calls.append((args, kwargs)))
    main.tabs.blockSignals(True)
    main.tabs.setCurrentWidget(sheet)
    main.tabs.blockSignals(False)
    main.refresh_periodic()
    assert calls == []
    main.tabs.setCurrentWidget(main.settings_page)
    main.pending.clear()
    main.tabs.setCurrentWidget(sheet)
    app.processEvents()
    assert calls == [] and "here_merits" not in main.pending


def test_real_journal_refreshes_new_system_while_its_guide_is_loading(native_counter, monkeypatch):
    app, main, engine = native_counter
    sheet = main.here
    main.tabs.setCurrentWidget(sheet)
    initial = commit(
        engine,
        [
            event("Location", -70, SystemAddress=17, StarSystem="Synthetic A"),
            anchor(),
            event("PowerplayMerits", MeritsGained=100, TotalMerits=1100),
        ],
        name="Journal.local.a.log",
    )
    engine._on_rows(initial)
    pump(app, lambda: sheet.guide_address == 17 and sheet._loading is None, timeout=35)
    main._cancel_merits_retry()
    now = [NOW]
    engine.clock = lambda: now[0]
    entered, release = threading.Event(), threading.Event()

    def blocked_guide():
        entered.set()
        assert release.wait(30)
        return None

    # The cold local guide now has its own reader, independently of full history.
    assert main.mining_guide_views is not None
    main.mining_guide_views.request("synthetic_blocked_guide_b", blocked_guide)
    assert entered.wait(5)
    path = engine.settings.journal_dir / "Journal.local.b.log"
    path.write_text(
        "\n".join(
            json.dumps(row)
            for row in [
                event("Location", -6, SystemAddress=18, StarSystem="Synthetic B"),
                event("PowerplayMerits", -5, MeritsGained=70, TotalMerits=1170),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    tailer = JournalTailer(
        engine.settings,
        engine.writer,
        clock=engine.clock,
        on_rows=engine._on_rows,
        on_committed=engine._on_fleet_committed,
    )
    try:
        assert tailer.run_once() == 2
        ticket = tailer._pending_files[path.name].ticket
        assert engine.writer.barrier(10) and ticket.wait(0)
        pump(app, lambda: sheet._loading is not None and sheet._loading[0] == 18, timeout=10)
        assert sheet.guide_address == 17 and not release.is_set()
        now[0] = NOW + timedelta(seconds=1, milliseconds=1)
        main._retry_committed_merits()
        pump(app, lambda: "70" in sheet.here_total.text(), timeout=10)
        assert sheet._loading is not None and sheet._loading[0] == 18
        assert sheet._here_key[:2] == (18, sheet.here_period()) and not release.is_set()
        requests = []
        original = engine.activity_here

        def record_period(period, address):
            requests.append((period, address))
            return original(period, address)

        monkeypatch.setattr(engine, "activity_here", record_period)
        index = sheet.here_period_box.findData("7d")
        assert index >= 0
        sheet.here_period_box.setCurrentIndex(index)
        pump(app, lambda: ("7d", 18) in requests and sheet._here_key[:2] == (18, "7d"), timeout=10)
        assert ("7d", 17) not in requests and sheet._loading[0] == 18 and not release.is_set()
    finally:
        release.set()


def test_late_recap_result_cannot_paint_after_stop(native_counter):
    app, main, _engine = native_counter
    worker = main.here_recap_views
    assert worker is not None
    entered, release = threading.Event(), threading.Event()
    applied = []

    def compute():
        entered.set()
        assert release.wait(20)
        return "Synthetic late result"

    main._request_here_recap("synthetic_late_recap", compute, applied.append)
    assert entered.wait(5)
    try:
        main.stop_views()
        assert worker._thread.is_alive()
        main._request_here_recap("must_not_start_after_stop", compute, applied.append)
        assert "must_not_start_after_stop" not in main._appliers
        release.set()
        pump(app, lambda: not worker._thread.is_alive(), timeout=10)
        app.processEvents()
        assert applied == []
    finally:
        release.set()
