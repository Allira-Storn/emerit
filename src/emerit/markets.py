# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Les marchés d'un système et le meilleur prix ailleurs.

Ce module lit la base et décide, sans Qt :

- les marchés d'un système : ses stations (`stations.system_address`), à défaut les marchés de son nom
  (`markets.system_name` : un porte-vaisseaux sans fiche de station), chacun avec son type, son pad, sa distance à
  l'étoile et l'âge de son dernier relevé ; un porte-vaisseaux (de joueur, d'escadron ou de forteresse) est à part :
  il bouge, et une vente n'y paie aucun mérite ; une station endommagée, en réparation ou attaquée a son marché fermé ;
- le tableau d'une ligne par marchandise (`board`) : le meilleur prix de vente ici (le plus offrant parmi les stations
  qui l'achètent), le meilleur prix d'achat (le moins cher parmi celles qui l'ont en stock), chacun pris parmi les
  relevés frais (`market_max_age_hours`), à défaut le plus récent, « ancien », jamais présenté comme courant ; les
  cotes de chaque station, pour l'infobulle ;
- le meilleur prix ailleurs, autour du système (`around`) : dans un rayon de 25, 50 ou 100 AL, aux stations où ton
  vaisseau se pose (le pad de ton profil, connu), relevés frais seulement, porte-vaisseaux et marchés fermés exclus ;
  pour vendre les plus offrants, pour acheter les moins chers, `OFFERS` de chaque ;
- les marchés d'un système que tu écartes de sa facette (D243) : gardés par système (`EXCLUDED_KEY`), ni le tableau ni
  le meilleur prix du système (`best_sell_prices`, celui de la saisie au sol) ne les comptent.

A fixed station pays its positive sale quote for the entire hold, even when its displayed demand is zero.
A carrier needs an observed buy order. Buying goods from either market requires a price and available stock.

Nearby markets are found in a bounding box, then checked against the sphere. Fetch stations with ix_stations_system,
filter freshness with markets.last_seen_at and read selected quotes with ix_market_observations_latest, in chunks.
This avoids scanning the entire observation table when SQLite has no statistics."""

from __future__ import annotations

import heapq
import itertools
import math
import sqlite3
import time
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from emerit import market_selection
from emerit.candidates import DAMAGED_STATION_STATES, _apply_state_prices, _fixed_markets, _stations, age_hours
from emerit.catalog import MINEABLE_COMMODITIES, PAD_RANK, classify_station
from emerit.powerplay import iso_utc
from emerit.rules import GameRules
from emerit.storage import market_regions, repo

RADII: tuple[int, ...] = (25, 50, 100)  # les rayons que la facette propose, en années-lumière
DEFAULT_RADIUS = 50
OFFERS = 3  # les offres gardées ailleurs, par marchandise et par sens : la meilleure et deux autres, en infobulle
CHUNK = 500  # marchés ou systèmes par requête (une liste `IN`, que SQLite sert par l'index)
# les filtres de date côté SQL gardent un jour de marge (une date écrite « 2026-09-10 14:28:22+00 » se compare mal à la
# lettre) : la fraîcheur se décide ensuite en Python, à la minute
SQL_MARGIN = timedelta(days=1)
# le pad maximal d'une station, à défaut de la colonne, d'après ses pistes (comme `repo.station_offers`)
PAD_SQL = (
    "COALESCE(s.max_pad, CASE WHEN json_valid(s.landing_pads) AND json_extract(s.landing_pads, '$.Large') > 0 THEN 'L'"
    " WHEN json_valid(s.landing_pads) AND json_extract(s.landing_pads, '$.Medium') > 0 THEN 'M'"
    " WHEN json_valid(s.landing_pads) AND json_extract(s.landing_pads, '$.Small') > 0 THEN 'S' END)"
)
STATION_COLUMNS = (
    f"s.market_id, s.system_address, s.station_name, s.station_type, {PAD_SQL} AS max_pad, s.dist_from_star_ls,"
    " s.is_carrier, s.is_stronghold_carrier, s.status, s.body_name, s.faction_state"
)
LISTING_COLUMNS = (
    "market_id, commodity, sell_price, buy_price, demand, supply, demand_bracket, observed_at, last_confirmed_at,"
    " source"
)
# les marchés que tu écartes de la facette d'un système (D243) : méta `ui:markets_excluded`, {« adresse » :
# [identifiants de marché]}, un choix gardé par système
EXCLUDED_KEY = market_selection.EXCLUDED_KEY


# Distinguish an unknown ship requirement from unrestricted pad browsing (None).
UNKNOWN_SHIP_PAD = "?"


@dataclass(frozen=True, slots=True)
class Market:
    """Le marché d'une station : son nom, son type, son pad maximal, sa distance à l'étoile ; porte-vaisseaux
    (`carrier` : de joueur ou d'escadron ; `stronghold` : de forteresse), état de la station, corps, état de sa
    faction ; `seen_at` et `source` : son relevé le plus récent."""

    market_id: int
    name: str
    station_type: str | None = None
    pad: str | None = None
    dist_ls: float | None = None
    carrier: bool = False
    stronghold: bool = False
    status: str | None = None
    body: str | None = None
    faction_state: str | None = None
    seen_at: str | None = None
    source: str | None = None

    @property
    def closed(self) -> bool:
        """Endommagée, en réparation, attaquée : son marché ne sert pas (`candidates.DAMAGED_STATION_STATES`)."""
        return self.status in DAMAGED_STATION_STATES

    @property
    def moves(self) -> bool:
        """Un porte-vaisseaux, de joueur, d'escadron ou de forteresse : à part, et jamais ailleurs."""
        return self.carrier or self.stronghold

    def pad_fits(self, required: str | None) -> bool | None:
        """Ton vaisseau s'y pose-t-il ? None quand le pad de la station est inconnu."""
        if required == UNKNOWN_SHIP_PAD or self.pad not in PAD_RANK:
            return None
        if required not in PAD_RANK:
            return True
        return PAD_RANK[str(self.pad)] >= PAD_RANK[str(required)]


@dataclass(frozen=True, slots=True)
class Listing:
    """Le dernier relevé d'une marchandise à un marché : `sell_price` ce que la station te paie, `buy_price` ce que tu
    lui paies ; `seen_at` la dernière fois que ce prix a été vu, inchangé (`candidates.confirmed_at`)."""

    market_id: int
    commodity: str
    sell_price: int | None = None
    buy_price: int | None = None
    demand: int | None = None
    supply: int | None = None
    demand_bracket: int | None = None
    seen_at: str | None = None
    source: str | None = None
    observed_at: str | None = None

    @property
    def quoted(self) -> bool:
        """La station la cote à la vente, avec ou sans demande."""
        return bool(self.sell_price and self.sell_price > 0)

    @property
    def bought(self) -> bool:
        """A sale quote with evidence of an order, as required at mobile markets."""
        return self.quoted and ((self.demand or 0) > 0 or (self.demand_bracket or 0) > 0)

    @property
    def sold(self) -> bool:
        """La station la vend : un prix et du stock."""
        return bool(self.buy_price and self.buy_price > 0 and (self.supply or 0) > 0)


@dataclass(frozen=True, slots=True)
class Quote:
    """La cote d'une marchandise à une station du système, d'un côté : `price` (vente : ce qu'elle te paie ; achat : ce
    que tu paies), `volume` (sa demande, ou son stock), `fresh` (relevé de moins de `market_max_age_hours`) ;
    `no_demand` indicates a measured zero on the sale side."""

    market: Market
    price: int
    volume: int | None
    seen_at: str | None
    fresh: bool
    source: str | None = None
    no_demand: bool = False


@dataclass(frozen=True, slots=True)
class Line:
    """Une ligne du tableau : une marchandise, tes tonnes en soute, la vente retenue ici (`sell`) et l'achat retenu
    (`buy`), None sans station qui l'achète ou la vende ; les cotes de chaque station, la meilleure d'abord ; `moving` :
    ses seules cotes ici sont celles de porte-vaisseaux (montrés)."""

    commodity: str
    hold: int
    sell: Quote | None
    buy: Quote | None
    sales: tuple[Quote, ...] = ()
    purchases: tuple[Quote, ...] = ()
    moving: bool = False

    @property
    def ore(self) -> bool:
        """Une marchandise que tu peux miner (`catalog.MINEABLE_COMMODITIES`) : le filtre « Minerais »."""
        return self.commodity in MINEABLE_COMMODITIES


@dataclass(frozen=True, slots=True)
class Offer:
    """Une offre ailleurs : la marchandise, son prix (vente : ce que la station te paie ; achat : ce que tu paies), sa
    demande ou son stock, la station, son système et sa distance au système de la fiche, en années-lumière."""

    commodity: str
    price: int
    volume: int | None
    market: Market
    system_address: int
    system: str
    distance: float
    seen_at: str | None
    source: str | None = None


@dataclass(frozen=True, slots=True)
class Around:
    """Le meilleur prix ailleurs autour d'un système, pour un rayon : `sells` (par marchandise, les plus offrants
    d'abord), `buys` (les moins chers d'abord) ; ce qui a été lu (`systems`, `markets`, `listings`), la règle appliquée
    (`required_pad`, `max_age_hours`), l'instant du calcul (`at`) et sa durée (`seconds`)."""

    address: int
    radius: int
    required_pad: str | None
    max_age_hours: float | None
    at: str
    seconds: float
    systems: int
    markets: int
    listings: int
    sells: Mapping[str, tuple[Offer, ...]]
    buys: Mapping[str, tuple[Offer, ...]]
    prices_changed: bool = False

    def best_sell(self, commodity: str) -> Offer | None:
        found = self.sells.get(commodity) or ()
        return found[0] if found else None

    def best_buy(self, commodity: str) -> Offer | None:
        found = self.buys.get(commodity) or ()
        return found[0] if found else None


def _chunks(items: Sequence[Any], size: int = CHUNK) -> Iterator[Sequence[Any]]:
    for index in range(0, len(items), size):
        yield items[index : index + size]


def _seen(row: Mapping[str, Any] | sqlite3.Row) -> str | None:
    """La dernière fois que le prix a été vu, inchangé : la plus récente de ses deux dates
    (`candidates.confirmed_at`)."""
    observed, confirmed = row["observed_at"], row["last_confirmed_at"]
    if observed and confirmed:
        return max(str(observed), str(confirmed))
    return str(confirmed or observed) if (confirmed or observed) else None


def fresh(now: datetime, seen_at: str | None, max_age_hours: float | None) -> bool:
    """Un relevé frais : vu il y a au plus `max_age_hours` ; sans limite, tout relevé daté l'est."""
    age = age_hours(now, seen_at)
    if age is None:
        return False
    return max_age_hours is None or age <= float(max_age_hours)


def _fresh_stamp(seen_at: str | None, exact: str, now: datetime, max_age_hours: float | None) -> bool:
    """Compare a normalised UTC quote timestamp to the freshness cutoff within the search loop."""
    if not seen_at:
        return False
    if max_age_hours is None:
        return True
    if len(seen_at) == 20 and seen_at[10] == "T" and seen_at[19] == "Z":
        return seen_at >= exact
    return fresh(now, seen_at, max_age_hours)


def _station(row: sqlite3.Row, market_carrier: Any = None) -> Market:
    """Une station de la base en marché ; porte-vaisseaux d'après sa fiche, son marché, son type, son nom ou son
    identifiant (`catalog.classify_station` : un porte-vaisseaux d'escadron n'a que son étiquette pour nom)."""
    name = str(row["station_name"] or row["market_id"])
    carrier, stronghold = classify_station(row["station_type"], name, market_id=int(row["market_id"]))
    return Market(
        market_id=int(row["market_id"]),
        name=name,
        station_type=row["station_type"],
        pad=row["max_pad"] if row["max_pad"] in PAD_RANK else None,
        dist_ls=float(row["dist_from_star_ls"]) if row["dist_from_star_ls"] is not None else None,
        carrier=bool(row["is_carrier"]) or bool(market_carrier) or carrier,
        stronghold=bool(row["is_stronghold_carrier"]) or stronghold,
        status=row["status"],
        body=row["body_name"],
        faction_state=row["faction_state"],
    )


def _listing(row: sqlite3.Row) -> Listing:
    return Listing(
        market_id=int(row["market_id"]),
        commodity=str(row["commodity"]),
        sell_price=row["sell_price"],
        buy_price=row["buy_price"],
        demand=row["demand"],
        supply=row["supply"],
        demand_bracket=row["demand_bracket"],
        seen_at=_seen(row),
        source=row["source"],
        observed_at=row["observed_at"],
    )


def range_locations(
    conn: sqlite3.Connection, addresses: Iterable[int], market_ids: Iterable[int]
) -> tuple[tuple[Any, ...], ...]:
    """Snapshot the places touched by one Ardent batch, using only primary-key lookups."""
    result = []
    for ids, query in (
        (addresses, "SELECT system_address, name, x, y, z FROM systems WHERE system_address"),
        (
            market_ids,
            f"SELECT {STATION_COLUMNS}, m.is_carrier, m.last_seen_at FROM stations s"
            " LEFT JOIN markets m ON m.market_id=s.market_id WHERE s.market_id",
        ),
    ):
        for part in itertools.batched(ids, CHUNK, strict=False):
            placeholders = ",".join("?" for _ in part)
            result.extend(tuple(row) for row in conn.execute(f"{query} IN ({placeholders}) ORDER BY 1", part))
    return tuple(result)


@dataclass(frozen=True)
class RangeRevision:
    center: market_regions.Position
    collection: tuple[str, str]
    cells: market_regions.RegionRevision


def range_revision(conn: sqlite3.Connection, address: int, radius: int) -> RangeRevision | None:
    """Identify the position, legacy collection and nearby changes in one SQLite snapshot."""
    center = position(conn, address)
    if center is None:
        return None
    return RangeRevision(
        center, repo.range_price_revision(conn, regional=True), market_regions.revision(conn, center, radius)
    )


def position(conn: sqlite3.Connection, address: int) -> tuple[float, float, float] | None:
    """Les coordonnées d'un système, None s'il en manque une."""
    row = conn.execute("SELECT x, y, z FROM systems WHERE system_address = ?", (int(address),)).fetchone()
    if row is None or any(value is None for value in tuple(row)):
        return None
    return float(row[0]), float(row[1]), float(row[2])


def system_markets(
    conn: sqlite3.Connection, address: int, name: str | None = None
) -> tuple[list[Market], list[Listing], list[str]]:
    """Les marchés relevés d'un système, leurs derniers relevés et les noms des stations sans relevé (porte-vaisseaux
    exceptés). Les stations du système d'abord (`stations.system_address`), puis les marchés de son nom qu'aucune
    station ne porte (`markets.system_name`, un porte-vaisseaux surtout). Un marché sans relevé n'est pas montré."""
    rows = conn.execute(
        f"SELECT {STATION_COLUMNS}, m.is_carrier AS market_carrier FROM stations s"
        " LEFT JOIN markets m ON m.market_id = s.market_id WHERE s.system_address = ?",
        (int(address),),
    ).fetchall()
    stations: dict[int, Market] = {int(row["market_id"]): _station(row, row["market_carrier"]) for row in rows}
    if name:
        for row in conn.execute(
            "SELECT market_id, station_name, is_carrier FROM markets WHERE system_name = ?", (str(name),)
        ).fetchall():
            market_id = int(row["market_id"])
            if market_id in stations:
                continue
            station_name = str(row["station_name"] or market_id)
            carrier, stronghold = classify_station(None, station_name, market_id=market_id)
            stations[market_id] = Market(
                market_id=market_id,
                name=station_name,
                carrier=bool(row["is_carrier"]) or carrier,
                stronghold=stronghold,
            )
    listings: list[Listing] = []
    ids = list(stations)
    for chunk in _chunks(ids):
        listings.extend(
            _listing(row)
            for row in conn.execute(
                f"SELECT {LISTING_COLUMNS} FROM market_observations"
                f" WHERE market_id IN ({', '.join('?' for _ in chunk)}) AND is_latest = 1",
                tuple(chunk),
            )
        )
    latest: dict[int, tuple[str | None, str | None]] = {}
    for listing in listings:
        previous = latest.get(listing.market_id)
        if previous is None or (listing.seen_at or "") > (previous[0] or ""):
            latest[listing.market_id] = (listing.seen_at, listing.source)
    markets = []
    silent = []
    for market_id, market in stations.items():
        if market_id not in latest:
            if not market.moves:
                silent.append(market.name)
            continue
        seen_at, source = latest[market_id]
        markets.append(replace(market, seen_at=seen_at, source=source))
    markets.sort(key=lambda m: (m.moves, m.dist_ls if m.dist_ls is not None else math.inf, m.name.casefold()))
    return markets, listings, sorted(silent, key=str.casefold)


def sale_estimates(
    conn: sqlite3.Connection,
    address: int,
    listings: Sequence[Listing],
    excluded: Collection[int],
    rules: GameRules,
    means: Mapping[str, int],
    now: datetime,
    max_age_hours: float,
) -> dict[tuple[int, str], dict[str, Any]]:
    """Price the local bids already read for this board with the same evidence as a mining sale."""
    if not listings:
        return {}
    stations = _fixed_markets(_stations(conn, address), excluded)
    rows = [
        {
            "market_id": quote.market_id,
            "commodity": quote.commodity,
            "sell_price": quote.sell_price,
            "observed_at": quote.observed_at or quote.seen_at,
            "last_confirmed_at": quote.seen_at,
            "demand_bracket": quote.demand_bracket,
            "source": quote.source,
        }
        for quote in listings
        if quote.quoted and quote.market_id in stations
    ]
    if not rows:
        return {}
    _apply_state_prices(rows, stations, rules, means, now, max_age_hours, conn)
    estimates = {}
    for row in rows:
        if row["sell_price"] == row["direct_price"]:
            continue
        market_id = row["market_id"]
        estimates[market_id, row["commodity"]] = {
            "station": stations[market_id]["station_name"],
            "observed_at": _seen(row),
            **{
                key: row.get(key)
                for key in (
                    "sell_price",
                    "direct_price",
                    "source",
                    "sibling_price",
                    "state_price",
                    "price_decay",
                )
            },
        }
    return estimates


def read_excluded(text: str | None) -> dict[int, frozenset[int]]:
    """Les marchés écartés, système par système, tels que la méta les garde (`EXCLUDED_KEY`) ; une valeur illisible
    n'en écarte aucun."""
    return market_selection.read_excluded(text)


def dump_excluded(excluded: Mapping[int, Iterable[int]]) -> str:
    """Les marchés écartés à garder en méta (`read_excluded` les relit) ; un système sans marché écarté n'y est pas."""
    return market_selection.dump_excluded(excluded)


def usable(market: Market, required_pad: str | None, carriers: bool) -> bool:
    """Un marché dont la fiche retient les cotes : ouvert, où ton vaisseau se pose (un pad inconnu passe : tu es dans
    le système, tu le vois), porte-vaisseaux seulement quand tu les montres."""
    if market.closed or market.pad_fits(required_pad) is False:
        return False
    return carriers or not market.moves


def _sale_key(quote: Quote) -> tuple[Any, ...]:
    """Les cotes de vente, la meilleure d'abord : fraîche, la plus offrante, la plus forte demande, la plus proche de
    l'étoile."""
    near = quote.market.dist_ls if quote.market.dist_ls is not None else math.inf
    return (not quote.fresh, -quote.price, -(quote.volume or 0), near, quote.market.name.casefold())


def _purchase_key(quote: Quote) -> tuple[Any, ...]:
    """Les cotes d'achat, la meilleure d'abord : fraîche, la moins chère, le plus gros stock, la plus proche."""
    near = quote.market.dist_ls if quote.market.dist_ls is not None else math.inf
    return (not quote.fresh, quote.price, -(quote.volume or 0), near, quote.market.name.casefold())


def _retained(quotes: Sequence[Quote], *, sale: bool) -> Quote | None:
    """La cote retenue parmi des cotes rangées, la meilleure d'abord : la première, fraîche ; sans cote fraîche, la plus
    récente (à date égale, la meilleure), que la facette dit « ancienne », jamais courante."""
    if not quotes:
        return None
    if quotes[0].fresh:
        return quotes[0]
    return max(quotes, key=lambda q: (q.seen_at or "", q.price if sale else -q.price))


def board(
    markets: Sequence[Market],
    listings: Iterable[Listing],
    *,
    now: datetime,
    max_age_hours: float | None,
    required_pad: str | None,
    carriers: bool = False,
    hold: Mapping[str, int] | None = None,
    excluded: Collection[int] = (),
) -> list[Line]:
    """Build visible quotes and select a sale from eligible fixed stations only.

    Carrier visibility affects order details and purchases. A fixed station offering a positive price pays it
    independently of the displayed demand or the contents of the hold.
    """
    by_id = {market.market_id: market for market in markets if market.market_id not in excluded}
    hold = {str(key): int(tons) for key, tons in (hold or {}).items() if isinstance(tons, int) and tons > 0}
    sales: dict[str, list[Quote]] = {}
    purchases: dict[str, list[Quote]] = {}
    for listing in listings:
        market = by_id.get(listing.market_id)
        if market is None or not usable(market, required_pad, carriers):
            continue
        is_fresh = fresh(now, listing.seen_at, max_age_hours)
        if listing.quoted and (not market.moves or listing.bought):
            sales.setdefault(listing.commodity, []).append(
                Quote(
                    market,
                    int(listing.sell_price or 0),
                    listing.demand,
                    listing.seen_at,
                    is_fresh,
                    listing.source,
                    no_demand=listing.demand == 0,
                )
            )
        if listing.sold:
            purchases.setdefault(listing.commodity, []).append(
                Quote(market, int(listing.buy_price or 0), listing.supply, listing.seen_at, is_fresh, listing.source)
            )
    lines: list[Line] = []
    for commodity in sorted(set(sales) | set(purchases) | set(hold)):
        sold = sorted(sales.get(commodity) or [], key=_sale_key)
        retained_sales = [quote for quote in sold if not quote.market.moves]
        bought = sorted(purchases.get(commodity) or [], key=_purchase_key)
        sell, buy = _retained(retained_sales, sale=True), _retained(bought, sale=False)
        moving = bool(sold or bought) and all(q.market.moves for q in (*sold, *bought))
        lines.append(Line(commodity, hold.get(commodity, 0), sell, buy, tuple(sold), tuple(bought), moving))
    return lines


def best_sell_prices(
    conn: sqlite3.Connection,
    address: int,
    name: str | None = None,
    *,
    now: datetime,
    max_age_hours: float | None,
    required_pad: str | None,
    excluded: Collection[int] = (),
) -> dict[str, tuple[int, str]]:
    """Return the Ground entry's fresh (price, station) pairs using the local market board's sale selection."""
    markets, listings, _silent = system_markets(conn, int(address), name)
    out: dict[str, tuple[int, str]] = {}
    lines = board(markets, listings, now=now, max_age_hours=max_age_hours, required_pad=required_pad, excluded=excluded)
    for line in lines:
        sale = line.sell
        if sale is not None and sale.fresh:
            out[line.commodity] = (sale.price, sale.market.name)
    return out


def _keep(heap: list[tuple[Any, ...]], item: tuple[Any, ...], size: int) -> None:
    """Garde dans `heap` les `size` plus grands `item` (un tas des plus petits gardés en tête)."""
    if len(heap) < size:
        heapq.heappush(heap, item)
    elif item > heap[0]:
        heapq.heapreplace(heap, item)


def around(
    conn: sqlite3.Connection,
    address: int,
    center: tuple[float, float, float],
    radius: float,
    *,
    now: datetime,
    max_age_hours: float | None,
    required_pad: str | None,
    offers: int = OFFERS,
) -> Around:
    """Le meilleur prix ailleurs, dans la sphère de `radius` AL autour de `center` (le système `address` exclu) : pour
    chaque marchandise, les `offers` stations qui l'achètent le plus cher et celles qui la vendent le moins cher, aux
    stations ouvertes où ton vaisseau se pose (pad connu, au moins `required_pad`), porte-vaisseaux exclus, relevés
    frais seulement ; à prix égal, la plus proche. Voir la docstring du module pour le chemin des requêtes."""
    start = time.perf_counter()
    x, y, z = center
    reach = float(radius)
    systems: dict[int, tuple[str, float]] = {}
    for row in conn.execute(
        "SELECT system_address, name, x, y, z FROM systems WHERE x BETWEEN ? AND ? AND y BETWEEN ? AND ?"
        " AND z BETWEEN ? AND ?",
        (x - reach, x + reach, y - reach, y + reach, z - reach, z + reach),
    ):
        if row[0] is None or int(row[0]) == int(address) or row[2] is None or row[3] is None or row[4] is None:
            continue
        distance = math.dist((float(row[2]), float(row[3]), float(row[4])), center)
        if distance <= reach:
            systems[int(row[0])] = (str(row[1] or row[0]), distance)
    cutoff = iso_utc(now - timedelta(hours=float(max_age_hours)) - SQL_MARGIN) if max_age_hours is not None else ""
    markets: dict[int, tuple[Market, int]] = {}
    for chunk in _chunks(list(systems)):
        for row in conn.execute(
            f"SELECT {STATION_COLUMNS}, m.is_carrier AS market_carrier FROM stations s"
            " JOIN markets m ON m.market_id = s.market_id"
            f" WHERE s.system_address IN ({', '.join('?' for _ in chunk)}) AND m.last_seen_at >= ?",
            (*chunk, cutoff),
        ):
            market = _station(row, row["market_carrier"])
            if market.moves or market.closed or market.pad_fits(required_pad) is not True:
                continue
            markets[market.market_id] = (market, int(row["system_address"]))
    sells: dict[str, list[tuple[Any, ...]]] = {}
    buys: dict[str, list[tuple[Any, ...]]] = {}
    order = itertools.count()  # départage deux offres égales sans comparer les marchés
    exact = iso_utc(now - timedelta(hours=float(max_age_hours))) if max_age_hours is not None else ""
    read = 0
    # This market scan processes many observations. Compare normalized ISO timestamps directly and build an offer
    # only when it qualifies for retention.
    cursor = conn.cursor()
    cursor.row_factory = None
    for chunk in _chunks(list(markets)):
        cursor.execute(
            "SELECT market_id, commodity, sell_price, buy_price, demand, supply, observed_at,"
            f" last_confirmed_at, source FROM market_observations WHERE market_id IN ({', '.join('?' for _ in chunk)})"
            " AND is_latest = 1 AND (last_confirmed_at >= ? OR observed_at >= ?)"
            " AND (sell_price > 0 OR (buy_price > 0 AND supply > 0))",
            (*chunk, cutoff, cutoff),
        )
        for market_id, commodity, sell_price, buy_price, demand, supply, observed, confirmed, source in cursor:
            read += 1
            seen = (max(observed, confirmed) if observed and confirmed else confirmed or observed) or None
            if not _fresh_stamp(seen, exact, now, max_age_hours):
                continue
            distance = systems[markets[market_id][1]][1]
            if sell_price and sell_price > 0:
                heap = sells.setdefault(commodity, [])
                if len(heap) < offers or (sell_price, -distance) > heap[0][:2]:
                    _keep(
                        heap,
                        (sell_price, -distance, -next(order), (sell_price, demand, seen, source, market_id)),
                        offers,
                    )
            if buy_price and buy_price > 0 and (supply or 0) > 0:
                heap = buys.setdefault(commodity, [])
                if len(heap) < offers or (-buy_price, -distance) > heap[0][:2]:
                    _keep(
                        heap,
                        (-buy_price, -distance, -next(order), (buy_price, supply, seen, source, market_id)),
                        offers,
                    )

    def offers_of(commodity: str, kept: list[tuple[Any, ...]]) -> tuple[Offer, ...]:
        out = []
        for _rank, _near, _order, (price, volume, seen_at, source, market_id) in sorted(kept, reverse=True):
            market, system_address = markets[market_id]
            name, distance = systems[system_address]
            out.append(Offer(commodity, int(price), volume, market, system_address, name, distance, seen_at, source))
        return tuple(out)

    return Around(
        address=int(address),
        radius=int(radius),
        required_pad=required_pad,
        max_age_hours=max_age_hours,
        at=iso_utc(now),
        seconds=time.perf_counter() - start,
        systems=len(systems),
        markets=len(markets),
        listings=read,
        sells={commodity: offers_of(commodity, kept) for commodity, kept in sells.items()},
        buys={commodity: offers_of(commodity, kept) for commodity, kept in buys.items()},
    )
