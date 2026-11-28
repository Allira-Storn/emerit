"""Synthetic offscreen integration witnesses for the local Destinations ranking."""

import threading
import time
from datetime import timedelta

import pytest

from emerit.app import local_ranking_engine, qt
from emerit.app.local_ranking_store import LocalResourceLimit
from emerit.records import MarketItem
from emerit.storage import db, repo
from tests.test_candidates import NOW, _ago, _ring
from tests.test_fit import qapp  # noqa: F401
from tests.test_local_ranking_engine_20261110 import _ready

pytest_plugins = ("tests.test_ship_roles_engine",)


def _until(app, predicate, timeout=10):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("synthetic Qt operation timed out")


def _close_window(window, coordinator):
    """Retire this test's workers and window without draining unrelated Qt events."""
    from PySide6.QtCore import QCoreApplication, QEvent, QTimer
    from shiboken6 import isValid

    assert isValid(window)
    for timer in window.findChildren(QTimer):
        timer.stop()
    window.engine.unsubscribe(window.listener)
    window._close_opening()
    window._detach_back_filter()
    window.stop_views()
    workers = [value for value in vars(window).values() if isinstance(value, qt.ViewWorker)]
    nearby = getattr(getattr(window, "rare_nearby_panel", None), "_worker", None)
    if isinstance(nearby, qt.ViewWorker):
        workers.append(nearby)
    for worker in workers:
        worker.stop()
        assert not worker._thread.is_alive()
    coordinator.shutdown()
    window.deleteLater()
    QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)
    assert not isValid(window)


def test_default_local_view_persists_only_after_choosing_a_filter(owner, qapp):  # noqa: F811
    import json

    engine, settings, coordinator, _limits = _ready(owner)
    window = qt.MainWindow(engine, settings)
    try:
        window.timer.stop()
        window._show_reference(engine.reference_info())
        assert window._ui_filter() == qt.present.UI_DEFAULT_FILTER
        window.local_ranking_button.click()
        assert window._local_mode
        assert any(row["system_name"] == "Synthetic 1" for row in window.visible_rows)
        assert engine.flush_writes(10)
        assert engine.ui_state("candidates_filter") is None and engine.ui_state("candidates_columns") is None
        window.commodity_filter.setText("platinum")
        window.refresh_candidates_table(force=True)
        assert engine.flush_writes(10)
        assert json.loads(engine.ui_state("candidates_filter"))["commodity"] == "platinum"
        assert engine.ui_state("candidates_columns") is not None
        window.commodity_filter.clear()
        window.refresh_candidates_table(force=True)
        assert engine.flush_writes(10)
        assert qt.present.CandidateFilter.from_dict(json.loads(engine.ui_state("candidates_filter"))) == (
            qt.present.UI_DEFAULT_FILTER
        )
    finally:
        _close_window(window, coordinator)


def test_local_window_calculates_and_can_return_to_global(owner, qapp):  # noqa: F811
    engine, settings, _coordinator, _limits = _ready(owner)
    window = qt.MainWindow(engine, settings)
    try:
        window.timer.stop()
        window.distance_filter.setValue(10)
        window._show_reference(engine.reference_info())
        assert window._local_reference_info["name"] == "Kamadhenu"
        assert window._local_reference_info["known"]
        assert window.local_ranking_button.isEnabled()
        window.local_ranking_button.click()
        assert window._local_mode, window.local_ranking_status.text()
        assert window._ranking_display_state in ("local_current", "local_dated")
        assert window.freshness.text() == "Local partiel"
        assert "Classement local partiel" in window.local_ranking_status.text()
        assert "Calcul terminé" in window.local_ranking_status.text()
        assert "Capture des données" in window.local_ranking_status.text()
        assert " UTC · " in window.local_ranking_status.text()
        assert "évalués : 1" in window.local_ranking_status.text()
        assert window._local_request.center_name == "Kamadhenu"
        assert window._local_request.radius_ly == 10
        assert [row["system_name"] for row in window.visible_rows] == ["Synthetic 1"]
        request = window._local_request
        window.search_filter.setText("No matching candidate")
        assert not window.visible_rows
        assert window._local_request is request
        assert "Aucun résultat" in window.destinations_empty.title.text()
        window.search_filter.clear()
        assert [row["system_name"] for row in window.visible_rows] == ["Synthetic 1"]
        assert repo.latest_candidate_run(engine._job_conn) is None
        assert window.global_ranking_button.isEnabled()
        window.global_ranking_button.click()
        assert not window._local_mode
        assert window._ranking_display_state == "unavailable"
        assert repo.latest_candidate_run(engine._job_conn) is None
    finally:
        _close_window(window, engine._local_ranking)


