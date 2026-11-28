# SPDX-License-Identifier: GPL-3.0-or-later
"""An admitted native guide exposes one private basket and no gesture-owned reader."""

import json
import threading
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from time import perf_counter

import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPoint, QRect, Qt
from PySide6.QtGui import QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import collector, i18n, rare_local, terms
from emerit.app import engine as engine_module
from emerit.app import live, qt
from emerit.collector import prepare_database
from emerit.storage import db, repo
from tests.test_rare_basket_history_present import history
from tests.test_rare_observed_baskets import ADDRESS, NOW, derive, received

_APP = None


class Frozen(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


def settle():
    for _index in range(12):
        QApplication.processEvents()


@pytest.fixture
def native(settings, monkeypatch, request):
    global _APP
    for module in (collector, engine_module, live, qt):
        if hasattr(module, "datetime"):
            monkeypatch.setattr(module, "datetime", Frozen)
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.isoformat())
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("QT_QPA_FONTDIR", "C:/Windows/Fonts")
    settings = replace(settings, offline_mode=True, jobs_enabled=False, update_check=False)
    prepare_database(settings)
    conn = db.connect(settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.upsert_system(conn, ADDRESS, "Received B", 0, 0, 0, NOW.isoformat())
        repo.upsert_system(conn, 101, "Received A", 100, 0, 0, NOW.isoformat())
        conn.commit()
    finally:
        conn.close()
    packets = {"rare": history()[0]}
    real_load = rare_local.load

    def local_load(*args, **kwargs):
        if kwargs.get("system_address") == ADDRESS:
            return deepcopy(packets["rare"])
        return real_load(*args, **kwargs)

    monkeypatch.setattr(rare_local, "load", local_load)
    engine = engine_module.AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    requests = []
    monkeypatch.setattr(engine, "_request_safely", lambda *args: requests.append(args))
    engine.live.feed_events([row["payload"] for row in received()[0]])
    engine._job_role_context()
    _APP = QApplication.instance() or QApplication([])
    _APP.setFont(QFont("Segoe UI", 12))
    language = "en" if getattr(request, "param", None) == "en" else "fr"
    i18n.install(language)
    terms.install(language)

    held_preloads, finished_preloads = [], []
    hold_preload = getattr(request, "param", None) == "hold_preload"
    real_worker = getattr(request, "param", None) == "real_worker"
    preload_events, worker_threads, read_threads = [], [], []
    read_started, release_read = threading.Event(), threading.Event()
    worker_state = threading.local()
    ui_thread = threading.get_ident()
    if real_worker:
        original_read = engine._read
        original_snapshot = engine.powerplay_local_snapshot

        def observed_read(*args, **kwargs):
            if getattr(worker_state, "preload", False):
                thread = threading.get_ident()
                assert thread != ui_thread, "The UI thread must not open the preload reader"
                read_threads.append(thread)
                read_started.set()
                assert release_read.wait(10)
            return original_read(*args, **kwargs)

        def observed_snapshot(*args, **kwargs):
            worker_threads.append(threading.get_ident())
            worker_state.preload = True
            try:
                return original_snapshot(*args, **kwargs)
            finally:
                worker_state.preload = False

        monkeypatch.setattr(engine, "_read", observed_read)
        monkeypatch.setattr(engine, "powerplay_local_snapshot", observed_snapshot)

    class Main(qt.MainWindow):
        view_calls = []

        def _request_view(self, name, compute, apply):
            self.view_calls.append(name)
            if real_worker and name == "consulted:here_powerplay":
                # This test needs the preload on a real worker, but must not
                # wait behind unrelated startup views on that same worker.
                preload_events.append(("request", self.consulted._powerplay_preload_attempted))
                return super()._request_view(name, compute, apply)
            if name == "consulted:here_powerplay" and hold_preload:
                held_preloads.append((compute, apply))
                return
            apply(compute())
            if name == "consulted:here_powerplay":
                finished_preloads.append(name)

    class PaintWitness(QObject):
        count = 0

        def __init__(self, parent):
            super().__init__(parent)
            self.surfaces = []

        def eventFilter(self, watched, event):
            if (
                event.type() == QEvent.Type.Paint
                and watched.isVisible()
                and not watched.visibleRegion().isEmpty()
                and main.tabs.currentWidget() is panel
                and panel.facet() == "todo"
                and panel.guide_address == ADDRESS
            ):
                self.count += 1
                self.surfaces.append("holder" if watched is panel.here_docs_holder else "todo")
                if panel._powerplay_preload_arm is not None:
                    preload_events.append(("paint", panel._powerplay_preload_arm))
            return False

    main = None
    try:
        main = Main(engine, settings, background_views=real_worker)
        main.timer.stop()
        main.coalesce.stop()
        main.guide.timer.stop()
        main.resize(944, 800)
        main.show()
        panel = main.consulted
        witness = PaintWitness(panel)
        panel.facet_texts["todo"].viewport().installEventFilter(witness)
        panel.here_docs_holder.installEventFilter(witness)
        main._test_basket_preload = (witness, held_preloads, finished_preloads)
        main._test_basket_worker = (read_started, release_read, worker_threads, read_threads, preload_events, ui_thread)
        main.open_system(ADDRESS, "Received B", facet="todo", allow_enrichment=False)
        settle()
        if real_worker:
            deadline = perf_counter() + 5
            while perf_counter() < deadline and (not read_started.is_set() or panel._local_basket_projection is None):
                _APP.processEvents()
                QTest.qWait(10)
        assert panel.guide_address == ADDRESS and panel._visible_data_admission() != (None, None)
        assert panel._local_basket_projection["basket_count"] == 2
        assert panel._local_basket_combo is not None and panel._local_basket_toggle is not None
        yield _APP, engine, main, panel, packets, requests
    finally:
        release_read.set()
        if main is not None:
            main.quitting = True
            main.stop_views()
            main.timer.stop()
            main.coalesce.stop()
            main.guide.timer.stop()
            engine.unsubscribe(main.bridge.event.emit)
            main.close()
            main.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            settle()
            assert not shiboken6.isValid(main)
        engine.stop()
        assert list(settings.journal_dir.iterdir()) == []
        i18n.install("fr")


@contextmanager
def forbid_reads(monkeypatch, engine):
    def forbidden(*_args, **_kwargs):
        pytest.fail("A historical reading gesture opened a reader or worker")

    with monkeypatch.context() as gesture_patch:
        for name in ("_read", "guide"):
            gesture_patch.setattr(engine, name, forbidden)
        yield


@pytest.fixture
def before_holder_probe(monkeypatch):
    from emerit.app import system_sheet

    original = system_sheet.SystemSheet.eventFilter
    seen = []

    def observe(sheet, watched, event):
        if not seen and sheet.facet_texts.get("todo") is not None and not hasattr(sheet, "here_docs_holder"):
            assert getattr(sheet, "_powerplay_preload_arm", None) is None
            assert getattr(sheet, "_markets_preload_arm", None) is None
            original(sheet, watched, QEvent(QEvent.Type.Paint))
            seen.append(True)
        return original(sheet, watched, event)

    monkeypatch.setattr(system_sheet.SystemSheet, "eventFilter", observe)
    return seen


def wait_for_opening_preload(main, panel, *, held):
    witness, waiting, finished = main._test_basket_preload
    deadline = perf_counter() + 5
    name = panel._view("here_powerplay")
    while perf_counter() < deadline:
        QApplication.processEvents()
        if witness.count and name in main.view_calls and (waiting if held else finished):
            if held or (panel._powerplay_pending is None and ADDRESS in panel._powerplay_details):
                break
        QTest.qWait(10)
    viewport = panel.facet_texts["todo"].viewport()
    diagnostic = {
        "paint_count": witness.count,
        "window_visible": main.isVisible(),
        "panel_visible": panel.isVisible(),
        "viewport_visible": viewport.isVisible(),
        "viewport_size": (viewport.width(), viewport.height()),
        "viewport_geometry": str(viewport.geometry()),
        "viewport_visible_region_empty": viewport.visibleRegion().isEmpty(),
        "current_sheet": main.tabs.currentWidget() is panel,
        "facet": panel.facet(),
        "address_matches": panel.guide_address == ADDRESS,
        "admission_received": panel._visible_data_admission() != (None, None),
        "preload_armed": panel._powerplay_preload_arm is not None,
        "preload_attempted": panel._powerplay_preload_attempted is not None,
        "preload_requested": name in main.view_calls,
        "preload_pending": panel._powerplay_pending == ADDRESS,
    }
    if not (witness.count and name in main.view_calls):
        intersection = QRect(viewport.mapTo(main, QPoint(0, 0)), viewport.size())
        ancestors = []
        ancestor = viewport
        while ancestor is not None and len(ancestors) < 16:
            rectangle = QRect(ancestor.mapTo(main, QPoint(0, 0)), ancestor.size())
            intersection = intersection.intersected(rectangle)
            ancestors.append(
                {
                    "class": ancestor.metaObject().className(),
                    "rect": [rectangle.x(), rectangle.y(), rectangle.width(), rectangle.height()],
                    "visible": ancestor.isVisible(),
                    "region_empty": ancestor.visibleRegion().isEmpty(),
                }
            )
            if ancestor is main:
                break
            ancestor = ancestor.parentWidget()
        scroll = panel._guide_scroll.verticalScrollBar()
        diagnostic["ancestors"] = ancestors
        diagnostic["intersection"] = [intersection.x(), intersection.y(), intersection.width(), intersection.height()]
        diagnostic["guide_scroll"] = [scroll.value(), scroll.minimum(), scroll.maximum()]
        print("SYNTHETIC_PRELOAD_DIAGNOSTIC " + json.dumps(diagnostic, sort_keys=True), flush=True)
    assert witness.count and name in main.view_calls
    assert panel._powerplay_preload_attempted is not None
    assert panel._powerplay_preload_attempted[0] == panel._visible_data_admission()
    assert panel._powerplay_preload_attempted[-1] == ADDRESS
    if held:
        assert len(waiting) == 1 and not finished and panel._powerplay_pending == ADDRESS
    else:
        assert finished and panel._powerplay_pending is None and ADDRESS in panel._powerplay_details
        assert ADDRESS not in panel._powerplay_errors


@pytest.mark.parametrize("language", ["fr", "en"])
def test_basket_hint_stays_visible_for_positive_zero_and_unknown_counts(native, language):
    _app, _engine, _main, panel, packets, _requests = native
    hint = panel._local_basket_hint
    expected = {
        "fr": "Un panier regroupe plusieurs marchandises. Pour les cycles de vente à vente, consulte “Détail des repères personnels”.",
        "en": "A basket groups several commodities together. For sale-to-sale cycles, see ‘Personal reference details’.",
    }[language]
    i18n.install(language)
    panel.refresh_guide()
    settle()
    assert hint.isVisible() and hint.wordWrap() and hint.focusPolicy() == Qt.FocusPolicy.NoFocus
    assert hint.text() == expected and hint.geometry().top() >= panel._local_basket_bar.geometry().bottom()
    group = packets["rare"]["basket_observations"]
    group["baskets"] = []
    group["coverage"]["basket_count"] = 0
    panel.refresh_guide()
    settle()
    assert panel._local_basket_projection["basket_count"] == 0 and hint.isVisible() and hint.text() == expected
    group["coverage"]["basket_count"] = None
    panel.refresh_guide()
    settle()
    assert panel._local_basket_projection["basket_count"] is None and hint.isVisible() and hint.text() == expected


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space])
def test_actual_detail_button_works_from_keyboard_without_an_owner_read(native, monkeypatch, key, record_property):
    _app, engine, main, panel, _packets, requests = native
    wait_for_opening_preload(main, panel, held=False)
    before = list(main.view_calls), list(requests)
    with forbid_reads(monkeypatch, engine):
        button = panel._local_basket_toggle
        button.setFocus()
        started = perf_counter()
        QTest.keyClick(button, key)
        settle()
        record_property("gesture_seconds", perf_counter() - started)
        assert panel._local_basket_details_open and panel._local_basket_toggle.isChecked()
        assert panel._local_basket_toggle.hasFocus()
        assert "Achat : journal" in panel.facet_texts["todo"].toPlainText()
        assert (list(main.view_calls), list(requests)) == before


