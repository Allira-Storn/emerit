# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Les marchés d'un système et le meilleur prix ailleurs (D234, décision 24 de la refonte), sans fenêtre : les marchés
d'un système (ses stations, à défaut les marchés de son nom), le tableau d'une ligne par marchandise (la vente la plus
offrante, l'achat le moins cher, parmi les relevés frais, à défaut le plus récent, « ancien » ; ta soute ; les
porte-vaisseaux à part ; les marchés fermés et les pads trop petits écartés), le meilleur prix ailleurs dans un rayon
(la sphère, le pad de ton vaisseau, les relevés frais, sans porte-vaisseaux), le calcul gardé par le moteur, et ce que la
facette en dit (`markets_view`). Données synthétiques, une base temporaire."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from emerit import markets
from emerit.app import markets_view
from emerit.config import Settings
from emerit.records import MarketItem, StationSighting
from emerit.storage import db, repo, schema
from tests.conftest import commodity

NOW = datetime(2026, 10, 6, 20, 0, tzinfo=UTC)
FRESH = "2026-10-05T18:00:00Z"  # 26 h avant NOW
OLD = "2026-08-01T12:00:00Z"  # 66 jours : au-delà des 720 h
HOME, HOME_NAME = 1001, "Twin Peak"
NEAR, MID, FAR, CORNER = 1002, 1003, 1004, 1005
CARRIER_ID = 3_700_099_001  # la tranche des porte-vaisseaux (`catalog.CARRIER_MARKET_IDS`) et une étiquette pour nom


def _system(conn: sqlite3.Connection, address: int, name: str, x: float, y: float = 0.0, z: float = 0.0) -> None:
    repo.upsert_system(conn, address, name, x, y, z, FRESH)


def _station(
    conn: sqlite3.Connection,
    market_id: int,
    address: int,
    system: str,
    name: str,
    *,
    pad: str | None = "L",
    dist: float = 1000.0,
    kind: str | None = "Coriolis",
    carrier: bool = False,
    status: str | None = None,
) -> None:
    repo.upsert_station(
        conn,
        StationSighting(
            market_id=market_id,
            system_address=address,
            star_system=system,
            station_name=name,
            station_type=kind,
            landing_pads=None,
            dist_from_star_ls=dist,
            station_economy=None,
            services=None,
            is_carrier=carrier,
            is_stronghold_carrier=False,
            seen_at=FRESH,
            source="eddn",
            max_pad=pad,
        ),
    )
    if status:
        conn.execute("UPDATE stations SET status = ? WHERE market_id = ?", (status, market_id))


def _prices(
    conn: sqlite3.Connection,
    market_id: int,
    system: str,
    name: str,
    items: list[MarketItem],
    *,
    seen: str = FRESH,
    carrier: bool = False,
) -> None:
    """Les relevés d'un marché, par le chemin de la collecte (`record_market_observations`)."""
    repo.upsert_market(conn, market_id, system, name, carrier, seen, "eddn")
    repo.record_market_observations(conn, market_id, seen, None, "eddn", items, None)


def _quoted(conn: sqlite3.Connection, market_id: int, commodity: str, sell: int, *, seen: str = FRESH) -> None:
    """Une cote sans demande ni stock, comme les relevés d'avant le 26/09/2026 en gardent (la collecte n'en écrit plus
    la première ligne)."""
    conn.execute(
        "INSERT INTO market_observations (market_id, commodity, sell_price, buy_price, demand, supply, observed_at,"
        " last_confirmed_at, source, is_latest, change_kind) VALUES (?, ?, ?, 0, 0, 0, ?, ?, 'eddn', 1, 'first')",
        (market_id, commodity, sell, seen, seen),
    )


def _home(conn: sqlite3.Connection) -> None:
    """Twin Peak, le système de la fiche : sept marchés relevés et une station sans relevé."""
    _system(conn, HOME, HOME_NAME, 0.0)
    _station(conn, 11, HOME, HOME_NAME, "Alpha Port", pad="L", dist=500.0)
    _prices(
        conn, 11, HOME_NAME, "Alpha Port",
        [MarketItem("platinum", 250_000, 0, 300, 0), MarketItem("gold", 50_000, 0, 1000, 0),
         MarketItem("tritium", 45_000, 50_000, 0, 2000)],
    )  # fmt: skip
    _quoted(conn, 11, "algae", 30)  # Positive sale price even with zero demand and stock.
    _quoted(conn, 11, "bromellite", 19_040)  # cotée sans demande : la seule cote de ta bromellite
    _station(conn, 12, HOME, HOME_NAME, "Beta Hub", pad="M", dist=2000.0, kind="Outpost")
    _prices(
        conn, 12, HOME_NAME, "Beta Hub",
        [MarketItem("platinum", 260_000, 0, 20, 0), MarketItem("tritium", 44_000, 48_000, 0, 100)],
    )  # fmt: skip
    _station(conn, 13, HOME, HOME_NAME, "Gamma Outpost", pad="S", dist=800.0, kind="Outpost")
    _prices(conn, 13, HOME_NAME, "Gamma Outpost", [MarketItem("platinum", 300_000, 0, 500, 0)])
    _station(conn, 14, HOME, HOME_NAME, "Delta Base", pad="L", dist=900.0, status="UnderRepairs")
    _prices(conn, 14, HOME_NAME, "Delta Base", [MarketItem("platinum", 400_000, 0, 500, 0)])
    _station(conn, 15, HOME, HOME_NAME, "Old Station", pad="L", dist=300.0)
    _prices(conn, 15, HOME_NAME, "Old Station", [MarketItem("osmium", 200_000, 0, 50, 0)], seen=OLD)
    _station(conn, 16, HOME, HOME_NAME, "Epsilon Works", pad=None, dist=1500.0, kind="Settlement")
    _prices(conn, 16, HOME_NAME, "Epsilon Works", [MarketItem("painite", 100_000, 0, 10, 0)])
    _station(conn, 17, HOME, HOME_NAME, "Zeta Silo", pad="L", dist=1600.0)  # aucun relevé
    # le porte-vaisseaux d'escadron : un marché du nom du système, sans fiche de station
    _prices(conn, CARRIER_ID, HOME_NAME, "QAFC", [MarketItem("platinum", 500_000, 0, 999, 0)], carrier=True)