def test_background_global_publication_preserves_local_ranking_and_job_status(owner, qapp, monkeypatch):  # noqa: F811
    engine, settings, coordinator, _limits = _ready(owner)
    window = qt.MainWindow(engine, settings)
    try:
        window.timer.stop()
        window.show()
        window.tabs.setCurrentWidget(window.candidates_page)
        window.distance_filter.setValue(10)
        window._show_reference(engine.reference_info())
        window.calculate_local_ranking()
        local = window._local_request
        assert local is not None and window.visible_rows
        window.tabs.setCurrentWidget(window.squad_page)
        reads = []
        request = window._request_view

        def observe(name, compute, apply):
            if name in ("choices", "table"):
                reads.append(name)
            request(name, compute, apply)

        monkeypatch.setattr(window, "_request_view", observe)
        window.on_engine_event("job", {"name": "candidates", "running": True})
        assert window._ranking_running and window.statusBar().currentMessage()
        window.on_engine_event("candidates", {})
        window.flush_pending()
        assert not reads
        window.tabs.setCurrentWidget(window.candidates_page)
        assert reads == ["table"] and window._local_request is local
        assert [row["system_name"] for row in window.visible_rows] == ["Synthetic 1"]
    finally:
        _close_window(window, coordinator)


def test_radius_change_revokes_local_result_without_reusing_it(owner, qapp):  # noqa: F811
    engine, settings, coordinator, _limits = _ready(owner)
    window = qt.MainWindow(engine, settings)
    try:
        window.timer.stop()
        window.distance_filter.setValue(10)
        window._local_reference_info = {"name": "Kamadhenu", "mode": "profile", "known": True}
        window.calculate_local_ranking()
        request = window._local_request
        assert request is not None
        window.distance_filter.setValue(5)
        assert not window._local_mode
        assert not coordinator.is_request_current(request)
        assert "rayon a changé" in window.local_ranking_status.text()
        assert repo.latest_candidate_run(engine._job_conn) is None
    finally:
        _close_window(window, coordinator)


def test_local_request_requires_known_origin_and_finite_radius(owner, qapp):  # noqa: F811
    engine, settings, coordinator, _limits = _ready(owner)
    window = qt.MainWindow(engine, settings)
    try:
        window.timer.stop()
        window.distance_filter.setValue(0)
        window.calculate_local_ranking()
        assert "Choisis un rayon" in window.local_ranking_status.text()
        window.distance_filter.setValue(10)
        window._local_reference_info = {"name": "Kamadhenu", "known": False}
        window.calculate_local_ranking()
        assert "coordonnées sont connues" in window.local_ranking_status.text()
        assert not window._local_mode
        assert repo.latest_candidate_run(engine._job_conn) is None
    finally:
        _close_window(window, coordinator)


def test_resource_failure_is_explicit_and_does_not_publish(owner, qapp, monkeypatch):  # noqa: F811
    engine, settings, coordinator, _limits = _ready(owner)
    window = qt.MainWindow(engine, settings)
    try:
        window.timer.stop()
        window.distance_filter.setValue(10)
        window._local_reference_info = {"name": "Kamadhenu", "mode": "profile", "known": True}

        def refuse(*_args):
            raise LocalResourceLimit("synthetic resource limit")

        monkeypatch.setattr(coordinator, "request", refuse)
        window.calculate_local_ranking()
        assert "limite de ressources" in window.local_ranking_status.text()
        assert "rayon plus petit" in window.local_ranking_status.text()
        assert not window._local_mode
        assert repo.latest_candidate_run(engine._job_conn) is None
    finally:
        _close_window(window, coordinator)


