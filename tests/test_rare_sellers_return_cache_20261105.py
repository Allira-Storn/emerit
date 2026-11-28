"""Synthetic return-cache oracles for independently owned seller readings."""

from dataclasses import replace

from PySide6.QtWidgets import QPushButton

from emerit.rare_nearby import NearbyDeadlineExceeded, Request, SearchFailure
from tests.test_rare_sellers_sheet_qt_20261105 import complete, result
from tests.test_rare_sellers_sheet_qt_20261105 import panel as panel
from tests.test_ship_roles_engine import owner as owner


def _select(sheet, address, name, navigation):
    sheet.address, sheet.name = address, name
    sheet._document_navigation = navigation


def _other_result():
    return replace(result(), request=Request("Elsewhere", 50), center_address=3, center_name="Elsewhere")


def test_warm_return_reuses_admitted_seller_snapshot_without_a_new_read(panel):
    view, sheet, _app = panel
    sheet.engine.answer = result()
    view.sync()
    complete(view)
    assert view._result == result() and len(sheet.main.jobs) == 1
    _select(sheet, 3, "Elsewhere", 2)
    sheet.engine.answer = _other_result()
    view.sync()
    complete(view)
    assert view._result == _other_result() and len(sheet.main.jobs) == 2
    _select(sheet, 1, "Center", 3)
    view.sync()
    assert view._result == result() and len(sheet.main.jobs) == 2
    buttons = view.lines.findChildren(QPushButton)
    assert buttons and all(button.isEnabled() for button in buttons)
    buttons[0].click()
    assert sheet.main.copied == ["Origin"]


def test_late_retired_b_never_replaces_the_cached_a(panel):
    view, sheet, _app = panel
    sheet.engine.answer = result()
    view.sync()
    complete(view)
    _select(sheet, 3, "Elsewhere", 2)
    view.sync()
    _owner, compute_b, apply_b = sheet.main.jobs[-1]
    _select(sheet, 1, "Center", 3)
    view.sync()
    assert view._result == result() and len(sheet.main.jobs) == 2
    apply_b(compute_b())
    assert view._result == result() and len(sheet.main.jobs) == 2


def test_changed_source_does_not_admit_old_snapshot_actions(panel):
    view, sheet, _app = panel
    sheet.engine.answer = result()
    view.sync()
    complete(view)
    _select(sheet, 3, "Elsewhere", 2)
    sheet.engine.answer = _other_result()
    view.sync()
    complete(view)
    sheet.engine.source = ("synthetic", 2)
    _select(sheet, 1, "Center", 3)
    view.sync()
    assert len(sheet.main.jobs) == 2 and view._error == "source_changed"
    assert view._result == result() and all(not button.isEnabled() for button in view.lines.findChildren(QPushButton))
    assert "Résultat conservé" in view.status.text() and "2026" in view.status.text()
    view._act(result().offers[0], "copy")
    assert not sheet.main.copied
    view._retry()
    assert len(sheet.main.jobs) == 3


def test_warm_error_is_not_misrepresented_as_an_empty_success(panel):
    view, sheet, _app = panel
    sheet.engine.answer = SearchFailure("time_invalid")
    view.sync()
    complete(view)
    assert view._result is None and view._error == "time_invalid"
    _select(sheet, 3, "Elsewhere", 2)
    sheet.engine.answer = _other_result()
    view.sync()
    complete(view)
    _select(sheet, 1, "Center", 3)
    view.sync()
    assert len(sheet.main.jobs) == 2
    assert view._result is None and view._error == "time_invalid"
    assert not view.lines.findChildren(QPushButton)


def test_draft_radius_and_expiry_do_not_schedule_a_read(panel, monkeypatch):
    from emerit.app import rare_sellers_sheet_qt

    clock = [10.0]
    monkeypatch.setattr(rare_sellers_sheet_qt, "monotonic", lambda: clock[0])
    view, sheet, _app = panel
    sheet.engine.answer = result()
    view.sync()
    complete(view)
    view.radius.setValue(80)
    _select(sheet, 3, "Elsewhere", 2)
    sheet.engine.answer = _other_result()
    view.sync()
    complete(view)
    clock[0] = 71.0
    _select(sheet, 1, "Center", 3)
    view.sync()
    assert len(sheet.main.jobs) == 2 and view._result == result() and view._stale
    assert view._applied_radius == 50 and view.radius.value() == 80
    assert "rayon 50" in view.title.text()


def test_pending_return_is_interrupted_until_explicit_retry(panel):
    view, sheet, _app = panel
    view.sync()
    _owner, compute_a, apply_a = sheet.main.jobs[-1]
    _select(sheet, 3, "Elsewhere", 2)
    sheet.engine.answer = _other_result()
    view.sync()
    complete(view)
    _select(sheet, 1, "Center", 3)
    view.sync()
    assert len(sheet.main.jobs) == 2 and view._result is None and view._error == "interrupted"
    apply_a(compute_a())
    assert len(sheet.main.jobs) == 2 and view._result is None
    view._retry()
    assert len(sheet.main.jobs) == 3


