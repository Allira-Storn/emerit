# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Recorded station bodies stay attached to their quote and visible with old column preferences."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from emerit import i18n, market_selection, markets, terms
from emerit.app import markets_view as view
from emerit.records import MarketItem, StationSighting
from emerit.storage import repo
from tests.conftest import ensure_windows_fonts

NOW = datetime(2026, 10, 7, 12, tzinfo=UTC)
STAMP = "2026-10-07T11:00:00Z"


def here_result(panel: Any, here: dict[str, Any], cached: markets.Around | None = None) -> Any:
    """Fabricate a current typed receipt for fixtures that do not schedule a market read."""
    from emerit.app.markets_qt import _HereResult

    return _HereResult(panel._market_context(), here, panel._market_context(around=True), cached)


def data() -> dict[str, Any]:
    stations = [
        markets.Market(1, "Surface Port", "CraterPort", "L", 420, body="Synthetic 3 a", seen_at=STAMP),
        markets.Market(2, "Orbital Hub", "Coriolis", "L", 680, body="Synthetic 6", seen_at=STAMP),
        markets.Market(3, "Unknown Port", "Outpost", "L", 900, seen_at=STAMP),
    ]
    listings = [
        markets.Listing(1, "uranium", 9000, 6000, 100, 500, seen_at=STAMP),
        markets.Listing(2, "uranium", 8000, 4000, 100, 500, seen_at=STAMP),
        markets.Listing(3, "lithium", 3500, 2000, 100, 500, seen_at=STAMP),
    ]
    return {
        "address": 42,
        "markets": stations,
        "listings": listings,
        "now": NOW.isoformat(),
        "max_age_hours": 720,
        "required_pad": "L",
        "hold": {"uranium": 10},
        "position": (1.0, 2.0, 3.0),
        "means": {"uranium": 6000, "lithium": 2500},
    }


def around() -> markets.Around:
    station = markets.Market(4, "Neighbour Port", "CraterPort", "L", 840, body="Neighbour 2", seen_at=STAMP)
    sells = {
        key: (markets.Offer(key, price, 800, station, 43, "Neighbour", 12, STAMP),)
        for key, price in (("uranium", 10000), ("lithium", 4000))
    }
    buys = {
        key: (markets.Offer(key, price, 800, station, 43, "Neighbour", 12, STAMP),)
        for key, price in (("uranium", 3500), ("lithium", 1800))
    }
    return markets.Around(42, 50, "L", 720, NOW.isoformat(), 0.1, 1, 1, 2, sells, buys)


@pytest.mark.parametrize("language", ["fr", "en"])
def test_locations_follow_the_retained_buyer_and_seller(language: str) -> None:
    i18n.install(language)
    try:
        found = data()
        lines = markets.board(found["markets"], found["listings"], now=NOW, max_age_hours=720, required_pad="L")
        for side in view.SIDES:
            shown = view.table(lines, None, side=side, ores=True, means={}, now=NOW, max_age_hours=720)
            rows = {row["key"]: dict(zip(shown["columns"], row["cells"], strict=True)) for row in shown["rows"]}
            assert set(rows) == {"uranium", "lithium"}
            expected = (
                ("Sur Synthetic 3 a", "Autour de Synthetic 6", "Non relevé")
                if language == "fr"
                else ("On Synthetic 3 a", "Orbiting Synthetic 6", "Not recorded")
            )
            for column, text in ((view.SELL_LOCATION, expected[0]), (view.BUY_LOCATION, expected[1])):
                if column in shown["columns"]:
                    assert rows["uranium"][column][0] == text
                    assert text in rows["uranium"][column][2]
                    assert rows["lithium"][column][0] == expected[2]
                    assert shown["columns"].index(column) not in shown["numeric"]
            if side == "all":
                assert view.header(view.SELL_LOCATION, side) != view.header(view.BUY_LOCATION, side)
    finally:
        i18n.install("fr")