def test_actions_use_system_identity_and_refuse_revoked_local_rows(owner, qapp, monkeypatch):  # noqa: F811
    engine, settings, coordinator, _limits = _ready(owner)
    window = qt.MainWindow(engine, settings)
    try:
        window.timer.stop()
        window.distance_filter.setValue(10)
        window._show_reference(engine.reference_info())
        window.calculate_local_ranking()
        assert window._local_mode and window.visible_rows
        window.candidates_table.selectRow(0)
        opened = []
        copied = []
        monkeypatch.setattr(window, "open_system", lambda *args, **kwargs: opened.append((args, kwargs)))
        monkeypatch.setattr(window, "_copy_name", copied.append)
        window.copy_selected_candidate()
        window.open_detail_sheet()
        assert copied == ["Synthetic 1"]
        assert opened == [((1, "Synthetic 1"), {"facet": "mining"})]
        assert "candidate_id" not in window.visible_rows[0]
        coordinator.issue_scope_receipt(engine._local_scope_authority)
        window.on_candidate_double_clicked(0, 1)
        assert len(opened) == 1
        assert not window._local_mode
        assert "contexte a changé" in window.local_ranking_status.text()
        assert repo.latest_candidate_run(engine._job_conn) is None
    finally:
        _close_window(window, coordinator)


def test_refresh_keeps_choices_and_filter_for_the_owned_local_result(owner, qapp, monkeypatch):  # noqa: F811
    engine, settings, coordinator, _limits = _ready(owner)
    window = qt.MainWindow(engine, settings)
    try:
        window.timer.stop()
        window.distance_filter.setValue(10)
        window._show_reference(engine.reference_info())
        window.calculate_local_ranking()
        request = window._local_request
        window.search_filter.setText("Synthetic")
        before = window._current_filter()

        def unexpected_choices(_request):
            raise AssertionError("the immutable local choices were reread")

        monkeypatch.setattr(coordinator, "choices", unexpected_choices)
        window.refresh_candidates()
        window._apply_choices({"power": ["obsolete global choice"], "_ranking_epoch": engine.ranking_epoch()})
        assert window._local_request is request
        assert window._current_filter() == before
        assert window._local_mode
    finally:
        _close_window(window, coordinator)


def test_menu_actions_are_revoked_for_old_result_and_global_return(owner, qapp, monkeypatch):  # noqa: F811
    from emerit.app import system_menu

    engine, settings, coordinator, _limits = _ready(owner)
    window = qt.MainWindow(engine, settings)
    calls = []
    try:
        window.timer.stop()
        window.distance_filter.setValue(10)
        window._show_reference(engine.reference_info())
        window.calculate_local_ranking()
        monkeypatch.setattr(window.strategy_page, "cards_of", lambda _address: [{"kind": "powerplay"}])
        monkeypatch.setattr(window.strategy_page, "target_kind", lambda _address: None)
        monkeypatch.setattr(window.strategy_page, "target_address", lambda *args: calls.append(("target", args)))
        monkeypatch.setattr(window.strategy_page, "share_card", lambda *args: calls.append(("share", args)))
        monkeypatch.setattr(window, "open_system", lambda *args, **kw: calls.append(("open", args, kw)))
        monkeypatch.setattr(window, "_copy_name", lambda *args: calls.append(("copy", args)))
        monkeypatch.setattr(system_menu, "_card_label", lambda _card, _several: "synthetic share")
        first = window.candidate_menu(0)
        assert first is not None
        window.calculate_local_ranking()
        for action in first.actions():
            if not action.isSeparator():
                action.trigger()
        assert calls == []
        second = window.candidate_menu(0)
        assert second is not None
        window.show_global_ranking()
        for action in second.actions():
            if not action.isSeparator():
                action.trigger()
        assert calls == []
        assert repo.latest_candidate_run(engine._job_conn) is None
    finally:
        _close_window(window, coordinator)


def test_local_read_failure_is_visible_and_can_recover(owner, qapp, monkeypatch):  # noqa: F811
    engine, settings, coordinator, _limits = _ready(owner)
    window = qt.MainWindow(engine, settings)
    try:
        window.timer.stop()
        window.distance_filter.setValue(10)
        window._show_reference(engine.reference_info())
        window.calculate_local_ranking()
        request = window._local_request
        original = coordinator.requalify

        def fail(_request):
            raise RuntimeError("synthetic private detail")

        monkeypatch.setattr(coordinator, "requalify", fail)
        window.refresh_candidates_table()
        assert window._local_mode and window._local_request is request
        assert "lecture du classement local a échoué" in window.local_ranking_status.text()
        assert "synthetic private detail" not in window.freshness.toolTip()
        monkeypatch.setattr(coordinator, "requalify", original)
        window.refresh_candidates_table()
        assert window.visible_rows
        assert window._local_request is request
        assert repo.latest_candidate_run(engine._job_conn) is None
    finally:
        _close_window(window, coordinator)