def _around(conn: sqlite3.Connection) -> None:
    """Autour de Twin Peak : Near One à 10 AL, Mid Way à 30 AL (et ce qu'on y écarte), Far Away à 60 AL, Corner dans la
    boîte de 50 AL mais à 69 AL."""
    _system(conn, NEAR, "Near One", 10.0)
    _station(conn, 21, NEAR, "Near One", "Near Port", pad="L", dist=100.0)
    _prices(
        conn, 21, "Near One", "Near Port",
        [MarketItem("platinum", 270_000, 0, 500, 0), MarketItem("tritium", 40_000, 47_000, 0, 50)],
    )  # fmt: skip
    _station(conn, 22, NEAR, "Near One", "Near Unknown Pad", pad=None)
    _prices(conn, 22, "Near One", "Near Unknown Pad", [MarketItem("platinum", 350_000, 0, 500, 0)])
    _system(conn, MID, "Mid Way", 30.0)
    _station(conn, 31, MID, "Mid Way", "Mid Port", pad="M")
    _prices(conn, 31, "Mid Way", "Mid Port", [MarketItem("platinum", 280_000, 0, 10, 0)])
    _station(conn, 32, MID, "Mid Way", "Mid Small", pad="S")
    _prices(conn, 32, "Mid Way", "Mid Small", [MarketItem("platinum", 290_000, 0, 10, 0)])
    _station(conn, 33, MID, "Mid Way", "Mid Carrier", pad="L", carrier=True)
    _prices(conn, 33, "Mid Way", "Mid Carrier", [MarketItem("platinum", 300_000, 0, 10, 0)], carrier=True)
    _station(conn, 34, MID, "Mid Way", "Mid Damaged", pad="L", status="Damaged")
    _prices(conn, 34, "Mid Way", "Mid Damaged", [MarketItem("platinum", 310_000, 0, 10, 0)])
    _station(conn, 35, MID, "Mid Way", "Mid Stale", pad="L")
    _prices(conn, 35, "Mid Way", "Mid Stale", [MarketItem("platinum", 320_000, 0, 10, 0)], seen=OLD)
    _station(conn, 36, MID, "Mid Way", "Mid Twin", pad="L")  # le prix de Near Port, plus loin
    _prices(conn, 36, "Mid Way", "Mid Twin", [MarketItem("tritium", 40_000, 47_000, 0, 900)])
    _system(conn, FAR, "Far Away", 60.0)
    _station(conn, 41, FAR, "Far Away", "Far Port", pad="L")
    _prices(
        conn, 41, "Far Away", "Far Port",
        [MarketItem("platinum", 400_000, 0, 5, 0), MarketItem("tritium", 25_000, 30_000, 0, 10)],
    )  # fmt: skip
    # un relevé à la date d'une recherche Spansh (« 2026-10-05 10:00:00+00 ») : frais
    conn.execute(
        "INSERT INTO market_observations (market_id, commodity, sell_price, buy_price, demand, supply, observed_at,"
        " last_confirmed_at, source, is_latest, change_kind) VALUES (41, 'gold', 60000, 0, 40, 0,"
        " '2026-10-05 10:00:00+00', '2026-10-05 10:00:00+00', 'spansh', 1, 'first')"
    )
    _system(conn, CORNER, "Corner", 40.0, 40.0, 40.0)
    _station(conn, 51, CORNER, "Corner", "Corner Port", pad="L")
    _prices(conn, 51, "Corner", "Corner Port", [MarketItem("platinum", 999_999, 0, 5, 0)])


@pytest.fixture
def base(conn: sqlite3.Connection) -> sqlite3.Connection:
    _home(conn)
    _around(conn)
    return conn


def _board(conn: sqlite3.Connection, *, carriers: bool = False, hold: dict[str, int] | None = None) -> dict:
    found, listings, _silent = markets.system_markets(conn, HOME, HOME_NAME)
    lines = markets.board(
        found, listings, now=NOW, max_age_hours=720.0, required_pad="M", carriers=carriers, hold=hold or {}
    )
    return {line.commodity: line for line in lines}


# --- 1. les marchés d'un système --------------------------------------------------------------------------------------


def test_the_markets_of_a_system_are_its_stations_then_the_markets_of_its_name(base: sqlite3.Connection) -> None:
    found, listings, silent = markets.system_markets(base, HOME, HOME_NAME)
    names = [market.name for market in found]
    # les stations relevées, de la plus proche de l'étoile à la plus lointaine ; le porte-vaisseaux à la fin
    assert names == [
        "Old Station", "Alpha Port", "Gamma Outpost", "Delta Base", "Epsilon Works", "Beta Hub", "QAFC",
    ]  # fmt: skip
    by_name = {market.name: market for market in found}
    assert by_name["QAFC"].carrier and by_name["QAFC"].moves and by_name["QAFC"].pad is None
    assert by_name["Delta Base"].closed and not by_name["Alpha Port"].closed
    assert by_name["Gamma Outpost"].pad_fits("M") is False and by_name["Beta Hub"].pad_fits("M") is True
    assert by_name["Epsilon Works"].pad_fits("M") is None  # pad inconnu
    assert by_name["Old Station"].seen_at == OLD and by_name["Alpha Port"].seen_at == FRESH
    assert silent == ["Zeta Silo"]  # sans relevé : une station, nommée ; jamais un porte-vaisseaux
    assert {listing.commodity for listing in listings if listing.market_id == 11} == {
        "platinum", "gold", "tritium", "algae", "bromellite",
    }  # fmt: skip
    assert markets.position(base, HOME) == (0.0, 0.0, 0.0)
    repo.upsert_system(base, 9, "Nowhere", None, None, None, FRESH)
    assert markets.position(base, 9) is None


def test_a_squadron_carrier_named_by_its_tag_is_a_carrier_without_its_flag(conn: sqlite3.Connection) -> None:
    """Un porte-vaisseaux d'escadron n'a que son étiquette pour nom et un identifiant de la tranche des porte-vaisseaux
    (D195) : même noté comme une station, il reste à part."""
    _system(conn, HOME, HOME_NAME, 0.0)
    _station(conn, CARRIER_ID, HOME, HOME_NAME, "QAFC", kind=None)
    _prices(conn, CARRIER_ID, HOME_NAME, "QAFC", [MarketItem("platinum", 500_000, 0, 999, 0)])
    found, _listings, _silent = markets.system_markets(conn, HOME, HOME_NAME)
    assert [m.name for m in found if m.moves] == ["QAFC"]


# --- 2. le tableau, une ligne par marchandise ----------------------------------------------------------------------


def test_market_with_only_an_undated_quote_can_sell_and_keeps_the_unknown_age(conn):
    _system(conn, HOME, "Twin Peak", 0.0)
    _station(conn, 22, HOME, "Twin Peak", "Undated Port")
    _prices(conn, 22, "Twin Peak", "Undated Port", [MarketItem("platinum", 260_000, 0, 20, 0)], seen="")
    ports, listings, silent = markets.system_markets(conn, HOME, "Twin Peak")
    assert not silent
    (line,) = markets.board(ports, listings, now=NOW, max_age_hours=720, required_pad="L")
    assert line.sell.price == 260_000 and line.sell.market.name == "Undated Port"
    assert line.sell.seen_at is None and not line.sell.fresh


def test_the_board_retains_the_best_fresh_price_of_the_stations_where_you_land(base: sqlite3.Connection) -> None:
    lines = _board(base, hold={"platinum": 196, "bromellite": 30, "uranium": 5})
    assert set(lines) == {"platinum", "gold", "tritium", "osmium", "painite", "bromellite", "uranium", "algae"}
    platinum = lines["platinum"]
    assert platinum.hold == 196 and platinum.ore
    # la plus offrante des stations où ton vaisseau (pad M) se pose : ni le pad S, ni le marché en réparation, ni le
    # porte-vaisseaux
    assert (platinum.sell.market.name, platinum.sell.price, platinum.sell.volume) == ("Beta Hub", 260_000, 20)
    assert platinum.sell.fresh and not platinum.sell.no_demand
    assert [q.market.name for q in platinum.sales] == ["Beta Hub", "Alpha Port"]
    assert platinum.buy is None and not platinum.moving
    # l'achat le moins cher, parmi celles qui en ont en stock
    tritium = lines["tritium"]
    assert (tritium.buy.market.name, tritium.buy.price, tritium.buy.volume) == ("Beta Hub", 48_000, 100)
    assert (tritium.sell.market.name, tritium.sell.price, tritium.sell.volume) == ("Alpha Port", 45_000, 0)
    # aucun relevé frais : le plus récent, ancien
    osmium = lines["osmium"]
    assert (osmium.sell.market.name, osmium.sell.fresh) == ("Old Station", False)
    # un pad inconnu passe ici : tu es dans le système, tu le vois
    assert lines["painite"].sell.market.name == "Epsilon Works"
    # ta bromellite, que personne n'achète avec une demande : la cote sans demande, que la station paie
    bromellite = lines["bromellite"]
    assert (bromellite.sell.price, bromellite.sell.no_demand, bromellite.hold) == (19_040, True, 30)
    # ton uranium, que personne ne cote ici : une ligne quand même, pour l'ailleurs
    uranium = lines["uranium"]
    assert (uranium.sell, uranium.buy, uranium.hold) == (None, None, 5)


