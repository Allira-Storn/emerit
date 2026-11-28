"""Powerplay detail warms only after a real, visible guide paint."""

from __future__ import annotations

import sqlite3
import threading
import time
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QObject, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from emerit import i18n, terms
from emerit.app import present
from emerit.sheet import Section
from tests.conftest import write_journal
from tests.test_sheet_loading import Held
from tests.test_strategy_document_context_qt import frozen_business_clocks as frozen_business_clocks
from tests.test_tracking import HOME, LHS, NOW, _journal, _prefs, _prepare
from tests.test_tracking_view import _close


class PaintProbe(QObject):
    """Observe a delivered paint on an exposed admitted guide surface."""

    def __init__(self, owner, events):
        super().__init__()
        self.owner = owner
        self.viewport = owner.facet_texts["todo"].viewport()
        self.holder = owner.here_docs_holder
        self.events = events

    def eventFilter(self, watched, event):  # noqa: N802 - Qt API
        if (
            event.type() == QEvent.Type.Paint
            and watched in (self.viewport, self.holder)
            and watched.isVisible()
            and not watched.visibleRegion().isEmpty()
            and self.owner.guide_address == LHS
            and self.owner._cache_commands_current
        ):
            self.events.append("paint")
        return False


def _wait_until(app, predicate):
    deadline = time.monotonic() + 3
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        QTest.qWait(5)
    assert predicate(), "Synthetic Qt event did not arrive before the deadline"


@pytest.fixture(scope="module")
def tracking_seed():
    seeds = {}
    yield seeds
    for connection in seeds.values():
        connection.close()


@pytest.fixture(params=["fr", "en"])
def cold_sheet(settings, monkeypatch, request, frozen_business_clocks, tracking_seed):
    from emerit import collector, powerplay, trials
    from emerit.app import engine as engine_module
    from emerit.app import ground_qt, jobs, live, lock, markets_qt, qt, system_sheet, views
    from emerit.app.engine import AppEngine
    from emerit.journal import tailer
    from emerit.storage import db, repo

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)

    for module in (
        engine_module,
        ground_qt,
        jobs,
        live,
        lock,
        markets_qt,
        present,
        qt,
        system_sheet,
        views,
        tailer,
        collector,
        powerplay,
        trials,
    ):
        if hasattr(module, "datetime"):
            monkeypatch.setattr(module, "datetime", FrozenDateTime)
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.isoformat())

    # An editable installation of MAIN must never satisfy this candidate test.
    candidate = Path(__file__).resolve().parents[1]
    assert Path(system_sheet.__file__).resolve().is_relative_to(candidate)
    previous_language = i18n.current()
    i18n.install(request.param)
    if request.param not in tracking_seed:
        source = _prepare(settings)
        seed = sqlite3.connect(":memory:")
        try:
            source.backup(seed)
        except BaseException:
            seed.close()
            raise
        finally:
            source.close()
        tracking_seed[request.param] = seed
    else:
        write_journal(settings.journal_dir, "Journal.2026-09-24T080000.01.log", _journal())
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        target = db.connect(settings.db_path)
        try:
            tracking_seed[request.param].backup(target)
        finally:
            target.close()
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(
        replace(settings, jobs_enabled=False), clock=lambda: NOW, enable_journal=False, enable_eddn=False
    )
    monkeypatch.setattr(engine, "strategy_prefs", _prefs)
    engine._job_role_context()
    assert engine.role_snapshot() is not None
    main = qt.MainWindow(engine, engine.settings)
    main.timer.stop()
    owner = main.consulted
    events = []
    held = Held(main, lambda name: name == owner._view("here_powerplay"))

    def request_view(name, compute, apply):
        if name == owner._view("here_powerplay"):
            events.append("request")
        held(name, compute, apply)

    monkeypatch.setattr(main, "_request_view", request_view)
    probe = PaintProbe(owner, events)
    probe.viewport.installEventFilter(probe)
    probe.holder.installEventFilter(probe)
    try:
        main.open_system(LHS, None, facet="todo", allow_enrichment=False)
        assert owner.facet() == "todo"
        assert main.tabs.currentWidget() is owner
        assert "request" not in events
        yield app, engine, main, owner, held, events
        conn = engine._read()
        try:
            assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
        finally:
            conn.close()
    finally:
        probe.viewport.removeEventFilter(probe)
        probe.holder.removeEventFilter(probe)
        try:
            _close(app, engine, main)
        finally:
            i18n.install(previous_language)


def _start_and_wait(cold_sheet):
    app, _engine, main, owner, held, events = cold_sheet
    main.show()
    _wait_until(app, lambda: "request" in events)
    assert events.index("paint") < events.index("request")
    assert held.names() == [owner._view("here_powerplay")]
    return app, main, owner, held, events


def _click_powerplay(owner):
    index = present.SHEET_FACETS.index("powerplay")
    rect = owner.facet_bar.tabRect(index)
    assert rect.isValid()
    QTest.mouseClick(owner.facet_bar, Qt.MouseButton.LeftButton, pos=rect.center())
    assert owner.facet() == "powerplay"


def _observe_panel(monkeypatch, owner):
    calls = []
    for name in ("show_detail", "show_waiting", "show_loading", "show_text"):
        method = getattr(owner.powerplay_panel, name)

        def record(*args, _name=name, _method=method, **kwargs):
            calls.append(_name)
            return _method(*args, **kwargs)

        monkeypatch.setattr(owner.powerplay_panel, name, record)
    return calls


def _stabilize_bgs(owner):
    panel = owner.powerplay_panel.bgs_goal_panel
    assert panel is not None
    panel.refresh()
    assert panel.controller.activate_confirmed(panel)
    owner.refresh_guide()
    assert not owner._guide_stale
    assert panel.controller.presentation_current(panel)


def test_preload_waits_for_real_visible_guide_paint(cold_sheet):
    app, _engine, main, _owner, _held, events = cold_sheet
    app.processEvents()
    assert "request" not in events
    _start_and_wait(cold_sheet)
    app.processEvents()
    assert events.count("request") == 1
    assert main.isVisible()


def test_exposed_paint_then_hidden_surface_rearms_until_natural_reexposure(cold_sheet, monkeypatch):
    app, _engine, main, owner, held, events = cold_sheet
    _stabilize_bgs(owner)
    callbacks = []
    original = owner._preload_powerplay_after_paint

    def hold_preload(capture, surface):
        callbacks.append((capture, surface))

    with monkeypatch.context() as patch:
        patch.setattr(owner, "_preload_powerplay_after_paint", hold_preload)
        main.show()
        _wait_until(app, lambda: bool(callbacks))
        assert events.index("paint") >= 0 and "request" not in events
        assert len(callbacks) == 1
        capture, surface = callbacks.pop()
        assert capture == owner._powerplay_preload_attempted
        owner.here_docs_holder.hide()
        original(capture, surface)
        assert owner._powerplay_preload_arm == capture and owner._powerplay_preload_attempted is None
        assert "request" not in events and not held.names()
    owner.here_docs_holder.show()
    _wait_until(app, lambda: "request" in events)
    assert events.count("request") == 1 and held.names() == [owner._view("here_powerplay")]
    held.run(owner._view("here_powerplay"))
    assert LHS in owner._powerplay_details


def test_paint_callback_rejects_a_changed_guide_context(cold_sheet, monkeypatch):
    app, _engine, main, owner, held, events = cold_sheet
    _stabilize_bgs(owner)
    callbacks = []
    original = owner._preload_powerplay_after_paint

    def hold_preload(capture, surface):
        callbacks.append((capture, surface))

    with monkeypatch.context() as patch:
        patch.setattr(owner, "_preload_powerplay_after_paint", hold_preload)
        main.show()
        _wait_until(app, lambda: bool(callbacks))
        assert "paint" in events and "request" not in events and len(callbacks) == 1
        capture, surface = callbacks.pop()
        assert capture == owner._powerplay_preload_attempted
        owner._cache_context_generation += 1
        original(capture, surface)
        assert "request" not in events and not held.names()
        assert owner._powerplay_preload_arm is None