def test_events_before_holder_initialization_remain_safe_and_admitted_paint_preloads(before_holder_probe, native):
    _app, _engine, main, panel, _packets, _requests = native
    assert before_holder_probe == [True]
    wait_for_opening_preload(main, panel, held=False)


@pytest.mark.parametrize("native", ["hold_preload"], indirect=True)
def test_basket_gesture_does_not_start_a_reader_while_opening_preload_is_pending(native, monkeypatch):
    _app, engine, main, panel, _packets, requests = native
    wait_for_opening_preload(main, panel, held=True)
    _witness, waiting, _finished = main._test_basket_preload
    before = list(main.view_calls), list(requests)
    with forbid_reads(monkeypatch, engine):
        button = panel._local_basket_toggle
        button.setFocus()
        assert button.hasFocus()
        QTest.keyClick(button, Qt.Key.Key_Space)
        settle()
        assert panel._local_basket_details_open and panel._local_basket_toggle.isChecked()
        assert panel._local_basket_toggle.hasFocus() and "Achat : journal" in panel.facet_texts["todo"].toPlainText()
        assert (list(main.view_calls), list(requests)) == before
        assert len(waiting) == 1 and panel._powerplay_pending == ADDRESS
    compute, apply = waiting.pop()
    apply(compute())
    settle()
    assert panel._powerplay_pending is None and ADDRESS in panel._powerplay_details
    assert ADDRESS not in panel._powerplay_errors
    assert panel._local_basket_toggle.hasFocus() and panel._local_basket_toggle.isChecked()
    assert (list(main.view_calls), list(requests)) == before