def test_the_ground_entry_takes_the_best_price_of_the_markets_facet(base: sqlite3.Connection) -> None:
    """Ground and Markets agree on accessible, fresh fixed-station sale quotes, even with an empty hold."""
    best = markets.best_sell_prices(base, HOME, HOME_NAME, now=NOW, max_age_hours=720.0, required_pad="M")
    assert best == {
        "platinum": (260_000, "Beta Hub"),
        "gold": (50_000, "Alpha Port"),
        "painite": (100_000, "Epsilon Works"),
        "algae": (30, "Alpha Port"),
        "bromellite": (19_040, "Alpha Port"),
        "tritium": (45_000, "Alpha Port"),
    }
    lines = _board(base)
    assert {commodity: (line.sell.price, line.sell.market.name) for commodity, line in lines.items() if line.sell and
            line.sell.fresh} == best  # fmt: skip
    # un vaisseau à pad S se pose à Gamma Outpost : son platine passe devant
    small = markets.best_sell_prices(base, HOME, HOME_NAME, now=NOW, max_age_hours=720.0, required_pad="S")
    assert small["platinum"] == (300_000, "Gamma Outpost")


def test_a_market_you_leave_out_never_counts_here(base: sqlite3.Connection) -> None:
    """D243 (l'auteur, le 07/10/2026 : « On devrait pouvoir sélectionner / déselectionner les marchés utilisés par le
    tableau dans l'onglet marchés du système ») : Beta Hub écarté, le platine se vend au mieux à Alpha Port et le tritium
    s'y achète ; le meilleur prix de la saisie au sol suit (D241). Le choix se garde par système, une valeur illisible
    n'écarte rien, et un système sans marché écarté sort de la méta."""
    found, listings, _silent = markets.system_markets(base, HOME, HOME_NAME)
    lines = {
        line.commodity: line
        for line in markets.board(found, listings, now=NOW, max_age_hours=720.0, required_pad="M", excluded={12})
    }
    assert (lines["platinum"].sell.market.name, lines["platinum"].sell.price) == ("Alpha Port", 250_000)
    assert [quote.market.name for quote in lines["platinum"].sales] == ["Alpha Port"]
    assert (lines["tritium"].buy.market.name, lines["tritium"].buy.price) == ("Alpha Port", 50_000)
    best = markets.best_sell_prices(
        base, HOME, HOME_NAME, now=NOW, max_age_hours=720.0, required_pad="M", excluded={12}
    )
    assert best["platinum"] == (250_000, "Alpha Port")
    # la méta : par système, relue telle quelle ; l'illisible n'écarte rien
    stored = markets.dump_excluded({HOME: {12, 11}, NEAR: set()})
    assert stored == '{"1001":[11,12]}' and markets.read_excluded(stored) == {HOME: frozenset({11, 12})}
    assert markets.read_excluded(None) == {} and markets.read_excluded("pas du json") == {}
    assert markets.read_excluded('{"x": [1], "1001": "12", "1002": [true, 21]}') == {NEAR: frozenset({21})}
    # la tête : un marché retenu se choisit d'un clic, écarté il le dit ; un pad trop petit ou un marché fermé, jamais
    groups = markets_view.chips(found, NOW, max_age_hours=720.0, required_pad="M", excluded={12})
    beta = next(chip for chip in groups["fresh"] if chip["market_id"] == 12)
    alpha = next(chip for chip in groups["fresh"] if chip["market_id"] == 11)
    assert beta["selectable"] and beta["excluded"] and beta["tip"].endswith("Écarté du tableau : un clic le reprend")
    assert alpha["selectable"] and not alpha["excluded"]
    assert alpha["tip"].endswith(
        "Un clic : l'écarter du tableau et du meilleur prix de la saisie « Au sol » ; ton choix est gardé pour ce système"
    )
    assert not any(chip["selectable"] for chip in groups["other"])
    assert groups["old"][0]["selectable"] and groups["carriers"][0]["selectable"]
    # un marché ancien ou un porte-vaisseaux ne compte jamais dans le meilleur prix de « Au sol » : son infobulle ne le
    # promet pas ; ce qui écarte un marché de la tête se lit en toutes lettres (audit à la grille du 07/10/2026)
    for chip in (groups["old"][0], groups["carriers"][0]):
        assert chip["tip"].endswith("Un clic : l'écarter du tableau ; ton choix est gardé pour ce système")
    assert groups["old"][0]["text"] == "Old Station · L · 300 sl · ancien · 66 j"
    assert [chip["text"].split(" · ")[-1] for chip in groups["other"]] == ["pad trop petit", "marché fermé"]
    assert {chip["tone"] for chip in groups["other"]} == {"muted"}  # lisible : 4,5:1 au moins


def test_visible_carriers_keep_the_fixed_station_sale(base: sqlite3.Connection) -> None:
    hidden = _board(base)["platinum"]
    assert "QAFC" not in [q.market.name for q in hidden.sales]
    shown = _board(base, carriers=True)["platinum"]
    assert shown.sell == hidden.sell
    assert any(q.market.name == "QAFC" and q.price == 500_000 for q in shown.sales)
    assert not shown.sell.market.moves and not shown.moving


def test_a_stale_price_never_beats_a_fresh_one_and_the_latest_stale_is_retained(conn: sqlite3.Connection) -> None:
    _system(conn, HOME, HOME_NAME, 0.0)
    _station(conn, 11, HOME, HOME_NAME, "Fresh Port")
    _prices(conn, 11, HOME_NAME, "Fresh Port", [MarketItem("gold", 40_000, 0, 10, 0)])
    _station(conn, 12, HOME, HOME_NAME, "Old Rich")
    _prices(
        conn,
        12,
        HOME_NAME,
        "Old Rich",
        [MarketItem("gold", 90_000, 0, 10, 0), MarketItem("silver", 9_000, 0, 5, 0)],
        seen=OLD,
    )
    _station(conn, 13, HOME, HOME_NAME, "Older Richer")
    _prices(conn, 13, HOME_NAME, "Older Richer", [MarketItem("silver", 12_000, 0, 5, 0)], seen="2026-07-01T00:00:00Z")
    lines = _board(conn)
    assert (lines["gold"].sell.market.name, lines["gold"].sell.fresh) == ("Fresh Port", True)
    # sans relevé frais : le plus récent, même moins offrant, jamais un plus vieux
    assert (lines["silver"].sell.market.name, lines["silver"].sell.fresh) == ("Old Rich", False)


# --- 3. le meilleur prix ailleurs ----------------------------------------------------------------------------------


