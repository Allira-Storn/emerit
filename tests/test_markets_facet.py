# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""La facette « Marchés » de la fiche d'un système (D234, décision 24 de la refonte), hors écran : son onglet après
« Au sol », gardé sur Ici ; la tête des marchés du système (les frais d'abord, les autres repliés, les porte-vaisseaux à
part et masqués) ; le tableau commun, ta soute marquée, trié sur la vente ici du plus cher ; « Vendre / Acheter / Tout »,
« Minerais », « Porte-vaisseaux » ; le meilleur prix ailleurs et son rayon gardé en méta ; le clic droit et Ctrl+C vers
le système du meilleur prix ailleurs ; un système sans coordonnées ; la facette en anglais. Données synthétiques, datées
depuis l'instant du test : leur fraîcheur ne dépend pas du jour où la suite tourne."""

from __future__ import annotations

import json
import re
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from emerit import i18n, terms
from emerit.app import markets_qt, markets_view, present, theme
from emerit.records import MarketItem, StationSighting
from emerit.storage import db, repo
from tests.conftest import commodity
from tests.test_here_screen import (
    NOW,
    window,  # noqa: F401
)
from tests.test_message_lang import ACCENTED, DECIMAL_COMMA, FRENCH_WORDS

TOWN, TOWN_NAME = 5000, "Copper Town"  # loin de Twin (x = 0) : seuls ses voisins sont ailleurs
NEXT, FAR, BLANK = 5001, 5002, 5003
CARRIER_ID = 3_700_099_001