def test_unknown_type_does_not_invent_an_orbit_and_missing_quotes_have_no_location() -> None:
    assert view.market_location(markets.Market(1, "Port", body="Synthetic 3")) == "Synthetic 3"
    assert view.market_location(markets.Market(1, "Port", "UnclassifiedStation", body="Synthetic 3")) == "Synthetic 3"
    assert view.location_cell(None, NOW) == ["-", None, None, None]
    market = markets.Market(1, "Old Port", "CraterPort", body="Synthetic 4")
    quote = markets.Quote(market, 10, 1, "2026-01-01T00:00:00Z", False)
    assert view.location_cell(quote, NOW)[3] == "muted"
    assert "Sur Synthetic 4" in view.market_tip(market, NOW, "L")


def test_recorded_station_body_reaches_the_market_view(conn: Any) -> None:
    conn.execute("BEGIN IMMEDIATE")
    repo.upsert_station(
        conn,
        StationSighting(
            42,
            99,
            "Synthetic",
            "Surface Port",
            "CraterPort",
            None,
            420,
            None,
            None,
            False,
            False,
            STAMP,
            "journal",
            max_pad="L",
            body_name="Synthetic 3 a",
        ),
    )
    repo.upsert_market(conn, 42, "Synthetic", "Surface Port", False, STAMP, "local")
    repo.record_market_observations(conn, 42, STAMP, None, "local", [MarketItem("uranium", 9000, 0, 100, 0)], None)
    conn.commit()
    stations, _listings, _silent = markets.system_markets(conn, 99, "Synthetic")
    assert stations[0].body == "Synthetic 3 a"
    assert view.market_location(stations[0]) == "Sur Synthetic 3 a"


@pytest.fixture(params=[("fr", "light"), ("en", "light"), ("fr", "dark"), ("en", "dark")])
def panel(request: pytest.FixtureRequest):
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtGui import QColor, QFont, QFontInfo, QPalette
    from PySide6.QtWidgets import QApplication, QMainWindow

    from emerit.app import markets_qt, theme
    from emerit.app.engine import _WriteHandle

    language, mode = request.param
    app = QApplication.instance() or QApplication([])
    assert app.platformName() == "offscreen"
    old_font, old_palette = app.font(), app.palette()
    if os.name == "nt":
        ensure_windows_fonts()
        app.setFont(QFont("Segoe UI", 9))
        assert QFontInfo(app.font()).family() == "Segoe UI" and QFontInfo(app.font()).pointSize() == 9
    palette = QPalette(old_palette)
    colors = theme.DARK if mode == "dark" else theme.LIGHT
    for role in (QPalette.ColorRole.Window, QPalette.ColorRole.Base, QPalette.ColorRole.Button):
        palette.setColor(role, QColor(colors.card))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        palette.setColor(role, QColor(colors.text))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(colors.stripe))
    app.setPalette(palette)
    i18n.install(language)
    terms.install(language)
    stored = {markets_qt.COLUMNS_KEY: json.dumps({view.MEAN: False, view.SELL_AGE: True})}
    main = QMainWindow()
    choice, revision = frozenset(), 0

    def here(_address=42, _name=None):
        snapshot = market_selection.Snapshot({42: choice}, revision)
        payload = data()
        payload["excluded"] = sorted(choice)
        payload["market_selection"] = {
            "system_address": 42,
            "revision": revision,
            "signature": snapshot.signature,
            "stamp": snapshot.stamp,
            "ids": sorted(choice),
            "names": sorted(station.name for station in payload["markets"] if station.market_id in choice),
            "unknown_count": 0,
        }
        return payload

    def save(address, chosen):
        nonlocal choice, revision
        choice, revision = frozenset(chosen), revision + 1
        handle = _WriteHandle()
        handle.committed = True
        handle.selection_receipt = {"system_address": address, "changed": True, "selection": here()["market_selection"]}
        handle.done.set()
        return handle

    main.engine = SimpleNamespace(
        set_markets_excluded=save, markets_here=here, settings=SimpleNamespace(required_pad="L")
    )
    main._request_view = lambda _name, compute, apply: apply(compute())
    main._ui_state = lambda key: stored.get(key)
    main._persist = lambda key, value: stored.__setitem__(key, value)
    found = markets_qt.MarketsPanel(main, lambda name: name)
    main.setCentralWidget(found)
    found.address = 42
    found._apply_here(here_result(found, here(), around()))
    main.resize(944, 620)
    main.show()
    app.processEvents()
    try:
        yield main, found, language, mode
    finally:
        main.close()
        main.deleteLater()
        QCoreApplication.sendPostedEvents(main, QEvent.Type.DeferredDelete)
        i18n.install("fr")
        terms.install("fr")
        app.setFont(old_font)
        app.setPalette(old_palette)