@pytest.mark.parametrize("native", ["real_worker"], indirect=True)
def test_basket_gesture_while_real_preload_worker_is_held_does_not_read_on_ui(native, monkeypatch):
    app, engine, main, panel, _packets, requests = native
    started, release, worker_threads, read_threads, events, ui_thread = main._test_basket_worker
    name = panel._view("here_powerplay")
    try:
        assert main.views is not None and started.is_set() and panel._powerplay_pending == ADDRESS
        assert main.view_calls.count(name) == 1
        assert events and events[-1][0] == "request"
        assert any(kind == "paint" and capture == events[-1][1] for kind, capture in events[:-1])
        assert events[-1][1][0] == panel._visible_data_admission()
        before = list(main.view_calls), list(requests)
        with forbid_reads(monkeypatch, engine):
            button = panel._local_basket_toggle
            button.setFocus()
            assert button.hasFocus()
            QTest.keyClick(button, Qt.Key.Key_Space)
            settle()
            assert panel._local_basket_details_open and panel._local_basket_toggle.isChecked()
            assert panel._local_basket_toggle.hasFocus()
            assert (list(main.view_calls), list(requests)) == before
        release.set()
        deadline = perf_counter() + 5
        while perf_counter() < deadline and panel._powerplay_pending is not None:
            app.processEvents()
            QTest.qWait(10)
        assert panel._powerplay_pending is None and ADDRESS in panel._powerplay_details
        assert ADDRESS not in panel._powerplay_errors and worker_threads and read_threads
        assert panel._local_basket_toggle.hasFocus() and panel._local_basket_toggle.isChecked()
        assert all(thread != ui_thread for thread in worker_threads + read_threads)
        assert (list(main.view_calls), list(requests)) == before
    finally:
        release.set()