def _offers(found: markets.Around, commodity: str, *, sell: bool = True) -> list[tuple[str, int, float]]:
    kept = (found.sells if sell else found.buys).get(commodity) or ()
    return [(offer.market.name, offer.price, round(offer.distance, 1)) for offer in kept]


def test_around_keeps_the_best_offers_of_the_sphere_at_the_ship_pad(base: sqlite3.Connection) -> None:
    def around(radius: int) -> markets.Around:
        return markets.around(base, HOME, (0.0, 0.0, 0.0), radius, now=NOW, max_age_hours=720.0, required_pad="M")

    near = around(25)
    assert near.systems == 1 and _offers(near, "platinum") == [("Near Port", 270_000, 10.0)]
    assert _offers(near, "tritium", sell=False) == [("Near Port", 47_000, 10.0)]
    # Twin Peak lui-même n'est jamais ailleurs ; à 50 AL, Mid Port (pad M) passe devant ; le pad S, le porte-vaisseaux,
    # le marché endommagé, le relevé ancien et le pad inconnu sont écartés ; Corner, dans la boîte, est hors de la
    # sphère (69 AL)
    middle = around(50)
    assert middle.systems == 2 and middle.radius == 50 and middle.required_pad == "M"
    assert _offers(middle, "platinum") == [("Mid Port", 280_000, 30.0), ("Near Port", 270_000, 10.0)]
    # à prix égal, la plus proche d'abord
    assert _offers(middle, "tritium", sell=False) == [("Near Port", 47_000, 10.0), ("Mid Twin", 47_000, 30.0)]
    wide = around(100)
    assert wide.systems == 4
    assert _offers(wide, "platinum") == [
        ("Corner Port", 999_999, 69.3), ("Far Port", 400_000, 60.0), ("Mid Port", 280_000, 30.0),
    ]  # fmt: skip
    assert wide.best_buy("tritium").market.name == "Far Port" and wide.best_buy("tritium").system == "Far Away"
    # une date écrite comme une recherche Spansh se lit : le relevé est frais
    assert _offers(wide, "gold") == [("Far Port", 60_000, 60.0)]
    assert wide.best_sell("unknown") is None and wide.seconds >= 0 and wide.at == "2026-10-06T20:00:00Z"
    # au pad L, Mid Port (M) ne compte plus
    large = markets.around(base, HOME, (0.0, 0.0, 0.0), 50, now=NOW, max_age_hours=720.0, required_pad="L")
    assert _offers(large, "platinum") == [("Near Port", 270_000, 10.0)]


def test_around_reads_every_market_through_its_index(base: sqlite3.Connection) -> None:
    """Look up market readings through their indexes."""
    plans = [
        f"SELECT {markets.STATION_COLUMNS}, m.is_carrier AS market_carrier FROM stations s"
        " JOIN markets m ON m.market_id = s.market_id WHERE s.system_address IN (?, ?) AND m.last_seen_at >= ?",
        f"SELECT {markets.LISTING_COLUMNS} FROM market_observations WHERE market_id IN (?, ?) AND is_latest = 1"
        " AND (last_confirmed_at >= ? OR observed_at >= ?)",
    ]
    for sql in plans:
        details = " ; ".join(
            row[3] for row in base.execute("EXPLAIN QUERY PLAN " + sql, (1, 2, "x", "x")[: sql.count("?")])
        )
        assert "SCAN market_observations" not in details and "SCAN s" not in details, details
        assert "USING INDEX" in details, details


# --- 4. le moteur : la base seule, l'ailleurs gardé par système et par rayon -----------------------------------------


@pytest.fixture
def engine(settings: Settings) -> Any:
    from emerit.app.engine import AppEngine

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(settings.db_path)
    schema.initialize(conn)
    _home(conn)
    _around(conn)
    conn.close()
    cargo = {"timestamp": "2026-10-06T19:00:00Z", "event": "Cargo", "Vessel": "Ship", "Count": 201,
             "Inventory": [{"Name": "platinum", "Count": 196, "Stolen": 0}, {"Name": "drones", "Count": 5, "Stolen": 0}]}  # fmt: skip
    Path(settings.journal_dir, "Cargo.json").write_text(json.dumps(cargo), encoding="utf-8")
    found = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    yield found
    found.stop()


def test_the_engine_reads_the_markets_of_a_system_and_your_hold(engine: Any) -> None:
    here = engine.markets_here(HOME, HOME_NAME)
    assert here["address"] == HOME and here["position"] == (0.0, 0.0, 0.0)
    assert here["hold"] == {"platinum": 196}  # les drones ne sont pas une marchandise
    assert here["required_pad"] == "M" and here["max_age_hours"] == 720.0 and here["now"] == "2026-10-06T20:00:00Z"
    assert [m.name for m in here["markets"]][:2] == ["Old Station", "Alpha Port"] and here["silent"] == ["Zeta Silo"]


def test_the_engine_keeps_the_markets_you_leave_out_per_system(engine: Any, settings: Settings) -> None:
    """D243 : les marchés écartés se gardent par système, en méta ; la facette « Marchés » les relit avec ses marchés et
    la saisie au sol range ses minerais par le meilleur prix qui reste (D241)."""
    assert engine.markets_here(HOME, HOME_NAME)["excluded"] == frozenset()
    assert engine.ground_view(HOME)["system_prices"]["platinum"] == {"price": 260_000, "station": "Beta Hub"}
    engine.set_markets_excluded(HOME, {12})
    engine.set_markets_excluded(NEAR, [21, 22])
    assert engine.flush_writes(10)
    assert engine.markets_here(HOME, HOME_NAME)["excluded"] == frozenset({12})
    view = engine.ground_view(HOME)
    assert view["system_prices"]["platinum"] == {"price": 250_000, "station": "Alpha Port"}
    assert view["excluded_markets"] == ["Beta Hub"]  # la facette « Au sol » dit ce que son meilleur prix ne compte pas
    conn = db.connect(settings.db_path)
    try:
        assert repo.get_meta(conn, "ui:markets_excluded") == '{"1001":[12],"1002":[21,22]}'
    finally:
        conn.close()
    engine.set_markets_excluded(HOME, ())
    assert engine.flush_writes(10)
    assert engine.markets_here(HOME, HOME_NAME)["excluded"] == frozenset()
    conn = db.connect(settings.db_path)
    try:
        assert repo.get_meta(conn, "ui:markets_excluded") == '{"1002":[21,22]}'
    finally:
        conn.close()


def test_the_engine_keeps_the_best_price_elsewhere_per_system_and_radius(engine: Any, settings: Settings) -> None:
    assert engine.markets_around(HOME, 50, cached=True) is None  # rien de gardé encore
    first = engine.markets_around(HOME, 50)
    assert first is not None and first.best_sell("platinum").market.name == "Mid Port"
    assert engine.markets_around(HOME, 50) is first  # gardé
    assert engine.markets_around(HOME, 50, cached=True) is first
    assert engine.markets_around(HOME, 25, cached=True) is None  # un autre rayon : le sien
    assert engine.markets_around(HOME, 50, force=True) is not first  # « Recalculer »
    again = engine.markets_around(HOME, 50)
    # une collecte de marchés finie depuis : refait
    conn = db.connect(settings.db_path)
    repo.set_meta(conn, "job:markets:finished_at", "2099-01-01T00:00:00Z")
    conn.close()
    assert engine.markets_around(HOME, 50) is not again
    # le pad de ton vaisseau change : un autre calcul
    engine._apply_pad("L")
    assert engine.markets_around(HOME, 50, cached=True) is None
    assert engine.markets_around(HOME, 50).best_sell("platinum").market.name == "Near Port"
    # un système sans coordonnées n'a pas d'ailleurs
    conn = db.connect(settings.db_path)
    repo.upsert_system(conn, 9, "Nowhere", None, None, None, FRESH)
    conn.close()
    assert engine.markets_around(9, 50) is None