def item(panel: Any, commodity: str, column: str) -> Any:
    row = next(index for index in range(panel.table.rowCount()) if panel.table.row_key(index) == commodity)
    return panel.table.item(row, panel.table.keys.index(column))


def test_old_preferences_keep_new_locations_visible_at_three_widths_and_all_sides(panel: Any) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    main, found, language, _mode = panel
    app = QApplication.instance()
    for width in (944, 1520, 1920):
        main.resize(width, 620)
        app.processEvents()
        for side in view.SIDES:
            button = found.side_buttons[side]
            button.setFocus()
            QTest.keyClick(button, Qt.Key.Key_Space)
            app.processEvents()
            assert found.side == side
            assert found.table.isColumnHidden(found.table.keys.index(view.MEAN))
            for key in (view.SELL_LOCATION, view.BUY_LOCATION):
                if key in found.table.keys:
                    column = found.table.keys.index(key)
                    assert not found.table.isColumnHidden(column)
                    assert found.table.columnWidth(column) >= 90
                    found.table.scrollToItem(item(found, "uranium", key))
                    assert found.table.visualItemRect(item(found, "uranium", key)).intersects(
                        found.table.viewport().rect()
                    )
            found.scope_box.setCurrentIndex(found.scope_box.findData("ores"))
            assert {found.table.row_key(index) for index in range(found.table.rowCount())} == {"uranium", "lithium"}
    found.side_buttons["sell"].click()
    surface = "Sur Synthetic 3 a" if language == "fr" else "On Synthetic 3 a"
    orbit = "Autour de Synthetic 6" if language == "fr" else "Orbiting Synthetic 6"
    assert item(found, "uranium", view.SELL_LOCATION).text() == surface
    found.set_market(1, False)
    assert item(found, "uranium", view.SELL_LOCATION).text() == orbit
    found.set_market(1, True)
    assert item(found, "uranium", view.SELL_LOCATION).text() == surface


def test_location_column_stays_visible_when_every_body_is_missing_and_can_be_hidden_explicitly(panel: Any) -> None:
    from dataclasses import replace

    from emerit.app.markets_qt import MarketsPanel

    main, found, language, _mode = panel
    unknown = main.engine.markets_here(42)
    unknown["markets"] = [replace(station, body=None) for station in unknown["markets"]]
    found._apply_here(here_result(found, unknown))
    column = found.table.keys.index(view.SELL_LOCATION)
    assert not found.table.isColumnHidden(column)
    assert item(found, "uranium", view.SELL_LOCATION).text() == ("Non relevé" if language == "fr" else "Not recorded")
    found.table.set_column_shown(column, False)
    reopened = MarketsPanel(main, lambda name: name)
    try:
        reopened.address = 42
        reopened._apply_here(here_result(reopened, main.engine.markets_here(42), around()))
        assert reopened.table.isColumnHidden(reopened.table.keys.index(view.SELL_LOCATION))
    finally:
        reopened.deleteLater()
