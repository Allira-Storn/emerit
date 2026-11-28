# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Elsewhere actions follow displayed offers and survive only applicable context changes."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QHelpEvent, QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu, QStyleOptionViewItem

from emerit import i18n, markets
from emerit.app import markets_qt
from emerit.app import markets_view as view
from emerit.i18n import tr
from tests.test_markets_location import NOW, around, here_result
from tests.test_markets_location import panel as panel  # noqa: F401

SALE_ADDRESS = 36_028_798_018_963_969
BUY_ADDRESS = 36_028_798_018_963_970


@pytest.fixture
def actions(panel: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    main, found, language, mode = panel
    calls = {"copy": [], "open": [], "menus": []}
    main._copy_name = calls["copy"].append
    main.open_system = lambda address, name, *, facet: calls["open"].append((address, name, facet))

    class CapturingMenu(QMenu):
        choose: int | None = None

        def exec(self, position: Any) -> None:
            assert all(QKeySequence.mnemonic(action.text()).isEmpty() for action in self.actions())
            calls["menus"].append([action.text() for action in self.actions()])
            self.popup(position)
            QApplication.processEvents()
            if self.choose is None:
                QTest.keyClick(self, Qt.Key.Key_Escape)
            else:
                self.setActiveAction(self.actions()[self.choose])
                QTest.keyClick(self, Qt.Key.Key_Return)
            assert not self.isVisible()

    monkeypatch.setattr(markets_qt, "QMenu", CapturingMenu)
    main.resize(1920, 800)
    QApplication.processEvents()
    return main, found, calls, CapturingMenu, language, mode


def publish(
    found: Any, *, sell: bool = True, buy: bool = True, same: bool = False, long: bool = False
) -> markets.Around:
    original = around()
    sale_name = "Sale <A & B> " + "Long system " * 12 if long else "Sale <A & B>"
    buy_name = sale_name if same else "Buy <C & D>"
    sells = (
        {
            key: (replace(offers[0], system_address=SALE_ADDRESS, system=sale_name),)
            for key, offers in original.sells.items()
        }
        if sell
        else {}
    )
    buys = (
        {
            key: (replace(offers[0], system_address=SALE_ADDRESS if same else BUY_ADDRESS, system=buy_name),)
            for key, offers in original.buys.items()
        }
        if buy
        else {}
    )
    found.around = replace(original, sells=sells, buys=buys)
    found._render()
    QApplication.processEvents()
    return found.around


def current(found: Any, column: str, commodity: str = "uranium") -> tuple[int, int]:
    table = found.table
    row = next(row for row in range(table.rowCount()) if table.row_key(row) == commodity)
    col = table.keys.index(column)
    table.setCurrentCell(row, col)
    table.scrollToItem(table.item(row, col))
    table.setFocus()
    QApplication.processEvents()
    return row, col


def click(found: Any, row: int, column: int, *, double: bool = False, point: QPoint | None = None) -> None:
    table = found.table
    index = table.model().index(row, column)
    point = point or table.visualRect(index).center()
    if double:
        # A real double-click starts with the first press/release before the double-click event.
        QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=point)
        QTest.mouseDClick(table.viewport(), Qt.MouseButton.LeftButton, pos=point)
    else:
        QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=point)
    QApplication.processEvents()