def test_real_worker_cleans_retired_store_off_ui_and_retries(owner, qapp, monkeypatch):  # noqa: F811
    engine, settings, coordinator, _limits = _ready(owner)
    window = qt.MainWindow(engine, settings)
    entered = threading.Event()
    release = threading.Event()
    attempts = []
    try:
        window.timer.stop()
        window.distance_filter.setValue(10)
        window._show_reference(engine.reference_info())
        window.calculate_local_ranking()
        assert window._local_mode and window.visible_rows
        assert coordinator._admitted is not None
        window.views = qt.ViewWorker(window._deliver_view, thread_name="synthetic-general")
        window.local_ranking_views = qt.ViewWorker(
            window._deliver_view, thread_name="synthetic-local-cleanup", finalizer=window._finish_local_worker
        )
        window.flush_pending()
        drained = threading.Event()
        assert window.views is not None
        window.views.request("synthetic_local_read_drain", drained.set)
        _until(qapp, drained.is_set)
        store = coordinator._admitted[2]
        original = store.close

        def slow_once():
            attempts.append(threading.current_thread())
            entered.set()
            assert release.wait(5)
            if len(attempts) == 1:
                raise OSError("synthetic first cleanup failure")
            original()

        monkeypatch.setattr(store, "close", slow_once)
        started = time.monotonic()
        window.show_global_ranking()
        assert time.monotonic() - started < 1
        assert entered.wait(5)
        assert not window._local_mode
        release.set()
        _until(qapp, lambda: len(attempts) >= 2 and store._closed)
        assert window.local_ranking_views is not None
        assert all(thread is window.local_ranking_views._thread for thread in attempts)
        assert not store._path.exists()
        assert repo.latest_candidate_run(engine._job_conn) is None
    finally:
        release.set()
        _close_window(window, coordinator)


def test_real_worker_replaces_local_choices_and_returns_global(owner, qapp):  # noqa: F811
    engine, settings, coordinator, _limits = _ready(owner)
    window = qt.MainWindow(engine, settings, background_views=True)
    try:
        window.timer.stop()
        window.distance_filter.setValue(10)
        window._show_reference(engine.reference_info())
        window.calculate_local_ranking()
        _until(qapp, lambda: window._local_mode and bool(window.visible_rows))
        first = window._local_request
        window.search_filter.setText("Synthetic")
        _until(qapp, lambda: bool(window.visible_rows))
        window.calculate_local_ranking()
        _until(qapp, lambda: window._local_mode and window._local_request is not first and bool(window.visible_rows))
        second = window._local_request
        before = window._current_filter()
        window._apply_choices({"power": ["obsolete global choice"], "_ranking_epoch": engine.ranking_epoch()})
        assert window._current_filter() == before
        assert before.search == "Synthetic"
        assert not coordinator.is_request_current(first)
        assert coordinator.is_request_current(second)
        window.show_global_ranking()
        assert not window._local_mode
        assert not coordinator.is_request_current(second)
        assert repo.latest_candidate_run(engine._job_conn) is None
    finally:
        _close_window(window, coordinator)


def test_shutdown_revokes_scope_before_waiting_for_real_worker(owner, qapp, monkeypatch):  # noqa: F811
    from emerit import candidates

    engine, settings, coordinator, _limits = _ready(owner)
    window = qt.MainWindow(engine, settings, background_views=True)
    entered = threading.Event()
    finished = threading.Event()
    try:
        window.timer.stop()
        window.distance_filter.setValue(10)
        window._show_reference(engine.reference_info())

        def held_calculation(*_args, **kwargs):
            active = coordinator._scope
            entered.set()
            deadline = time.monotonic() + 5
            while coordinator._owner.is_current(active.generation) and time.monotonic() < deadline:
                time.sleep(0.01)
            try:
                kwargs["pace"]()
            finally:
                finished.set()

        monkeypatch.setattr(candidates, "generate_messages", held_calculation)
        window.calculate_local_ranking()
        assert entered.wait(5)
        scope = window._local_scope
        started = time.monotonic()
        window.stop_views()
        assert time.monotonic() - started < 4
        assert finished.wait(1)
        assert not coordinator._owner.is_current(scope.generation)
        assert repo.latest_candidate_run(engine._job_conn) is None
    finally:
        _close_window(window, coordinator)