@pytest.mark.parametrize("native", ["fr", "en"], indirect=True)
def test_shown_sheet_preloads_on_exposed_holder_when_document_is_below_viewport(native):
    _app, _engine, main, panel, _packets, _requests = native
    viewport = panel.facet_texts["todo"].viewport()
    scroll = panel._guide_scroll.verticalScrollBar()
    before = scroll.value()
    assert viewport.visibleRegion().isEmpty() and not panel.here_docs_holder.visibleRegion().isEmpty()
    wait_for_opening_preload(main, panel, held=False)
    witness, _waiting, _finished = main._test_basket_preload
    assert "holder" in witness.surfaces and scroll.value() == before


def test_retired_emitter_cannot_act_after_basket_aba_or_same_id_new_admission(native):
    _app, _engine, _main, panel, packets, _requests = native
    stale = panel._local_basket_toggle
    original = panel._local_basket_id
    combo = panel._local_basket_combo
    combo.activated.emit(0)
    panel._local_basket_combo.activated.emit(1)
    assert panel._local_basket_id == original
    stale.clicked.emit()
    assert not panel._local_basket_details_open and not panel._local_basket_toggle.isChecked()
    events, sales, rarity = received(2)
    sales[0]["merits"] = 9
    packets["rare"] = derive((events, sales, rarity))
    packets["rare"]["activity_key"] = "sell_rare_goods"
    stale = panel._local_basket_toggle
    previous = panel._visible_data_admission()
    panel.refresh_guide()
    assert panel._visible_data_admission() != previous and panel._local_basket_id == original
    stale.clicked.emit()
    assert not panel._local_basket_toggle.isChecked() and not panel._local_basket_details_open


