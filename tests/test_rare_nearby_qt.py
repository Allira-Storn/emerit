# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic admission and action ownership for the local rare search."""

from __future__ import annotations

import time
from dataclasses import replace
from threading import Event

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt, QThread
from PySide6.QtGui import QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QTabWidget, QWidget

from emerit import i18n, terms
from emerit.app import qt
from emerit.app.rare_nearby_qt import SearchPanel
from emerit.rare_nearby import Offer, Request, Result


class Worker:
    def __init__(self, _deliver, *, thread_name):
        self.jobs = []

    def request(self, _name, compute):
        self.jobs.append(compute)

    def stop(self):
        pass


class Engine:
    reference_system = "Center"

    def __init__(self):
        self.generation = 1
        self.path_token = "synthetic.sqlite"

    def rare_nearby_ram_key(self):
        return self.path_token, self.generation


class Main:
    def __init__(self):
        self.engine = Engine()
        self.opened = []
        self.copied = []

    def open_system(self, address, name, *, allow_enrichment):
        self.opened.append((address, name, allow_enrichment))

    def _copy_name(self, name):
        self.copied.append(name)


def _result():
    offer = Offer(
        "Origin",
        2,
        "Port 11",
        "Coriolis",
        11,
        "syntheticrare",
        (3, 4, 0),
        5,
        None,
        "offer",
        "2026-09-14T18:00:00Z",
        "at_or_before",
        (1,),
        ("hash",),
        100,
        30,
        "2026-09-14T18:00:00Z",
        "local",
        False,
        None,
        None,
        None,
    )
    return Result(
        Request("Center", 50),
        1,
        "Center",
        (0, 0, 0),
        "2026-09-14T20:00:00Z",
        (offer,),
        (),
        ("local_snapshots_only",),
        1,
        1,
        1,
        (),
        (),
        ("synthetic.sqlite", 1, 2),
        1,
    )