def test_real_worker_requalifies_ticks_without_resorting_rows(owner, qapp, monkeypatch):  # noqa: F811
    engine, settings, coordinator, _limits = _ready(owner)
    window = qt.MainWindow(engine, settings, background_views=True)
    try:
        window.timer.stop()
        assert engine.flush_writes(10)
        monkeypatch.setattr(window, "_persist", lambda *_args: None)
        window.distance_filter.setValue(10)
        window._show_reference(engine.reference_info())
        window.calculate_local_ranking()
        _until(qapp, lambda: window._local_mode and bool(window.visible_rows))
        store = coordinator._admitted[2]
        original_page = store.page
        original_check = coordinator.requalify
        pages = []
        checks = []

        def count_page(*args, **kwargs):
            pages.append(1)
            return original_page(*args, **kwargs)

        def count_check(*args, **kwargs):
            checks.append(1)
            return original_check(*args, **kwargs)

        monkeypatch.setattr(store, "page", count_page)
        monkeypatch.setattr(coordinator, "requalify", count_check)
        for expected in range(1, 4):
            window.refresh_candidates_table()
            _until(qapp, lambda target=expected: len(checks) >= target)
        assert not pages
        _until(qapp, lambda: window._ranking_display_state == "local_current")
        other = db.connect(settings.db_path)
        try:
            other.execute("BEGIN IMMEDIATE")
            repo.record_market_observations(
                other, 101, _ago(0), None, "eddn", [MarketItem("bromellite", 45000, 0, 3000, 0)], None
            )
            other.execute("COMMIT")
        finally:
            other.close()
        window.refresh_candidates_table()
        _until(qapp, lambda: len(checks) >= 4 and window._ranking_display_state == "local_dated")
        assert not pages
        assert "données modifiées depuis le calcul" in window.local_ranking_status.text()
        assert repo.latest_candidate_run(engine._job_conn) is None
    finally:
        _close_window(window, coordinator)


def test_age_filter_and_observed_label_follow_synthetic_clock(owner, qapp):  # noqa: F811
    engine, settings, coordinator, _limits = _ready(owner)
    with engine._job_lock:
        writer = engine._job_conn
        _ring(writer, 1, "Synthetic 1", 1, "Synthetic 1 1", [("Synthetic 1 1 A Ring", "eRingClass_Icy")])
        repo.upsert_ring_signals(
            writer, 1, "Synthetic 1", 1, "Synthetic 1 1 A Ring", {"bromellite": 2}, _ago(0), "eddn"
        )
        repo.record_market_observations(
            writer, 101, _ago(0), None, "eddn", [MarketItem("bromellite", 45000, 0, 3000, 0)], None
        )
    moments = [NOW + timedelta(minutes=10)]
    engine.clock = lambda: moments[0]
    window = qt.MainWindow(engine, settings)
    try:
        window.timer.stop()
        window.distance_filter.setValue(10)
        window._show_reference(engine.reference_info())
        window.calculate_local_ranking()
        assert len(window.visible_rows) == 1
        observed = qt.present.COLUMN_INDEX["observed"]
        assert window._table_cells[0][observed] == "10 min · récent"
        moments[0] = NOW + timedelta(minutes=20)
        window.refresh_candidates_table()
        assert window._table_cells[0][observed] == "20 min · récent"
        window.age_filter.setValue(1)
        assert len(window.visible_rows) == 1
        moments[0] = NOW + timedelta(hours=1, minutes=1)
        window.refresh_candidates_table()
        assert not window.visible_rows
        assert window._empty_inputs["filtered"] == 0
        assert window._empty_inputs["total"] == 1
        assert repo.latest_candidate_run(engine._job_conn) is None
    finally:
        _close_window(window, coordinator)


def test_age_batches_stop_when_local_page_is_revoked(owner, qapp, monkeypatch):  # noqa: F811
    engine, settings, coordinator, _limits = _ready(owner)
    window = qt.MainWindow(engine, settings)
    try:
        window.timer.stop()
        window.distance_filter.setValue(10)
        window._show_reference(engine.reference_info())
        window.calculate_local_ranking()
        row = window.visible_rows[0]
        cells = window._table_cells[0]
        tips = window._table_tips[0]
        window.visible_rows = [row] * 201
        window._table_cells = [list(cells) for _ in range(201)]
        window._table_tips = [list(tips) for _ in range(201)]
        window.candidates_table.setRowCount(201)
        calls = []
        original = qt.present.candidate_tooltips

        def counted(*args, **kwargs):
            calls.append(1)
            return original(*args, **kwargs)

        monkeypatch.setattr(qt.present, "candidate_tooltips", counted)
        window._local_age_minute = None
        window._refresh_local_ages(NOW + timedelta(minutes=2), window._candidate_rows_context())
        assert len(calls) == 100
        window.show_global_ranking()
        qapp.processEvents()
        assert len(calls) == 100
        assert not window._local_mode
    finally:
        _close_window(window, coordinator)