@pytest.mark.parametrize("facet", ["mining", "powerplay"])
def test_paint_then_other_facet_rearms_without_duplicate_on_todo(cold_sheet, monkeypatch, facet):
    app, _engine, main, owner, held, events = cold_sheet
    _stabilize_bgs(owner)
    callbacks = []
    original = owner._preload_powerplay_after_paint

    with monkeypatch.context() as patch:
        patch.setattr(
            owner, "_preload_powerplay_after_paint", lambda capture, surface: callbacks.append((capture, surface))
        )
        main.show()
        _wait_until(app, lambda: bool(callbacks))
        assert "paint" in events and "request" not in events and len(callbacks) == 1
        capture, surface = callbacks.pop()
        assert capture == owner._powerplay_preload_attempted
        owner.show_facet(facet)
        original(capture, surface)
        assert owner._powerplay_preload_arm == capture and owner._powerplay_preload_attempted is None
        assert events.count("request") == (1 if facet == "powerplay" else 0)
    owner.show_facet("todo")
    _wait_until(app, lambda: "request" in events)
    settle = time.monotonic() + 0.1
    while time.monotonic() < settle:
        app.processEvents()
        QTest.qWait(5)
    assert events.count("request") == 1 and held.names() == [owner._view("here_powerplay")]
    held.run(owner._view("here_powerplay"))
    assert LHS in owner._powerplay_details


def test_click_before_deferred_preload_starts_one_visible_request(cold_sheet):
    app, _engine, main, owner, held, events = cold_sheet
    _stabilize_bgs(owner)
    main.show()
    assert "request" not in events
    _click_powerplay(owner)
    app.processEvents()
    assert held.names() == [owner._view("here_powerplay")]
    assert events.count("request") == 1
    held.run(owner._view("here_powerplay"))
    assert owner._powerplay_shown == LHS


def test_pending_click_promotes_same_request_without_duplicate(cold_sheet, monkeypatch):
    owner = cold_sheet[3]
    _stabilize_bgs(owner)
    _app, main, owner, held, events = _start_and_wait(cold_sheet)
    revision = main.sheet_cache.source_revision(LHS, "powerplay")
    hurried = []
    monkeypatch.setattr(main, "_hurry_view", lambda name: hurried.append(name))
    _click_powerplay(owner)
    name = owner._view("here_powerplay")
    assert main.sheet_cache.source_revision(LHS, "powerplay") == revision
    assert held.names() == [name]
    assert events.count("request") == 1
    assert hurried == [name]
    held.run(name)
    assert owner._powerplay_details[LHS] is not None
    assert owner._powerplay_shown == LHS


def test_bgs_receipt_revokes_preload_and_old_reply_is_rejected(cold_sheet):
    app, main, owner, held, _events = _start_and_wait(cold_sheet)
    name = owner._view("here_powerplay")
    _name, compute_old, apply_old = held.waiting.pop(0)
    old = compute_old()
    marker = Section("Synthetic", key="metrics:stale-bgs")
    marker.p("SyntheticStaleBgsReply")
    old["local"]["independent"]["document"].sections.append(marker)
    revision = main.sheet_cache.source_revision(LHS, "powerplay")
    panel = owner.powerplay_panel.bgs_goal_panel
    assert panel is not None
    assert not panel.controller.presentation_current(panel)
    _click_powerplay(owner)
    context = panel.controller.contexts.get(LHS)
    assert context is not None and panel._context is context
    assert panel.controller.confirmed[LHS] == context.document
    assert main.sheet_cache.source_revision(LHS, "powerplay") != revision
    assert held.names() == [name]
    apply_old(old)
    app.processEvents()
    assert held.names() == [name]
    assert "SyntheticStaleBgsReply" not in repr(owner._powerplay_details.get(LHS))
    held.run(name)
    assert owner._powerplay_details[LHS] is not None


def test_click_promotes_queued_preload_in_real_worker(cold_sheet, monkeypatch):
    from emerit.app.qt import ViewWorker

    app, engine, main, owner, held, events = cold_sheet
    # A first goal can legitimately replace the preloaded detail while the click is promoting it.
    _stabilize_bgs(owner)
    gate = threading.Event()
    started = threading.Event()
    order = []
    real_local = engine.powerplay_local_snapshot

    def local(*args, **kwargs):
        order.append("powerplay")
        return real_local(*args, **kwargs)

    def blocker():
        started.set()
        assert gate.wait(20), "Synthetic worker barrier timed out"

    def request_view(name, compute, apply):
        if name == owner._view("here_powerplay"):
            events.append("request")
        held.real(name, compute, apply)

    monkeypatch.setattr(engine, "powerplay_local_snapshot", local)
    monkeypatch.setattr(main, "_request_view", request_view)
    worker = ViewWorker(main._deliver_view, thread_name="synthetic-preload-priority")
    main.views = worker
    try:
        worker.request("synthetic-blocker", blocker)
        assert started.wait(3)
        worker.request("synthetic-other", lambda: order.append("other"))
        main.show()
        _wait_until(app, lambda: "request" in events)
        assert events.index("paint") < events.index("request")
        _click_powerplay(owner)
        assert events.count("request") == 1
        with worker._lock:
            assert next(iter(worker._pending)) == owner._view("here_powerplay")
        gate.set()
        _wait_until(app, lambda: len(order) >= 2)
        assert order[:2] == ["powerplay", "other"]
    finally:
        gate.set()


def test_goal_and_instructions_can_arrive_while_the_powerplay_detail_is_busy(cold_sheet, monkeypatch):
    from emerit.app.qt import ViewWorker

    app, _engine, main, owner, held, _events = cold_sheet
    entered, release = threading.Event(), threading.Event()
    received = []
    panel = owner.powerplay_panel.bgs_goal_panel
    accept = owner._accept_local_consignes

    def accept_instructions(value):
        received.append(value)
        return accept(value)

    monkeypatch.setattr(owner, "_accept_local_consignes", accept_instructions)
    monkeypatch.setattr(main, "_request_view", held.real)
    main.views = ViewWorker(main._deliver_view)

    def detail():
        entered.set()
        assert release.wait(12)

    try:
        main._request_view(owner._view("here_powerplay"), detail, lambda _value: None)
        assert entered.wait(3)
        main.show()
        owner.show_facet("powerplay")
        _wait_until(app, lambda: panel.isVisible() and panel._context is not None and bool(received))
        assert panel.controller.contexts[LHS] is panel._context
        assert received[-1].document is not None and not received[-1].failed
    finally:
        release.set()


def test_hidden_result_is_cached_without_painting_panel(cold_sheet, monkeypatch):
    _stabilize_bgs(cold_sheet[3])
    panel_calls = _observe_panel(monkeypatch, cold_sheet[3])
    app, _main, owner, held, events = _start_and_wait(cold_sheet)
    assert panel_calls == []
    name = owner._view("here_powerplay")
    before = owner.powerplay_panel.detail_text.toPlainText()
    held.run(name)
    app.processEvents()
    assert panel_calls == []
    assert owner.powerplay_panel.detail_text.toPlainText() == before
    assert owner._powerplay_details[LHS] is not None
    _click_powerplay(owner)
    assert owner._powerplay_shown == LHS
    assert events.count("request") == 1


def test_hidden_failure_is_shown_only_after_click(cold_sheet, monkeypatch):
    app, engine, _main, owner, held, events = cold_sheet
    _stabilize_bgs(owner)

    def fail(*_args, **_kwargs):
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(engine, "powerplay_local_snapshot", fail)
    calls = _observe_panel(monkeypatch, owner)
    _start_and_wait(cold_sheet)
    assert calls == []
    held.run(owner._view("here_powerplay"))
    app.processEvents()
    assert calls == []
    assert LHS in owner._powerplay_errors
    _click_powerplay(owner)
    assert calls
    assert i18n.tr("fiche Powerplay indisponible") in owner.powerplay_panel.detail_text.toPlainText()
    assert events.count("request") == 1