def test_applied_radius_and_unapplied_draft_are_restored_separately(panel):
    view, sheet, _app = panel
    sheet.engine.answer = result()
    view.sync()
    complete(view)
    view.radius.setValue(80)
    sheet.engine.answer = replace(result(), request=Request("Center", 80))
    view._apply_radius()
    complete(view)
    view.radius.setValue(95)
    _select(sheet, 3, "Elsewhere", 2)
    sheet.engine.answer = _other_result()
    view.sync()
    complete(view)
    _select(sheet, 1, "Center", 3)
    view.sync()
    assert len(sheet.main.jobs) == 3
    assert view._result.request.radius == view._applied_radius == 80 and view.radius.value() == 95
    assert "rayon 80" in view.title.text()


def test_previous_radius_actions_stay_disabled_until_matching_result(panel):
    view, sheet, _app = panel
    sheet.engine.answer = result()
    view.sync()
    complete(view)
    view.radius.setValue(80)
    sheet.engine.answer = NearbyDeadlineExceeded()
    view._apply_radius()
    assert view._result == result() and view._running
    assert all(not button.isEnabled() for button in view.lines.findChildren(QPushButton))
    complete(view)
    assert view._error == "deadline" and view._result == result()
    assert all(not button.isEnabled() for button in view.lines.findChildren(QPushButton))
    view._act(result().offers[0], "copy")
    assert not sheet.main.copied
    sheet.engine.answer = replace(result(), request=Request("Center", 80))
    view._retry()
    complete(view)
    assert view._result.request.radius == 80
    assert all(button.isEnabled() for button in view.lines.findChildren(QPushButton))
    view._act(result().offers[0], "copy")
    assert sheet.main.copied == ["Origin"]


def test_invalid_monotonic_age_marks_retained_data_stale_without_read(panel, monkeypatch):
    from emerit.app import rare_sellers_sheet_qt

    clock = [10.0]
    monkeypatch.setattr(rare_sellers_sheet_qt, "monotonic", lambda: clock[0])
    view, sheet, _app = panel
    sheet.engine.answer = result()
    view.sync()
    complete(view)
    _select(sheet, 3, "Elsewhere", 2)
    sheet.engine.answer = _other_result()
    view.sync()
    complete(view)
    clock[0] = float("nan")
    _select(sheet, 1, "Center", 3)
    view.sync()
    assert len(sheet.main.jobs) == 2 and view._result == result() and view._stale


def test_empty_result_is_an_admitted_snapshot(panel):
    view, sheet, _app = panel
    empty = replace(result(), offers=(), leads=())
    sheet.engine.answer = empty
    view.sync()
    complete(view)
    _select(sheet, 3, "Elsewhere", 2)
    sheet.engine.answer = _other_result()
    view.sync()
    complete(view)
    _select(sheet, 1, "Center", 3)
    view.sync()
    assert len(sheet.main.jobs) == 2 and view._result == empty
    assert "Aucun vendeur ni piste" in view.status.text()


def test_oversized_result_leaves_a_bounded_marker(panel):
    view, sheet, _app = panel
    sheet.engine.answer = replace(result(), reasons=("x" * 200_001,))
    view.sync()
    complete(view)
    _select(sheet, 3, "Elsewhere", 2)
    sheet.engine.answer = _other_result()
    view.sync()
    complete(view)
    _select(sheet, 1, "Center", 3)
    view.sync()
    assert len(sheet.main.jobs) == 2 and view._result is None and view._error == "budget"
    assert "Résultat non conservé" in view.status.text()


def test_eviction_and_unknown_return_show_neutral_invitation(panel):
    view, sheet, _app = panel
    for address in range(1, 15):
        name = f"Synthetic {address}"
        _select(sheet, address, name, address)
        sheet.engine.answer = replace(result(), request=Request(name, 50), center_address=address, center_name=name)
        view.sync()
        if view._error == "invitation":
            view._retry()
        complete(view)
    assert len(view._retained) <= 12 and view._retention_evicted
    before = len(sheet.main.jobs)
    _select(sheet, 1, "Synthetic 1", 99)
    view.sync()
    assert len(sheet.main.jobs) == before and view._error == "invitation"
    assert "Recherche disponible" in view.status.text() and view.retry.text() == "Rechercher"


