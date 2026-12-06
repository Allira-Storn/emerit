# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""The canonical personal counter updates independently of an in-flight system guide."""

from __future__ import annotations

import json
import threading
import time
from datetime import UTC, datetime, timedelta
from itertools import product

import pytest

from emerit.app.qt import MainWindow, ViewWorker
from emerit.journal.tailer import JournalTailer
from emerit.powerplay import cycle_id, iso_utc
from tests.test_committed_merits import NOW, anchor, commit, event
from tests.test_committed_merits import counter_engine as counter_engine
from tests.test_destinations_reader_receipt_20261111 import published as published
from tests.test_ship_roles_engine import owner as owner


@pytest.fixture
def native_counter(counter_engine, monkeypatch, request):
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtGui import QFont, QPalette
    from PySide6.QtWidgets import QApplication
    from shiboken6 import isValid

    from emerit import i18n
    from emerit.app import theme
    from tests.test_ranking_freshness_reflow import _apply_palette

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    previous_font, previous_palette = QFont(app.font()), QPalette(app.palette())
    previous_language = i18n.current()
    language, shade, width = getattr(request, "param", ("fr", "light", 1520))
    try:
        app.setFont(QFont("Segoe UI", 9))
        i18n.install(language)
        _apply_palette(app, shade == "dark")
        colors = theme.DARK if shade == "dark" else theme.LIGHT
        assert theme.is_dark(app) == (shade == "dark")

        def check_roles(palette):
            for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive, QPalette.ColorGroup.Disabled):
                for role in (QPalette.ColorRole.Window, QPalette.ColorRole.Base, QPalette.ColorRole.Button):
                    assert palette.color(group, role).name() == colors.card
                for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
                    assert palette.color(group, role).name() == colors.text

        check_roles(app.palette())
        engine = counter_engine
        engine._job_role_context()
        main = MainWindow(engine, engine.settings, background_views=True)
        try:
            main.resize(width, 800)
            main.timer.stop()
            main.tabs.setCurrentWidget(main.settings_page)
            main.show()
            main.refresh_context()
            pump(app, lambda: main._context is not None and main._committed_merits is not None)
            check_roles(main.context_bar.merits.palette())
            assert main.context_bar.palette().color(QPalette.ColorRole.Window).name() == colors.card
            yield app, main, engine
        finally:
            main.coalesce.stop()
            main._ground_settle.stop()
            main.stop_views()
            assert not main.merits_views._thread.is_alive()
            engine.unsubscribe(main.listener)
            main.quitting = True
            main.close()
            main.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()
            assert not isValid(main)
    finally:
        app.setPalette(previous_palette)
        app.setFont(previous_font)
        i18n.install(previous_language)


def pump(app, predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.001)
    app.processEvents()
    assert predicate(), "the expected bounded UI update did not arrive"