# --- 5. ce que la facette en dit ------------------------------------------------------------------------------------


def _table(base: sqlite3.Connection, side: str, *, radius: int | None = 50, ores: bool = False) -> dict[str, Any]:
    lines = list(_board(base, hold={"platinum": 196, "uranium": 5}).values())
    around = (
        markets.around(base, HOME, (0.0, 0.0, 0.0), radius, now=NOW, max_age_hours=720.0, required_pad="M")
        if radius
        else None
    )
    means = {"platinum": 200_000, "tritium": 50_000}
    return markets_view.table(lines, around, side=side, ores=ores, means=means, now=NOW, max_age_hours=720.0)


def _cells(shown: dict[str, Any], key: str) -> dict[str, list[Any]]:
    row = next(row for row in shown["rows"] if row["key"] == key)
    return dict(zip(shown["columns"], row["cells"], strict=True))


def test_the_sell_side_shows_here_then_elsewhere_with_its_gap(base: sqlite3.Connection) -> None:
    from emerit import i18n

    shown = _table(base, "sell")
    v = markets_view
    assert shown["columns"] == [
        v.COMMODITY, v.HOLD, v.SELL, v.SELL_ESTIMATE, v.SELL_AGE, v.BUYER, v.SELL_LOCATION, v.DEMAND, v.MEAN, v.SELL_MEAN,
        v.SELL_ELSE, v.SELL_GAP, v.SELL_WHERE, v.SELL_DISTANCE, v.SELL_VOLUME, v.SELL_ELSE_AGE,
    ]  # fmt: skip
    assert shown["columns"][shown["sort"]] == v.SELL
    keys = {"platinum", "gold", "osmium", "painite", "uranium", "tritium", "algae", "bromellite"}
    assert {row["key"] for row in shown["rows"]} == keys
    platinum = _cells(shown, "platinum")
    assert platinum[v.COMMODITY][0] == commodity("platinum")
    assert (
        platinum[v.HOLD][0] == "196 t" and platinum[v.HOLD][2] == "Tes 196 t en soute : 51,0 M cr ici, au prix retenu"
    )
    thin = i18n.THIN_SPACE
    assert platinum[v.SELL][:2] == [f"260{thin}000", 260_000] and platinum[v.SELL][3] is None
    assert platinum[v.BUYER][0] == "Beta Hub" and platinum[v.DEMAND][0] == "20 t"
    assert platinum[v.SELL_MEAN][0] == f"+30{thin}%"  # 260 000 contre la moyenne de 200 000
    # les cotes de chaque station en infobulle, la retenue en tête
    tip = platinum[v.SELL][2].splitlines()
    assert tip[0] == "Cotes de vente ici (la retenue en tête) :" and tip[1].startswith("Beta Hub (M, 2")
    assert tip[2].startswith("Alpha Port (L, ")
    # l'ailleurs : le plus offrant à 50 AL, l'écart avec ici en vert, ce que ta soute y gagnerait
    assert platinum[v.SELL_ELSE][:2] == [f"280{thin}000", 280_000]
    assert platinum[v.SELL_GAP][0] == f"+8{thin}%" and platinum[v.SELL_GAP][3] == "success"
    assert platinum[v.SELL_WHERE][0] == "Mid Way · Mid Port" and platinum[v.SELL_DISTANCE][0] == "30,0 AL"
    assert "Pour tes 196 t : 3,9 M cr de plus qu'ici." in platinum[v.SELL_ELSE][2]
    assert "Near One : Near Port" not in platinum[v.SELL_ELSE][2]
    assert f"270{thin}000 cr/t : Near One · Near Port, à 10,0 AL · demande 500 t · 26 h" in platinum[v.SELL_ELSE][2]
    assert "relevé (" not in platinum[v.SELL_ELSE][2]  # l'âge de chaque offre est sur sa ligne
    # un relevé ancien en gris, son âge dit « ancien »
    osmium = _cells(shown, "osmium")
    assert osmium[v.SELL][3] == "muted" and osmium[v.SELL_AGE][0] == "ancien · 66 j"
    assert "Aucun relevé de station utilisable pour « Vente ici » n'a moins de 30 j" in osmium[v.SELL][2]
    # ton uranium, que personne n'achète ici ni à 50 AL
    uranium = _cells(shown, "uranium")
    assert uranium[v.SELL][0] == "-" and uranium[v.SELL_ELSE][0] == "-"
    assert (
        uranium[v.SELL_ELSE][2] == "Aucune station ne l'achète à 50 AL (pad M, relevés frais, porte-vaisseaux exclus)."
    )
    # « Minerais » : ce que tu peux miner, plus l'or des stations ni rien d'autre que les minerais
    ores = _table(base, "sell", ores=True)
    assert {row["key"] for row in ores["rows"]} == keys - {"algae"}


def test_the_buy_side_and_the_whole_market(base: sqlite3.Connection) -> None:
    from emerit import i18n

    v = markets_view
    thin = i18n.THIN_SPACE
    bought = _table(base, "buy")
    assert [row["key"] for row in bought["rows"]] == ["tritium"]
    tritium = _cells(bought, "tritium")
    assert tritium[v.BUY][:2] == [f"48{thin}000", 48_000] and tritium[v.SELLER][0] == "Beta Hub"
    assert tritium[v.STOCK][0] == "100" and tritium[v.BUY_MEAN][0] == f"{i18n.MINUS}4{thin}%"
    # moins cher là-bas : l'écart négatif, en vert
    assert tritium[v.BUY_ELSE][0] == f"47{thin}000" and tritium[v.BUY_GAP][0] == f"{i18n.MINUS}2{thin}%"
    assert tritium[v.BUY_GAP][3] == "success" and tritium[v.BUY_WHERE][0] == "Near One · Near Port"
    # « Tout » : les deux côtés ici, l'ailleurs de chacun en deux colonnes
    whole = _table(base, "all")
    assert whole["columns"][-4:] == [v.SELL_ELSE, v.SELL_GAP, v.BUY_ELSE, v.BUY_GAP]
    assert {row["key"] for row in whole["rows"]} == {
        "platinum",
        "gold",
        "osmium",
        "painite",
        "uranium",
        "tritium",
        "bromellite",
        "algae",
    }
    assert markets_view.header(v.SELL_ELSE, "all") == "Vente ailleurs"
    assert markets_view.header(v.SELL_ELSE, "sell") == "Ailleurs"
    assert "dans un rayon de 50 AL" in whole["column_help"][whole["columns"].index(v.SELL_ELSE)]
    # l'ailleurs pas encore calculé : ses colonnes viennent ensuite, ici d'abord
    waiting = _table(base, "sell", radius=None)
    assert waiting["columns"][3:5] == [v.SELL_ESTIMATE, v.SELL_AGE] and waiting["columns"][-1] == v.SELL_MEAN
    assert len(waiting["rows"]) == 8


