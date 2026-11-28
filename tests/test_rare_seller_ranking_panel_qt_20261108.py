# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic Qt ownership and presentation of bounded seller-rate receipts."""

from dataclasses import replace

import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication

from emerit import i18n, terms
from emerit.app import qt
from emerit.app.rare_nearby_qt import SearchPanel
from tests.test_fleet_qt import KEY_B, _snapshot
from tests.test_rare_nearby_qt import Engine as BaseEngine
from tests.test_rare_nearby_qt import Main as BaseMain
from tests.test_rare_nearby_qt import Worker, _names, _result

AT = "2026-09-14T20:00:00Z"  # fixed before constructing any synthetic Engine or widget


class Engine(BaseEngine):
    def __init__(self):
        super().__init__()
        self.ship = None
        self.ship_revision = 0
        self.calls = []
        self.rates = {}

    @property
    def estimate_ship_stamp(self):
        return self.ship, self.ship_revision, 1

    @property
    def advice_fleet_context_stamp(self):
        return self.estimate_ship_stamp, 1, "rules"

    @property
    def rare_circuit_context_stamp(self):
        return self.estimate_ship_stamp, "synthetic-context"

    @property
    def rare_circuit_semantic_key(self):
        return self.rare_circuit_context_stamp

    def select_estimate_ship(self, key):
        if self.ship != key:
            self.ship, self.ship_revision = key, self.ship_revision + 1

    def advice_fleet(self, *, request, context_stamp):
        return {"request": request, "context_stamp": context_stamp, "fleet": _snapshot(chosen=self.ship)}

    def estimate_rare_sellers(self, request, *, cancelled):
        self.calls.append(request)
        assert not cancelled()
        rows = []
        for index, item in enumerate(request.offers):
            rate = self.rates.get(item.market_id)
            status = (
                "not_examined_budget"
                if index >= 16
                else "unavailable"
                if rate is None
                else "known_zero"
                if rate == 0
                else "estimated"
            )
            source = "model_c" if rate is not None and index < 16 else None
            rank = (
                (
                    False,
                    -rate,
                    True,
                    False,
                    480.0,
                    False,
                    480.0,
                    item.system_address,
                    item.market_id,
                    item.commodity,
                    999,
                    998,
                )
                if source is not None
                else None
            )
            best = None
            if source is not None:
                best = {
                    "offer": {"port": {"system_name": "Buyer", "station_name": "Port B"}},
                    "forecast": {
                        "quantity": item.stock,
                        "purchase_quote": {"observed_at": item.quote_at},
                        "sale_quote": {"observed_at": item.quote_at, "price": 200},
                        "rule_projection": {"merits_per_hour": [rate, rate * 2]},
                    },
                    "trips": {
                        "first_sale": {"status": "unavailable"},
                        "repeat": {"status": "conditional", "duration_seconds": 480},
                    },
                }
            rows.append(
                {
                    "key": (item.system_address, item.market_id, item.commodity),
                    "status": status,
                    "reason": "purchase_limit" if index >= 16 else "rate_unavailable" if rate is None else None,
                    "rate": rate if source else None,
                    "rate_source": source,
                    "rank_key": rank,
                    "best": best,
                    "coverage": {"complete": False},
                }
            )
        examined = min(16, len(rows))
        return {
            "request": request,
            "status": "completed",
            "at": AT,
            "context_stamp": request.context_stamp,
            "database_identity": request.nearby.database_identity,
            "database_generation": request.nearby.database_generation,
            "market_selection_stamp": "synthetic-market",
            "market_selection_verified": True,
            "actions_current": False,
            "rows": tuple(rows),
            "coverage": {
                "complete": False,
                "requested": len(rows),
                "examined": examined,
                "not_examined_budget": len(rows) - examined,
                "personal": {},
            },
        }


@pytest.fixture
def panel(monkeypatch):
    app = QApplication.instance() or QApplication([])
    assert app.platformName() == "offscreen"
    monkeypatch.setattr(qt, "ViewWorker", Worker)
    main = BaseMain()
    main.engine = Engine()
    main._market_selection_stamp = "synthetic-market"
    main._market_strict_verification_required = False
    widget = SearchPanel(main, lambda: None)
    yield widget, main, app
    widget.stop()
    widget.close()
    app.processEvents()
    widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    assert not shiboken6.isValid(widget)


