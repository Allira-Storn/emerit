# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded native gestures over synthetic seller receipts, in both UI languages."""

from dataclasses import replace

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from emerit import i18n
from tests.test_rare_seller_batch_20261108 import engine_listing
from tests.test_rare_seller_next_batch_20261116 import add_sale_ports, items, receive_next
from tests.test_rare_seller_ranking_panel_qt_20261108 import admit
from tests.test_rare_seller_ranking_panel_qt_20261108 import panel as panel
from tests.test_ship_roles_engine import owner as owner


def click_row(widget, name):
    table = widget.tables[0]
    row = next(i for i in range(table.rowCount()) if table.item(i, 0).text() == name)
    cell = table.item(row, 0)
    table.scrollToItem(cell)
    QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=table.visualItemRect(cell).center())
    assert widget._selected() is not None and widget._selected().system == name


def click_header(table, column):
    header = table.horizontalHeader()
    x = header.sectionViewportPosition(column) + header.sectionSize(column) // 2
    QTest.mouseClick(header.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(x, header.height() // 2))


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("count", [17, 33])
def test_native_gestures_keep_cohort_and_revalidate_actions(panel, tmp_path, language, count):
    widget, main, app = panel
    old_language = i18n.current()
    try:
        i18n.install(language)
        widget.retranslate()
        widget.resize(1500, 900)
        widget.show()
        app.processEvents()
        offers = items(count)
        admit(widget, offers)
        main.engine.rates = {item.market_id: float(5000 + index) for index, item in enumerate(offers)}
        QTest.mouseClick(widget.estimate_all_button, Qt.MouseButton.LeftButton)
        assert widget._estimate_pending is not None
        request, result = widget._worker.jobs[-1]()
        add_sale_ports(result)
        widget._receive("rare_nearby_estimate", (request, result))
        app.processEvents()
        cohort = widget._estimate_cohort
        assert len(widget._estimate_attempted) == 16 and widget.estimate_next_button.isEnabled()
        click_row(widget, "Seller 000")
        assert widget.copy_sale_button.isEnabled()
        click_header(widget.tables[0], 0)
        app.processEvents()
        assert widget._estimate_cohort == cohort
        click_row(widget, "Seller 000")
        old_selection = widget._selected().market_id
        QTest.mouseClick(widget.estimate_next_button, Qt.MouseButton.LeftButton)
        assert widget._estimate_pending is not None and not widget.copy_sale_button.isEnabled()
        receive_next(widget)
        app.processEvents()
        assert widget._selected() is not None and widget._selected().market_id == old_selection
        assert not widget.copy_sale_button.isEnabled()
        click_row(widget, "Seller 016")
        assert widget.copy_sale_button.isEnabled()
        assert "20:01" in widget.detail.toPlainText()
        assert widget.grab().save(str(tmp_path / f"{language}-{count}-second-batch.png"))
        QTest.mouseClick(widget.copy_sale_button, Qt.MouseButton.LeftButton)
        assert main.copied[-1] == "Sale 1016"
        click_row(widget, "Seller 000")
        assert not widget.copy_sale_button.isEnabled()
        assert "20:00" in widget.detail.toPlainText()
        QTest.mouseClick(widget.estimate_selected_button, Qt.MouseButton.LeftButton)
        selected_request, selected_result = widget._worker.jobs[-1]()
        assert selected_request.mode == "selected_row"
        add_sale_ports(selected_result)
        widget._receive("rare_nearby_estimate", (selected_request, selected_result))
        app.processEvents()
        assert widget.copy_sale_button.isEnabled()
        assert ("Dernier calcul" if language == "fr" else "Last calculation") in widget.estimate_message.text()
        assert widget.grab().save(str(tmp_path / f"{language}-{count}.png"))
        QTest.mouseClick(widget.hide_small, Qt.MouseButton.LeftButton)
        assert widget.hide_small.isChecked()
        assert not widget._estimate_cohort and not widget._estimate_rows and not widget._sale_admissions
        assert not widget.estimate_next_button.isEnabled()
    finally:
        i18n.install(old_language)


def test_real_owner_receives_new_continuation_mode(owner):
    engine, _settings, request = engine_listing(owner)
    request = replace(request, mode="continuation_batch")
    result = engine.estimate_rare_sellers(request)
    assert result["request"] == request and result["status"] == "completed"
    assert result["coverage"]["requested"] == result["coverage"]["examined"] == 1
    assert result["rows"][0]["status"] in {"estimated", "known_zero", "unavailable"}


def test_direct_english_panel_construction(monkeypatch):
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication

    from emerit.app import qt
    from emerit.app.rare_nearby_qt import SearchPanel
    from tests.test_rare_nearby_qt import Main, Worker
    from tests.test_rare_seller_ranking_panel_qt_20261108 import Engine

    old_language = i18n.current()
    app = QApplication.instance() or QApplication([])
    try:
        i18n.install("en")
        monkeypatch.setattr(qt, "ViewWorker", Worker)
        main = Main()
        main.engine = Engine()
        main._market_selection_stamp = "synthetic-market"
        main._market_strict_verification_required = False
        widget = SearchPanel(main, lambda: None)
        try:
            assert widget.fleet_selector.label.text() == "Ship used for estimates"
            assert widget.estimate_next_button.text() == "Estimate next offers"
        finally:
            widget.stop()
            widget.close()
            widget.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()
    finally:
        i18n.install(old_language)