def test_first_bgs_receipt_retires_hidden_detail_without_personal_photo(cold_sheet, monkeypatch):
    _app, engine, main, owner, held, _events = cold_sheet
    original = engine.powerplay_local_snapshot
    reads = []

    def local(*args, **kwargs):
        result = original(*args, **kwargs)
        reads.append(len(reads) + 1)
        detail = deepcopy(result["independent"])
        detail["cards"] = []
        marker = Section("Synthetic", key=f"metrics:preload-reading-{reads[-1]}")
        marker.p(f"SyntheticPreloadReading{reads[-1]}")
        detail["document"].sections.append(marker)
        return {**result, "independent": detail, "personal": None, "personal_state": "unavailable"}

    monkeypatch.setattr(engine, "powerplay_local_snapshot", local)
    _start_and_wait(cold_sheet)
    name = owner._view("here_powerplay")
    held.run(name)
    assert "SyntheticPreloadReading1" in repr(owner._powerplay_details[LHS])
    assert owner._powerplay_personal is None
    assert not owner._powerplay_personal_notice
    panel = owner.powerplay_panel.bgs_goal_panel
    assert panel is not None
    assert not panel.controller.presentation_current(panel)
    revision = main.sheet_cache.source_revision(LHS, "powerplay")
    _click_powerplay(owner)
    assert main.sheet_cache.source_revision(LHS, "powerplay") != revision
    assert "SyntheticPreloadReading1" not in owner.powerplay_panel.detail_text.toPlainText()
    assert held.names() == [name]
    held.run(name)
    assert "SyntheticPreloadReading2" in owner.powerplay_panel.detail_text.toPlainText()


def test_retiring_stale_detail_preserves_newer_current_request(cold_sheet):
    app, _engine, main, owner, held, _events = cold_sheet
    _start_and_wait(cold_sheet)
    name = owner._view("here_powerplay")
    held.run(name)
    old_detail = deepcopy(owner._powerplay_details[LHS])
    old_revision = owner._powerplay_value_revisions[LHS]
    _click_powerplay(owner)
    assert main.sheet_cache.source_revision(LHS, "powerplay") != old_revision
    assert held.names() == [name]
    sequence = owner._powerplay_seq
    pending_context = owner._powerplay_pending_context
    callback = held.waiting[0][2]
    # Recreate the race boundary: old admitted RAM value with a newer current read already queued.
    owner._powerplay_details[LHS] = old_detail
    owner._powerplay_value_revisions[LHS] = old_revision
    owner._show_powerplay()
    app.processEvents()
    assert owner._powerplay_pending == LHS
    assert owner._powerplay_seq == sequence
    assert owner._powerplay_pending_context == pending_context
    assert held.names() == [name] and held.waiting[0][2] is callback


