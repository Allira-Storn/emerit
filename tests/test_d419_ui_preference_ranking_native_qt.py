"""Native offscreen navigation and the local ranking refresh boundary."""

from copy import deepcopy
from dataclasses import replace

import pytest

from emerit.app import engine as engine_module
from emerit.app.jobs import Job
from emerit.storage import repo
from tests.test_candidates import _populate
from tests.test_fit import qapp  # noqa: F401
from tests.test_observed_activity_qt import PRIMARY, _factions
from tests.test_ship_roles_engine import NOW, Frozen

pytest_plugins = ("tests.test_ship_roles_engine",)


@pytest.fixture(autouse=True)
def fixed_candidate_clock(monkeypatch):
    monkeypatch.setattr(engine_module.candidate_engine, "now_iso", lambda: NOW.isoformat())


def test_navigation_persists_only_a_changed_tab_and_recovers_current_ranking(owner, qapp, monkeypatch):  # noqa: F811
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtTest import QTest

    from emerit import share
    from emerit.app import present, strategy_qt
    from emerit.app import qt as qt_module

    for module in (present, qt_module, strategy_qt):
        if hasattr(module, "datetime"):
            monkeypatch.setattr(module, "datetime", Frozen)
    engine, _, _ = owner
    engine.settings = replace(engine.settings, jobs_enabled=True)
    monkeypatch.setattr(engine, "_request_safely", engine_module.AppEngine._request_safely.__get__(engine))
    job = engine.scheduler.add(Job("candidates", "Synthetic local ranking", engine._job_candidates))
    conn = engine._connection()
    conn.execute("BEGIN IMMEDIATE")
    try:
        _populate(conn)
        repo.set_squadron_state(conn, {"faction": PRIMARY})
        repo.set_system_faction(conn, 100, PRIMARY, "Boom", ["Boom"], "Industrial", NOW.isoformat())
        repo.set_system_factions(conn, 100, _factions(), NOW.isoformat(), "eddn")
        repo.record_faction_history(conn, 100, _factions(), PRIMARY, [], NOW.isoformat(), "eddn", zone_checked=True)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    engine._job_role_context()
    main = qt_module.MainWindow(engine, engine.settings)

    def bgs(view):
        return [
            deepcopy(card)
            for section in (view or {}).get("sections", [])
            for card in section.get("cards", [])
            if share.card_kind(card) == "bgs"
        ]

    def receive_events_and_drain():
        for _ in range(4):
            qapp.processEvents()
            main.flush_pending()
            assert engine.flush_writes(10)
            if job.requested is None:
                return
            assert engine.scheduler.run_job(job) == "ok"
        pytest.fail("Synthetic UI preferences kept requesting local rankings")

    try:
        main.timer.stop()
        main.tabs.setCurrentWidget(main.strategy_page)
        main.show()
        qapp.processEvents()
        assert engine.flush_writes(10)
        assert engine.ui_state("strategy_tab") is None
        engine._job_role_context()
        assert engine.scheduler.run_job(job) == "ok"
        receive_events_and_drain()
        before = engine._ranking_publication.timeline
        assert engine.strategy()["ranking_state"] == "current"
        page = main.strategy_page
        page.refresh(force=True)
        assert page.view is not None and page.view["ranking_state"] == "current"
        bgs_before = bgs(page.view)
        assert bgs_before
        assert page.current_key() == "now"
        page.open_section("defend_now")
        assert page.current_table() is not None
        page.show_subtab("now")
        assert page.current_table() is None and page.stack.currentWidget() is page.boards["now"]
        assert engine.flush_writes(10)
        assert engine.ui_state("strategy_tab") is None
        assert engine._ranking_publication.origin.check_writer(engine._job_conn) == before
        assert job.requested is None
        QTest.mouseClick(page.subtabs, Qt.MouseButton.LeftButton, pos=page.subtabs.tabRect(1).center())
        qapp.processEvents()
        assert page.current_key() == "plan"
        assert engine.flush_writes(10)
        assert engine.ui_state("strategy_tab") == "plan"
        assert engine.strategy()["ranking_state"] == "unavailable"
        page.refresh(force=True)
        assert page.view["ranking_state"] == "unavailable" and bgs(page.view) == bgs_before
        acquired = engine._ranking_acquire("automatic")
        assert acquired is not None
        try:
            assert acquired[2].reason == "ranking_is_dated"
        finally:
            acquired[0].close()
        assert job.requested == "interface"
        assert engine.scheduler.run_job(job) == "ok"
        receive_events_and_drain()
        assert engine.strategy()["ranking_state"] == "current" and job.requested is None
        assert page.view["ranking_state"] == "current" and bgs(page.view) == bgs_before
        assert page.view["ranking_snapshot_at"] == engine._ranking_publication.proof.snapshot_at
    finally:
        main.timer.stop()
        main.stop_views()
        engine.unsubscribe(main.listener)
        main._detach_back_filter()
        main.quitting = True
        main.close()
        assert engine.flush_writes(10)
        qapp.processEvents()
        main.deleteLater()
        QCoreApplication.sendPostedEvents(main, QEvent.Type.DeferredDelete)
        qapp.processEvents()