def test_age_batches_finish_on_replacement_page_in_same_minute(owner, qapp, monkeypatch):  # noqa: F811
    engine, settings, coordinator, _limits = _ready(owner)
    window = qt.MainWindow(engine, settings)
    try:
        window.timer.stop()
        window.distance_filter.setValue(10)
        window._show_reference(engine.reference_info())
        window.calculate_local_ranking()
        assert engine.flush_writes(10)
        qapp.processEvents()
        window.coalesce.stop()
        window.pending.clear()
        assert window._local_mode and coordinator.is_request_current(window._local_request)
        original_row = window.visible_rows[0]
        cells = window._table_cells[0]
        tips = window._table_tips[0]
        first = {**original_row, "best_sell_price": 100, "best_price_observed_at": NOW.isoformat()}
        second = {
            **original_row,
            "best_sell_price": 200,
            "best_price_observed_at": (NOW - timedelta(minutes=2)).isoformat(),
        }
        window.visible_rows = [first] * 201
        window._table_cells = [list(cells) for _ in range(201)]
        window._table_tips = [list(tips) for _ in range(201)]
        window.candidates_table.setRowCount(201)
        calls = []
        original = qt.present.candidate_tooltips

        def counted(*args, **kwargs):
            calls.append(args[0]["best_sell_price"])
            return original(*args, **kwargs)

        monkeypatch.setattr(qt.present, "candidate_tooltips", counted)
        moment = NOW + timedelta(minutes=2)
        window._local_age_minute = None
        context = window._candidate_rows_context()
        window._refresh_local_ages(moment, context)
        assert calls == [100] * 100
        window.visible_rows = [second] * 201
        window._table_cells = [list(cells) for _ in range(201)]
        window._table_tips = [list(tips) for _ in range(201)]
        window._refresh_local_ages(moment, context)
        revision = window._local_age_revision
        _until(qapp, lambda: getattr(window, "_local_age_completed_revision", None) == revision)
        assert calls == [100] * 100 + [200] * 201
        observed = qt.present.COLUMN_INDEX["observed"]
        assert [window._table_cells[index][observed] for index in (0, 100, 200)] == ["4 min · récent"] * 3
    finally:
        _close_window(window, coordinator)


def test_age_batches_finish_latest_revision_after_coalesced_refresh(owner, qapp, monkeypatch):  # noqa: F811
    engine, settings, coordinator, _limits = _ready(owner)
    window = qt.MainWindow(engine, settings)
    try:
        window.timer.stop()
        window.show()
        window.tabs.setCurrentWidget(window.candidates_page)
        window.distance_filter.setValue(10)
        window._show_reference(engine.reference_info())
        window.calculate_local_ranking()
        assert engine.flush_writes(10)
        qapp.processEvents()
        window.coalesce.stop()
        window.pending.clear()
        assert window._local_mode and coordinator.is_request_current(window._local_request)
        moment = NOW + timedelta(minutes=2)
        engine.clock = lambda: moment
        row = {
            **window.visible_rows[0],
            "best_sell_price": 200,
            "best_price_observed_at": (NOW - timedelta(minutes=2)).isoformat(),
        }
        cells, tips = window._table_cells[0], window._table_tips[0]
        window.visible_rows = [row] * 201
        window._table_cells = [list(cells) for _ in range(201)]
        window._table_tips = [list(tips) for _ in range(201)]
        window.candidates_table.setRowCount(201)
        calls = []
        original_tips = qt.present.candidate_tooltips
        original_refresh = window.refresh_candidates
        refreshed = []

        def counted(*args, **kwargs):
            calls.append(1)
            return original_tips(*args, **kwargs)

        def refresh():
            refreshed.append(1)
            return original_refresh()

        monkeypatch.setattr(qt.present, "candidate_tooltips", counted)
        monkeypatch.setattr(window, "refresh_candidates", refresh)
        window._local_age_minute = None
        window._refresh_local_ages(moment, window._candidate_rows_context())
        window.pending.add("candidates")
        window.coalesce.start(0)
        _until(
            qapp,
            lambda: refreshed and getattr(window, "_local_age_completed_revision", None) == window._local_age_revision,
        )
        assert len(calls) >= 201
        observed = qt.present.COLUMN_INDEX["observed"]
        assert [window._table_cells[index][observed] for index in range(201)] == ["4 min · récent"] * 201
        context = window._candidate_rows_context()
        expected = original_tips(row, window.rules, moment, lang=context.lang, terms_code=context.terms_code)
        for index in range(201):
            for key in ("price", "demand", "observed", "penalties"):
                column = qt.present.COLUMN_INDEX[key]
                assert window._table_tips[index][column] == expected[column]
        assert window._local_mode and coordinator.is_request_current(window._local_request)
    finally:
        _close_window(window, coordinator)


