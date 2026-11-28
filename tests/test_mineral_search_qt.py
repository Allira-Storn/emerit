"""Offscreen panel admission and unchanged existing Destinations state."""

from dataclasses import replace
from datetime import UTC, datetime

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from emerit.app import engine as engine_module
from emerit.app import qt as qt_module
from emerit.app.engine import AppEngine
from emerit.app.mineral_search_qt import SearchPanel
from emerit.mineral_search import Context, Result, Site, compare
from emerit.rules import load_rules
from tests.test_mineral_search_reader import STAMP, setup_system

NOW = datetime(2026, 10, 11, 12, tzinfo=UTC)


class FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW if tz is not None else NOW.replace(tzinfo=None)


@pytest.fixture
def application(monkeypatch):
    from PySide6.QtWidgets import QApplication

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(qt_module, "datetime", FrozenDateTime)
    monkeypatch.setattr(engine_module, "datetime", FrozenDateTime)
    return QApplication.instance() or QApplication([])


def test_destinations_return_preserves_filters_reference_and_global_position(application, conn, settings):
    conn.execute("BEGIN IMMEDIATE")
    setup_system(conn, 1, "Center")
    conn.execute("COMMIT")
    settings = replace(settings, offline_mode=True, jobs_enabled=False, reference_system="Center")
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    engine._job_role_context()
    assert engine.role_snapshot() is not None
    window = qt_module.MainWindow(engine, settings)
    try:
        window.timer.stop()
        window.tabs.setCurrentWidget(window.candidates_page)
        window.search_filter.setText("kept filter")
        original = (
            engine.reference_system,
            engine.live.snapshot(NOW),
            engine.mining_methods,
            window.search_filter.text(),
        )
        window.mineral_search_button.click()
        panel = window.mineral_search_panel
        assert window.destinations_stack.currentWidget() is panel
        panel.center.setText("Center")
        panel.mineral.setCurrentIndex(panel.mineral.findData("platinum"))
        panel.start()
        assert panel.result is not None
        panel.groups.setCurrentIndex(1)
        panel.tables[1].selectRow(0)
        panel.open_current()
        assert window.tabs.currentWidget() is window.consulted
        assert window.consulted.guide_address == 1 and window.consulted.facet() == "mining"
        assert window.consulted.guide_allows_enrichment() is False
        window.go_back()
        assert window.tabs.currentWidget() is window.candidates_page
        assert window.destinations_stack.currentWidget() is panel
        window.return_to_destinations_ranking()
        assert window.destinations_stack.currentWidget() is window.candidates_rank_page
        assert (
            engine.reference_system,
            engine.live.snapshot(NOW),
            engine.mining_methods,
            window.search_filter.text(),
        ) == original
    finally:
        from PySide6.QtCore import QCoreApplication, QEvent

        window.timer.stop()
        window.stop_views()
        engine.unsubscribe(window.listener)
        window.quitting = True
        window.close()
        engine.stop()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)
        application.processEvents()


class StubEngine:
    reference_system = "Center"

    def __init__(self):
        self.context = Context(frozenset({"laser"}))
        self.rules = load_rules()

    def mineral_search_context(self):
        return self.context

    def search_mineral(self, request, context, *, cancel):
        option = Site(
            1, "Center", 0, "1 a", "ring", "metallic", frozenset({"laser"}), "possible", "unknown", STAMP, "synthetic"
        )
        return compare(
            request, context, (option,), (), system_count=1, received_at=STAMP, data_key="synthetic", rules=self.rules
        )


class StubMain:
    def __init__(self):
        self.engine = StubEngine()
        self.rules = self.engine.rules
        self.pending = []
        self.opened = []

    def _request_view(self, _name, compute, receive):
        self.pending.append((compute, receive))

    def show_data_settings(self):
        pass

    def open_system(self, address, name, *, facet=None, allow_enrichment=True, ground_body=None):
        self.opened.append(
            ((address, name), {"facet": facet, "allow_enrichment": allow_enrichment, "ground_body": ground_body})
        )

    def _copy_name(self, _name):
        pass


def test_parameter_change_rejects_late_receipt_and_error_keeps_previous_results(application):
    main = StubMain()
    panel = SearchPanel(main, lambda: None)
    try:
        panel.center.setText("Center")
        panel.mineral.setCurrentIndex(panel.mineral.findData("platinum"))
        panel.start()
        compute, receive = main.pending.pop()
        receipt = compute()
        panel.radius.setValue(20)
        receive(receipt)
        assert panel.result is None
        panel.start()
        compute, receive = main.pending.pop()
        receive(compute())
        old = panel.result
        assert isinstance(old, Result)
        assert panel.groups.currentIndex() == 1
        assert panel.tables[1].rowCount() == 1
        assert panel.groups.tabText(1).endswith("(1)")
        sites = tuple(
            Site(
                1,
                "Center",
                0,
                f"1 a{index}",
                "ring",
                "metallic",
                frozenset({"laser"}),
                "possible",
                "unknown",
                STAMP,
                "synthetic",
            )
            for index in range(45)
        ) + (
            Site(
                2, "Fast", 1, "1 a", "ring", "metallic", frozenset({"laser"}), "possible", "unknown", STAMP, "synthetic"
            ),
        )
        main.engine.search_mineral = lambda request, context, *, cancel: compare(
            request,
            context,
            sites,
            (),
            system_count=2,
            received_at=STAMP,
            data_key="synthetic",
            rules=main.engine.rules,
        )
        panel.start()
        compute, receive = main.pending.pop()
        receive(compute())
        old = panel.result
        panel.show()
        application.processEvents()
        table = panel.tables[1]
        assert table.rowCount() == 2 and panel._selected == 1
        panel.next_sites.click()
        assert panel._detail_offset == 20
        table.setFocus(Qt.FocusReason.OtherFocusReason)
        assert application.focusWidget() is table
        QTest.keyClick(table, Qt.Key.Key_Tab)
        assert application.focusWidget() is not table
        assert table.currentRow() == 0 and panel._selected == 1 and panel._detail_offset == 20
        for _ in range(64):
            focused = application.focusWidget()
            assert focused is not None
            if focused is panel.next_sites:
                break
            QTest.keyClick(focused, Qt.Key.Key_Tab)
            assert panel._selected == 1 and panel._detail_offset == 20
        assert application.focusWidget() is panel.next_sites
        QTest.keyClick(panel.next_sites, Qt.Key.Key_Space)
        assert panel._selected == 1 and panel._detail_offset == 40
        assert panel.previous_sites.isEnabled() and not panel.next_sites.isEnabled()
        panel.start()
        _compute, receive = main.pending.pop()
        receive((panel._serial, main.engine.context.key, "budget_exceeded"))
        assert panel.result is old
        assert panel._stale
        assert panel.status.text()
    finally:
        panel.close()


def test_settings_change_rejects_receipt_and_opening_sheet_never_enriches(application):
    main = StubMain()
    panel = SearchPanel(main, lambda: None)
    try:
        panel.center.setText("Center")
        panel.mineral.setCurrentIndex(panel.mineral.findData("platinum"))
        panel.start()
        compute, receive = main.pending.pop()
        receipt = compute()
        main.engine.context = replace(main.engine.context, capacity=500)
        receive(receipt)
        assert panel.result is None
        panel.start()
        compute, receive = main.pending.pop()
        receive(compute())
        panel.groups.setCurrentIndex(1)
        panel.tables[1].selectRow(0)
        panel.open_current()
        assert main.opened == [((1, "Center"), {"facet": "mining", "allow_enrichment": False, "ground_body": None})]
    finally:
        panel.close()