def test_return_enter_and_double_click_choose_only_the_four_explicit_all_columns(actions: Any) -> None:
    _main, found, calls, _menu, _language, _mode = actions
    publish(found)
    for mapping, price in ((found.around.sells, 9_500), (found.around.buys, 3_800)):
        first = mapping["uranium"][0]
        mapping["uranium"] += (replace(first, system_address=99, system="Other candidate", price=price),)
    found._render()
    found.set_side("all")
    expected = {
        view.SELL_ELSE: (SALE_ADDRESS, "Sale <A & B>", "markets"),
        view.SELL_GAP: (SALE_ADDRESS, "Sale <A & B>", "markets"),
        view.BUY_ELSE: (BUY_ADDRESS, "Buy <C & D>", "markets"),
        view.BUY_GAP: (BUY_ADDRESS, "Buy <C & D>", "markets"),
    }
    for key, destination in expected.items():
        if key in (view.SELL_ELSE, view.BUY_ELSE):
            row, col = current(found, key)
            tip = found.table.item(row, col).toolTip()
            assert tip.index(destination[1]) < tip.index("Other candidate")
            assert tr(view.OFFER_OPEN_TIP) in tip
        for gesture in (Qt.Key.Key_Return, Qt.Key.Key_Enter, "double"):
            row, col = current(found, key)
            before = len(calls["open"])
            if gesture == "double":
                # Stay outside the adjacent copy target, including right-aligned price cells.
                rect = found.table.visualRect(found.table.model().index(row, col))
                click(found, row, col, double=True, point=rect.topLeft() + QPoint(3, rect.height() // 2))
            else:
                QTest.keyClick(found.table, gesture)
            assert calls["open"][before:] == [destination]
    assert calls["menus"] == []
    assert calls["copy"] == []
    assert found.table.row_system(found.table.currentRow()) is None
    assert len(found.table.list_keys) == 5


def test_all_local_cells_remain_neutral_and_same_system_still_has_two_named_sides(actions: Any) -> None:
    _main, found, calls, menu, _language, _mode = actions
    publish(found, same=True)
    found.set_side("all")
    expected = [
        view.menu_words(view.OPEN_WORDS, "Sale <A && B>", tr(view.SIDE_WORDS[side])) for side in ("sell", "buy")
    ]
    for key in found.table.keys:
        if key in view.ELSEWHERE_COLUMNS["all"] or found.table.isColumnHidden(found.table.keys.index(key)):
            continue
        current(found, key)
        QTest.keyClick(found.table, Qt.Key.Key_Return)
        assert calls["menus"][-1] == expected
        assert calls["open"] == []  # Escape really cancels the Python menu.
    menu.choose = 1
    current(found, view.COMMODITY)
    QTest.keyClick(found.table, Qt.Key.Key_Enter)
    assert calls["open"] == [(SALE_ADDRESS, "Sale <A & B>", "markets")]


def test_absent_explicit_side_never_falls_back_and_neutral_zero_one_two_offers(actions: Any) -> None:
    _main, found, calls, _menu, _language, _mode = actions
    found.set_side("all")
    for sell, buy in ((False, False), (True, False), (False, True), (True, True)):
        publish(found, sell=sell, buy=buy)
        calls["open"].clear()
        calls["menus"].clear()
        for key, exists in ((view.SELL_ELSE, sell), (view.SELL_GAP, sell), (view.BUY_ELSE, buy), (view.BUY_GAP, buy)):
            current(found, key)
            QTest.keyClick(found.table, Qt.Key.Key_Return)
            assert len(calls["open"]) == int(exists)
            calls["open"].clear()
        current(found, view.SELL)  # A local sale must not force a sale elsewhere.
        QTest.keyClick(found.table, Qt.Key.Key_Enter)
        count = int(sell) + int(buy)
        assert len(calls["open"]) == int(count == 1)
        assert len(calls["menus"]) == int(count == 2)
        if count == 1:
            assert calls["open"][0][0] == (SALE_ADDRESS if sell else BUY_ADDRESS)


def test_ctrl_c_remains_neutral_with_exact_long_names_and_commodity_fallback(actions: Any) -> None:
    _main, found, calls, _menu, _language, _mode = actions
    found.set_side("all")
    displayed = publish(found, long=True)
    current(found, view.BUY_ELSE)
    QTest.keyClick(found.table, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert calls["copy"] == [displayed.best_sell("uranium").system]
    publish(found, sell=False)
    current(found, view.SELL_ELSE)
    QTest.keyClick(found.table, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert calls["copy"][-1] == "Buy <C & D>"
    publish(found, sell=False, buy=False)
    row, _col = current(found, view.COMMODITY)
    QTest.keyClick(found.table, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert calls["copy"][-1] == found.table.item(row, 0).text()
    assert calls["open"] == calls["menus"] == []


def test_named_row_menu_is_reachable_with_menu_and_shift_f10_and_preserves_exact_names(actions: Any) -> None:
    _main, found, calls, menu, _language, _mode = actions
    displayed = publish(found, long=True)
    found.set_side("all")
    expected = [
        view.menu_words(words, offer.system.replace("&", "&&"), tr(view.SIDE_WORDS[side]))
        for side, offer in (("sell", displayed.best_sell("uranium")), ("buy", displayed.best_buy("uranium")))
        for words in (view.COPY_WORDS, view.OPEN_WORDS)
    ]
    expected.append(tr("Voir les offres de vente locales"))
    for key, modifiers in (
        (Qt.Key.Key_Menu, Qt.KeyboardModifier.NoModifier),
        (Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier),
    ):
        current(found, view.BUY)
        QTest.keyClick(found.table, key, modifiers)
        assert calls["menus"][-1] == expected
    menu.choose = 2
    current(found, view.COMMODITY)
    QTest.keyClick(found.table, Qt.Key.Key_Menu)
    assert calls["copy"] == ["Buy <C & D>"]
    assert calls["open"] == []


def test_visible_copy_targets_select_and_copy_only_with_no_writes_or_requests(actions: Any) -> None:
    main, found, calls, _menu, _language, _mode = actions
    publish(found)
    writes, requests = [], []
    main._persist = lambda *args: writes.append(args)
    main._request_view = lambda *args: requests.append(args)
    main.engine.set_markets_excluded = lambda *args: writes.append(args)
    for side, columns in (
        ("sell", (view.SELL_WHERE,)),
        ("buy", (view.BUY_WHERE,)),
        ("all", (view.SELL_ELSE, view.BUY_ELSE)),
    ):
        found.set_side(side)
        writes.clear()
        for key in columns:
            row, col = current(found, key)
            index = found.table.model().index(row, col)
            target = found.copy_delegate.copy_rect(index)
            assert target.width() == 20
            assert target.height() == found.table.visualRect(index).height()
            expected = "Sale <A & B>" if key in (view.SELL_WHERE, view.SELL_ELSE) else "Buy <C & D>"
            for point in (target.topLeft(), target.bottomRight(), target.center()):
                before = len(calls["copy"])
                click(found, row, col, point=point)
                assert calls["copy"][before:] == [expected]
                assert found.table.currentColumn() == col and found.table.row_key(found.table.currentRow()) == "uranium"
            before = len(calls["copy"])
            click(found, row, col, double=True, point=target.center())
            assert calls["copy"][before:] == [expected]
            assert calls["open"] == []
            assert writes == requests == []
            assert found.table.cellWidget(row, col) is None


def test_manual_width_omits_copy_and_hit_area_together_without_changing_values(actions: Any) -> None:
    _main, found, calls, _menu, _language, _mode = actions
    publish(found)
    found.set_side("all")
    row, col = current(found, view.SELL_ELSE)
    index = found.table.model().index(row, col)
    item = found.table.item(row, col)
    original = (item.text(), item.key, item.toolTip())
    assert found.copy_delegate.copy_rect(index).width() == 20
    found.table.setColumnWidth(col, 25)
    actual_width = found.table.columnWidth(col)
    assert found.copy_delegate.copy_rect(index).isEmpty()
    rect = found.table.visualRect(index)
    click(found, row, col, point=rect.center())
    assert calls["copy"] == calls["open"] == []
    click(found, row, col, double=True, point=rect.center())
    assert calls["open"] == [(SALE_ADDRESS, "Sale <A & B>", "markets")]
    found.data["now"] = (NOW + timedelta(hours=2)).isoformat()
    found._render()
    assert found.table.columnWidth(col) == actual_width
    assert found._manual[col] == actual_width
    current(found, view.SELL_ELSE)
    item = found.table.item(found.table.currentRow(), col)
    assert (item.text(), item.key) == original[:2]
    assert found.copy_delegate.copy_rect(found.table.model().index(found.table.currentRow(), col)).isEmpty()
    found._manual.clear()
    offer = found.around.best_sell("uranium")
    found.around.sells["uranium"] = (replace(offer, price=1_234_567_890_123),)
    found._render()
    found._measure()
    assert found.copy_delegate.copy_rect(found.table.model().index(found.table.currentRow(), col)).width() == 20
    for r in range(found.table.rowCount()):
        for c in found.table.numeric:
            if found.table.isColumnHidden(c):
                continue
            shown = QStyleOptionViewItem()
            shown.initFrom(found.table)
            hint = found.table.itemDelegate().sizeHint(shown, found.table.model().index(r, c))
            assert found.table.columnWidth(c) >= hint.width()


def test_offer_aids_preserve_the_facts_and_accessible_table_help(actions: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _main, found, _calls, _menu, _language, _mode = actions
    displayed = publish(found)
    tips = []
    monkeypatch.setattr(markets_qt.QToolTip, "showText", lambda _pos, text, *_args: tips.append(text))
    for side, key in (
        ("sell", view.SELL_WHERE),
        ("buy", view.BUY_WHERE),
        ("all", view.SELL_ELSE),
        ("all", view.BUY_ELSE),
    ):
        found.set_side(side)
        row, col = current(found, key)
        index = found.table.model().index(row, col)
        target = found.copy_delegate.copy_rect(index)
        option = QStyleOptionViewItem()
        option.initFrom(found.table)
        option.rect = found.table.visualRect(index)
        event = QHelpEvent(QEvent.Type.ToolTip, target.center(), found.table.viewport().mapToGlobal(target.center()))
        assert found.copy_delegate.helpEvent(event, found.table, option, index)
        offer = (
            displayed.best_buy("uranium") if key in (view.BUY_WHERE, view.BUY_ELSE) else displayed.best_sell("uranium")
        )
        assert "&lt;" in tips[-1] and "&amp;" in tips[-1]
        tip = found.table.item(row, col).toolTip()
        assert offer.system in tip and offer.market.name in tip and "50" in tip
        assert tr(view.OFFER_OPEN_TIP) in tip
        assert found.table.accessibleDescription() == found.table.toolTip() == tr(markets_qt.TABLE_TIP)
        assert (
            tr(view.OFFER_OPEN_TIP) not in found.table.item(row, found.table.keys.index(view.SELL)).toolTip()
            if side != "buy"
            else True
        )
    publish(found, sell=False, buy=False)
    found.set_side("sell")
    row, col = current(found, view.SELL_WHERE)
    assert tr(view.OFFER_OPEN_TIP) not in found.table.item(row, col).toolTip()
    assert found.copy_delegate.copy_rect(found.table.model().index(row, col)).isEmpty()


def test_captured_menu_survives_sort_age_language_width_reflow_pending_radius_and_selection_read(actions: Any) -> None:
    main, found, calls, _menu, _language, _mode = actions
    displayed = publish(found)
    row, _col = current(found, view.SELL_GAP)
    captured = found.row_menu(row)
    found.table.sortByColumn(found.table.keys.index(view.COMMODITY), Qt.SortOrder.AscendingOrder)
    found.data["now"] = (NOW + timedelta(hours=3)).isoformat()
    i18n.install("en" if i18n.current() == "fr" else "fr")
    found._render()
    main.resize(944, 800)
    QApplication.processEvents()
    pending = []
    main._request_view = lambda *args: pending.append(args)
    found.radius = 100
    found.request_around()
    assert found.around is displayed and pending
    found.set_market(1, False)
    assert found.excluded == frozenset({1})
    assert found._selection_ui.feedback[42].phase == "reading"
    _name, compute, apply = pending[-1]
    apply(compute())
    assert found._selection_ui.feedback[42].phase == "saved"
    assert found.around is displayed and found.data["market_selection"]["revision"] == 1
    captured.actions()[0].trigger()
    captured.actions()[1].trigger()
    assert calls["copy"] == ["Sale <A & B>"]
    assert calls["open"] == [(SALE_ADDRESS, "Sale <A & B>", "markets")]


def test_stale_menus_reject_replacement_mutated_offer_side_hidden_and_removed_commodity(actions: Any) -> None:
    _main, found, calls, _menu, _language, _mode = actions
    for transition in ("replacement", "mapping", "side", "filter", "removed"):
        found.tools.filter_edit.clear()
        found.set_side("sell")
        displayed = publish(found)
        row, _col = current(found, view.SELL_WHERE)
        captured = found.row_menu(row)
        if transition == "replacement":
            found._apply_around(markets_qt._AroundResult(found._market_context(around=True), replace(displayed)))
        elif transition == "mapping":
            displayed.sells["uranium"] = (replace(displayed.best_sell("uranium"), system="Replacement"),)
        elif transition == "side":
            found.set_side("buy")
        elif transition == "filter":
            found.tools.filter_edit.setText("lithium")
        else:
            found.lines = [line for line in found.lines if line.commodity != "uranium"]
            found._render()
        captured.actions()[0].trigger()
        captured.actions()[1].trigger()
        assert calls["copy"] == calls["open"] == []
        found._compose()


def test_navigation_aba_rejects_a_cached_identical_around_and_waiting_has_no_actions(actions: Any) -> None:
    main, found, calls, _menu, _language, _mode = actions
    displayed = publish(found)
    row, _col = current(found, view.COMMODITY)
    captured = found.row_menu(row)
    main._request_view = lambda *_args: None
    main._hurry_view = lambda *_args: None
    found.show_system(99, "Other")
    found.show_system(42, "Here again")
    found._apply_here(here_result(found, main.engine.markets_here(), displayed))
    assert found.around is displayed
    captured.actions()[0].trigger()
    captured.actions()[1].trigger()
    assert calls["copy"] == calls["open"] == []
    row, _col = current(found, view.COMMODITY)
    captured = found.row_menu(row)
    found.show_waiting("Waiting")
    assert found.offers_of(row) == [] and found.row_menu(row) is None
    found.open_current()
    found.copy_where()
    captured.actions()[0].trigger()
    captured.actions()[1].trigger()
    assert calls["copy"] == calls["open"] == []


def test_render_keeps_commodity_column_sort_scroll_preferences_and_manual_width(actions: Any) -> None:
    main, found, _calls, _menu, _language, _mode = actions
    publish(found)
    line = found.lines[0]
    found.lines += [replace(line, commodity=f"synthetic_{index:02}") for index in range(40)]
    found._render()
    found.set_side("all")
    current(found, view.BUY_GAP)
    table = found.table
    col = table.keys.index(view.BUY_GAP)
    table.sortByColumn(table.keys.index(view.COMMODITY), Qt.SortOrder.AscendingOrder)
    table.setColumnWidth(col, 133)
    table.set_column_shown(table.keys.index(view.SELL_MEAN), False)
    choices = dict(table.choices)
    table.verticalScrollBar().setValue(table.verticalScrollBar().maximum())
    scroll = table.verticalScrollBar().value()
    assert scroll > 0
    found.data["now"] = (NOW + timedelta(hours=4)).isoformat()
    found._render()
    main.resize(944, 800)
    QApplication.processEvents()
    assert table.row_key(table.currentRow()) == "uranium"
    assert table.keys[table.currentColumn()] == view.BUY_GAP
    assert table.columnWidth(col) == 133 and found._manual[col] == 133
    assert table.choices == choices and table.isColumnHidden(table.keys.index(view.SELL_MEAN))
    assert table.horizontalHeader().sortIndicatorSection() == table.keys.index(view.COMMODITY)
    assert table.horizontalHeader().sortIndicatorOrder() == Qt.SortOrder.AscendingOrder
    assert table.verticalScrollBar().value() == scroll