@pytest.fixture
def panel(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(qt, "ViewWorker", Worker)
    main = Main()
    widget = SearchPanel(main, lambda: None)
    yield widget, main, app
    widget.stop()
    if hasattr(widget, "_test_tabs"):
        widget._test_tabs.close()
    widget.close()


def test_search_trace_from_click_to_visible_table_and_cached_return(panel, caplog):
    widget, main, app = panel
    caplog.set_level("INFO", logger="emerit.navigation")
    trace = qt.navigation_trace
    main._navigation_visit = visit = trace.select(None, "candidates", "rare_nearby")
    main.engine.search_rare_nearby = lambda *args, **kwargs: _result()
    main.engine.rare_nearby_source = lambda: ("synthetic.sqlite", 1, 2, 1)
    widget.show()
    widget.center.setText("Center")
    widget.search.click()
    previous = widget._worker.jobs[-1]
    previous_result = previous()
    widget.center.setText("Elsewhere")
    widget.center.setText("Center")
    widget.search.click()
    trace.deliver(
        previous, lambda name, raw: widget._receive(name, trace.for_bridge(raw)), "rare_nearby", previous_result
    )
    assert widget.result is None and widget._running
    read = widget._worker.jobs[-1]
    packet = read()
    trace.deliver(read, lambda name, raw: widget._receive(name, trace.for_bridge(raw)), "rare_nearby", packet)
    app.processEvents()
    widget.tables[0].viewport().repaint()

    def received(v, request, component, event, state):
        return any(
            f"visit={v.number} " in r.getMessage()
            and f"event={event} request={request} component={component} state={state} " in r.getMessage()
            for r in caplog.records
        )

    assert received(visit, previous.number, "rare_market_search", "reject", "superseded")
    assert not received(visit, previous.number, "rare_offers", "ready", "result")
    for event, state in (
        ("queue", "worker"),
        ("start", "running"),
        ("finish", "returned"),
        ("receive", "worker"),
        ("admit", "received"),
    ):
        assert received(visit, read.number, "rare_market_search", event, state)
    assert received(visit, read.number, "radius_ly", "scope", "50")
    assert received(visit, read.number, "center_address", "scope", "1")
    for event in ("ready", "paint"):
        assert received(visit, read.number, "rare_offers", event, "result")
    assert not received(visit, read.number, "rare_leads", "paint", "result")
    widget.hide()
    other = trace.select(visit, "candidates", "ranking")
    main._navigation_visit = returned = trace.select(other, "candidates", "rare_nearby")
    widget.show()
    app.processEvents()
    widget.tables[0].viewport().repaint()
    assert received(returned, 0, "rare_offers", "paint", "cached")
    assert not received(returned, read.number, "rare_offers", "paint", "result")


def test_old_ticket_is_refused_after_a_to_b_to_a(panel):
    widget, _main, _app = panel
    widget.center.setText("Center")
    widget.start()
    old_serial = widget._serial
    widget.center.setText("Elsewhere")
    widget.center.setText("Center")
    widget.start()
    widget._receive("rare_nearby", (old_serial, (i18n.interface(), terms.current()), _result()))
    assert widget.result is None and widget._running
    widget._receive("rare_nearby", (widget._serial, (i18n.interface(), terms.current()), _result()))
    assert widget.result == _result() and not widget._running


def test_changed_source_retires_rows_and_actions(panel):
    widget, main, _app = panel
    widget.center.setText("Center")
    widget.start()
    widget._receive("rare_nearby", (widget._serial, (i18n.interface(), terms.current()), _result()))
    widget.tables[0].selectRow(0)
    assert widget.open_button.isEnabled() and widget.copy_button.isEnabled()
    main.engine.generation += 1
    widget.open_current()
    widget.copy_current()
    assert widget.result is None and main.opened == [] and main.copied == []


def test_changed_configured_path_refuses_receipt_before_admission(panel):
    widget, main, _app = panel
    widget.center.setText("Center")
    widget.start()
    main.engine.path_token = "different-synthetic.sqlite"
    widget._receive("rare_nearby", (widget._serial, (i18n.interface(), terms.current()), _result()))
    assert widget.result is None and widget._failure == "source_changed" and not widget._running


def test_leads_only_opens_its_tab_at_first_admission(panel):
    widget, _main, _app = panel
    widget.center.setText("Center")
    widget.start()
    received = _result()
    lead = replace(received.offers[0], kind="lead")
    received = replace(received, offers=(), leads=(lead,))
    widget._receive("rare_nearby", (widget._serial, (i18n.interface(), terms.current()), received))
    assert widget.groups.currentIndex() == 1 and widget.tables[1].rowCount() == 1
    widget.groups.setCurrentIndex(0)
    widget.retranslate()
    assert widget.groups.currentIndex() == 0


@pytest.mark.parametrize(("language", "radius"), [("fr", "50,0"), ("en", "50.0")])
def test_search_context_formats_radius_for_interface_language(panel, monkeypatch, language, radius):
    widget, _main, _app = panel
    monkeypatch.setattr(i18n, "interface", lambda: i18n.lang(language))
    widget.center.setText("Center")
    widget.start()
    result = replace(_result(), request=Request("Center", 50.0))
    widget._receive("rare_nearby", (widget._serial, (i18n.interface(), terms.current()), result))
    assert widget.result == result and radius in widget.context.text()


def test_french_distance_and_unknown_station_status(panel, monkeypatch):
    widget, _main, _app = panel
    monkeypatch.setattr(i18n, "interface", lambda: i18n.lang("fr"))
    widget.center.setText("Center")
    widget.start()
    widget._receive("rare_nearby", (widget._serial, (i18n.interface(), terms.current()), _result()))
    widget.tables[0].selectRow(0)
    assert widget.tables[0].item(0, 1).text() == "5,0"
    assert "Station fermée : inconnu" in widget.detail.toPlainText()


def test_changed_game_language_retires_the_admitted_rows(panel, monkeypatch):
    widget, _main, _app = panel
    widget.center.setText("Center")
    widget.start()
    widget._receive("rare_nearby", (widget._serial, (i18n.interface(), terms.current()), _result()))
    other_language = "en" if widget._result_languages[1] != "en" else "fr"
    monkeypatch.setattr(terms, "current", lambda: other_language)
    widget.check_generation()
    assert widget.result is None and widget.tables[0].rowCount() == 0


def test_admitted_snapshot_survives_hiding_and_return_without_new_search(panel):
    widget, _main, app = panel
    tabs = QTabWidget()
    tabs.addTab(widget, "A")
    tabs.addTab(QWidget(), "B")
    widget._test_tabs = tabs
    tabs.show()
    app.processEvents()
    widget.center.setText("Center")
    widget.start()
    widget._receive("rare_nearby", (widget._serial, (i18n.interface(), terms.current()), _result()))
    widget.tables[0].selectRow(0)
    jobs = len(widget._worker.jobs)
    tabs.setCurrentIndex(1)
    app.processEvents()
    tabs.setCurrentIndex(0)
    app.processEvents()
    assert widget.result == _result() and len(widget._worker.jobs) == jobs
    assert widget.tables[0].rowCount() == 1 and widget.open_button.isEnabled()


def test_inherited_update_suspension_does_not_black_out_returned_results(panel):
    widget, _main, app = panel
    tabs = QTabWidget()
    tabs.addTab(widget, "A")
    tabs.addTab(QWidget(), "B")
    widget._test_tabs = tabs
    tabs.show()
    app.processEvents()
    widget.center.setText("Center")
    widget.start()
    received = _result()
    received = replace(received, leads=(replace(received.offers[0], kind="lead"),))
    tabs.setUpdatesEnabled(False)
    try:
        widget._receive("rare_nearby", (widget._serial, (i18n.interface(), terms.current()), received))
        assert all(not table.testAttribute(Qt.WidgetAttribute.WA_ForceUpdatesDisabled) for table in widget.tables)
    finally:
        tabs.setUpdatesEnabled(True)
    app.processEvents()
    jobs = len(widget._worker.jobs)
    for index, table in enumerate(widget.tables):
        widget.groups.setCurrentIndex(index)
        app.processEvents()
        assert table.isVisible() and table.updatesEnabled() and table.viewport().updatesEnabled()
        assert table.rowCount() == 1 and table.item(0, 0).text() == "Origin"
        rect = table.visualItemRect(table.item(0, 0))
        assert not rect.isEmpty()
        image = table.viewport().grab(rect).toImage()
        assert len({image.pixel(x, y) for x in range(image.width()) for y in range(image.height())}) > 1
    widget.groups.setCurrentIndex(0)
    widget.tables[0].selectRow(0)
    tabs.setCurrentIndex(1)
    app.processEvents()
    tabs.setCurrentIndex(0)
    app.processEvents()
    assert widget.result == received and len(widget._worker.jobs) == jobs
    assert widget.tables[0].updatesEnabled() and widget.tables[0].viewport().updatesEnabled()
    assert widget.open_button.isEnabled()


def test_hiding_during_search_cancels_and_refuses_its_late_result(panel):
    widget, _main, app = panel
    tabs = QTabWidget()
    tabs.addTab(widget, "A")
    tabs.addTab(QWidget(), "B")
    widget._test_tabs = tabs
    tabs.show()
    app.processEvents()
    widget.center.setText("Center")
    widget.start()
    serial, cancel = widget._serial, widget._cancel
    tabs.setCurrentIndex(1)
    app.processEvents()
    tabs.setCurrentIndex(0)
    app.processEvents()
    widget._receive("rare_nearby", (serial, (i18n.interface(), terms.current()), _result()))
    assert cancel.is_set() and widget.result is None and not widget._running


def test_real_worker_discards_late_a_and_admits_new_a():
    app = QApplication.instance() or QApplication([])
    main = Main()
    entered, release = Event(), Event()
    calls = []

    def search(request, *, cancel, include_catalogue):
        assert include_catalogue is True
        calls.append(request.center)
        if len(calls) == 1:
            entered.set()
            assert release.wait(3)
        return replace(_result(), request=request, center_name=request.center)

    main.engine.search_rare_nearby = search
    main.engine.rare_nearby_source = lambda: ("synthetic.sqlite", 1, 2, 1)
    widget = SearchPanel(main, lambda: None)
    delivered = []

    def observed(name, receipt):
        delivered.append((name, receipt[0], QThread.currentThread() == app.thread()))

    widget._bridge.completed.connect(observed)

    def until(condition):
        deadline = time.monotonic() + 3
        while not condition() and time.monotonic() < deadline:
            QTest.qWait(10)
        assert condition()

    try:
        widget.center.setText("Center")
        widget.start()
        old_serial = widget._serial
        until(entered.is_set)
        widget.center.setText("Other")
        widget.start()
        widget.center.setText("Center")
        widget.start()
        current_serial = widget._serial
        release.set()
        until(lambda: len(delivered) >= 2 and widget.result is not None)
        assert delivered[0] == ("rare_nearby", old_serial, True)
        assert delivered[-1] == ("rare_nearby", current_serial, True)
        assert widget.result.request.center == "Center"
        assert calls == ["Center", "Center"]
    finally:
        release.set()
        widget.stop()
        widget.close()
    assert not widget._worker._thread.is_alive()


def _stock_result():
    original = _result()
    base = original.offers[0]
    values = (
        ("Under", 20, 79, 1.0, 0.0),
        ("At", 21, 80, 9.0, None),
        ("Above", 22, 81, 15.0, 40.0),
        ("Low", 23, 50, 2.0, 900.0),
        ("Unknown", 24, None, 3.0, None),
    )
    offers = tuple(
        replace(
            base,
            system=name,
            system_address=market,
            market_id=market,
            stock=stock,
            distance=distance,
            approach_ls=approach,
        )
        for name, market, stock, distance, approach in values
    )
    zero = replace(base, system="Zero", system_address=25, market_id=25, stock=0, kind="lead")
    return replace(original, offers=offers, leads=(zero,))


def _receive_stock_result(widget, result=None):
    widget.center.setText("Center")
    widget.start()
    widget._receive("rare_nearby", (widget._serial, (i18n.interface(), terms.current()), result or _stock_result()))


def _names(table):
    return [table.item(row, 0).text() for row in range(table.rowCount())]


def test_stock_guide_prioritizes_known_80_without_hiding_smaller_or_unknown(panel):
    widget, _main, _app = panel
    _receive_stock_result(widget)
    assert widget.stock_guide.value() == 80 and not widget.hide_small.isChecked()
    assert _names(widget.tables[0]) == ["At", "Above", "Under", "Low", "Unknown"]
    assert _names(widget.tables[1]) == ["Zero"]
    assert widget.tables[0].item(0, 7).text() == "≥ repère"
    assert widget.tables[0].item(2, 7).text() == "Sous repère"
    assert widget.tables[0].item(4, 7).text() == "Stock inconnu"
    assert "ne mesure pas les mérites" in widget.stock_explanation.text()
    assert "Mérites/h non estimés" in widget.context.text()


def test_filter_is_local_reversible_and_keeps_unknown_distinct_from_zero(panel):
    widget, _main, _app = panel
    _receive_stock_result(widget)
    table = widget.tables[0]
    table.selectRow(_names(table).index("Unknown"))
    jobs = len(widget._worker.jobs)
    widget.hide_small.setChecked(True)
    assert _names(table) == ["At", "Above", "Unknown"]
    assert table.item(table.currentRow(), 0).text() == "Unknown"
    assert widget.tables[1].rowCount() == 0  # a known zero is not an unknown stock
    assert widget.open_button.isEnabled() and widget.copy_button.isEnabled()
    assert len(widget._worker.jobs) == jobs and widget.result == _stock_result()
    widget.hide_small.setChecked(False)
    assert _names(widget.tables[1]) == ["Zero"] and table.rowCount() == 5
    assert len(widget._worker.jobs) == jobs


def test_receipt_selects_a_visible_lead_when_filter_hides_all_offers(panel):
    widget, _main, _app = panel
    base = _result()
    offer = replace(base.offers[0], stock=50)
    lead = replace(offer, system="Unknown", system_address=83, market_id=83, stock=None, kind="lead")
    widget.hide_small.setChecked(True)
    _receive_stock_result(widget, replace(base, seller_offers=(offer,), seller_leads=(lead,)))
    assert widget.groups.currentIndex() == 1
    assert widget.tables[0].rowCount() == 0 and _names(widget.tables[1]) == ["Unknown"]
    widget.groups.setCurrentIndex(0)
    widget.stock_guide.setValue(90)
    assert widget.groups.currentIndex() == 0  # an explicit later choice stays with the player
    assert "Aucun résultat dans cet onglet" in widget.status.text()
    widget.hide_small.setChecked(False)
    assert "Aucun résultat dans cet onglet" not in widget.status.text()


def test_user_sort_and_selection_survive_threshold_change(panel):
    widget, _main, _app = panel
    _receive_stock_result(widget)
    table = widget.tables[0]
    table.sortItems(1, Qt.SortOrder.AscendingOrder)
    table.selectRow(_names(table).index("Above"))
    widget.stock_guide.setValue(81)
    assert table.horizontalHeader().sortIndicatorSection() == 1
    assert table.item(table.currentRow(), 0).text() == "Above"
    assert _names(table) == ["Under", "Low", "Unknown", "At", "Above"]
    assert table.item(_names(table).index("At"), 7).text() == "Sous repère"


def test_keyboard_threshold_preserves_selected_row_and_scroll_offsets(panel):
    widget, _main, app = panel
    base = _result()
    original = base.offers[0]
    items = tuple(
        replace(
            original,
            system=f"System {number:03d}",
            system_address=100 + number,
            market_id=100 + number,
            station="A long synthetic station name",
            stock=100,
        )
        for number in range(80)
    )
    widget.resize(650, 400)
    widget.show()
    _receive_stock_result(widget, replace(base, seller_offers=items, seller_leads=()))
    app.processEvents()
    table = widget.tables[0]
    table.selectRow(40)
    app.processEvents()
    horizontal, vertical = table.horizontalScrollBar(), table.verticalScrollBar()
    assert horizontal.maximum() > 0 and vertical.maximum() > 1
    horizontal.setValue(horizontal.maximum() // 2)
    vertical.setValue(vertical.maximum() // 2)
    before = (horizontal.value(), vertical.value())
    identity = table.item(table.currentRow(), 0).text()
    widget.stock_guide.setFocus()
    QTest.keyClick(widget.stock_guide, Qt.Key.Key_Up)
    app.processEvents()
    assert widget.stock_guide.value() == 81
    assert table.item(table.currentRow(), 0).text() == identity
    assert (horizontal.value(), vertical.value()) == before


def test_station_distance_zero_unknown_and_quote_date_are_visible(panel):
    widget, _main, _app = panel
    _receive_stock_result(widget)
    table = widget.tables[0]
    under = _names(table).index("Under")
    at = _names(table).index("At")
    assert table.item(under, 3).text() == "0"
    assert table.item(at, 3).text() == "inconnu"
    assert "2026" in table.item(under, 6).text() and "UTC" in table.item(under, 6).text()


def test_filter_empty_is_explained_and_can_be_reversed(panel):
    widget, _main, _app = panel
    result = _result()  # one known 30 t offer
    _receive_stock_result(widget, result)
    widget.hide_small.setChecked(True)
    assert widget.tables[0].rowCount() == 0 and "Désactive-le" in widget.status.text()
    widget.hide_small.setChecked(False)
    assert widget.tables[0].rowCount() == 1


def test_sorting_stock_both_directions_keeps_zero_and_unknown_as_distinct_rows(panel):
    widget, _main, _app = panel
    result = _stock_result()
    # Exercise sorting itself with both values in one table; actual zero-stock
    # observations may instead be classified as leads by the market owner.
    zero = replace(result.leads[0], kind="offer")
    result = replace(result, offers=(*result.offers, zero), leads=())
    _receive_stock_result(widget, result)
    table = widget.tables[0]
    jobs = len(widget._worker.jobs)
    for direction in (Qt.SortOrder.AscendingOrder, Qt.SortOrder.DescendingOrder):
        table.sortItems(5, direction)
        names = _names(table)
        assert set(names) == {"At", "Above", "Under", "Low", "Unknown", "Zero"}
        assert table.item(names.index("Zero"), 5).text() == "0"
        assert table.item(names.index("Unknown"), 5).text() == "inconnu"
        assert table.item(names.index("Zero"), 7).text() == "Sous repère"
        assert table.item(names.index("Unknown"), 7).text() == "Stock inconnu"
    assert len(widget._worker.jobs) == jobs


def test_capture_limit_is_named_without_claiming_whole_catalogue_is_limited(panel):
    widget, _main, _app = panel
    _receive_stock_result(widget, replace(_stock_result(), reasons=("market_limit",)))
    assert "Captures de rareté limitées aux 64 marchés" in widget.context.text()
    assert "Mérites/h non estimés" in widget.context.text()


def test_market_controls_fit_half_width_and_keep_results_accessible(panel):
    widget, _main, app = panel
    widget.resize(944, 800)
    widget.show()
    app.processEvents()
    _receive_stock_result(widget)
    app.processEvents()
    for control in (widget.center, widget.radius, widget.stock_guide, widget.hide_small, widget.search):
        assert control.isVisible() and control.width() > 0
        left = control.mapTo(widget, control.rect().topLeft()).x()
        assert 0 <= left and left + control.width() <= widget.width()
    table = widget.tables[0]
    assert table.isVisible() and table.rowCount() == 5
    assert table.viewport().height() > 0


def test_same_search_retains_dated_rows_with_actions_blocked_through_deadline(panel):
    widget, main, app = panel
    received = _stock_result()
    _receive_stock_result(widget, received)
    table = widget.tables[0]
    table.selectRow(_names(table).index("At"))
    assert widget.open_button.isEnabled() and widget.copy_button.isEnabled()
    jobs = len(widget._worker.jobs)
    widget.start()
    assert widget.result == received and table.item(table.currentRow(), 0).text() == "At"
    assert not widget.search.isEnabled() and not widget.open_button.isEnabled() and not widget.copy_button.isEnabled()
    assert "Résultat précédent" in widget.context.text() and "2026" in widget.context.text()
    widget.open_current()
    widget.copy_current()
    assert main.opened == [] and main.copied == []
    widget._receive("rare_nearby", (widget._serial, (i18n.interface(), terms.current()), "deadline"))
    assert widget.result == received and table.item(table.currentRow(), 0).text() == "At"
    assert "dépassé" in widget.status.text() and widget.search.isEnabled()
    assert not widget.open_button.isEnabled() and not widget.copy_button.isEnabled()
    for _ in range(4):
        app.processEvents()
    assert len(widget._worker.jobs) == jobs + 1
    widget.start()
    widget._receive("rare_nearby", (widget._serial, (i18n.interface(), terms.current()), received))
    assert widget.result == received and widget.open_button.isEnabled() and widget.copy_button.isEnabled()
    assert table.item(table.currentRow(), 0).text() == "At"
    assert len(widget._worker.jobs) == jobs + 2


def test_changing_center_discards_retained_result_and_old_actions(panel):
    widget, main, _app = panel
    _receive_stock_result(widget)
    widget.tables[0].selectRow(0)
    widget.start()
    old_serial = widget._serial
    widget.center.setText("Other")
    assert widget.result is None and not widget.open_button.isEnabled()
    widget._receive("rare_nearby", (old_serial, (i18n.interface(), terms.current()), _stock_result()))
    widget.open_current()
    widget.copy_current()
    assert widget.result is None and main.opened == [] and main.copied == []


def test_worker_reports_deadline_as_error_without_retry_or_empty_result(panel):
    from emerit.rare_nearby import NearbyDeadlineExceeded

    widget, main, app = panel
    calls = []

    def delayed(request, *, cancel, include_catalogue):
        assert include_catalogue is True
        calls.append(request.center)
        raise NearbyDeadlineExceeded()

    main.engine.search_rare_nearby = delayed
    widget.center.setText("Center")
    widget.start()
    envelope = widget._worker.jobs[-1]()
    assert envelope[2] == "deadline"
    widget._receive("rare_nearby", envelope)
    assert widget.result is None and "dépassé" in widget.status.text()
    assert widget.search.isEnabled() and not widget._running
    for _ in range(4):
        app.processEvents()
    assert calls == ["Center"] and len(widget._worker.jobs) == 1


def test_seller_projection_shows_catalogue_and_conflicts_without_reinventing_capture(panel):
    widget, _main, _app = panel
    base = _result()
    original = base.offers[0]
    catalogue = replace(
        original,
        system="Catalogue",
        system_address=31,
        market_id=31,
        rarity_origin="catalogue",
        rarity_at=None,
        rarity_relation=None,
        snapshot_ids=(),
        snapshot_hashes=(),
        rarity_conflict="unchecked",
        stock=100,
    )
    conflict = replace(
        catalogue,
        system="Conflict",
        system_address=32,
        market_id=32,
        rarity_origin="both",
        rarity_at="2026-09-14T18:00:00Z",
        rarity_conflict="conflict",
        seller_identity_confirmed=False,
        kind="lead",
        stock=90,
    )
    result = replace(
        base,
        seller_offers=(catalogue,),
        seller_leads=(conflict,),
        seller_reasons=("catalogue_rarity_unchecked", "catalogue_rarity_conflict", "catalogue_identity_unknown"),
    )
    _receive_stock_result(widget, result)
    assert _names(widget.tables[0]) == ["Catalogue"]
    assert _names(widget.tables[1]) == ["Conflict"]
    assert widget.tables[0].item(0, 8).text() == "Catalogue"
    assert widget.tables[1].item(0, 8).text() == "Contradictoire"
    assert widget.tables[1].item(0, 2).text() == "Port 11 (?)"
    widget.tables[0].selectRow(0)
    assert "Rareté indiquée par le catalogue local" in widget.detail.toPlainText()
    assert "Rareté relevée dans une capture locale" not in widget.detail.toPlainText()
    assert "rareté de cette marchandise n'a pas été confirmée par une capture" in widget.detail.toPlainText()
    assert "rareté du catalogue n'a pas été confirmée par une capture" in widget.context.text()
    widget.groups.setCurrentIndex(1)
    widget.tables[1].selectRow(0)
    assert "données du catalogue et de la capture sont contradictoires" in widget.detail.toPlainText()
    assert "Données de rareté du catalogue et d'une capture" in widget.detail.toPlainText()
    assert "Rareté indiquée par le catalogue et relevée dans une capture" not in widget.detail.toPlainText()
    assert "correspondance entre la station et le marché reste à confirmer" in widget.detail.toPlainText()
    assert "captures contredisent" in widget.context.text()
    assert "Station (?) : correspondance station et marché à confirmer" in widget.context.text()


def test_quote_confirmation_is_separate_from_quote_source_and_may_be_unknown(panel):
    widget, _main, _app = panel
    base = _result()
    item = replace(base.offers[0], confirmed_at="2026-09-14T19:00:00Z", approach_ls=0)
    _receive_stock_result(widget, replace(base, seller_offers=(item,), seller_leads=()))
    table = widget.tables[0]
    assert "19:00:00 UTC" in table.item(0, 6).text()
    assert table.item(0, 10).text() == "100"
    table.selectRow(0)
    assert "19:00:00 UTC" in widget.detail.toPlainText()
    assert "18:00:00" in widget.detail.toPlainText()
    assert "Source de la cotation : local" in widget.detail.toPlainText()
    assert "source de cette confirmation n'est pas précisée" in widget.detail.toPlainText()
    widget.invalidate()
    item = replace(item, confirmed_at=None)
    _receive_stock_result(widget, replace(base, seller_offers=(item,), seller_leads=()))
    assert "18:00:00 UTC" in table.item(0, 6).text()
    table.selectRow(0)
    assert "source de cette confirmation" not in widget.detail.toPlainText()


def test_station_status_is_visible_without_claiming_unknown_is_open(panel):
    widget, _main, _app = panel
    base = _result()
    original = base.offers[0]
    rows = tuple(
        replace(original, system=name, system_address=identity, market_id=identity, station_closed=closed)
        for name, identity, closed in (("Closed", 41, True), ("Known", 42, False), ("Unknown", 43, None))
    )
    closed, *offers = rows
    _receive_stock_result(widget, replace(base, seller_offers=tuple(offers), seller_leads=(closed,)))
    table = widget.tables[0]
    names = _names(table)
    assert widget.tables[1].item(0, 9).text() == "Fermée"
    assert table.item(names.index("Known"), 9).text() == "Non fermée"
    assert table.item(names.index("Unknown"), 9).text() == "Accès à confirmer"


def test_stock_dates_sort_by_latest_confirmation_without_turning_unknown_into_zero(panel):
    widget, _main, _app = panel
    base = _result()
    original = base.offers[0]
    rows = (
        replace(
            original,
            system="Early",
            system_address=51,
            market_id=51,
            stock=80,
            confirmed_at="2026-09-14T20:00:00+02:00",
        ),
        replace(
            original, system="Late", system_address=52, market_id=52, stock=80, confirmed_at="2026-09-14T19:00:00Z"
        ),
        replace(original, system="Unknown", system_address=53, market_id=53, stock=None),
        replace(
            original, system="Invalid", system_address=54, market_id=54, stock=80, confirmed_at=None, quote_at="invalid"
        ),
    )
    _receive_stock_result(widget, replace(base, seller_offers=rows, seller_leads=()))
    table = widget.tables[0]
    for order in (Qt.SortOrder.AscendingOrder, Qt.SortOrder.DescendingOrder):
        table.sortItems(6, order)
        names = _names(table)
        assert (names.index("Early") < names.index("Late")) == (order == Qt.SortOrder.AscendingOrder)
        assert table.item(names.index("Unknown"), 6).text() == "date inconnue"
        assert table.item(names.index("Invalid"), 6).text() == "date inconnue"


@pytest.mark.parametrize("language", ["fr", "en"])
def test_stock_and_price_use_local_number_format_without_changing_numeric_sort(panel, monkeypatch, language):
    widget, _main, _app = panel
    monkeypatch.setattr(i18n, "interface", lambda: i18n.lang(language))
    base = _result()
    original = base.offers[0]
    rows = (
        replace(original, system="Big", system_address=61, market_id=61, stock=1200, price=999999),
        replace(original, system="Small", system_address=62, market_id=62, stock=100, price=17264),
    )
    _receive_stock_result(widget, replace(base, seller_offers=rows, seller_leads=()))
    table = widget.tables[0]
    table.sortItems(10, Qt.SortOrder.AscendingOrder)
    assert _names(table) == ["Small", "Big"]
    assert table.item(0, 10).text() == i18n.lang(language).num(17264)
    assert table.item(1, 10).text() == i18n.lang(language).num(999999)
    assert table.item(1, 5).text() == i18n.lang(language).num(1200)


@pytest.mark.parametrize("dark", [False, True])
def test_selection_contrast_uses_current_emerit_theme_in_both_color_groups(panel, monkeypatch, dark):
    from emerit.app import theme

    monkeypatch.setattr(theme, "is_dark", lambda _app=None: dark)
    widget = SearchPanel(Main(), lambda: None)

    def luminance(color):
        channels = (color.redF(), color.greenF(), color.blueF())
        linear = tuple(value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4 for value in channels)
        return sum(value * weight for value, weight in zip(linear, (0.2126, 0.7152, 0.0722), strict=True))

    for table in widget.tables:
        for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
            palette = table.palette()
            foreground = luminance(palette.color(group, QPalette.ColorRole.HighlightedText))
            background = luminance(palette.color(group, QPalette.ColorRole.Highlight))
            assert (max(foreground, background) + 0.05) / (min(foreground, background) + 0.05) >= 4.5
    widget.close()


@pytest.mark.parametrize("reasons", [(), ("rarity_budget",)])
def test_unconfirmed_catalogue_rarity_does_not_claim_a_capture_exists(panel, reasons):
    widget, _main, _app = panel
    base = _result()
    item = replace(
        base.offers[0],
        rarity_origin="catalogue",
        rarity_conflict="unchecked",
        rarity_at=None,
        rarity_relation=None,
        snapshot_ids=(),
        snapshot_hashes=(),
    )
    result = replace(
        base, reasons=reasons, seller_offers=(item,), seller_leads=(), seller_reasons=("catalogue_rarity_unchecked",)
    )
    _receive_stock_result(widget, result)
    widget.tables[0].selectRow(0)
    assert "n'a pas été confirmée par une capture" in widget.context.text()
    assert "n'a pas été confirmée par une capture" in widget.detail.toPlainText()
    assert "La capture n'a pas pu" not in widget.detail.toPlainText()


def test_empty_seller_projection_never_resurrects_legacy_rows(panel):
    widget, _main, _app = panel
    result = replace(_result(), seller_offers=(), seller_leads=())
    _receive_stock_result(widget, result)
    assert widget.tables[0].rowCount() == widget.tables[1].rowCount() == 0
    assert "Aucune offre ni piste" in widget.status.text()


def test_catalogue_limit_keeps_legacy_results_with_explicit_partial_coverage(panel):
    widget, _main, _app = panel
    base = _result()
    closed = replace(base.offers[0], system="Closed", system_address=77, market_id=77, station_closed=True)
    result = replace(
        base,
        offers=(*base.offers, closed),
        seller_offers=base.offers,
        seller_leads=(closed,),
        seller_reasons=("catalogue_scope_too_broad",),
    )
    _receive_stock_result(widget, result)
    assert widget.result is result
    assert _names(widget.tables[0]) == ["Origin"]
    assert _names(widget.tables[1]) == ["Closed"]
    assert "Catalogue indisponible pour ce rayon" in widget.context.text()
    assert "seules les captures locales sont affichées" in widget.context.text()
    assert "Réduis le rayon" in widget.context.text()


def test_partial_or_contradictory_seller_projection_is_refused(panel):
    widget, _main, _app = panel
    item = replace(_result().offers[0], rarity_conflict="conflict")
    for invalid in (
        replace(_result(), seller_offers=(), seller_leads=None),
        replace(_result(), seller_offers=(item,), seller_leads=()),
    ):
        widget.center.setText("Center")
        widget.start()
        widget._receive("rare_nearby", (widget._serial, (i18n.interface(), terms.current()), invalid))
        assert widget.result is None and widget._failure == "source_unavailable"