def test_native_seller_snapshot_survives_a_b_a_without_new_seller_io(owner, monkeypatch):
    from threading import current_thread
    from time import monotonic

    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from emerit.app import qt
    from emerit.storage import db
    from tests.test_rare_circuit_reader import _prepare
    from tests.test_ship_roles_engine import Frozen

    engine, settings, _requests = _prepare(owner)
    monkeypatch.setattr(qt, "datetime", Frozen)
    app = QApplication.instance() or QApplication([])
    calls, reads, sql = [], [], []
    original_search, original_read = engine.search_rare_nearby, engine._read

    def search(request, **kwargs):
        calls.append((request.center, request.radius, current_thread().name))
        return original_search(request, **kwargs)

    def read(*args, **kwargs):
        if current_thread().name == "emerit-rare-sellers":
            reads.append(current_thread().name)
        return original_read(*args, **kwargs)

    monkeypatch.setattr(engine, "search_rare_nearby", search)
    monkeypatch.setattr(engine, "_read", read)
    for name in ("connect", "connect_readonly"):
        original = getattr(db, name)

        def connect(*args, _original=original, **kwargs):
            conn = _original(*args, **kwargs)
            if current_thread().name == "emerit-rare-sellers":
                conn.set_trace_callback(sql.append)
            return conn

        monkeypatch.setattr(db, name, connect)
    main = qt.MainWindow(engine, settings)
    main.timer.stop()
    main.here.rare_circuit._visible = lambda: False
    main.show()
    sellers = main.consulted.rare_sellers

    def wait_result(address):
        deadline = monotonic() + 15
        while monotonic() < deadline:
            app.processEvents()
            if sellers._result is not None and sellers._result.center_address == address and not sellers._running:
                return
            QTest.qWait(10)
        raise AssertionError(f"Seller result {address} was not received")

    try:
        main.open_system(1, "Target", facet="todo", allow_enrichment=False)
        wait_result(1)
        a = sellers._result
        main.open_system(2, "Origin", facet="todo", allow_enrichment=False)
        wait_result(2)
        before = len(calls), len(reads), len(sql)
        main.open_system(1, "Target", facet="todo", allow_enrichment=False)
        wait_result(1)
        for _ in range(20):
            app.processEvents()
            QTest.qWait(5)
        assert sellers._result == a
        assert (len(calls), len(reads), len(sql)) == before
    finally:
        main.stop_views()
        main.close()


def test_native_queued_b_is_cancelled_before_database_open_on_return(owner, monkeypatch):
    from threading import Event, current_thread
    from time import monotonic

    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from emerit.app import qt
    from tests.test_rare_circuit_reader import _prepare
    from tests.test_ship_roles_engine import Frozen

    engine, settings, _requests = _prepare(owner)
    monkeypatch.setattr(qt, "datetime", Frozen)
    app = QApplication.instance() or QApplication([])
    entered, release, finished = Event(), Event(), Event()
    calls, reads = [], []
    original_search, original_read = engine.search_rare_nearby, engine._read

    def search(request, **kwargs):
        calls.append(request.center)
        if request.center == "Target":
            entered.set()
            assert release.wait(10)
        try:
            return original_search(request, **kwargs)
        finally:
            finished.set()

    def read(*args, **kwargs):
        if current_thread().name == "emerit-rare-sellers":
            reads.append(current_thread().name)
        return original_read(*args, **kwargs)

    monkeypatch.setattr(engine, "search_rare_nearby", search)
    monkeypatch.setattr(engine, "_read", read)
    main = qt.MainWindow(engine, settings)
    main.timer.stop()
    main.here.rare_circuit._visible = lambda: False
    main.show()
    sellers = main.consulted.rare_sellers
    try:
        main.open_system(1, "Target", facet="todo", allow_enrichment=False)
        deadline = monotonic() + 10
        while not entered.is_set() and monotonic() < deadline:
            app.processEvents()
            QTest.qWait(10)
        assert entered.is_set()
        main.open_system(2, "Origin", facet="todo", allow_enrichment=False)
        app.processEvents()
        assert sellers._frame[0] == 2 and sellers._running
        main.open_system(1, "Target", facet="todo", allow_enrichment=False)
        app.processEvents()
        assert sellers._frame[0] == 1 and sellers._error == "interrupted"
        assert sellers._result is None and not sellers._running
        release.set()
        deadline = monotonic() + 10
        while monotonic() < deadline:
            app.processEvents()
            with main.rare_sellers_views._lock:
                pending = bool(main.rare_sellers_views._pending)
            if finished.is_set() and not pending:
                break
            QTest.qWait(10)
        assert finished.is_set() and not pending
        for _ in range(20):
            app.processEvents()
            QTest.qWait(5)
        assert calls == ["Target"] and not reads
        assert sellers._frame[0] == 1 and sellers._error == "interrupted" and sellers._result is None
    finally:
        release.set()
        main.stop_views()
        main.close()