def test_real_journal_commit_updates_the_counter_while_a_guide_is_still_blocked(native_counter, record_property):
    app, main, engine = native_counter
    entered, release = threading.Event(), threading.Event()
    committed_at = []
    guide_finished = []

    def long_guide():
        entered.set()
        assert release.wait(5)
        guide_finished.append(True)
        return engine.guide()

    main._request_view("synthetic_long_guide", long_guide, lambda _data: None)
    assert entered.wait(2)
    main.context_bar.search.setText("keep this search")
    main.context_bar.search.setFocus()
    app.processEvents()
    before_focus = app.focusWidget()
    before_page = main.tabs.currentWidget()

    def observer(kind, _data):
        if kind == "merits_committed":
            committed_at.append(time.perf_counter())

    engine.subscribe(observer)
    path = engine.settings.journal_dir / "Journal.counter.native.log"
    path.write_text(
        "\n".join(
            json.dumps(values) for values in [anchor(), event("PowerplayMerits", MeritsGained=100, TotalMerits=1100)]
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
    submitted = time.perf_counter()
    try:
        assert tailer.run_once() == 2
        ticket = tailer._pending_files[path.name].ticket
        assert ticket.accepted and engine.writer.barrier(10) and ticket.wait(0)
        pump(app, lambda: main.context_bar.merits.text() == "100 mérites ce cycle")
        displayed_at = time.perf_counter()
        assert committed_at and not guide_finished
        after_commit_ms = (displayed_at - committed_at[0]) * 1000
        record_property("post_commit_ms", round(after_commit_ms, 3))
        record_property("manual_collect_and_display_ms", round((displayed_at - submitted) * 1000, 3))
        assert after_commit_ms < 500
        assert main.tabs.currentWidget() is before_page and app.focusWidget() is before_focus
        assert main.context_bar.search.text() == "keep this search"
        assert engine.merits_revision == 1 and not engine.scheduler.get("derive").running
    finally:
        release.set()
        engine.unsubscribe(observer)
    pump(app, lambda: bool(guide_finished))


def test_one_complete_native_counter_gate_before_the_geometry_matrix(
    native_counter, monkeypatch, tmp_path, record_property
):
    from PySide6.QtCore import QEvent, QObject, Qt, QTimer
    from PySide6.QtTest import QTest

    app, main, engine = native_counter
    entered, release = threading.Event(), threading.Event()
    guide_finished, commits, replies, eligible_at = [], [], [], []
    painted_at = {100: [], 170: []}

    class PaintObserver(QObject):
        def eventFilter(self, watched, observed):
            if observed.type() == QEvent.Type.Paint:
                for count in painted_at:
                    if watched.text() == f"{count} mérites ce cycle":
                        painted_at[count].append(time.perf_counter())
            return False

    observer = PaintObserver(main)
    main.context_bar.merits.installEventFilter(observer)

    def long_guide():
        entered.set()
        assert release.wait(8)
        guide_finished.append(True)
        return engine.guide()

    def receive_commit(kind, data):
        if kind == "merits_committed":
            commits.append((data["revision"], time.perf_counter()))

    engine.subscribe(receive_commit)
    main._request_view("synthetic_complete_long_guide", long_guide, lambda _data: None)
    assert entered.wait(2)
    path = engine.settings.journal_dir / "Journal.counter.complete_gate.log"
    path.write_text(
        "\n".join(
            json.dumps(values) for values in [anchor(), event("PowerplayMerits", MeritsGained=100, TotalMerits=1100)]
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
        first_ticket = tailer._pending_files[path.name].ticket
        assert engine.writer.barrier(10) and first_ticket.wait(0)
        pump(app, lambda: main._committed_merits["revision"] == 1 and bool(painted_at[100]))
        first_paint_ms = (painted_at[100][0] - commits[0][1]) * 1000
        assert not guide_finished and main._committed_merits["merits"] == 100

        now = [NOW.replace(microsecond=500000)]
        engine.clock = lambda: now[0]
        original_counter = engine.committed_merits
        original_schedule = main._schedule_merits_retry
        advance_clock = QTimer(main)
        advance_clock.setSingleShot(True)

        def advance():
            now[0] = NOW + timedelta(seconds=1, milliseconds=1)
            eligible_at.append(time.perf_counter())

        def read():
            data = original_counter()
            replies.append(data)
            return data

        def schedule():
            original_schedule()
            remaining = main._merits_retry.remainingTime()
            assert remaining > 0
            advance_clock.start(max(1, remaining - 100))

        advance_clock.timeout.connect(advance)
        monkeypatch.setattr(engine, "committed_merits", read)
        monkeypatch.setattr(main, "_schedule_merits_retry", schedule)
        with path.open("a", encoding="utf-8") as journal:
            journal.write(json.dumps(event("PowerplayMerits", 0, MeritsGained=70, TotalMerits=1170)) + "\n")
        assert tailer.run_once() == 1
        second_ticket = tailer._pending_files[path.name].ticket
        assert engine.writer.barrier(10) and second_ticket.wait(0)
        pump(app, lambda: main._committed_merits["merits"] == 170 and bool(painted_at[170]))
        assert eligible_at and replies[0]["merits"] == 100 and len(replies) == 2
        second_paint_ms = (painted_at[170][0] - eligible_at[0]) * 1000
        assert [revision for revision, _stamp in commits] == [1, 2]
        assert not guide_finished and not main._merits_retry.isActive()
        image = tmp_path / "complete_counter_gate.png"
        assert main.grab().save(str(image))
        main.context_bar.merits.setFocus()
        assert main.context_bar.merits.hasFocus()
        QTest.keyClick(main.context_bar.merits, Qt.Key.Key_Space)
        app.processEvents()
        assert main.tabs.currentWidget() is main.squad_page and main.squad_page.current_tab() == "merits"
        record_property("post_commit_first_paint_ms", round(first_paint_ms, 3))
        record_property("post_eligibility_first_paint_ms", round(second_paint_ms, 3))
        record_property("native_space_opened_recap", True)
        record_property("guide_still_blocked_at_both_counts", True)
        record_property("capture", str(image))
        assert first_paint_ms < 500 and second_paint_ms < 500
    finally:
        release.set()
        engine.unsubscribe(receive_commit)
    pump(app, lambda: bool(guide_finished))


def test_a_late_normal_context_cannot_restore_older_merits(native_counter):
    app, main, engine = native_counter
    old = dict(engine.context())
    old["system"] = {"address": 17, "name": "Old position"}
    commit(engine, [anchor(), event("PowerplayMerits", MeritsGained=100, TotalMerits=1100)])
    pump(app, lambda: main._committed_merits["revision"] == 1)
    main._apply_context(old)
    assert main.context_bar.merits.text() == "100 mérites ce cycle"
    # The merit overlay does not reinstate a position from the fast reader.
    assert main._context["system"]["name"] == "Old position"
    assert main._context["merits_revision"] != 1


def test_a_correction_can_decrease_the_display_and_old_fast_replies_cannot_undo_it(native_counter):
    app, main, engine = native_counter
    commit(engine, [anchor(), event("PowerplayMerits", -30, MeritsGained=100, TotalMerits=1100)])
    pump(app, lambda: main.context_bar.merits.text() == "100 mérites ce cycle")
    old = dict(main._committed_merits)
    commit(engine, [event("PowerplayMerits", -20, MeritsGained=50, TotalMerits=1050)], "Journal.counter.02.log")
    pump(app, lambda: main.context_bar.merits.text() == "50 mérites ce cycle")
    main._apply_committed_merits(old)
    assert main.context_bar.merits.text() == "50 mérites ce cycle"


def test_the_same_second_gain_converges_without_another_journal_event(native_counter, monkeypatch, record_property):
    from PySide6.QtCore import QEvent, QObject, Qt, QTimer
    from PySide6.QtTest import QTest

    app, main, engine = native_counter
    now = [NOW.replace(microsecond=500000)]
    engine.clock = lambda: now[0]
    original = engine.committed_merits
    replies, eligible_at, phases, painted_at = [], [], [], []
    original_apply = main._apply_committed_merits
    original_connection = engine._read

    class PaintObserver(QObject):
        def eventFilter(self, watched, observed):
            if (
                observed.type() == QEvent.Type.Paint
                and watched is main.context_bar.merits
                and watched.text() == "100 mérites ce cycle"
            ):
                painted_at.append(time.perf_counter())
                phases.append(("counter_paint", painted_at[-1]))
            return False

    observer = PaintObserver(main)
    main.context_bar.merits.installEventFilter(observer)

    def read_connection():
        phases.append(("connection_open_start", time.perf_counter()))
        conn = original_connection()
        phases.append(("connection_open_end", time.perf_counter()))
        conn.set_trace_callback(lambda statement: phases.append(("sql", time.perf_counter(), statement)))
        return conn

    def read():
        phases.append(("read_start", time.perf_counter()))
        data = original()
        phases.append(("read_end", time.perf_counter(), data))
        replies.append(data)
        return data

    def apply(data):
        phases.append(("apply_start", time.perf_counter(), data))
        original_apply(data)
        phases.append(("apply_end", time.perf_counter(), main._committed_merits))

    def advance():
        now[0] = NOW + timedelta(seconds=1, milliseconds=1)
        eligible_at.append(time.perf_counter())
        phases.append(("eligible", eligible_at[-1]))

    monkeypatch.setattr(engine, "committed_merits", read)
    monkeypatch.setattr(engine, "_read", read_connection)
    monkeypatch.setattr(main, "_apply_committed_merits", apply)
    advance_clock = QTimer(main)
    advance_clock.setSingleShot(True)
    advance_clock.timeout.connect(advance)
    original_arm = main._arm_merits_retry

    def arm(boundary, when):
        original_arm(boundary, when)
        phases.append(("armed", time.perf_counter(), main._merits_retry.remainingTime()))
        # Advance the explicit business clock before the real timer's own deadline,
        # relative to its actual admission, rather than before queued UI work.
        advance_clock.start(max(1, int((boundary - when).total_seconds() * 1000) - 100))

    monkeypatch.setattr(main, "_arm_merits_retry", arm)
    commit(engine, [anchor(), event("PowerplayMerits", 0, MeritsGained=100, TotalMerits=1100)])
    pump(app, lambda: main._committed_merits["merits"] == 100 and bool(painted_at))
    assert replies[0]["merits"] == 0 and len(replies) == 2 and eligible_at
    after_boundary_ms = (time.perf_counter() - eligible_at[0]) * 1000
    first_paint_ms = (painted_at[0] - eligible_at[0]) * 1000
    record_property("post_eligibility_ms", round(after_boundary_ms, 3))
    record_property("first_paint_after_eligibility_ms", round(first_paint_ms, 3))
    record_property("boundary_phases", json.dumps(phases))
    assert engine.merits_revision == 1
    assert not main._merits_retry.isActive() and main._merits_retry_after is None
    main.context_bar.merits.setFocus()
    assert main.context_bar.merits.hasFocus()
    QTest.keyClick(main.context_bar.merits, Qt.Key.Key_Space)
    app.processEvents()
    assert main.tabs.currentWidget() is main.squad_page and main.squad_page.current_tab() == "merits"
    record_property("native_space_opened_recap", True)
    assert first_paint_ms < 500


@pytest.mark.parametrize("offset", [0, -2])
def test_a_frozen_or_reversed_clock_does_not_rearm_or_poll(native_counter, monkeypatch, offset):
    from PySide6.QtTest import QTest

    app, main, engine = native_counter
    now = [NOW.replace(microsecond=900000)]
    engine.clock = lambda: now[0]
    original = engine.committed_merits
    reads = []

    def read():
        reads.append(now[0])
        return original()

    monkeypatch.setattr(engine, "committed_merits", read)
    commit(engine, [anchor(), event("PowerplayMerits", 0, MeritsGained=100, TotalMerits=1100)])
    pump(app, lambda: main._committed_merits["revision"] == 1)
    now[0] += timedelta(seconds=offset)
    QTest.qWait(180)
    app.processEvents()
    assert len(reads) == 1
    assert not main._merits_retry.isActive() and main._merits_retry_armed_for is None


def test_a_future_gain_is_still_excluded_after_the_single_retry(native_counter):
    app, main, engine = native_counter
    now = [NOW.replace(microsecond=900000)]
    engine.clock = lambda: now[0]
    commit(
        engine,
        [
            anchor(),
            event("PowerplayMerits", -2, MeritsGained=100, TotalMerits=1100),
            event("PowerplayMerits", 3, MeritsGained=50, TotalMerits=1150),
        ],
    )
    pump(app, lambda: main._committed_merits["revision"] == 1)
    assert main._committed_merits["merits"] == 100
    now[0] = NOW + timedelta(seconds=1, milliseconds=1)
    pump(app, lambda: not main._merits_retry.isActive())
    assert main._committed_merits["merits"] == 100 and engine.merits_revision == 1


def test_a_new_commit_during_a_read_is_received_by_the_latest_pending_read(native_counter, monkeypatch):
    app, main, engine = native_counter
    original = engine.committed_merits
    entered, release = threading.Event(), threading.Event()
    replies = []

    def read():
        result = original()
        if not entered.is_set():
            entered.set()
            assert release.wait(5)
        replies.append(result)
        return result

    monkeypatch.setattr(engine, "committed_merits", read)
    commit(engine, [anchor(), event("PowerplayMerits", -30, MeritsGained=100, TotalMerits=1100)])
    pump(app, entered.is_set)
    try:
        commit(engine, [event("PowerplayMerits", -20, MeritsGained=50, TotalMerits=1050)], "Journal.counter.02.log")
        pump(app, lambda: bool(main.merits_views._pending))
        with main.merits_views._lock:
            assert list(main.merits_views._pending) == ["committed_merits"]
    finally:
        release.set()
    pump(app, lambda: main.context_bar.merits.text() == "50 mérites ce cycle")
    assert len(replies) == 2 and replies[0]["revision"] == 1 and replies[1]["revision"] == 2


def test_same_revision_replies_are_ordered_by_horizon_in_both_directions(native_counter):
    _app, main, engine = native_counter
    following = NOW + timedelta(seconds=1, milliseconds=100)
    engine.clock = lambda: following
    older = {"revision": 0, "cycle": cycle_id(NOW), "at": iso_utc(NOW), "merits": 0}
    newer = {"revision": 0, "cycle": cycle_id(NOW), "at": iso_utc(following), "merits": 100}
    recent_context = {
        **main._context,
        "at": iso_utc(following),
        "merits_at": iso_utc(following),
        "merits_revision": 0,
        "merits": 100,
    }
    main._apply_context(recent_context)
    main._apply_committed_merits(older)
    assert main.context_bar.merits.text() == "100 mérites ce cycle"
    main._apply_committed_merits(newer)
    main._apply_committed_merits(older)
    assert main._committed_merits == newer and main.context_bar.merits.text() == "100 mérites ce cycle"
    main._apply_context({**recent_context, "at": iso_utc(NOW), "merits_at": iso_utc(NOW), "merits": 0})
    assert main._context["merits"] == 100 and main._context["merits_at"] == iso_utc(following)


def test_a_failed_or_unsettled_old_context_does_not_undo_a_correction(native_counter):
    app, main, engine = native_counter
    commit(engine, [anchor(), event("PowerplayMerits", -30, MeritsGained=100, TotalMerits=1100)])
    pump(app, lambda: main._committed_merits["revision"] == 1)
    old = {**engine.context(), "settled": False}
    commit(engine, [event("PowerplayMerits", -20, MeritsGained=50, TotalMerits=1050)], "Journal.counter.02.log")
    pump(app, lambda: main.context_bar.merits.text() == "50 mérites ce cycle")
    main._apply_context(ValueError("synthetic failed context"))
    main._apply_context(old)
    assert main.context_bar.merits.text() == "50 mérites ce cycle"


def test_the_tick_cancels_the_old_retry_and_never_restores_the_old_cycle(native_counter, monkeypatch):
    from PySide6.QtCore import QTimer

    app, main, engine = native_counter
    now = [datetime(2026, 10, 22, 6, 59, 59, 500000, tzinfo=UTC)]
    engine.clock = lambda: now[0]
    original = engine.committed_merits
    replies, cancelled = [], []

    def read():
        data = original()
        replies.append(data)
        return data

    def advance():
        now[0] = datetime(2026, 10, 22, 7, 0, 0, 100000, tzinfo=UTC)
        main.refresh_frame()
        cancelled.append(not main._merits_retry.isActive())

    monkeypatch.setattr(engine, "committed_merits", read)
    advance_clock = QTimer(main)
    advance_clock.setSingleShot(True)
    advance_clock.timeout.connect(advance)
    original_arm = main._arm_merits_retry

    def arm(boundary, when):
        original_arm(boundary, when)
        advance_clock.start(max(1, int((boundary - when).total_seconds() * 1000) - 100))

    monkeypatch.setattr(main, "_arm_merits_retry", arm)
    commit(
        engine,
        [anchor(), event("PowerplayMerits", timestamp=iso_utc(now[0]), MeritsGained=100, TotalMerits=1100)],
    )
    following_cycle = cycle_id(datetime(2026, 10, 22, 7, tzinfo=UTC))
    pump(app, lambda: main._committed_merits["cycle"] == following_cycle)
    assert cancelled == [True] and replies[0]["cycle"] != following_cycle
    main._apply_committed_merits(replies[0])
    assert main.context_bar.merits.text() == "0 mérite ce cycle"


@pytest.mark.parametrize("data", [None, ValueError("synthetic"), {}, {"revision": True}, {"merits": True}])
def test_invalid_fast_replies_keep_the_last_valid_counter(native_counter, data):
    _app, main, _engine = native_counter
    previous = main.context_bar.merits.text()
    main._apply_committed_merits(data)
    assert main.context_bar.merits.text() == previous


def test_an_old_cycle_reply_is_ignored_at_the_tick(native_counter):
    app, main, engine = native_counter
    previous = engine.committed_merits()
    following = NOW + timedelta(days=7)
    engine.clock = lambda: following
    main._apply_committed_merits(previous)
    main.refresh_frame()
    pump(app, lambda: main._committed_merits["cycle"] == cycle_id(following))
    assert main.context_bar.merits.text() == "0 mérite ce cycle"


def test_new_merits_schedule_the_visible_recap_without_waiting_for_the_periodic_timer(native_counter, monkeypatch):
    app, main, engine = native_counter
    main.tabs.setCurrentWidget(main.squad_page)
    main.squad_page.show_tab("merits")
    refreshed = []
    monkeypatch.setattr(main.squad_page, "refresh", lambda **kwargs: refreshed.append(kwargs))
    commit(engine, [anchor(), event("PowerplayMerits", MeritsGained=100, TotalMerits=1100)])
    pump(app, lambda: bool(refreshed))
    assert main.timer.isActive() is False and refreshed == [{"force": True}]


def test_hidden_recap_is_marked_stale_without_being_computed(native_counter, monkeypatch):
    app, main, engine = native_counter
    main.squad_page.stale = False
    monkeypatch.setattr(main.squad_page, "refresh", lambda **_kwargs: pytest.fail("hidden recap must not be computed"))
    commit(engine, [anchor(), event("PowerplayMerits", MeritsGained=100, TotalMerits=1100)])
    pump(app, lambda: main.squad_page.stale)
    main.flush_pending()


def test_the_independent_worker_coalesces_a_burst_to_the_latest_pending_read():
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    results = []

    def deliver(name, value):
        results.append((name, value))
        if len(results) == 2:
            finished.set()

    def held():
        entered.set()
        assert release.wait(5)
        return 0

    worker = ViewWorker(deliver, thread_name="synthetic-merits-coalescing")
    try:
        worker.request("committed_merits", held)
        assert entered.wait(2)
        for value in range(1, 101):
            worker.request("committed_merits", lambda value=value: value)
        with worker._lock:
            assert len(worker._pending) == 1
        release.set()
        assert finished.wait(2)
        assert results == [("committed_merits", 0), ("committed_merits", 100)]
    finally:
        release.set()
        worker.stop()
    assert not worker._thread.is_alive()


def test_stopping_views_rejects_queued_fast_results_and_new_requests(native_counter):
    _app, main, engine = native_counter
    previous = main.context_bar.merits.text()
    main.stop_views()
    main._apply_committed_merits({"revision": 0, "cycle": cycle_id(NOW), "at": iso_utc(NOW), "merits": 100})
    main._request_committed_merits()
    assert main.context_bar.merits.text() == previous and not main.merits_views._thread.is_alive()
    assert engine.merits_revision == 0


@pytest.mark.parametrize(
    "native_counter", list(product(("fr", "en"), ("light", "dark"), (944, 1520, 1920))), indirect=True
)
def test_the_updated_counter_keeps_its_geometry_and_keyboard_access(native_counter, request, tmp_path, record_property):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QPalette
    from PySide6.QtTest import QTest

    from tests.test_chip_grammar import _contrast

    app, main, engine = native_counter
    language, shade, width = request.node.callspec.params["native_counter"]
    app.processEvents()
    before_height = main.context_bar.height()
    commit(engine, [anchor(), event("PowerplayMerits", MeritsGained=123456789, TotalMerits=123457789)])
    pump(app, lambda: main._committed_merits["revision"] == 1)
    button = main.context_bar.merits
    assert main._committed_merits["merits"] == 123456789
    assert main.width() == width and main.context_bar.height() == before_height
    assert button.fontMetrics().horizontalAdvance(button.text()) < button.width()
    assert main.context_bar.search.geometry().right() <= main.context_bar.width()
    foreground = button.palette().color(QPalette.ColorRole.ButtonText)
    background = main.context_bar.palette().color(QPalette.ColorRole.Window)
    contrast = _contrast(foreground, background)
    assert contrast >= 4.5
    image = tmp_path / f"{language}_{shade}_{width}_committed_counter.png"
    assert main.grab().save(str(image))
    record_property("capture", str(image))
    record_property("counter_text", button.text())
    record_property("counter_width", button.width())
    record_property("bar_height", main.context_bar.height())
    record_property("counter_foreground", foreground.name())
    record_property("counter_background", background.name())
    record_property("counter_contrast", round(contrast, 3))
    button.setFocus()
    assert button.hasFocus()
    QTest.keyClick(button, Qt.Key.Key_Space)
    app.processEvents()
    assert main.tabs.currentWidget() is main.squad_page and main.squad_page.current_tab() == "merits"


def test_committed_outing_survives_late_reads_and_explains_replacement_and_refusal(published):
    """The committed selection stays visible away from its destination and after a delayed context reply."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QAccessible
    from PySide6.QtTest import QTest

    from emerit import i18n, trials
    from emerit.app.engine import AppEngine
    from tests.test_candidates import _omega
    from tests.test_destinations_first_paint_20261112 import native_window, wait_for
    from tests.test_destinations_periodic_bounded_20261116 import settle_current_page
    from tests.test_fleet import add

    engine, settings, proof = published
    with engine._job_lock:
        conn = engine._connection()
        events = add(conn, [("LoadGame", {"ShipID": 3}), ("Location", {"StarSystem": "Alpha", "SystemAddress": 100})])
        trials.rebuild(conn, settings, engine.rules)
        _omega(conn)
    engine.live.feed_rows(events)
    engine._job_role_context()

    def click_button(widget):
        assert widget.isEnabled() and widget.isVisible() and not widget.visibleRegion().isEmpty()
        assert QAccessible.queryAccessibleInterface(widget).text(QAccessible.Text.Name) == widget.text()
        QTest.mouseClick(widget, Qt.MouseButton.LeftButton)

    with native_window(published) as (main, engine, _, _):
        main.resize(944, 1009)
        main.show()
        settle_current_page(main, engine)
        main.refresh_context()
        wait_for(lambda: (main._context or {}).get("tracking_owner"))
        old = engine.context()
        assert old["system"]["name"] == "Alpha" and old["active_outing"] is None
        table = main.candidates_table
        follow = main.detail_panel.follow_button

        def select_destination(name):
            row = next(i for i, data in enumerate(main.visible_rows) if data["system_name"] == name)
            column = next(c for c in range(table.columnCount()) if not table.isColumnHidden(c))
            point = table.visualRect(table.model().index(row, column)).center()
            QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=point)
            wait_for(lambda: (main._selected_candidate() or {}).get("system_name") == name)

        select_destination("Beta")
        click_button(follow)
        wait_for(lambda: "Beta" in main.outing_status.text())
        assert main.outing_bar.isVisible() and follow.text() == i18n.tr("Sortie suivie") and not follow.isEnabled()
        assert main.here.outing_label.text().startswith(i18n.tr("Sortie suivie · rejoindre {0}").format("Beta"))
        first = engine.context()
        main._apply_context(old)
        assert main.outing_bar.isVisible() and "Beta" in main.outing_status.text()
        # A new forecast for the same system may replace the bookmark only on an explicit click.
        original_stamp = main._ranking_snapshot_at
        main._ranking_snapshot_at = "2026-01-02T03:04:05Z"
        main._show_candidate_detail()
        assert follow.isEnabled() and follow.text() == i18n.tr("Remplacer la sortie suivie")
        assert engine.context()["active_outing"] == first["active_outing"]
        main._ranking_snapshot_at = original_stamp

        select_destination("Omega")
        assert follow.text() == i18n.tr("Remplacer la sortie suivie")
        # A newer native commander has arrived, while the visible context still belongs to the first.
        with engine._job_lock:
            add(
                engine._connection(), [("LoadGame", {"ShipID": 4})], fid="F_SECOND", start=80, file="Journal.second.log"
            )
        click_button(follow)
        wait_for(
            lambda: (
                i18n.tr("Emerit doit d’abord identifier ton commandant dans les journaux du jeu.")
                in main.outing_status.text()
            )
        )
        assert "Beta" in main.outing_status.text() and "Omega" not in main.outing_status.text()
        assert engine.context()["active_outing"] is None
        with engine._job_lock:
            add(engine._connection(), [("LoadGame", {"ShipID": 3})], start=160, file="Journal.return.log")
        assert engine.context()["active_outing"]["name"] == "Beta"
        click_button(follow)
        wait_for(lambda: "Omega" in main.outing_status.text())
        main._apply_context(first)
        assert "Omega" in main.outing_status.text() and not follow.isEnabled()
        assert main.width() == 944 and not main.outing_stop.visibleRegion().isEmpty()

    # A new engine and window get the selection from SQLite, with a fresh in-memory revision.
    restarted = AppEngine(settings, clock=engine.clock, enable_journal=False, enable_eddn=False)
    try:
        with native_window((restarted, settings, proof)) as (main, _, _, _):
            main.resize(944, 1009)
            main.show()
            main.tabs.setCurrentWidget(main.candidates_page)
            main.refresh_context()
            wait_for(lambda: main.outing_bar.isVisible() and "Omega" in main.outing_status.text())
            before_stop = restarted.context()
            click_button(main.outing_stop)
            wait_for(lambda: main.outing_bar.isHidden())
            assert main.statusBar().currentMessage() == i18n.tr("Suivi terminé.")
            main._apply_context(before_stop)
            assert main.outing_stop.isHidden() and main.here.outing_label.isHidden()
            assert restarted.context()["active_outing"] is None
    finally:
        restarted.stop()