def admit(widget, offers):
    widget.center.setText("Center")
    widget.start()
    result = replace(_result(), seller_offers=tuple(offers), seller_leads=())
    widget._receive("rare_nearby", (widget._serial, (i18n.interface(), terms.current()), result))
    return result


def offer(name, market, stock):
    return replace(_result().offers[0], system=name, system_address=market, market_id=market, stock=stock)


def complete(widget):
    widget._receive("rare_nearby_estimate", widget._worker.jobs[-1]())


def test_rate_order_may_put_50_t_above_80_t_and_keeps_nonestimated_rows(panel):
    widget, main, _app = panel
    items = (offer("Large", 101, 80), offer("Small", 102, 50), offer("Unknown", 103, None))
    admit(widget, items)
    main.engine.rates = {101: 6857.0, 102: 7500.0}
    assert _names(widget.tables[0]) == ["Large", "Small", "Unknown"]
    widget._estimate_all()
    pending = widget._estimate_pending
    assert pending.mode == "visible_batch" and pending.offers == items
    assert _names(widget.tables[0]) == ["Large", "Small", "Unknown"]
    for _ in range(3):
        widget.check_generation()
    assert len(widget._worker.jobs) == 2  # one list search and one explicit calculation
    complete(widget)
    table = widget.tables[0]
    assert _names(table) == ["Small", "Large", "Unknown"]
    assert "7" in table.item(0, 11).text() and "Modèle C" in table.item(0, 11).text()
    assert table.item(0, 12).text() == "Premier trajet à confirmer"
    assert table.item(0, 13).text() == "Buyer · Port B"
    assert "Estimation indisponible" in table.item(2, 11).text()
    table.selectRow(0)
    assert "bénéfice / montant vendu" in widget.detail.toPlainText()
    assert "Prix de vente" in widget.detail.toPlainText()
    assert "7500,0 mérites/h · Modèle C" in widget.detail.toPlainText()
    assert "après estimation, les rendements priment" in widget.stock_explanation.text()


def test_manual_rate_sort_uses_displayed_numeric_rate_in_both_directions(panel):
    widget, main, _app = panel
    items = (offer("Medium", 110, 80), offer("Higher", 111, 50), offer("Unknown", 112, None), offer("Zero", 113, 80))
    admit(widget, items)
    main.engine.rates = {110: 6857.0, 111: 7500.0, 113: 0.0}
    widget._estimate_all()
    complete(widget)
    table = widget.tables[0]
    table.sortItems(11, Qt.SortOrder.AscendingOrder)
    asc = _names(table)
    assert asc.index("Zero") < asc.index("Medium") < asc.index("Higher")
    table.sortItems(11, Qt.SortOrder.DescendingOrder)
    desc = _names(table)
    assert desc.index("Higher") < desc.index("Medium") < desc.index("Zero")
    assert "Unknown" in asc and "Unknown" in desc


def test_single_50_t_outside_budget_can_be_estimated_without_erasing_previous_rates(panel):
    widget, main, _app = panel
    items = tuple(offer(f"Large {number:02d}", 200 + number, 80) for number in range(16)) + (offer("Small", 300, 50),)
    admit(widget, items)
    main.engine.rates = {item.market_id: 6000.0 for item in items}
    main.engine.rates[300] = 7500.0
    widget._estimate_all()
    complete(widget)
    table = widget.tables[0]
    assert "limite" in table.item(_names(table).index("Small"), 11).text()
    table.selectRow(_names(table).index("Small"))
    widget._estimate_selected()
    assert widget._estimate_pending.mode == "selected_row" and len(widget._estimate_pending.offers) == 1
    complete(widget)
    assert _names(table)[0] == "Small" and len(widget._estimate_rows) == 17
    assert "Comparaison d'estimations datées" in widget.context.text()


def test_filter_aba_and_late_failure_cannot_replace_new_request(panel):
    widget, main, _app = panel
    item = offer("Small", 301, 50)
    admit(widget, (item,))
    main.engine.rates = {301: 50.0}
    widget._estimate_all()
    old = widget._estimate_pending
    widget.hide_small.setChecked(True)
    widget.hide_small.setChecked(False)
    widget._estimate_all()
    current = widget._estimate_pending
    assert old != current
    widget._receive("rare_nearby_estimate", (old, None))
    assert widget._estimate_pending is current and not widget._estimate_rows
    complete(widget)
    assert widget._estimate_pending is None and widget._estimate_rows
    retained = dict(widget._estimate_rows)
    widget._receive("rare_nearby_estimate", (old, None))
    assert widget._estimate_rows == retained