def test_delayed_callbacks_are_inert_after_window_and_engine_stop(owner, qapp, monkeypatch):  # noqa: F811
    engine, settings, coordinator, _limits = _ready(owner)
    window = qt.MainWindow(engine, settings)
    try:
        window.timer.stop()
        window.distance_filter.setValue(10)
        window._show_reference(engine.reference_info())
        window.calculate_local_ranking()
        assert window._local_mode
        old_menu = window.candidate_menu(0)
        assert old_menu is not None
        window.stop_views()
        engine.stop()
        calls = []
        monkeypatch.setattr(coordinator, "issue_scope_receipt", lambda *_args: calls.append("issue"))
        monkeypatch.setattr(window, "_request_view", lambda *_args, **_kwargs: calls.append("view"))
        monkeypatch.setattr(window, "open_system", lambda *_args, **_kwargs: calls.append("open"))
        monkeypatch.setattr(window, "_copy_name", lambda *_args: calls.append("copy"))
        window.pending.add("candidates")
        window.flush_pending()
        window.on_engine_event("view:table", {})
        window.refresh_candidates()
        window.refresh_candidates_table()
        window.show_global_ranking()
        window.calculate_local_ranking()
        window.on_candidate_double_clicked(0, 1)
        for action in old_menu.actions():
            if not action.isSeparator():
                action.trigger()
        qapp.processEvents()
        assert not calls
        assert not window.pending
        assert not window._local_mode and window._local_request is None
    finally:
        _close_window(window, coordinator)


def test_local_start_does_not_update_window_if_engine_stops_during_admission(owner, qapp, monkeypatch):  # noqa: F811
    engine, settings, coordinator, _limits = _ready(owner)
    window = qt.MainWindow(engine, settings)
    try:
        window.timer.stop()
        window.distance_filter.setValue(10)
        window._show_reference(engine.reference_info())
        before = window.local_ranking_status.text()

        def stop_during_admission(_authority):
            engine.stop_event.set()
            raise local_ranking_engine.LocalRankingRefused("synthetic stopped owner")

        monkeypatch.setattr(coordinator, "issue_scope_receipt", stop_during_admission)
        window.calculate_local_ranking()
        assert window.local_ranking_status.text() == before
        assert not window._local_mode
    finally:
        _close_window(window, coordinator)


def test_global_return_handles_concurrent_engine_stop_without_masking_active_errors(owner, qapp, monkeypatch):  # noqa: F811
    engine, settings, coordinator, _limits = _ready(owner)
    window = qt.MainWindow(engine, settings)
    try:
        window.timer.stop()
        window.distance_filter.setValue(10)
        window._show_reference(engine.reference_info())
        window.calculate_local_ranking()
        assert window._local_mode
        original_request = window._local_request

        def active_error(_authority):
            raise local_ranking_engine.LocalRankingRefused("synthetic active failure")

        monkeypatch.setattr(coordinator, "issue_scope_receipt", active_error)
        with pytest.raises(local_ranking_engine.LocalRankingRefused, match="active failure"):
            window.show_global_ranking()
        assert window._local_mode and window._local_request is original_request

        def stop_during_return(_authority):
            engine.stop_event.set()
            raise local_ranking_engine.LocalRankingRefused("synthetic stopped owner")

        monkeypatch.setattr(coordinator, "issue_scope_receipt", stop_during_return)
        window.show_global_ranking()
        assert not window._local_mode
    finally:
        _close_window(window, coordinator)