def test_the_head_of_the_facet_puts_fresh_markets_first_and_carriers_apart(base: sqlite3.Connection) -> None:
    found, _listings, _silent = markets.system_markets(base, HOME, HOME_NAME)
    groups = markets_view.chips(found, NOW, max_age_hours=720.0, required_pad="M")
    names = {group: [chip["text"].split(" · ")[0] for chip in chips] for group, chips in groups.items()}
    assert names == {
        "fresh": ["Alpha Port", "Epsilon Works", "Beta Hub"],
        "old": ["Old Station"],
        "other": ["Gamma Outpost", "Delta Base"],
        "carriers": ["QAFC (PV)"],
    }
    alpha = groups["fresh"][0]
    assert alpha["text"] == "Alpha Port · L · 500 sl · 26 h" and alpha["tone"] == "text"
    assert "relevé (EDDN) il y a 26 h, le 05/10 18:00 UTC" in alpha["tip"]
    assert "marché fermé" in groups["other"][1]["tip"] and "trop petit" in groups["other"][0]["tip"]
    assert "il bouge, et une vente n'y paie aucun mérite" in groups["carriers"][0]["tip"]


def test_newer_ardent_prices_win_when_two_range_reads_finish_in_reverse_order(engine, settings, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing
    from threading import Event

    from emerit.sources import ardent
    from tests.test_sources import FakeClient

    original = markets.around
    read, release = Event(), Event()
    calls = []

    def delayed(*args, **kwargs):
        result = original(*args, **kwargs)
        calls.append(result)
        if len(calls) == 1:
            read.set()
            assert release.wait(10)
        return result

    monkeypatch.setattr(markets, "around", delayed)
    url = f"{ardent.BASE}/system/name/Near%20One/commodities/imports?fleetCarriers=false&maxDaysAgo=7"
    observation = {
        "marketId": 21,
        "systemAddress": NEAR,
        "systemName": "Near One",
        "stationName": "Near Port",
        "commodityName": "platinum",
        "sellPrice": 330_000,
        "demand": 500,
        "updatedAt": NOW.isoformat(),
    }
    source = FakeClient(jsons={url: [observation]})
    with closing(db.connect(settings.db_path)) as writer, ThreadPoolExecutor(max_workers=1) as pool:
        older = pool.submit(engine.markets_around, HOME, 50)
        try:
            assert read.wait(5)
            assert calls[0].best_sell("platinum").price == 280_000
            assert ardent.refresh_system_markets(writer, source, settings, "Near One", max_days=7) == 1
            newer = engine.markets_around(HOME, 50, force=True)
            assert newer.best_sell("platinum").price == 330_000
        finally:
            release.set()
        assert older.result(5) is newer
        assert engine.markets_around(HOME, 50, cached=True) is newer
        ardent.refresh_system_markets(writer, source, settings, "Near One", max_days=7)
        assert engine.markets_around(HOME, 50) is newer
        assert len(calls) == 2


def test_range_rechecks_an_in_place_price_confirmation_and_ignores_rolled_back_changes(engine, settings):
    from contextlib import closing

    with closing(db.connect(settings.db_path)) as writer:
        # An older, expensive quote first belongs to a station outside the freshness window.
        def publish(price, at):
            repo.record_public_market_observations(
                writer, 21, at, None, "ardent", [MarketItem("platinum", price, 0, 500, 0)], None
            )

        with writer:
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("DELETE FROM market_observations WHERE market_id=21 AND commodity='platinum'")
            publish(340_000, OLD)
        before = engine.markets_around(HOME, 50)
        assert before.best_sell("platinum").price == 280_000
        latest = writer.execute("SELECT MAX(obs_id) FROM market_observations").fetchone()[0]
        writer.execute("BEGIN IMMEDIATE")
        publish(340_000, FRESH)
        writer.execute("ROLLBACK")
        assert engine.markets_around(HOME, 50, cached=True) is before
        with writer:
            writer.execute("BEGIN IMMEDIATE")
            publish(340_000, FRESH)
        assert writer.execute("SELECT MAX(obs_id) FROM market_observations").fetchone()[0] == latest
        assert engine.markets_around(HOME, 50, cached=True) is None
        after = engine.markets_around(HOME, 50)
        winner = after.best_sell("platinum")
        assert (winner.price, winner.market.name, winner.seen_at) == (340_000, "Near Port", FRESH)


@pytest.mark.parametrize("updates", [1, 2])
def test_range_retries_once_and_keeps_the_time_of_a_contested_read(engine, settings, monkeypatch, updates):
    from contextlib import closing

    original = markets.around
    reads = []
    stamps = ["2026-10-06T19:50:00Z", "2026-10-06T19:51:00Z"]
    with closing(db.connect(settings.db_path)) as writer:

        def during_read(*args, **kwargs):
            found = original(*args, **kwargs)
            reads.append(found)
            if len(reads) <= updates:
                with writer:
                    writer.execute("BEGIN IMMEDIATE")
                    repo.record_public_market_observations(
                        writer,
                        21,
                        stamps[len(reads) - 1],
                        None,
                        "ardent",
                        [MarketItem("platinum", 320_000 + 10_000 * len(reads), 0, 500, 0)],
                        None,
                    )
            return found

        monkeypatch.setattr(markets, "around", during_read)
        board = engine.markets_around(HOME, 50)
        assert len(reads) == 2 and board.best_sell("platinum").price == 330_000
        assert board.prices_changed == (updates == 2)
        cached = engine.markets_around(HOME, 50, cached=True)
        if updates == 1:
            assert cached is board
        else:
            assert cached is None
            assert engine.markets_around(HOME, 50).best_sell("platinum").price == 340_000


def test_identical_quotes_recheck_a_new_pad_and_coordinates_but_keep_unchanged_locations(engine, settings):
    from contextlib import closing

    from emerit.sources import ardent
    from tests.test_sources import FakeClient

    row = {
        "marketId": 22,
        "systemAddress": NEAR,
        "systemName": "Near One",
        "stationName": "Near Unknown Pad",
        "commodityName": "platinum",
        "sellPrice": 350_000,
        "buyPrice": 0,
        "stock": 0,
        "demand": 500,
        "updatedAt": FRESH,
    }
    url = f"{ardent.BASE}/system/name/Near%20One/commodities/imports?fleetCarriers=false&maxDaysAgo=7"
    source = FakeClient(jsons={url: [row]})
    with closing(db.connect(settings.db_path)) as writer:

        def publish():
            ardent.refresh_system_markets(writer, source, settings, "Near One", max_days=7)

        publish()
        previous = engine.markets_around(HOME, 50)
        assert previous.best_sell("platinum").price == 280_000
        row["maxLandingPadSize"] = 3
        publish()
        admitted = engine.markets_around(HOME, 50)
        assert admitted.best_sell("platinum").price == 350_000
        publish()
        assert engine.markets_around(HOME, 50) is admitted
        row.update(systemX=80, systemY=0, systemZ=0)
        publish()
        assert engine.markets_around(HOME, 50).best_sell("platinum").price == 280_000


def test_unchanged_passes_keep_offers_and_a_legacy_collection_still_expires_them(engine, settings):
    from contextlib import closing

    from emerit import seed_preservation
    from emerit.powerplay import iso_utc

    def finish_market_collection(writer):
        stamp = iso_utc(NOW)
        with db.write_transaction(writer):
            repo.finish_collection(writer, "markets", "cli", stamp, stamp, "ok", None)

    with closing(db.connect(settings.db_path)) as writer:
        with writer:
            writer.execute("BEGIN IMMEDIATE")
            repo.record_public_market_observations(
                writer, 21, FRESH, None, "ardent", [MarketItem("platinum", 360_000, 0, 500, 0)], None
            )
        original = engine.markets_around(HOME, 50)
        finish_market_collection(writer)
        assert engine.markets_around(HOME, 50) is original
        # An older collector writes the quote and its finish without the revision understood by the window.
        with writer:
            writer.execute("BEGIN IMMEDIATE")
            writer.execute(
                "UPDATE market_observations SET sell_price=390000 WHERE market_id=21 AND commodity='platinum' AND is_latest=1"
            )
            repo.set_meta(writer, "job:markets:finished_at", "2026-10-06T20:01:00Z")
        assert engine.markets_around(HOME, 50, cached=True) is None
        finish_market_collection(writer)
        assert engine.markets_around(HOME, 50).best_sell("platinum").price == 390_000
        assert repo.get_meta(writer, "job:markets:finished_at") == "2026-10-06T20:01:00Z"

        writer.execute("BEGIN IMMEDIATE")
        seed_preservation.purge_private_meta(writer)
        assert repo.range_price_revision(writer) == ("", "")
        writer.execute("ROLLBACK")

        def interrupted():
            yield MarketItem("platinum", 420_000, 0, 500, 0)
            raise RuntimeError("receipt interrupted")

        kept = engine.markets_around(HOME, 50)
        with pytest.raises(RuntimeError, match="receipt interrupted"):
            repo.record_public_market_observations(writer, 21, NOW.isoformat(), None, "ardent", interrupted(), None)
        assert engine.markets_around(HOME, 50, cached=True) is kept
        assert engine.markets_around(HOME, 50, force=True).best_sell("platinum").price == 390_000


def test_replacing_an_older_database_rechecks_the_range_even_without_a_collector_marker(engine, settings, tmp_path):
    from contextlib import closing

    first = engine.markets_around(HOME, 50)
    assert first.best_sell("platinum").price == 280_000
    replacement = tmp_path / "replacement.sqlite3"
    with closing(db.connect_readonly(settings.db_path)) as old, closing(db.connect(replacement)) as fresh:
        old.backup(fresh)
        with fresh:
            fresh.execute("BEGIN IMMEDIATE")
            fresh.execute(
                "UPDATE market_observations SET sell_price=375000 WHERE market_id=21 AND commodity='platinum'"
            )
    replacement.replace(settings.db_path)
    assert engine.markets_around(HOME, 50, cached=True) is None
    assert engine.markets_around(HOME, 50).best_sell("platinum").price == 375_000


@pytest.mark.parametrize("source", ["local", "eddn", "spansh", "ardent"])
def test_nearby_receipts_refresh_the_compared_offer_only_in_their_region(engine, settings, source):
    with closing(db.connect(settings.db_path)) as writer:
        remote = 2000
        _system(writer, remote, "Remote", -1000)
        _system(writer, remote + 1, "Remote buyer", -1010)
        _station(writer, 80, remote + 1, "Remote buyer", "Other Port")
        _prices(writer, 80, "Remote buyer", "Other Port", [MarketItem("platinum", 100_000, 0, 250, 0)])

        def publish(market, price, at):
            items = [MarketItem("platinum", price, 0, 500, 0)]
            if source == "local":
                repo.record_local_market_observations(writer, market, at, items)
            else:
                repo.record_public_market_observations(writer, market, at, None, source, items, None)

        when = "2026-10-06T18:30:00Z"
        old = engine.markets_around(HOME, 50)
        away = engine.markets_around(remote, 50)
        assert old.best_sell("platinum").price == 280_000
        publish(21, 351_000, when)
        assert engine.markets_around(HOME, 50, cached=True) is None
        assert engine.markets_around(remote, 50, cached=True) is away
        new = engine.markets_around(HOME, 50)
        winner = new.best_sell("platinum")
        assert (winner.price, winner.market.name, winner.source, winner.seen_at) == (351_000, "Near Port", source, when)
        publish(21, 351_000, when)
        publish(21, 330_000, OLD)
        publish(80, 501_000, when)
        assert engine.markets_around(HOME, 50, cached=True) is new
        assert engine.markets_around(remote, 50).best_sell("platinum").price == 501_000
        later = "2026-10-06T19:00:00Z"
        publish(21, 351_000, later)
        assert engine.markets_around(HOME, 50).best_sell("platinum").seen_at == later


def test_nearby_market_rechecks_location_pad_station_and_offer_eligibility(engine, settings):
    with closing(db.connect(settings.db_path)) as writer:

        def winner():
            return engine.markets_around(HOME, 50).best_sell("platinum")

        assert winner().price == 280_000
        writer.execute("UPDATE stations SET max_pad='L' WHERE market_id=22")
        assert winner().price == 350_000
        writer.execute("UPDATE stations SET station_name='New Port' WHERE market_id=22")
        assert winner().market.name == "New Port"
        writer.execute("UPDATE markets SET last_seen_at=? WHERE market_id=22", (OLD,))
        assert winner().price == 280_000
        writer.execute("UPDATE markets SET last_seen_at=? WHERE market_id=22", (FRESH,))
        assert winner().price == 350_000
        writer.execute("UPDATE markets SET is_carrier=1 WHERE market_id=22")
        assert winner().price == 280_000
        writer.execute("UPDATE markets SET is_carrier=0 WHERE market_id=22")
        writer.execute("UPDATE stations SET system_address=NULL WHERE market_id=22")
        assert winner().price == 280_000
        writer.execute("UPDATE stations SET system_address=? WHERE market_id=22", (NEAR,))
        assert winner().price == 350_000
        _system(writer, 2010, "Distant center", -1000)
        previous = engine.markets_around(2010, 25)
        assert previous.best_sell("platinum") is None
        writer.execute("UPDATE systems SET x=-999.5 WHERE system_address=?", (NEAR,))
        assert winner().price == 280_000
        moved = engine.markets_around(2010, 25).best_sell("platinum")
        assert (moved.price, moved.distance) == (350_000, 0.5)
        writer.execute("UPDATE systems SET x=-50, name='Boundary' WHERE system_address=?", (NEAR,))
        assert (winner().system, winner().distance) == ("Boundary", 50)
        writer.execute("UPDATE systems SET x=-50.1 WHERE system_address=?", (NEAR,))
        assert winner().price == 280_000


def test_an_interrupted_local_quote_never_escapes_its_receipt_into_the_next_comparison(engine, settings):
    with closing(db.connect(settings.db_path)) as writer:
        before = engine.markets_around(HOME, 50)

        def interrupted():
            yield MarketItem("platinum", 430_000, 0, 50, 0)
            raise RuntimeError("interrupted")

        for standalone in (True, False):
            if not standalone:
                writer.execute("BEGIN IMMEDIATE")
                repo.set_meta(writer, "unrelated_synthetic_choice", "kept")
            with pytest.raises(RuntimeError, match="interrupted"):
                repo.record_local_market_observations(writer, 21, NOW.isoformat(), interrupted())
            if not standalone:
                writer.commit()
        assert repo.get_meta(writer, "unrelated_synthetic_choice") == "kept"
        assert engine.markets_around(HOME, 50, cached=True) is before
        assert engine.markets_around(HOME, 50, force=True).best_sell("platinum").price == 280_000


def test_an_unlocated_older_collection_survives_a_later_tracked_ardent_update(engine, settings):
    with closing(db.connect(settings.db_path)) as writer:

        def tracked(price, at):
            repo.record_public_market_observations(
                writer, 21, at, None, "ardent", [MarketItem("platinum", price, 0, 500, 0)], None
            )

        tracked(351_000, NOW.isoformat())
        _system(writer, 2010, "Remote", -1000)
        old = engine.markets_around(2010, 50)
        legacy_reader = repo.range_price_revision(writer)
        tracked(352_000, NOW.isoformat())
        assert repo.range_price_revision(writer) != legacy_reader
        assert engine.markets_around(2010, 50, cached=True) is old
        # A previous executable advanced only the global marker. Its region is unknown.
        repo.mark_range_prices_changed(writer)
        tracked(353_000, NOW.isoformat())
        assert engine.markets_around(2010, 50, cached=True) is None


def test_existing_bids_and_the_date_index_survive_the_price_index_upgrade(tmp_path, monkeypatch):
    with closing(db.connect(tmp_path / "market.sqlite3")) as writer:
        with monkeypatch.context() as previous:
            previous.setattr(schema, "SCHEMA_VERSION", 74)
            schema.initialize(writer)
        _prices(writer, 21, "Near", "Port", [MarketItem("platinum", 300_000, 0, 0, 0)])
        _prices(writer, 21, "Near", "Port", [MarketItem("platinum", 22_000, 0, 0, 0)], seen=NOW.isoformat())
        before = list(map(tuple, writer.execute("SELECT * FROM market_observations ORDER BY obs_id")))
        with monkeypatch.context() as upgraded:
            upgraded.setattr(schema, "SCHEMA_VERSION", 75)
            schema.initialize(writer)
            schema.migrate_v75(writer)
        schema.initialize(writer)
        assert writer.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION
        assert list(map(tuple, writer.execute("SELECT * FROM market_observations ORDER BY obs_id"))) == before
        indexes = {row[1] for row in writer.execute("PRAGMA index_list(market_observations)")}
        assert {schema.BUYER_INDEX, schema.HIGH_BID_INDEX} <= indexes
        assert (
            writer.execute("SELECT sql FROM sqlite_schema WHERE name=?", (schema.BUYER_INDEX,)).fetchone()[0]
            == schema.BUYER_INDEX_SQL
        )


def test_existing_locations_enter_the_nearby_revision_on_the_first_change_only(tmp_path, monkeypatch):
    from emerit import seed_preservation
    from emerit.storage import market_regions

    path = tmp_path / "older.sqlite3"
    with closing(db.connect(path)) as writer:
        with monkeypatch.context() as previous:
            previous.setattr(schema, "SCHEMA_VERSION", 73)
            schema.initialize(writer)
        _system(writer, NEAR, "Near", -10.5)
        # Seed the archived schema using only fields that its own writer knew.
        writer.execute(
            "INSERT INTO stations(market_id,system_address,star_system,station_name,max_pad,first_seen_at,"
            "last_seen_at,last_source) VALUES(21,?,'Near','Port','L',?,?,'eddn')",
            (NEAR, FRESH, FRESH),
        )
        with monkeypatch.context() as regional:
            regional.setattr(schema, "SCHEMA_VERSION", 74)
            schema.initialize(writer)
            schema.migrate_v74(writer)
        schema.initialize(writer)
        center = (0.0, 0.0, 0.0)
        assert not market_regions.revision(writer, center, 100)
        writer.execute("UPDATE stations SET max_pad='M' WHERE market_id=21")
        local = market_regions.revision(writer, center, 100)
        assert len(local) == 1
        wide = market_regions.revision(writer, center, 400)
        _system(writer, 2099, "Box corner", 110, 110, 110)
        assert market_regions.revision(writer, center, 100) == local
        assert len(wide) == 1 and market_regions.revision(writer, center, 400) != wide
        writer.execute("BEGIN IMMEDIATE")
        seed_preservation.purge_private_meta(writer)
        assert not market_regions.revision(writer, center, 400)
        writer.rollback()
        assert market_regions.revision(writer, center, 100) == local


@pytest.mark.parametrize("provider", ["ardent", "spansh"])
def test_collector_rolls_back_a_whole_price_batch_but_callbacks_can_handle_a_failed_receipt(engine, settings, provider):
    from emerit.sources import ardent, spansh

    collect = {"ardent": ardent._apply, "spansh": spansh._apply}[provider]
    with closing(db.connect(settings.db_path)) as writer:
        before = engine.markets_around(HOME, 50)
        observations = repo.record_public_market_observations
        stamp = NOW.isoformat()
        quote = MarketItem("platinum", 390_000, 0, 150, 0, mean_price=20_000)

        def interrupted():
            yield MarketItem("synthetic", 1, 0, 5, 0, mean_price=9)
            raise ValueError("incomplete receipt")

        statements = []
        writer.set_trace_callback(statements.append)
        with pytest.raises(ValueError, match="incomplete receipt"):
            collect(
                writer,
                [
                    (observations, (21, stamp, None, provider, [quote], None)),
                    (observations, (31, stamp, None, provider, interrupted(), None)),
                ],
            )
        writer.set_trace_callback(None)
        assert not writer.in_transaction
        assert not any("SAVEPOINT market_receipt" in statement for statement in statements)
        assert engine.markets_around(HOME, 50, cached=True) is before

        def custom(conn):
            with pytest.raises(ValueError, match="incomplete receipt"):
                repo.record_public_market_observations(conn, 21, stamp, None, provider, interrupted(), None)
            repo.set_meta(conn, "unrelated_completed", "yes")

        collect(writer, [(custom, ())])
        assert repo.get_meta(writer, "unrelated_completed") == "yes"
        assert not writer.execute("SELECT 1 FROM commodity_means WHERE commodity='synthetic'").fetchall()
        assert not writer.execute("SELECT 1 FROM market_observations WHERE commodity='synthetic'").fetchall()
        assert engine.markets_around(HOME, 50, force=True).best_sell("platinum").price == 280_000


def test_interrupted_dump_releases_its_writer_and_leaves_the_previous_offers(engine, settings, monkeypatch, tmp_path):
    from emerit.sources import spansh

    source = {"id64": NEAR, "coords": {"x": 10, "y": 0, "z": 0}}

    catalog = tmp_path / "interrupted-catalog.gz"
    catalog.touch()

    def downloads(path):
        assert path == catalog
        yield source
        raise KeyboardInterrupt

    monkeypatch.setattr(spansh, "iter_dump", downloads)
    monkeypatch.setattr(
        spansh,
        "dump_ops",
        lambda _system, _settings, *, snapshot_at: [
            (repo.record_local_market_observations, (21, NOW.isoformat(), [MarketItem("platinum", 470_000, 0, 10, 0)]))
        ],
    )
    before = engine.markets_around(HOME, 50)
    with closing(db.connect(settings.db_path)) as writer, pytest.raises(KeyboardInterrupt):
        try:
            spansh.import_dump(writer, settings, catalog, reference=(0, 0, 0))
        finally:
            assert not writer.in_transaction
    assert engine.markets_around(HOME, 50, cached=True) is before
    assert engine.markets_around(HOME, 50, force=True).best_sell("platinum").price == 280_000
