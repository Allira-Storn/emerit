"""Cold guide origin is prepared off-thread before a fresh sheet capture."""

from __future__ import annotations

import dataclasses
import threading
import time

import pytest

from emerit import i18n, market_selection
from emerit.app import engine as app_engine
from emerit.app.engine import AppEngine
from emerit.storage import db, repo
from tests.test_contribution import CIBLE, MAISON, NOW, _prepare

pytest.importorskip("PySide6")


def _wait(app, predicate, *, timeout=8.0):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def owner_window(settings, request):
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication

    from emerit.app.qt import MainWindow

    _prepare(settings).close()
    quiet = dataclasses.replace(settings, jobs_enabled=False, update_check=False)
    owner = AppEngine(quiet, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    owner.start()
    if getattr(request, "param", None) != "cold_fleet":
        owner._job_role_context()
    app = QApplication.instance() or QApplication([])
    windows = []

    def build(background=True):
        main = MainWindow(owner, quiet, background_views=background)
        windows.append(main)
        main.timer.stop()
        main.refresh_context(names=True)
        main.resize(1520, 793)
        main.show()
        assert _wait(app, lambda: main.isVisible())
        return main

    def cleanup():
        for main in windows:
            main.stop_views()
            owner.unsubscribe(main.listener)
            main.quitting = True
            main.close()
            main.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        owner.stop()

    request.addfinalizer(cleanup)
    return owner, app, build


@pytest.mark.parametrize("owner_window", ["cold_fleet"], indirect=True)
@pytest.mark.parametrize("facet", ["mining", "rules"])
def test_cold_fleet_receipt_precedes_expensive_guide_on_first_open(owner_window, monkeypatch, facet):
    owner, app, build = owner_window
    release = threading.Event()
    received = threading.Event()
    before = []
    receive, guide = owner._job_role_context, owner.guide

    def delayed(*args, **kwargs):
        received.set()
        assert release.wait(8)
        return receive(*args, **kwargs)

    def measured(*args, **kwargs):
        before.append(owner.role_context_stamp()[0])
        return guide(*args, **kwargs)

    monkeypatch.setattr(owner, "_job_role_context", delayed)
    monkeypatch.setattr(owner, "guide", measured)
    try:
        main = build()
        main.open_system(CIBLE, "Cible", facet=facet, allow_enrichment=False)
        assert _wait(app, received.is_set)
    finally:
        release.set()
    sheet = main.consulted
    assert _wait(app, lambda: sheet.guide_address == CIBLE and sheet._loading is None)
    assert before and "pending" not in before
    assert sheet._guide_admitted_key[0][4][0] == CIBLE
    assert sheet.facet() == facet


@pytest.mark.parametrize("background", [False, True])
@pytest.mark.parametrize("warm", [False, True])
def test_first_guide_is_accepted_and_pin_works_without_a_poll(owner_window, monkeypatch, background, warm):
    owner, app, build = owner_window
    threads, stamp_threads, preparing = [], [], threading.local()
    original_open = app_engine.open_origin
    original_prepare = owner.prepare_ranking_origin
    original_stamp = owner.initial_market_selection_stamp

    def opening(writer):
        if getattr(preparing, "active", False):
            threads.append(threading.current_thread().ident)
        return original_open(writer)

    def prepare():
        preparing.active = True
        try:
            return original_prepare()
        finally:
            preparing.active = False

    def read_stamp():
        stamp_threads.append(threading.current_thread().ident)
        return original_stamp()

    monkeypatch.setattr(app_engine, "open_origin", opening)
    if warm:
        assert owner.prepare_ranking_origin()
        threads.clear()
    monkeypatch.setattr(owner, "prepare_ranking_origin", prepare)
    monkeypatch.setattr(owner, "initial_market_selection_stamp", read_stamp)
    main = build(background)
    sheet = main.here
    before = []
    applied = []
    compute, apply = sheet._compute_guide, sheet._apply_guide

    def capture_compute(*args, **kwargs):
        before.append(owner.ranking_epoch())
        return compute(*args, **kwargs)

    def capture_apply(payload):
        applied.append(
            (
                payload.get("ranking_epoch"),
                owner.ranking_epoch(),
                payload.get("market_selection_stamp"),
                getattr(main, "_market_selection_stamp", None),
                len(before),
            )
        )
        return apply(payload)

    monkeypatch.setattr(sheet, "_compute_guide", capture_compute)
    monkeypatch.setattr(sheet, "_apply_guide", capture_apply)
    sheet.refresh_guide()
    assert _wait(app, lambda: bool(applied))
    assert before and applied[0][0] == before[0] == applied[0][1]
    assert isinstance(applied[0][2], str) and applied[0][2] == applied[0][3]
    assert applied[0][4] == 1
    assert len(stamp_threads) == 1
    if background:
        assert stamp_threads[0] != threading.current_thread().ident
    assert _wait(app, lambda: sheet.pin_target() == (CIBLE, "Cible LYR") and sheet.here_pin.isEnabled())
    if warm:
        assert not threads
    else:
        assert len(threads) == 1
        if background:
            assert threads[0] != threading.current_thread().ident
    sheet.here_pin.click()
    assert main.pins.model.index(CIBLE) >= 0
    sheet.here_pin.click()
    assert main.pins.model.index(CIBLE) < 0


@pytest.mark.parametrize("route", ["same_system", "another_system", "return_to_system", "hide_then_restore"])
def test_a_running_guide_reads_only_while_its_system_is_still_selected(owner_window, monkeypatch, route, caplog):
    import logging

    from emerit.app import navigation_trace, views

    _owner, app, build = owner_window
    main = build()
    sheet = main.consulted
    entered, release = threading.Event(), threading.Event()
    completed = []
    original = views.guide_view

    def reading(conn, settings, rules, address, *args, **kwargs):
        if address == MAISON and not entered.is_set():
            entered.set()
            assert release.wait(30)
            # Enough SQLite instructions for a running reader to observe its departure.
            with navigation_trace.phase("test_history"):
                row = conn.execute(
                    "WITH RECURSIVE n(x) AS (VALUES(0) UNION ALL SELECT x+1 FROM n WHERE x<50000) SELECT MAX(x) FROM n"
                ).fetchone()
            completed.append(row[0])
        return original(conn, settings, rules, address, *args, **kwargs)

    monkeypatch.setattr(views, "guide_view", reading)
    caplog.set_level(logging.INFO, logger="emerit.navigation")
    try:
        main.open_system(MAISON, "Maison", facet="markets", allow_enrichment=False)
        assert _wait(app, entered.is_set, timeout=20)
        first = main._navigation_visit.number

        def cancelled():
            return any(
                f"visit={first} " in record.getMessage() and "component=guide state=system_left" in record.getMessage()
                for record in caplog.records
            )

        if route == "hide_then_restore":
            main.tabs.setCurrentWidget(main.settings_page)
            release.set()
            assert _wait(app, cancelled)
            main.tabs.setCurrentWidget(sheet)
            sheet.show_facet("rules")
        elif route != "same_system":
            main.open_system(CIBLE, "Cible LYR", facet="rules", allow_enrichment=False)
        if route == "return_to_system":
            main.open_system(MAISON, "Maison", facet="rules", allow_enrichment=False)
        elif route == "same_system":
            sheet.show_facet("rules")
        release.set()
        target = CIBLE if route == "another_system" else MAISON
        assert _wait(app, lambda: sheet.guide_address == target and sheet._loading is None, timeout=20)
        assert sheet.facet() == "rules"
        assert sheet._guide_admitted_key[0][4][0] == target
        assert bool(completed) == (route == "same_system")
        assert cancelled() == (route != "same_system")
        expected = "done" if route == "same_system" else "system_left"
        assert any(
            f"visit={first} " in record.getMessage()
            and "event=phase_end " in record.getMessage()
            and f"component=test_history state={expected} " in record.getMessage()
            for record in caplog.records
        )
    finally:
        release.set()


def test_preparation_aba_keeps_only_the_latest_consulted_target(owner_window, monkeypatch):
    owner, app, build = owner_window
    main = build()
    entered, release = threading.Event(), threading.Event()
    original = owner.prepare_ranking_origin
    calculated = []
    compute = main.consulted._compute_guide

    def delayed():
        entered.set()
        assert release.wait(8)
        return original()

    def capture(key, *args, **kwargs):
        calculated.append(key[4])
        return compute(key, *args, **kwargs)

    monkeypatch.setattr(owner, "prepare_ranking_origin", delayed)
    monkeypatch.setattr(main.consulted, "_compute_guide", capture)
    try:
        main.open_system(MAISON, "Maison")
        assert _wait(app, entered.is_set)
        main.open_system(CIBLE, "Cible LYR")
        main.open_system(MAISON, "Maison")
        release.set()
        assert _wait(
            app, lambda: main.consulted.pin_target() == (MAISON, "Maison") and main.consulted.here_pin.isEnabled()
        )
        assert calculated and all(item == (MAISON, "Maison") for item in calculated)
        main.consulted.here_pin.click()
        assert main.pins.model.index(MAISON) >= 0 and main.pins.model.index(CIBLE) < 0
    finally:
        release.set()


def test_failed_preparation_makes_one_regular_attempt_not_an_infinite_retry(owner_window, monkeypatch):
    owner, app, build = owner_window
    main = build()
    calls = []

    def failed():
        calls.append(1)
        raise RuntimeError("synthetic origin failure")

    monkeypatch.setattr(owner, "prepare_ranking_origin", failed)
    main.here.refresh_guide()
    assert _wait(app, lambda: main.here.pin_target() == (CIBLE, "Cible LYR"))
    assert calls == [1]
    assert main.here.here_pin.isEnabled()


def test_failed_preparation_and_failed_guide_shows_the_existing_error(owner_window, monkeypatch):
    owner, app, build = owner_window
    main = build()
    calls = []

    def failed():
        calls.append(1)
        raise RuntimeError("synthetic preparation failure")

    def failed_guide(*args, **kwargs):
        raise RuntimeError("synthetic guide failure")

    monkeypatch.setattr(owner, "prepare_ranking_origin", failed)
    monkeypatch.setattr(owner, "guide", failed_guide)
    main.here.refresh_guide()
    assert _wait(app, lambda: "synthetic guide failure" in main.here.here_line.text())
    assert calls == [1]
    assert not main.here.here_pin.isEnabled()


def test_concurrent_real_change_after_capture_rejects_the_old_guide(owner_window, monkeypatch):
    owner, app, build = owner_window
    main = build()
    sheet = main.here
    finished, release = threading.Event(), threading.Event()
    compute, apply = sheet._compute_guide, sheet._apply_guide
    results = []

    def delayed(*args, **kwargs):
        payload = compute(*args, **kwargs)
        if not finished.is_set():
            finished.set()
            assert release.wait(8)
        return payload

    def observe(payload):
        epoch = owner.ranking_epoch()
        apply(payload)
        results.append(
            (payload.get("ranking_epoch"), epoch, payload.get("seq"), getattr(sheet, "_guide_admitted_seq", None))
        )

    monkeypatch.setattr(sheet, "_compute_guide", delayed)
    monkeypatch.setattr(sheet, "_apply_guide", observe)
    try:
        sheet.refresh_guide()
        assert _wait(app, finished.is_set)
        old_epoch = owner.ranking_epoch()
        owner.set_mining_capacity(123)
        assert owner.ranking_epoch() != old_epoch
        release.set()
        assert _wait(app, lambda: bool(results))
        assert results[0][0] == old_epoch and results[0][1] != old_epoch
        assert results[0][2] != results[0][3]
        main.refresh_periodic()  # the fixture stopped the normal polling timer
        assert _wait(app, lambda: sheet.pin_target() == (CIBLE, "Cible LYR") and sheet.here_pin.isEnabled())
    finally:
        release.set()


def test_stopping_during_preparation_cannot_open_or_publish(owner_window, monkeypatch):
    owner, app, build = owner_window
    main = build()
    entered, release = threading.Event(), threading.Event()
    original = owner.prepare_ranking_origin
    computed = []

    def delayed():
        entered.set()
        assert release.wait(8)
        return original()

    def forbidden(*args, **kwargs):
        computed.append(True)
        raise AssertionError("the guide must not run after shutdown")

    monkeypatch.setattr(owner, "prepare_ranking_origin", delayed)
    monkeypatch.setattr(main.here, "_compute_guide", forbidden)
    try:
        main.here.refresh_guide()
        assert _wait(app, entered.is_set)
        owner.stop_event.set()
        release.set()
        main.stop_views()
        app.processEvents()
        assert owner._ranking_origin is None
        assert main.here._guide_origin_pending is None
        assert main.here._view("guide_origin") not in main._appliers
        assert not computed
    finally:
        release.set()


def test_market_receipt_cannot_overwrite_a_newer_real_choice(owner_window, monkeypatch):
    owner, app, build = owner_window
    main = build()
    entered, release = threading.Event(), threading.Event()
    original = owner.initial_market_selection_stamp
    received = []
    old = []
    apply = main.consulted._apply_guide

    def delayed():
        result = original()
        if not entered.is_set():
            old.append(result[1])
            entered.set()
            assert release.wait(8)
        return result

    def observe(payload):
        received.append(payload.get("market_selection_stamp"))
        return apply(payload)

    monkeypatch.setattr(owner, "initial_market_selection_stamp", delayed)
    monkeypatch.setattr(main.consulted, "_apply_guide", observe)
    try:
        main.open_system(MAISON, "Maison")
        assert _wait(app, entered.is_set)
        change = owner.set_markets_excluded(MAISON, {987654})
        change.result(10)
        new_stamp = change.selection_receipt["selection"]["stamp"]
        assert new_stamp != old[0]
        assert _wait(app, lambda: getattr(main, "_market_selection_stamp", None) == new_stamp)
        release.set()
        assert _wait(
            app, lambda: main.consulted.pin_target() == (MAISON, "Maison") and main.consulted.here_pin.isEnabled()
        )
        assert main._market_selection_stamp == new_stamp
        assert received and all(stamp == new_stamp for stamp in received)
    finally:
        release.set()


@pytest.mark.parametrize(
    ("language", "message"), [("fr", "Choix de marché indisponible."), ("en", "Market selection unavailable.")]
)
def test_unreadable_initial_market_choice_refuses_dependent_guide(owner_window, monkeypatch, language, message):
    owner, app, build = owner_window
    i18n.install(language)
    main = build()
    calls = []
    guide_calls = []

    def unavailable():
        calls.append(1)
        return "invalid", None

    monkeypatch.setattr(owner, "initial_market_selection_stamp", unavailable)
    monkeypatch.setattr(owner, "guide", lambda *args, **kwargs: guide_calls.append(True))
    try:
        main.here.refresh_guide()
        assert _wait(app, lambda: message in main.here.here_line.text())
        assert calls == [1] and not guide_calls
        assert not main.here.here_pin.isEnabled()
    finally:
        i18n.install("fr")


def test_real_market_change_after_guide_capture_rejects_the_old_payload(owner_window, monkeypatch):
    owner, app, build = owner_window
    main = build()
    sheet = main.consulted
    finished, release = threading.Event(), threading.Event()
    compute, apply = sheet._compute_guide, sheet._apply_guide
    results = []

    def delayed(*args, **kwargs):
        payload = compute(*args, **kwargs)
        if not finished.is_set():
            finished.set()
            assert release.wait(8)
        return payload

    def observe(payload):
        current = getattr(main, "_market_selection_stamp", None)
        apply(payload)
        results.append(
            (
                payload.get("market_selection_stamp"),
                current,
                payload.get("seq"),
                getattr(sheet, "_guide_admitted_seq", None),
            )
        )

    monkeypatch.setattr(sheet, "_compute_guide", delayed)
    monkeypatch.setattr(sheet, "_apply_guide", observe)
    try:
        main.open_system(MAISON, "Maison")
        assert _wait(app, finished.is_set)
        old_stamp = main._market_selection_stamp
        change = owner.set_markets_excluded(MAISON, {987654})
        change.result(10)
        new_stamp = change.selection_receipt["selection"]["stamp"]
        assert new_stamp != old_stamp
        assert _wait(app, lambda: main._market_selection_stamp == new_stamp)
        release.set()
        assert _wait(app, lambda: bool(results))
        assert results[0][:2] == (old_stamp, new_stamp)
        assert results[0][2] != results[0][3]
        if not sheet.here_pin.isEnabled():
            main.refresh_periodic()
        assert _wait(app, lambda: sheet.pin_target() == (MAISON, "Maison") and sheet.here_pin.isEnabled())
    finally:
        release.set()


def test_compatible_warm_return_adds_no_preparation_or_guide_read(owner_window, monkeypatch):
    owner, app, build = owner_window
    main = build()
    sheet = main.consulted
    main.open_system(MAISON, "Maison")
    assert _wait(app, lambda: sheet.pin_target() == (MAISON, "Maison") and sheet.here_pin.isEnabled())
    assert _wait(app, lambda: sheet._cache_active_key is not None and not sheet._guide_without_history)
    reads = []
    original_prepare, original_stamp, original_compute = (
        owner.prepare_ranking_origin,
        owner.initial_market_selection_stamp,
        sheet._compute_guide,
    )

    def prepare():
        reads.append("origin")
        return original_prepare()

    def stamp():
        reads.append("market")
        return original_stamp()

    def compute(*args, **kwargs):
        reads.append("guide")
        return original_compute(*args, **kwargs)

    main.tabs.setCurrentWidget(main.settings_page)
    monkeypatch.setattr(owner, "prepare_ranking_origin", prepare)
    monkeypatch.setattr(owner, "initial_market_selection_stamp", stamp)
    monkeypatch.setattr(sheet, "_compute_guide", compute)
    main.open_system(MAISON, "Maison")
    app.processEvents()
    assert sheet.pin_target() == (MAISON, "Maison") and sheet.here_pin.isEnabled()
    assert reads == []


def _deliver_bare_failure(main, sheet):
    thread = threading.Thread(
        target=main._deliver_view,
        args=(sheet._view("guide_origin"), RuntimeError("old uncorrelated synthetic failure")),
    )
    thread.start()
    thread.join(8)
    assert not thread.is_alive()


@pytest.mark.parametrize("return_to_a", [False, True])
def test_bare_old_worker_failure_cannot_block_or_blame_new_navigation(owner_window, monkeypatch, return_to_a):
    owner, app, build = owner_window
    main = build()
    sheet = main.consulted
    entered, release = threading.Event(), threading.Event()
    original = owner.prepare_ranking_origin
    calls = []

    def delayed():
        calls.append(1)
        if len(calls) == 1:
            entered.set()
            assert release.wait(8)
        return original()

    monkeypatch.setattr(owner, "prepare_ranking_origin", delayed)
    try:
        main.open_system(MAISON, "Maison")
        assert _wait(app, entered.is_set)
        main.open_system(CIBLE, "Cible LYR")
        if return_to_a:
            main.open_system(MAISON, "Maison")
        expected = (MAISON, "Maison") if return_to_a else (CIBLE, "Cible LYR")
        ticket = sheet._guide_origin_seq
        _deliver_bare_failure(main, sheet)
        assert _wait(app, lambda: sheet._guide_origin_seq > ticket)
        release.set()
        assert _wait(app, lambda: sheet.pin_target() == expected and sheet.here_pin.isEnabled())
        assert "old uncorrelated" not in sheet.here_line.text()
        assert sheet._guide_origin_pending is None
        completed_ticket = sheet._guide_origin_seq
        _deliver_bare_failure(main, sheet)
        app.processEvents()
        assert sheet._guide_origin_pending is None and sheet._guide_origin_seq == completed_ticket
    finally:
        release.set()


def test_repeated_bare_worker_failure_has_one_retry_and_neutral_error(owner_window, monkeypatch):
    owner, app, build = owner_window
    main = build()
    sheet = main.consulted
    entered, release = threading.Event(), threading.Event()
    guide_calls = []

    def delayed():
        entered.set()
        assert release.wait(8)
        return False

    monkeypatch.setattr(owner, "prepare_ranking_origin", delayed)
    monkeypatch.setattr(owner, "guide", lambda *args, **kwargs: guide_calls.append(True))
    try:
        main.open_system(MAISON, "Maison")
        assert _wait(app, entered.is_set)
        ticket = sheet._guide_origin_seq
        _deliver_bare_failure(main, sheet)
        assert _wait(app, lambda: sheet._guide_origin_seq == ticket + 1)
        _deliver_bare_failure(main, sheet)
        assert _wait(app, lambda: sheet._guide_origin_pending is None)
        release.set()
        assert _wait(app, lambda: "Choix de marché indisponible." in sheet.here_line.text())
        assert sheet._guide_origin_seq == ticket + 1 and sheet._guide_origin_pending is None
        assert "old uncorrelated" not in sheet.here_line.text() and not guide_calls
    finally:
        release.set()


def test_old_recovery_timer_cannot_hide_a_new_ticket_failure(owner_window, monkeypatch):
    owner, app, build = owner_window
    main = build()
    sheet = main.consulted
    entered, release = threading.Event(), threading.Event()
    original = owner.prepare_ranking_origin

    def delayed():
        entered.set()
        assert release.wait(8)
        return original()

    monkeypatch.setattr(owner, "prepare_ranking_origin", delayed)
    try:
        main.open_system(MAISON, "Maison")
        assert _wait(app, entered.is_set)
        main._deliver_view(sheet._view("guide_origin"), RuntimeError("old A"))
        first_recovery = sheet._guide_origin_recovery_pending
        assert first_recovery is not None
        main.open_system(CIBLE, "Cible LYR")
        current_ticket = sheet._guide_origin_seq
        main._deliver_view(sheet._view("guide_origin"), RuntimeError("old B"))
        assert sheet._guide_origin_recovery_pending != first_recovery
        assert _wait(app, lambda: sheet._guide_origin_seq > current_ticket)
        release.set()
        assert _wait(app, lambda: sheet.pin_target() == (CIBLE, "Cible LYR") and sheet.here_pin.isEnabled())
        assert "old A" not in sheet.here_line.text() and "old B" not in sheet.here_line.text()
    finally:
        release.set()


def test_stopping_during_bare_failure_recovery_revokes_the_receiver(owner_window, monkeypatch):
    owner, app, build = owner_window
    main = build()
    sheet = main.consulted
    entered, release = threading.Event(), threading.Event()
    original = owner.prepare_ranking_origin

    def delayed():
        entered.set()
        assert release.wait(8)
        return original()

    monkeypatch.setattr(owner, "prepare_ranking_origin", delayed)
    try:
        main.open_system(MAISON, "Maison")
        assert _wait(app, entered.is_set)
        _deliver_bare_failure(main, sheet)
        owner.stop_event.set()
        release.set()
        main.stop_views()
        app.processEvents()
        assert sheet._guide_origin_pending is None
        assert sheet._view("guide_origin") not in main._appliers
        assert not sheet.here_pin.isEnabled()
    finally:
        release.set()


def test_corrupt_choice_blocks_advice_until_the_local_choice_is_repaired(owner_window, monkeypatch):
    owner, app, build = owner_window
    conn = db.connect(owner.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, market_selection.META_KEY, "{invalid synthetic")
        conn.commit()
    finally:
        conn.close()
    main = build()
    sheet = main.here
    guide_calls = []
    guide = owner.guide

    def observe(*args, **kwargs):
        guide_calls.append(1)
        return guide(*args, **kwargs)

    monkeypatch.setattr(owner, "guide", observe)
    sheet.refresh_guide()
    assert _wait(app, lambda: "Choix de marché indisponible." in sheet.here_line.text())
    assert not guide_calls and not sheet.here_pin.isEnabled()
    conn = db.connect(owner.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, market_selection.META_KEY, "{}")
        repo.set_meta(conn, market_selection.REVISION_KEY, "0")
        conn.commit()
    finally:
        conn.close()
    sheet._guide_requested_at = 0.0  # the test has stopped the real periodic timer
    main.refresh_periodic()
    assert _wait(app, lambda: sheet.pin_target() == (CIBLE, "Cible LYR") and sheet.here_pin.isEnabled())
    assert guide_calls


@pytest.mark.parametrize("newest_is_valid", [False, True])
def test_reversed_real_worker_receipts_cannot_reverse_shared_market_verification(
    owner_window, monkeypatch, newest_is_valid
):
    owner, app, build = owner_window
    conn = db.connect(owner.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, market_selection.META_KEY, "{bad" if newest_is_valid else "{}")
        conn.commit()
    finally:
        conn.close()
    main = build()
    entered, release = threading.Event(), threading.Event()
    origin_worker = main._view_worker("guide_origin")
    assert origin_worker is main._view_worker("consulted:guide_origin")
    real_read, real_deliver = owner.initial_market_selection_stamp, origin_worker._deliver
    reads, receipts, guide_calls = [], [], []
    original_guide = owner.guide

    def held_read():
        result = real_read()
        reads.append(result)
        if len(reads) == 1:
            entered.set()
            assert release.wait(8)
        return result

    def capture(name, result):
        if name.endswith("guide_origin"):
            receipts.append((name, result))
        else:
            real_deliver(name, result)

    def guide(*args, **kwargs):
        guide_calls.append(1)
        return original_guide(*args, **kwargs)

    monkeypatch.setattr(owner, "initial_market_selection_stamp", held_read)
    monkeypatch.setattr(owner, "guide", guide)
    monkeypatch.setattr(origin_worker, "_deliver", capture)
    try:
        main.here.refresh_guide()
        assert _wait(app, entered.is_set)
        main.open_system(MAISON, "Maison")
        conn = db.connect(owner.settings.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            repo.set_meta(conn, market_selection.META_KEY, "{}" if newest_is_valid else "{bad")
            conn.commit()
        finally:
            conn.close()
        release.set()
        assert _wait(app, lambda: len(receipts) >= 2)
        first, second = receipts[:2]
        assert first[1][4] < second[1][4]
        assert (first[1][2], second[1][2]) == (("invalid", "legacy") if newest_is_valid else ("legacy", "invalid"))
        monkeypatch.setattr(origin_worker, "_deliver", real_deliver)
        if not newest_is_valid:
            main._receive_market_selection_stamp(market_selection.Snapshot({}).stamp)
        for name, payload in (second, first):
            thread = threading.Thread(target=main._deliver_view, args=(name, payload))
            thread.start()
            thread.join(8)
            assert not thread.is_alive()
            app.processEvents()
        assert main._market_strict_last_receipt >= second[1][4]
        assert main._market_strict_verification_required is not newest_is_valid
        if newest_is_valid:
            assert _wait(
                app, lambda: main.consulted.pin_target() == (MAISON, "Maison") and main.consulted.here_pin.isEnabled()
            )
        else:
            assert _wait(app, lambda: "Choix de marché indisponible." in main.consulted.here_line.text())
            assert not guide_calls
    finally:
        release.set()