def test_global_return_does_not_dispatch_if_engine_stops_after_revocation(owner, qapp, monkeypatch):  # noqa: F811
    engine, settings, coordinator, _limits = _ready(owner)
    window = qt.MainWindow(engine, settings)
    try:
        window.timer.stop()
        window.distance_filter.setValue(10)
        window._show_reference(engine.reference_info())
        window.calculate_local_ranking()
        assert window._local_mode
        before = window.local_ranking_status.text()
        original = coordinator.issue_scope_receipt
        dispatch = []

        def revoke_then_stop(authority):
            receipt = original(authority)
            engine.stop_event.set()
            return receipt

        monkeypatch.setattr(coordinator, "issue_scope_receipt", revoke_then_stop)
        monkeypatch.setattr(window, "_schedule_local_cleanup", lambda: dispatch.append("cleanup"))
        monkeypatch.setattr(window, "refresh_candidates", lambda: dispatch.append("refresh"))
        window.show_global_ranking()
        assert not dispatch
        assert not window._local_mode and window._local_request is None and window._local_scope is None
        assert window.local_ranking_status.text() == before
    finally:
        _close_window(window, coordinator)


def test_local_start_does_not_dispatch_if_engine_stops_after_observation(owner, qapp, monkeypatch):  # noqa: F811
    engine, settings, coordinator, _limits = _ready(owner)
    window = qt.MainWindow(engine, settings)
    try:
        window.timer.stop()
        window.distance_filter.setValue(10)
        window._show_reference(engine.reference_info())
        window.calculate_local_ranking()
        assert window._local_mode and window.visible_rows
        old_request = window._local_request
        before = window.local_ranking_status.text()
        original = coordinator.observe
        dispatch = []

        def observe_then_stop(*args):
            scope = original(*args)
            engine.stop_event.set()
            return scope

        monkeypatch.setattr(coordinator, "observe", observe_then_stop)
        monkeypatch.setattr(coordinator, "request", lambda *_args: dispatch.append("request"))
        window.calculate_local_ranking()
        assert not dispatch
        assert not window._local_mode and window._local_scope is None and window._local_request is None
        assert not coordinator.is_request_current(old_request)
        assert window.local_ranking_status.text() == before
    finally:
        _close_window(window, coordinator)


def test_local_recalculation_observation_failure_hides_revoked_previous_result(owner, qapp, monkeypatch):  # noqa: F811
    engine, settings, coordinator, _limits = _ready(owner)
    window = qt.MainWindow(engine, settings)
    try:
        window.timer.stop()
        window.distance_filter.setValue(10)
        window._show_reference(engine.reference_info())
        window.calculate_local_ranking()
        assert window._local_mode and window.visible_rows
        old_request = window._local_request

        def fail_observation(*_args):
            raise local_ranking_engine.LocalRankingRefused("synthetic invalid observation")

        monkeypatch.setattr(coordinator, "observe", fail_observation)
        window.calculate_local_ranking()
        assert not window._local_mode and window._local_request is None and not window.visible_rows
        assert not window.global_ranking_button.isEnabled()
        assert window.global_ranking_button.toolTip() == "Affiché : classement global"
        assert not coordinator.is_request_current(old_request)
        assert "ne peut pas démarrer" in window.local_ranking_status.text()
        assert repo.latest_candidate_run(engine._job_conn) is None
    finally:
        _close_window(window, coordinator)


def test_local_recalculation_revocation_failure_retains_previous_result(owner, qapp, monkeypatch):  # noqa: F811
    engine, settings, coordinator, _limits = _ready(owner)
    window = qt.MainWindow(engine, settings)
    try:
        window.timer.stop()
        window.distance_filter.setValue(10)
        window._show_reference(engine.reference_info())
        window.calculate_local_ranking()
        assert window._local_mode and window.visible_rows
        old_request, old_rows = window._local_request, window.visible_rows

        def fail_revocation(_authority):
            raise local_ranking_engine.LocalRankingRefused("synthetic invalid revocation")

        monkeypatch.setattr(coordinator, "issue_scope_receipt", fail_revocation)
        window.calculate_local_ranking()
        assert window._local_mode and window._local_request is old_request and window.visible_rows is old_rows
        assert coordinator.is_request_current(old_request)
        assert "ne peut pas démarrer" in window.local_ranking_status.text()
    finally:
        _close_window(window, coordinator)