def test_shared_fleet_change_revokes_previous_rates_without_automatic_recalculation(panel):
    widget, main, _app = panel
    item = offer("Seller", 401, 80)
    admit(widget, (item,))
    main.engine.rates = {401: 100.0}
    widget._sync_fleet()
    widget._receive("rare_nearby_fleet", widget._worker.jobs[-1]())
    assert widget.fleet_selector.combo.count() >= 3
    widget._estimate_all()
    complete(widget)
    jobs = len(widget._worker.jobs)
    widget.fleet_selector.combo.setCurrentIndex(2)
    assert main.engine.ship == KEY_B and not widget._estimate_rows
    assert "Vaisseau modifié" in widget.estimate_message.text()
    assert len(widget._worker.jobs) == jobs + 1  # fleet inventory only, never a new estimate


def test_manual_sort_and_known_zero_are_not_replaced_by_an_unknown(panel):
    widget, main, _app = panel
    items = (offer("Zero", 501, 80), offer("Unknown", 502, 81))
    admit(widget, items)
    main.engine.rates = {501: 0.0}
    table = widget.tables[0]
    table.sortItems(0, Qt.SortOrder.AscendingOrder)
    widget._estimate_all()
    complete(widget)
    assert _names(table) == ["Unknown", "Zero"]
    assert "0" in table.item(1, 11).text()
    assert "Estimation indisponible" in table.item(0, 11).text()


def test_personal_rate_retains_community_comparison_and_unknown_purchasable_stock(panel):
    widget, main, _app = panel
    item = offer("Seller", 601, 80)
    admit(widget, (item,))
    main.engine.rates = {601: 120.0}
    widget._estimate_all()
    receipt = widget._worker.jobs[-1]()
    row = receipt[1]["rows"][0]
    row["rate_source"] = "measured"
    forecast = row["best"]["forecast"]
    forecast["comparison_rule_projection"] = forecast.pop("rule_projection")
    row["best"]["offer"]["distance_ly"] = 178.5
    forecast["sale_quote"]["source"] = "native_personal_sale"
    widget._receive("rare_nearby_estimate", receipt)
    widget.tables[0].selectRow(0)
    detail = widget.detail.toPlainText()
    assert "bénéfice / montant vendu" in detail
    assert "quantité actuellement achetable inconnue" in detail
    assert "Premier trajet à confirmer" in detail
    assert "178,5 AL" in detail and "transaction personnelle" in detail


def test_switching_group_updates_selected_offer_button(panel):
    widget, _main, _app = panel
    admit(widget, (offer("Seller", 701, 80),))
    widget.tables[0].selectRow(0)
    assert widget.estimate_selected_button.isEnabled()
    widget.groups.setCurrentIndex(1)
    assert not widget.estimate_selected_button.isEnabled()
    widget.groups.setCurrentIndex(0)
    assert widget.estimate_selected_button.isEnabled()


def test_collapsed_fleet_details_remain_available_and_location_change_is_explained(panel):
    widget, main, _app = panel
    item = offer("Seller", 801, 80)
    admit(widget, (item,))
    widget._sync_fleet()
    widget._receive("rare_nearby_fleet", widget._worker.jobs[-1]())
    assert widget.fleet_summary.text()
    assert widget.fleet_selector.context.text() in widget.fleet_summary.toolTip()
    widget.fleet_details.setChecked(True)
    assert not widget.fleet_summary.isVisible()
    assert not widget.fleet_selector.context.isHidden()
    widget.fleet_details.setChecked(False)
    main.engine.rates = {801: 100.0}
    widget._estimate_all()
    receipt = widget._worker.jobs[-1]()
    row = receipt[1]["rows"][0]
    row.update(status="unavailable", reason="seller_location_changed", rate=None, rank_key=None, rate_source=None)
    widget._receive("rare_nearby_estimate", receipt)
    widget.tables[0].selectRow(0)
    assert "Station ou position modifiée" in widget.detail.toPlainText()