def _stamp(hours_ago: float) -> str:
    return (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _station(conn: Any, market_id: int, address: int, system: str, name: str, pad: str, dist: float) -> None:
    repo.upsert_station(
        conn,
        StationSighting(
            market_id,
            address,
            system,
            name,
            "Outpost",
            None,
            dist,
            None,
            None,
            False,
            False,
            _stamp(2),
            "eddn",
            max_pad=pad,
        ),  # fmt: skip
    )


def _prices(conn: Any, market_id: int, system: str, name: str, items: list[MarketItem], hours_ago: float) -> None:
    repo.upsert_market(conn, market_id, system, name, market_id == CARRIER_ID, _stamp(hours_ago), "eddn")
    repo.record_market_observations(conn, market_id, _stamp(hours_ago), None, "eddn", items, None)


def _seed(window: Any, *, tritium_price: int = 45_000) -> None:  # noqa: F811
    """Copper Town : Ore Dock (frais), Tin Yard (frais, pad M), Rust Hall (relevé de 40 jours), Small Stop (pad S),
    le porte-vaisseaux QAFC ; Iron Gate à 12 AL, Lead Cross à 40 AL ; Blank Space sans coordonnées. Ta soute : 196 t de
    platine et 8 t de cuivre."""
    conn = db.connect(window.engine.settings.db_path)
    try:
        repo.upsert_system(conn, TOWN, TOWN_NAME, 500.0, 0.0, 0.0, _stamp(1))
        _station(conn, 51, TOWN, TOWN_NAME, "Ore Dock", "L", 400.0)
        _prices(
            conn, 51, TOWN_NAME, "Ore Dock",
            [MarketItem("platinum", 250_000, 0, 300, 0), MarketItem("gold", 50_000, 0, 1000, 0),
             MarketItem("tritium", tritium_price, 50_000, 0, 2000)],
            3,
        )  # fmt: skip
        _station(conn, 52, TOWN, TOWN_NAME, "Tin Yard", "M", 1200.0)
        _prices(conn, 52, TOWN_NAME, "Tin Yard", [MarketItem("platinum", 260_000, 0, 20, 0)], 5)
        _station(conn, 53, TOWN, TOWN_NAME, "Rust Hall", "L", 900.0)
        _prices(conn, 53, TOWN_NAME, "Rust Hall", [MarketItem("osmium", 200_000, 0, 50, 0)], 40 * 24)
        repo.set_station_faction(conn, 53, "InfrastructureFailure", None, _stamp(48))
        _station(conn, 54, TOWN, TOWN_NAME, "Small Stop", "S", 100.0)
        _prices(conn, 54, TOWN_NAME, "Small Stop", [MarketItem("platinum", 300_000, 0, 50, 0)], 2)
        _prices(conn, CARRIER_ID, TOWN_NAME, "QAFC", [MarketItem("platinum", 500_000, 0, 999, 0)], 1)
        repo.upsert_system(conn, NEXT, "Iron Gate", 512.0, 0.0, 0.0, _stamp(1))
        _station(conn, 61, NEXT, "Iron Gate", "Gate Port", "L", 50.0)
        _prices(
            conn, 61, "Iron Gate", "Gate Port",
            [MarketItem("platinum", 270_000, 0, 800, 0), MarketItem("tritium", 40_000, 47_000, 0, 60)],
            6,
        )  # fmt: skip
        repo.upsert_system(conn, FAR, "Lead Cross", 540.0, 0.0, 0.0, _stamp(1))
        _station(conn, 71, FAR, "Lead Cross", "Cross Port", "M", 80.0)
        _prices(conn, 71, "Lead Cross", "Cross Port", [MarketItem("platinum", 290_000, 0, 40, 0)], 8)
        repo.upsert_system(conn, BLANK, "Blank Space", None, None, None, _stamp(1))
        _station(conn, 81, BLANK, "Blank Space", "Blank Port", "L", 10.0)
        _prices(conn, 81, "Blank Space", "Blank Port", [MarketItem("gold", 51_000, 0, 10, 0)], 1)
        for key, mean in (("platinum", 200_000), ("tritium", 50_000), ("gold", 45_000)):
            conn.execute("INSERT OR REPLACE INTO commodity_means VALUES (?, ?, ?)", (key, mean, _stamp(1)))
    finally:
        conn.close()
    cargo = {"timestamp": _stamp(0), "event": "Cargo", "Vessel": "Ship", "Count": 204,
             "Inventory": [{"Name": "platinum", "Count": 196, "Stolen": 0}, {"Name": "copper", "Count": 8, "Stolen": 0}]}  # fmt: skip
    Path(window.engine.settings.journal_dir, "Cargo.json").write_text(json.dumps(cargo), encoding="utf-8")
    window.engine.live.feed_events([{"timestamp": _stamp(0), "event": "Cargo", "Vessel": "Ship", "Count": 204}])


def _open(window: Any, address: int = TOWN, name: str = TOWN_NAME) -> markets_qt.MarketsPanel:  # noqa: F811
    window.open_system(address, name, facet="markets")
    return window.consulted.markets_panel


def _headers(panel: markets_qt.MarketsPanel) -> list[str]:
    table = panel.table
    return [table.horizontalHeaderItem(c).text() for c in range(table.columnCount()) if not table.isColumnHidden(c)]


def _rows(panel: markets_qt.MarketsPanel) -> list[list[str]]:
    table = panel.table
    shown = [c for c in range(table.columnCount()) if not table.isColumnHidden(c)]
    return [[table.item(r, c).text() for c in shown] for r in range(table.rowCount()) if not table.isRowHidden(r)]


def _row(panel: markets_qt.MarketsPanel, key: str) -> int:
    return next(r for r in range(panel.table.rowCount()) if panel.table.row_key(r) == key)


def _value(panel: markets_qt.MarketsPanel, key: str, column: str) -> Any:
    """La cellule d'une marchandise dans une colonne (par la clé de la colonne)."""
    return panel.table.item(_row(panel, key), panel._shown[1].index(column))


def _chip(panel: markets_qt.MarketsPanel, market_id: int) -> Any:
    """Market identity survives translated role glyphs and pending feedback."""
    return next(widget for widget in panel._chips if widget.property("market_id") == market_id)


def test_the_markets_facet_comes_after_on_the_ground_and_is_kept_on_here(window: Any) -> None:  # noqa: F811
    assert present.SHEET_FACETS[-2:] == ("ground", "markets")
    bar = window.here.facet_bar
    assert [bar.tabText(i) for i in range(bar.count())][-2:] == ["Au sol", "Marchés"]
    assert bar.tabToolTip(bar.count() - 1).startswith("Les marchés de ce système")
    window.here.show_facet("markets")
    assert window.here.facet() == "markets" and window.here.facet_stack.currentWidget() is window.here.markets_panel
    assert window._ui_state("here_facet") == "markets"


def test_the_facet_shows_the_markets_here_then_the_best_price_elsewhere(window: Any) -> None:  # noqa: F811
    _seed(window)
    panel = _open(window)
    assert window.consulted.facet() == "markets"
    thin = i18n.THIN_SPACE
    # « Vendre » au départ : ce que les stations d'ici achètent et ta soute, la vente ici du plus cher ; l'ailleurs, à
    # 50 AL, à la suite
    assert _headers(panel) == [
        "Marchandise", "Soute", "Vente ici (prix relevé)", "Vente estimée", "Âge", "Acheteur", "Emplacement", "Demande", "Moy. gal.", "Écart moy.",
        "Ailleurs", "Écart", "Où", "Distance", "Demande ailleurs", "Âge ailleurs",
    ]  # fmt: skip
    rows = _rows(panel)
    # An older, higher bid precedes a newer, lower one. Cargo without a bid stays visible at the end.
    assert [row[0] for row in rows] == [commodity(k) for k in ("platinum", "osmium", "gold", "tritium", "copper")]
    platinum = rows[_row(panel, "platinum")]
    # ni le pad S, ni le porte-vaisseaux : Tin Yard, le plus offrant où ton vaisseau se pose
    assert platinum[1:10] == [
        "196 t",
        f"260{thin}000",
        "-",
        "5 h",
        "Tin Yard",
        "Non relevé",
        "20 t",
        f"200{thin}000",
        f"+30{thin}%",
    ]
    assert platinum[10:16] == [f"290{thin}000", f"+12{thin}%", "Lead Cross · Cross Port", "40,0 AL", "40 t", "8 h"]
    gap = _value(panel, "platinum", markets_view.SELL_GAP)
    assert gap.foreground().color().name() == theme.color("ok")
    assert "Pour tes 196 t : 5,9 M cr de plus qu'ici." in _value(panel, "platinum", markets_view.SELL_ELSE).toolTip()
    # aucun relevé frais : le plus récent, ancien, en gris
    assert _value(panel, "osmium", markets_view.SELL_AGE).text() == "ancien · 40 j"
    assert _value(panel, "osmium", markets_view.SELL).foreground().color().name() == theme.color("muted")
    # ton cuivre, que personne ne cote ici ni autour
    copper = rows[_row(panel, "copper")]
    assert copper[:4] == [commodity("copper"), "8 t", "-", "-"] and copper[10] == "-"
    assert panel.status.text().startswith("pad M, relevés de moins de 30 j · calculé ")
    assert "Aucune requête réseau" in panel.status.toolTip()
    # les cotes de chaque station en infobulle de la vente ici, la retenue en tête
    sell = _value(panel, "platinum", markets_view.SELL).toolTip().splitlines()
    assert sell[:3] == [
        "Cotes de vente ici (la retenue en tête) :",
        f"Tin Yard (M, 1{thin}200 sl) : 260{thin}000 cr/t, demande 20 t, 5 h · {NOW - timedelta(hours=5):%d/%m/%Y %H:%M} UTC",
        f"Ore Dock (L, 400 sl) : 250{thin}000 cr/t, demande 300 t, 3 h · {NOW - timedelta(hours=3):%d/%m/%Y %H:%M} UTC",
    ]
    idx = panel.table.keys.index(markets_view.SELL_ESTIMATE)
    for order in (markets_qt.Qt.SortOrder.AscendingOrder, markets_qt.Qt.SortOrder.DescendingOrder):
        panel.table.sortByColumn(idx, order)
        values = [panel.table.item(r, idx).key for r in range(panel.table.rowCount())]
        prices = [v for v in values if v is not None]
        assert prices and len(prices) < len(values)
        assert values == sorted(prices, reverse=order == markets_qt.Qt.SortOrder.DescendingOrder) + [None] * (
            len(values) - len(prices)
        )


@pytest.mark.parametrize(("demand", "bracket"), [(None, None), (0, 0), (0, 1)])
def test_fixed_sale_quotes_agree_here_around_and_on_the_ground(window: Any, demand: int | None, bracket: int | None):  # noqa: F811
    _seed(window)
    conn = db.connect(window.engine.settings.db_path)
    try:
        for market_id, system, station, price in (
            (51, TOWN_NAME, "Ore Dock", 288_000),
            (61, "Iron Gate", "Gate Port", 299_000),
        ):
            _prices(conn, market_id, system, station, [MarketItem("platinum", price, 310_000, demand, 0, bracket)], 1)
    finally:
        conn.close()
    panel = _open(window)
    panel.tools.filter_edit.setText(commodity("platinum"))
    local = _value(panel, "platinum", markets_view.SELL)
    assert local.text() == markets_view.price(288_000)
    assert _value(panel, "platinum", markets_view.BUYER).text() == "Ore Dock"
    assert window.engine.ground_view(TOWN)["system_prices"]["platinum"] == {"station": "Ore Dock", "price": 288_000}
    assert _value(panel, "platinum", markets_view.SELL_ELSE).text() == markets_view.price(299_000)
    assert _value(panel, "platinum", markets_view.SELL_WHERE).text() == "Iron Gate · Gate Port"
    assert "56,4 M cr" in _value(panel, "platinum", markets_view.HOLD).toolTip()  # All 196 t.
    for key in (markets_view.DEMAND, markets_view.SELL_VOLUME):
        assert _value(panel, "platinum", key).text() == ("0 t" if demand == 0 else "inconnue")
    assert panel.zero_demand_note.isHidden() == (demand is None)
    if demand == 0:
        assert "marchandises achetées" in panel.zero_demand_note.text()
    panel.side_buttons["buy"].click()
    assert panel.zero_demand_note.isHidden() and _rows(panel) == []


def test_tabbing_to_prices_keeps_the_zero_demand_note_in_view_at_short_height(window: Any) -> None:  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    # Keep the zero-demand quote in the visible top rows of the price-sorted table.
    _seed(window, tritium_price=275_000)
    window.timer.stop()
    window.setFixedSize(944, 600)
    window.show()
    window.open_system(TOWN, TOWN_NAME, facet="ground", allow_enrichment=False)
    QApplication.processEvents()
    bar = window.consulted.facet_bar
    bar.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(bar, Qt.Key.Key_Right)
    panel = window.consulted.markets_panel
    assert window.consulted.facet() == "markets"

    # Traverse the real focus chain. The outer sheet scrolls its controls into view at this height.
    visited = set()
    while (focused := QApplication.focusWidget()) is not panel.table:
        assert focused is not None and focused not in visited
        visited.add(focused)
        QTest.keyClick(focused, Qt.Key.Key_Tab)
        QApplication.processEvents()
    QApplication.processEvents()
    note = panel.zero_demand_note
    assert note.isVisible() and note.geometry().bottom() < panel.table.geometry().top()
    assert note.visibleRegion().boundingRect().height() >= note.heightForWidth(note.width()) > 0
    price = _value(panel, "tritium", markets_view.SELL)
    assert price.text() == markets_view.price(275_000)
    assert panel.table.viewport().visibleRegion().contains(panel.table.visualItemRect(price).center())


def test_the_head_lists_fresh_markets_and_folds_the_others(window: Any) -> None:  # noqa: F811
    _seed(window)
    panel = _open(window)
    texts = [w.text() for w in panel._chips]
    assert texts[:4] == [
        "4 marchés relevés · Stations…",  # frais ou non, sans le porte-vaisseaux masqué
        "✓ Ore Dock · L · 400 sl · 3 h",
        f"✓ Tin Yard · M · 1{i18n.THIN_SPACE}200 sl · 5 h",
        "▸ 2 autres",
    ]
    assert texts[4:] == ["1 porte-vaisseaux masqué"]
    assert panel.old_toggle is not None and "plus de 30 j" in panel.old_toggle.toolTip()
    panel.old_toggle.click()
    texts = [w.text() for w in panel._chips]
    assert texts[3] == "▾ 2 autres" and texts[4].startswith("✓ Rust Hall · L · 900 sl · ancien · 40 j")
    assert texts[5].startswith("Small Stop · S · 100 sl") and texts[5].endswith(" · pad trop petit")
    assert window._ui_state("markets_old") == "1"


def test_the_carriers_are_apart_and_hidden_until_you_show_them(window: Any) -> None:  # noqa: F811
    _seed(window)
    panel = _open(window)
    assert panel.carriers_box.isEnabled() and panel.carriers_box.text() == "Porte-vaisseaux (1)"
    panel.carriers_box.setChecked(True)
    assert window._ui_state("markets_carriers") == "1"
    texts = [w.text() for w in panel._chips]
    assert texts[0] == "5 marchés relevés · Stations…" and texts[-1].startswith("✓ QAFC (PV) · ? · ? · 1 h")
    assert "1 porte-vaisseaux masqué" not in texts
    platinum = _rows(panel)[_row(panel, "platinum")]
    assert platinum[2:6] == [f"260{i18n.THIN_SPACE}000", "-", "5 h", "Tin Yard"]
    assert "QAFC (PV)" in _value(panel, "platinum", markets_view.SELL).toolTip()
    # jamais ailleurs : le meilleur prix autour reste celui d'une station
    assert _value(panel, "platinum", markets_view.SELL_WHERE).text() == "Lead Cross · Cross Port"
    panel.carriers_box.setChecked(False)
    assert _value(panel, "platinum", markets_view.BUYER).text() == "Tin Yard"


def test_a_click_on_a_market_leaves_it_out_of_the_table_and_the_choice_is_kept(window: Any) -> None:  # noqa: F811
    """D243 (l'auteur, le 07/10/2026 : « On devrait pouvoir sélectionner / déselectionner les marchés utilisés par le
    tableau dans l'onglet marchés du système. Ils ressemblent d'ailleurs à des boutons. ») : un clic sur Tin Yard
    l'écarte, barré ; le platine se vend alors au mieux à Ore Dock, la saisie au sol suit, et le choix reste pour Copper
    Town ; « Reprendre » remet tout. Small Stop, où ton vaisseau ne se pose pas, n'est pas une pastille."""
    _seed(window)
    panel = _open(window)
    tin, ore = _chip(panel, 52), _chip(panel, 51)
    assert isinstance(tin, markets_qt.QToolButton) and tin.isCheckable() and tin.isChecked() and ore.isChecked()
    assert tin.toolTip().endswith(
        "Un clic : l'écarter du tableau et du meilleur prix de la saisie « Au sol » ; ton choix est gardé pour ce système"
    )
    assert panel.restore_button is None
    tin.click()
    assert window.engine.flush_writes(10)
    assert _value(panel, "platinum", markets_view.SELL).text() == f"250{i18n.THIN_SPACE}000"
    assert _value(panel, "platinum", markets_view.BUYER).text() == "Ore Dock"
    tin = _chip(panel, 52)
    assert not tin.isChecked() and tin.font().strikeOut()
    assert tin.toolTip().endswith("Écarté du tableau : un clic le reprend")
    assert panel.restore_button is not None and panel.restore_button.text() == "Reprendre 1 marché écarté"
    assert window._ui_state("markets_excluded") == '{"5000":[52]}'
    # la dépendance se lit là où elle agit : l'infobulle du prix ici, et la saisie « Au sol », qui suit
    sell = _value(panel, "platinum", markets_view.SELL).toolTip()
    assert sell.splitlines()[-1] == "Sans les marchés que tu as écartés : Tin Yard"
    view = window.engine.ground_view(TOWN)
    assert view["system_prices"]["platinum"]["station"] == "Ore Dock" and view["excluded_markets"] == ["Tin Yard"]
    # un autre système, puis Copper Town de nouveau : ton choix est resté
    _open(window, NEXT, "Iron Gate")
    assert panel.excluded == frozenset()
    _open(window)
    assert panel.excluded == frozenset({52}) and _value(panel, "platinum", markets_view.BUYER).text() == "Ore Dock"
    # dépliés, les marchés où ton vaisseau ne se pose pas ne sont pas des pastilles ; l'ancien, si
    panel.old_toggle.click()
    small = next(w for w in panel._chips if w.text().startswith("Small Stop"))
    rust = _chip(panel, 53)
    assert not isinstance(small, markets_qt.QToolButton) and isinstance(rust, markets_qt.QToolButton)
    panel.restore_button.click()
    assert window.engine.flush_writes(10)
    assert _value(panel, "platinum", markets_view.BUYER).text() == "Tin Yard" and panel.restore_button is None
    assert window._ui_state("markets_excluded") == "{}"
    # « Acheter » : Ore Dock, le seul vendeur, écarté ; la phrase le dit, et comment le reprendre
    panel.side_buttons["buy"].click()
    _chip(panel, 51).click()
    assert _rows(panel) == [] and panel.empty.text() == (
        "Aucune station d'ici ne vend de marchandise. 1 marché écarté n'y compte pas : un clic sur lui, en tête, le"
        " reprend."
    )


def test_sell_buy_all_and_ores(window: Any) -> None:  # noqa: F811
    _seed(window)
    panel = _open(window)
    panel.side_buttons["buy"].click()
    assert panel.side == "buy" and window._ui_state("markets_side") == "buy"
    thin = i18n.THIN_SPACE
    assert _headers(panel)[:8] == [
        "Marchandise",
        "Achat ici",
        "Âge",
        "Vendeur",
        "Emplacement",
        "Stock",
        "Moy. gal.",
        "Écart moy.",
    ]
    rows = _rows(panel)
    assert [row[0] for row in rows] == [commodity("tritium")]  # la seule qu'une station d'ici vend
    assert rows[0][1:6] == [f"50{thin}000", "3 h", "Ore Dock", "Non relevé", f"2{thin}000"]
    # le moins cher autour : 3 000 de moins par tonne à Iron Gate
    assert rows[0][8:11] == [f"47{thin}000", f"{i18n.MINUS}6{thin}%", "Iron Gate · Gate Port"]
    panel.side_buttons["all"].click()
    headers = _headers(panel)
    assert headers[-4:] == ["Vente ailleurs", "Écart vente", "Achat ailleurs", "Écart achat"]
    assert [panel.table.row_key(r) for r in range(panel.table.rowCount())] == [
        "platinum",
        "osmium",
        "gold",
        "tritium",
        "copper",
    ]
    panel.scope_box.setCurrentIndex(panel.scope_box.findData("ores"))
    assert window._ui_state(markets_qt.SCOPE_KEY) == "ores"
    assert {row[0] for row in _rows(panel)} == {
        commodity(k) for k in ("platinum", "gold", "osmium", "copper", "tritium")
    }
    panel.side_buttons["sell"].click()
    assert _headers(panel)[2] == "Vente ici (prix relevé)"
    # le tri choisi d'un côté le reste pendant la session ; le défaut : la vente ici, du plus cher
    panel.table.sortByColumn(0, markets_qt.Qt.SortOrder.AscendingOrder)
    panel.side_buttons["buy"].click()
    panel.side_buttons["sell"].click()
    assert panel.table.horizontalHeader().sortIndicatorSection() == 0


def test_the_radius_is_kept_and_changes_the_search(window: Any) -> None:  # noqa: F811
    _seed(window)
    panel = _open(window)
    panel.radius_box.setCurrentIndex(0)  # 25 AL
    assert panel.radius == 25 and window._ui_state("markets_radius") == "25"
    platinum = _rows(panel)[_row(panel, "platinum")]
    assert _headers(panel)[10] == "Ailleurs"
    assert platinum[10:14] == [f"270{i18n.THIN_SPACE}000", f"+4{i18n.THIN_SPACE}%", "Iron Gate · Gate Port", "12,0 AL"]
    # « Recalculer » refait le calcul
    before = panel.around
    panel.recompute.click()
    assert panel.around is not before and panel.around.radius == 25


def test_the_row_menu_and_ctrl_c_lead_to_the_best_system_elsewhere(window: Any) -> None:  # noqa: F811
    from PySide6.QtWidgets import QApplication

    _seed(window)
    panel = _open(window)
    row = _row(panel, "platinum")
    menu = panel.row_menu(row)
    assert [a.text() for a in menu.actions()] == [
        "Copier « Lead Cross »",
        "Ouvrir les marchés de Lead Cross",
        "Voir les offres de vente locales",
    ]
    panel.table.selectRow(row)
    panel.copy_where()
    assert QApplication.clipboard().text() == "Lead Cross"
    menu.actions()[1].trigger()
    assert window.consulted.guide_system_name == "Lead Cross" and window.consulted.facet() == "markets"
    assert window.consulted.here_origin.text().startswith("← ")
    window.go_back()
    assert window.consulted.guide_system_name == TOWN_NAME
    # « Tout » : les deux côtés au menu
    panel.side_buttons["all"].click()
    texts = [a.text() for a in panel.row_menu(_row(panel, "tritium")).actions()]
    # « Tout » : le côté de chaque offre est dit, même seule
    assert texts == [
        "Vendre : Copier « Iron Gate »",
        "Vendre : Ouvrir les marchés de Iron Gate",
        "Acheter : Copier « Iron Gate »",
        "Acheter : Ouvrir les marchés de Iron Gate",
        "Voir les offres de vente locales",
    ]
    texts = [a.text() for a in panel.row_menu(_row(panel, "platinum")).actions()]
    assert texts == [
        "Vendre : Copier « Lead Cross »",
        "Vendre : Ouvrir les marchés de Lead Cross",
        "Voir les offres de vente locales",
    ]
    # une ligne sans meilleur prix ailleurs
    texts = [a.text() for a in panel.row_menu(_row(panel, "copper")).actions()]
    assert texts == ["Aucun meilleur prix ailleurs pour cette ligne"]


def test_local_bids_keep_another_buyers_estimate_and_reject_an_obsolete_menu(window, monkeypatch):  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QTextBrowser

    _seed(window)
    conn = db.connect(window.engine.settings.db_path)
    try:
        _prices(conn, 51, TOWN_NAME, "Ore Dock", [MarketItem("osmium", 180_000, 0, 60, 0)], 3)
    finally:
        conn.close()
    panel = _open(window)
    panel.around = None
    panel._render()
    buyer = _value(panel, "osmium", markets_view.BUYER)
    sale = _value(panel, "osmium", markets_view.SELL)
    cell = _value(panel, "osmium", markets_view.SELL_ESTIMATE)
    estimate = panel.data["sale_estimates"][53, "osmium"]
    amount = "≈ " + i18n.interface().quantity(estimate["sell_price"])
    assert buyer.text() == "Ore Dock" and sale.key == 180_000 and cell.key is None
    tip = sale.toolTip()
    offers = tip.splitlines()
    assert "Ore Dock" in offers[1] and amount not in offers[1]
    assert "Rust Hall" in offers[2] and amount in offers[2]
    assert "Ore Dock" in cell.toolTip() and amount in cell.toolTip()

    monkeypatch.setattr(window, "_request_view", lambda *args: pytest.fail("Reading the table should be enough"))
    captured = panel.row_menu(_row(panel, "osmium")).actions()[-1]
    captured.trigger()
    dialog = panel._local_offers_dialog
    assert dialog is not None and TOWN_NAME in dialog.windowTitle()
    reader = dialog.findChild(QTextBrowser)
    assert reader.toPlainText() == tip
    panel.data["sale_estimates"] = {(53, "osmium"): {**estimate, "observed_at": _stamp(1)}}
    panel._render()
    assert amount not in _value(panel, "osmium", markets_view.SELL).toolTip()
    assert reader.toPlainText() == _value(panel, "osmium", markets_view.SELL).toolTip()
    QTest.keyClick(reader, Qt.Key.Key_Escape)
    QApplication.processEvents()
    assert panel._local_offers_dialog is None
    captured.trigger()
    assert panel._local_offers_dialog is None


def test_a_system_without_coordinates_shows_its_markets_without_elsewhere(window: Any) -> None:  # noqa: F811
    _seed(window)
    panel = _open(window, BLANK, "Blank Space")
    assert panel.status.text() == "position du système inconnue : pas de recherche autour"
    assert not panel.recompute.isEnabled()
    assert "Vente estimée" not in _headers(panel) and _headers(panel)[-1] == "Écart moy."  # No nearby columns.
    assert _value(panel, "gold", markets_view.SELL).text() == f"51{i18n.THIN_SPACE}000"
    assert _value(panel, "platinum", markets_view.HOLD).text() == "196 t"
    assert _value(panel, "platinum", markets_view.SELL).text() == "-"


def test_the_facet_speaks_english(window: Any) -> None:  # noqa: F811
    _seed(window)
    i18n.install("en")
    terms.install("en")
    try:
        panel = _open(window)
        panel.carriers_box.setChecked(True)
        panel.old_toggle.click()
        _chip(panel, 53).click()  # excluded (D243)
        assert _headers(panel)[:3] == ["Commodity", "Hold", "Sell here (observed price)"]
        estimate_column = panel.table.keys.index(markets_view.SELL_ESTIMATE)
        assert panel.table.horizontalHeaderItem(estimate_column).text() == "Estimated sale price"
        assert panel.table.isColumnHidden(estimate_column)
        assert _headers(panel)[9] == "Elsewhere"
        texts = _headers(panel) + [panel.status.text(), panel.status.toolTip()]
        texts += [w.text() for w in panel._chips] + [w.toolTip() for w in panel._chips]
        assert panel.restore_button is not None and panel.restore_button.text() == "Restore 1 excluded market"
        texts += [english.tr(markets_view.RESTORE_TIP) for english in (i18n.lang("en"),)]
        texts += [i18n.lang("en").ntr(*markets_view.EXCLUDED_NOTE, 2).format(2)]
        table = panel.table
        for r in range(table.rowCount()):
            for c in range(table.columnCount()):
                item = table.item(r, c)
                texts += [item.text(), item.toolTip()]
        for c in range(table.columnCount()):
            texts.append(table.horizontalHeaderItem(c).toolTip())
        texts += [a.text() for a in panel.row_menu(_row(panel, "platinum")).actions()]
        english = i18n.lang("en")
        texts += [english.tr(words) for words in markets_view.SIDE_WORDS.values()]
        texts += [english.tr(words) for words in markets_view.SIDE_TIPS.values()]
        texts += [english.tr(words) for words in (markets_qt.ORES_WORDS, markets_qt.ORES_TIP, markets_qt.RADIUS_TIP)]
        texts += [
            english.tr(words) for words in (markets_qt.CARRIERS_TIP, markets_qt.RECOMPUTE_TIP, markets_qt.FILTER_TIP)
        ]
        assert any(t.startswith("✓ QAFC (carrier) ·") for t in texts)
        assert any(t.startswith("✓ Ore Dock · L · 400 ls · 3 h") for t in texts)
        found = []
        for text in texts:
            text = re.sub(r"\d,\d{3}", "", text)
            found += [m.group(0) for p in (ACCENTED, FRENCH_WORDS, DECIMAL_COMMA) for m in p.finditer(text)]
        assert found == [], (found, [t for t in texts if t])
    finally:
        i18n.install("fr")
        terms.install("fr")


def test_cold_market_prices_can_arrive_while_the_system_guide_is_still_reading(window, monkeypatch):  # noqa: F811
    _seed(window)
    held = []
    request = window._request_view

    def hold_guide(name, compute, apply):
        if name == "consulted:guide":
            held.append((compute, apply))
        else:
            request(name, compute, apply)

    monkeypatch.setattr(window, "_request_view", hold_guide)
    panel = _open(window)
    owner = window.consulted
    assert held and owner._loading[0] == TOWN
    assert panel.data is not None and panel.data["address"] == TOWN and _row(panel, "platinum") >= 0
    assert owner._visible_data_admission() == (None, None) or owner.guide_address != TOWN
    original = list(held)
    owner.show_facet("rules")
    assert held == original
    compute, receive = held[-1]
    packet = compute()
    assert not packet["activity_history_deferred"]
    receive(packet)
    assert owner._loading is None and owner.guide_address == TOWN and not owner._guide_without_history
    assert _row(panel, "platinum") >= 0
    if owner.activity_selector.pages:
        owner.activity_selector.choose(next(iter(owner.activity_selector.pages)))
    assert owner.facet_texts["rules"].toPlainText().strip()


def test_cold_market_requires_a_confirmed_selection_before_reading_prices(window, monkeypatch):  # noqa: F811
    _seed(window)
    window._market_selection_stamp = None
    monkeypatch.setattr(window.engine, "initial_market_selection_stamp", lambda: ("invalid", None))
    calls = []
    original = window.engine.markets_here

    def read(*args, **kwargs):
        calls.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(window.engine, "markets_here", read)
    panel = _open(window)
    assert window._market_strict_verification_required and panel.data is None and not calls