def test_warm_facet_return_preserves_choice_fold_selection_and_scroll_without_worker(
    native, monkeypatch, record_property
):
    _app, engine, main, panel, _packets, requests = native
    panel._local_basket_combo.activated.emit(0)
    panel._local_basket_toggle.click()
    settle()
    view = panel.facet_texts["todo"]
    cursor = view.textCursor()
    cursor.setPosition(10)
    cursor.setPosition(30, cursor.MoveMode.KeepAnchor)
    view.setTextCursor(cursor)
    view.verticalScrollBar().setValue(35)
    panel._local_basket_toggle.setFocus()
    expected = panel._local_basket_id, view.verticalScrollBar().value(), cursor.selectedText()
    before = list(main.view_calls), list(requests)
    with forbid_reads(monkeypatch, engine):
        started = perf_counter()
        panel.show_facet("mining")
        settle()
        panel.show_facet("todo")
        settle()
        record_property("warm_return_seconds", perf_counter() - started)
        assert panel._local_basket_id == expected[0] and panel._local_basket_details_open
        assert panel._local_basket_toggle.isChecked() and panel._local_basket_toggle.hasFocus()
        assert view.verticalScrollBar().value() == expected[1] and view.textCursor().selectedText() == expected[2]
        assert (list(main.view_calls), list(requests)) == before


def test_consulted_history_is_readable_while_player_is_in_another_system(native, monkeypatch):
    _app, engine, _main, panel, _packets, _requests = native
    engine.live.feed_events(
        [
            {
                "timestamp": NOW.isoformat(),
                "event": "Location",
                "SystemAddress": 101,
                "StarSystem": "Received A",
            }
        ]
    )
    assert panel.followed[0] == ADDRESS and engine.live.snapshot(NOW)["system_address"] == 101
    with forbid_reads(monkeypatch, engine):
        panel._cache_commands_current = False
        panel._local_basket_toggle.click()
        settle()
        assert panel._local_basket_details_open