def test_repeated_visible_invalidations_schedule_one_deferred_wake(cold_sheet, monkeypatch):
    app, _engine, _main, owner, held, events = cold_sheet
    _start_and_wait(cold_sheet)
    name = owner._view("here_powerplay")
    held.run(name)
    _click_powerplay(owner)
    if held.names():
        assert held.names() == [name]
        held.run(name)
    app.processEvents()
    if held.names():
        assert held.names() == [name]
        held.run(name)
    app.processEvents()
    assert held.names() == []
    original = owner._show_powerplay
    wakes = []

    def show(*args, **kwargs):
        wakes.append((args, kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, "_show_powerplay", show)
    previous_requests = events.count("request")
    for _ in range(3):
        owner.invalidate_cache(LHS, sections=("powerplay",))
    assert wakes == []
    app.processEvents()
    assert len(wakes) == 1
    assert events.count("request") == previous_requests + 1
    assert held.names() == [name]


def _previous_visible_with_pending(cold_sheet):
    _app, _engine, _main, owner, held, _events = cold_sheet
    _start_and_wait(cold_sheet)
    name = owner._view("here_powerplay")
    held.run(name)
    _click_powerplay(owner)
    if held.names():
        assert held.names() == [name]
        held.run(name)
    detail = owner._powerplay_details[LHS]
    marker = Section("Synthetic", key="metrics:previous-state")
    marker.p("SyntheticPreviousStateDetail")
    detail["document"].sections.append(marker)
    owner._render_powerplay(LHS, detail)
    assert "SyntheticPreviousStateDetail" in owner.powerplay_panel.detail_text.toPlainText()
    owner.invalidate_cache(LHS, sections=("powerplay",))
    owner._show_powerplay()
    assert held.names() == [name]
    assert owner._powerplay_pending == LHS
    _visible_global_notice(owner.powerplay_panel, i18n.tr("Résultat précédent · actualisation en cours"))
    return owner, held, name


def test_cancelling_pending_removes_updating_label_without_poll(cold_sheet):
    owner, held, name = _previous_visible_with_pending(cold_sheet)
    owner.personal_powerplay_context_changed()
    text = owner.powerplay_panel.detail_text.toPlainText()
    assert owner._powerplay_pending is None
    notice = _visible_global_notice(owner.powerplay_panel, i18n.tr("Résultat précédent"))
    assert i18n.tr("Résultat précédent · actualisation en cours") not in notice.text()
    assert "SyntheticPreviousStateDetail" in text
    assert held.names() == [name]


def test_removing_personal_photo_preserves_previous_result_label(cold_sheet):
    owner, _held, _name = _previous_visible_with_pending(cold_sheet)
    # Recreate a volatile photo retiring while the earlier independent result is shown.
    owner._powerplay_personal = {"address": LHS, "context": owner._personal_powerplay_context(), "photo": {}}
    owner._drop_powerplay_personal()
    text = owner.powerplay_panel.detail_text.toPlainText()
    assert owner._powerplay_personal is None
    _visible_global_notice(owner.powerplay_panel, i18n.tr("Résultat précédent · actualisation en cours"))
    assert "SyntheticPreviousStateDetail" in text


@pytest.mark.parametrize("change", ["terms", "navigation_aba"])
def test_incompatible_previous_detail_does_not_claim_pending_calculation(cold_sheet, change):
    app, _engine, main, _owner, held, _events = cold_sheet
    owner, held, name = _previous_visible_with_pending(cold_sheet)
    assert held.names() == [name]
    _old_name, compute_old, apply_old = held.waiting.pop(0)
    old = compute_old()
    owner.personal_powerplay_context_changed()
    assert owner._powerplay_pending is None
    previous_terms = terms.current()
    try:
        if change == "terms":
            shown_identity = owner._powerplay_shown_identity
            assert shown_identity is not None and shown_identity[-1] == previous_terms
            terms.install("en" if previous_terms == "fr" else "fr")
            assert terms.current() != shown_identity[-1]
            owner._show_previous_powerplay("previous")
        else:
            panel = owner.powerplay_panel
            for chart in panel.detail_charts():
                chart.set_data(
                    [("SyntheticOldSeries", "#ffffff", [(1.0, 2.0), (2.0, 3.0)], False)],
                    h_lines=[(2.0, "SyntheticOldLine")],
                    v_lines=[(1.0, "SyntheticOldVertical")],
                    markers=[(1.0, "SyntheticOldMarker")],
                    notes=[(1.0, "SyntheticOldNote")],
                    tip="SyntheticOldChartTip",
                )
                assert chart.series and chart.series[0].label == "SyntheticOldSeries"
            panel.track_box.show_track({"title": "SyntheticOldTrack", "lines": ["SyntheticOldTrackLine"]}, None)
            assert "SyntheticOldTrackLine" in panel.track_box.plain_text()
            panel.focus_box.show_days({"address": LHS, "days": [{"day": "2026-09-14"}]})
            assert panel.focus_box.data and panel.focus_box.rows
            # Keep both later guide requests suspended: no new Powerplay read is pending.
            main.sheet_cache.clear()
            held.keep = lambda view: view.endswith(("here_powerplay", "guide", "guide_origin"))
            main.open_system(HOME, "Maison", facet="todo", allow_enrichment=False)
            main.open_system(LHS, None, facet="powerplay", allow_enrichment=False)
            apply_old(old)
            app.processEvents()
        text = owner.powerplay_panel.detail_text.toPlainText()
        assert owner._powerplay_pending is None
        assert "SyntheticPreviousStateDetail" not in text
        assert i18n.tr("calcul de la fiche Powerplay…") not in text
        if change == "terms":
            assert not owner.powerplay_panel.charts_scroll.isVisibleTo(owner.powerplay_panel)
        else:
            for chart in owner.powerplay_panel.detail_charts():
                assert not chart.series and not chart.h_lines and not chart.v_lines
                assert not chart.markers and not chart.notes and not chart.toolTip()
            assert "SyntheticOldTrackLine" not in owner.powerplay_panel.track_box.plain_text()
            assert owner.powerplay_panel.track_box.gauge.isHidden()
            assert owner.powerplay_panel.focus_box.data is None and not owner.powerplay_panel.focus_box.rows
    finally:
        terms.install(previous_terms)


def test_incompatible_previous_and_old_pending_do_not_claim_current_calculation(cold_sheet):
    owner, held, name = _previous_visible_with_pending(cold_sheet)
    assert owner._powerplay_pending == LHS and held.names() == [name]
    previous_terms = terms.current()
    shown_identity = owner._powerplay_shown_identity
    assert shown_identity is not None and shown_identity[-1] == previous_terms
    try:
        terms.install("en" if previous_terms == "fr" else "fr")
        assert terms.current() != shown_identity[-1]
        owner._show_previous_powerplay("previous")
        text = owner.powerplay_panel.detail_text.toPlainText()
        assert "SyntheticPreviousStateDetail" not in text
        assert i18n.tr("calcul de la fiche Powerplay…") not in text
        assert not owner.powerplay_panel.charts_scroll.isVisibleTo(owner.powerplay_panel)
        owner.personal_powerplay_context_changed()
        assert owner._powerplay_pending is None
        text = owner.powerplay_panel.detail_text.toPlainText()
        assert i18n.tr("calcul de la fiche Powerplay…") not in text
        assert "SyntheticPreviousStateDetail" not in text
        assert not owner.powerplay_panel.charts_scroll.isVisibleTo(owner.powerplay_panel)
    finally:
        terms.install(previous_terms)


@pytest.mark.parametrize("failure", ["before_submit", "after_submit", "after_callback"])
def test_submission_failure_is_bounded_and_never_leaks_error(cold_sheet, monkeypatch, failure):
    app, _engine, main, owner, held, _events = cold_sheet
    _start_and_wait(cold_sheet)
    name = owner._view("here_powerplay")
    held.run(name)
    _click_powerplay(owner)
    if held.names():
        assert held.names() == [name]
        held.run(name)
    owner.invalidate_cache(LHS, sections=("powerplay",))
    submissions = []

    def request(name_arg, compute, apply):
        if name_arg != name:
            return held.real(name_arg, compute, apply)
        submissions.append(name_arg)
        if failure == "after_submit":
            held(name_arg, compute, apply)
        elif failure == "after_callback":
            apply(compute())
        raise RuntimeError("SyntheticPrivateSubmissionException")

    monkeypatch.setattr(main, "_request_view", request)
    owner._show_powerplay()
    text = owner.powerplay_panel.detail_text.toPlainText()
    assert submissions == [name]
    assert owner._powerplay_pending is None
    assert "SyntheticPrivateSubmissionException" not in text
    if failure == "after_callback":
        assert owner._powerplay_details[LHS] is not None
        assert not _global_notice_labels(
            owner.powerplay_panel, i18n.tr("Résultat précédent · échec de l’actualisation")
        )
    else:
        _visible_global_notice(owner.powerplay_panel, i18n.tr("Résultat précédent · échec de l’actualisation"))
        if failure == "after_submit":
            assert held.names() == [name]
            held.run(name)
            assert owner._powerplay_pending is None
            _visible_global_notice(owner.powerplay_panel, i18n.tr("Résultat précédent · échec de l’actualisation"))
    # No unbounded immediate retry may result from the failed submission.
    app.processEvents()
    assert submissions == [name]


def test_submission_exception_does_not_cancel_reentrant_new_pending(cold_sheet, monkeypatch):
    app, _engine, main, owner, held, _events = cold_sheet
    _start_and_wait(cold_sheet)
    name = owner._view("here_powerplay")
    held.run(name)
    _click_powerplay(owner)
    if held.names():
        assert held.names() == [name]
        held.run(name)
    owner.invalidate_cache(LHS, sections=("powerplay",))
    actual_apply = owner._apply_powerplay
    submissions = []
    nested = []

    def apply_and_reenter(data):
        accepted = actual_apply(data)
        assert accepted
        owner.invalidate_cache(LHS, sections=("powerplay",))
        owner._show_powerplay()
        nested.append((owner._powerplay_seq, owner._powerplay_pending_context, held.waiting[-1][2]))
        return accepted

    def request(name_arg, compute, apply):
        if name_arg != name:
            return held.real(name_arg, compute, apply)
        submissions.append(name_arg)
        if len(submissions) == 1:
            apply(compute())
            raise RuntimeError("SyntheticPrivateReentrantException")
        held(name_arg, compute, apply)

    monkeypatch.setattr(owner, "_apply_powerplay", apply_and_reenter)
    monkeypatch.setattr(main, "_request_view", request)
    owner._show_powerplay()
    assert len(nested) == 1
    sequence, context, callback = nested[0]
    assert submissions == [name, name]
    assert owner._powerplay_pending == LHS
    assert owner._powerplay_seq == sequence
    assert owner._powerplay_pending_context == context
    assert held.names() == [name] and held.waiting[0][2] is callback
    assert "SyntheticPrivateReentrantException" not in owner.powerplay_panel.detail_text.toPlainText()
    monkeypatch.setattr(owner, "_apply_powerplay", actual_apply)
    held.run(name)
    app.processEvents()
    assert owner._powerplay_details[LHS] is not None
    assert owner._powerplay_shown == LHS


@pytest.mark.parametrize("entry", ["market_selection", "verification_pending"])
def test_market_invalidation_never_shows_unseen_old_detail(cold_sheet, entry):
    _app, _engine, main, owner, held, _events = cold_sheet
    _start_and_wait(cold_sheet)
    name = owner._view("here_powerplay")
    held.run(name)
    detail = owner._powerplay_details[LHS]
    marker = Section("Synthetic", key="metrics:stale-unseen-market")
    marker.p("SyntheticUnseenOldMarketDetail")
    detail["document"].sections.append(marker)
    assert owner._powerplay_shown != LHS
    revision = main.sheet_cache.source_revision(LHS, "powerplay")
    owner.invalidate_cache(LHS, sections=("powerplay",))
    assert main.sheet_cache.source_revision(LHS, "powerplay") != revision
    if entry == "market_selection":
        owner.market_selection_changed({"stamp": "synthetic-market-choice", "system_address": HOME})
    else:
        owner._market_verification_pending()
    _click_powerplay(owner)
    assert "SyntheticUnseenOldMarketDetail" not in owner.powerplay_panel.detail_text.toPlainText()


@pytest.mark.parametrize("entry", ["market_selection", "verification_pending"])
@pytest.mark.parametrize("failed", [False, True])
def test_market_invalidation_keeps_visible_previous_detail_with_explicit_state(cold_sheet, monkeypatch, entry, failed):
    _app, engine, main, owner, held, _events = cold_sheet
    _start_and_wait(cold_sheet)
    name = owner._view("here_powerplay")
    held.run(name)
    _click_powerplay(owner)
    if held.names():
        assert held.names() == [name]
        held.run(name)
    detail = owner._powerplay_details[LHS]
    marker = Section("Synthetic", key="metrics:previous-visible-market")
    marker.p("SyntheticPreviousVisibleMarketDetail")
    detail["document"].sections.append(marker)
    private = deepcopy(detail)
    private_marker = Section("Synthetic", key="metrics:pp:private-visible")
    private_marker.p("SyntheticPreviousPrivatePhoto")
    private["document"].sections.append(private_marker)
    photo = {
        "detail": private,
        "card_key": "pp:private-visible",
        "calculated_at": "2026-09-14T22:00:00+00:00",
        "ranking_captured_at": "2026-09-14T21:00:00+00:00",
        "bindings": [],
        "ranking_epoch": engine.ranking_epoch(),
    }
    owner._powerplay_personal = {"address": LHS, "context": owner._personal_powerplay_context(), "photo": photo}
    owner._render_powerplay(LHS, detail)
    before = owner.powerplay_panel.detail_text.toPlainText()
    assert "SyntheticPreviousVisibleMarketDetail" in before and "SyntheticPreviousPrivatePhoto" in before
    charts = deepcopy([chart.series for chart in owner.powerplay_panel.detail_charts()])
    assert owner.powerplay_panel.charts_scroll.isVisibleTo(owner.powerplay_panel)
    revision = main.sheet_cache.source_revision(LHS, "powerplay")
    owner.invalidate_cache(LHS, sections=("powerplay",))
    assert main.sheet_cache.source_revision(LHS, "powerplay") != revision
    if entry == "market_selection":
        owner.market_selection_changed({"stamp": "synthetic-market-choice", "system_address": HOME})
    else:
        owner._market_verification_pending()
    text = owner.powerplay_panel.detail_text.toPlainText()
    assert "SyntheticPreviousVisibleMarketDetail" in text
    assert "SyntheticPreviousPrivatePhoto" not in text
    notice = _visible_global_notice(owner.powerplay_panel, i18n.tr("Résultat précédent"))
    in_progress = i18n.tr("Résultat précédent · actualisation en cours")
    if owner._powerplay_pending == LHS:
        assert in_progress in notice.text()
    else:
        assert in_progress not in notice.text()
    assert owner.powerplay_panel.charts_scroll.isVisibleTo(owner.powerplay_panel)
    assert [chart.series for chart in owner.powerplay_panel.detail_charts()] == charts
    if failed:

        def fail(*_args, **_kwargs):
            raise RuntimeError("synthetic failure")

        monkeypatch.setattr(engine, "powerplay_local_snapshot", fail)
        if not held.names():
            owner._show_powerplay()
        assert held.names() == [name]
        held.run(name)
        text = owner.powerplay_panel.detail_text.toPlainText()
        assert "SyntheticPreviousVisibleMarketDetail" in text
        assert "SyntheticPreviousPrivatePhoto" not in text
        _visible_global_notice(owner.powerplay_panel, i18n.tr("Résultat précédent · échec de l’actualisation"))
        assert owner.powerplay_panel.charts_scroll.isVisibleTo(owner.powerplay_panel)
        assert [chart.series for chart in owner.powerplay_panel.detail_charts()] == charts


def test_context_change_rejects_old_pending_and_requests_current(cold_sheet):
    _stabilize_bgs(cold_sheet[3])
    app, main, owner, held, _events = _start_and_wait(cold_sheet)
    name = owner._view("here_powerplay")
    _name, compute_old, apply_old = held.waiting.pop(0)
    old = compute_old()
    marker = Section("Synthetic", key="metrics:stale-context")
    marker.p("SyntheticStaleContextReply")
    old["local"]["independent"]["document"].sections.append(marker)
    main._market_strict_verification_required = not main._market_strict_verification_required
    _click_powerplay(owner)
    assert held.names() == [name]
    apply_old(old)
    app.processEvents()
    assert held.names() == [name]
    assert "SyntheticStaleContextReply" not in repr(owner._powerplay_details.get(LHS))
    held.run(name)
    assert owner._powerplay_details[LHS] is not None
    assert owner._powerplay_shown == LHS


def test_navigation_aba_never_admits_old_hidden_reply(cold_sheet):
    app, main, owner, held, _events = _start_and_wait(cold_sheet)
    _name, compute_old, apply_old = held.waiting.pop(0)
    old = compute_old()
    marker = Section("Synthetic", key="metrics:stale-navigation")
    marker.p("SyntheticStaleNavigationReply")
    old["local"]["independent"]["document"].sections.append(marker)
    main.open_system(HOME, "Maison", facet="todo", allow_enrichment=False)
    main.open_system(LHS, None, facet="todo", allow_enrichment=False)
    sequence = owner._powerplay_seq
    apply_old(old)
    app.processEvents()
    assert owner._powerplay_seq >= sequence
    assert owner._powerplay_shown != HOME
    assert owner._powerplay_details.get(HOME) is None
    assert "SyntheticStaleNavigationReply" not in repr(owner._powerplay_details.get(LHS))


def test_shared_cache_invalidation_revokes_preloaded_detail_on_return(cold_sheet):
    app, main, owner, held, _events = _start_and_wait(cold_sheet)
    name = owner._view("here_powerplay")
    _name, compute, apply = held.waiting.pop(0)
    received = compute()
    marker = Section("Synthetic", key="metrics:shared-preload")
    marker.p("SyntheticSharedPreloadDetail")
    received["local"]["independent"]["document"].sections.append(marker)
    apply(received)
    key = owner._powerplay_cache_key()
    cached = main.sheet_cache.get(key, "powerplay")
    assert cached is not None and not cached.dirty
    assert "SyntheticSharedPreloadDetail" in repr(cached.value["detail"])

    # These are two visits of the real consulted sheet; its cache is shared across visits.
    main.open_system(HOME, "Maison", facet="todo", allow_enrichment=False)
    owner._powerplay_details.clear()
    main.open_system(LHS, None, facet="todo", allow_enrichment=False)
    assert owner._cache_active_key == key
    owner._restore_cached_submodels()
    assert "SyntheticSharedPreloadDetail" in repr(owner._powerplay_details[LHS])
    revision = main.sheet_cache.source_revision(LHS, "powerplay")
    unrelated = main.sheet_cache.source_revision(HOME, "powerplay")
    main.sheet_cache.invalidate(LHS, sections=("powerplay",))
    assert main.sheet_cache.source_revision(LHS, "powerplay") != revision
    assert main.sheet_cache.source_revision(HOME, "powerplay") == unrelated
    cached = main.sheet_cache.get(key, "powerplay", allow_dirty=True)
    assert cached is not None and cached.dirty
    _click_powerplay(owner)
    app.processEvents()
    assert "SyntheticSharedPreloadDetail" not in owner.powerplay_panel.detail_text.toPlainText()
    assert "SyntheticSharedPreloadDetail" not in repr(owner._powerplay_details.get(LHS))
    assert held.names() == [name]


@pytest.mark.parametrize("new_scope", [False, True])
def test_return_to_previous_public_detail_while_a_fresh_read_is_pending(cold_sheet, new_scope):
    _stabilize_bgs(cold_sheet[3])
    app, main, owner, held, _events = _start_and_wait(cold_sheet)
    _name, compute, apply = held.waiting.pop(0)
    received = compute()
    marker = Section("Previous public detail", key="metrics:previous-public")
    marker.p("Previously displayed public reading")
    received["local"]["independent"]["document"].sections.append(marker)
    apply(received)
    _click_powerplay(owner)
    assert "Previously displayed public reading" in owner.powerplay_panel.detail_text.toPlainText()
    key = owner._powerplay_cache_key()
    assert main.sheet_cache.get(key, "powerplay").presented
    main.open_system(HOME, "Maison", facet="mining", allow_enrichment=False)
    main.sheet_cache.invalidate(LHS, sections=("powerplay",))
    if new_scope:
        main._powerplay_scope_revision += 1
    main.open_system(LHS, None, facet="powerplay", allow_enrichment=False)
    app.processEvents()
    assert ("Previously displayed public reading" in owner.powerplay_panel.detail_text.toPlainText()) == (not new_scope)
    assert LHS not in owner._powerplay_details
    assert owner._powerplay_personal is None
    if not new_scope:
        assert owner._powerplay_previous and owner._powerplay_global_notice.isVisibleTo(owner)
        assert owner.powerplay_panel.focus_box._decisions_suspended
        owner._try_cached_guide()
        assert "Previously displayed public reading" in owner.powerplay_panel.detail_text.toPlainText()
        main.on_engine_event("squadron", {"membership": True})
        app.processEvents()
        assert "Previously displayed public reading" not in owner.powerplay_panel.detail_text.toPlainText()
        assert not owner._powerplay_previous
        assert not any(chart.series for chart in owner.powerplay_panel.detail_charts())
    assert owner._view("here_powerplay") in held.names()


def test_hidden_retired_photo_is_never_shown_on_return(cold_sheet, monkeypatch):
    app, engine, main, owner, held, _events = cold_sheet
    _stabilize_bgs(owner)
    _start_and_wait(cold_sheet)
    held.run(owner._view("here_powerplay"))
    _click_powerplay(owner)
    independent = owner._powerplay_details[LHS]
    detail = deepcopy(independent)
    section = Section("Synthetic", key="metrics:pp:private-preload")
    section.p("SyntheticPrivatePreloadPhoto")
    detail["document"].sections.append(section)
    photo = {
        "detail": detail,
        "card_key": "pp:private-preload",
        "calculated_at": "2026-09-14T22:00:00+00:00",
        "ranking_captured_at": "2026-09-14T21:00:00+00:00",
        "bindings": [],
        "ranking_epoch": engine.ranking_epoch(),
    }
    owner._powerplay_personal = {"address": LHS, "context": owner._personal_powerplay_context(), "photo": photo}
    owner._render_powerplay(LHS, independent)
    assert "SyntheticPrivatePreloadPhoto" in owner.powerplay_panel.detail_text.toPlainText()
    owner.show_facet("todo")
    calls = _observe_panel(monkeypatch, owner)
    key = owner._powerplay_cache_key()
    main.sheet_cache.discard(key)
    owner._powerplay_details.clear()
    main._market_strict_verification_required = not main._market_strict_verification_required
    owner.personal_powerplay_context_changed()
    app.processEvents()
    assert owner._powerplay_personal is None
    assert calls == []
    assert main.sheet_cache.get(key, "powerplay", allow_dirty=True) is None
    _click_powerplay(owner)
    assert "SyntheticPrivatePreloadPhoto" not in owner.powerplay_panel.detail_text.toPlainText()
    assert held.names() == [owner._view("here_powerplay")]


def _global_notice_labels(panel, words):
    return [label for label in panel.findChildren(QLabel) if label.isVisibleTo(panel) and words in label.text()]


def _visible_global_notice(panel, words):
    """Find the translated, visible notice above the whole detail splitter."""
    matches = _global_notice_labels(panel, words)
    assert len(matches) == 1
    label = matches[0]
    label_top = label.mapTo(panel, QPoint(0, 0)).y()
    split_top = panel.detail_split.mapTo(panel, QPoint(0, 0)).y()
    assert label_top + label.height() <= split_top
    assert label.width() > 0 and label.height() > 0
    return label


def _shown_with_live_focus(cold_sheet, monkeypatch):
    app, _engine, _main, owner, held, _events = cold_sheet
    _start_and_wait(cold_sheet)
    name = owner._view("here_powerplay")
    held.run(name)
    _click_powerplay(owner)
    if held.names():
        held.run(name)
    panel = owner.powerplay_panel
    calls = []
    monkeypatch.setattr(panel.focus_box, "on_decide", lambda made: calls.append(made))
    panel.focus_box.show_days(
        {"address": LHS, "days": [{"day": "2026-09-14", "focused": False, "proposal": "focused"}]}
    )
    row = panel.focus_box.row_of("2026-09-14")
    assert row is not None and row.check.isEnabled() and len(row.buttons) == 2
    row.check.click()
    assert len(calls) == 1
    calls.clear()
    owner.invalidate_cache(LHS, sections=("powerplay",))
    owner._show_powerplay()
    assert held.names() == [name]
    assert owner._powerplay_pending == LHS
    return app, owner, held, name, calls


@pytest.mark.parametrize("state", ["updating", "previous", "failed"])
def test_previous_notice_spans_both_panes_and_prevents_old_decisions(cold_sheet, monkeypatch, state):
    app, owner, held, name, calls = _shown_with_live_focus(cold_sheet, monkeypatch)
    if state == "previous":
        owner.personal_powerplay_context_changed()
    elif state == "failed":

        def fail(*_args, **_kwargs):
            raise RuntimeError("Synthetic failure")

        monkeypatch.setattr(owner.engine, "powerplay_local_snapshot", fail)
        held.run(name)
    app.processEvents()
    panel = owner.powerplay_panel
    words = {
        "updating": "Résultat précédent · actualisation en cours",
        "previous": "Résultat précédent",
        "failed": "Résultat précédent · échec de l’actualisation",
    }
    _visible_global_notice(panel, i18n.tr(words[state]))
    assert i18n.tr(words[state]) not in panel.detail_text.toPlainText()
    # The old view is still readable, but stale focus decisions must not be dispatched.
    row = panel.focus_box.row_of("2026-09-14")
    if row is not None:
        assert not row.check.isEnabled()
        before = row.check.isChecked()
        row.check.click()
        QTest.keyClick(row.check, Qt.Key.Key_Space)
        assert row.check.isChecked() == before
        assert all(not button.isEnabled() for button in row.buttons)
        for button in row.buttons:
            button.click()
    assert panel.focus_box.fold.isEnabled()
    assert not calls


def test_success_removes_global_notice_and_restores_current_decisions(cold_sheet, monkeypatch):
    app, owner, held, name, calls = _shown_with_live_focus(cold_sheet, monkeypatch)
    panel = owner.powerplay_panel
    notice = _visible_global_notice(panel, i18n.tr("Résultat précédent · actualisation en cours"))
    held.run(name)
    app.processEvents()
    assert not notice.isVisibleTo(panel)
    # Present new data only after the real current callback has been accepted.
    assert owner._powerplay_details[LHS] is not None and not owner._powerplay_previous
    panel.focus_box.show_days({"address": LHS, "days": [{"day": "2026-09-14", "focused": False}]})
    row = panel.focus_box.row_of("2026-09-14")
    assert row is not None and row.check.isEnabled()
    row.check.click()
    assert len(calls) == 1


def test_decision_queued_by_previous_row_is_revoked_after_current_result(cold_sheet, monkeypatch):
    from emerit.app import focus_qt

    original = focus_qt.DayRow
    captures = []

    def capture_row(entry, decide, *args, **kwargs):
        row = original(entry, decide, *args, **kwargs)
        if entry.get("day") == "2026-09-14":
            captures.append((entry, decide))
        return row

    monkeypatch.setattr(focus_qt, "DayRow", capture_row)
    app, owner, held, name, calls = _shown_with_live_focus(cold_sheet, monkeypatch)
    assert captures
    old_entry, old_decide = captures[-1]
    held.run(name)
    app.processEvents()
    assert owner._powerplay_details[LHS] is not None and not owner._powerplay_previous
    panel = owner.powerplay_panel
    panel.focus_box.show_days({"address": LHS, "days": [{"day": "2026-09-14", "focused": False}]})
    new_row = panel.focus_box.row_of("2026-09-14")
    assert new_row is not None and new_row.check.isEnabled()
    # Deliver the old callback after the newer result and its controls are active.
    old_decide(old_entry, True, "")
    assert not calls
    new_row.check.click()
    assert len(calls) == 1


def test_powerplay_focus_write_refuses_source_change_before_deferred_wake(cold_sheet, monkeypatch):
    from emerit.app import focus_qt

    _app, engine, main, owner, held, _events = cold_sheet
    _start_and_wait(cold_sheet)
    name = owner._view("here_powerplay")
    held.run(name)
    _click_powerplay(owner)
    if held.names():
        held.run(name)
    assert owner._powerplay_shown == LHS and not owner._powerplay_previous
    writes = []
    monkeypatch.setattr(engine, "set_system_focus", lambda *args, **kwargs: writes.append((args, kwargs)))
    made = focus_qt.decision({"day": "2026-09-14", "focused": False}, True)
    assert owner._decide_powerplay_focus(made) is True
    assert len(writes) == 1
    writes.clear()
    revision = main.sheet_cache.source_revision(LHS, "powerplay")
    main.sheet_cache.invalidate(LHS, sections=("powerplay",))
    assert main.sheet_cache.source_revision(LHS, "powerplay") != revision
    assert not owner._powerplay_previous
    assert owner._decide_powerplay_focus(made) is False
    assert not writes


def test_powerplay_focus_write_refuses_suspension_until_current_render(cold_sheet, monkeypatch):
    from emerit.app import focus_qt

    _app, engine, _main, owner, held, _events = cold_sheet
    _start_and_wait(cold_sheet)
    name = owner._view("here_powerplay")
    held.run(name)
    _click_powerplay(owner)
    if held.names():
        held.run(name)
    assert owner._powerplay_evidence_current()
    writes = []
    monkeypatch.setattr(engine, "set_system_focus", lambda *args, **kwargs: writes.append((args, kwargs)))
    made = focus_qt.decision({"day": "2026-09-14", "focused": False}, True)
    owner.powerplay_panel.focus_box.invalidate_decisions()
    assert owner._powerplay_evidence_current()
    assert owner.powerplay_panel.focus_box._decisions_suspended
    assert owner._decide_powerplay_focus(made) is False
    assert not writes
    owner._render_powerplay(LHS, owner._powerplay_details[LHS])
    assert owner._powerplay_evidence_current()
    assert not owner.powerplay_panel.focus_box._decisions_suspended
    assert owner._decide_powerplay_focus(made) is True
    assert len(writes) == 1


def test_personal_photo_change_does_not_disable_current_independent_decisions(cold_sheet, monkeypatch):
    _app, engine, main, owner, held, _events = cold_sheet
    _start_and_wait(cold_sheet)
    name = owner._view("here_powerplay")
    held.run(name)
    _click_powerplay(owner)
    if held.names():
        held.run(name)
    panel = owner.powerplay_panel
    panel.focus_box.show_days({"address": LHS, "days": [{"day": "2026-09-14", "focused": False}]})
    row = panel.focus_box.row_of("2026-09-14")
    assert row is not None and row.check.isEnabled() and owner._powerplay_evidence_current()
    writes = []
    monkeypatch.setattr(engine, "set_system_focus", lambda *args, **kwargs: writes.append((args, kwargs)))
    revision = main.sheet_cache.source_revision(LHS, "powerplay")
    owner._powerplay_personal = {"address": LHS, "context": owner._personal_powerplay_context(), "photo": {}}
    owner.personal_powerplay_context_changed()
    assert owner._powerplay_personal is None and owner._powerplay_evidence_current()
    assert main.sheet_cache.source_revision(LHS, "powerplay") == revision
    assert row.check.isEnabled()
    row.check.click()
    assert len(writes) == 1


def test_stop_revokes_old_focus_callback_and_direct_write(cold_sheet, monkeypatch):
    from emerit.app import focus_qt

    _app, engine, _main, owner, held, _events = cold_sheet
    _start_and_wait(cold_sheet)
    name = owner._view("here_powerplay")
    held.run(name)
    _click_powerplay(owner)
    if held.names():
        held.run(name)
    original = focus_qt.DayRow
    captures = []

    def capture_row(entry, decide, *args, **kwargs):
        row = original(entry, decide, *args, **kwargs)
        captures.append((entry, decide))
        return row

    monkeypatch.setattr(focus_qt, "DayRow", capture_row)
    owner.powerplay_panel.focus_box.show_days({"address": LHS, "days": [{"day": "2026-09-14", "focused": False}]})
    assert len(captures) == 1
    old_entry, old_decide = captures[0]
    made = focus_qt.decision(old_entry, True)
    writes = []
    monkeypatch.setattr(engine, "set_system_focus", lambda *args, **kwargs: writes.append((args, kwargs)))
    assert owner._decide_powerplay_focus(made) is True and len(writes) == 1
    writes.clear()
    owner.stop_personal_powerplay()
    old_decide(old_entry, True, "")
    assert owner._decide_powerplay_focus(made) is False
    assert not writes


@pytest.mark.parametrize("late_kind", ["pending", "retry"])
def test_stop_retires_previous_photo_without_owner_reads_or_late_retry(cold_sheet, monkeypatch, late_kind):
    from emerit.app import focus_qt, system_sheet

    _app, engine, main, owner, held, events = cold_sheet
    owner, held, name = _previous_visible_with_pending(cold_sheet)
    _name, compute, receive = held.waiting.pop(0)
    result = compute()
    delayed = []
    if late_kind == "retry":
        # A stale receipt schedules the real bounded retry; retain its callback.
        with monkeypatch.context() as timer:
            timer.setattr(system_sheet.QTimer, "singleShot", lambda _delay, _parent, callback: delayed.append(callback))
            owner._cache_context_generation += 1
            receive(result)
        assert len(delayed) == 1 and owner._powerplay_pending is None
    else:
        assert owner._powerplay_pending == LHS

    owner._powerplay_personal = {"address": LHS, "context": ("synthetic",), "photo": {}}
    owner._powerplay_personal_notice = True
    panel = owner.powerplay_panel
    panel.show_text("<p>SyntheticStopPrivatePhoto</p>")
    assert "SyntheticStopPrivatePhoto" in panel._text_html
    assert "SyntheticStopPrivatePhoto" in panel.detail_text.toPlainText()
    text_serial, detail_serial = panel._text_render_serial, panel._detail_render_serial
    clear_history = panel.detail_text.clearHistory
    history_clears = []

    def clear_history_recorded():
        history_clears.append(True)
        clear_history()

    monkeypatch.setattr(panel.detail_text, "clearHistory", clear_history_recorded)
    assert owner._powerplay_previous
    main._appliers[name] = lambda _data: None
    before_seq = owner._powerplay_seq
    before_requests = events.count("request")
    clear_observations = []

    def observe_clear():
        clear_observations.append(
            (
                owner._powerplay_stopping,
                owner._powerplay_pending,
                owner._powerplay_pending_context,
                name in main._appliers,
            )
        )

    panel.detail_text.textChanged.connect(observe_clear)
    writes = []
    monkeypatch.setattr(engine, "set_system_focus", lambda *args, **kwargs: writes.append((args, kwargs)))
    made = focus_qt.decision({"day": "2026-09-14", "focused": False}, True)

    def forbidden(*_args, **_kwargs):
        pytest.fail("Stopping must not read another owner or repaint a previous result")

    with monkeypatch.context() as patch:
        patch.setattr(engine.live, "snapshot", forbidden)
        for method in (
            "_physical_target",
            "_powerplay_evidence_current",
            "_show_previous_powerplay",
            "_drop_powerplay_personal",
        ):
            patch.setattr(owner, method, forbidden)
        for method in ("show_detail", "show_waiting", "show_loading", "show_text"):
            patch.setattr(owner.powerplay_panel, method, forbidden)
        owner.stop_personal_powerplay()
        assert clear_observations and all(state == (True, None, None, False) for state in clear_observations)
        assert owner._powerplay_stopping and owner.powerplay_panel.focus_box._decisions_suspended
        assert owner._powerplay_personal is None and not owner._powerplay_personal_notice
        assert panel._text_html is None and not panel.detail_text.toPlainText()
        assert not panel.detail_text.isBackwardAvailable() and not panel.detail_text.isForwardAvailable()
        assert len(history_clears) == 1
        assert panel._text_render_serial == text_serial + 1
        assert panel._detail_render_serial == detail_serial + 1
        assert owner._powerplay_pending is None and owner._powerplay_pending_context is None
        assert owner._powerplay_personal_reacquire and name not in main._appliers
        assert owner._powerplay_seq == before_seq + (late_kind == "pending")
        if late_kind == "pending":
            receive(result)
        else:
            delayed[0]()
        owner.stop_personal_powerplay()  # Repeated shutdown remains safe.
        assert panel._text_html is None and not panel.detail_text.toPlainText()
        assert len(history_clears) == 2
        assert owner._powerplay_seq == before_seq + (late_kind == "pending")
        assert owner._decide_powerplay_focus(made) is False
        assert events.count("request") == before_requests and not writes


def test_stop_clears_hidden_powerplay_text_even_after_personal_state_retired(cold_sheet, monkeypatch):
    app, engine, _main, owner, _held, _events = cold_sheet
    assert owner.facet() == "todo"
    panel = owner.powerplay_panel
    panel.show_text("<p>SyntheticHiddenPrivatePhoto</p>")
    assert "SyntheticHiddenPrivatePhoto" in panel.detail_text.toPlainText()
    owner._powerplay_personal = None
    owner._powerplay_personal_notice = False

    def forbidden(*_args, **_kwargs):
        pytest.fail("Stopping must not consult live data or restore an old view")

    with monkeypatch.context() as patch:
        patch.setattr(engine.live, "snapshot", forbidden)
        for method in ("_physical_target", "_powerplay_evidence_current", "_show_previous_powerplay"):
            patch.setattr(owner, method, forbidden)
        for method in ("show_detail", "show_waiting", "show_loading", "show_text"):
            patch.setattr(panel, method, forbidden)
        owner.stop_personal_powerplay()
        app.processEvents()
        assert panel._text_html is None and not panel.detail_text.toPlainText()
        assert not panel.detail_text.isBackwardAvailable() and not panel.detail_text.isForwardAvailable()


def test_warm_cached_guide_reuses_public_detail_but_reacquires_private_on_click(cold_sheet):
    app, _engine, main, owner, held, events = cold_sheet
    _stabilize_bgs(owner)
    _start_and_wait(cold_sheet)
    name = owner._view("here_powerplay")
    held.run(name)
    key = owner._powerplay_cache_key()
    cached = main.sheet_cache.get(key, "powerplay")
    assert cached is not None and not cached.dirty and cached.received_at is not None
    received_at = cached.received_at
    _click_powerplay(owner)
    independent = owner._powerplay_details[LHS]
    detail = deepcopy(independent)
    marker = Section("Synthetic", key="metrics:cached-private-return")
    marker.p("SyntheticPreviouslyVisiblePrivatePhoto")
    detail["document"].sections.append(marker)
    photo = {
        "detail": detail,
        "card_key": "pp:cached-private-return",
        "calculated_at": "2026-09-14T22:00:00+00:00",
        "ranking_captured_at": "2026-09-14T21:00:00+00:00",
        "bindings": [],
        "ranking_epoch": _engine.ranking_epoch(),
    }
    owner._powerplay_personal = {"address": LHS, "context": owner._personal_powerplay_context(), "photo": photo}
    owner._render_powerplay(LHS, independent)
    assert owner.powerplay_panel.detail_text.isVisibleTo(main)
    assert "SyntheticPreviouslyVisiblePrivatePhoto" in owner.powerplay_panel.detail_text.toPlainText()
    owner.show_facet("todo")
    main.open_system(HOME, "Maison", facet="todo", allow_enrichment=False)
    QTest.qWait(20)
    if held.names():
        assert held.names() == [name]
        held.run(name)
    owner._powerplay_personal = {"address": HOME, "context": ("synthetic-old",), "photo": {}}
    count = events.count("request")
    main.open_system(LHS, None, facet="todo", allow_enrichment=False)
    QTest.qWait(20)
    assert owner.guide_address == LHS and owner._cache_active_key == key
    assert owner._powerplay_requested_at[LHS] == received_at
    assert owner._powerplay_personal is None and owner._powerplay_personal_reacquire
    assert not owner.powerplay_panel.detail_text.isVisibleTo(main)
    assert "SyntheticPreviouslyVisiblePrivatePhoto" not in owner.facet_texts["todo"].toPlainText()
    assert not held.names() and events.count("request") == count
    _click_powerplay(owner)
    assert owner._powerplay_personal is None and held.names() == [name]
    assert "SyntheticPreviouslyVisiblePrivatePhoto" not in owner.powerplay_panel.detail_text.toPlainText()
    assert events.count("request") == count + 1
    held.run(name)
    QTest.qWait(20)
    assert owner._powerplay_pending is None and owner._powerplay_shown == LHS
    assert not held.names() and events.count("request") == count + 1
    assert "SyntheticPreviouslyVisiblePrivatePhoto" not in owner.powerplay_panel.detail_text.toPlainText()


@pytest.mark.parametrize(
    "case",
    ["missing", "dirty", "expired", "future", "missing_revision", "changed_revision", "wrong_prose", "error", "empty"],
)
def test_cached_public_receipt_suppresses_only_valid_fresh_preload(cold_sheet, case):
    app, _engine, main, owner, held, _events = cold_sheet
    _stabilize_bgs(owner)
    _start_and_wait(cold_sheet)
    held.run(owner._view("here_powerplay"))
    cache = main.sheet_cache
    key = owner._powerplay_cache_key()
    pp = cache.get(key, "powerplay")
    guide = cache.get(key, "guide")
    assert pp is not None and pp.received_at is not None and guide is not None
    value = deepcopy(pp.value)
    if case == "missing":
        cache._entries[key].sections.pop("powerplay")
    elif case == "dirty":
        cache._entries[key].sections["powerplay"].dirty = True
    elif case == "expired":
        cache._entries[key].sections["powerplay"].received_at = pp.received_at - 120
    elif case == "future":
        cache._entries[key].sections["powerplay"].received_at = time.monotonic() + 120
    elif case == "missing_revision":
        value["source_revision"] = None
        assert cache.put(key, "powerplay", value, admission=pp.admission, received_at=pp.received_at)
    elif case == "changed_revision":
        cache.invalidate(LHS, sections=("powerplay",))
        cache._entries[key].sections["powerplay"].dirty = False
    elif case == "wrong_prose":
        language = "en" if key.language == "fr" else "fr"
        value["prose_key"] = (language, key.terms_language, value["prose_key"][2])
        assert cache.put(key, "powerplay", value, admission=pp.admission, received_at=pp.received_at)
    elif case == "error":
        value["error"] = "Synthetic error"
        assert cache.put(key, "powerplay", value, admission=pp.admission, received_at=pp.received_at)
    elif case == "empty":
        value["detail"] = None
        assert cache.put(key, "powerplay", value, admission=pp.admission, received_at=pp.received_at)
    owner._restore_cached_submodels()
    assert owner._powerplay_personal is None and owner._powerplay_personal_reacquire
    assert owner._cached_powerplay_preload_ready() is (case == "empty")
    if case == "empty":
        assert LHS not in owner._powerplay_details
        assert owner._powerplay_requested_at[LHS] == pp.received_at
    owner._powerplay_preload_attempted = None
    count = _events.count("request")
    owner._render_received_guide(guide.value, guide.admission, cached=True)
    assert (owner._powerplay_preload_arm is None) is (case == "empty")
    if case != "empty":
        _wait_until(app, lambda: _events.count("request") == count + 1)
        assert held.names() == [owner._view("here_powerplay")]
    else:
        QTest.qWait(20)
        assert _events.count("request") == count and not held.names()
